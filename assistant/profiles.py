"""Saved meeting setups: role, notes, reply language and knowledge files under a name you can pick again.

Stored in profiles.json next to settings.json. Your name is deliberately not part of a setup: it is who you
are, not what the meeting is about.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .config import PROFILES_PATH

# The settings a saved setup carries. "my_name" stays out on purpose.
PROFILE_KEYS = ("my_role", "meeting_notes", "reply_language", "knowledge_files")
MAX_PROFILES = 40
MAX_NAME = 60


def clean_name(name: str) -> str:
    name = " ".join(str(name).split())[:MAX_NAME].strip()
    if not name:
        raise ValueError("Give the setup a name first.")
    return name


class Profiles:
    """Named meeting setups in profiles.json."""

    def __init__(self, path: Path = PROFILES_PATH):
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[profiles] Could not read {self._path.name} ({exc}); starting empty.")
            return
        if isinstance(saved, dict):
            for name, values in saved.items():
                if isinstance(values, dict):
                    kept = {k: values.get(k) for k in PROFILE_KEYS if k in values}
                    kept["_saved_at"] = values.get("_saved_at", 0)
                    self._data[str(name)[:MAX_NAME]] = kept

    def _save(self) -> None:
        text = json.dumps(self._data, indent=2, ensure_ascii=False)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, self._path)

    # ---- used by the window -------------------------------------------------------------
    def list(self) -> list[dict]:
        """Names with a one-line preview, newest first."""
        with self._lock:
            items = []
            for name, values in self._data.items():
                notes = (values.get("meeting_notes") or "").strip()
                items.append({
                    "name": name,
                    "role": values.get("my_role") or "",
                    "preview": " ".join(notes.split())[:90],
                    "files": len(values.get("knowledge_files") or []),
                    "saved_at": values.get("_saved_at", 0),
                })
        return sorted(items, key=lambda i: i["saved_at"], reverse=True)

    def save(self, name: str, settings) -> str:
        name = clean_name(name)
        with self._lock:
            if name not in self._data and len(self._data) >= MAX_PROFILES:
                raise ValueError(f"You already have {MAX_PROFILES} saved setups. Delete one first.")
            values = {key: settings[key] for key in PROFILE_KEYS}
            values["_saved_at"] = time.time()
            self._data[name] = values
            self._save()
        return name

    def load(self, name: str) -> dict:
        with self._lock:
            values = self._data.get(name)
        if values is None:
            raise ValueError(f"No saved setup called {name!r}.")
        return {key: values[key] for key in PROFILE_KEYS if key in values}

    def delete(self, name: str) -> bool:
        with self._lock:
            existed = self._data.pop(name, None) is not None
            if existed:
                self._save()
        return existed
