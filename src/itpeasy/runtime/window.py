"""Win32 window discovery, modal dialog guard, and safe focus helpers for InoTouchPad."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import re
import sys
import time
from pathlib import Path
from typing import Any

from itpeasy.version.detector import detect_running_itp_processes

SW_SHOWMAXIMIZED = 3
SW_RESTORE = 9
GW_OWNER = 4
GA_ROOT = 2
WM_SYSCOMMAND = 0x0112
SC_MINIMIZE = 0xF020
SC_MAXIMIZE = 0xF030
SC_RESTORE = 0xF120
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
VK_MENU = 0x12
VK_ESCAPE = 0x1B
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004


@dataclass(slots=True)
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    class_name: str
    rect: tuple[int, int, int, int]
    is_minimized: bool
    can_control: bool
    has_modal_dialog: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _get_user32():
    if sys.platform != "win32":
        raise RuntimeError("Window automation is only available on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindowAsync.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
    user32.SwitchToThisWindow.restype = None
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    user32.keybd_event.restype = None
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.mouse_event.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    user32.mouse_event.restype = None
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    return user32


def find_itp_windows(
    title_keywords: tuple[str, ...] = ("InoTouchPad",),
) -> list[WindowInfo]:
    """Find visible top-level windows belonging to running InoTouchPad processes."""
    if sys.platform != "win32":
        return []

    procs = detect_running_itp_processes()
    proc_map = {p.pid: p for p in procs}
    itp_pids = set(proc_map.keys())

    user32 = _get_user32()
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    candidates: list[WindowInfo] = []
    owned_popups_by_owner: dict[int, int] = {}

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)

        owner = user32.GetWindow(hwnd, GW_OWNER)
        if owner:
            owned_popups_by_owner[int(owner)] = owned_popups_by_owner.get(int(owner), 0) + 1
            return True

        n = user32.GetWindowTextLengthW(hwnd)
        title_buf = ctypes.create_unicode_buffer(n + 1)
        if n > 0:
            user32.GetWindowTextW(hwnd, title_buf, n + 1)
        title = title_buf.value

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        cls_name = cls_buf.value

        by_pid = pid_val in itp_pids
        by_title = any(kw.lower() in title.lower() for kw in title_keywords)
        if not (by_pid or by_title):
            return True

        is_minimized = bool(user32.IsIconic(hwnd))
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        # Minimized windows report ~160x28 at (-32000, -32000), so check title instead of size
        if is_minimized:
            if not title.strip():
                return True
        elif width < 200 or height < 150:
            # Skip tiny hidden helper/tray windows
            return True

        can_control = proc_map[pid_val].can_query if pid_val in proc_map else True
        is_enabled = bool(user32.IsWindowEnabled(hwnd))
        candidates.append(
            WindowInfo(
                hwnd=int(hwnd),
                pid=pid_val,
                title=title,
                class_name=cls_name,
                rect=(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                is_minimized=is_minimized,
                can_control=can_control,
                has_modal_dialog=(not is_enabled),
            )
        )
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)

    for win in candidates:
        if owned_popups_by_owner.get(win.hwnd, 0) > 0 and not win.has_modal_dialog:
            # Keep `has_modal_dialog` strictly tied to disabled parent window (true modal)
            pass

    # Prefer the largest visible window (main IDE window); give minimized windows a fallback area
    candidates.sort(
        key=lambda w: (
            1920 * 1080
            if w.is_minimized
            else (w.rect[2] - w.rect[0]) * (w.rect[3] - w.rect[1])
        ),
        reverse=True,
    )
    return candidates


def find_project_windows(project_path: str | Path) -> list[WindowInfo]:
    """Return visible InoTouchPad windows whose title names ``project_path``.

    Titles look like ``D:/work/proj.hmiproj-IT7150E(1024x768)``.  Match the
    normalized full path first; fall back to the file name so a relocated
    copy is still recognized.  Multiple windows with the same file name are
    returned as-is so the caller can refuse to guess which one to close.
    """
    target = Path(str(project_path))
    full = str(target).replace("\\", "/").casefold()
    name = target.name.casefold()
    matches: list[WindowInfo] = []
    for win in find_itp_windows():
        title = win.title.replace("\\", "/").casefold()
        if full and full in title:
            matches.append(win)
        elif name and name in title:
            matches.append(win)
    return matches


_TITLE_PROJECT_PATH_RE = re.compile(
    r"(?P<path>[A-Za-z]:[\\/][^<>|\r\n]*?\.hmiproj)(?=$|[\s)\-])",
    re.IGNORECASE,
)


def _project_paths_in_title(title: str) -> list[str]:
    """Extract absolute ``.hmiproj`` paths from an InoTouchPad window title."""
    return [match.group("path") for match in _TITLE_PROJECT_PATH_RE.finditer(title)]


def find_exact_project_windows(project_path: str | Path) -> list[WindowInfo]:
    """Return windows that have the *same project file* open, not the same name.

    Unlike :func:`find_project_windows`, this never falls back to the file
    name: ``D:/copy/HMI.hmiproj`` and ``D:/site/HMI.hmiproj`` are different
    projects and must be allowed to run in parallel.  Comparison uses the
    normalized absolute path, with ``Path.samefile`` when both paths exist so
    case, slash style, 8.3 short names and symlinks are handled.
    """
    if sys.platform != "win32":
        return []

    target = Path(str(project_path))
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    normalized = str(resolved).replace("\\", "/").casefold()
    if not normalized:
        return []
    exact_tail = re.compile(
        re.escape(normalized) + r"(?=$|[\s)\-])",
        re.IGNORECASE,
    )

    matches: list[WindowInfo] = []
    itp_pids = {int(proc.pid) for proc in detect_running_itp_processes()}
    for win in find_itp_windows():
        # ``find_itp_windows`` also matches non-ITP windows by title keyword;
        # only a real InoTouchPad process may block a hidden compile.
        if int(win.pid) not in itp_pids:
            continue
        title = win.title.replace("\\", "/")
        if exact_tail.search(title):
            matches.append(win)
            continue
        for raw in _project_paths_in_title(win.title):
            candidate = Path(raw)
            same = False
            try:
                if candidate.exists() and resolved.exists():
                    same = candidate.samefile(resolved)
            except OSError:
                same = False
            if not same:
                same = (
                    str(candidate).replace("\\", "/").casefold() == normalized
                )
            if same:
                matches.append(win)
                break
    return matches


def is_pid_alive(pid: int) -> bool:
    """Return True while the process is still running."""
    if sys.platform != "win32" or not pid:
        return False
    kernel32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def find_process_dialogs(
    pid: int,
    *,
    main_hwnd: int | None = None,
    max_width: int = 900,
    max_height: int = 600,
) -> list[dict[str, Any]]:
    """Return small visible Qt dialogs owned by ``pid`` (save/confirm prompts)."""
    if sys.platform != "win32" or not pid:
        return []
    user32 = _get_user32()
    results: list[dict[str, Any]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        if main_hwnd is not None and int(hwnd) == int(main_hwnd):
            return True
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if int(owner_pid.value) != int(pid):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width <= 0 or height <= 0 or width > max_width or height > max_height:
            return True
        title_len = user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, title, title_len + 1)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        results.append(
            {
                "hwnd": int(hwnd),
                "pid": int(pid),
                "title": title.value,
                "class_name": cls.value,
                "rect": (
                    int(rect.left),
                    int(rect.top),
                    int(rect.right),
                    int(rect.bottom),
                ),
                "enabled": bool(user32.IsWindowEnabled(hwnd)),
            }
        )
        return True

    user32.EnumWindows(_callback, 0)
    return results


def get_window_title(hwnd: int) -> str:
    """Return the window title text for an HWND (empty string if invalid)."""
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = _get_user32()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, n + 1))
    if n > 0:
        user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def get_current_desktop_name() -> str | None:
    """Return the current Win32 thread desktop name (e.g. 'Default' or 'exebox-...')."""
    if sys.platform != "win32":
        return None
    try:
        UOI_NAME = 2
        user32 = _get_user32()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        if not hdesk:
            return None
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if not user32.GetUserObjectInformationW(hdesk, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return None
        return buf.value or None
    except Exception:
        return None


def get_foreground_info() -> dict[str, Any]:
    """Return current foreground HWND and its window title."""
    if sys.platform != "win32":
        return {"hwnd": 0, "title": ""}
    user32 = _get_user32()
    fg = int(user32.GetForegroundWindow() or 0)
    return {"hwnd": fg, "title": get_window_title(fg)}


def _hwnd_matches_root(user32, candidate_hwnd: int, target_hwnd: int) -> bool:
    """Return True if `candidate_hwnd` is `target_hwnd` or a descendant window rooted at it."""
    if not candidate_hwnd or not target_hwnd:
        return False
    if int(candidate_hwnd) == int(target_hwnd):
        return True
    try:
        root = int(user32.GetAncestor(int(candidate_hwnd), GA_ROOT) or 0)
    except Exception:
        root = 0
    return root == int(target_hwnd)


def focus_window(
    hwnd: int,
    *,
    maximize: bool = True,
    settle_seconds: float = 0.2,
    retries: int = 3,
) -> bool:
    """Bring the target HWND to the foreground safely (maximizing if requested)."""
    user32 = _get_user32()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, SW_SHOWMAXIMIZED if maximize else SW_RESTORE)
        user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_MAXIMIZE if maximize else SC_RESTORE, 0)
        for _ in range(12):
            if not user32.IsIconic(hwnd):
                break
            time.sleep(0.05)

    if maximize:
        screen_w = int(user32.GetSystemMetrics(0) or 0)
        rect = wintypes.RECT()
        if screen_w > 0 and user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            if (rect.right - rect.left) < screen_w * 0.85:
                user32.ShowWindowAsync(hwnd, SW_SHOWMAXIMIZED)
                time.sleep(0.15)

    attempts = max(1, int(retries))
    for attempt in range(attempts):
        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)

        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if tgt_tid and tgt_tid != cur_tid:
                attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
            # Tap Alt key to bypass Windows 10/11 Foreground Lock when Bridge runs in background
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
            if attempt >= 1:
                swp_flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
                user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_flags)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SwitchToThisWindow(hwnd, True)
            if attempt >= 1:
                user32.SetWindowPos(
                    hwnd,
                    wintypes.HWND(HWND_NOTOPMOST),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        finally:
            if attached_tgt:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)

        time.sleep(settle_seconds if attempt == 0 else 0.12)
        fg_after = int(user32.GetForegroundWindow() or 0)
        if not bool(user32.IsIconic(hwnd)) and _hwnd_matches_root(user32, fg_after, int(hwnd)):
            return True

    fg_final = int(user32.GetForegroundWindow() or 0)
    return bool(not bool(user32.IsIconic(hwnd)) and _hwnd_matches_root(user32, fg_final, int(hwnd)))


def click_canvas_center(hwnd: int, *, settle_seconds: float = 0.15) -> dict[str, Any]:
    """Click the central ITP screen canvas area if uncovered, and return hit/focus telemetry."""
    user32 = _get_user32()
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        fg_info = get_foreground_info()
        return {
            "point": None,
            "root_hwnd_at_point": 0,
            "root_title_at_point": "",
            "clicked": False,
            "foreground_after": fg_info,
            "foreground_ok": _hwnd_matches_root(user32, int(fg_info.get("hwnd", 0)), int(hwnd)),
        }
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        fg_info = get_foreground_info()
        return {
            "point": None,
            "root_hwnd_at_point": 0,
            "root_title_at_point": "",
            "clicked": False,
            "foreground_after": fg_info,
            "foreground_ok": _hwnd_matches_root(user32, int(fg_info.get("hwnd", 0)), int(hwnd)),
        }
    candidates = ((0.45, 0.40), (0.55, 0.45), (0.40, 0.55))
    x = int(rect.left + width * candidates[0][0])
    y = int(rect.top + height * candidates[0][1])
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    topmost_ok = bool(user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top))
    topmost_err = ctypes.get_last_error() if not topmost_ok else 0
    time.sleep(0.12)
    clicked = False
    root_hit = 0
    try:
        for rx, ry in candidates:
            cx = int(rect.left + width * rx)
            cy = int(rect.top + height * ry)
            hit = user32.WindowFromPoint(wintypes.POINT(cx, cy))
            cand_root = int(user32.GetAncestor(hit, GA_ROOT) or 0) if hit else 0
            x, y, root_hit = cx, cy, cand_root
            if cand_root == int(hwnd):
                user32.SetCursorPos(cx, cy)
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(settle_seconds)
                clicked = True
                break
    finally:
        user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_NOTOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    fg_info = get_foreground_info()
    return {
        "point": [x, y],
        "topmost_ok": topmost_ok,
        "topmost_err": topmost_err,
        "root_hwnd_at_point": root_hit,
        "root_title_at_point": get_window_title(root_hit),
        "clicked": clicked,
        "foreground_after": fg_info,
        "foreground_ok": _hwnd_matches_root(user32, int(fg_info.get("hwnd", 0)), int(hwnd)),
    }


def deselect_canvas(hwnd: int, *, settle_seconds: float = 0.12) -> dict[str, Any]:
    """Click the empty gray margin outside the ITP canvas (or send Esc) so pasted widgets lose selection handles."""
    if sys.platform != "win32" or not hwnd:
        return {"deselected": False, "via": None, "point": None}
    user32 = _get_user32()
    fg_info = get_foreground_info()
    if not _hwnd_matches_root(user32, int(fg_info.get("hwnd", 0)), int(hwnd)):
        return {"deselected": False, "via": "foreground_mismatch", "point": None}

    rect = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width > 0 and height > 0:
            for rx, ry in ((0.68, 0.55), (0.62, 0.68), (0.52, 0.72)):
                cx = int(rect.left + width * rx)
                cy = int(rect.top + height * ry)
                hit = user32.WindowFromPoint(wintypes.POINT(cx, cy))
                cand_root = int(user32.GetAncestor(hit, GA_ROOT) or 0) if hit else 0
                if cand_root == int(hwnd):
                    user32.SetCursorPos(cx, cy)
                    user32.mouse_event(MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                    time.sleep(settle_seconds)
                    return {"deselected": True, "via": "empty_margin_click", "point": [cx, cy]}

    user32.keybd_event(VK_ESCAPE, 0, 0, 0)
    user32.keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(settle_seconds)
    return {"deselected": True, "via": "escape_key", "point": None}
