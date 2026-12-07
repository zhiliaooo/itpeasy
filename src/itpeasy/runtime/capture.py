"""Zero-dependency Windows window screenshot capture & pure-Python PNG encoder."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import sys
from typing import Any, Callable
import zlib

from .window import _get_user32

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
PW_RENDERFULLCONTENT = 0x00000002


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_bgra_to_png(bgra_bytes: bytes, width: int, height: int) -> bytes:
    """Encode top-down 32-bit BGRA pixel buffer into a standard 24-bit RGB PNG."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid image dimensions: {width}x{height}")
    stride = width * 4
    expected = stride * height
    if len(bgra_bytes) < expected:
        raise ValueError(f"Pixel buffer too small: got {len(bgra_bytes)}, expected {expected}")

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # PNG filter type 0 (None)
        row_start = y * stride
        row = bgra_bytes[row_start : row_start + stride]
        # Convert BGRA -> RGB
        rgb = bytearray(width * 3)
        rgb[0::3] = row[2::4]
        rgb[1::3] = row[1::4]
        rgb[2::3] = row[0::4]
        raw_rows.extend(rgb)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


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


def _setup_capture_apis():
    """Return configured (user32, gdi32) DLL handles with DPI awareness enabled."""
    user32 = _get_user32()
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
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
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    return user32, gdi32


def _capture_from_dc(
    user32,
    gdi32,
    hdc_src: wintypes.HDC,
    dc_owner_hwnd: wintypes.HWND | None,
    width: int,
    height: int,
    fill_fn: Callable[[wintypes.HDC], None],
) -> bytes:
    """Capture pixels from an acquired HDC into top-down 32-bit BGRA bytes."""
    hdc_mem = gdi32.CreateCompatibleDC(hdc_src)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_src, width, height)
    old_obj = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        fill_fn(hdc_mem)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # negative = top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf = (ctypes.c_ubyte * (width * height * 4))()
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines == 0:
            raise OSError("GetDIBits failed to copy pixels")
        return bytes(buf)
    finally:
        gdi32.SelectObject(hdc_mem, old_obj)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(dc_owner_hwnd, hdc_src)


def capture_window_bgra(hwnd: int) -> tuple[bytes, tuple[int, int, int, int]]:
    """Capture an HWND as top-down 32-bit BGRA bytes and return `(bgra, (left, top, right, bottom))`."""
    if sys.platform != "win32":
        raise RuntimeError("Window capture is only available on Windows.")

    user32, gdi32 = _setup_capture_apis()
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError(f"GetWindowRect(0x{hwnd:X}) failed")
    bounds = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    if width <= 0 or height <= 0:
        raise ValueError(f"Window 0x{hwnd:X} has empty bounds ({width}x{height})")

    hdc_win = user32.GetWindowDC(hwnd)
    if not hdc_win:
        raise OSError("GetWindowDC failed")

    def _fill(hdc_mem: wintypes.HDC) -> None:
        # PrintWindow with PW_RENDERFULLCONTENT works cleanly on Qt/DWM windows even if occluded
        ok = user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT)
        if not ok:
            gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_win, 0, 0, SRCCOPY)

    bgra = _capture_from_dc(user32, gdi32, hdc_win, hwnd, width, height, _fill)
    return bgra, bounds


def capture_screen_region_bgra(left: int, top: int, width: int, height: int) -> bytes:
    """Capture a desktop screen rectangle (physical pixels) as top-down 32-bit BGRA bytes."""
    if sys.platform != "win32":
        raise RuntimeError("Screen region capture is only available on Windows.")
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid screen region dimensions: {width}x{height}")

    user32, gdi32 = _setup_capture_apis()
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise OSError("GetDC(None) failed")

    def _fill(hdc_mem: wintypes.HDC) -> None:
        if not gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, int(left), int(top), SRCCOPY):
            raise OSError(f"BitBlt desktop region ({left}, {top}, {width}x{height}) failed")

    return _capture_from_dc(user32, gdi32, hdc_screen, None, int(width), int(height), _fill)


def compare_bgra_frames(
    before_bgra: bytes,
    after_bgra: bytes,
    width: int,
    height: int,
    *,
    threshold: int = 12,
    sample_step: int = 4,
) -> dict[str, Any]:
    """Compare two top-down 32-bit BGRA frames via strided sampling to detect visual changes."""
    if width <= 0 or height <= 0 or len(before_bgra) != len(after_bgra):
        return {
            "changed": True,
            "size_changed": True,
            "changed_samples": 0,
            "total_samples": 0,
            "changed_ratio": 1.0,
        }
    expected = width * height * 4
    if len(before_bgra) < expected:
        return {
            "changed": True,
            "size_changed": True,
            "changed_samples": 0,
            "total_samples": 0,
            "changed_ratio": 1.0,
        }

    step = max(1, int(sample_step))
    stride = width * 4
    changed_samples = 0
    total_samples = 0
    for y in range(0, height, step):
        row_off = y * stride
        for x in range(0, width, step):
            idx = row_off + x * 4
            total_samples += 1
            if (
                abs(before_bgra[idx] - after_bgra[idx]) > threshold
                or abs(before_bgra[idx + 1] - after_bgra[idx + 1]) > threshold
                or abs(before_bgra[idx + 2] - after_bgra[idx + 2]) > threshold
            ):
                changed_samples += 1

    return {
        "changed": changed_samples > 0,
        "size_changed": False,
        "changed_samples": changed_samples,
        "total_samples": total_samples,
        "changed_ratio": round(changed_samples / total_samples, 6) if total_samples else 0.0,
    }


def capture_window_png(hwnd: int, output_path: Path | None = None) -> bytes:
    """Capture a Windows HWND as PNG bytes (and optionally write to `output_path`)."""
    bgra, (left, top, right, bottom) = capture_window_bgra(hwnd)
    png_bytes = encode_bgra_to_png(bgra, right - left, bottom - top)
    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(png_bytes)
    return png_bytes
