"""White-box binary codecs for ITP chart / curve / monitor widgets.

The layouts below were reverse-engineered from ``ScreenModule.dll`` (Qt 4.8
``QDataStream``, big-endian) and are mirrored from the byte-exact reference
implementation verified against the vendor project corpus:

* ``PieChart.pieData`` -- a count-free sequence of
  ``(QString name, qint32 tagId, QColor color)`` records.
* ``XYCurve.xyChannelData`` -- a ``QVariant`` schema header (``Int`` level or
  ``ULongLong`` presence flag) followed by a ``qint32`` channel count and one
  fixed 88-byte channel core per entry.  Schema level 1 appends a 12-byte
  ``(qint32, qint32, qint32)`` extension tail.
* ``DynCurve.dynCurveData`` -- a ``QVariant`` version, ``qint32`` segment
  count, ``count * 5 * qint32`` segment fields and one trailing ``qint32``.
* ``TagMonitorView.tagMonitorData`` -- a ``QVariant`` version, ``qint32`` item
  count and per item ``(QString tag, QString description, 2 * (quint8 flag,
  QString label))``.
* ``QList<int> columnWidths`` (``OperationRecordView`` / ``AlarmView``) -- a
  ``quint32`` count followed by ``count * qint32``.

Every decoder preserves unknown-but-captured values (raw 16-bit QColor words,
version type/flag, trailing parameter) so ``decode -> encode`` is byte-exact.
All structural violations raise :class:`WhiteboxChartCodecError`; a truncated
or over-long stream never silently loses bytes.
"""

from __future__ import annotations

import struct
from typing import Any, Sequence

from .whitebox import (
    WhiteboxCodecError,
    _read_qstring,
    _write_qstring,
    decode_qcolor_qt4,
    encode_qcolor_qt4,
)

#: Guard bounds for the counted arrays (mirrors the reference codecs).
_MAX_CHANNELS = 64
_MAX_SEGMENTS = 4096
_MAX_ITEMS = 4096
_MAX_INT_LIST = 4096

#: QVariant metatype ids accepted in version headers (Int / LongLong / ULongLong).
_VERSION_TYPES = frozenset({2, 4, 5})

#: XYCurve channel core: 11 ``qint32`` followed by 4 ``double``.
_XY_INT_FIELDS: tuple[str, ...] = (
    "xSourceTagId",
    "ySourceTagId",
    "controlTagId",
    "lineWidth",
    "lineStyle",
    "pointCountTagId",
    "samplePoints",
    "xMinTagId",
    "xMaxTagId",
    "yMinTagId",
    "yMaxTagId",
)
_XY_FLOAT_FIELDS: tuple[str, ...] = ("xMin", "xMax", "yMin", "yMax")
_XY_CHANNEL_CORE_BYTES = 1 + 4 * 11 + 8 * 4
_XY_V1_EXT_BYTES = 4 * 3

#: Safe colour cycle for synthetic XY channels (``#RRGGBB`` shortcuts).
_XY_DEFAULT_COLORS: tuple[str, ...] = (
    "#22C55E",
    "#3B82F6",
    "#F59E0B",
    "#EF4444",
    "#8B5CF6",
    "#14B8A6",
)


class WhiteboxChartCodecError(WhiteboxCodecError):
    """Raised when a chart / curve white-box stream violates its layout."""


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _need(buf: bytes, off: int, size: int, what: str) -> None:
    if off + size > len(buf):
        raise WhiteboxChartCodecError(
            f"{what} truncated at offset {off} (need {size} bytes, total {len(buf)})"
        )


def _read_string(buf: bytes, off: int, what: str) -> tuple[str | None, int]:
    try:
        return _read_qstring(buf, off)
    except WhiteboxCodecError as exc:
        raise WhiteboxChartCodecError(f"{what}: {exc}") from exc


def _write_string(text: str | None, what: str) -> bytes:
    if text is not None and not isinstance(text, str):
        raise WhiteboxChartCodecError(f"{what} must be a string or None, got {type(text).__name__}")
    return _write_qstring(text)


def _read_color(buf: bytes, off: int, what: str) -> tuple[dict[str, Any], int]:
    try:
        return decode_qcolor_qt4(buf, off)
    except WhiteboxCodecError as exc:
        raise WhiteboxChartCodecError(f"{what}: {exc}") from exc


def _write_color(color: Any, what: str) -> bytes:
    try:
        return encode_qcolor_qt4(color)
    except WhiteboxCodecError as exc:
        raise WhiteboxChartCodecError(f"{what}: {exc}") from exc


def _pack(fmt: str, what: str, *values: Any) -> bytes:
    try:
        return struct.pack(fmt, *values)
    except struct.error as exc:
        raise WhiteboxChartCodecError(f"{what}: {exc}") from exc


def _as_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WhiteboxChartCodecError(f"{what} must be an integer, got {value!r}")
    return value


def _as_float(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WhiteboxChartCodecError(f"{what} must be numeric, got {value!r}")
    return float(value)


def _read_version(buf: bytes, off: int, what: str) -> tuple[dict[str, Any], int]:
    _need(buf, off, 5, f"{what}.version")
    vtype, flag = struct.unpack_from(">IB", buf, off)
    off += 5
    if vtype == 2:
        _need(buf, off, 4, f"{what}.version.payload")
        (value,) = struct.unpack_from(">i", buf, off)
        off += 4
    elif vtype == 4:
        _need(buf, off, 8, f"{what}.version.payload")
        (value,) = struct.unpack_from(">q", buf, off)
        off += 8
    elif vtype == 5:
        _need(buf, off, 8, f"{what}.version.payload")
        (value,) = struct.unpack_from(">Q", buf, off)
        off += 8
    else:
        raise WhiteboxChartCodecError(
            f"{what}.version has unsupported QVariant type {vtype} "
            f"(expected 2/4/5)"
        )
    return {"type": vtype, "value": int(value), "flag": int(flag)}, off


def _write_version(version: Any, what: str) -> bytes:
    if not isinstance(version, dict):
        raise WhiteboxChartCodecError(f"{what}.versionVariant must be an object")
    vtype = _as_int(version.get("type", 5), f"{what}.versionVariant.type")
    if vtype not in _VERSION_TYPES:
        raise WhiteboxChartCodecError(
            f"{what}.versionVariant.type {vtype} is not one of {sorted(_VERSION_TYPES)}"
        )
    flag = _as_int(version.get("flag", 0), f"{what}.versionVariant.flag")
    if not 0 <= flag <= 0xFF:
        raise WhiteboxChartCodecError(f"{what}.versionVariant.flag out of range: {flag}")
    value = _as_int(version.get("value"), f"{what}.versionVariant.value")
    out = bytearray(_pack(">IB", what, vtype, flag))
    if vtype == 2:
        out += _pack(">i", f"{what}.versionVariant.value", value)
    elif vtype == 4:
        out += _pack(">q", f"{what}.versionVariant.value", value)
    else:
        out += _pack(">Q", f"{what}.versionVariant.value", value)
    return bytes(out)


def _check_sequence(value: Any, what: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise WhiteboxChartCodecError(f"{what} must be a sequence of objects")
    return value


# ---------------------------------------------------------------------------
# 1. PieChart.pieData (PieChart::sub_10038170 / PieChartEditor::sub_1022DF70)
# ---------------------------------------------------------------------------
def decode_pie_data(raw: bytes) -> list[dict[str, Any]]:
    """Decode ``PieChart.pieData`` into channel dicts.

    Each channel carries ``name`` (``QString`` or ``None``), ``tagId``
    (``qint32``) and ``color`` (a lossless 11-byte QColor dict from
    :func:`decode_qcolor_qt4`).
    """
    buf = bytes(raw)
    off = 0
    channels: list[dict[str, Any]] = []
    while off < len(buf):
        name, off = _read_string(buf, off, "pieData.name")
        _need(buf, off, 4, "pieData.tagId")
        (tag_id,) = struct.unpack_from(">i", buf, off)
        off += 4
        color, off = _read_color(buf, off, "pieData.color")
        channels.append({"name": name, "tagId": int(tag_id), "color": color})
    return channels


def encode_pie_data(channels: Sequence[dict[str, Any]]) -> bytes:
    """Encode pie channel dicts back to ``PieChart.pieData`` bytes.

    ``color`` accepts either a decoded QColor dict or a vendor shortcut such
    as ``"#22C55E"`` / ``"#22C55E80"``.
    """
    items = _check_sequence(channels, "pieData channels")
    out = bytearray()
    for index, channel in enumerate(items):
        where = f"pieData[{index}]"
        if not isinstance(channel, dict):
            raise WhiteboxChartCodecError(f"{where} must be an object")
        if "name" not in channel:
            raise WhiteboxChartCodecError(f"{where}.name is required")
        out += _write_string(channel["name"], f"{where}.name")
        if "tagId" not in channel:
            raise WhiteboxChartCodecError(f"{where}.tagId is required")
        tag_id = _as_int(channel["tagId"], f"{where}.tagId")
        out += _pack(">i", f"{where}.tagId", tag_id)
        if "color" not in channel:
            raise WhiteboxChartCodecError(f"{where}.color is required")
        out += _write_color(channel["color"], f"{where}.color")
    return bytes(out)


# ---------------------------------------------------------------------------
# 2. XYCurve.xyChannelData (XYCurve::sub_1008DB50 / sub_1008C2B0)
# ---------------------------------------------------------------------------
def _xy_schema_level(version: dict[str, Any]) -> int:
    vtype = int(version["type"])
    value = int(version["value"])
    if vtype == 2:
        level = value
    elif vtype == 5:
        level = 1 if value > 0 else 0
    else:
        raise WhiteboxChartCodecError(
            f"unsupported xyChannelData version QVariant type {vtype}"
        )
    if level not in (0, 1):
        raise WhiteboxChartCodecError(
            f"unsupported xyChannelData schema level {level} (expected 0 or 1)"
        )
    return level


def decode_xy_channel_data(raw: bytes) -> dict[str, Any]:
    """Decode ``XYCurve.xyChannelData`` losslessly (schema levels 0 and 1)."""
    buf = bytes(raw)
    version, off = _read_version(buf, 0, "xyChannelData")
    level = _xy_schema_level(version)
    _need(buf, off, 4, "xyChannelData.channelCount")
    (count,) = struct.unpack_from(">i", buf, off)
    off += 4
    if count < 0 or count > _MAX_CHANNELS:
        raise WhiteboxChartCodecError(f"xyChannelData channelCount {count} out of range")
    channels: list[dict[str, Any]] = []
    for index in range(count):
        where = f"xyChannelData.channels[{index}]"
        _need(buf, off, _XY_CHANNEL_CORE_BYTES, f"{where}.core")
        channel_index = buf[off]
        off += 1
        ints = struct.unpack_from(">11i", buf, off)
        off += 44
        floats = struct.unpack_from(">4d", buf, off)
        off += 32
        color, off = _read_color(buf, off, f"{where}.color")
        channel: dict[str, Any] = {"channelIndex": int(channel_index)}
        for field, value in zip(_XY_INT_FIELDS, ints):
            channel[field] = int(value)
        for field, value in zip(_XY_FLOAT_FIELDS, floats):
            channel[field] = float(value)
        channel["color"] = color
        if level >= 1:
            _need(buf, off, _XY_V1_EXT_BYTES, f"{where}.v1Ext")
            channel["v1Ext"] = [int(v) for v in struct.unpack_from(">3i", buf, off)]
            off += _XY_V1_EXT_BYTES
        else:
            channel["v1Ext"] = None
        channels.append(channel)
    if off != len(buf):
        raise WhiteboxChartCodecError(
            f"xyChannelData has {len(buf) - off} trailing byte(s): {buf[off:].hex()}"
        )
    return {
        "versionVariant": version,
        "schemaLevel": level,
        "channels": channels,
    }


def encode_xy_channel_data(doc: dict[str, Any]) -> bytes:
    """Encode an :func:`decode_xy_channel_data` document byte-exactly."""
    if not isinstance(doc, dict):
        raise WhiteboxChartCodecError("xyChannelData document must be an object")
    if "versionVariant" not in doc:
        raise WhiteboxChartCodecError("xyChannelData.versionVariant is required")
    version = doc["versionVariant"]
    out = bytearray(_write_version(version, "xyChannelData"))
    level = _xy_schema_level(version)
    if "schemaLevel" in doc:
        declared = _as_int(doc["schemaLevel"], "xyChannelData.schemaLevel")
        if declared != level:
            raise WhiteboxChartCodecError(
                f"xyChannelData.schemaLevel {declared} disagrees with version "
                f"level {level}"
            )
    channels = _check_sequence(doc.get("channels"), "xyChannelData.channels")
    if len(channels) > _MAX_CHANNELS:
        raise WhiteboxChartCodecError(
            f"xyChannelData has {len(channels)} channels (max {_MAX_CHANNELS})"
        )
    out += _pack(">i", "xyChannelData.channelCount", len(channels))
    for index, channel in enumerate(channels):
        where = f"xyChannelData.channels[{index}]"
        if not isinstance(channel, dict):
            raise WhiteboxChartCodecError(f"{where} must be an object")
        channel_index = _as_int(channel.get("channelIndex", index), f"{where}.channelIndex")
        if not 0 <= channel_index <= 0xFF:
            raise WhiteboxChartCodecError(f"{where}.channelIndex out of range: {channel_index}")
        out.append(channel_index)
        ints: list[int] = []
        for field in _XY_INT_FIELDS:
            if field not in channel:
                raise WhiteboxChartCodecError(f"{where}.{field} is required")
            ints.append(_as_int(channel[field], f"{where}.{field}"))
        out += _pack(">11i", f"{where}.core", *ints)
        floats: list[float] = []
        for field in _XY_FLOAT_FIELDS:
            if field not in channel:
                raise WhiteboxChartCodecError(f"{where}.{field} is required")
            floats.append(_as_float(channel[field], f"{where}.{field}"))
        out += _pack(">4d", f"{where}.core", *floats)
        if "color" not in channel:
            raise WhiteboxChartCodecError(f"{where}.color is required")
        out += _write_color(channel["color"], f"{where}.color")
        if level >= 1:
            ext = channel.get("v1Ext")
            if ext is None:
                ext = [-1, -1, -1]
            ext_values = _check_sequence(ext, f"{where}.v1Ext")
            if len(ext_values) != 3:
                raise WhiteboxChartCodecError(f"{where}.v1Ext requires exactly 3 ints")
            out += _pack(
                ">3i",
                f"{where}.v1Ext",
                *[_as_int(value, f"{where}.v1Ext[{i}]") for i, value in enumerate(ext_values)],
            )
        elif channel.get("v1Ext") is not None:
            raise WhiteboxChartCodecError(
                f"{where}.v1Ext is only valid for schema level 1"
            )
    return bytes(out)


def build_xy_channel_data(
    channels: Sequence[dict[str, Any]],
    *,
    schema_level: int = 1,
) -> bytes:
    """Build a native ``XYCurve.xyChannelData`` blob from friendly channel dicts.

    Missing numeric fields receive safe industrial defaults (line width 2,
    solid line, 20 samples, 0..100 axes) and missing colours cycle through a
    readable palette.  ``schema_level=1`` (the vendor default in current
    examples) appends the 12-byte ``v1Ext`` tail.
    """
    if isinstance(schema_level, bool) or not isinstance(schema_level, int):
        raise WhiteboxChartCodecError("schema_level must be 0 or 1")
    if schema_level not in (0, 1):
        raise WhiteboxChartCodecError(f"schema_level {schema_level} is not 0 or 1")
    items = _check_sequence(channels, "xyChannelData channels")
    built: list[dict[str, Any]] = []
    for index, channel in enumerate(items):
        where = f"xyChannelData.channels[{index}]"
        if not isinstance(channel, dict):
            raise WhiteboxChartCodecError(f"{where} must be an object")
        record: dict[str, Any] = {
            "channelIndex": index,
            "xSourceTagId": -1,
            "ySourceTagId": -1,
            "controlTagId": -1,
            "lineWidth": 2,
            "lineStyle": 1,
            "pointCountTagId": -1,
            "samplePoints": 20,
            "xMinTagId": -1,
            "xMaxTagId": -1,
            "yMinTagId": -1,
            "yMaxTagId": -1,
            "xMin": 0.0,
            "xMax": 100.0,
            "yMin": 0.0,
            "yMax": 100.0,
            "color": _XY_DEFAULT_COLORS[index % len(_XY_DEFAULT_COLORS)],
        }
        record.update(channel)
        if schema_level >= 1 and record.get("v1Ext") is None:
            record["v1Ext"] = [-1, -1, -1]
        built.append(record)
    return encode_xy_channel_data(
        {
            "versionVariant": {"type": 2, "value": schema_level, "flag": 0},
            "schemaLevel": schema_level,
            "channels": built,
        }
    )


# ---------------------------------------------------------------------------
# 3. DynCurve.dynCurveData (DynCurve::sub_100E85B0)
# ---------------------------------------------------------------------------
def decode_dyn_curve_data(raw: bytes) -> dict[str, Any]:
    """Decode ``DynCurve.dynCurveData`` losslessly."""
    buf = bytes(raw)
    version, off = _read_version(buf, 0, "dynCurveData")
    _need(buf, off, 4, "dynCurveData.segmentCount")
    (count,) = struct.unpack_from(">i", buf, off)
    off += 4
    if count < 0 or count > _MAX_SEGMENTS:
        raise WhiteboxChartCodecError(f"dynCurveData segmentCount {count} out of range")
    _need(buf, off, count * 20 + 4, "dynCurveData.segments")
    segments: list[dict[str, Any]] = []
    for _ in range(count):
        fields = struct.unpack_from(">5i", buf, off)
        off += 20
        segments.append({"fields": [int(value) for value in fields]})
    (trailing_param,) = struct.unpack_from(">i", buf, off)
    off += 4
    if off != len(buf):
        raise WhiteboxChartCodecError(
            f"dynCurveData has {len(buf) - off} trailing byte(s): {buf[off:].hex()}"
        )
    return {
        "versionVariant": version,
        "segments": segments,
        "trailingParam": int(trailing_param),
    }


def encode_dyn_curve_data(doc: dict[str, Any]) -> bytes:
    """Encode a :func:`decode_dyn_curve_data` document byte-exactly."""
    if not isinstance(doc, dict):
        raise WhiteboxChartCodecError("dynCurveData document must be an object")
    if "versionVariant" not in doc:
        raise WhiteboxChartCodecError("dynCurveData.versionVariant is required")
    out = bytearray(_write_version(doc["versionVariant"], "dynCurveData"))
    segments = _check_sequence(doc.get("segments"), "dynCurveData.segments")
    if len(segments) > _MAX_SEGMENTS:
        raise WhiteboxChartCodecError(
            f"dynCurveData has {len(segments)} segments (max {_MAX_SEGMENTS})"
        )
    out += _pack(">i", "dynCurveData.segmentCount", len(segments))
    for index, segment in enumerate(segments):
        where = f"dynCurveData.segments[{index}]"
        if not isinstance(segment, dict):
            raise WhiteboxChartCodecError(f"{where} must be an object")
        fields = _check_sequence(segment.get("fields"), f"{where}.fields")
        if len(fields) != 5:
            raise WhiteboxChartCodecError(f"{where}.fields requires exactly 5 ints")
        out += _pack(
            ">5i",
            f"{where}.fields",
            *[_as_int(value, f"{where}.fields[{i}]") for i, value in enumerate(fields)],
        )
    out += _pack(
        ">i",
        "dynCurveData.trailingParam",
        _as_int(doc.get("trailingParam", 0), "dynCurveData.trailingParam"),
    )
    return bytes(out)


# ---------------------------------------------------------------------------
# 4. TagMonitorView.tagMonitorData (sub_10084E70 / sub_10085880)
# ---------------------------------------------------------------------------
def decode_tag_monitor_data(raw: bytes) -> dict[str, Any]:
    """Decode ``TagMonitorView.tagMonitorData`` losslessly."""
    buf = bytes(raw)
    version, off = _read_version(buf, 0, "tagMonitorData")
    _need(buf, off, 4, "tagMonitorData.itemCount")
    (count,) = struct.unpack_from(">i", buf, off)
    off += 4
    if count < 0 or count > _MAX_ITEMS:
        raise WhiteboxChartCodecError(f"tagMonitorData itemCount {count} out of range")
    items: list[dict[str, Any]] = []
    for index in range(count):
        where = f"tagMonitorData.items[{index}]"
        tag, off = _read_string(buf, off, f"{where}.tag")
        description, off = _read_string(buf, off, f"{where}.description")
        states: list[dict[str, Any]] = []
        for state_index in range(2):
            _need(buf, off, 1, f"{where}.states[{state_index}].flag")
            flag = buf[off]
            off += 1
            label, off = _read_string(buf, off, f"{where}.states[{state_index}].label")
            states.append({"flag": int(flag), "label": label})
        items.append({"tag": tag, "description": description, "states": states})
    if off != len(buf):
        raise WhiteboxChartCodecError(
            f"tagMonitorData has {len(buf) - off} trailing byte(s): {buf[off:].hex()}"
        )
    return {"versionVariant": version, "items": items}


def encode_tag_monitor_data(doc: dict[str, Any]) -> bytes:
    """Encode a :func:`decode_tag_monitor_data` document byte-exactly."""
    if not isinstance(doc, dict):
        raise WhiteboxChartCodecError("tagMonitorData document must be an object")
    if "versionVariant" not in doc:
        raise WhiteboxChartCodecError("tagMonitorData.versionVariant is required")
    out = bytearray(_write_version(doc["versionVariant"], "tagMonitorData"))
    items = _check_sequence(doc.get("items"), "tagMonitorData.items")
    if len(items) > _MAX_ITEMS:
        raise WhiteboxChartCodecError(
            f"tagMonitorData has {len(items)} items (max {_MAX_ITEMS})"
        )
    out += _pack(">i", "tagMonitorData.itemCount", len(items))
    for index, item in enumerate(items):
        where = f"tagMonitorData.items[{index}]"
        if not isinstance(item, dict):
            raise WhiteboxChartCodecError(f"{where} must be an object")
        out += _write_string(item.get("tag"), f"{where}.tag")
        out += _write_string(item.get("description"), f"{where}.description")
        states = _check_sequence(item.get("states"), f"{where}.states")
        if len(states) != 2:
            raise WhiteboxChartCodecError(f"{where}.states requires exactly 2 state pairs")
        for state_index, state in enumerate(states):
            if not isinstance(state, dict):
                raise WhiteboxChartCodecError(f"{where}.states[{state_index}] must be an object")
            flag = _as_int(state.get("flag"), f"{where}.states[{state_index}].flag")
            if not 0 <= flag <= 0xFF:
                raise WhiteboxChartCodecError(
                    f"{where}.states[{state_index}].flag out of range: {flag}"
                )
            out.append(flag)
            out += _write_string(
                state.get("label"), f"{where}.states[{state_index}].label"
            )
    return bytes(out)


# ---------------------------------------------------------------------------
# 5. QList<int> (OperationRecordView.columnWidths, sub_1007F620 / sub_1000A940)
# ---------------------------------------------------------------------------
def decode_int_list(raw: bytes) -> list[int]:
    """Decode a Qt4 ``QDataStream`` ``QList<int>`` (``quint32`` count + int32s)."""
    buf = bytes(raw)
    _need(buf, 0, 4, "QList<int>.count")
    (count,) = struct.unpack_from(">I", buf, 0)
    if count > _MAX_INT_LIST or 4 + 4 * count != len(buf):
        raise WhiteboxChartCodecError(
            f"QList<int> count={count} does not match byte length {len(buf)}"
        )
    return [int(value) for value in struct.unpack_from(f">{count}i", buf, 4)]


def encode_int_list(values: Sequence[int]) -> bytes:
    """Encode an int sequence as Qt4 ``QDataStream`` ``QList<int>``."""
    items = _check_sequence(values, "QList<int> values")
    if len(items) > _MAX_INT_LIST:
        raise WhiteboxChartCodecError(
            f"QList<int> has {len(items)} values (max {_MAX_INT_LIST})"
        )
    ints = [_as_int(value, f"QList<int>[{index}]") for index, value in enumerate(items)]
    if any(not -(2**31) <= value <= 2**31 - 1 for value in ints):
        raise WhiteboxChartCodecError("QList<int> values must fit qint32")
    return _pack(">I", "QList<int>.count", len(ints)) + _pack(
        f">{len(ints)}i", "QList<int> values", *ints
    )


__all__ = [
    "WhiteboxChartCodecError",
    "build_xy_channel_data",
    "decode_dyn_curve_data",
    "decode_int_list",
    "decode_pie_data",
    "decode_tag_monitor_data",
    "decode_xy_channel_data",
    "encode_dyn_curve_data",
    "encode_int_list",
    "encode_pie_data",
    "encode_tag_monitor_data",
    "encode_xy_channel_data",
]