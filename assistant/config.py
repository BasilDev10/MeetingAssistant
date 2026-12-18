"""Settings (settings.json) and secrets (.env) for Meeting Assistant."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
ENV_EXAMPLE_PATH = ROOT / ".env.example"
SETTINGS_PATH = ROOT / "settings.json"
PROFILES_PATH = ROOT / "profiles.json"
SESSIONS_DIR = ROOT / "sessions"
UI_DIR = ROOT / "ui"
EDGE_PROFILE_DIR = ROOT / ".edge-profile"

# Approximate prices in USD per million tokens: input, output, cache read, cache write.
# Used only for the cost estimate shown in the window. Check current prices on anthropic.com.
MODELS = {
    "claude-opus-5-5": {"label": "Claude Opus 5.5 (best quality)", "price": (4.00, 20.00, 0.20, 5.00)},
    "claude-sonnet-5-5": {"label": "Claude Sonnet 5.5 (faster, cheaper)", "price": (2.00, 10.00, 0.10, 2.50)},
    "claude-haiku-5-5": {"label": "Claude Haiku 5.5 (fastest, cheapest)", "price": (0.10, 0.50, 0.01, 0.125)},
}
# Models that support the server-side refusal fallback.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}

REPLY_LANGUAGES = ["auto", "English", "Arabic"]
EFFORTS = ["low", "medium", "high"]
# Where the meeting text comes from: Teams' transcript/captions (free), Windows Live Captions (free, any meeting
# app, on the device), or Azure Speech from the audio.
TRANSCRIPTION_SOURCES = ["teams", "windows", "azure"]

DEFAULT_SETTINGS: dict = {
    # About you and this meeting (sent to Claude with every request)
    "my_name": "",
    "my_role": "",
    "meeting_notes": "",
    "reply_language": "auto",
    "knowledge_files": [],  # .md/.txt files or folders Claude gets as reference (see assistant/knowledge.py)
    # Speech to text
    "transcription": "teams",
    "languages": ["en-US", "ar-SA"],
    "custom_words": [],
    "speaker_device": "",  # "" = Windows default output device
    "mic_device": "",  # "" = Windows default microphone
    "capture_mic": True,
    "echo_gate": True,
    "watch_screen": False,  # describe what is shared on screen in the Teams meeting (pictures go to Claude)
    # Claude
    "model": "claude-opus-5-5",
    "effort": "low",
    "suggest_every_seconds": 20,
    "max_transcript_chars": 120000,
    # Window and comfort
    "window_on_top": True,
    "theme": "system",
    "text_size": 100,
    "auto_suggest": True,
    "auto_listen": False,
    "port": 8765,
}

THEMES = ["system", "light", "dark"]

_LOCALE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2,4}$")


def load_env(path: Path = ENV_PATH) -> dict[str, str]:
    """Read KEY=VALUE lines from .env (no extra packages needed)."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def get_secret(name: str) -> str:
    """A value from .env first, then from the environment."""
    return load_env().get(name, "") or os.environ.get(name, "")


def keys_status() -> dict[str, bool]:
    return {
        "claude": bool(get_secret("ANTHROPIC_API_KEY")),
        "azure": bool(get_secret("AZURE_SPEECH_KEY") and get_secret("AZURE_SPEECH_REGION")),
    }


def _as_list(value) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n;]", value)
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for item in value:
        item = str(item).strip()
        if item and item not in out:
            out.append(item)
    return out


def _clean(key: str, value, current):
    """Validate one setting; return the cleaned value or raise ValueError."""
    if key in ("my_name", "my_role", "speaker_device", "mic_device"):
        return str(value).strip()[:300]
    if key == "meeting_notes":
        return str(value)[:20000]
    if key == "reply_language":
        if value not in REPLY_LANGUAGES:
            raise ValueError(f"reply_language must be one of {REPLY_LANGUAGES}")
        return value
    if key == "transcription":
        if value not in TRANSCRIPTION_SOURCES:
            raise ValueError(f"transcription must be one of {TRANSCRIPTION_SOURCES}")
        return value
    if key == "languages":
        langs = _as_list(value)
        bad = [x for x in langs if not _LOCALE_RE.match(x)]
        if bad or not langs:
            raise ValueError("Languages must look like en-US, ar-SA (1 to 10 of them).")
        return langs[:10]
    if key == "custom_words":
        return _as_list(value)[:200]
    if key == "knowledge_files":
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            raise ValueError("knowledge_files must be a list of file or folder paths")
        paths = []
        for item in value:  # not split on commas: paths may contain them
            path = str(item).strip().strip('"').strip()
            if path and path not in paths:
                paths.append(path)
        return paths[:50]
    if key in ("capture_mic", "echo_gate", "window_on_top", "watch_screen", "auto_suggest", "auto_listen"):
        return bool(value)
    if key == "theme":
        if value not in THEMES:
            raise ValueError(f"theme must be one of {THEMES}")
        return value
    if key == "text_size":
        return max(85, min(140, int(value)))
    if key == "model":
        if value not in MODELS:
            raise ValueError(f"model must be one of {list(MODELS)}")
        return value
    if key == "effort":
        if value not in EFFORTS:
            raise ValueError(f"effort must be one of {EFFORTS}")
        return value
    if key == "suggest_every_seconds":
        return max(8, min(300, int(value)))
    if key == "max_transcript_chars":
        return max(20000, min(600000, int(value)))
    if key == "port":
        return max(1024, min(65535, int(value)))
    return current


class Settings:
    """Thread-safe settings stored in settings.json."""

    def __init__(self, data: dict):
        self._lock = threading.Lock()
        self._data = data

    @classmethod
    def load(cls, path: Path = SETTINGS_PATH) -> "Settings":
        data = copy.deepcopy(DEFAULT_SETTINGS)
        if path.exists():
            try:
                saved = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"[settings] Could not read {path.name} ({exc}); using defaults.")
                saved = {}
            for key, value in saved.items():
                if key in data:
                    try:
                        data[key] = _clean(key, value, data[key])
                    except (ValueError, TypeError):
                        print(f"[settings] Ignoring invalid value for {key!r}.")
        settings = cls(data)
        if not path.exists():
            settings.save()
        return settings

    def get(self, key: str):
        with self._lock:
            return copy.deepcopy(self._data[key])

    def __getitem__(self, key: str):
        return self.get(key)

    def all(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, changes: dict) -> dict:
        """Apply validated changes and save. Returns the keys that changed."""
        changed = {}
        with self._lock:
            for key, value in changes.items():
                if key not in self._data:
                    continue
                cleaned = _clean(key, value, self._data[key])
                if cleaned != self._data[key]:
                    self._data[key] = cleaned
                    changed[key] = cleaned
        if changed:
            self.save()
        return changed

    def save(self, path: Path = SETTINGS_PATH) -> None:
        with self._lock:
            text = json.dumps(self._data, indent=2, ensure_ascii=False)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, path)


# ---------------------------------------------------------------------------------------------
# Keys (.env), written from the window so nobody has to edit a file in Notepad
# ---------------------------------------------------------------------------------------------
SECRET_KEYS = {
    "ANTHROPIC_API_KEY": {
        "label": "Claude API key",
        "help": "From console.anthropic.com > Settings > API keys. Starts with sk-ant-. Required.",
        "placeholder": "sk-ant-...",
        "secret": True,
    },
    "AZURE_SPEECH_KEY": {
        "label": "Azure Speech key",
        "help": "Only for the Azure Speech source. Azure portal > your Speech resource > Keys and Endpoint > KEY 1.",
        "placeholder": "",
        "secret": True,
    },
    "AZURE_SPEECH_REGION": {
        "label": "Azure region",
        "help": "The short region code next to the key, for example westeurope or uaenorth.",
        "placeholder": "westeurope",
        "secret": False,
    },
}


def mask(value: str) -> str:
    """'sk-ant-...4f2a' - enough to recognise a key, not enough to use it."""
    if not value:
        return ""
    if len(value) <= 12:
        return value[:2] + "..." + value[-2:]
    return value[:7] + "..." + value[-4:]


def keys_info() -> list[dict]:
    """What the window shows under Settings > Keys: which keys are set, masked."""
    values = load_env()
    out = []
    for name, meta in SECRET_KEYS.items():
        value = values.get(name, "") or os.environ.get(name, "")
        out.append({
            "name": name,
            "label": meta["label"],
            "help": meta["help"],
            "placeholder": meta["placeholder"],
            "secret": meta["secret"],
            "set": bool(value),
            "masked": mask(value) if meta["secret"] else value,
            "from_env": bool(not values.get(name) and os.environ.get(name)),
        })
    return out


def set_secrets(changes: dict[str, str], path: Path = ENV_PATH) -> list[str]:
    """Write keys into .env, keeping the comments and the other lines. Returns the names that changed.

    An empty string clears a key. A value of None leaves that key alone.
    """
    wanted = {}
    for name, value in changes.items():
        if name not in SECRET_KEYS or value is None:
            continue
        value = str(value).strip().strip('"').strip("'")
        if "\n" in value or "\r" in value:
            raise ValueError(f"{name} must be a single line")
        wanted[name] = value[:500]
    if not wanted:
        return []

    before = load_env(path)
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    if not lines and ENV_EXAMPLE_PATH.exists():  # start from the commented example, so .env stays readable
        lines = ENV_EXAMPLE_PATH.read_text(encoding="utf-8-sig").splitlines()
    written = set()
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name = stripped.split("=", 1)[0].strip()
        if name in wanted:
            lines[i] = f"{name}={wanted[name]}"
            written.add(name)
    for name, value in wanted.items():
        if name not in written:
            lines.append(f"{name}={value}")
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    os.replace(tmp, path)
    try:  # keep .env readable by this user only, like a key file should be
        os.chmod(path, 0o600)
    except OSError:
        pass
    return sorted(name for name, value in wanted.items() if before.get(name, "") != value)


# ---------------------------------------------------------------------------------------------
# The settings screen, described once here and drawn by the window
# ---------------------------------------------------------------------------------------------
# Each field may carry:
#   sources            only shown for these "meeting text comes from" values (missing = always shown)
#   label_by_source    a different label per source, because the same setting means something else
#   help_by_source     the same, for the help line
#   advanced           hidden until "Show advanced settings" is ticked
# The settings dialog has one small tab per subject, so nothing is a long scroll.
SETTINGS_TABS = [
    {"id": "text", "title": "Meeting text", "help": "Where the words come from. Everything here follows that choice."},
    {"id": "claude", "title": "Claude", "help": "Which model answers, how deeply, and how often."},
    {"id": "window", "title": "Window", "help": "How the window looks and behaves."},
    {"id": "keys", "title": "Keys", "help": "Saved in the .env file on this PC and sent to nobody else."},
    {"id": "more", "title": "More", "help": ""},
]

SETTINGS_GROUPS = [
    {"id": "source", "tab": "text", "title": "Where the meeting text comes from"},
    {"id": "voices", "tab": "text", "title": "Who is speaking", "sources": ["windows", "azure"]},
    {"id": "recognition", "tab": "text", "title": "Speech recognition", "sources": ["azure"]},
    {"id": "claude", "tab": "claude", "title": "Suggestions"},
    {"id": "window", "tab": "window", "title": "Window and comfort"},
]

SETTINGS_SCHEMA = [
    {
        "key": "transcription", "group": "source", "type": "choice", "label": "Meeting text comes from",
        "options": None,  # filled in by settings_schema() from assistant/sources.py
    },
    {
        "key": "speaker_device", "group": "voices", "type": "device", "device_kind": "speakers",
        "label_by_source": {
            "windows": "The speaker or headset the meeting plays through",
            "azure": "Others: the speaker or headset the meeting plays through",
        },
        "help_by_source": {
            "windows": "Only used to tell your own voice apart from the others': a line said while the PC was "
                       "quiet must be yours. Leave it on the default unless that goes wrong.",
            "azure": "The assistant transcribes what this device plays as the other people in the meeting. "
                     "Pick the one Teams uses (Teams > Settings > Devices).",
        },
    },
    {
        "key": "mic_device", "group": "voices", "type": "device", "device_kind": "mics", "sources": ["azure"],
        "label": "Me: microphone",
    },
    {
        "key": "capture_mic", "group": "voices", "type": "bool", "sources": ["azure"],
        "label": "Transcribe my microphone too",
        "help": "Turn this off on the free Azure F0 tier, which allows only one channel at a time.",
    },
    {
        "key": "echo_gate", "group": "voices", "type": "bool", "sources": ["azure"],
        "label": "Ignore my microphone while others are talking",
        "help": "Keeps the meeting's own sound out of your lines. Keep it on unless you always wear a headset.",
    },
    {
        "key": "languages", "group": "recognition", "type": "list", "sources": ["azure"],
        "label": "Languages spoken in the meeting", "placeholder": "en-US, ar-SA",
        "help": "Azure language codes: ar-SA Saudi Arabia, ar-AE UAE, ar-EG Egypt, en-US / en-GB English. "
                "One language is faster and more accurate than two.",
    },
    {
        "key": "custom_words", "group": "recognition", "type": "list", "sources": ["azure"],
        "label": "Special words to recognise", "placeholder": "Acme, SAP, Eastern Province",
        "help": "Names, products and acronyms Azure would otherwise mishear.",
    },
    {
        "key": "model", "group": "claude", "type": "choice", "label": "Model", "options": None,
        "help": "Opus is the sharpest, Sonnet about half the price, Haiku a few cents an hour.",
    },
    {
        "key": "effort", "group": "claude", "type": "choice", "label": "Speed or depth",
        "options": [
            {"value": "low", "label": "Fast - keep up with the meeting"},
            {"value": "medium", "label": "Balanced"},
            {"value": "high", "label": "Thorough - slower, better answers"},
        ],
    },
    {
        "key": "suggest_every_seconds", "group": "claude", "type": "int", "label": "Suggest at most every",
        "min": 8, "max": 300, "suffix": "seconds",
        "help": "A question aimed at you always gets an answer sooner. A longer wait means fewer calls and "
                "a smaller bill.",
    },
    {
        "key": "max_transcript_chars", "group": "claude", "type": "int", "advanced": True,
        "label": "Compress the meeting after", "min": 20000, "max": 600000, "step": 10000, "suffix": "characters",
        "help": "In a long meeting the oldest part is replaced by short notes, so the cost per call stops growing.",
    },
    {
        "key": "window_on_top", "group": "window", "type": "bool", "label": "Keep this window on top of Teams",
    },
    {
        "key": "auto_suggest", "group": "window", "type": "bool", "label": "Suggest automatically while people talk",
        "help": "Off means suggestions only when you press Suggest now. The Auto button changes this too.",
    },
    {
        "key": "auto_listen", "group": "window", "type": "bool", "label": "Start listening as soon as the app opens",
        "help": "Handy when you always use the same source and don't want to remember the button.",
    },
    {
        "key": "theme", "group": "window", "type": "choice", "label": "Colours",
        "options": [
            {"value": "system", "label": "Follow Windows"},
            {"value": "light", "label": "Light"},
            {"value": "dark", "label": "Dark"},
        ],
    },
    {
        "key": "text_size", "group": "window", "type": "int", "label": "Text and button size",
        "min": 85, "max": 140, "step": 5, "suffix": "%",
        "help": "Makes the whole window bigger or smaller. Handy on a laptop screen next to Teams.",
    },
    {
        "key": "port", "group": "window", "type": "int", "advanced": True, "label": "Local port for the window",
        "min": 1024, "max": 65535, "help": "Takes effect the next time the app starts.",
    },
]


def settings_schema() -> dict:
    """Groups and fields for the window, with the choices filled in."""
    from . import sources

    fields = []
    for field in SETTINGS_SCHEMA:
        item = copy.deepcopy(field)
        if item["key"] == "transcription":
            item["options"] = sources.options()
        elif item["key"] == "model":
            item["options"] = [{"value": k, "label": v["label"]} for k, v in MODELS.items()]
        fields.append(item)
    return {"tabs": copy.deepcopy(SETTINGS_TABS), "groups": copy.deepcopy(SETTINGS_GROUPS), "fields": fields}
