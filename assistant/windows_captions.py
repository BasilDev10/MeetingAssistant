"""Read Windows 11 Live Captions (Win + Ctrl + L) through UI Automation.

Live Captions turns any sound the PC plays into text, on the device. It works with every meeting app and needs
nothing from the meeting organiser. It doesn't know who is speaking, so every line is reported without a name
(the window shows it as "Others"). The caption bar holds a rolling block of recent text; it is split into
sentences and fed to the same CaptionTracker the Teams reader uses.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Callable

from .teams_captions import CaptionTracker, _get, walk

WINDOW_CLASS = "LiveCaptionsDesktopWindow"
TEXT_ID = "CaptionsTextBlock"  # the caption text; only exists once something has been captioned
READY_ID = "ReadyToCaptionTextBlock"  # "Ready to show live captions in English (United States)"
SETUP_ID = "SettingUpLiveCaptionsTextBlock"  # shown while it downloads its speech files
WELCOME_ID = "PrivacyInfoTitleTextBlock"  # first-run prompt; its texts stay in the tree afterwards
WATCHED_IDS = (TEXT_ID, READY_ID, SETUP_ID, WELCOME_ID)
EXE = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "LiveCaptions.exe")
_SENTENCE_BREAK = re.compile(r"(?<=[.?!\u061f\u2026])\s+|\n+")
_PLACEHOLDER = re.compile(r"^ready to caption", re.IGNORECASE)


def split_sentences(text: str) -> list[str]:
    """The caption block as sentences; the last one may still be growing."""
    return [s.strip() for s in _SENTENCE_BREAK.split(text or "") if s.strip() and not _PLACEHOLDER.match(s.strip())]


class WindowsCaptionsReader:
    """Polls the Live Captions bar and reports partial/final lines (speaker name always "")."""

    def __init__(
        self,
        on_partial: Callable[[str, str], None],
        on_final: Callable[[str, str], None],
        on_status: Callable[[str, str], None],
        poll_seconds: float = 0.4,
        launch: bool = True,
        voice: Callable[[], str | None] | None = None,
    ):
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status
        self.poll_seconds = poll_seconds
        self.launch = launch
        self.voice = voice  # PlaybackActivity.who: lines spoken while the PC was quiet are the user's
        self._launched_at: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = ""

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="windows-captions", daemon=True)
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

    @staticmethod
    def _elements(window) -> dict:
        found = {}
        for control, _depth in walk(window, max_depth=25, limit=800):
            automation_id = _get(control, "AutomationId")
            if automation_id in WATCHED_IDS:
                found.setdefault(automation_id, control)
        return found

    def _locate(self, auto):
        """The Live Captions window once it is ready to caption, else None (and say what to do)."""
        window = next((w for w in auto.GetRootControl().GetChildren() if _get(w, "ClassName") == WINDOW_CLASS), None)
        if window is None:
            now = time.monotonic()
            if self.launch and self._launched_at is None and os.path.exists(EXE):
                self._launched_at = now  # open it once; after that, leave it to the user
                subprocess.Popen([EXE], close_fds=True)
                self._status("starting", "Starting Windows Live Captions...")
            elif self._launched_at is None or now - self._launched_at > 15:
                self._status("not_running", "Open Windows Live Captions: press Win + Ctrl + L.")
            return None
        found = self._elements(window)
        if TEXT_ID in found or READY_ID in found:
            return window
        if SETUP_ID in found:
            self._status("setting_up", "Windows Live Captions is still setting up: it downloads its speech files once. "
                                       "If that never finishes, see Troubleshooting in the README.")
        elif WELCOME_ID in found:
            self._status("welcome", "Windows Live Captions is waiting for your OK: click 'Yes, continue' in its bar.")
        else:
            self._status("no_text", "Windows Live Captions is open but not ready to caption yet.")
        return None

    def _run(self) -> None:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            tracker = CaptionTracker()
            window = None
            while not self._stop.is_set():
                try:
                    if window is None:
                        window = self._locate(auto)
                        if window is not None:
                            self._status("connected", "Connected to Windows Live Captions. It captions everything "
                                                      "your PC plays; all speakers show as Others.")
                    if window is not None:
                        found = self._elements(window)
                        if TEXT_ID not in found and READY_ID not in found:
                            raise LookupError("Live Captions closed or not ready")
                        text = _get(found[TEXT_ID], "Name") if TEXT_ID in found else ""  # no text until someone speaks
                        snapshot = [("", sentence) for sentence in split_sentences(text)]
                        for kind, name, line in tracker.update(snapshot, time.monotonic(), voice=self.voice):
                            (self.on_final if kind == "final" else self.on_partial)(name, line)
                except Exception as exc:  # the window closed or was rebuilt
                    if not isinstance(exc, LookupError):
                        print(f"[windows-captions] {type(exc).__name__}: {exc}")
                    window = None
                    if self._state == "connected":
                        self._status("lost", "Windows Live Captions was closed. Waiting for it (Win + Ctrl + L)...")
                self._stop.wait(self.poll_seconds if window is not None else 1.5)
