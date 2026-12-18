"""Audio capture on Windows (WASAPI).

- "speaker": loopback of an output device = what you hear (the other people in the meeting).
- "mic": your microphone = you.

Each source is converted to 16 kHz mono 16-bit PCM, which is what speech-to-text expects.
"""
from __future__ import annotations

import math
import queue
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Callable

import numpy as np

try:
    import pyaudiowpatch as pyaudio
except ImportError:  # pragma: no cover - shown as a friendly error at runtime
    pyaudio = None

TARGET_RATE = 16000
CHUNK_SECONDS = 0.1
LOUD_DBFS = -50.0  # above this, the speaker channel counts as "someone is talking"
LOOPBACK_SUFFIX = " [Loopback]"


@dataclass
class Device:
    index: int
    name: str
    rate: int
    channels: int
    kind: str  # "speaker" or "mic"
    is_default: bool = False

    @property
    def label(self) -> str:
        return self.name[: -len(LOOPBACK_SUFFIX)] if self.name.endswith(LOOPBACK_SUFFIX) else self.name

    def to_dict(self) -> dict:
        data = asdict(self)
        data["label"] = self.label
        return data


def _require_pyaudio() -> None:
    if pyaudio is None:
        raise RuntimeError("PyAudioWPatch is not installed. Run setup.bat first.")


def list_devices() -> dict[str, list[Device]]:
    """All WASAPI speakers (as loopback devices) and microphones."""
    _require_pyaudio()
    with pyaudio.PyAudio() as p:
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_out = wasapi.get("defaultOutputDevice", -1)
        default_in = wasapi.get("defaultInputDevice", -1)
        default_out_name = p.get_device_info_by_index(default_out)["name"] if default_out >= 0 else ""
        speakers: list[Device] = []
        mics: list[Device] = []
        for i in range(p.get_device_count()):
            info = p.get_device_info_by_index(i)
            if info.get("hostApi") != wasapi["index"]:
                continue
            rate = int(info.get("defaultSampleRate") or 48000)
            channels = int(info.get("maxInputChannels") or 0)
            if channels <= 0:
                continue
            if info.get("isLoopbackDevice"):
                is_default = bool(default_out_name) and info["name"].startswith(default_out_name)
                speakers.append(Device(i, info["name"], rate, channels, "speaker", is_default))
            else:
                mics.append(Device(i, info["name"], rate, channels, "mic", i == default_in))
    return {"speakers": speakers, "mics": mics}


def find_device(kind: str, wanted: str = "") -> Device:
    """The device whose name matches `wanted`, else the Windows default."""
    devices = list_devices()["speakers" if kind == "speaker" else "mics"]
    if not devices:
        what = "speaker/headset" if kind == "speaker" else "microphone"
        raise RuntimeError(f"No {what} found. Check Windows sound settings.")
    if wanted:
        for dev in devices:
            if wanted in (dev.name, dev.label):
                return dev
        for dev in devices:
            if wanted.lower() in dev.name.lower():
                return dev
        print(f"[audio] Device {wanted!r} not found; using the Windows default instead.")
    for dev in devices:
        if dev.is_default:
            return dev
    return devices[0]


def _lowpass_taps(cutoff_hz: float, rate: int, taps: int = 63) -> np.ndarray:
    n = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * cutoff_hz / rate * n) * np.hamming(taps)
    return (h / h.sum()).astype(np.float32)


class Resampler:
    """Streaming low-pass + linear-interpolation resampler (any rate -> 16 kHz)."""

    def __init__(self, src_rate: int, dst_rate: int = TARGET_RATE):
        self.step = src_rate / dst_rate  # input samples per output sample
        self.passthrough = src_rate == dst_rate
        self.taps = _lowpass_taps(0.45 * dst_rate, src_rate) if self.step > 1 else None
        self._fstate = np.zeros(0 if self.taps is None else len(self.taps) - 1, dtype=np.float32)
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        if self.passthrough:
            return x
        if self.taps is not None:
            xx = np.concatenate([self._fstate, x])
            x = np.convolve(xx, self.taps, mode="valid").astype(np.float32)
            self._fstate = xx[len(xx) - (len(self.taps) - 1):]
        buf = np.concatenate([self._buf, x])
        last = len(buf) - 1
        if last < self._pos:
            self._buf = buf
            return np.zeros(0, dtype=np.float32)
        n_out = int((last - self._pos) // self.step) + 1
        idx = self._pos + np.arange(n_out) * self.step
        out = np.interp(idx, np.arange(len(buf)), buf).astype(np.float32)
        next_pos = self._pos + n_out * self.step
        # Keep the samples the next output still needs. next_pos can lie past the end of this
        # buffer; then the remainder carries over as an offset into the next chunk.
        drop = min(int(next_pos), len(buf))
        self._buf = buf[drop:]
        self._pos = next_pos - drop
        return out


def dbfs(samples: np.ndarray) -> float:
    if samples.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    return 20 * math.log10(rms / 32768.0) if rms > 0 else -120.0


class Activity:
    """Remembers when the speaker channel last had sound (used by the echo gate)."""

    def __init__(self):
        self._last_loud = 0.0

    def mark(self) -> None:
        self._last_loud = time.monotonic()

    def recent(self, seconds: float) -> bool:
        return time.monotonic() - self._last_loud < seconds


class AudioSource:
    """Captures one device and passes 16 kHz mono PCM chunks to `sink`."""

    def __init__(
        self,
        kind: str,
        device_name: str,
        sink: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        activity: Activity | None = None,
        echo_gate: bool = False,
    ):
        _require_pyaudio()
        self.kind = kind
        self.device_name = device_name
        self.sink = sink
        self.on_level = on_level
        self.activity = activity
        self.echo_gate = echo_gate
        self.muted = False
        self.device: Device | None = None
        self._pa = None
        self._stream = None
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=200)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._channels = 1
        self._resampler: Resampler | None = None
        self._last_level = 0.0

    def start(self) -> Device:
        dev = find_device(self.kind, self.device_name)
        self.device = dev
        self._channels = dev.channels
        self._resampler = Resampler(dev.rate)
        self._pa = pyaudio.PyAudio()
        try:
            self._stream = self._pa.open(
                format=pyaudio.paInt16,
                channels=dev.channels,
                rate=dev.rate,
                input=True,
                input_device_index=dev.index,
                frames_per_buffer=int(dev.rate * CHUNK_SECONDS),
                stream_callback=self._callback,
            )
        except Exception as exc:
            self._pa.terminate()
            self._pa = None
            raise RuntimeError(f"Could not open {dev.label}: {exc}") from exc
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"audio-{self.kind}", daemon=True)
        self._thread.start()
        return dev

    def stop(self) -> None:
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            self._pa.terminate()
            self._pa = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def _callback(self, in_data, frame_count, time_info, status):
        try:
            self._queue.put_nowait(in_data)
        except queue.Full:
            pass  # the processing thread is behind; dropping 100 ms is better than blocking audio
        return (None, pyaudio.paContinue)

    def _run(self) -> None:
        silence = np.zeros(int(TARGET_RATE * CHUNK_SECONDS), dtype=np.int16)
        last_data = time.monotonic()
        while not self._stop.is_set():
            try:
                data = self._queue.get(timeout=CHUNK_SECONDS)
            except queue.Empty:
                # A loopback device sends nothing while the PC is silent. Feed silence so the
                # speech service keeps a steady real-time stream.
                if time.monotonic() - last_data > 0.3:
                    self._emit(silence, -120.0)
                continue
            last_data = time.monotonic()
            x = np.frombuffer(data, dtype=np.int16).astype(np.float32)
            if self._channels > 1:
                x = x[: len(x) - len(x) % self._channels].reshape(-1, self._channels).mean(axis=1)
            y = self._resampler.process(x)
            pcm = np.clip(np.round(y), -32768, 32767).astype(np.int16)
            level = dbfs(pcm)
            if self.kind == "speaker" and self.activity is not None and level > LOUD_DBFS:
                self.activity.mark()
            if self.muted:
                pcm, level = np.zeros_like(pcm), -120.0
            elif self.kind == "mic" and self.echo_gate and self.activity is not None and self.activity.recent(0.6):
                # Others are talking: mute the mic channel so speaker sound picked up by the
                # mic is not transcribed twice (once as "Others" and once as "Me").
                pcm = np.zeros_like(pcm)
            self._emit(pcm, level)

    def _emit(self, pcm: np.ndarray, level: float) -> None:
        try:
            self.sink(pcm.tobytes())
        except Exception as exc:
            print(f"[audio-{self.kind}] sink error: {exc}")
        now = time.monotonic()
        if self.on_level is not None and now - self._last_level >= 0.15:
            self._last_level = now
            self.on_level(level)


class PlaybackActivity:
    """Is the PC playing sound right now? Only the loudness of the speaker/headset output is kept (last ~60 s);
    nothing is recorded or sent anywhere.

    Used with Windows Live Captions, which captions both what the PC plays (the other people in the meeting)
    and, with "Include microphone audio" on, your own voice. A line spoken while the PC was quiet is yours.
    """

    ACTIVE_DB = -50.0  # above this, the PC is playing something (a voice)

    def __init__(self, device_name: str = ""):
        self.device_name = device_name  # "" = watch every output (Bluetooth headsets have two: music and calls)
        self._levels: deque = deque(maxlen=1200)  # (time, dBFS) about every 0.15 s per output
        self._lock = threading.Lock()
        self._sources: list[AudioSource] = []

    def start(self) -> bool:
        try:
            names = [self.device_name] if self.device_name else [d.name for d in list_devices()["speakers"]]
        except Exception as exc:
            print(f"[playback] can't list outputs: {exc}")
            return False
        for name in names:
            source = AudioSource("speaker", name, sink=lambda pcm: None, on_level=self._add)
            try:
                source.start()
                self._sources.append(source)
            except Exception as exc:
                print(f"[playback] can't watch {name}: {exc}")
        return bool(self._sources)

    def stop(self) -> None:
        for source in self._sources:
            source.stop()
        self._sources = []

    def _add(self, db: float) -> None:
        with self._lock:
            self._levels.append((time.monotonic(), db))

    def who(self) -> str | None:
        """'them' if the PC played sound in the last few seconds, 'me' if it was quiet, None without data.

        The window ends 0.2 s ago and starts 3 s ago, because a caption appears about a second after the words.
        """
        now = time.monotonic()
        with self._lock:
            window = [db for t, db in self._levels if now - 3.0 <= t <= now - 0.2]
        if len(window) < 4:
            return None
        return "them" if sum(db > self.ACTIVE_DB for db in window) >= 2 else "me"


def test_levels(seconds: float = 8.0, speaker: str = "", mic: str = "") -> None:
    """Print live volume levels for the speaker loopback and the microphone."""
    levels = {"speaker": -120.0, "mic": -120.0}
    activity = Activity()
    sources = []
    for kind, name in (("speaker", speaker), ("mic", mic)):
        src = AudioSource(kind, name, sink=lambda b: None, activity=activity,
                          on_level=lambda db, k=kind: levels.__setitem__(k, db))
        try:
            dev = src.start()
            print(f"{kind:>7}: {dev.label} ({dev.rate} Hz, {dev.channels} ch)")
            sources.append(src)
        except Exception as exc:
            print(f"{kind:>7}: ERROR {exc}")
    if not sources:
        return
    print("Play some sound and talk into the mic. Levels (dBFS, -120 = silence):")
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end:
            time.sleep(0.5)
            bars = []
            for kind in ("speaker", "mic"):
                db = levels[kind]
                width = max(0, min(20, int((db + 70) / 3)))
                bars.append(f"{kind} {db:7.1f} {'#' * width:<20}")
            print("  " + " | ".join(bars))
    finally:
        for src in sources:
            src.stop()
