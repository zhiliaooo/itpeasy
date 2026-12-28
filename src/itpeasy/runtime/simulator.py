"""Hidden-desktop HMI simulator verification engine (pure standard library).

This module runs the vendor ``HMISimulator.exe`` on a temporary, isolated
Windows desktop created with ``CreateDesktopW`` so the user's foreground
desktop, mouse and keyboard are never taken over.  Frames are captured with
Win32 GDI ``PrintWindow(PW_RENDERFULLCONTENT)``, clicks/keys are posted with
``PostMessageW``, and screenshots are encoded to PNG with ``zlib`` only.

Honesty gate: :func:`run_simulator_verification` first inspects the vendor
compile artifacts and returns ``blocked`` when they are incomplete.  A click
that produces no visible pixel change is reported as ``no_reaction``, never as
a fake pass.
"""

from __future__ import annotations

from contextlib import ExitStack
from ctypes import wintypes
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time
from typing import Any, Callable, Sequence
import uuid
import zlib

from itpeasy.runtime.window import find_exact_project_windows

from .launcher import (
    CompileArtifactsStatus,
    check_runtime_db_locks,
    find_itp_executable,
    find_simulator_executable,
    inspect_compile_artifacts,
)

GENERIC_ALL = 0x10000000
UOI_NAME = 2
DIB_RGB_COLORS = 0

PW_DEFAULT = 0
PW_RENDERFULLCONTENT = 2
SRCCOPY = 0x00CC0020

CREATE_UNICODE_ENVIRONMENT = 0x00000400
WAIT_TIMEOUT = 0x00000102

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
MK_LBUTTON = 0x0001
VK_RETURN = 0x0D
VK_F5 = 0x74

#: Auxiliary HMISimulator windows (variable monitor tables) that appear before
#: or alongside the main ``HMIRuntime`` bezel window and must never be captured.
_AUXILIARY_TITLE_MARKERS = (
    "变量监控",
    "监控表",
    "变量表",
    "variable monitor",
    "tag monitor",
    "watch table",
    "simulatortable",
)
#: Exact window titles belonging to auxiliary simulator tables (the actual HMI
#: bezel screen window is always titled ``HMIRuntime``).
_AUXILIARY_EXACT_TITLES = frozenset({"hmisimulator"})
_PREFERRED_MAIN_TITLES = frozenset({"hmiruntime"})

_MIN_MAIN_WINDOW_SIZE = (200, 150)

#: Callback prototype for ``EnumDesktopWindows``.  Defined at module level so
#: both the DLL signature and the callback instance share the exact same type
#: (separately created ``WINFUNCTYPE`` classes are not interchangeable).
_WNDENUMPROC = (
    ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    if sys.platform == "win32"
    else None
)


class SimulatorError(RuntimeError):
    """Raised when the hidden-desktop simulator pipeline cannot proceed."""


# ---------------------------------------------------------------------------
# Win32 declarations (64-bit safe: all pointers are c_void_p/HANDLE).
# ---------------------------------------------------------------------------
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _STARTUPINFO(ctypes.Structure):
    """Full ``STARTUPINFOW`` layout so ``lpDesktop`` reaches ``CreateProcessW``.

    ``subprocess.STARTUPINFO`` is only a partial wrapper in CPython and does not
    forward ``lpDesktop`` to the Win32 API, which silently leaves the child on
    the caller's desktop.  The simulator therefore launches through
    ``CreateProcessW`` directly.
    """

    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _require_windows(what: str) -> None:
    if sys.platform != "win32":
        raise SimulatorError(f"{what} is only available on Windows.")


@lru_cache(maxsize=1)
def _user32() -> Any:
    """Return the configured ``user32`` DLL handle (Windows only)."""
    _require_windows("Hidden-desktop simulator verification")
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    user32.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL
    user32.EnumDesktopWindows.argtypes = [
        wintypes.HANDLE,
        _WNDENUMPROC,
        wintypes.LPARAM,
    ]
    user32.EnumDesktopWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.GetProcessWindowStation.argtypes = []
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
    try:
        user32.SetProcessDPIAware.argtypes = []
        user32.SetProcessDPIAware.restype = wintypes.BOOL
        user32.SetProcessDPIAware()
    except AttributeError:
        pass
    return user32


@lru_cache(maxsize=1)
def _gdi32() -> Any:
    """Return the configured ``gdi32`` DLL handle (Windows only)."""
    _require_windows("Hidden-desktop simulator verification")
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    return gdi32


@lru_cache(maxsize=1)
def _kernel32() -> Any:
    """Return the configured ``kernel32`` DLL handle (Windows only)."""
    _require_windows("Hidden-desktop simulator verification")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFO),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.SetProcessAffinityMask.argtypes = [
        wintypes.HANDLE,
        ctypes.c_size_t,
    ]
    kernel32.SetProcessAffinityMask.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _window_station_name(user32: Any) -> str:
    """Return the name of the current process window station (usually ``WinSta0``)."""
    hwinsta = user32.GetProcessWindowStation()
    if not hwinsta:
        return "WinSta0"
    needed = wintypes.DWORD(0)
    user32.GetUserObjectInformationW(hwinsta, UOI_NAME, None, 0, ctypes.byref(needed))
    size = int(needed.value)
    if size <= 0:
        size = 512
    buf = ctypes.create_unicode_buffer(max(1, size // ctypes.sizeof(ctypes.c_wchar)))
    if not user32.GetUserObjectInformationW(
        hwinsta, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
    ):
        return "WinSta0"
    return buf.value or "WinSta0"


class HiddenDesktop:
    """Temporary isolated Windows desktop, released reliably on context exit.

    The desktop is never switched onto the calling thread: the simulator
    process is placed on it through ``STARTUPINFO.lpDesktop`` (the
    station-qualified :attr:`qualified_name`), so the user's current desktop
    remains untouched.
    """

    def __init__(self, name: str | None = None) -> None:
        self.name = name or f"itpeasy_sim_{uuid.uuid4().hex[:10]}"
        self.close_error: str | None = None
        self._hdesk = 0
        self._user32: Any = None

    def __enter__(self) -> "HiddenDesktop":
        _require_windows("CreateDesktopW")
        user32 = _user32()
        hdesk = user32.CreateDesktopW(
            self.name, None, None, 0, GENERIC_ALL, None
        )
        if not hdesk:
            raise SimulatorError(
                f"CreateDesktopW('{self.name}') failed (WinError {ctypes.get_last_error()})"
            )
        self._user32 = user32
        self._hdesk = int(hdesk)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        hdesk = self._hdesk
        self._hdesk = 0
        if not hdesk:
            return False
        close_error: SimulatorError | None = None
        try:
            user32 = self._user32 or _user32()
            if not user32.CloseDesktop(hdesk):
                close_error = SimulatorError(
                    f"CloseDesktop('{self.name}') failed (WinError {ctypes.get_last_error()})"
                )
        except Exception as close_exc:  # noqa: BLE001 - never mask the original error
            close_error = SimulatorError(
                f"CloseDesktop('{self.name}') failed: {close_exc}"
            )
        if close_error is not None:
            if exc_type is None:
                raise close_error
            self.close_error = str(close_error)
        return False

    @property
    def hdesk(self) -> int:
        if not self._hdesk:
            raise SimulatorError("Hidden desktop is not open; use it as a context manager.")
        return int(self._hdesk)

    @property
    def qualified_name(self) -> str:
        """Station-qualified desktop name for ``STARTUPINFO.lpDesktop``."""
        return f"{_window_station_name(_user32() if self._user32 is None else self._user32)}\\{self.name}"


# ---------------------------------------------------------------------------
# Window enumeration / capture
# ---------------------------------------------------------------------------
def enum_desktop_windows(hdesk: int) -> list[tuple[int, str, int]]:
    """Enumerate visible top-level windows on ``hdesk`` as ``(hwnd, title, pid)``."""
    user32 = _user32()
    results: list[tuple[int, str, int]] = []

    @_WNDENUMPROC
    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        length = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(max(1, length + 1))
        if length > 0:
            user32.GetWindowTextW(hwnd, title_buf, length + 1)
        results.append((int(hwnd), title_buf.value, int(pid.value)))
        return True

    ctypes.set_last_error(0)
    if not user32.EnumDesktopWindows(hdesk, _callback, 0):
        # Windows returns FALSE with a zero last-error for a desktop that has
        # no windows yet (a freshly created hidden desktop); that is an empty
        # enumeration, not a failure.  Real failures set an error code.
        error = ctypes.get_last_error()
        if error:
            raise SimulatorError(
                f"EnumDesktopWindows(0x{int(hdesk):X}) failed (WinError {error})"
            )
    return results


def _query_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _rgb_has_content(rgb: bytes) -> bool:
    return any(rgb)


def _read_dib_rgb(pointer: ctypes.c_void_p, width: int, height: int) -> bytes:
    if not pointer or not pointer.value:
        raise SimulatorError("CreateDIBSection returned no pixel buffer.")
    bgra = ctypes.string_at(pointer.value, width * height * 4)
    rgb = bytearray(width * height * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    return bytes(rgb)


def capture_window_rgb(hwnd: int) -> tuple[int, int, bytes]:
    """Capture an HWND as top-down 24-bit RGB.

    Tries ``PrintWindow(PW_RENDERFULLCONTENT=2)`` -> ``PrintWindow(0)`` ->
    ``BitBlt(SRCCOPY)``; a completely black result from one method falls
    through to the next.  All GDI objects and DCs are released on every path.
    Returns ``(width, height, rgb_bytes)``.
    """
    _require_windows("Window capture")
    user32 = _user32()
    gdi32 = _gdi32()

    bounds = _query_window_rect(hwnd)
    if bounds is None:
        raise SimulatorError(f"GetWindowRect(0x{int(hwnd):X}) failed")
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    if width <= 1 or height <= 1:
        raise SimulatorError(f"Window 0x{int(hwnd):X} has invalid size {width}x{height}")

    hdc_win = user32.GetWindowDC(hwnd)
    if not hdc_win:
        raise SimulatorError("GetWindowDC returned null")
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    if not hdc_mem:
        user32.ReleaseDC(hwnd, hdc_win)
        raise SimulatorError("CreateCompatibleDC failed")

    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # negative = top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB

    pv_bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(
        hdc_win, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(pv_bits), None, 0
    )
    if not hbmp:
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)
        raise SimulatorError("CreateDIBSection failed")

    old_obj = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        captured: bytes | None = None
        for flag in (PW_RENDERFULLCONTENT, PW_DEFAULT):
            if user32.PrintWindow(hwnd, hdc_mem, flag):
                candidate = _read_dib_rgb(pv_bits, width, height)
                if _rgb_has_content(candidate):
                    captured = candidate
                    break
        if captured is None and gdi32.BitBlt(
            hdc_mem, 0, 0, width, height, hdc_win, 0, 0, SRCCOPY
        ):
            candidate = _read_dib_rgb(pv_bits, width, height)
            if _rgb_has_content(candidate):
                captured = candidate
        if captured is None:
            raise SimulatorError("GDI PrintWindow/BitBlt returned a blank image")
        return width, height, captured
    finally:
        gdi32.SelectObject(hdc_mem, old_obj)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


# ---------------------------------------------------------------------------
# Pure helpers: viewport math, PNG encoding, frame diff
# ---------------------------------------------------------------------------
def compute_viewport_offset(
    window_size: tuple[int, int],
    screen_size: tuple[int, int] | None = None,
    explicit_offset: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Return the ``(ox, oy)`` HMI viewport origin inside the simulator window."""
    if explicit_offset is not None:
        return (int(explicit_offset[0]), int(explicit_offset[1]))
    if not screen_size:
        return (115, 206)
    win_w, win_h = int(window_size[0]), int(window_size[1])
    scr_w, scr_h = int(screen_size[0]), int(screen_size[1])
    return (max(0, (win_w - scr_w) // 2), max(0, (win_h - scr_h) // 2))


def detect_viewport_offset_rgb(
    width: int,
    height: int,
    rgb: bytes,
    screen_size: tuple[int, int] | None,
    *,
    fallback_offset: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Detect the true ``(ox, oy)`` HMI viewport origin from a 24-bit RGB capture.

    HMISimulator skins often have asymmetric vertical bezels (e.g. ``800x480``
    inside ``1044x788`` sits at ``(122, 118)``, not centered ``(122, 154)``).
    Locates the ``(sw x sh)`` viewport boundary seams where the bezel meets the
    screen on all four sides, falling back to ``fallback_offset`` (or centered
    estimate) when no strong seam is present.
    """
    default_fb = (
        fallback_offset
        if fallback_offset is not None
        else compute_viewport_offset((width, height), screen_size=screen_size)
    )
    if not screen_size or not rgb or len(rgb) != width * height * 3:
        return default_fb
    sw, sh = int(screen_size[0]), int(screen_size[1])
    if sw <= 0 or sh <= 0 or width < sw or height < sh:
        return default_fb
    if width == sw and height == sh:
        return (0, 0)

    def _score_span_pairs(
        edge_scores: list[float], span: int, limit: int, prefer_center: float | None = None
    ) -> tuple[int | None, float]:
        best_pos: int | None = None
        best_score = -1.0
        for pos in range(0, limit - span + 1):
            s_a = edge_scores[pos] if pos > 0 else edge_scores[pos + span]
            s_b = edge_scores[pos + span] if (pos + span) < limit else edge_scores[pos]
            score = min(s_a, s_b) * 2.0 + 0.5 * (s_a + s_b)
            out_a = edge_scores[pos - 1] if pos >= 2 else 0.0
            out_b = edge_scores[pos + span + 1] if (pos + span + 1) < limit else 0.0
            score -= 0.15 * (out_a + out_b)
            if prefer_center is not None:
                score -= 0.02 * abs(pos - prefer_center) / max(1.0, float(limit))
            if score > best_score:
                best_score = score
                best_pos = pos
        return best_pos, best_score

    row_stride = width * 3
    center_ox = (width - sw) / 2.0

    # Step 1: horizontal seam search over central vertical band (subsampled by 2 rows for speed).
    y_band0 = min(height // 4, max(0, (height - sh) // 2))
    y_band1 = max(height - height // 4, min(height, y_band0 + sh))
    if y_band1 - y_band0 < min(sh // 2, 100):
        y_band0, y_band1 = 0, height
    y_rows = range(y_band0, y_band1, 2)
    denom_y = float(len(y_rows) or 1)
    col_score = [0.0] * (width + 1)
    for x in range(1, width):
        hits = 0
        dx_off = x * 3
        for y in y_rows:
            i = y * row_stride + dx_off
            if (
                abs(rgb[i] - rgb[i - 3]) >= 12
                or abs(rgb[i + 1] - rgb[i - 2]) >= 12
                or abs(rgb[i + 2] - rgb[i - 1]) >= 12
            ):
                hits += 1
        col_score[x] = hits / denom_y
    best_ox, best_x_score = _score_span_pairs(col_score, sw, width, prefer_center=center_ox)
    if best_ox is None or best_x_score < 0.7:
        return default_fb

    # Step 2: vertical seam search over [best_ox, best_ox + sw) (subsampled by 2 cols).
    x_cols = range(best_ox, best_ox + sw, 2)
    denom_x = float(len(x_cols) or 1)
    row_score = [0.0] * (height + 1)
    for y in range(1, height):
        hits = 0
        cur_row = y * row_stride
        prev_row = cur_row - row_stride
        for x in x_cols:
            c = x * 3
            if (
                abs(rgb[cur_row + c] - rgb[prev_row + c]) >= 12
                or abs(rgb[cur_row + c + 1] - rgb[prev_row + c + 1]) >= 12
                or abs(rgb[cur_row + c + 2] - rgb[prev_row + c + 2]) >= 12
            ):
                hits += 1
        row_score[y] = hits / denom_x
    best_oy, best_y_score = _score_span_pairs(row_score, sh, height)
    if best_oy is None or best_y_score < 0.7:
        return default_fb

    # Step 3: refine horizontal seam over exact [best_oy, best_oy + sh).
    y_rows2 = range(best_oy, best_oy + sh, 2)
    denom_y2 = float(len(y_rows2) or 1)
    col_score2 = [0.0] * (width + 1)
    for x in range(1, width):
        hits = 0
        dx_off = x * 3
        for y in y_rows2:
            i = y * row_stride + dx_off
            if (
                abs(rgb[i] - rgb[i - 3]) >= 12
                or abs(rgb[i + 1] - rgb[i - 2]) >= 12
                or abs(rgb[i + 2] - rgb[i - 1]) >= 12
            ):
                hits += 1
        col_score2[x] = hits / denom_y2
    best_ox2, best_x_score2 = _score_span_pairs(col_score2, sw, width, prefer_center=center_ox)
    if best_ox2 is None or best_x_score2 < 0.7:
        return default_fb

    return (int(best_ox2), int(best_oy))


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_rgb_png(width: int, height: int, rgb_bytes: bytes) -> bytes:
    """Encode top-down 24-bit RGB bytes into a standard 8-bit RGB PNG."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid image dimensions: {width}x{height}")
    stride = width * 3
    expected = stride * height
    if len(rgb_bytes) < expected:
        raise ValueError(
            f"Pixel buffer too small: got {len(rgb_bytes)}, expected {expected}"
        )

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # PNG filter type 0 (None)
        start = y * stride
        raw_rows.extend(rgb_bytes[start : start + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def save_rgb_png(path: Path, width: int, height: int, rgb_bytes: bytes) -> Path:
    """Encode an RGB frame to PNG and write it to ``path``; returns the path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(encode_rgb_png(width, height, rgb_bytes))
    return target


def compute_frame_diff_ratio(
    before_rgb: bytes,
    after_rgb: bytes,
    *,
    channel_threshold: int = 12,
) -> float:
    """Return the fraction (0.0-1.0) of pixels whose RGB changed beyond threshold.

    A pixel counts as changed when any channel differs by strictly more than
    ``channel_threshold``.  Mismatched frame sizes raise ``ValueError`` so the
    caller can decide whether a resize is itself a reaction.
    """
    if len(before_rgb) != len(after_rgb):
        raise ValueError(
            f"Frame size mismatch: {len(before_rgb)} vs {len(after_rgb)} bytes"
        )
    if not before_rgb:
        raise ValueError("Frames must not be empty")
    if len(before_rgb) % 3:
        raise ValueError("RGB frame length must be a multiple of 3")

    threshold = max(0, int(channel_threshold))
    total = len(before_rgb) // 3
    changed = 0
    for offset in range(0, len(before_rgb), 3):
        if (
            abs(before_rgb[offset] - after_rgb[offset]) > threshold
            or abs(before_rgb[offset + 1] - after_rgb[offset + 1]) > threshold
            or abs(before_rgb[offset + 2] - after_rgb[offset + 2]) > threshold
        ):
            changed += 1
    return changed / total


# ---------------------------------------------------------------------------
# Window-targeted input (never touches the foreground desktop)
# ---------------------------------------------------------------------------
def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def post_click(hwnd: int, client_x: int, client_y: int) -> bool:
    """Post ``WM_ACTIVATE`` + ``WM_MOUSEMOVE`` + ``WM_LBUTTONDOWN`` + ``WM_LBUTTONUP`` to ``hwnd``."""
    user32 = _user32()
    lparam = _make_lparam(client_x, client_y)
    # Hidden-desktop Qt4 windows (such as HMISimulator) ignore posted mouse
    # clicks unless activated first; posting WM_ACTIVATE stays strictly inside
    # the isolated hidden desktop without touching foreground focus.
    user32.PostMessageW(hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
    time.sleep(0.02)
    if not user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam):
        return False
    time.sleep(0.04)
    if not user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lparam):
        return False
    time.sleep(0.05)
    return bool(user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lparam))


def post_key(hwnd: int, vk_code: int) -> bool:
    """Post ``WM_KEYDOWN`` + ``WM_KEYUP`` for ``vk_code`` to ``hwnd``."""
    user32 = _user32()
    vk = int(vk_code)
    scan = int(user32.MapVirtualKeyW(vk, 0) or 0)
    key_down = 1 | (scan << 16)
    key_up = key_down | 0xC0000000
    if not user32.PostMessageW(hwnd, WM_KEYDOWN, vk, key_down):
        return False
    time.sleep(0.03)
    return bool(user32.PostMessageW(hwnd, WM_KEYUP, vk, key_up))


# ---------------------------------------------------------------------------
# Verification models
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class SimulatorStep:
    """One interaction step: ``capture`` (snapshot), ``click``, or ``wait``."""

    name: str
    action: str
    x: int | None = None
    y: int | None = None
    wait_s: float = 0.6


@dataclass(slots=True)
class SimulatorStepResult:
    name: str
    action: str
    screenshot_path: str | None
    diff_ratio: float | None
    reacted: bool | None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "action": self.action,
            "screenshot_path": self.screenshot_path,
            "diff_ratio": self.diff_ratio,
            "reacted": self.reacted,
            "note": self.note,
        }


@dataclass(slots=True)
class SimulatorVerifyResult:
    status: str
    project_dir: str
    artifacts: dict[str, Any]
    initial_screenshot: str | None
    steps: tuple[SimulatorStepResult, ...]
    reacted_count: int
    error: str | None = None
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "project_dir": self.project_dir,
            "artifacts": dict(self.artifacts),
            "initial_screenshot": self.initial_screenshot,
            "steps": [step.to_dict() for step in self.steps],
            "reacted_count": self.reacted_count,
            "error": self.error,
            "error_code": self.error_code,
        }


# ---------------------------------------------------------------------------
# Default hooks (replaceable for GUI-free unit testing)
# ---------------------------------------------------------------------------
def _environment_block(env: dict[str, str]) -> Any:
    """Build a sorted double-NUL-terminated Unicode environment block."""
    entries = sorted(env.items(), key=lambda item: item[0].upper())
    block = "\0".join(f"{key}={value}" for key, value in entries) + "\0\0"
    return ctypes.create_unicode_buffer(block)


class _Win32Process:
    """Process created by ``CreateProcessW`` with the ``Popen`` poll/wait surface."""

    def __init__(self, pid: int, handle: int | None, argv: Sequence[str]) -> None:
        self.pid = int(pid)
        self.argv = list(argv)
        self.returncode: int | None = None
        self._handle = int(handle) if handle else None

    def poll(self) -> int | None:
        if self.returncode is not None or not self._handle:
            return self.returncode
        if int(_kernel32().WaitForSingleObject(self._handle, 0)) == WAIT_TIMEOUT:
            return None
        return self._read_exit_code()

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is not None or not self._handle:
            return self.returncode if self.returncode is not None else 0
        timeout_ms = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        status = int(_kernel32().WaitForSingleObject(self._handle, timeout_ms))
        if status == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        return self._read_exit_code()

    def terminate(self) -> None:
        if self.poll() is None and self._handle:
            _kernel32().TerminateProcess(self._handle, 1)

    def kill(self) -> None:
        self.terminate()

    def set_affinity_mask(self, mask: int) -> bool:
        """Restrict process CPU affinity (best-effort; returns True on success)."""
        if not self._handle or int(mask) <= 0:
            return False
        return bool(_kernel32().SetProcessAffinityMask(self._handle, int(mask)))

    def _read_exit_code(self) -> int:
        kernel32 = _kernel32()
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            code.value = 0
        self.returncode = int(code.value)
        self._close_handle()
        return self.returncode

    def _close_handle(self) -> None:
        if self._handle:
            _kernel32().CloseHandle(self._handle)
        self._handle = None


def _default_process_launcher(
    exe: Path, argv: Sequence[str], desktop_name: str | None
) -> Any:
    """Start ``exe`` on ``desktop_name`` through ``CreateProcessW``.

    ``subprocess.Popen`` cannot host a child on a named desktop because
    CPython's partial ``STARTUPINFO`` never forwards ``lpDesktop``; the full
    ``STARTUPINFOW`` structure used here does.
    """
    _require_windows("Hidden-desktop simulator launch")
    env = dict(os.environ)
    env["__COMPAT_LAYER"] = "RunAsInvoker"
    command_line = ctypes.create_unicode_buffer(
        subprocess.list2cmdline([str(exe), *argv])
    )
    startupinfo = _STARTUPINFO()
    startupinfo.cb = ctypes.sizeof(_STARTUPINFO)
    if desktop_name:
        startupinfo.lpDesktop = str(desktop_name)
    process_info = _PROCESS_INFORMATION()

    kernel32 = _kernel32()
    created = kernel32.CreateProcessW(
        None,
        command_line,
        None,
        None,
        False,
        CREATE_UNICODE_ENVIRONMENT,
        _environment_block(env),
        str(exe.parent),
        ctypes.byref(startupinfo),
        ctypes.byref(process_info),
    )
    if not created:
        raise SimulatorError(
            f"CreateProcessW('{exe}') failed (WinError {ctypes.get_last_error()})"
        )
    if process_info.hThread:
        kernel32.CloseHandle(process_info.hThread)
    return _Win32Process(
        pid=int(process_info.dwProcessId),
        handle=process_info.hProcess,
        argv=[str(exe), *argv],
    )


def _default_window_finder(
    desktop: Any,
    pid: int,
    *,
    min_size: tuple[int, int] | None = None,
) -> int:
    """Pick the main HMI bezel window (``HMIRuntime``) owned by ``pid`` on ``desktop``.

    ``HMISimulator.exe`` creates two top-level ``QWidget`` windows: an auxiliary
    variable monitor table titled ``HMISimulator`` (typically ``~1022x406``) and
    the actual frameless HMI screen bezel titled ``HMIRuntime`` whose dimensions
    vary dynamically with the project's HMI resolution (e.g. ``480x272`` up to
    ``1920x1080``). Filtering out ``HMISimulator`` by title and preferring
    ``HMIRuntime`` works reliably across all HMI screen sizes without assuming a
    fixed bezel size.
    """
    req_w = max(_MIN_MAIN_WINDOW_SIZE[0], int(min_size[0])) if min_size else _MIN_MAIN_WINDOW_SIZE[0]
    req_h = max(_MIN_MAIN_WINDOW_SIZE[1], int(min_size[1])) if min_size else _MIN_MAIN_WINDOW_SIZE[1]
    best_hwnd = 0
    best_rank = (-1, -1)
    for hwnd, title, win_pid in enum_desktop_windows(desktop.hdesk):
        if win_pid != int(pid):
            continue
        folded = title.strip().casefold()
        if folded in _AUXILIARY_EXACT_TITLES or any(
            marker in folded for marker in _AUXILIARY_TITLE_MARKERS
        ):
            continue
        bounds = _query_window_rect(hwnd)
        if bounds is None:
            continue
        width = bounds[2] - bounds[0]
        height = bounds[3] - bounds[1]
        if width < req_w or height < req_h:
            continue
        priority = 2 if folded in _PREFERRED_MAIN_TITLES else 1
        rank = (priority, width * height)
        if rank > best_rank:
            best_hwnd, best_rank = hwnd, rank
    return best_hwnd


def _stop_process(process: Any, *, timeout: float = 5.0) -> None:
    """Terminate ``process`` unconditionally, escalating to ``kill`` on timeout."""
    poll = getattr(process, "poll", None)
    alive = True
    try:
        alive = poll() is None if callable(poll) else True
    except Exception:  # noqa: BLE001 - keep cleanup best-effort
        alive = True
    if alive:
        try:
            process.terminate()
        except Exception:  # noqa: BLE001
            pass

    wait = getattr(process, "wait", None)
    if not callable(wait):
        return
    try:
        try:
            wait(timeout=timeout)
        except TypeError:
            wait()
        return
    except Exception:  # noqa: BLE001 - TimeoutExpired or already-dead race
        pass
    try:
        kill = getattr(process, "kill", None)
        if callable(kill):
            kill()
        try:
            wait(timeout=1.0)
        except TypeError:
            wait()
    except Exception:  # noqa: BLE001
        pass


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", str(text)).strip("._-")
    return cleaned or "step"


def _project_name(project_dir: Path) -> str:
    try:
        candidates = [
            path
            for path in project_dir.glob("*.hmiproj")
            if ".bak" not in path.name.lower()
        ]
    except OSError:
        candidates = []
    if len(candidates) == 1:
        return candidates[0].stem
    return project_dir.name or "hmi"


def _normalise_steps(steps: Sequence[SimulatorStep]) -> tuple[SimulatorStep, ...]:
    out: list[SimulatorStep] = []
    for index, step in enumerate(steps, 1):
        if not isinstance(step, SimulatorStep):
            raise ValueError(f"steps[{index - 1}] must be a SimulatorStep")
        if step.action not in ("capture", "click", "wait"):
            raise ValueError(
                f"steps[{index - 1}] has unsupported action {step.action!r}"
            )
        if step.action == "click" and (step.x is None or step.y is None):
            raise ValueError(f"click step {step.name!r} requires x and y coordinates")
        out.append(step)
    return tuple(out)


def _wait_for_window(
    finder: Callable[[Any, int], int],
    desktop: Any,
    pid: int,
    timeout_s: float,
    poll_interval_s: float,
    sleep_fn: Callable[[float], None],
) -> int:
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        hwnd = int(finder(desktop, pid) or 0)
        if hwnd:
            return hwnd
        if time.monotonic() >= deadline:
            return 0
        sleep_fn(max(0.01, float(poll_interval_s)))


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def _artifact_incomplete_message(artifacts: CompileArtifactsStatus) -> str:
    """把结构缺失与资源缺失合成一条可操作的中文诊断。"""
    parts = [f"compile artifacts incomplete ({artifacts.stage})"]
    if artifacts.missing:
        parts.append("missing: " + ", ".join(artifacts.missing))
    if artifacts.resource_missing:
        parts.append(
            "resources not packed in runtime.bin: " + ", ".join(artifacts.resource_missing)
        )
    if artifacts.runtime_bin_parse_error:
        parts.append("runtime.bin parse: " + artifacts.runtime_bin_parse_error)
    return "; ".join(parts)


def run_simulator_verification(
    project_dir: str | Path,
    *,
    steps: Sequence[SimulatorStep] | None = None,
    output_dir: str | Path | None = None,
    simulator_exe: str | Path | None = None,
    screen_size: tuple[int, int] | None = None,
    explicit_offset: tuple[int, int] | None = None,
    window_timeout_s: float = 30.0,
    window_poll_interval_s: float = 0.2,
    settle_seconds: float = 2.0,
    desktop_factory: Callable[[], Any] | None = None,
    process_launcher: Callable[[Path, Sequence[str], str | None], Any] | None = None,
    window_finder: Callable[[Any, int], int] | None = None,
    window_capturer: Callable[[int], tuple[int, int, bytes]] | None = None,
    click_sender: Callable[[int, int, int], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> SimulatorVerifyResult:
    """Run ``HMISimulator.exe`` on a hidden desktop and verify screen reactions.

    Step ``x``/``y`` are HMI canvas coordinates; the viewport offset derived
    from ``screen_size``/``explicit_offset`` is added before posting the click.
    ``reacted_count`` counts click steps whose frame diff is non-zero.  When
    click steps exist but none changed the canvas the result is ``no_reaction``.

    Every dependency is injectable (desktop, launcher, finder, capturer, click
    sender, sleep) so the full pipeline is testable without a GUI.
    """
    root = Path(project_dir).expanduser()
    artifacts = inspect_compile_artifacts(root)
    lock = check_runtime_db_locks(root)

    def _blocked(error: str, error_code: str | None = None) -> SimulatorVerifyResult:
        return SimulatorVerifyResult(
            status="blocked",
            project_dir=str(root),
            artifacts=artifacts.to_dict(),
            initial_screenshot=None,
            steps=(),
            reacted_count=0,
            error=error,
            error_code=error_code,
        )

    # runtime.db 被占用时禁止启动模拟器：ITP 打包会静默丢资源，截图不可信。
    if lock.locked:
        return _blocked(lock.error or "runtime.db is locked by another process", lock.error_code)

    # Honesty gate: never launch the simulator on a half-written compile.
    if not artifacts.complete:
        return _blocked(_artifact_incomplete_message(artifacts))

    try:
        normalised_steps = _normalise_steps(steps or ())
    except ValueError as exc:
        return SimulatorVerifyResult(
            status="failed",
            project_dir=str(root),
            artifacts=artifacts.to_dict(),
            initial_screenshot=None,
            steps=(),
            reacted_count=0,
            error=str(exc),
        )

    exe: Path | None
    if simulator_exe is not None:
        exe = Path(str(simulator_exe)).expanduser()
    else:
        exe = find_simulator_executable()
    if exe is None or not exe.is_file():
        return _blocked(f"HMISimulator.exe not found: {exe}")

    if desktop_factory is None and sys.platform != "win32":
        return _blocked(
            "Hidden-desktop simulator verification is only supported on Windows."
        )

    out_dir = (
        Path(output_dir).expanduser() if output_dir is not None else root / "_verify"
    )
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return SimulatorVerifyResult(
            status="failed",
            project_dir=str(root),
            artifacts=artifacts.to_dict(),
            initial_screenshot=None,
            steps=(),
            reacted_count=0,
            error=f"cannot create output directory {out_dir}: {exc}",
        )

    sleep = sleep_fn or time.sleep
    launcher_hook = process_launcher or _default_process_launcher
    if window_finder is not None:
        finder = window_finder
    elif screen_size is not None:
        finder = lambda desk, pid: _default_window_finder(desk, pid, min_size=screen_size)
    else:
        finder = _default_window_finder
    capturer = window_capturer or capture_window_rgb
    clicker = click_sender or post_click

    argv = [str(root.resolve()), _project_name(root)]
    step_results: list[SimulatorStepResult] = []
    initial_path: str | None = None
    previous_rgb: bytes | None = None
    last_size = (0, 0)
    failure: str | None = None
    click_count = 0

    try:
        with ExitStack() as stack:
            try:
                desktop = stack.enter_context(
                    desktop_factory() if desktop_factory is not None else HiddenDesktop()
                )
            except SimulatorError as exc:
                return _blocked(f"hidden desktop unavailable: {exc}")

            process = launcher_hook(exe, argv, desktop.qualified_name)
            stack.callback(_stop_process, process)

            hwnd = _wait_for_window(
                finder,
                desktop,
                int(process.pid),
                window_timeout_s,
                window_poll_interval_s,
                sleep,
            )
            if not hwnd and window_finder is None and screen_size is not None:
                # Fallback to any main-sized window if screen_size filter was stricter than the bezel.
                hwnd = int(_default_window_finder(desktop, int(process.pid)) or 0)
            if not hwnd:
                return SimulatorVerifyResult(
                    status="failed",
                    project_dir=str(root),
                    artifacts=artifacts.to_dict(),
                    initial_screenshot=None,
                    steps=(),
                    reacted_count=0,
                    error=(
                        f"simulator window did not appear within {window_timeout_s:g}s "
                        f"(pid {process.pid})"
                    ),
                )

            if settle_seconds > 0:
                sleep(float(settle_seconds))
                # Re-query after settle so if an auxiliary window appeared first
                # and the larger main HMI bezel window finished initializing during
                # settle, we upgrade to the main bezel window before capturing.
                refreshed = int(finder(desktop, int(process.pid)) or 0)
                if refreshed:
                    hwnd = refreshed

            width, height, initial_rgb = capturer(hwnd)
            initial_path = str(
                save_rgb_png(out_dir / "initial.png", width, height, initial_rgb)
            )
            previous_rgb = initial_rgb
            last_size = (width, height)

            for index, step in enumerate(normalised_steps, 1):
                row = SimulatorStepResult(
                    name=step.name,
                    action=step.action,
                    screenshot_path=None,
                    diff_ratio=None,
                    reacted=None,
                )
                if step.action == "click":
                    click_count += 1
                    if explicit_offset is not None:
                        offset = compute_viewport_offset(
                            last_size,
                            screen_size=screen_size,
                            explicit_offset=explicit_offset,
                        )
                    else:
                        offset = detect_viewport_offset_rgb(
                            last_size[0],
                            last_size[1],
                            previous_rgb,
                            screen_size,
                        )
                    delivered = bool(
                        clicker(
                            hwnd,
                            int(step.x or 0) + offset[0],
                            int(step.y or 0) + offset[1],
                        )
                    )
                    if not delivered:
                        row.note = "click message was not delivered"
                        failure = (
                            f"click step {step.name!r} could not be delivered "
                            "to the simulator window"
                        )
                    sleep(max(0.0, float(step.wait_s)))
                elif step.action == "wait":
                    sleep(max(0.0, float(step.wait_s)))

                width, height, frame = capturer(hwnd)
                size_changed = (width, height) != last_size or len(frame) != len(
                    previous_rgb
                )
                if size_changed:
                    ratio = 1.0
                    row.note = (row.note + "; " if row.note else "") + (
                        "frame size changed"
                    )
                else:
                    ratio = compute_frame_diff_ratio(previous_rgb, frame)
                row.diff_ratio = ratio
                row.reacted = ratio > 0.0
                row.screenshot_path = str(
                    save_rgb_png(
                        out_dir / f"step_{index:02d}_{_slug(step.name)}.png",
                        width,
                        height,
                        frame,
                    )
                )
                step_results.append(row)
                previous_rgb = frame
                last_size = (width, height)
                if failure is not None:
                    break

            reacted_count = sum(
                1
                for row in step_results
                if row.action == "click" and row.reacted
            )
            if failure is not None:
                status, error = "failed", failure
            elif click_count and reacted_count == 0:
                status = "no_reaction"
                error = "click steps produced no visible pixel change"
            else:
                status, error = "passed", None

            return SimulatorVerifyResult(
                status=status,
                project_dir=str(root),
                artifacts=artifacts.to_dict(),
                initial_screenshot=initial_path,
                steps=tuple(step_results),
                reacted_count=reacted_count,
                error=error,
            )
    except SimulatorError as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - report, never fake a pass
        error = f"{type(exc).__name__}: {exc}"

    reacted_count = sum(
        1 for row in step_results if row.action == "click" and row.reacted
    )
    return SimulatorVerifyResult(
        status="failed",
        project_dir=str(root),
        artifacts=artifacts.to_dict(),
        initial_screenshot=initial_path,
        steps=tuple(step_results),
        reacted_count=reacted_count,
        error=error,
    )


# ---------------------------------------------------------------------------
# Post-compile UserScripts.js audit (vendor QtScript compilation defects)
# ---------------------------------------------------------------------------
_JS_COMMENT_OR_STRING_RE = re.compile(
    r"""//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
)
_JS_BAD_LHS_RE = re.compile(r"JS_SmartTags\([^)]+\)\s*=(?!=)")
_JS_FUNC_RE = re.compile(r"\bfunction\s+([^\s(]+)\s*\(")
_JS_RAW_SMARTTAGS_RE = re.compile(r"(?<!JS_)\bSmartTags\s*\([^)\r\n]*\)?")


def _strip_js_comments_and_strings_same_len(text: str) -> str:
    """Replace JS comments and string literals with same-length whitespace."""

    def _blank(match: re.Match[str]) -> str:
        chunk = match.group(0)
        return "".join("\n" if ch == "\n" else ("\r" if ch == "\r" else " ") for ch in chunk)

    return _JS_COMMENT_OR_STRING_RE.sub(_blank, text)


@dataclass(slots=True)
class CompiledScriptAuditResult:
    """Audit report for vendor-compiled ``obj/images/UserScripts.js``."""

    present: bool
    bytes: int
    ok: bool
    bad_lhs: tuple[str, ...] = ()
    raw_smarttags: tuple[str, ...] = ()
    raw_smarttag_functions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "present": bool(self.present),
            "bytes": int(self.bytes),
            "ok": bool(self.ok),
            "bad_lhs": list(self.bad_lhs),
            "raw_smarttags": list(self.raw_smarttags),
            "raw_smarttag_functions": list(self.raw_smarttag_functions),
        }

    def issue_summary(self) -> str:
        issues: list[str] = []
        if self.raw_smarttags:
            fn_note = (
                f" in {list(self.raw_smarttag_functions[:8])}"
                if self.raw_smarttag_functions
                else ""
            )
            issues.append(
                f"raw SmartTags({len(self.raw_smarttags)}){fn_note}: {list(self.raw_smarttags[:5])}"
            )
        if self.bad_lhs:
            issues.append(
                f"bad JS_SmartTags LHS({len(self.bad_lhs)}): {list(self.bad_lhs[:5])}"
            )
        return "; ".join(issues)


def audit_compiled_user_scripts(project_dir: str | Path) -> CompiledScriptAuditResult:
    """Audit ``obj/images/UserScripts.js`` for vendor QtScript compilation defects.

    Catches two silent vendor compilation defects:
    1. ``bad_lhs``: malformed ``JS_SmartTags(id) = ...`` left when the vendor
       rewriter fails to convert an assignment into ``JS_SetValue``.
    2. ``raw_smarttags``: unrewritten ``SmartTags(...)`` left behind when the
       vendor compiler aborts mid-function on a script trap, which prevents
       ``runtime.bin`` packaging or fails silently at runtime.
    """
    path = Path(project_dir) / "obj" / "images" / "UserScripts.js"
    if not path.is_file():
        return CompiledScriptAuditResult(present=False, bytes=0, ok=True)
    text = path.read_text(encoding="utf-8", errors="replace")
    stripped = _strip_js_comments_and_strings_same_len(text)
    bad_lhs = tuple(_JS_BAD_LHS_RE.findall(stripped))
    func_spans = [(m.start(), m.group(1)) for m in _JS_FUNC_RE.finditer(stripped)]
    raw_smarttags: list[str] = []
    raw_funcs: list[str] = []
    seen_funcs: set[str] = set()
    for match in _JS_RAW_SMARTTAGS_RE.finditer(stripped):
        raw_smarttags.append(text[match.start() : match.end()].strip())
        enclosing: str | None = None
        for fpos, fname in func_spans:
            if fpos <= match.start():
                enclosing = fname
            else:
                break
        if enclosing and enclosing not in seen_funcs:
            seen_funcs.add(enclosing)
            raw_funcs.append(enclosing)
    return CompiledScriptAuditResult(
        present=True,
        bytes=len(text.encode("utf-8", errors="replace")),
        ok=not bad_lhs and not raw_smarttags,
        bad_lhs=bad_lhs,
        raw_smarttags=tuple(raw_smarttags),
        raw_smarttag_functions=tuple(raw_funcs),
    )


# ---------------------------------------------------------------------------
# Hidden-desktop official compilation (InoTouchPad.exe + F5)
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class CompileVerifyResult:
    """Outcome of one hidden-desktop ``InoTouchPad.exe`` official compile run."""

    status: str  # "compiled" | "blocked" | "failed"
    project_path: str | None
    project_dir: str
    artifacts: dict[str, Any]
    elapsed_s: float = 0.0
    dismissed_dialogs: int = 0
    diagnostic_screenshot: str | None = None
    script_audit: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None
    itp_open: dict[str, Any] | None = None
    attempts: int = 1
    crash_retries: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "project_path": self.project_path,
            "project_dir": self.project_dir,
            "artifacts": dict(self.artifacts),
            "elapsed_s": round(float(self.elapsed_s), 2),
            "dismissed_dialogs": int(self.dismissed_dialogs),
            "diagnostic_screenshot": self.diagnostic_screenshot,
            "script_audit": dict(self.script_audit) if self.script_audit is not None else None,
            "error": self.error,
            "error_code": self.error_code,
            "itp_open": dict(self.itp_open) if self.itp_open is not None else None,
            "attempts": int(self.attempts),
            "crash_retries": int(self.crash_retries),
        }


def _default_set_process_affinity(process: Any, mask: int) -> bool:
    """Apply CPU affinity mask to a launched process when supported."""
    setter = getattr(process, "set_affinity_mask", None)
    if not callable(setter):
        return False
    try:
        return bool(setter(int(mask)))
    except Exception:  # noqa: BLE001 - best-effort mitigator
        return False


def _poll_exit_code(process: Any) -> int | None:
    """Return the process exit code if exited, else ``None``."""
    poll = getattr(process, "poll", None)
    if not callable(poll):
        return None
    try:
        code = poll()
    except Exception:  # noqa: BLE001
        return None
    return None if code is None else int(code)


def _format_exit_code(code: int) -> str:
    """Format Win32 NTSTATUS/exit codes cleanly (e.g. ``0xC0000005``)."""
    val = int(code)
    if val < 0:
        return f"0x{val & 0xFFFFFFFF:08X} ({val})"
    if val >= 0x80000000:
        return f"0x{val:08X}"
    return str(val)


def _discover_single_hmiproj(project_dir: Path) -> Path | None:
    if project_dir.is_file() and project_dir.suffix.lower() == ".hmiproj":
        return project_dir
    if not project_dir.is_dir():
        return None
    candidates = sorted(
        p
        for p in project_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() == ".hmiproj"
        and ".bak" not in p.name.lower()
    )
    if len(candidates) == 1:
        return candidates[0]
    return None


def _clean_compile_outputs(project_dir: Path) -> None:
    obj_dir = project_dir / "obj"
    if obj_dir.is_dir():
        shutil.rmtree(obj_dir, ignore_errors=True)
    for name in ("runtime.ini", "runtime.db", "runtime.bin"):
        target = project_dir / name
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass


def _compile_artifact_snapshot(project_dir: Path) -> tuple[tuple[str, int, int], ...]:
    items: list[tuple[str, int, int]] = []
    for name in ("runtime.ini", "runtime.db", "runtime.bin"):
        path = project_dir / name
        if path.is_file():
            st = path.stat()
            items.append((name, int(st.st_size), int(st.st_mtime_ns)))
    obj_dir = project_dir / "obj"
    if obj_dir.is_dir():
        for path in sorted(obj_dir.glob("*.sr")):
            if path.is_file():
                st = path.stat()
                items.append((f"obj/{path.name}", int(st.st_size), int(st.st_mtime_ns)))
    return tuple(items)


def _is_window_enabled(hwnd: int) -> bool:
    if sys.platform != "win32":
        return True
    user32 = _user32()
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    return bool(user32.IsWindowEnabled(wintypes.HWND(hwnd)))


def _default_desktop_windows_for_pid(
    desktop: Any, pid: int
) -> list[tuple[int, str, bool, tuple[int, int, int, int] | None]]:
    out: list[tuple[int, str, bool, tuple[int, int, int, int] | None]] = []
    for hwnd, title, win_pid in enum_desktop_windows(desktop.hdesk):
        if win_pid != int(pid):
            continue
        out.append((hwnd, title, _is_window_enabled(hwnd), _query_window_rect(hwnd)))
    return out


def compile_project_hidden(
    project_dir: str | Path,
    *,
    editor_exe: str | Path | None = None,
    clean_existing: bool = True,
    window_timeout_s: float = 45.0,
    compile_timeout_s: float = 90.0,
    stable_seconds: float = 0.8,
    stale_script_check_seconds: float = 12.0,
    partial_output_stale_seconds: float = 20.0,
    poll_interval_s: float = 0.25,
    single_core_affinity: bool = True,
    max_crash_retries: int = 2,
    diagnostic_dir: str | Path | None = None,
    desktop_factory: Callable[[], Any] | None = None,
    process_launcher: Callable[[Path, Sequence[str], str | None], Any] | None = None,
    affinity_setter: Callable[[Any, int], bool] | None = None,
    window_enumerator: Callable[
        [Any, int], list[tuple[int, str, bool, tuple[int, int, int, int] | None]]
    ] | None = None,
    key_sender: Callable[[int, int], bool] | None = None,
    click_sender: Callable[[int, int, int], bool] | None = None,
    window_capturer: Callable[[int], tuple[int, int, bytes]] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    monotonic_fn: Callable[[], float] | None = None,
    project_window_finder: Callable[[str | Path], Sequence[Any]] | None = None,
) -> CompileVerifyResult:
    """Compile an ``.hmiproj`` silently via ``InoTouchPad.exe`` on a hidden desktop.

    Runs ``InoTouchPad.exe`` non-elevated (``__COMPAT_LAYER=RunAsInvoker``) on
    a temporary :class:`HiddenDesktop`, auto-accepts the legacy project-upgrade
    confirmation modal when present, sends ``VK_F5`` via ``PostMessageW``, and
    waits until ``obj/*.sr``, ``obj/runtime.db``, ``runtime.ini``,
    ``runtime.db`` and ``runtime.bin`` are all non-empty and stable.

    By default ``single_core_affinity=True`` binds the hidden compiler process
    to CPU 0 (``SetProcessAffinityMask(1)``) and ``max_crash_retries=2``
    detects premature process exit (such as the vendor MSVC 2008 non-thread-safe
    ``static QMutex`` race in ``ScreenModule.DLL`` when parallel threads compile
    multiple ``TrendView`` screens) and retries without wiping partial ``.sr``
    files already written to ``obj/``.

    A compile that reaches ``partial-output`` and then stops writing artifacts
    for ``partial_output_stale_seconds`` aborts early with a diagnostic instead
    of burning the full ``compile_timeout_s``.  The timer is reset by every
    artifact change, so slower machines that keep producing ``.sr`` files are
    not misclassified as failed.

    Refuses to launch when the **same project file** is already open in an
    ``InoTouchPad.exe`` window (InoTouchPad is single-instance per project
    file; different project files may run in parallel): the result is
    ``blocked`` with an ``itp_open`` recommendation pointing at
    ``itp_close_itp``.
    """
    raw_target = Path(project_dir)
    hmiproj = _discover_single_hmiproj(raw_target)
    root = hmiproj.parent if hmiproj is not None else raw_target
    if hmiproj is None:
        return CompileVerifyResult(
            status="blocked",
            project_path=None,
            project_dir=str(root),
            artifacts=inspect_compile_artifacts(root).to_dict(),
            error=f"expected exactly one .hmiproj file in {root}",
        )

    # 清理/编译前先确认 runtime.db 未被占用：否则 ITP 会静默跳过资源打包，
    # 产出的 runtime.bin 只剩 .sr，模拟器文字全空。
    lock = check_runtime_db_locks(root)
    if lock.locked:
        return CompileVerifyResult(
            status="blocked",
            project_path=str(hmiproj),
            project_dir=str(root),
            artifacts=inspect_compile_artifacts(root).to_dict(),
            error=lock.error,
            error_code=lock.error_code,
        )

    exe = Path(editor_exe) if editor_exe is not None else find_itp_executable()
    if exe is None or not exe.is_file():
        return CompileVerifyResult(
            status="blocked",
            project_path=str(hmiproj),
            project_dir=str(root),
            artifacts=inspect_compile_artifacts(root).to_dict(),
            error="InoTouchPad.exe not found; install InoTouchPad or configure vendor_dir",
        )

    # Guard against accidentally compiling inside the vendor install directory.
    try:
        root.resolve().relative_to(exe.parent.resolve())
        return CompileVerifyResult(
            status="blocked",
            project_path=str(hmiproj),
            project_dir=str(root),
            artifacts=inspect_compile_artifacts(root).to_dict(),
            error=f"refusing to compile inside protected vendor directory: {exe.parent}",
        )
    except ValueError:
        pass

    # InoTouchPad is single-instance *per project file*: the same .hmiproj
    # cannot be opened twice, but a different project may run in parallel.
    # Only block when the exact target file is already open; otherwise the
    # hidden compile would wait out ``compile_timeout_s`` or disturb that
    # project.  Never kill processes: hand save+close back to the caller.
    window_matcher = project_window_finder or find_exact_project_windows
    same_project_windows = list(window_matcher(hmiproj) or [])
    if same_project_windows:
        detected = [
            {
                "pid": int(getattr(win, "pid", 0) or 0),
                "name": "InoTouchPad.exe",
                "title": getattr(win, "title", None),
                "hwnd": getattr(win, "hwnd", None),
            }
            for win in same_project_windows
        ]
        pids = ", ".join(str(item["pid"]) for item in detected if item["pid"])
        recommendation = {
            "action": "save_and_close_itp",
            "tool": "itp_close_itp",
            "arguments": {
                "project_path": str(hmiproj),
                "save": True,
                "close": True,
            },
            "note": (
                "由 itpeasy 自动保存并关闭已打开同一工程文件的 InoTouchPad，"
                "然后重试隐藏编译；本工具不会结束未获授权的进程。"
            ),
        }
        return CompileVerifyResult(
            status="blocked",
            project_path=str(hmiproj),
            project_dir=str(root),
            artifacts=inspect_compile_artifacts(root).to_dict(),
            error=(
                "检测到同一工程文件已在 InoTouchPad 中打开"
                f"（PID {pids or 'unknown'}）：{hmiproj}。InoTouchPad 对同一工程文件"
                "单实例，隐藏编译不能同时打开同一文件；请先调用 itp_close_itp"
                "（save=true, close=true）保存并关闭后再重试；不同工程文件可并行，"
                "本工具不会结束未授权的进程。"
            ),
            itp_open={"detected": detected, "recommendation": recommendation},
        )

    if clean_existing:
        _clean_compile_outputs(root)

    desktop_ctor = desktop_factory or HiddenDesktop
    launcher = process_launcher or _default_process_launcher
    set_affinity = affinity_setter or _default_set_process_affinity
    enumerator = window_enumerator or _default_desktop_windows_for_pid
    send_key = key_sender or post_key
    send_click = click_sender or post_click
    capturer = window_capturer or capture_window_rgb
    sleep = sleep_fn or time.sleep
    clock = monotonic_fn or time.monotonic

    max_attempts = 1 + max(0, int(max_crash_retries))
    started = clock()
    dismissed_dialogs = 0
    diag_shot: str | None = None
    target_name = hmiproj.name.casefold()
    attempts_run = 0
    crash_retries = 0

    try:
        for attempt in range(1, max_attempts + 1):
            attempts_run = attempt
            crashed_exit_code: int | None = None
            crashed_phase = ""

            with ExitStack() as stack:
                desktop = stack.enter_context(desktop_ctor())
                desktop_name = getattr(
                    desktop, "qualified_name", getattr(desktop, "name", None)
                )
                process = launcher(exe, [str(hmiproj)], desktop_name)
                stack.callback(_stop_process, process)
                if single_core_affinity:
                    set_affinity(process, 1)

                editor_hwnd = 0
                dismissed_hwnds: set[int] = set()
                win_deadline = clock() + max(1.0, float(window_timeout_s))
                while clock() < win_deadline:
                    crashed_exit_code = _poll_exit_code(process)
                    if crashed_exit_code is not None:
                        crashed_phase = "window-ready"
                        break
                    pid_wins = enumerator(desktop, int(process.pid))
                    for hwnd, title, enabled, _rect in pid_wins:
                        if target_name in (title or "").casefold() and enabled:
                            editor_hwnd = hwnd
                            break
                    if editor_hwnd:
                        break
                    main_disabled = any(
                        "inotouchpad" in (title or "").casefold() and not enabled
                        for _h, title, enabled, _r in pid_wins
                    )
                    if main_disabled:
                        for hwnd, _title, enabled, rect in pid_wins:
                            if not enabled or hwnd in dismissed_hwnds or rect is None:
                                continue
                            rw = rect[2] - rect[0]
                            rh = rect[3] - rect[1]
                            if 200 <= rw <= 900 and 120 <= rh <= 600:
                                send_key(hwnd, VK_RETURN)
                                sleep(0.2)
                                send_click(hwnd, max(10, rw - 104), max(10, rh - 26))
                                dismissed_hwnds.add(hwnd)
                                dismissed_dialogs += 1
                    sleep(max(0.05, float(poll_interval_s)))

                if crashed_exit_code is None and not editor_hwnd:
                    return CompileVerifyResult(
                        status="failed",
                        project_path=str(hmiproj),
                        project_dir=str(root),
                        artifacts=inspect_compile_artifacts(root).to_dict(),
                        elapsed_s=clock() - started,
                        dismissed_dialogs=dismissed_dialogs,
                        attempts=attempts_run,
                        crash_retries=crash_retries,
                        error=(
                            f"InoTouchPad editor window for {hmiproj.name!r} did not become ready "
                            f"within {window_timeout_s:g}s"
                        ),
                    )

                if crashed_exit_code is None:
                    sleep(min(0.5, max(0.0, float(poll_interval_s) * 3.0)))
                    crashed_exit_code = _poll_exit_code(process)
                    if crashed_exit_code is not None:
                        crashed_phase = "pre-compile"

                if crashed_exit_code is None and not send_key(editor_hwnd, VK_F5):
                    crashed_exit_code = _poll_exit_code(process)
                    if crashed_exit_code is not None:
                        crashed_phase = "pre-compile"
                    else:
                        return CompileVerifyResult(
                            status="failed",
                            project_path=str(hmiproj),
                            project_dir=str(root),
                            artifacts=inspect_compile_artifacts(root).to_dict(),
                            elapsed_s=clock() - started,
                            dismissed_dialogs=dismissed_dialogs,
                            attempts=attempts_run,
                            crash_retries=crash_retries,
                            error="failed to send F5 compile shortcut to hidden InoTouchPad window",
                        )

                if crashed_exit_code is None:
                    comp_deadline = clock() + max(2.0, float(compile_timeout_s))
                    last_snap: tuple[tuple[str, int, int], ...] | None = None
                    stable_since: float | None = None
                    changed_at = clock()
                    checked_script_key: tuple[int, int] | None = None
                    while clock() < comp_deadline:
                        status = inspect_compile_artifacts(root)
                        snap = _compile_artifact_snapshot(root)
                        now = clock()
                        if snap != last_snap:
                            last_snap = snap
                            changed_at = now
                            stable_since = now if status.complete else None
                            checked_script_key = None
                        exit_code = _poll_exit_code(process)
                        if status.complete:
                            if stable_since is None:
                                stable_since = now
                            if (
                                exit_code is not None
                                or now - stable_since >= max(0.0, float(stable_seconds))
                            ):
                                script_audit = audit_compiled_user_scripts(root)
                                if not script_audit.ok:
                                    return CompileVerifyResult(
                                        status="failed",
                                        project_path=str(hmiproj),
                                        project_dir=str(root),
                                        artifacts=status.to_dict(),
                                        elapsed_s=now - started,
                                        dismissed_dialogs=dismissed_dialogs,
                                        script_audit=script_audit.to_dict(),
                                        attempts=attempts_run,
                                        crash_retries=crash_retries,
                                        error=(
                                            "vendor compiled obj/images/UserScripts.js failed script audit: "
                                            + script_audit.issue_summary()
                                        ),
                                    )
                                return CompileVerifyResult(
                                    status="compiled",
                                    project_path=str(hmiproj),
                                    project_dir=str(root),
                                    artifacts=status.to_dict(),
                                    elapsed_s=now - started,
                                    dismissed_dialogs=dismissed_dialogs,
                                    script_audit=script_audit.to_dict(),
                                    attempts=attempts_run,
                                    crash_retries=crash_retries,
                                )
                        elif exit_code is not None:
                            crashed_exit_code = exit_code
                            crashed_phase = status.stage
                            break
                        elif (
                            stale_script_check_seconds > 0
                            and status.stage
                            in {"compiled-objects-only", "resource-pack-incomplete"}
                            and now - changed_at >= float(stale_script_check_seconds)
                        ):
                            us_path = root / "obj" / "images" / "UserScripts.js"
                            try:
                                st = us_path.stat()
                                skey: tuple[int, int] | None = (
                                    int(st.st_size),
                                    int(st.st_mtime_ns),
                                )
                            except OSError:
                                skey = None
                            if skey is not None and skey != checked_script_key:
                                checked_script_key = skey
                                script_audit = audit_compiled_user_scripts(root)
                                if not script_audit.ok:
                                    return CompileVerifyResult(
                                        status="failed",
                                        project_path=str(hmiproj),
                                        project_dir=str(root),
                                        artifacts=status.to_dict(),
                                        elapsed_s=now - started,
                                        dismissed_dialogs=dismissed_dialogs,
                                        script_audit=script_audit.to_dict(),
                                        attempts=attempts_run,
                                        crash_retries=crash_retries,
                                        error=(
                                            f"compile fast-failed after {now - changed_at:.1f}s quiet "
                                            f"(stage={status.stage}): obj/images/UserScripts.js has "
                                            + script_audit.issue_summary()
                                        ),
                                    )
                        elif (
                            partial_output_stale_seconds > 0
                            and status.stage == "partial-output"
                            and now - changed_at >= float(partial_output_stale_seconds)
                        ):
                            # The vendor wrote some objects but then stopped before the
                            # runtime bundle.  A complete compile keeps changing the
                            # artifact snapshot; this quiet window means it is stuck
                            # (typically a .hmiproj-only output directory, a competing
                            # ITP instance, or an unanswered save dialog).
                            if diagnostic_dir is not None:
                                try:
                                    w, h, rgb = capturer(editor_hwnd)
                                    if w > 10 and h > 10:
                                        diag_path = (
                                            Path(diagnostic_dir)
                                            / "compile_diagnostic.png"
                                        )
                                        diag_shot = str(save_rgb_png(diag_path, w, h, rgb))
                                except Exception:
                                    diag_shot = None
                            return CompileVerifyResult(
                                status="failed",
                                project_path=str(hmiproj),
                                project_dir=str(root),
                                artifacts=status.to_dict(),
                                elapsed_s=now - started,
                                dismissed_dialogs=dismissed_dialogs,
                                diagnostic_screenshot=diag_shot,
                                attempts=attempts_run,
                                crash_retries=crash_retries,
                                error=(
                                    f"compile fast-failed after {now - changed_at:.1f}s quiet "
                                    f"(stage={status.stage}): no artifact changed before the "
                                    f"runtime bundle was complete (missing={list(status.missing)}); "
                                    "check that the project directory has fonts/images/plugins/logo.* "
                                    "and that InoTouchPad is not blocked by another instance or a "
                                    "save dialog"
                                ),
                            )
                        sleep(max(0.05, float(poll_interval_s)))

                    if crashed_exit_code is None:
                        # Timed out without complete runtime bundle -> grab diagnostic screenshot.
                        if diagnostic_dir is not None:
                            try:
                                w, h, rgb = capturer(editor_hwnd)
                                if w > 10 and h > 10:
                                    diag_path = (
                                        Path(diagnostic_dir) / "compile_diagnostic.png"
                                    )
                                    diag_shot = str(save_rgb_png(diag_path, w, h, rgb))
                            except Exception:
                                diag_shot = None

                        final_status = inspect_compile_artifacts(root)
                        final_audit = audit_compiled_user_scripts(root)
                        err_detail = (
                            f"compile did not produce a complete runtime bundle within "
                            f"{compile_timeout_s:g}s (stage={final_status.stage}, "
                            f"missing={list(final_status.missing)})"
                        )
                        if final_status.resource_missing:
                            err_detail += (
                                "; resources not packed in runtime.bin: "
                                + ", ".join(final_status.resource_missing)
                            )
                        if final_status.runtime_bin_parse_error:
                            err_detail += (
                                "; runtime.bin parse: "
                                + final_status.runtime_bin_parse_error
                            )
                        if not final_audit.ok:
                            err_detail += (
                                "; UserScripts.js defects: "
                                + final_audit.issue_summary()
                            )
                        return CompileVerifyResult(
                            status="failed",
                            project_path=str(hmiproj),
                            project_dir=str(root),
                            artifacts=final_status.to_dict(),
                            elapsed_s=clock() - started,
                            dismissed_dialogs=dismissed_dialogs,
                            diagnostic_screenshot=diag_shot,
                            script_audit=final_audit.to_dict(),
                            attempts=attempts_run,
                            crash_retries=crash_retries,
                            error=err_detail,
                        )

            # Premature process exit (e.g. vendor 0xC0000005 race crash): retry
            # on a fresh HiddenDesktop while preserving partial obj/*.sr files.
            if attempt < max_attempts:
                crash_retries += 1
                sleep(min(0.5, max(0.05, float(poll_interval_s))))
                continue

            final_status = inspect_compile_artifacts(root)
            code_text = _format_exit_code(crashed_exit_code)
            return CompileVerifyResult(
                status="failed",
                project_path=str(hmiproj),
                project_dir=str(root),
                artifacts=final_status.to_dict(),
                elapsed_s=clock() - started,
                dismissed_dialogs=dismissed_dialogs,
                diagnostic_screenshot=diag_shot,
                attempts=attempts_run,
                crash_retries=crash_retries,
                error=(
                    f"InoTouchPad.exe exited unexpectedly with code {code_text} "
                    f"during hidden compile (phase={crashed_phase}, "
                    f"stage={final_status.stage}, missing={list(final_status.missing)}) "
                    f"after {attempts_run} attempt(s)"
                ),
            )
    except SimulatorError as exc:
        err_msg = str(exc)
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{type(exc).__name__}: {exc}"

    return CompileVerifyResult(
        status="failed",
        project_path=str(hmiproj),
        project_dir=str(root),
        artifacts=inspect_compile_artifacts(root).to_dict(),
        elapsed_s=clock() - started,
        dismissed_dialogs=dismissed_dialogs,
        diagnostic_screenshot=diag_shot,
        attempts=max(1, attempts_run),
        crash_retries=crash_retries,
        error=err_msg,
    )


__all__ = [
    "CompileVerifyResult",
    "CompiledScriptAuditResult",
    "HiddenDesktop",
    "SimulatorError",
    "SimulatorStep",
    "SimulatorStepResult",
    "SimulatorVerifyResult",
    "audit_compiled_user_scripts",
    "capture_window_rgb",
    "compile_project_hidden",
    "compute_frame_diff_ratio",
    "compute_viewport_offset",
    "detect_viewport_offset_rgb",
    "encode_rgb_png",
    "enum_desktop_windows",
    "post_click",
    "post_key",
    "run_simulator_verification",
    "save_rgb_png",
]