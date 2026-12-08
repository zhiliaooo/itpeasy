"""Win32 window discovery, focus, and canvas clicks (compatibility shim).

Implementation moved to :mod:`itpeasy.runtime.window` in P31-B;
this module is a compatibility shim so historical imports keep working.
"""

from __future__ import annotations

from itpeasy.runtime.window import (  # noqa: F401
    SW_SHOWMAXIMIZED,
    SW_RESTORE,
    GW_OWNER,
    GA_ROOT,
    WM_SYSCOMMAND,
    SC_MINIMIZE,
    SC_MAXIMIZE,
    SC_RESTORE,
    HWND_TOPMOST,
    HWND_NOTOPMOST,
    SWP_NOSIZE,
    SWP_NOMOVE,
    SWP_NOACTIVATE,
    SWP_SHOWWINDOW,
    VK_MENU,
    VK_ESCAPE,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    WindowInfo,
    _get_user32,
    find_itp_windows,
    get_window_title,
    get_current_desktop_name,
    get_foreground_info,
    _hwnd_matches_root,
    focus_window,
    click_canvas_center,
    deselect_canvas,
)
