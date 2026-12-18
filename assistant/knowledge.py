"""Knowledge: reference files (.md / .txt) that Claude gets with every request.

Safety rules:
- Only .md and .txt files are read. For a folder, only the files directly inside it.
- Some files are never read, even inside a listed folder: .env, appsettings*.json, *.config, *.pfx.
- Before anything is sent, every line that looks like a secret is dropped, and the count is shown.
"""
from __future__ import annotations

import fnmatch
import math
import os
import re
import threading
from pathlib import Path
from typing import Callable

from .config import ROOT

READ_SUFFIXES = {".md", ".txt"}
NEVER_READ = (".env", ".env.*", "appsettings*.json", "*.config", "*.pfx")
# password= / pwd= / secret / token / apikey / "Server=...;" (and "Data Source=...;") connection strings
SECRET_LINE = re.compile(
    r"password\s*[=:]|\bpwd\s*[=:]|secret|token|api[_-]?key|\b(?:server|data source)\s*=[^;\n]*;",
    re.IGNORECASE,
)
WARN_TOKENS = 50_000
MAX_TOKENS = 150_000
MAX_FILE_BYTES = 5_000_000
HEADER = (
    "KNOWLEDGE: reference files the user loaded about their work. Use them for facts, numbers, dates, "
    "codes and names. Each file starts with a line '=== file name ==='."
)


def estimate_tokens(text: str) -> int:
    """Token estimate, calibrated with the Claude API's token counter (Opus 5.5 tokenizer): dense notes with codes
    and numbers ~2.2 characters per token, English prose ~2.7, Arabic ~1.35. It errs a little high for plain
    prose, so the size limits stay on the safe side."""
    ascii_chars = len(text.encode("ascii", "ignore"))
    other_chars = len(text) - ascii_chars
    return math.ceil(ascii_chars / 2.2 + other_chars / 1.3)


def skip_reason(path: Path) -> str:
    """'' when the file may be read, 'blocked' for protected files, 'type' for other file types."""
    name = path.name.lower()
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in NEVER_READ):
        return "blocked"
    if path.suffix.lower() not in READ_SUFFIXES:
        return "type"
    return ""


def filter_secrets(text: str) -> tuple[str, int]:
    """Drop every line that looks like a secret. Returns (kept text, number of dropped lines)."""
    kept, dropped = [], 0
    for line in text.splitlines():
        if SECRET_LINE.search(line):
            dropped += 1
        else:
            kept.append(line)
    return "\n".join(kept).strip(), dropped


def resolve(path: str) -> Path:
    """A path from settings; relative paths are relative to the app folder."""
    p = Path(os.path.expandvars(path.strip().strip('"').strip()))
    return p if p.is_absolute() else ROOT / p


class KnowledgeBase:
    """Reads the files listed in settings (re-reading a file only when its modified time changes)."""

    def __init__(self, get_paths: Callable[[], list[str]]):
        self._get_paths = get_paths
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}  # file path -> what we read from it

    # ---- reading ------------------------------------------------------------------------
    def _read(self, path: Path) -> dict:
        st = path.stat()
        key = str(path)
        cached = self._cache.get(key)
        if cached and cached["mtime"] == st.st_mtime_ns and cached["size"] == st.st_size:
            return cached
        info = {"mtime": st.st_mtime_ns, "size": st.st_size, "text": "", "dropped": 0, "tokens": 0, "error": ""}
        if st.st_size > MAX_FILE_BYTES:
            info["error"] = "too big to read (over 5 MB)"
        else:
            text, dropped = filter_secrets(path.read_text(encoding="utf-8-sig", errors="replace"))
            info.update(text=text, dropped=dropped, tokens=estimate_tokens(text))
            print(f"[knowledge] read {path.name}: ~{info['tokens']:,} tokens, {dropped} line(s) dropped")
        self._cache[key] = info
        return info

    def _file(self, path: Path, reason: str) -> dict:
        entry = {"name": path.name, "path": str(path), "bytes": 0, "tokens": 0, "dropped": 0, "skipped": "", "text": ""}
        if reason == "blocked":
            entry["skipped"] = "never read (this kind of file can hold secrets)"
            return entry
        if reason == "type":
            entry["skipped"] = "only .md and .txt files are read"
            return entry
        info = self._read(path)
        entry.update(bytes=info["size"], tokens=info["tokens"], dropped=info["dropped"], skipped=info["error"], text=info["text"])
        return entry

    def _scan(self) -> list[dict]:
        entries = []
        for raw in self._get_paths():
            path = resolve(raw)
            entry = {"path": raw, "kind": "missing", "error": "", "files": [], "ignored": 0}
            try:
                if path.is_dir():
                    entry["kind"] = "folder"
                    for child in sorted((c for c in path.iterdir() if c.is_file()), key=lambda c: c.name.lower()):
                        reason = skip_reason(child)
                        if reason == "type":
                            entry["ignored"] += 1  # other file types in a folder are simply not read
                        else:
                            entry["files"].append(self._file(child, reason))
                    if not any(f["text"] for f in entry["files"]):
                        entry["error"] = "no .md or .txt files with text in this folder"
                elif path.is_file():
                    entry["kind"] = "file"
                    entry["files"].append(self._file(path, skip_reason(path)))
                else:
                    entry["error"] = "not found"
            except OSError as exc:
                entry["error"] = f"can't read it ({exc.strerror or exc})"
            entries.append(entry)
        return entries

    def _build(self, reload: bool = False) -> tuple[list[dict], dict, str]:
        with self._lock:
            if reload:
                self._cache.clear()
            entries = self._scan()
        seen, parts = set(), []
        total = {"files": 0, "bytes": 0, "tokens": 0, "dropped": 0}
        for entry in entries:
            for f in entry["files"]:
                if f["skipped"] or not f["text"] or f["path"] in seen:
                    continue
                seen.add(f["path"])
                parts.append(f"=== {f['name']} ===\n{f['text']}")
                total["files"] += 1
                total["bytes"] += f["bytes"]
                total["tokens"] += f["tokens"]
                total["dropped"] += f["dropped"]
        text = HEADER + "\n\n" + "\n\n".join(parts) if parts else ""
        return entries, total, text

    # ---- public -------------------------------------------------------------------------
    def status(self, reload: bool = False) -> dict:
        """What the Knowledge section in the window shows."""
        entries, total, _text = self._build(reload)
        for entry in entries:
            for f in entry["files"]:
                f.pop("text", None)
        if total["tokens"] > MAX_TOKENS:
            state = "too_large"
            message = (f"About {total['tokens']:,} tokens: over the {MAX_TOKENS:,} limit, so the knowledge is NOT sent. "
                       "Remove some files.")
        elif total["tokens"] > WARN_TOKENS:
            state = "warn"
            message = (f"About {total['tokens']:,} tokens: every request carries this. It is cached, but large "
                       "knowledge makes answers slower and costs more.")
        elif total["files"]:
            state, message = "ok", ""
        else:
            state, message = "empty", ""
        if total["dropped"]:
            message = (message + " " if message else "") + f"{total['dropped']} line(s) that looked like secrets were left out."
        return {"entries": entries, "total": total, "state": state, "message": message,
                "warn_tokens": WARN_TOKENS, "max_tokens": MAX_TOKENS}

    def block(self) -> str | None:
        """The text to send to Claude, or None when there is no knowledge or it is over the limit."""
        _entries, total, text = self._build()
        if not text or total["tokens"] > MAX_TOKENS:
            return None
        return text
