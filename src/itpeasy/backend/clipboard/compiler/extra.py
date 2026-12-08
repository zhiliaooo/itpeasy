"""Encode author-supplied raw widget properties from JSON.

``_extra_widget_property`` is the compiler entry point; it classifies the
recovered class schema and delegates payload shapes to :mod:`.extra_shapes`.
"""

from __future__ import annotations

import warnings
from typing import Any

from itpeasy.qt.datastream import QColorValue, QVariantValue, WidgetProperty
from itpeasy.qt.metatypes import get_metatype_name

from .extra_shapes import (
    _INT32_MAX,
    _INT32_MIN,
    _INT64_MAX,
    _INT64_MIN,
    _UINT32_MAX,
    _UINT64_MAX,
    _extra_float_pairs,
    _extra_float_sequence,
    _extra_hex_bytes,
    _extra_int_in_range,
    _extra_int_pairs,
    _extra_int_sequence,
    _extra_qbitarray_dict,
    _extra_qbrush_dict,
    _extra_qcolor,
    _extra_qfont_dict,
    _extra_qpalette_payload,
    _extra_qpen_dict,
)
from .models import ExtraFidelityWarning


#: Sentinel for "this QVariant payload shape cannot be re-encoded safely".
_UNSUPPORTED_EXTRA = object()


#: Metatype ids (Qt 4.8 / Qt 5 classic table, see ``qt/metatypes.py``) of the
#: JSON-dict envelopes ``hmiproj.export`` emits for decoded QVariant payloads.
_EXTRA_DICT_TYPE_QTYPES: dict[str, int] = {
    "QBitArray": 13,
    "QBrush": 66,
    "QByteArray": 12,
    "QChar": 7,
    "QColor": 67,
    "QFont": 64,
    "QLine": 23,
    "QLineF": 24,
    "QPalette": 68,
    "QPen": 77,
    "QPoint": 25,
    "QPointF": 26,
    "QPolygon": 71,
    "QPolygonF": 87,
    "QRect": 19,
    "QRectF": 20,
    "QSize": 21,
    "QSizeF": 22,
    "QStringList": 11,
    "QTransform": 81,
    "QVariantHash": 28,
    "QVariantList": 9,
    "QVariantMap": 8,
}

#: ``QVariant`` declares no single metatype: the stream carries the contained
#: type, so the exported payload shape decides which id to emit.
_EXTRA_WILDCARD_TYPES = frozenset({"QVariant"})

#: Qt types the JSON export cannot carry losslessly (they are not decoded by
#: ``qt/datastream.py``).  A hand-authored extra for one of these keeps the
#: native template bytes and emits :class:`ExtraFidelityWarning`.
_EXTRA_LOSSY_TYPES: dict[str, int] = {
    "QIcon": 69,
    "QImage": 70,
    "QKeySequence": 76,
    "QPixmap": 65,
    "QRegion": 72,
    "QSizePolicy": 75,
}
_EXTRA_LOSSY_QTYPES = frozenset(_EXTRA_LOSSY_TYPES.values())


def _extra_declared_qtype(spec: dict[str, Any]) -> tuple[str, int | None]:
    """Classify the recovered class-schema entry for one raw property.

    Returns ``(kind, qtype)`` with ``kind`` in ``{"none", "concrete",
    "wildcard", "unknown"}``.  ``none`` means the class does not declare the
    property, so the JSON shape alone may decide.  ``wildcard`` is ``QVariant``
    (no single id).  ``unknown`` is a declared type this compiler cannot map --
    dict payloads are then ignored rather than re-encoded on a guess.
    """
    for field in ("qtype", "qtype_id"):
        raw = spec.get(field)
        if raw is None:
            continue
        try:
            qtype = int(raw)
        except (TypeError, ValueError):
            return "unknown", None
        # ``qtype_id`` is 0 for enum declarations and -1 for ``QVariant``;
        # neither identifies a concrete stream type.
        if qtype <= 0:
            continue
        return "concrete", qtype
    declared_type = spec.get("type")
    if not declared_type:
        return "none", None
    if declared_type in _EXTRA_DICT_TYPE_QTYPES:
        return "concrete", _EXTRA_DICT_TYPE_QTYPES[declared_type]
    if declared_type in _EXTRA_WILDCARD_TYPES:
        return "wildcard", None
    return "unknown", None


def _extra_lossy_type_name(spec: dict[str, Any]) -> str | None:
    """Return the declared Qt type when it has no lossless JSON carrier."""
    declared_type = spec.get("type")
    if isinstance(declared_type, str) and declared_type in _EXTRA_LOSSY_TYPES:
        return declared_type
    for field in ("qtype", "qtype_id"):
        raw = spec.get(field)
        if raw is None:
            continue
        try:
            qtype = int(raw)
        except (TypeError, ValueError):
            continue
        if qtype in _EXTRA_LOSSY_QTYPES:
            return next(
                name for name, value in _EXTRA_LOSSY_TYPES.items() if value == qtype
            )
    return None


def _extra_variant_payload(qtype: int, value: Any) -> Any:
    """Re-encode the ``value`` of a QVariant payload declared as ``qtype``.

    ``_UNSUPPORTED_EXTRA`` means "safe ignore"; ``None`` is a legitimate
    payload for null strings/invalid variants.
    """
    type_name = get_metatype_name(qtype, 4)  # ITP baseline is Qt 4.8.6

    if type_name == "Invalid":
        if value is None:
            return None
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return _UNSUPPORTED_EXTRA
    if type_name == "bool":
        return value if isinstance(value, bool) else _UNSUPPORTED_EXTRA
    if type_name == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return _UNSUPPORTED_EXTRA
        if not _INT32_MIN <= value <= _INT32_MAX:
            return _UNSUPPORTED_EXTRA
        return value
    if type_name == "uint":
        if isinstance(value, bool) or not isinstance(value, int):
            return _UNSUPPORTED_EXTRA
        if not 0 <= value <= _UINT32_MAX:
            return _UNSUPPORTED_EXTRA
        return value
    if type_name == "qlonglong":
        if isinstance(value, bool) or not isinstance(value, int):
            return _UNSUPPORTED_EXTRA
        if not _INT64_MIN <= value <= _INT64_MAX:
            return _UNSUPPORTED_EXTRA
        return value
    if type_name == "qulonglong":
        if isinstance(value, bool) or not isinstance(value, int):
            return _UNSUPPORTED_EXTRA
        if not 0 <= value <= _UINT64_MAX:
            return _UNSUPPORTED_EXTRA
        return value
    if type_name == "double":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _UNSUPPORTED_EXTRA
        return float(value)
    if type_name == "QChar":
        if isinstance(value, str) and len(value) == 1:
            return value
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 0xFFFF:
            return value
        return _UNSUPPORTED_EXTRA
    if type_name == "QString":
        if value is None or isinstance(value, str):
            return value
        return _UNSUPPORTED_EXTRA
    if type_name == "QStringList":
        if not isinstance(value, (list, tuple)):
            return _UNSUPPORTED_EXTRA
        items: list[str | None] = []
        for item in value:
            if item is not None and not isinstance(item, str):
                return _UNSUPPORTED_EXTRA
            items.append(item)
        return items
    if type_name == "QByteArray":
        if not isinstance(value, dict):
            return _UNSUPPORTED_EXTRA
        data = _extra_hex_bytes(value)
        return _UNSUPPORTED_EXTRA if data is None else data
    if type_name == "QBitArray":
        if not isinstance(value, dict):
            return _UNSUPPORTED_EXTRA
        bits = _extra_qbitarray_dict(value)
        return _UNSUPPORTED_EXTRA if bits is None else bits
    if type_name == "QFont":
        if not isinstance(value, dict):
            return _UNSUPPORTED_EXTRA
        font = _extra_qfont_dict(value)
        return _UNSUPPORTED_EXTRA if font is None else font
    if type_name == "QBrush":
        if not isinstance(value, dict):
            return _UNSUPPORTED_EXTRA
        brush = _extra_qbrush_dict(value)
        return _UNSUPPORTED_EXTRA if brush is None else brush
    if type_name == "QPen":
        if not isinstance(value, dict):
            return _UNSUPPORTED_EXTRA
        pen = _extra_qpen_dict(value)
        return _UNSUPPORTED_EXTRA if pen is None else pen
    if type_name == "QColor":
        color = _extra_qcolor(value)
        return _UNSUPPORTED_EXTRA if color is None else color
    if type_name == "QPalette":
        palette = _extra_qpalette_payload(value)
        return _UNSUPPORTED_EXTRA if palette is None else palette
    if type_name == "QPolygon":
        points = _extra_int_pairs(value)
        return _UNSUPPORTED_EXTRA if points is None else points
    if type_name == "QPolygonF":
        points_f = _extra_float_pairs(value)
        return _UNSUPPORTED_EXTRA if points_f is None else points_f
    if type_name == "QRect":
        rect = _extra_int_sequence(value, 4)
        return _UNSUPPORTED_EXTRA if rect is None else rect
    if type_name == "QLine":
        line = _extra_int_sequence(value, 4)
        return _UNSUPPORTED_EXTRA if line is None else line
    if type_name == "QPoint":
        point = _extra_int_sequence(value, 2)
        return _UNSUPPORTED_EXTRA if point is None else point
    if type_name == "QSize":
        size = _extra_int_sequence(value, 2)
        return _UNSUPPORTED_EXTRA if size is None else size
    if type_name == "QRectF":
        rect_f = _extra_float_sequence(value, 4)
        return _UNSUPPORTED_EXTRA if rect_f is None else rect_f
    if type_name == "QLineF":
        line_f = _extra_float_sequence(value, 4)
        return _UNSUPPORTED_EXTRA if line_f is None else line_f
    if type_name == "QPointF":
        point_f = _extra_float_sequence(value, 2)
        return _UNSUPPORTED_EXTRA if point_f is None else point_f
    if type_name == "QSizeF":
        size_f = _extra_float_sequence(value, 2)
        return _UNSUPPORTED_EXTRA if size_f is None else size_f
    if type_name == "QTransform":
        transform = _extra_float_sequence(value, 9)
        return _UNSUPPORTED_EXTRA if transform is None else transform
    if type_name == "QVariantList":
        if not isinstance(value, (list, tuple)):
            return _UNSUPPORTED_EXTRA
        variant_items: list[QVariantValue] = []
        for item in value:
            encoded = _extra_variant_item(item)
            if encoded is _UNSUPPORTED_EXTRA:
                return _UNSUPPORTED_EXTRA
            variant_items.append(encoded)
        return variant_items
    if type_name in ("QVariantMap", "QVariantHash"):
        return _extra_variant_map_payload(value)
    warnings.warn(
        f"Qt metatype {qtype} ({type_name}) has no JSON re-encoding; the "
        "native template property is kept unchanged.",
        ExtraFidelityWarning,
        stacklevel=2,
    )
    return _UNSUPPORTED_EXTRA


def _extra_variant_map_payload(value: Any) -> Any:
    """Rebuild a QVariantMap/QVariantHash payload.

    Both Qt types share the count + key + QVariant wire layout.  The decoded
    dict already carries the source order -- sorted for QMap, QHash iteration
    order for QVariantHash -- and ``write_qvariant_map`` writes that order
    unchanged, so neither type is re-sorted here.
    """
    if not isinstance(value, dict):
        return _UNSUPPORTED_EXTRA
    variant_map: dict[str, QVariantValue] = {}
    for map_key, item in value.items():
        if not isinstance(map_key, str):
            return _UNSUPPORTED_EXTRA
        encoded = _extra_variant_item(item)
        if encoded is _UNSUPPORTED_EXTRA:
            return _UNSUPPORTED_EXTRA
        variant_map[map_key] = encoded
    return variant_map


def _extra_variant_item(value: Any) -> Any:
    """Rebuild one nested ``{"qtype", "value", ["is_null"]}`` ``QVariantValue``."""
    if not isinstance(value, dict) or "qtype" not in value or "value" not in value:
        return _UNSUPPORTED_EXTRA
    qtype = value["qtype"]
    if isinstance(qtype, bool) or not isinstance(qtype, int) or qtype < 0:
        return _UNSUPPORTED_EXTRA
    is_null = _extra_int_in_range(value.get("is_null", 0), 0, 0xFF)
    if is_null is None:
        return _UNSUPPORTED_EXTRA
    payload = _extra_variant_payload(qtype, value["value"])
    if payload is _UNSUPPORTED_EXTRA:
        return _UNSUPPORTED_EXTRA
    return QVariantValue(qtype=qtype, is_null=is_null, value=payload)


def _extra_dict_widget_property(
    key: str,
    value: dict[str, Any],
    spec: dict[str, Any],
) -> WidgetProperty | None:
    """Re-encode one JSON-dict extra value emitted by ``hmiproj.export``.

    Shapes are recognised first, then checked against the recovered class
    schema: a concrete declared qtype must match the shape, while an undeclared
    property (or the wildcard ``QVariant``) is re-encoded from the shape.
    Unknown dicts return ``None`` so a surprising payload never raises.
    """
    kind, declared_qtype = _extra_declared_qtype(spec)
    if kind == "unknown":
        return None

    def matches(shape_qtype: int) -> bool:
        return kind != "concrete" or declared_qtype == shape_qtype

    if value.get("encoding") == "qcolor16":
        color = _extra_qcolor(value)
        if color is None or not matches(67):  # QColor
            return None
        return WidgetProperty(key, 67, 0, color)
    if "encoding" in value and "hex" in value:
        data = _extra_hex_bytes(value)
        if data is None or not matches(12):  # QByteArray
            return None
        return WidgetProperty(key, 12, 0, data)
    if "family" in value and "raw_tail_hex" in value:
        font = _extra_qfont_dict(value)
        if font is None or not matches(64):  # QFont
            return None
        return WidgetProperty(key, 64, 0, font)
    if {"style", "color", "transform"} <= value.keys():
        brush = _extra_qbrush_dict(value)
        if brush is None or not matches(66):  # QBrush
            return None
        return WidgetProperty(key, 66, 0, brush)
    if {"style_flags", "cosmetic", "width", "color"} <= value.keys():
        if not matches(77):  # QPen
            return None
        pen = _extra_qpen_dict(value)
        if pen is None:
            return None
        return WidgetProperty(key, 77, 0, pen)
    if "num_bits" in value and "raw_hex" in value:
        bits = _extra_qbitarray_dict(value)
        if bits is None or not matches(13):  # QBitArray
            return None
        return WidgetProperty(key, 13, 0, bits)
    if "qtype" in value and "value" in value:
        qtype = value["qtype"]
        if isinstance(qtype, bool) or not isinstance(qtype, int) or qtype < 0:
            return None
        if kind == "concrete" and declared_qtype != qtype:
            return None
        is_null = _extra_int_in_range(value.get("is_null", 0), 0, 0xFF)
        if is_null is None:
            return None
        payload = _extra_variant_payload(qtype, value["value"])
        if payload is _UNSUPPORTED_EXTRA:
            return None
        # A top-level QVariant property is serialized with the id of its
        # contained type (read_qvariant unwraps it), so the payload is emitted
        # directly at that id instead of nesting a QVariantValue that
        # write_qvariant could not encode for a concrete outer type.
        return WidgetProperty(key, qtype, is_null, payload)
    return None


def _extra_widget_property(
    key: str,
    value: Any,
    spec: dict[str, Any],
    enum_tables: dict[str, dict[str, int]],
) -> WidgetProperty | None:
    """Encode one author-supplied raw property using the recovered class schema."""
    lossy_type = _extra_lossy_type_name(spec)
    if lossy_type is not None:
        # QIcon/QPixmap/QImage/... have no lossless JSON carrier in this codec.
        # Keep the captured template bytes instead of writing a guessed
        # payload; the caller falls back to the original template property.
        warnings.warn(
            f"declared Qt type {lossy_type} cannot be re-encoded from JSON; "
            f"keeping the native template value for {key!r}.",
            ExtraFidelityWarning,
            stacklevel=2,
        )
        return None
    if "qtype" in spec and spec.get("qtype") == 0:
        # An explicit qtype 0 is an invalid/null captured variant.  The
        # template's own bytes are authoritative; do not infer a type from the
        # JSON value (this also covers bool/float, not just int32 overflow).
        return None
    enum_name = spec.get("enum")
    if enum_name and isinstance(value, str):
        values = enum_tables.get(enum_name) or {}
        if value in values:
            return WidgetProperty(key, 2, 0, int(values[value]))
    if spec.get("type") == "QColor" and isinstance(value, str) and value.startswith("#"):
        return WidgetProperty(key, 67, 0, QColorValue.from_hex(value))
    if isinstance(value, bool):
        return WidgetProperty(key, 1, 0, value)
    if isinstance(value, int):
        declared_qtype = spec.get("qtype")
        if declared_qtype == 0:
            # Kept for the historical int-only guard; the generic qtype 0
            # check above already handles every value type.
            return None
        if declared_qtype == 1:
            # Qt serializes bool as a 4-byte int; captured native templates can
            # carry 0xFFFFFFFF (true) even though the declared type is bool.
            return WidgetProperty(key, 1, 0, bool(value))
        if declared_qtype == 7:
            # QChar: write_qvariant accepts a code unit int.
            if not 0 <= value <= 0xFFFF:
                return None
            return WidgetProperty(key, 7, 0, value)
        if declared_qtype == 3:
            if not 0 <= value <= _UINT32_MAX:
                return None
            return WidgetProperty(key, 3, 0, value)
        if declared_qtype == 4:
            if not _INT64_MIN <= value <= _INT64_MAX:
                return None
            return WidgetProperty(key, 4, 0, value)
        if declared_qtype == 5:
            if not 0 <= value <= _UINT64_MAX:
                return None
            return WidgetProperty(key, 5, 0, value)
        if declared_qtype == 2 and not _INT32_MIN <= value <= _INT32_MAX:
            # The source row carried a value wider than int32; prefer uint32
            # when it fits, otherwise refuse instead of overflowing struct.pack.
            if 0 <= value <= _UINT32_MAX:
                return WidgetProperty(key, 3, 0, value)
            return None
        return WidgetProperty(key, 3 if declared_qtype == 3 else 2, 0, value)
    if isinstance(value, float):
        return WidgetProperty(key, 6, 0, value)
    if isinstance(value, str):
        declared_qtype = spec.get("qtype")
        if declared_qtype is None:
            declared_qtype = spec.get("qtype_id")
        if declared_qtype is not None:
            try:
                declared_qtype = int(declared_qtype)
            except (TypeError, ValueError):
                return None
            if declared_qtype == 7:
                # QChar payloads decode to a one-character string.
                if len(value) != 1:
                    return None
                return WidgetProperty(key, 7, 0, value)
            if declared_qtype != 10:
                # A string payload for a non-QString declaration (for example
                # the exported QPalette repr) cannot be re-encoded safely;
                # keep the captured template value instead of writing a wrong
                # QString.
                return None
        return WidgetProperty(key, 10, 0, value)
    if isinstance(value, dict):
        return _extra_dict_widget_property(key, value, spec)
    if isinstance(value, (list, tuple)):
        return _extra_sequence_widget_property(key, value, spec)
    return None


def _extra_sequence_widget_property(
    key: str, value: Any, spec: dict[str, Any]
) -> WidgetProperty | None:
    """Encode a bare JSON list using the declared concrete Qt type.

    Covers QVariantList/QStringList, QPolygon/QPolygonF and the numeric
    geometry types (QRect/QSize/QPoint/.../QTransform).  A list with no
    declared qtype, or the wildcard QVariant, is ambiguous and is not guessed.
    """
    kind, declared_qtype = _extra_declared_qtype(spec)
    if kind != "concrete" or declared_qtype is None:
        return None
    payload = _extra_variant_payload(declared_qtype, value)
    if payload is _UNSUPPORTED_EXTRA:
        return None
    return WidgetProperty(key, declared_qtype, 0, payload)


def _encode_extra_props(
    extra: dict[str, Any],
    declared_props: dict[str, Any],
    enum_tables: dict[str, dict[str, int]],
    existing_keys: set[str],
) -> list[WidgetProperty]:
    """Encode extra properties whose keys the compiler has not already emitted.

    Compiler-generated values win: a raw extra with the same key is skipped
    instead of appended twice (some Qt consumers apply duplicate keys in an
    unverified order).
    """
    encoded_props: list[WidgetProperty] = []
    seen = set(existing_keys)
    for key, value in extra.items():
        if key in seen:
            continue
        encoded = _extra_widget_property(key, value, declared_props.get(key) or {}, enum_tables)
        if encoded is not None:
            encoded_props.append(encoded)
            seen.add(key)
    return encoded_props
