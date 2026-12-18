"""Where the meeting text comes from: what each source needs, and whether it is ready right now.

One place describes the three sources, so the window, the settings and the setup guide all say the same
thing. `check()` looks at the PC and answers "can I start listening now?" with the exact next step.
"""
from __future__ import annotations

import os

from .config import get_secret

# A check result's state:
#   ready    - press Start listening, it will work
#   action   - it can work, but you have to do one thing first (open the meeting, start the transcript...)
#   blocked  - something is missing that a key or an install has to fix
#   unknown  - the check itself could not run

SOURCES: list[dict] = [
    {
        "id": "teams",
        "name": "Teams transcript or live captions",
        "short": "Teams",
        "cost": "Free",
        "works_with": "The Teams app, or Teams in Edge / Chrome",
        "needs": "Transcription or live captions turned on in the meeting",
        "summary": "Teams turns the speech into text; the assistant reads it from your own Teams window. "
                   "Lines come with the speaker's name, and nothing is recorded.",
        "best_for": "Meetings you host in Teams. The best choice when you can start the transcript.",
        "names": True,
        "steps": [
            "Open the Teams meeting on this PC (the app, or a selected tab in Edge / Chrome).",
            "In the meeting: More (...) > Record and transcribe > Start transcription. "
            "Everyone sees that transcription started.",
            "No transcription allowed? More (...) > Language and speech > Show live captions. Only you see those.",
            "Put your name as shown in Teams under Meeting setup, so your own lines show as Me.",
        ],
    },
    {
        "id": "windows",
        "name": "Windows Live Captions",
        "short": "Windows",
        "cost": "Free",
        "works_with": "Any meeting app, any organizer",
        "needs": "Windows 11 Live Captions with its speech pack",
        "summary": "Windows 11 captions every sound your PC plays, on the PC itself. It works in any meeting, "
                   "even when you are not the organizer, but it does not know who is speaking.",
        "best_for": "Someone else's meeting, or when your Teams has captions turned off.",
        "names": False,
        "steps": [
            "Press Win + Ctrl + L to open the Live Captions bar (the first time, click 'Yes, continue').",
            "Let it finish downloading its speech pack once; after that it runs offline.",
            "To have your own voice captioned too: gear > Preferences > Include microphone audio, "
            "then close the bar with its X and reopen it with Win + Ctrl + L.",
        ],
    },
    {
        "id": "azure",
        "name": "Azure Speech",
        "short": "Azure",
        "cost": "Paid per hour of audio",
        "works_with": "Any meeting app",
        "needs": "An Azure Speech key and region",
        "summary": "The assistant listens to your speakers and microphone and sends the audio to Azure Speech. "
                   "Use it only when neither free source works.",
        "best_for": "Meetings outside Teams where Windows Live Captions is not available.",
        "names": False,
        "steps": [
            "Create a Speech resource in the Azure portal (pricing tier Standard S0).",
            "Copy KEY 1 and the region code, and paste them under Settings > Keys.",
            "Pick the speaker/headset the meeting plays through, and your microphone, under Settings.",
        ],
    },
]

BY_ID = {s["id"]: s for s in SOURCES}


def describe() -> list[dict]:
    """The source catalogue for the window (settings and the setup guide)."""
    return [dict(s) for s in SOURCES]


def options() -> list[dict]:
    """The choices for the 'meeting text comes from' setting."""
    return [{"value": s["id"], "label": f"{s['name']} ({s['cost'].lower()})"} for s in SOURCES]


def _result(source: str, state: str, headline: str, detail: str = "", steps: list[str] | None = None) -> dict:
    return {
        "source": source,
        "state": state,
        "headline": headline,
        "detail": detail,
        "steps": steps if steps is not None else BY_ID[source]["steps"],
    }


# ---- the three checks ---------------------------------------------------------------------------
def _check_teams() -> dict:
    from .teams_captions import find_panel, teams_windows, wake_accessibility

    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        windows = teams_windows(auto)
        if not windows:
            return _result("teams", "action", "No Teams window found",
                           "Open the Teams meeting on this PC. If Teams runs in a browser, keep its tab selected.")
        visible = False
        for window in windows:
            if wake_accessibility(auto, window):
                visible = True
            found = find_panel(window)
            if found is not None:
                kind = found[0]
                if kind == "transcript":
                    return _result("teams", "ready", "Ready: the Teams transcript is open",
                                   "Press Start listening. Lines come with the speaker's name.", steps=[])
                return _result("teams", "ready", "Ready: the Teams captions panel is open",
                               "Press Start listening. If only typed (RTT) text appears there, live captions are "
                               "off in your Teams: start the transcript instead.", steps=[])
        if not visible:
            return _result("teams", "action", "The Teams window is hidden",
                           "Bring the Teams meeting to the front once, so the assistant can connect to it. "
                           "After that it may be covered again.")
        return _result("teams", "action", "Teams is open, but no transcript or captions",
                       "In the meeting start the transcript (More (...) > Record and transcribe), or turn on "
                       "live captions (More (...) > Language and speech).")


def _check_windows() -> dict:
    from .windows_captions import EXE, READY_ID, SETUP_ID, TEXT_ID, WELCOME_ID, WINDOW_CLASS, WindowsCaptionsReader

    import uiautomation as auto

    if not os.path.exists(EXE):
        return _result("windows", "blocked", "Windows Live Captions was not found on this PC",
                       "It is part of Windows 11. On Windows 10 use the Teams transcript or Azure Speech instead.")
    with auto.UIAutomationInitializerInThread():
        from .teams_captions import _get

        window = next((w for w in auto.GetRootControl().GetChildren() if _get(w, "ClassName") == WINDOW_CLASS), None)
        if window is None:
            return _result("windows", "action", "The Live Captions bar is not open",
                           "Press Win + Ctrl + L, or just press Start listening: the assistant opens it for you.")
        found = WindowsCaptionsReader._elements(window)
        if TEXT_ID in found or READY_ID in found:
            return _result("windows", "ready", "Ready: Windows Live Captions is running",
                           "Press Start listening. Everything your PC plays is captioned, so other people show "
                           "as Others.", steps=[])
        if SETUP_ID in found:
            return _result("windows", "action", "Live Captions is still setting up",
                           "It downloads its speech pack once. If that never finishes, see Troubleshooting in the "
                           "README: on some company networks the download needs another network once.")
        if WELCOME_ID in found:
            return _result("windows", "action", "Live Captions is waiting for your OK",
                           "Click 'Yes, continue' in the Live Captions bar.")
        return _result("windows", "action", "Live Captions is open but not ready yet",
                       "Give it a moment, or close it with its X and reopen it with Win + Ctrl + L.")


def _check_azure() -> dict:
    key, region = get_secret("AZURE_SPEECH_KEY"), get_secret("AZURE_SPEECH_REGION")
    if not key or not region:
        missing = "key and region" if not key and not region else ("key" if not key else "region")
        return _result("azure", "blocked", f"Azure Speech {missing} missing",
                       "Paste them under Settings > Keys. Without them, use one of the two free sources.")
    return _result("azure", "ready", "Ready: an Azure Speech key is set",
                   "Press Start listening. Check the speaker and microphone below if nothing is recognised.",
                   steps=[])


_CHECKS = {"teams": _check_teams, "windows": _check_windows, "azure": _check_azure}


def check(source: str) -> dict:
    """Can we start listening with this source right now? Never raises."""
    if source not in _CHECKS:
        return _result("teams", "unknown", f"Unknown source: {source}")
    try:
        return _CHECKS[source]()
    except ImportError:
        return _result(source, "blocked", "A needed package is missing",
                       "Run setup.bat again to install the packages.")
    except Exception as exc:  # a window closed mid-check, COM hiccup, ...
        return _result(source, "unknown", "Could not check this source now",
                       f"{type(exc).__name__}: {exc}. Press Start listening to try it anyway.")


def recommend() -> dict:
    """The source that would work right now, for the setup guide. Teams first (free, with names)."""
    for source in ("teams", "windows"):
        result = check(source)
        if result["state"] == "ready":
            return result
    return check("teams")
