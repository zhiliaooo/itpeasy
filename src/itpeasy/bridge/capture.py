"""Window/screen capture and BGRA->PNG encoding (compatibility shim).

Implementation moved to :mod:`itpeasy.runtime.capture` in P31-B;
this module is a compatibility shim so historical imports keep working.
"""

from __future__ import annotations

from itpeasy.runtime.capture import (  # noqa: F401
    SRCCOPY,
    DIB_RGB_COLORS,
    PW_RENDERFULLCONTENT,
    _png_chunk,
    encode_bgra_to_png,
    _BITMAPINFOHEADER,
    _BITMAPINFO,
    _setup_capture_apis,
    _capture_from_dc,
    capture_window_bgra,
    capture_screen_region_bgra,
    compare_bgra_frames,
    capture_window_png,
)
