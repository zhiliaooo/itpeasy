"""Win32 mouse and keyboard primitives for Project Tree automation (P31-G split).

Verbatim extraction from :mod:`itpeasy.runtime.tree`; the facade module
re-exports every name here so historical imports and monkeypatching keep
working.
"""

from __future__ import annotations

import time
from typing import Any

from ..window import KEYEVENTF_KEYUP, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_RIGHT = 0x27
VK_UP = 0x26
VK_DOWN = 0x28
VK_DOWN = 0x28


def _send_left_click(user32, x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def _send_right_click(user32, x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))
    user32.mouse_event(MOUSEEVENTF_RIGHTDOWN | MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)


def _send_double_click(user32, x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def _tap_key(user32, vk: int) -> None:
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def _rect_to_list(rect: Any) -> list[int]:
    return [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]


def _is_valid_rect(rect: Any) -> bool:
    return rect is not None and int(rect.right) > int(rect.left) and int(rect.bottom) > int(rect.top)


MOUSEEVENTF_WHEEL = 0x0800


def _send_wheel(user32, x: int, y: int, delta: int, *, steps: int = 1) -> None:
    user32.SetCursorPos(int(x), int(y))
    for _ in range(steps):
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, delta, 0)
        time.sleep(0.04)
