"""See what is shared on screen in a Teams meeting.

While someone shares their screen (or a presentation) in a Teams meeting, the assistant takes a picture of the
shared area of the Teams meeting window every few seconds, on this PC. When the picture has changed and then
stays the same for a moment (a new slide or page), Claude is asked once to describe it, and the description is
added to the transcript as a "Shared screen" line. Nothing is captured or sent while nobody is sharing.
"""
from __future__ import annotations

import ctypes
import io
import threading
import time
from ctypes import wintypes
from typing import Callable

from PIL import Image, ImageChops, ImageStat

from .teams_captions import _get, teams_windows, wake_accessibility, walk

LEAVE_BUTTON_ID = "hangup-button"  # only a meeting window has it
SHARING_BUTTON_ID = "popout-content-button"  # "pop out content": shown while someone shares
STAGE_NAME = "Shared content view"  # the area that shows the shared content (English UI; else whole window)
CHECK_SECONDS = 3.0
MIN_GAP_SECONDS = 15.0  # at most one description every 15 s
CHANGE_THRESHOLD = 0.0025  # share of thumbnail pixels that clearly changed: a new screen (one new line counts)
STABLE_THRESHOLD = 0.0015  # ...that has stopped changing (a slide, not a video or a scroll in progress);
#                            a moving mouse pointer is about 0.0008, so it neither blocks nor triggers
PIXEL_CHANGE = 32  # a pixel "clearly changed" when its grey level moved by more than this (0-255)
MAX_SIDE = 1568  # longest side sent to Claude, in pixels

user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_uint]
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.GetWindowDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                            ctypes.c_void_p, ctypes.c_uint]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def capture_window(hwnd: int) -> Image.Image | None:
    """A picture of the window, even when other windows cover it (not when it is minimized)."""
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0 or user32.IsIconic(hwnd):
        return None
    window_dc = user32.GetWindowDC(hwnd)
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    try:
        gdi32.SelectObject(memory_dc, bitmap)
        if not user32.PrintWindow(hwnd, memory_dc, 2):  # PW_RENDERFULLCONTENT: includes GPU-drawn content
            return None
        header = _BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, ctypes.byref(header), 0)
        return Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(hwnd, window_dc)


def thumbnail(image: Image.Image) -> Image.Image:
    return image.convert("L").resize((256, 144))


def difference(a: Image.Image, b: Image.Image) -> float:
    """Share (0..1) of pixels that clearly changed. Text on the same slide layout changes a few percent;
    a moving mouse pointer changes far less than a tenth of a percent."""
    changed = ImageChops.difference(a, b).point(lambda v: 255 if v > PIXEL_CHANGE else 0)
    return changed.histogram()[255] / (a.size[0] * a.size[1])


def is_blank(image: Image.Image) -> bool:
    return ImageStat.Stat(image.convert("L").resize((160, 90))).stddev[0] < 3


def to_jpeg(image: Image.Image) -> bytes:
    image = image.copy()
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=80)
    return out.getvalue()


def find_shared_area(auto) -> tuple[int, tuple[int, int, int, int]] | None:
    """(window handle, crop box inside the window) of a Teams meeting where someone is sharing, else None."""
    for window in teams_windows(auto):
        hwnd = window.NativeWindowHandle
        if user32.IsIconic(hwnd):
            continue
        wake_accessibility(auto, window)
        meeting = sharing = False
        stage = None
        for control, _depth in walk(window, limit=8000):
            automation_id = _get(control, "AutomationId")
            if automation_id == LEAVE_BUTTON_ID:
                meeting = True
            elif automation_id == SHARING_BUTTON_ID:
                sharing = True
            if stage is None and _get(control, "Name") == STAGE_NAME:
                stage = control
        if not (meeting and sharing):
            continue
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        box = (0, 0, rect.right - rect.left, rect.bottom - rect.top)
        if stage is not None:
            b = stage.BoundingRectangle
            crop = (b.left - rect.left, b.top - rect.top, b.right - rect.left, b.bottom - rect.top)
            if crop[2] - crop[0] > 200 and crop[3] - crop[1] > 150:
                box = (max(0, crop[0]), max(0, crop[1]), min(box[2], crop[2]), min(box[3], crop[3]))
        return hwnd, box
    return None


class ScreenWatcher:
    """Describes each new shared screen once; reports descriptions through on_screen."""

    def __init__(
        self,
        describe: Callable[[bytes], str | None],
        on_screen: Callable[[str], None],
        on_status: Callable[[str, str], None],
    ):
        self.describe = describe  # JPEG bytes -> description, or None when nothing useful is shared
        self.on_screen = on_screen
        self.on_status = on_status
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = ""

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="screen", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _status(self, state: str, message: str) -> None:
        if state != self._state:
            self._state = state
            self.on_status(state, message)

    def _run(self) -> None:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            previous = last_sent = None
            last_sent_at = 0.0
            while not self._stop.is_set():
                try:
                    found = find_shared_area(auto)
                    if found is None:
                        previous = None
                        self._status("idle", "Shared screen: waiting until someone shares in the Teams meeting.")
                    else:
                        self._status("watching", "Shared screen: someone is sharing; new slides are described.")
                        hwnd, box = found
                        image = capture_window(hwnd)
                        if image is not None and not is_blank(image.crop(box)):
                            image = image.crop(box)
                            thumb = thumbnail(image)
                            settled = previous is not None and difference(thumb, previous) < STABLE_THRESHOLD
                            new = last_sent is None or difference(thumb, last_sent) > CHANGE_THRESHOLD
                            previous = thumb
                            if settled and new and time.monotonic() - last_sent_at >= MIN_GAP_SECONDS:
                                last_sent, last_sent_at = thumb, time.monotonic()
                                text = self.describe(to_jpeg(image))
                                if text:
                                    self.on_screen(text)
                except Exception as exc:  # the meeting window changed or closed mid-capture
                    print(f"[screen] {type(exc).__name__}: {exc}")
                    previous = None
                self._stop.wait(CHECK_SECONDS)
