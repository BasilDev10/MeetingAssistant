"""The running meeting transcript."""
from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass

SPEAKER_LABEL = {"them": "OTHERS", "me": "ME"}


@dataclass
class Utterance:
    id: int
    speaker: str  # "me" (you) or "them" (everyone else)
    text: str
    lang: str
    t: float  # unix time when the sentence was finished
    name: str = ""  # speaker's display name when known (Teams captions)

    def to_dict(self) -> dict:
        return asdict(self)


def clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def label(u: Utterance) -> str:
    """ME for you; otherwise the speaker's name, or OTHERS when the name is unknown."""
    if u.speaker == "me":
        return "ME"
    if u.speaker == "screen":
        return "SHARED SCREEN"
    return u.name or SPEAKER_LABEL.get(u.speaker, u.speaker.upper())


def render(items: list[Utterance]) -> str:
    """Transcript lines as Claude sees them: [10:02:15] Sara Ahmed: text"""
    return "".join(f"[{clock(u.t)}] {label(u)}: {u.text}\n" for u in items)


class Transcript:
    def __init__(self):
        self._lock = threading.Lock()
        self._items: list[Utterance] = []
        self._next_id = 1

    def add(self, speaker: str, text: str, lang: str = "", name: str = "") -> Utterance:
        with self._lock:
            item = Utterance(self._next_id, speaker, text, lang, time.time(), name)
            self._next_id += 1
            self._items.append(item)
            return item

    def items(self) -> list[Utterance]:
        with self._lock:
            return list(self._items)

    def since(self, last_id: int) -> list[Utterance]:
        with self._lock:
            return [u for u in self._items if u.id > last_id]

    def last_id(self) -> int:
        with self._lock:
            return self._items[-1].id if self._items else 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
