"""Opens the app as a small Edge window on the right side of the screen, optionally always on top."""
from __future__ import annotations

import ctypes
import shutil
import subprocess
import threading
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Callable

WINDOW_TITLE = "Meeting Assistant"  # must match <title> in ui/index.html
EDGE_WINDOW_CLASS = "Chrome_WidgetWin_1"
EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
WIDTH = 460

user32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None
if user32 is not None:
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = wintypes.UINT
    user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]

_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) if user32 else None


def find_edge() -> str | None:
    for path in EDGE_PATHS:
        if Path(path).exists():
            return path
    return shutil.which("msedge")


def _work_area() -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if user32 and user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, 1366, 728


def open_window(url: str, profile_dir: Path) -> bool:
    """Open the window. Returns False if Edge was not found (then the default browser is used)."""
    edge = find_edge()
    if not edge:
        webbrowser.open(url)
        return False
    left, top, right, bottom = _work_area()
    width = min(WIDTH, max(360, (right - left) // 3))
    height = bottom - top
    subprocess.Popen(
        [
            edge,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            f"--window-size={width},{height}",
            f"--window-position={right - width},{top}",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        close_fds=True,
    )
    return True


def _find_windows(title: str) -> list[int]:
    found: list[int] = []

    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value == title:
                    cls = ctypes.create_unicode_buffer(64)
                    user32.GetClassNameW(hwnd, cls, 64)
                    if cls.value == EDGE_WINDOW_CLASS:  # only the Edge window, never a console with the same title
                        found.append(hwnd)
        return True

    user32.EnumWindows(_EnumProc(callback), 0)
    return found


def set_topmost(on: bool) -> bool:
    """Keep the app window above other windows (like Teams). Returns True if the window was found."""
    if user32 is None:
        return False
    hwnds = _find_windows(WINDOW_TITLE)
    insert_after = wintypes.HWND(-1 if on else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
    for hwnd in hwnds:
        user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # NOSIZE|NOMOVE|NOACTIVATE
    return bool(hwnds)


def _is_topmost(hwnd: int) -> bool:
    return bool(user32.GetWindowLongW(hwnd, -20) & 0x0008)  # GWL_EXSTYLE & WS_EX_TOPMOST


def keep_on_top(wanted: Callable[[], bool], stop: Callable[[], bool]) -> None:
    """While `wanted()` is true, re-pin the window whenever it is not on top.

    Edge can drop the flag while it starts up (especially the first time), so pinning once is not enough.
    """
    if user32 is None:
        return

    def loop() -> None:
        while not stop():
            if wanted():
                for hwnd in _find_windows(WINDOW_TITLE):
                    if not _is_topmost(hwnd):
                        user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            time.sleep(1.0)

    threading.Thread(target=loop, name="keep-on-top", daemon=True).start()


_icons: dict[int, int] = {}  # size in pixels -> icon loaded from the .ico file, kept while the app runs


def _send(hwnd: int, message: int, wparam: int, lparam: int) -> int:
    result = ctypes.c_size_t()
    ok = user32.SendMessageTimeoutW(hwnd, message, wparam, lparam, 0x0002, 500, ctypes.byref(result))  # ABORTIFHUNG
    return result.value if ok else 0


def set_icon(hwnd: int, icon_file: Path) -> None:
    """Put our icon on the window, at the exact sizes Windows draws it (title bar, taskbar).

    Edge makes the window's taskbar icon by enlarging the 16 px favicon, which looks blurry.
    The Windows 11 taskbar draws the big icon at 24 px (at 100% scaling), not at the usual 32 px big-icon size,
    so the big icon is the hand-drawn 24 px picture; a 32 px one would be shrunk and come out soft.
    """
    dpi = user32.GetDpiForWindow(hwnd) or 96
    sizes = ((0, user32.GetSystemMetricsForDpi(49, dpi)),  # ICON_SMALL: SM_CXSMICON, 16 px at 100%
             (1, round(24 * dpi / 96)))  # ICON_BIG: the taskbar's icon size
    for kind, size in sizes:
        if size not in _icons:
            _icons[size] = user32.LoadImageW(None, str(icon_file), 1, size, size, 0x0010) or 0  # LR_LOADFROMFILE
        if _icons[size] and _send(hwnd, 0x007F, kind, 0) != _icons[size]:  # WM_GETICON
            _send(hwnd, 0x0080, kind, _icons[size])  # WM_SETICON


def keep_icon(icon_file: Path, stop: Callable[[], bool]) -> None:
    """Keep our icon on the window; Edge puts its own back when the page reloads."""
    if user32 is None or not icon_file.exists():
        return

    def loop() -> None:
        while not stop():
            for hwnd in _find_windows(WINDOW_TITLE):
                set_icon(hwnd, icon_file)
            time.sleep(2.0)

    threading.Thread(target=loop, name="keep-icon", daemon=True).start()
