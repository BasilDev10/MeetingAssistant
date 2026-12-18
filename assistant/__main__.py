"""Start Meeting Assistant.

    start.bat                 normal use (listens to your meeting)
    start.bat --demo          a scripted meeting, no audio or Azure needed (still uses Claude)
    start.bat --demo --offline   preview the window only; no Claude calls either
    start.bat --check         check everything at once: keys, packages, meeting text sources
    start.bat --share         make a zip of the app to pass on, with nothing personal in it
    start.bat --list-devices  show speakers and microphones
    start.bat --test-audio    show live volume levels for speaker and mic
    start.bat --test-azure    say something; check Azure speech-to-text works
    start.bat --test-claude   check your Claude API key works
"""
from __future__ import annotations

import argparse
import sys
import time


def _use_windows_certificates() -> None:
    # Company networks often inspect HTTPS with their own certificate; trust the Windows store.
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:
        pass


def _list_devices() -> int:
    from .audio import list_devices

    found = list_devices()
    for title, key in (("Speakers / headsets (what others say)", "speakers"), ("Microphones (what you say)", "mics")):
        print(title)
        for dev in found[key]:
            star = "*" if dev.is_default else " "
            print(f"  {star} {dev.label}   ({dev.rate} Hz, {dev.channels} ch)")
    print("* = Windows default. Pick another device in the app's Settings if Teams uses a different one.")
    return 0


def _test_claude() -> int:
    from .config import Settings
    from .copilot import Copilot, CopilotError
    from .transcript import Transcript

    settings = Settings.load()
    copilot = Copilot(settings, Transcript(), publish=lambda event, data: None)
    print(f"Asking {settings['model']} for a test reply...")
    started = time.time()
    try:
        reply = copilot.test()
    except CopilotError as exc:
        print(f"FAILED: {exc}")
        return 1
    print(f"OK in {time.time() - started:.1f}s: {reply}")
    return 0


def _test_azure(seconds: int = 20) -> int:
    from .audio import AudioSource
    from .config import Settings, get_secret
    from .stt import AzureTranscriber

    key, region = get_secret("AZURE_SPEECH_KEY"), get_secret("AZURE_SPEECH_REGION")
    if not (key and region):
        print("FAILED: add AZURE_SPEECH_KEY and AZURE_SPEECH_REGION to the .env file.")
        return 1
    settings = Settings.load()
    heard = []
    transcriber = AzureTranscriber(
        key, region, settings["languages"], settings["custom_words"],
        on_partial=lambda text: print(f"  ... {text}", end="\r"),
        on_final=lambda text, lang: (heard.append(text), print(f"  [{lang}] {text}" + " " * 20)),
        on_status=lambda state, msg: print(f"  ({state}) {msg}"),
        name="test",
    )
    transcriber.start()
    mic = AudioSource("mic", settings["mic_device"], sink=transcriber.write)
    dev = mic.start()
    print(f"Listening on {dev.label} for {seconds} seconds. Say something in {', '.join(settings['languages'])}...")
    try:
        time.sleep(seconds)
    finally:
        mic.stop()
        transcriber.stop()
    print("OK" if heard else "Nothing recognized. Check the mic (start.bat --test-audio) and the key/region.")
    return 0 if heard else 1


def _check() -> int:
    """One readable report: packages, keys, and whether each meeting-text source is ready now."""
    from . import sources
    from .config import Settings, keys_info

    settings = Settings.load()
    marks = {"ready": "OK  ", "action": "TODO", "blocked": "MISS", "unknown": "??  "}
    print("Meeting Assistant - check\n")

    print("Packages")
    for module, why in (("anthropic", "Claude"), ("uiautomation", "Teams and Windows captions"),
                        ("PIL", "shared screen"), ("pyaudiowpatch", "Azure Speech and the 'Me' check"),
                        ("azure.cognitiveservices.speech", "Azure Speech")):
        try:
            __import__(module)
            print(f"  OK   {module} ({why})")
        except ImportError:
            print(f"  MISS {module} ({why}) - run setup.bat")

    print("\nKeys (.env)")
    for key in keys_info():
        if key["set"]:
            print(f"  OK   {key['label']}: {key['masked']}")
        else:
            print(f"  --   {key['label']}: not set")

    print("\nMeeting text sources")
    chosen = settings["transcription"]
    for source in sources.describe():
        result = sources.check(source["id"])
        star = " <- chosen in settings" if source["id"] == chosen else ""
        print(f"  {marks.get(result['state'], '??  ')} {source['name']}{star}")
        print(f"       {result['headline']}. {result['detail']}".rstrip())

    print(f"\nModel: {settings['model']}, effort {settings['effort']}. "
          f"Run start.bat --test-claude to make a real request.")
    return 0


def _share() -> int:
    from . import share

    result = share.make_share_copy()
    print(f"Wrote {result['path']}  ({result['files']} files, {result['bytes'] / 1024:.0f} KB)\n")
    print("Left out on purpose:")
    for item in result["left_out"]:
        print(f"  - {item}")
    print("\nNext:")
    for step in result["next_steps"]:
        print(f"  - {step}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="start.bat", description="Meeting Assistant")
    parser.add_argument("--demo", action="store_true", help="play a scripted meeting instead of real audio")
    parser.add_argument("--offline", action="store_true", help="don't call Claude; show canned suggestions")
    parser.add_argument("--no-window", action="store_true", help="don't open the window; just print the address")
    parser.add_argument("--port", type=int, help="local port for the window (default from settings.json)")
    parser.add_argument("--list-devices", action="store_true", help="list speakers and microphones")
    parser.add_argument("--test-audio", nargs="?", const=10, type=float, metavar="SECONDS", help="show audio levels")
    parser.add_argument("--test-azure", action="store_true", help="check Azure speech-to-text with your mic")
    parser.add_argument("--test-claude", action="store_true", help="check your Claude API key")
    parser.add_argument("--check", action="store_true", help="check keys, packages and the meeting text sources")
    parser.add_argument("--share", action="store_true", help="make a zip of the app to pass on (no personal data)")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _use_windows_certificates()

    if args.list_devices:
        return _list_devices()
    if args.test_audio:
        from .audio import test_levels
        from .config import Settings

        s = Settings.load()
        test_levels(args.test_audio, s["speaker_device"], s["mic_device"])
        return 0
    if args.test_claude:
        return _test_claude()
    if args.test_azure:
        return _test_azure()
    if args.check:
        return _check()
    if args.share:
        return _share()

    from . import window
    from .app import App
    from .config import EDGE_PROFILE_DIR, UI_DIR
    from .server import make_server

    app = App(demo=args.demo, offline=args.offline)
    server = make_server(app, args.port or app.settings["port"])
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    app.start()
    mode = " (demo meeting)" if args.demo else ""
    mode += " (offline: no Claude calls)" if args.offline else ""
    print(f"Meeting Assistant is running{mode}: {url}")
    print("Keep this window open while you use the app. Close it (or press Ctrl+C) to quit.")
    if not args.no_window:
        window.open_window(url, EDGE_PROFILE_DIR)
        window.keep_on_top(wanted=lambda: app.topmost, stop=lambda: app.quitting)
        window.keep_icon(UI_DIR / "icon.ico", stop=lambda: app.quitting)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping...")
    finally:
        app.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
