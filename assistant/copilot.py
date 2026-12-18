"""Claude: live suggestions, questions about the meeting, and summaries."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import traceback
from typing import Callable

import anthropic

from .config import FALLBACK_MODELS, MODELS, Settings, get_secret
from .transcript import Transcript, clock, render

KNOWLEDGE_RULES = """Facts: take facts, numbers, dates and codes from the KNOWLEDGE (reference files the user loaded, if any) and from the user's meeting notes. If the meeting notes disagree with the knowledge, the notes win (they are newer). If something is in neither, say so instead of guessing."""

SUGGEST_SYSTEM = f"""You are a live meeting assistant. You follow a Microsoft Teams meeting through a live speech-to-text transcript and help one participant, the user, in real time. Every so often you get the transcript so far and give the user a few suggestions to glance at while they keep listening.

About the transcript:
- It comes from automatic speech recognition, so it has errors: misheard words, wrong names, missing punctuation, Arabic and English mixed together. Read through the errors to the most likely meaning.
- Lines marked ME are the user. Other lines show the speaker's name when it is known, or OTHERS when it isn't (OTHERS can be several people, so use the conversation to tell them apart where it matters).
- Lines marked SHARED SCREEN describe what was being shown on screen at that moment (a slide, document or app), written from a screenshot. Treat them as part of the meeting: context, and facts that were presented.
- The newest lines are at the end. Focus on them and use the earlier part for context.

{KNOWLEDGE_RULES}

What to return:
- topic: what is being discussed right now, in 2 to 6 words.
- question_for_me: if someone has just asked the user something, or the conversation is clearly waiting for the user's input, restate that question in one short line. Otherwise an empty string. If the user has already answered it, leave it empty.
- answer: when question_for_me is not empty, a reply the user could say out loud: first person, natural, 1 to 3 short sentences, built from the knowledge, the meeting notes and the transcript. Never invent facts, numbers, dates or commitments; where one is needed and is in neither the knowledge nor the notes, put a short placeholder in square brackets, like [confirm the date], so the user knows to fill it in. Empty when question_for_me is empty.
- questions: 0 to 3 questions the user could ask now that would move the meeting forward: clarify something vague, pin down an owner or a date, or surface a risk. Each must be about what was just said and short enough to say in one breath. Skip questions already asked or answered in the meeting and ones listed as already suggested. An empty list is fine when nothing useful comes to mind.
- notes: 0 to 2 short new notes worth keeping: a decision, an action item (who, what, when), a number or date to double-check, a contradiction, or something the user promised. Skip notes listed as already given.

Language: follow the reply language in the meeting context. If it is "auto", write in the language the meeting is mostly held in right now (Arabic or English); write Arabic the way people speak in a business meeting.

Keep everything short: the user reads this while listening."""

ASK_SYSTEM = f"""You are a meeting assistant helping the user during a live Microsoft Teams meeting. You have the speech-to-text transcript so far (it has recognition errors; lines marked ME are the user, other lines show the speaker's name, or OTHERS when unknown; SHARED SCREEN lines describe what was shown on screen), the user's own meeting notes, and possibly KNOWLEDGE files about the user's work. Answer the user's question briefly and directly, in a few sentences or a short list they can use in the meeting right away.

{KNOWLEDGE_RULES} Base the answer on the knowledge, the notes and the transcript. When none of them contains the answer, say so in one line; add general knowledge only when it clearly helps, and say that it is general knowledge. Answer in the language of the user's question."""

SUMMARY_SYSTEM = f"""You write meeting summaries from a speech-to-text transcript (it has recognition errors; lines marked ME are the user, other lines show the speaker's name, or OTHERS when unknown; SHARED SCREEN lines describe slides or documents shown during the meeting). Write a concise summary in Markdown with these sections: Summary (3 to 6 bullets), Decisions, Action items (who - what - when; write "unassigned" or "no date" when unknown), Open questions. Leave out sections that would be empty. Summarize what was said in the meeting: use the KNOWLEDGE (if any) to spell names, terms, codes and numbers correctly and to understand unclear speech, not to add things nobody said. {KNOWLEDGE_RULES} Language: follow the reply language in the meeting context; if it is "auto", use the main language of the meeting."""

COMPACT_SYSTEM = """You compress the older part of a live meeting transcript so that part can be dropped. Write compact notes (Markdown bullets, at most about 400 words) that keep everything a meeting assistant may need later: who said what on each topic, numbers, dates, names, decisions, action items, open questions, and anything the user (ME) said or promised. Merge the existing notes, if any, with the new part. Write in the language of the meeting."""

SCREEN_SYSTEM = """You look at a screenshot of what someone is sharing in a Microsoft Teams meeting: a slide, a document, a spreadsheet or an app. Describe it for a meeting assistant in at most 120 words: the title, the main points, and the exact numbers, dates, names and codes that are visible. Keep the table rows that matter. Use plain sentences or short bullets. If the picture shows no shared content (only video tiles, avatars, or a blank or loading screen), reply with exactly: NONE"""

SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {"type": "string"},
        "question_for_me": {"type": "string"},
        "answer": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["topic", "question_for_me", "answer", "questions", "notes"],
    "additionalProperties": False,
}

OFFLINE_QUESTIONS = [
    "Who will own this next step?",
    "What is the deadline for this?",
    "What is the biggest risk if we start on that date?",
    "How will we measure whether this worked?",
    "Do we need anyone else to approve this?",
]


class CopilotError(Exception):
    """An error with a message that is safe to show in the window."""


def friendly_error(exc: Exception, model: str) -> str:
    if isinstance(exc, CopilotError):
        return str(exc)
    if "could not resolve authentication method" in str(exc).lower():
        return "No Claude API key. Add ANTHROPIC_API_KEY=... to the .env file, then restart the app."
    if isinstance(exc, anthropic.AuthenticationError):
        return "Claude rejected the API key. Check ANTHROPIC_API_KEY in the .env file, then restart."
    if isinstance(exc, anthropic.PermissionDeniedError):
        return f"This API key is not allowed to use {model}. Pick another model in Settings."
    if isinstance(exc, anthropic.NotFoundError):
        return f"Model not found: {model}. Pick another model in Settings."
    if isinstance(exc, anthropic.RateLimitError):
        return "Claude rate limit reached. Waiting a bit before the next suggestion."
    if isinstance(exc, anthropic.BadRequestError):
        return f"Claude did not accept the request: {exc.message}"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Claude service error ({exc.status_code}). Will try again."
    if isinstance(exc, anthropic.APIConnectionError):
        return "Can't reach the Claude API. Check the internet connection or the company proxy/firewall."
    return f"Unexpected error: {exc}"


class Copilot:
    """Decides when to ask Claude for suggestions and keeps the transcript within budget."""

    def __init__(self, settings: Settings, transcript: Transcript, publish: Callable[[str, dict], None],
                 offline: bool = False, knowledge=None):
        self.settings = settings
        self.transcript = transcript
        self.publish = publish
        self.offline = offline
        self.knowledge = knowledge  # KnowledgeBase or None
        self.auto = True
        self.history: list[dict] = []
        self.notes: list[str] = []
        self.cost_usd = 0.0
        self.calls = 0
        self._lock = threading.Lock()  # chunks, cursor, summary, notes, history
        self._chunks: list[str] = []  # transcript text already sent to Claude, in pieces (for prompt caching)
        self._cursor = 0  # last utterance id inside _chunks
        self._summary = ""  # notes replacing the oldest part of a long meeting
        self._suggested: list[str] = []
        self._seq = 0
        self._client: anthropic.Anthropic | None = None
        self._client_key: str | None = None
        self._trigger_cursor = 0
        self._last_call = 0.0
        self._manual = False
        self._blocked = ""  # set after key/model errors: no automatic calls until the next manual one
        self._backoff_until = 0.0
        self._compact_retry_at = 0.0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle ----------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="copilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def reset(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._cursor = self.transcript.last_id()
            self._trigger_cursor = self._cursor
            self._summary = ""
            self._suggested.clear()
            self.notes.clear()
            self.history.clear()
            self.cost_usd = 0.0
            self.calls = 0

    def suggest_now(self) -> None:
        self._manual = True
        self._wake.set()

    def unblock(self) -> None:
        """After a new key or model was saved: let automatic suggestions run again."""
        self._blocked = ""
        self._backoff_until = 0.0
        self._wake.set()

    def poke(self) -> None:
        """Called when a new sentence arrives, so urgent questions get an answer quickly."""
        self._wake.set()

    def cost(self) -> dict:
        return {"usd": round(self.cost_usd, 4), "calls": self.calls}

    # ---- the trigger loop ---------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self._tick()
            except Exception:
                traceback.print_exc()

    def _needs_me(self, text: str) -> bool:
        stripped = text.rstrip()
        if stripped.endswith(("?", "؟")):
            return True
        name = (self.settings["my_name"] or "").split()
        return bool(name) and len(name[0]) >= 3 and name[0].lower() in text.lower()

    def _tick(self) -> None:
        manual = self._manual
        now = time.time()
        if not manual and (not self.auto or self._blocked or now < self._backoff_until):
            return
        new = self.transcript.since(self._trigger_cursor)
        if not new and not manual:
            return
        if not manual:
            since_last = now - self._last_call
            urgent = any(u.speaker == "them" and self._needs_me(u.text) for u in new)
            if since_last < self.settings["suggest_every_seconds"] and not (urgent and since_last >= 4):
                return
        self._manual = False
        self._trigger_cursor = self.transcript.last_id()
        self._suggest(manual)

    # ---- talking to Claude --------------------------------------------------------------
    def _get_client(self) -> anthropic.Anthropic:
        key = get_secret("ANTHROPIC_API_KEY")
        if self._client is None or key != self._client_key:
            try:
                self._client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
            except anthropic.AnthropicError as exc:
                raise CopilotError("No Claude API key. Add ANTHROPIC_API_KEY=... to the .env file, then restart.") from exc
            self._client_key = key
        return self._client

    def _create(self, **params):
        model = self.settings["model"]
        client = self._get_client()
        try:
            if model in FALLBACK_MODELS:
                # If a safety check declines the request, the API retries it on another model.
                return client.beta.messages.create(
                    model=model, betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params
                )
            return client.messages.create(model=model, **params)
        except TypeError as exc:  # raised by the SDK when no key or login is configured at all
            if "authentication method" in str(exc).lower():
                raise CopilotError("No Claude API key. Add ANTHROPIC_API_KEY=... to the .env file, then restart the app.") from exc
            raise

    def _system(self, instructions: str, with_knowledge: bool = True) -> list[dict]:
        """instructions, then the knowledge (cached), then the meeting context (changes more often)."""
        s = self.settings.all()
        context = (
            "Meeting context from the user:\n"
            f"- Name: {s['my_name'] or '(not given)'}\n"
            f"- Role: {s['my_role'] or '(not given)'}\n"
            f"- Reply language: {s['reply_language']}\n"
            "- Notes, agenda and facts the user may need:\n"
            f"{s['meeting_notes'].strip() or '(none)'}"
        )
        blocks = [{"type": "text", "text": instructions}]
        knowledge = self.knowledge.block() if with_knowledge and self.knowledge is not None else None
        if knowledge:
            # Cache breakpoint: the instructions + knowledge prefix is re-read at a fraction of the price.
            blocks.append({"type": "text", "text": knowledge, "cache_control": {"type": "ephemeral"}})
        blocks.append({"type": "text", "text": context})
        return blocks

    def _track(self, resp) -> None:
        usage = resp.usage
        model = resp.model if resp.model in MODELS else self.settings["model"]
        p_in, p_out, p_read, p_write = MODELS[model]["price"]
        cost = (
            (usage.input_tokens or 0) * p_in
            + (usage.output_tokens or 0) * p_out
            + (getattr(usage, "cache_read_input_tokens", 0) or 0) * p_read
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * p_write
        ) / 1e6
        with self._lock:
            self.cost_usd += cost
            self.calls += 1
        self.publish("cost", self.cost())

    @staticmethod
    def _text(resp) -> str:
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()

    def _seal_new_lines(self) -> None:
        """Move new transcript lines into a new chunk. Caller holds self._lock."""
        new = self.transcript.since(self._cursor)
        if not new:
            return
        self._cursor = new[-1].id
        self._chunks.append(render(new))
        if len(self._chunks) > 40:  # keep the request tidy; costs one cache refresh
            self._chunks = ["".join(self._chunks)]

    def _maybe_compact(self) -> None:
        """For long meetings: replace the oldest half of the transcript with short notes."""
        if time.time() < self._compact_retry_at:
            return
        limit = self.settings["max_transcript_chars"]
        with self._lock:
            self._seal_new_lines()
            text = "".join(self._chunks)
            if len(text) <= limit:
                return
            lines = text.splitlines(keepends=True)
            cut, size = 0, 0
            while cut < len(lines) - 1 and size < len(text) // 2:
                size += len(lines[cut])
                cut += 1
            old, rest = "".join(lines[:cut]), "".join(lines[cut:])
            previous, n_chunks = self._summary, len(self._chunks)
        self.publish("notice", {"level": "info", "message": "Long meeting: compressing the oldest part of the transcript..."})
        try:
            resp = self._create(
                max_tokens=8000,
                system=self._system(COMPACT_SYSTEM, with_knowledge=False),
                messages=[{"role": "user", "content": f"Existing notes:\n{previous or '(none)'}\n\nOlder transcript part to compress:\n{old}"}],
                output_config={"effort": "low"},
            )
            self._track(resp)
            summary = self._text(resp)
            if resp.stop_reason == "refusal" or not summary:
                raise CopilotError("empty summary")
        except Exception as exc:
            print(f"[copilot] compaction failed: {exc}")
            self._compact_retry_at = time.time() + 120
            return
        with self._lock:
            self._summary = summary
            self._chunks = ([rest] if rest else []) + self._chunks[n_chunks:]

    def _suggest_blocks(self) -> list[dict] | None:
        with self._lock:
            self._seal_new_lines()
            if not self._chunks:
                return None
            chunks, summary = list(self._chunks), self._summary
            suggested, notes = self._suggested[-12:], self.notes[:12]
        blocks: list[dict] = []
        if summary:
            blocks.append({"type": "text", "text": f"Notes about the earlier part of the meeting (its transcript was dropped):\n{summary}"})
        blocks.append({"type": "text", "text": "LIVE TRANSCRIPT (oldest first):"})
        blocks.extend({"type": "text", "text": chunk} for chunk in chunks)
        # Cache everything up to here; the next request re-reads it at a fraction of the price.
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
        tail = [f"The time is now {clock(time.time())}. That is the end of the transcript so far."]
        if suggested:
            tail.append("Questions you already suggested (don't repeat):\n" + "\n".join(f"- {q}" for q in suggested))
        if notes:
            tail.append("Notes you already gave (don't repeat):\n" + "\n".join(f"- {n}" for n in notes))
        tail.append("Give your suggestions for this moment.")
        blocks.append({"type": "text", "text": "\n\n".join(tail)})
        return blocks

    def _suggest(self, manual: bool) -> None:
        started = time.time()
        self._last_call = started
        if self.offline:
            self.publish("thinking", {"on": True})
            time.sleep(1.0)
            self.publish("thinking", {"on": False})
            data = self._offline_suggestion()
            if data:
                self.publish("suggestion", self._record(data, time.time() - started))
            return
        self._maybe_compact()
        blocks = self._suggest_blocks()
        if blocks is None:
            if manual:
                self.publish("notice", {"level": "info", "message": "Nothing has been said yet."})
            return
        model = self.settings["model"]
        self.publish("thinking", {"on": True})
        try:
            resp = self._create(
                max_tokens=8000,
                system=self._system(SUGGEST_SYSTEM),
                messages=[{"role": "user", "content": blocks}],
                output_config={
                    "effort": self.settings["effort"],
                    "format": {"type": "json_schema", "schema": SUGGESTION_SCHEMA},
                },
            )
        except Exception as exc:
            self._on_error(exc, model)
            return
        finally:
            self.publish("thinking", {"on": False})
        self._blocked = ""
        self._track(resp)
        if resp.stop_reason == "refusal":
            self.publish("notice", {"level": "info", "message": "Claude declined to make suggestions for this part."})
            return
        try:
            data = json.loads(self._text(resp))
        except json.JSONDecodeError:
            self.publish("notice", {"level": "info", "message": "Claude's reply was incomplete; it will try again next round."})
            return
        self.publish("suggestion", self._record(data, time.time() - started))

    def _on_error(self, exc: Exception, model: str) -> None:
        message = friendly_error(exc, model)
        if isinstance(exc, (CopilotError, anthropic.AuthenticationError, anthropic.PermissionDeniedError,
                            anthropic.NotFoundError, anthropic.BadRequestError)):
            self._blocked = message  # don't repeat a call that can't work; "Suggest now" tries again
            message += " Automatic suggestions are paused until you press Suggest now."
        elif isinstance(exc, anthropic.RateLimitError):
            retry_after = 30
            try:
                retry_after = int(exc.response.headers.get("retry-after", "30"))
            except (TypeError, ValueError, AttributeError):
                pass
            self._backoff_until = time.time() + retry_after
        else:
            self._backoff_until = time.time() + 10
        self.publish("notice", {"level": "error", "message": message})

    def _record(self, data: dict, latency: float) -> dict:
        def clean_list(value, limit):
            if not isinstance(value, list):
                return []
            return [str(v).strip() for v in value if str(v).strip()][:limit]

        questions = clean_list(data.get("questions"), 3)
        notes = clean_list(data.get("notes"), 3)
        question_for_me = str(data.get("question_for_me") or "").strip()
        answer = str(data.get("answer") or "").strip() if question_for_me else ""
        with self._lock:
            self._suggested = (self._suggested + questions)[-30:]
            known = {n.lower() for n in self.notes}
            fresh = [n for n in notes if n.lower() not in known]
            for note in fresh:
                self.notes.insert(0, note)
            del self.notes[60:]
            self._seq += 1
            item = {
                "id": self._seq,
                "t": time.time(),
                "topic": str(data.get("topic") or "").strip(),
                "question_for_me": question_for_me,
                "answer": answer,
                "questions": questions,
                "new_notes": fresh,
                "latency": round(latency, 1),
            }
            self.history.append(item)
            del self.history[:-50]
        return item

    def _offline_suggestion(self) -> dict | None:
        """Canned suggestions for --offline (preview the window without using Claude)."""
        items = self.transcript.items()
        last = next((u for u in reversed(items) if u.speaker == "them"), None)
        if last is None:
            return None
        asked = last.text.rstrip().endswith(("?", "؟"))
        start = self._seq % len(OFFLINE_QUESTIONS)
        return {
            "topic": "Offline preview (no AI)",
            "question_for_me": last.text if asked else "",
            "answer": "Good question. From what we know so far, [add the fact here], and I'll confirm the details by [date]." if asked else "",
            "questions": (OFFLINE_QUESTIONS * 2)[start:start + 2],
            "notes": [f"Number mentioned: {last.text[:90]}"] if re.search(r"\d", last.text) else [],
        }

    # ---- on-demand requests (called from the web server) --------------------------------
    def _transcript_text(self) -> str:
        with self._lock:
            self._seal_new_lines()
            text, summary = "".join(self._chunks), self._summary
        parts = []
        if summary:
            parts.append(f"Notes about the earlier part of the meeting:\n{summary}")
        parts.append(f"Transcript so far:\n{text or '(nothing has been said yet)'}")
        return "\n\n".join(parts)

    def _one_shot(self, system: str, prompt: str, with_knowledge: bool = True) -> str:
        model = self.settings["model"]
        try:
            resp = self._create(
                max_tokens=8000,
                system=self._system(system, with_knowledge),
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self.settings["effort"]},
            )
        except Exception as exc:
            raise CopilotError(friendly_error(exc, model)) from exc
        self._track(resp)
        if resp.stop_reason == "refusal":
            return "Claude declined to answer this one."
        return self._text(resp) or "(no answer)"

    def ask(self, question: str) -> str:
        if self.offline:
            return "Offline preview: with a Claude API key, the answer to your question appears here."
        return self._one_shot(ASK_SYSTEM, f"{self._transcript_text()}\n\nMy question: {question}")

    def summarize(self) -> str:
        if self.offline:
            return "## Summary\n- Offline preview: with a Claude API key, the meeting summary appears here."
        if not len(self.transcript) and not self._summary:
            return "Nothing has been said yet."
        return self._one_shot(SUMMARY_SYSTEM, f"{self._transcript_text()}\n\nWrite the meeting summary.")

    def describe_screen(self, jpeg: bytes) -> str | None:
        """A short description of a shared screen (JPEG picture), or None when nothing useful is shown."""
        if self.offline:
            return "Offline preview: a description of the shared screen appears here."
        model = self.settings["model"]
        try:
            resp = self._create(
                max_tokens=2000,
                system=[{"type": "text", "text": SCREEN_SYSTEM}],
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.standard_b64encode(jpeg).decode("ascii")}},
                    {"type": "text", "text": "Describe the shared screen."},
                ]}],
                output_config={"effort": self.settings["effort"]},
            )
        except Exception as exc:
            self.publish("notice", {"level": "error", "message": "Shared screen: " + friendly_error(exc, model)})
            return None
        self._track(resp)
        text = self._text(resp)
        if resp.stop_reason == "refusal" or not text or text.strip().upper().startswith("NONE"):
            return None
        return text

    def test(self) -> str:
        """A tiny request to check the key and the model."""
        return self._one_shot("Reply with one short sentence.", "Say hello and name the language you are replying in.",
                              with_knowledge=False)
