"""The app: wires audio -> speech-to-text -> transcript -> Claude -> window."""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from . import sources, window
from .audio import Activity, AudioSource, list_devices
from .config import (EFFORTS, MODELS, REPLY_LANGUAGES, SESSIONS_DIR, Settings, get_secret, keys_info, keys_status,
                     set_secrets, settings_schema)
from .copilot import Copilot, CopilotError
from .hub import Hub
from .knowledge import KnowledgeBase
from .profiles import Profiles
from .transcript import Transcript, clock

AUDIO_KEYS = {"transcription", "languages", "custom_words", "speaker_device", "mic_device", "capture_mic", "echo_gate"}


class App:
    def __init__(self, demo: bool = False, offline: bool = False):
        self.settings = Settings.load()
        self.hub = Hub()
        self.transcript = Transcript()
        self.knowledge = KnowledgeBase(lambda: self.settings["knowledge_files"])
        self.profiles = Profiles()
        self.copilot = Copilot(self.settings, self.transcript, self.hub.publish, offline=offline, knowledge=self.knowledge)
        self.copilot.auto = self.settings["auto_suggest"]
        self.demo = demo
        self.offline = offline
        self.listening = False
        self.mic_on = True
        self.started_at: float | None = None
        self.topmost = self.settings["window_on_top"]
        self.meeting_started = time.time()
        self.session_path: Path | None = None
        self.summary = ""
        self.quitting = False
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._sources: list[AudioSource] = []
        self._transcribers = []
        self._captions = None
        self._playback = None
        self._screen = None
        self._demo = None
        self._activity = Activity()
        self._last_partial: dict[str, float] = {}
        self._stt_state: dict[str, str] = {}
        self._saved_count = 0

    def start(self) -> None:
        self.copilot.start()
        threading.Thread(target=self._autosave_loop, name="autosave", daemon=True).start()
        if self.settings["auto_listen"]:
            threading.Thread(target=self._auto_listen, name="auto-listen", daemon=True).start()

    def _auto_listen(self) -> None:
        """Settings > 'Start listening as soon as the app opens'. Waits for the window to connect first."""
        time.sleep(2.0)
        if self.quitting or self.listening:
            return
        result = self.start_listening()
        if not result.get("ok"):
            self.hub.publish("notice", {"level": "error", "message": result.get("error", "Could not start listening.")})

    # ---- state for the window -----------------------------------------------------------
    def status(self) -> dict:
        return {
            "listening": self.listening,
            "mic_on": self.mic_on,
            "auto": self.copilot.auto,
            "started_at": self.started_at,
            "demo": self.demo,
            "offline": self.offline,
            "source": "demo" if self.demo else self.settings["transcription"],
            "watch_screen": self.settings["watch_screen"],
            "topmost": self.topmost,
            "keys": keys_status(),
        }

    def publish_status(self) -> None:
        self.hub.publish("status", self.status())

    def snapshot(self) -> dict:
        return {
            "status": self.status(),
            "transcript": [u.to_dict() for u in self.transcript.items()[-400:]],
            "suggestions": self.copilot.history[-30:],
            "notes": list(self.copilot.notes),
            "settings": self.settings.all(),
            "models": {k: v["label"] for k, v in MODELS.items()},
            "reply_languages": REPLY_LANGUAGES,
            "efforts": EFFORTS,
            "cost": self.copilot.cost(),
            "summary": self.summary,
            "knowledge": self.knowledge.status(),
            "schema": settings_schema(),
            "sources": sources.describe(),
            "api_keys": keys_info(),
            "profiles": self.profiles.list(),
            "first_run": self.first_run(),
        }

    def first_run(self) -> bool:
        """True when this looks like a fresh copy: no name and no Claude key yet."""
        return not (self.settings["my_name"].strip() or keys_status()["claude"])

    # ---- events from audio / speech-to-text ---------------------------------------------
    def on_partial(self, speaker: str, text: str, name: str = "") -> None:
        key = f"{speaker}:{name}"
        now = time.monotonic()
        if now - self._last_partial.get(key, 0) >= 0.12:
            self._last_partial[key] = now
            self.hub.publish("partial", {"speaker": speaker, "text": text, "name": name})

    def on_final(self, speaker: str, text: str, lang: str = "", name: str = "") -> None:
        item = self.transcript.add(speaker, text, lang, name)
        self.hub.publish("utterance", item.to_dict())
        self.copilot.poke()

    # ---- events from Teams live captions ------------------------------------------------
    def _speaker_for(self, name: str) -> str:
        """'me' when the caption's speaker name matches your name from Meeting setup."""
        mine = [w for w in re.findall(r"\w+", (self.settings["my_name"] or "").lower()) if len(w) >= 2]
        theirs = set(re.findall(r"\w+", name.lower()))
        return "me" if mine and all(w in theirs for w in mine) else "them"

    def _caption_speaker(self, name: str) -> tuple[str, str]:
        """(speaker, display name). SELF_NAME marks a Live Captions line spoken while the PC was quiet: yours."""
        from .teams_captions import SELF_NAME

        if name == SELF_NAME:
            return "me", ""
        return self._speaker_for(name), name

    def on_caption_partial(self, name: str, text: str) -> None:
        speaker, name = self._caption_speaker(name)
        self.on_level(speaker, -18)
        self.on_partial(speaker, text, name)

    def on_caption_final(self, name: str, text: str) -> None:
        speaker, name = self._caption_speaker(name)
        self.on_level(speaker, -18)
        self.on_final(speaker, text, "", name)

    def on_captions_status(self, state: str, message: str) -> None:
        self.hub.publish("notice", {"level": "info", "message": message})

    def on_level(self, speaker: str, db: float) -> None:
        self.hub.publish("level", {"speaker": speaker, "db": round(db, 1)})

    def on_stt_status(self, speaker: str, state: str, message: str) -> None:
        who = "Others" if speaker == "them" else "Me"
        previous = self._stt_state.get(speaker)
        self._stt_state[speaker] = state
        if state == "connected":
            if previous == "error":
                self.hub.publish("notice", {"level": "info", "message": f"Speech recognition ({who}) reconnected."})
        elif state == "fatal":
            self.hub.publish("notice", {"level": "error", "message": message})
            # Can't stop the recognizer from inside its own callback thread.
            threading.Thread(target=self.stop_listening, daemon=True).start()
        else:
            self.hub.publish("notice", {"level": "error", "message": f"{who}: {message}"})

    # ---- actions ------------------------------------------------------------------------
    def start_listening(self) -> dict:
        from .demo import DemoMeeting

        with self._lock:
            if self.listening:
                return {"ok": True}
            used = []
            if self.demo:
                self._demo = DemoMeeting(self)
                self._demo.start()
                used.append("demo meeting (no real audio)")
            elif self.settings["transcription"] == "teams":
                from .teams_captions import TeamsCaptionsReader

                self._captions = TeamsCaptionsReader(
                    on_partial=self.on_caption_partial,
                    on_final=self.on_caption_final,
                    on_status=self.on_captions_status,
                )
                self._captions.start()
                used.append("Teams transcript or captions")
            elif self.settings["transcription"] == "windows":
                from .audio import PlaybackActivity
                from .windows_captions import WindowsCaptionsReader

                # Watch how loud the PC's output is, so lines spoken while it was quiet can be labelled "Me".
                self._playback = PlaybackActivity(self.settings["speaker_device"])
                if not self._playback.start():
                    self._playback = None
                self._captions = WindowsCaptionsReader(
                    on_partial=self.on_caption_partial,
                    on_final=self.on_caption_final,
                    on_status=self.on_captions_status,
                    voice=self._playback.who if self._playback else None,
                )
                self._captions.start()
                used.append("Windows Live Captions")
            else:
                key, region = get_secret("AZURE_SPEECH_KEY"), get_secret("AZURE_SPEECH_REGION")
                if not (key and region):
                    return {"ok": False, "error": "Azure Speech key or region is missing. Add AZURE_SPEECH_KEY and "
                                                  "AZURE_SPEECH_REGION to the .env file, then restart the app. "
                                                  "To try the app without them, run: start.bat --demo"}
                from .stt import AzureTranscriber

                s = self.settings.all()
                plan = [("them", "speaker", s["speaker_device"])]
                if s["capture_mic"]:
                    plan.append(("me", "mic", s["mic_device"]))
                try:
                    for speaker, kind, device in plan:
                        transcriber = AzureTranscriber(
                            key, region, s["languages"], s["custom_words"],
                            on_partial=lambda text, sp=speaker: self.on_partial(sp, text),
                            on_final=lambda text, lang, sp=speaker: self.on_final(sp, text, lang),
                            on_status=lambda state, msg, sp=speaker: self.on_stt_status(sp, state, msg),
                            name=speaker,
                        )
                        transcriber.start()
                        self._transcribers.append(transcriber)
                        source = AudioSource(
                            kind, device, sink=transcriber.write,
                            on_level=lambda db, sp=speaker: self.on_level(sp, db),
                            activity=self._activity, echo_gate=s["echo_gate"],
                        )
                        source.muted = kind == "mic" and not self.mic_on
                        dev = source.start()
                        self._sources.append(source)
                        used.append(f"{'Others' if speaker == 'them' else 'Me'}: {dev.label}")
                except Exception as exc:
                    self._stop_audio()
                    return {"ok": False, "error": f"Could not start listening: {exc}"}
            self.listening = True
            if self.started_at is None:
                self.started_at = time.time()
            if self.settings["watch_screen"] and not self.demo:
                self._start_screen()
        self.publish_status()
        self.hub.publish("notice", {"level": "info", "message": "Listening. " + " | ".join(used)})
        return {"ok": True}

    def _stop_audio(self) -> None:
        for source in self._sources:
            source.stop()
        for transcriber in self._transcribers:
            transcriber.stop()
        self._sources, self._transcribers = [], []
        if self._captions is not None:
            self._captions.stop()
            self._captions = None
        if self._playback is not None:
            self._playback.stop()
            self._playback = None
        self._stop_screen()
        if self._demo is not None:
            self._demo.stop()
            self._demo = None

    def stop_listening(self) -> dict:
        with self._lock:
            if not self.listening:
                return {"ok": True}
            self._stop_audio()
            self.listening = False
        path = self.save_session()
        self.publish_status()
        for speaker in ("them", "me"):
            self.hub.publish("level", {"speaker": speaker, "db": -120})
        if path:
            self.hub.publish("notice", {"level": "info", "message": f"Stopped. Transcript saved to sessions\\{path.name}"})
        return {"ok": True}

    def set_mic(self, on: bool) -> dict:
        self.mic_on = bool(on)
        for source in self._sources:
            if source.kind == "mic":
                source.muted = not self.mic_on
        self.publish_status()
        return {"ok": True}

    def set_auto(self, on: bool) -> dict:
        self.copilot.auto = bool(on)
        self.settings.update({"auto_suggest": self.copilot.auto})
        self.hub.publish("settings", self.settings.all())
        self.publish_status()
        return {"ok": True}

    # ---- shared screen --------------------------------------------------------------------
    def _start_screen(self) -> None:
        if self._screen is not None:
            return
        from .screen import ScreenWatcher

        self._screen = ScreenWatcher(
            describe=self.copilot.describe_screen,
            on_screen=self.on_screen,
            on_status=lambda state, message: self.hub.publish("notice", {"level": "info", "message": message}),
        )
        self._screen.start()

    def _stop_screen(self) -> None:
        if self._screen is not None:
            self._screen.stop()
            self._screen = None

    def on_screen(self, text: str) -> None:
        item = self.transcript.add("screen", text, "", "Shared screen")
        self.hub.publish("utterance", item.to_dict())
        self.copilot.poke()

    def set_watch_screen(self, on: bool) -> dict:
        self.settings.update({"watch_screen": bool(on)})
        if self.listening and not self.demo:
            self._start_screen() if on else self._stop_screen()
        self.publish_status()
        return {"ok": True}

    def set_topmost(self, on: bool) -> dict:
        self.topmost = bool(on)
        found = window.set_topmost(self.topmost)
        self.publish_status()
        return {"ok": True, "found": found}

    def update_settings(self, changes: dict) -> dict:
        try:
            changed = self.settings.update(changes)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        if "window_on_top" in changed:
            self.set_topmost(changed["window_on_top"])
        if "auto_suggest" in changed:  # the same switch as the Auto button
            self.copilot.auto = changed["auto_suggest"]
            self.publish_status()
        if self.listening and AUDIO_KEYS & set(changed):
            self.hub.publish("notice", {"level": "info", "message": "Press Stop, then Start, to apply the audio/language changes."})
        self.hub.publish("settings", self.settings.all())
        if "knowledge_files" in changed:
            self.hub.publish("knowledge", self.knowledge.status())
        return {"ok": True, "changed": sorted(changed)}

    def knowledge_info(self, reload: bool = False) -> dict:
        """Knowledge status for the window; reload=True reads every file again."""
        status = self.knowledge.status(reload=reload)
        self.hub.publish("knowledge", status)
        return {"ok": True, "knowledge": status}

    # ---- setup helpers for the window ---------------------------------------------------
    def check_source(self, source: str = "") -> dict:
        """Is the chosen meeting-text source ready right now? Drives the Check button and the setup guide."""
        source = source or self.settings["transcription"]
        if self.demo:
            return {"ok": True, "check": {"source": source, "state": "ready", "headline": "Demo meeting",
                                          "detail": "The app is running a scripted meeting; no real source is used.",
                                          "steps": []}}
        return {"ok": True, "check": sources.check(source)}

    def set_api_keys(self, changes: dict) -> dict:
        """Save keys into .env from the window, so nobody has to edit a file by hand."""
        wanted = {name: changes[name] for name in ("ANTHROPIC_API_KEY", "AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION")
                  if name in changes and changes[name] is not None}
        if not wanted:
            return {"ok": False, "error": "Nothing to save."}
        try:
            changed = set_secrets(wanted)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"Could not save the keys: {exc}"}
        if "ANTHROPIC_API_KEY" in changed:
            self.copilot.unblock()
        self.hub.publish("api_keys", keys_info())
        self.publish_status()
        return {"ok": True, "changed": changed, "api_keys": keys_info()}

    def test_key(self) -> dict:
        """One tiny Claude request, to prove the key and the model work."""
        if self.offline:
            return {"ok": False, "error": "This copy runs with --offline, so it never calls Claude."}
        try:
            reply = self.copilot.test()
        except CopilotError as exc:
            return {"ok": False, "error": str(exc)}
        self.copilot.unblock()
        return {"ok": True, "text": reply, "model": self.settings["model"]}

    def pick_knowledge(self, kind: str = "files") -> dict:
        """Open a Windows file or folder picker and add what was chosen to the knowledge list."""
        from . import picker

        try:
            picked = picker.pick(kind if kind in ("files", "folder") else "files")
        except (RuntimeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not picked:
            return {"ok": True, "added": [], "cancelled": True}
        paths = list(self.settings["knowledge_files"])
        added = [path for path in picked if path not in paths]
        if added:
            self.update_settings({"knowledge_files": paths + added})
        return {"ok": True, "added": added}

    # ---- saved meeting setups -------------------------------------------------------------
    def profile_save(self, name: str) -> dict:
        try:
            saved = self.profiles.save(name, self.settings)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        self.hub.publish("profiles", self.profiles.list())
        return {"ok": True, "name": saved, "profiles": self.profiles.list()}

    def profile_load(self, name: str) -> dict:
        try:
            values = self.profiles.load(name)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        result = self.update_settings(values)
        if not result.get("ok"):
            return result
        self.hub.publish("notice", {"level": "info", "message": f"Loaded the setup \"{name}\"."})
        return {"ok": True, "name": name, "changed": result.get("changed", [])}

    def profile_delete(self, name: str) -> dict:
        if not self.profiles.delete(name):
            return {"ok": False, "error": f"No saved setup called {name!r}."}
        self.hub.publish("profiles", self.profiles.list())
        return {"ok": True, "profiles": self.profiles.list()}

    # ---- passing the app on -----------------------------------------------------------------
    def share_copy(self, include_knowledge: bool = False) -> dict:
        from . import share

        try:
            result = share.make_share_copy(include_knowledge=bool(include_knowledge))
        except (OSError, RuntimeError) as exc:
            return {"ok": False, "error": f"Could not make the copy: {exc}"}
        print(f"[share] wrote {result['path']} ({result['files']} files)")
        return {"ok": True, "share": result}

    def open_target(self, target: str) -> dict:
        """Open one of our own files or folders in Explorer. Only the paths listed here."""
        from .config import ENV_PATH, ROOT

        SESSIONS_DIR.mkdir(exist_ok=True)
        choices = {
            "sessions": SESSIONS_DIR,
            "folder": ROOT,
            "readme": ROOT / "README.md",
            "env": ENV_PATH,
            "meeting": self.session_path or SESSIONS_DIR,
        }
        path = choices.get(target)
        if path is None:
            return {"ok": False, "error": f"Unknown target: {target}"}
        if not path.exists():
            return {"ok": False, "error": f"{path.name} does not exist yet."}
        try:
            os.startfile(path)  # noqa: S606 - only the paths listed above
        except OSError as exc:
            return {"ok": False, "error": f"Windows could not open {path.name}: {exc}"}
        return {"ok": True, "path": str(path)}

    def devices(self) -> dict:
        try:
            found = list_devices()
        except Exception as exc:
            return {"ok": False, "error": f"Could not list audio devices: {exc}"}
        return {"ok": True, "speakers": [d.to_dict() for d in found["speakers"]], "mics": [d.to_dict() for d in found["mics"]]}

    def ask(self, question: str) -> dict:
        question = question.strip()
        if not question:
            return {"ok": False, "error": "Type a question first."}
        try:
            return {"ok": True, "text": self.copilot.ask(question[:2000])}
        except CopilotError as exc:
            return {"ok": False, "error": str(exc)}

    def summarize(self) -> dict:
        try:
            text = self.copilot.summarize()
        except CopilotError as exc:
            return {"ok": False, "error": str(exc)}
        self.summary = text
        self.save_session()
        return {"ok": True, "text": text}

    def new_meeting(self) -> dict:
        path = self.save_session()
        self.transcript.clear()
        self.copilot.reset()
        self.summary = ""
        self.meeting_started = time.time()
        self.session_path = None
        self._saved_count = 0
        self.started_at = time.time() if self.listening else None
        self.hub.publish("reset", self.snapshot())
        return {"ok": True, "saved": path.name if path else None}

    def save_session(self) -> Path | None:
        with self._save_lock:  # autosave, Stop and Summary can all save
            return self._save_session()

    def _save_session(self) -> Path | None:
        items = self.transcript.items()
        if not items and not self.summary:
            return None
        SESSIONS_DIR.mkdir(exist_ok=True)
        if self.session_path is None:
            stamp = time.strftime("%Y-%m-%d_%H%M", time.localtime(self.meeting_started))
            self.session_path = SESSIONS_DIR / f"{stamp}_meeting.md"
        s = self.settings.all()
        out = [f"# Meeting {time.strftime('%Y-%m-%d %H:%M', time.localtime(self.meeting_started))}", ""]
        if s["meeting_notes"].strip():
            out += ["## My notes", "", s["meeting_notes"].strip(), ""]
        if self.summary:
            # Push Claude's own headings one level down so they nest under ours.
            out += ["## Summary (by Claude)", "", re.sub(r"^(#{1,5})(?=\s)", r"#\1", self.summary, flags=re.M), ""]
        if self.copilot.notes:
            out += ["## Notes captured during the meeting", ""] + [f"- {n}" for n in reversed(self.copilot.notes)] + [""]
        out += ["## Transcript", ""]
        out += [f"- **{clock(u.t)} {'Me' if u.speaker == 'me' else 'Others'}:** {u.text}" for u in items]
        tmp = self.session_path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
        os.replace(tmp, self.session_path)
        self._saved_count = len(items)
        return self.session_path

    def _autosave_loop(self) -> None:
        while not self.quitting:
            time.sleep(60)
            if len(self.transcript) != self._saved_count:
                try:
                    self.save_session()
                except OSError as exc:
                    print(f"[autosave] {exc}")

    def shutdown(self) -> None:
        if self.quitting:
            return
        self.quitting = True
        try:
            self.stop_listening()
            self.save_session()
        finally:
            self.copilot.stop()
