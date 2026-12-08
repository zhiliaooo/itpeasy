"""Synchronize project-wide ``qss`` stylesheet rules (e.g. ``#AlarmBarFrame``).

InoTouchPad renders ``AlarmBar`` through a global Qt stylesheet stored in the
project's ``qss`` table (``Style`` column = ``u32BE byte_len + utf-16-be``).
Updating only the widget's ``backgroundColor``/``foregroundColor`` properties
can be overridden by ``#AlarmBarFrame`` in ``qss`` unless the rule is synced.
"""

from __future__ import annotations

import re
import struct
from typing import Any

from itpeasy.dsl.themes import get_theme

from ..connections import table_exists

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ALARM_BAR_FRAME_RE = re.compile(r"#AlarmBarFrame\s*\{[^}]*\}")

_SCREEN_COLLECTIONS: tuple[str, ...] = (
    "screens",
    "templates",
    "popups",
    "screen_in_screens",
    "keyboards",
)


def _valid_hex(value: Any) -> str | None:
    if isinstance(value, str) and _HEX_COLOR_RE.match(value.strip()):
        return value.strip().lower()
    return None


def find_alarm_bar_theme(spec: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(bg_hex, fg_hex)`` if ``spec`` requires ``#AlarmBarFrame`` sync.

    Triggered when any screen contains an ``alarm_bar`` widget specifying
    ``bg_color`` / ``color``, or when an ``alarm_bar`` is placed under a
    dark theme (``dark_scada``) so the banner matches the canvas palette.
    Returns ``None`` when no ``alarm_bar`` needs syncing, leaving ``qss``
    untouched byte-for-byte.
    """

    theme_name = str(spec.get("theme") or "industrial_light_blue")
    palette = get_theme(theme_name)
    fallback_alarm_bar = False

    for collection in _SCREEN_COLLECTIONS:
        entries = spec.get(collection)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            widgets = entry.get("widgets")
            if not isinstance(widgets, list):
                continue
            for widget in widgets:
                if not isinstance(widget, dict):
                    continue
                if str(widget.get("type") or "").strip().lower() != "alarm_bar":
                    continue
                bg = _valid_hex(widget.get("bg_color"))
                fg = _valid_hex(widget.get("color"))
                if bg is not None or fg is not None:
                    return (
                        bg or palette["bg_header"].lower(),
                        fg or palette["text_inverse"].lower(),
                    )
                fallback_alarm_bar = True

    if fallback_alarm_bar and theme_name == "dark_scada":
        return (
            palette["bg_header"].lower(),
            palette["text_inverse"].lower(),
        )
    return None


def patch_qss_style_blob(raw: bytes | bytearray, bg: str, fg: str) -> bytes | None:
    """Patch one ``qss.Style`` Qt UTF-16-BE blob with ``#AlarmBarFrame`` colors.

    Returns the updated blob, or ``None`` if ``raw`` is not a valid QString
    blob or already carries identical content.
    """

    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 4:
        return None
    byte_len = struct.unpack(">I", raw[:4])[0]
    if byte_len != len(raw) - 4:
        return None
    text = bytes(raw[4:]).decode("utf-16-be", errors="replace")
    rule = (
        "#AlarmBarFrame {\r\n"
        f"    background: {bg};\r\n"
        f"    color: {fg};\r\n"
        "    border-radius: 0px;\r\n"
        f"    border: 0px solid {bg};\r\n"
        "}"
    )
    if _ALARM_BAR_FRAME_RE.search(text):
        new_text = _ALARM_BAR_FRAME_RE.sub(rule, text)
    else:
        sep = "\r\n\r\n" if text and not text.endswith("\n") else ("\r\n" if text else "")
        new_text = text + sep + rule + "\r\n"
    if new_text == text:
        return None
    encoded = new_text.encode("utf-16-be")
    return struct.pack(">I", len(encoded)) + encoded


def sync_alarm_bar_qss(con: Any, spec: dict[str, Any]) -> int:
    """Sync ``#AlarmBarFrame`` in ``qss.Style`` when ``spec`` styles an AlarmBar."""

    colors = find_alarm_bar_theme(spec)
    if colors is None or not table_exists(con, "qss"):
        return 0
    bg, fg = colors
    rows = con.execute('SELECT Id, Style FROM "qss" WHERE Style IS NOT NULL').fetchall()
    updated = 0
    for qid, raw in rows:
        patched = patch_qss_style_blob(raw, bg, fg)
        if patched is not None:
            con.execute('UPDATE "qss" SET Style = ? WHERE Id = ?', (patched, qid))
            updated += 1
    return updated


__all__ = [
    "find_alarm_bar_theme",
    "patch_qss_style_blob",
    "sync_alarm_bar_qss",
]
