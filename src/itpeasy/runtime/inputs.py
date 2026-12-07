"""Win32 keyboard input primitives used by guarded paste and undo."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import time

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
VK_Z = 0x5A

_KEY_NAMES: dict[str, int] = {
    "alt": 0x12,
    "ctrl": 0x11,
    "shift": 0x10,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "down": 0x28,
    "up": 0x26,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "app_menu": 0x5D,
}


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]
class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]
class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]
class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def send_ctrl_key(vk_code: int) -> None:
    """Send Ctrl+<vk_code> to the currently focused Windows window via stepped SendInput."""
    if sys.platform != "win32":
        raise RuntimeError("SendInput is only available on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT

    def _kb(vk: int, flags: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki.wVk = vk
        inp.union.ki.wScan = user32.MapVirtualKeyW(vk, 0)
        inp.union.ki.dwFlags = flags
        return inp

    sequence = (
        _kb(VK_CONTROL, 0),
        _kb(vk_code, 0),
        _kb(vk_code, KEYEVENTF_KEYUP),
        _kb(VK_CONTROL, KEYEVENTF_KEYUP),
    )
    for event in sequence:
        single = (_INPUT * 1)(event)
        sent = user32.SendInput(1, single, ctypes.sizeof(_INPUT))
        if sent != 1:
            raise OSError(f"SendInput sent {sent}/1 event (WinError {ctypes.get_last_error()})")
        time.sleep(0.04)


def send_key_sequence(steps: list[str]) -> None:
    """Send a keyboard sequence like ``["alt+p", "wait:400", "down", "enter"]``.

    Each step is one keystroke: modifiers may combine with ``+`` (``alt+p``,
    ``ctrl+shift+tab``), ``wait:<ms>`` sleeps between steps, and ``f1..f12``
    select function keys. Keystrokes go through SendInput, so the InoTouchPad
    window must already be foreground — keyboard navigation keeps menu and tree
    interactions free of coordinate guessing.
    """
    if sys.platform != "win32":
        raise RuntimeError("SendInput is only available on Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    def _kb(vk: int, flags: int = 0) -> _INPUT:
        inp = _INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki.wVk = vk
        inp.union.ki.dwFlags = flags
        return inp

    def _send(event: _INPUT) -> None:
        single = (_INPUT * 1)(event)
        sent = user32.SendInput(1, single, ctypes.sizeof(_INPUT))
        if sent != 1:
            raise OSError(f"SendInput sent {sent}/1 event (WinError {ctypes.get_last_error()})")

    for step in steps:
        text = step.strip().lower()
        if not text:
            continue
        if text.startswith("wait:"):
            time.sleep(min(5.0, float(text.split(":", 1)[1]) / 1000.0))
            continue
        parts = [p.strip() for p in text.split("+") if p.strip()]
        vks: list[int] = []
        for part in parts:
            if part in _KEY_NAMES:
                vks.append(_KEY_NAMES[part])
            elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 12:
                vks.append(0x70 + int(part[1:]) - 1)
            elif len(part) == 1 and part.isalnum():
                vks.append(ord(part.upper()))
            else:
                raise ValueError(f"Unsupported key {part!r} in step {step!r}")
        for vk in vks:
            _send(_kb(vk, 0))
            time.sleep(0.03)
        for vk in reversed(vks):
            _send(_kb(vk, KEYEVENTF_KEYUP))
            time.sleep(0.03)
        time.sleep(0.05)


def send_raw_mouse_click(
    hwnd: int,
    x: int,
    y: int,
    *,
    button: str = "left",
    double: bool = False,
) -> None:
    """Bring *hwnd* to foreground and send a raw Win32 mouse click at screen ``(x, y)``."""
    if sys.platform != "win32":
        raise RuntimeError("Mouse input is only available on Windows.")
    if button not in ("left", "right"):
        raise ValueError(f"Unsupported mouse button {button!r}; expected 'left' or 'right'.")
    user32 = ctypes.windll.user32
    user32.SetProcessDPIAware()
    user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.2)
    flags_down = 0x0002 if button == "left" else 0x0008
    flags_up = 0x0004 if button == "left" else 0x0010
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    user32.mouse_event(flags_down, 0, 0, 0, 0)
    user32.mouse_event(flags_up, 0, 0, 0, 0)
    if double:
        time.sleep(0.05)
        user32.mouse_event(flags_down, 0, 0, 0, 0)
        user32.mouse_event(flags_up, 0, 0, 0, 0)
