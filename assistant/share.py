"""Make a copy of the app to pass on, with nothing personal in it.

Your keys, your meeting notes, your saved meetings and your reference files stay on your PC. The friend gets
the program, runs setup.bat, and fills in their own.
"""
from __future__ import annotations

import os
import time
import zipfile
from pathlib import Path

from .config import ROOT

# Folders and files that never travel. Matched against the first part of the path, or the whole name.
NEVER_SHARE_DIRS = {".venv", ".edge-profile", "sessions", "__pycache__", ".git", ".idea", ".vscode"}
NEVER_SHARE_FILES = {".env", "settings.json", "profiles.json"}
NEVER_SHARE_SUFFIXES = {".pyc", ".tmp", ".zip", ".log", ".pfx", ".pst"}

# What the friend needs, in the order a person would look at it.
SHARE_PARTS = ["README.md", "setup.bat", "start.bat", "requirements.txt", ".env.example", ".gitignore",
               "assistant", "ui", "tools"]

KNOWLEDGE_NOTE = """Put reference files for Claude in this folder (.md or .txt).

Anything here can be added under "Meeting setup > Knowledge" in the app, and Claude then knows it during the
meeting: a project fact sheet, a price list, a glossary of your product names.

The person who gave you this app left their own files out on purpose.
"""


def _skip(rel: Path) -> bool:
    if any(part in NEVER_SHARE_DIRS for part in rel.parts):
        return True
    if rel.name in NEVER_SHARE_FILES:
        return True
    return rel.suffix.lower() in NEVER_SHARE_SUFFIXES


def _files_to_share(include_knowledge: bool) -> list[Path]:
    """Absolute paths of everything that goes into the zip."""
    parts = list(SHARE_PARTS) + (["knowledge"] if include_knowledge else [])
    found: list[Path] = []
    for name in parts:
        source = ROOT / name
        if not source.exists():
            continue
        if source.is_file():
            if not _skip(Path(name)):
                found.append(source)
            continue
        for path in sorted(source.rglob("*")):
            if path.is_file() and not _skip(path.relative_to(ROOT)):
                found.append(path)
    return found


def desktop_folder() -> Path | None:
    """The real Desktop, which Windows may have moved to OneDrive or a network drive."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as key:
            path = Path(os.path.expandvars(winreg.QueryValueEx(key, "Desktop")[0]))
            if path.is_dir():
                return path
    except (ImportError, OSError, ValueError):
        pass
    fallback = Path(os.path.expanduser("~")) / "Desktop"
    return fallback if fallback.is_dir() else None


def default_destination() -> Path:
    """Desktop if there is one, otherwise next to the app folder."""
    folder = desktop_folder() or ROOT.parent
    return folder / f"MeetingAssistant-{time.strftime('%Y-%m-%d')}.zip"


def make_share_copy(destination: Path | None = None, include_knowledge: bool = False) -> dict:
    """Write the zip. Returns what went in, what stayed, and where the file is."""
    destination = Path(destination) if destination else default_destination()
    if destination.is_dir():
        destination = destination / default_destination().name
    if destination.suffix.lower() != ".zip":
        destination = destination.with_suffix(".zip")
    destination.parent.mkdir(parents=True, exist_ok=True)

    files = _files_to_share(include_knowledge)
    if not files:
        raise RuntimeError(f"Nothing to copy: {ROOT} does not look like the app folder.")
    top = destination.stem
    tmp = destination.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, f"{top}/{path.relative_to(ROOT).as_posix()}")
        if not include_knowledge:
            zf.writestr(f"{top}/knowledge/README.txt", KNOWLEDGE_NOTE)
    os.replace(tmp, destination)

    left_out = ["your Claude and Azure keys (.env)", "your name, role and meeting notes (settings.json)",
                "your saved meeting setups (profiles.json)", "your saved meetings (the sessions folder)",
                "the app's browser profile and the Python environment"]
    if not include_knowledge:
        left_out.insert(2, "your reference files (the knowledge folder)")
    return {
        "path": str(destination),
        "folder": str(destination.parent),
        "files": len(files),
        "bytes": destination.stat().st_size,
        "included_knowledge": include_knowledge,
        "left_out": left_out,
        "next_steps": [
            "Send the zip file to your friend (email, Teams or a USB stick).",
            "They unzip it anywhere on their Windows PC and run setup.bat once (Python 3.10 or newer).",
            "They run start.bat; the app asks them for their name and their own Claude API key.",
        ],
    }
