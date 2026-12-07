"""Lossless rebuilds for single Qt value shapes exported as JSON.

Each helper turns one decoded JSON shape back into the matching
``itpeasy.qt.datastream`` value object, or returns ``None`` when the shape is
malformed.  The QVariant envelope and property dispatch live in
:mod:`.extra`.
"""

from __future__ import annotations

import warnings
from typing import Any

from itpeasy.qt.datastream import (
    QBitArrayValue,
    QBrushValue,
    QColorValue,
    QFontValue,
    QPaletteValue,
    QPenValue,
)

from .models import ExtraFidelityWarning


_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1
_UINT32_MAX = 2**32 - 1
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1
_UINT64_MAX = 2**64 - 1


def _extra_int_in_range(value: Any, minimum: int, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not minimum <= value <= maximum:
        return None
    return value


def _extra_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _extra_int_sequence(
    value: Any, size: int, *, minimum: int = _INT32_MIN, maximum: int = _INT32_MAX
) -> tuple[int, ...] | None:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        return None
    items: list[int] = []
    for item in value:
        number = _extra_int_in_range(item, minimum, maximum)
        if number is None:
            return None
        items.append(number)
    return tuple(items)


def _extra_float_sequence(
    value: Any, size: int | None = None
) -> tuple[float, ...] | None:
    if not isinstance(value, (list, tuple)):
        return None
    if size is not None and len(value) != size:
        return None
    items: list[float] = []
    for item in value:
        number = _extra_number(item)
        if number is None:
            return None
        items.append(number)
    return tuple(items)


def _extra_int_pairs(value: Any) -> list[tuple[int, int]] | None:
    """Decode ``[[x, y], ...]`` into QPolygon points (int32 range)."""
    if not isinstance(value, (list, tuple)):
        return None
    points: list[tuple[int, int]] = []
    for item in value:
        point = _extra_int_sequence(item, 2)
        if point is None:
            return None
        points.append((point[0], point[1]))
    return points


def _extra_float_pairs(value: Any) -> list[tuple[float, float]] | None:
    """Decode ``[[x, y], ...]`` into QPolygonF points."""
    if not isinstance(value, (list, tuple)):
        return None
    points: list[tuple[float, float]] = []
    for item in value:
        point = _extra_float_sequence(item, 2)
        if point is None:
            return None
        points.append((point[0], point[1]))
    return points


def _extra_qpalette_payload(value: Any) -> QPaletteValue | None:
    """Rebuild a QPalette from ``{"groups": [[brush, ...], ...]}``.

    Qt 4.8 streams exactly 3 color groups x 20 roles of QBrush; any other
    shape is rejected instead of being padded or truncated.
    """
    if not isinstance(value, dict):
        return None
    groups_raw = value.get("groups")
    if not isinstance(groups_raw, (list, tuple)) or len(groups_raw) != 3:
        return None
    groups: list[tuple[QBrushValue, ...]] = []
    for roles_raw in groups_raw:
        if not isinstance(roles_raw, (list, tuple)) or len(roles_raw) != 20:
            return None
        roles: list[QBrushValue] = []
        for brush_raw in roles_raw:
            if not isinstance(brush_raw, dict):
                return None
            brush = _extra_qbrush_dict(brush_raw)
            if brush is None:
                return None
            roles.append(brush)
        groups.append(tuple(roles))
    return QPaletteValue(groups=tuple(groups))


def _extra_hex_bytes(value: dict[str, Any]) -> bytes | None:
    """Decode ``{"encoding": "hex", "hex": ...}``; ``None`` when malformed."""
    if value.get("encoding") != "hex":
        return None
    hex_text = value.get("hex")
    if not isinstance(hex_text, str):
        return None
    try:
        return bytes.fromhex(hex_text)
    except ValueError:
        return None


def _extra_qcolor(value: Any) -> QColorValue | None:
    """Rebuild a QColor from ``#RRGGBB[AA]`` or the 16-bit channel envelope.

    The hex form (the long-standing export shape) carries 8-bit channels only;
    ``{"encoding": "qcolor16", ...}`` preserves every 16-bit channel plus the
    stream's ``spec``/``pad`` bytes without guessing.
    """
    if isinstance(value, dict):
        if value.get("encoding") != "qcolor16":
            return None
        spec = _extra_int_in_range(value.get("spec"), 0, 0xFF)
        pad = _extra_int_in_range(value.get("pad"), 0, 0xFF)
        alpha = _extra_int_in_range(value.get("alpha"), 0, 0xFFFF)
        red = _extra_int_in_range(value.get("red"), 0, 0xFFFF)
        green = _extra_int_in_range(value.get("green"), 0, 0xFFFF)
        blue = _extra_int_in_range(value.get("blue"), 0, 0xFFFF)
        if None in (spec, pad, alpha, red, green, blue):
            return None
        return QColorValue(
            spec=spec, alpha=alpha, red=red, green=green, blue=blue, pad=pad
        )
    if not isinstance(value, str) or not value.startswith("#"):
        return None
    try:
        return QColorValue.from_hex(value)
    except ValueError:
        return None


def _extra_float_tuple(value: Any, size: int) -> tuple[float, ...] | None:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        return None
    components: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        components.append(float(item))
    return tuple(components)


def _extra_qfont_dict(value: dict[str, Any]) -> QFontValue | None:
    """Rebuild ``QFontValue`` from ``{"family", "raw_tail_hex"}``."""
    if "family" not in value or "raw_tail_hex" not in value:
        return None
    family = value["family"]
    if family is not None and not isinstance(family, str):
        return None
    hex_text = value["raw_tail_hex"]
    if not isinstance(hex_text, str):
        return None
    try:
        raw_tail = bytes.fromhex(hex_text)
    except ValueError:
        return None
    # Qt 4/5 QFont stream tail: pointSizeF/pixelSize/style/weight/stretch/spacing.
    if len(raw_tail) != 28:
        return None
    return QFontValue(family=family, raw_tail=raw_tail)


def _extra_qbrush_dict(value: dict[str, Any]) -> QBrushValue | None:
    """Rebuild ``QBrushValue`` from ``{"style", "color", "transform"}``."""
    if not {"style", "color", "transform"} <= value.keys():
        return None
    style = value["style"]
    # Texture (24) and gradient styles carry payload this codec cannot rebuild.
    if isinstance(style, bool) or not isinstance(style, int) or not 0 <= style <= 14:
        return None
    color = _extra_qcolor(value["color"])
    transform = _extra_float_tuple(value["transform"], 9)
    if color is None or transform is None:
        return None
    return QBrushValue(style=style, color=color, transform=transform)


def _extra_qpen_dict(value: dict[str, Any]) -> QPenValue | None:
    """Rebuild ``QPenValue`` from the exported pen dict.

    New exports carry ``miter_limit`` / ``dash_pattern`` / ``dash_offset`` and
    the full ``brush``; those fields are restored byte-exactly.  P22-era JSON
    has only the five legacy fields: the verified ``QPenValue`` defaults are
    used instead and :class:`ExtraFidelityWarning` is emitted, so an old spec
    never silently claims a byte-identical pen.
    """
    if not {"style_flags", "cosmetic", "width", "color"} <= value.keys():
        return None
    style_flags = value["style_flags"]
    if isinstance(style_flags, bool) or not isinstance(style_flags, int):
        return None
    if not 0 <= style_flags <= 0xFFFF:
        return None
    cosmetic_raw = value["cosmetic"]
    if isinstance(cosmetic_raw, bool):
        cosmetic = cosmetic_raw
    elif isinstance(cosmetic_raw, int) and cosmetic_raw in (0, 1):
        cosmetic = bool(cosmetic_raw)
    else:
        return None
    width = _extra_number(value["width"])
    if width is None:
        return None

    missing: list[str] = []
    brush_raw = value.get("brush")
    if brush_raw is not None:
        if not isinstance(brush_raw, dict):
            return None
        brush = _extra_qbrush_dict(brush_raw)
        if brush is None:
            return None
    else:
        color = _extra_qcolor(value["color"])
        if color is None:
            return None
        # P22-era JSON carried only the brush color; the solid-style identity
        # brush is the verified default used by ITP pens.
        brush = QBrushValue(style=1, color=color)
        missing.append("brush")

    if "miter_limit" in value:
        miter_limit = _extra_number(value["miter_limit"])
        if miter_limit is None:
            return None
    else:
        miter_limit = 2.0
        missing.append("miter_limit")
    if "dash_pattern" in value:
        dash_pattern = _extra_float_sequence(value["dash_pattern"])
        if dash_pattern is None:
            return None
    else:
        dash_pattern = ()
        missing.append("dash_pattern")
    if "dash_offset" in value:
        dash_offset = _extra_number(value["dash_offset"])
        if dash_offset is None:
            return None
    else:
        dash_offset = 0.0
        missing.append("dash_offset")

    if missing:
        warnings.warn(
            "QPen extra is missing "
            + ", ".join(missing)
            + "; using verified QPenValue defaults. The rebuilt pen is "
            "value-level only, not byte-for-byte.",
            ExtraFidelityWarning,
            stacklevel=3,
        )
    return QPenValue(
        style_flags=style_flags,
        cosmetic=cosmetic,
        width=width,
        brush=brush,
        miter_limit=miter_limit,
        dash_pattern=dash_pattern,
        dash_offset=dash_offset,
    )


def _extra_qbitarray_dict(value: dict[str, Any]) -> QBitArrayValue | None:
    """Rebuild ``QBitArrayValue`` from ``{"num_bits", "raw_hex"}``."""
    if "num_bits" not in value or "raw_hex" not in value:
        return None
    num_bits = value["num_bits"]
    if isinstance(num_bits, bool) or not isinstance(num_bits, int) or num_bits < 0:
        return None
    hex_text = value["raw_hex"]
    if not isinstance(hex_text, str):
        return None
    try:
        raw_bytes = bytes.fromhex(hex_text)
    except ValueError:
        return None
    if len(raw_bytes) != (num_bits + 7) // 8:
        return None
    return QBitArrayValue(num_bits=num_bits, raw_bytes=raw_bytes)
