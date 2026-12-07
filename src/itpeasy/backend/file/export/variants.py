"""JSON-safe serialization of decoded Qt variant payloads."""

from __future__ import annotations

from typing import Any

from itpeasy.qt.datastream import (
    QBitArrayValue,
    QBrushValue,
    QColorValue,
    QFontValue,
    QPaletteValue,
    QPenValue,
    QVariantValue,
)


def _variant_envelope(qtype: int, value: Any, is_null: int = 0) -> dict[str, Any]:
    """Build a self-describing ``{"qtype", "value", ["is_null"]}`` envelope.

    ``is_null`` is omitted when zero so the long-standing P22 JSON shape
    (``{"qtype": ..., "value": ...}``) stays byte-compatible for the common
    case.
    """
    envelope: dict[str, Any] = {"qtype": int(qtype), "value": value}
    if is_null:
        envelope["is_null"] = int(is_null)
    return envelope


def _qcolor_json(value: QColorValue) -> Any:
    """Serialize a QColor, using the 16-bit envelope only when hex is lossy.

    ``to_hex_rgba()`` keeps only the high byte of each channel.  A color whose
    channels are exact 8-bit replicas (``v * 0x101``) and whose ``spec``/``pad``
    bytes are canonical round-trips through the legacy hex string; anything
    else keeps all 16-bit channels plus both header bytes.
    """
    channels = (value.alpha, value.red, value.green, value.blue)
    if value.spec == 1 and value.pad == 0 and all(channel % 257 == 0 for channel in channels):
        return value.to_hex_rgba()
    return {
        "encoding": "qcolor16",
        "spec": int(value.spec),
        "alpha": int(value.alpha),
        "red": int(value.red),
        "green": int(value.green),
        "blue": int(value.blue),
        "pad": int(value.pad),
    }


def _qpalette_json(value: QPaletteValue) -> dict[str, Any] | None:
    """Serialize all 3 x 20 palette brushes; ``None`` for a non-Qt shape."""
    if len(value.groups) != 3 or any(len(roles) != 20 for roles in value.groups):
        return None
    return {
        "groups": [
            [_json_value(brush) for brush in roles] for roles in value.groups
        ]
    }


def _json_value(
    value: Any,
    *,
    qtype: int | None = None,
    is_null: int = 0,
) -> Any:
    """Convert one decoded QVariant payload into a JSON-safe value.

    ``qtype`` is the payload's Qt metatype id from the property stream.  It
    lets structured payloads whose JSON shape is ambiguous (maps, lists,
    polygons, palettes, geometry tuples) carry a self-describing envelope so a
    ``--no-source`` rebuild can restore the original type instead of guessing.
    Callers that only need the legacy shape may omit it.
    """

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, QColorValue):
        return _qcolor_json(value)
    if isinstance(value, QBrushValue):
        return {
            "style": int(value.style),
            "color": _json_value(value.color),
            "transform": [float(v) for v in value.transform],
        }
    if isinstance(value, QPenValue):
        return {
            "style_flags": int(value.style_flags),
            "cosmetic": bool(value.cosmetic),
            "width": float(value.width),
            "color": _json_value(value.brush.color),
            # Full brush keeps non-solid styles and non-identity transforms;
            # ``color`` stays for P22-era rebuilds.
            "brush": _json_value(value.brush),
            "miter_limit": float(value.miter_limit),
            "dash_pattern": [float(v) for v in value.dash_pattern],
            "dash_offset": float(value.dash_offset),
        }
    if isinstance(value, QFontValue):
        return {
            "family": value.family,
            "raw_tail_hex": value.raw_tail.hex(),
        }
    if isinstance(value, QBitArrayValue):
        return {"num_bits": int(value.num_bits), "raw_hex": value.raw_bytes.hex()}
    if isinstance(value, QPaletteValue):
        payload = _qpalette_json(value)
        if payload is None:
            # A manually constructed palette outside Qt's 3 x 20 shape has no
            # rebuild path; keep the legacy repr instead of inventing bytes.
            return str(value)
        if qtype is not None:
            return _variant_envelope(qtype, payload, is_null)
        return payload
    if isinstance(value, QVariantValue):
        return _variant_envelope(value.qtype, _json_value(value.value), value.is_null)
    if isinstance(value, bytes):
        return {"encoding": "hex", "hex": value.hex()}
    if isinstance(value, dict):
        # QVariantMap/QVariantHash decode to ``{key: QVariantValue}``.  Dict
        # insertion order is the stream order (sorted for QMap, hash order for
        # QVariantHash) and is preserved: keys are never re-sorted here.
        payload = {str(map_key): _json_value(item) for map_key, item in value.items()}
        if qtype in (8, 28):
            return _variant_envelope(qtype, payload, is_null)
        return payload
    if isinstance(value, (tuple, list)):
        payload = [_json_value(item) for item in value]
        if qtype is not None:
            return _variant_envelope(qtype, payload, is_null)
        return payload
    return str(value)
