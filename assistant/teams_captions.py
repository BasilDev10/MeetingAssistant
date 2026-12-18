"""Read Microsoft Teams live captions through Windows UI Automation (the interface screen readers use).

Works with Teams in Microsoft Edge or Chrome (teams.microsoft.com) and with the Teams desktop app: both show
captions as web content. No audio is recorded and no speech service is needed: Teams does the recognition.
"""
from __future__ import annotations

import ctypes
import re
import threading
import time
from collections import Counter, deque
from ctypes import wintypes
from difflib import SequenceMatcher
from typing import Callable

STABLE_SECONDS = 3.0  # a caption that hasn't changed for this long is final
SENTENCE_SECONDS = 0.6  # ... or this long when Teams has punctuated it (or a newer caption follows it)
SENTENCE_END = (".", "?", "!", "؟", "…")  # ؟ = Arabic question mark
TEAMS_TITLE = "Microsoft Teams"
SELF_NAME = "@me"  # speaker name given to unnamed lines that the voice check says are the user's own
# One line in the captions or transcript panel (spoken words and typed real-time text use the same bubble).
BUBBLE_CLASSES = ("fui-ChatMessageCompact__body", "fui-ChatMessageCompact")
# Buttons inside each panel. Their ids don't change with the Teams display language.
CAPTION_BUTTON_IDS = ("closed-captions-pop-out-button", "captions-settings-menu-trigger", "captions-feedback-thumb")
TRANSCRIPT_BUTTON_IDS = ("language-settings-button",)
INDICATORS = {"RTT Typing"}  # status text shown inside a bubble while someone types
# A line's time stamp, e.g. "9:43 AM" or Arabic "٩:٤٣ م"
TIME_RE = re.compile(r"^[\d٠-٩]{1,2}[:.٫][\d٠-٩]{2}(\s?([AaPp]\.?\s?[Mm]\.?|ص|م))?$")
# Teams' own notices that look like a line without a speaker name
NOTICE_RE = re.compile(
    r"\btranscription\b.{0,40}\b(started|stopped|paused|resumed)\b|\b(started|stopped|paused|resumed)\b.{0,10}\btranscription\b"
    r"|\brecording\b.{0,40}\b(started|stopped)\b|AI-generated content|captions will now|real-time text",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------------------------
# Turning caption snapshots into lines
# ---------------------------------------------------------------------------------------------
_WORD = re.compile(r"\w+")  # Unicode-aware: also matches Arabic words and numbers


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def _same_caption(a_name: str, a_text: str, b_name: str, b_text: str) -> bool:
    """True when two snapshots show the same caption bubble (its text may have grown or been corrected)."""
    if a_name != b_name:
        return False
    a, b = _norm(a_text), _norm(b_text)
    if not a or not b:
        return a == b
    if a.startswith(b) or b.startswith(a):
        return True  # the text grew
    wa, wb = _words(a), _words(b)
    n = min(len(wa), len(wb), 3)
    if n >= 2 and wa[:n] == wb[:n]:
        return True  # same opening words: the same bubble, with later words corrected
    if min(len(a), len(b)) >= 25:  # a long sentence with a few words corrected
        return SequenceMatcher(None, a[:120], b[:120], autojunk=False).ratio() >= 0.8
    return False  # short lines must match exactly or by their start ("Okay, next." is not "Okay, thanks.")


def _new_part(text: str, emitted: str) -> str:
    """The part of `text` not sent yet, given that `emitted` was sent before. Teams sometimes corrects words."""
    if not emitted:
        return text.strip()
    if text.startswith(emitted):
        return text[len(emitted):].strip()
    sent = _words(emitted)
    tokens = list(_WORD.finditer(text))
    words = [m.group().lower() for m in tokens]
    if len(words) <= len(sent):
        return ""  # only corrections (punctuation, capitals, a changed word): nothing new
    if words[: len(sent)] == sent:
        return text[tokens[len(sent)].start():].strip()
    # Words already sent were changed (e.g. "two hundred" -> "200 thousand"). Re-send from the first
    # changed word so nothing is lost, even if a few words repeat.
    p = 0
    while p < len(sent) and words[p] == sent[p]:
        p += 1
    return text[tokens[p].start():].strip()


class CaptionTracker:
    """Feed it the caption list every half second; it returns ("partial"|"final", name, text) events."""

    RECENT_LINES = 60  # how many sent lines to remember, to recognise lines that scroll back into view
    TRUSTED_TAIL = 2  # the newest lines at the bottom are always treated as new when unseen

    def __init__(self):
        self.items: list[dict] = []
        self._recent: deque = deque()  # (line, (line before it, line)) for the lines sent most recently
        self._recent_count: Counter = Counter()
        self._pair_count: Counter = Counter()
        self._last_sig = None

    def _remember(self, item: dict) -> None:
        sig = (item["name"], _norm(item["text"]))
        pair = (self._last_sig, sig)
        self._recent.append((sig, pair))
        self._recent_count[sig] += 1
        self._pair_count[pair] += 1
        self._last_sig = sig
        if len(self._recent) > self.RECENT_LINES:
            old_sig, old_pair = self._recent.popleft()
            self._recent_count[old_sig] -= 1
            self._pair_count[old_pair] -= 1

    @staticmethod
    def _label(item: dict) -> str:
        """The line's speaker name; unnamed lines that the voice check says are yours get SELF_NAME."""
        votes = item.get("votes")
        if not item["name"] and votes and votes["me"] > votes["them"]:
            return SELF_NAME
        return item["name"]

    def update(self, snapshot: list[tuple[str, str]], now: float,
               voice: Callable[[], str | None] | None = None) -> list[tuple[str, str, str]]:
        """voice (optional, for unnamed lines): returns 'me' or 'them' for who was talking just now. Each time a
        line grows it gets one vote; the majority decides whether it is reported as SELF_NAME."""
        vote = voice() if voice is not None else None
        matched: list[dict] = []
        fresh: set[int] = set()
        first_known = None
        j = 0
        for name, text in snapshot:
            text = text.strip()
            if not text:
                continue
            hit = None
            for idx in range(j, len(self.items)):
                old = self.items[idx]
                if _same_caption(old["name"], old["text"], name, text):
                    hit = idx
                    break
            if hit is None:
                item = {"name": name, "text": text, "emitted": "", "changed": now, "shown": "", "votes": Counter()}
                fresh.add(id(item))
                if vote:
                    item["votes"][vote] += 1
            else:
                item, j = self.items[hit], hit + 1
                if first_known is None:
                    first_known = len(matched)
                if item["text"] != text:
                    item["text"], item["changed"] = text, now
                    if vote:
                        item.setdefault("votes", Counter())[vote] += 1
            matched.append(item)

        # Live captions often rewrite the sentence that is still being spoken ("On the U a E" -> "On the UAE
        # invoicing project, ..."). If our last line (nothing of it sent yet) disappeared and the newest line is
        # new and starts with the same word, it is that line rewritten, not a new one.
        if self.items and matched and id(matched[-1]) in fresh:
            old_last, new_last = self.items[-1], matched[-1]
            first_old, first_new = _words(old_last["text"])[:1], _words(new_last["text"])[:1]
            if (not old_last["emitted"] and all(m is not old_last for m in matched)
                    and old_last["name"] == new_last["name"] and first_old and first_old == first_new):
                old_last["text"], old_last["changed"] = new_last["text"], now
                old_last.setdefault("votes", Counter()).update(new_last.get("votes", Counter()))
                fresh.discard(id(new_last))
                matched[-1] = old_last

        # Old lines that scrolled back into view (in the transcript panel) are not new:
        #  - lines above the first line we already know,
        #  - a line that follows the same line it followed when we sent it (the view is just showing
        #    that part of the meeting again); a genuine repeat like "Yes." comes after something else,
        #  - at the top of the view, a line we sent recently (unless it is one of the newest lines).
        seen: Counter = Counter()
        prev_sig = None
        for pos, item in enumerate(matched):
            sig = (item["name"], _norm(item["text"]))
            seen[sig] += 1
            if id(item) in fresh:
                above_known = first_known is not None and pos < first_known
                same_context = prev_sig is not None and self._pair_count[(prev_sig, sig)] > 0
                top_repeat = (prev_sig is None and seen[sig] <= self._recent_count[sig]
                              and pos < len(matched) - self.TRUSTED_TAIL)
                if above_known or same_context or top_repeat:
                    item["emitted"] = item["text"]
            prev_sig = sig

        events: list[tuple[str, str, str]] = []
        kept = {id(item) for item in matched}
        for old in self.items:  # bubbles that scrolled away or vanished: send what is left of them
            if id(old) not in kept:
                rest = _new_part(old["text"], old["emitted"])
                if rest and _WORD.search(rest):
                    events.append(("final", self._label(old), rest))
                    self._remember(old)
        self.items = matched

        last = len(matched) - 1
        for i, item in enumerate(matched):
            pending = _new_part(item["text"], item["emitted"])
            if not pending:
                continue
            if not _WORD.search(pending):  # only punctuation was added (e.g. a late "?"): nothing new to send
                item["emitted"], item["shown"] = item["text"], ""
                continue
            age = now - item["changed"]
            if age >= STABLE_SECONDS or (age >= SENTENCE_SECONDS and (i < last or pending.endswith(SENTENCE_END))):
                events.append(("final", self._label(item), pending))
                item["emitted"], item["shown"] = item["text"], ""
                self._remember(item)
            elif pending != item["shown"]:
                events.append(("partial", self._label(item), pending))
                item["shown"] = pending
        return events


# ---------------------------------------------------------------------------------------------
# Reading the captions from the Teams window
# ---------------------------------------------------------------------------------------------
user32 = ctypes.windll.user32
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wintypes.HWND


def teams_windows(auto) -> list:
    """Top-level windows showing Teams: a browser window whose active tab is Teams, or the Teams app."""
    found = []
    for w in auto.GetRootControl().GetChildren():
        if TEAMS_TITLE in (w.Name or "") and w.ClassName in ("Chrome_WidgetWin_1", "TeamsWebView"):
            found.append(w)
    return found


def wake_accessibility(auto, window) -> bool:
    """Edge and Chrome build the page's accessibility tree only after a screen-reader-like request.

    Asking "which element is at this point?" over a visible part of the page is such a request.
    Returns False when no part of the window is visible (it is minimized or covered).
    """
    hwnd = window.NativeWindowHandle
    rect = window.BoundingRectangle
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return False
    for fx, fy in ((0.5, 0.5), (0.3, 0.6), (0.7, 0.4), (0.5, 0.85), (0.2, 0.3), (0.8, 0.75), (0.15, 0.85)):
        x, y = int(rect.left + width * fx), int(rect.top + height * fy)
        under = user32.WindowFromPoint(wintypes.POINT(x, y))
        if under and user32.GetAncestor(under, 2) == hwnd:  # GA_ROOT
            auto.ControlFromPoint(x, y)
            return True
    return False


def _get(control, attr: str) -> str:
    """A UI Automation property, or "" if the element vanished (Teams redraws often)."""
    try:
        return getattr(control, attr) or ""
    except Exception:
        return ""


def _first_class(control) -> str:
    parts = _get(control, "ClassName").split()
    return parts[0] if parts else ""


def walk(root, max_depth: int = 250, limit: int = 20000):
    """Depth-first walk that skips elements which disappear while we read them."""
    stack, seen = [(root, 0)], 0
    while stack:
        control, depth = stack.pop()
        yield control, depth
        seen += 1
        if seen >= limit or depth >= max_depth:
            continue
        try:
            children = control.GetChildren()
        except Exception:
            continue
        stack.extend((child, depth + 1) for child in reversed(children))


def _named_ancestor(control, levels: int = 6):
    """The first ancestor with a name (the panel itself, e.g. "Live Captions" or "Transcript")."""
    panel = control
    for _ in range(levels):
        parent = panel.GetParentControl()
        if parent is None:
            break
        panel = parent
        if _get(panel, "Name"):
            break
    return panel


def find_panel(window) -> tuple[str, object] | None:
    """("transcript" | "captions", panel) for a Teams meeting window, or None when neither is open.

    The transcript panel (Teams "Start transcription") is preferred: it always holds the spoken words, and
    typed RTT text too. The captions panel is used otherwise; when an organisation turns live captions
    off, that panel shows only typed RTT (real-time text) messages.
    """
    captions = None
    for control, _depth in walk(window):
        automation_id = _get(control, "AutomationId")
        if automation_id.startswith(TRANSCRIPT_BUTTON_IDS):
            return "transcript", control.GetParentControl()
        if captions is None and automation_id.startswith(CAPTION_BUTTON_IDS):
            captions = _named_ancestor(control)
    return ("captions", captions) if captions is not None else None


def find_caption_panel(window):
    found = find_panel(window)
    return found[1] if found else None


def find_bubbles(panel) -> list:
    found = {cls: [] for cls in BUBBLE_CLASSES}
    for control, _depth in walk(panel, max_depth=40, limit=4000):
        cls = _first_class(control)
        if cls in found:
            found[cls].append(control)
    for cls in BUBBLE_CLASSES:  # prefer the innermost kind when both exist
        if found[cls]:
            return found[cls]
    return []


def bubble_texts(bubble) -> list[str] | None:
    """The texts of one bubble (without time stamps and typing indicators), or None for a notice card."""
    texts = []
    for control, _depth in walk(bubble, max_depth=12, limit=300):
        if _first_class(control) == "fui-Card":
            return None  # Teams notice shown as a card ("RTT has been enabled...")
        if _get(control, "ControlTypeName") == "TextControl":
            text = _get(control, "Name").strip()
            if text and text not in INDICATORS and not TIME_RE.match(text) and (not texts or texts[-1] != text):
                texts.append(text)
    return texts


def read_panel(panel) -> list[tuple[str, str]]:
    """[(speaker name, words)] in screen order.

    A speaker's first line shows their name (and a time); their next lines show only the words, so those
    belong to the last named speaker. A single text with no speaker before it, or one that reads like
    "Transcription has started", is a Teams notice and is skipped.
    """
    items, speaker = [], ""
    for bubble in find_bubbles(panel):
        texts = bubble_texts(bubble)
        if not texts:
            continue
        if len(texts) >= 2:
            speaker, words = texts[0], " ".join(texts[1:])
        elif speaker and not NOTICE_RE.search(texts[0]):
            words = texts[0]
        else:
            continue
        items.append((speaker, words))
    return items


class TeamsCaptionsReader:
    """Polls the Teams captions and reports partial/final lines with the speaker's name."""

    def __init__(
        self,
        on_partial: Callable[[str, str], None],
        on_final: Callable[[str, str], None],
        on_status: Callable[[str, str], None],
        poll_seconds: float = 0.4,
    ):
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = ""

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="teams-captions", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def _status(self, state: str, message: str) -> None:
        if state != self._state:
            self._state = state
            self.on_status(state, message)

    def _locate(self, auto):
        """Return (kind, panel) once captions or the transcript are visible, else None (and say what to do)."""
        windows = teams_windows(auto)
        if not windows:
            self._status("no_teams", "Waiting for your Teams meeting (Teams app, or Teams in Edge/Chrome). "
                                     "If it's in a browser tab, keep that tab selected.")
            return None
        any_visible = False
        for window in windows:
            if wake_accessibility(auto, window):
                any_visible = True
            found = find_panel(window)
            if found is not None:
                return found
        if not any_visible:
            self._status("hidden", "Bring the Teams meeting window to the front once, so the assistant can connect to it.")
        else:
            self._status("no_captions", "In the Teams meeting, start the transcript (More (...) > Record and transcribe > "
                                        "Start transcription), or turn on live captions if your Teams offers them "
                                        "(More (...) > Language and speech).")
        return None

    def _run(self) -> None:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            tracker = CaptionTracker()
            panel = None
            checked = time.monotonic()
            while not self._stop.is_set():
                try:
                    if panel is None:
                        found = self._locate(auto)
                        if found is not None:
                            kind, panel = found
                            self._status(f"connected_{kind}", "Connected to the Teams transcript." if kind == "transcript"
                                         else "Connected to the Teams captions panel. If only typed (RTT) text "
                                              "appears there, live captions are off in your Teams: start the "
                                              "transcript instead (More > Record and transcribe).")
                            checked = time.monotonic()
                    if panel is not None:
                        if not _get(panel, "ControlTypeName"):
                            raise LookupError("captions panel closed")
                        events = tracker.update(read_panel(panel), time.monotonic())
                        for kind, name, text in events:
                            (self.on_final if kind == "final" else self.on_partial)(name, text)
                        if time.monotonic() - checked > 30:
                            # Teams can swap the panel for a new one (e.g. after a layout change): look again.
                            checked = time.monotonic()
                            panel = None
                except Exception as exc:  # the meeting window or captions panel went away
                    if not isinstance(exc, LookupError):
                        print(f"[teams-captions] {type(exc).__name__}: {exc}")
                    panel = None
                    if self._state.startswith("connected"):
                        self._status("lost", "Lost the Teams captions (captions turned off or the meeting ended). "
                                             "Waiting for them to come back...")
                self._stop.wait(self.poll_seconds if panel is not None else 1.5)
