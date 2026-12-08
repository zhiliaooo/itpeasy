"""White-box binary codecs for multi-state ITP widgets (``statusData`` / ``stateColors``).

Everything here is plain Python 3.11 standard library.  The layouts were
verified byte-for-byte against the captured vendor payloads shipped with the
``V1R7C03SPC2`` profile:

* ``statusData`` (``BitIndicator`` / ``WordIndicator`` / ``BitButton`` /
  ``WordButton``): a Qt4 big-endian ``QVariant`` version header followed by a
  state count and per-state records::

      QVariant version (type 2/4/5 + flag byte + payload)
      quint32 stateCount
      state[stateCount]:
          QString lowValue
          QString highValue
          QString graphicName
          QString text
          quint32 fontCount
          font[fontCount]: QString lang, QString family, 28-byte QFont tail
          quint16 alignment
          QColor foregroundColor   (11 bytes)
          QColor backgroundColor   (11 bytes)
          quint16 mode
          qint32 flashIntervalMs   (version >= STATUS_VER_WITH_FLASH only)

  The baseline catalog payloads (``bit_indicator`` 131 B, ``word_indicator``
  69 B, ``bit_button`` 131 B, ``word_button`` 231 B) all use version
  ``0x10070030205`` and carry exactly **one 4-byte flash interval** per state;
  they round-trip byte-for-byte through :func:`decode_status_data` /
  :func:`encode_status_data`.

* ``RectItem`` state colours: the ``ShapeItemAnimation`` section carries one
  anonymous ``QByteArray`` row list (``appData``), each row being::

      qint32 min, qint32 max, QColor fill, QColor border, quint8 flag  (31 B)

  paired with ``appEnabled=true``, ``appTagId=<tag>`` and ``appTagType=0``
  (Integer Range mode, per the vendor examples ``Animate 椭圆_1/椭圆_2``).

**Why a separate module?** :mod:`itpeasy.qt.datastream` models the flattened
``statusData`` shape the clipboard compiler already used (no font map entries,
fixed six-byte mid/tail chunks).  The white-box implementation below keeps the
full structure -- every unknown field and the default i18n font table -- so a
template payload can be re-emitted untouched apart from the requested states.
"""

from __future__ import annotations

from copy import deepcopy
import struct
from typing import Any

#: Version flag at 2**40 marking "flash interval present".  The baseline
#: version ``0x10070030205`` is above it and every captured state ends with one
#: 4-byte interval (1000 ms in the catalog templates).
STATUS_VER_WITH_FLASH = 0x10000000000

#: Version written when no template payload is supplied.  Matches every
#: captured ``V1R7C03SPC2`` ``statusData`` payload.
DEFAULT_STATUS_VERSION = 0x10070030205

#: QVariant type ids used by the statusData version header.
_STATUS_VERSION_TYPES = frozenset({2, 4, 5})

#: Upper bound guarding the two counted arrays against malformed blobs.
_MAX_STATES = 1024
_MAX_FONTS = 32


class WhiteboxCodecError(ValueError):
    """Raised when a white-box stream violates its recovered layout."""


def _need(buf: bytes, off: int, size: int, what: str) -> None:
    if off + size > len(buf):
        raise WhiteboxCodecError(
            f"{what} truncated at offset {off} (need {size} bytes, total {len(buf)})"
        )


# ---------------------------------------------------------------------------
# Qt4 QColor (11 bytes, big-endian QDataStream)
# ---------------------------------------------------------------------------
def decode_qcolor_qt4(buf: bytes, off: int = 0) -> tuple[dict[str, Any], int]:
    """Decode an 11-byte Qt4 ``QColor`` at ``buf[off:off + 11]``.

    Returns ``(color_dict, new_offset)``.  ``r``/``g``/``b``/``alpha`` are the
    raw 16-bit channel words (``0xRRRR`` style), so re-encoding the dict is
    byte-exact even for non-``cspec=1`` colours.
    """
    _need(buf, off, 11, "QColor")
    cspec = buf[off]
    alpha, r, g, b, pad = struct.unpack_from(">HHHHH", buf, off + 1)
    hex_rgb = None
    if cspec == 1:
        hex_rgb = f"#{r >> 8:02x}{g >> 8:02x}{b >> 8:02x}"
    color = {
        "cspec": cspec,
        "alpha": alpha,
        "r": r,
        "g": g,
        "b": b,
        "pad": pad,
        "hex": hex_rgb,
    }
    return color, off + 11


def _hex_channel(hex_color: str) -> tuple[int, int, int, int]:
    text = hex_color.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    try:
        if len(text) == 6:
            return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), 255
        if len(text) == 8:
            return (
                int(text[0:2], 16),
                int(text[2:4], 16),
                int(text[4:6], 16),
                int(text[6:8], 16),
            )
    except ValueError as exc:
        raise WhiteboxCodecError(f"invalid hex color {hex_color!r}") from exc
    raise WhiteboxCodecError(f"invalid hex color {hex_color!r} (expected #RRGGBB or #RRGGBBAA)")


def _channel16(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WhiteboxCodecError(f"QColor {field} must be numeric, got {value!r}")
    raw = int(value)
    if raw < 0 or raw > 0xFFFF:
        raise WhiteboxCodecError(f"QColor {field} out of range: {raw}")
    return raw


def _byte(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WhiteboxCodecError(f"QColor {field} must be numeric, got {value!r}")
    raw = int(value)
    if raw < 0 or raw > 0xFF:
        raise WhiteboxCodecError(f"QColor {field} out of range: {raw}")
    return raw


def encode_qcolor_qt4(color: str | dict[str, Any]) -> bytes:
    """Encode ``#RRGGBB`` / ``#RRGGBBAA`` or a decoded color dict into 11 bytes."""
    if isinstance(color, str):
        r8, g8, b8, a8 = _hex_channel(color)
        return struct.pack(
            ">BHHHHH", 1, a8 * 0x0101, r8 * 0x0101, g8 * 0x0101, b8 * 0x0101, 0
        )
    if not isinstance(color, dict):
        raise WhiteboxCodecError(f"QColor needs a hex string or dict, got {type(color).__name__}")
    if "cspec" in color:
        return struct.pack(
            ">BHHHHH",
            _byte(color.get("cspec", 1), "cspec"),
            _channel16(color.get("alpha", 0xFFFF), "alpha"),
            _channel16(color["r"], "r"),
            _channel16(color["g"], "g"),
            _channel16(color["b"], "b"),
            _byte(color.get("pad", 0), "pad"),
        )
    if color.get("hex"):
        return encode_qcolor_qt4(str(color["hex"]))
    if "red" in color:
        alpha = int(color.get("alpha", 255))
        alpha16 = alpha * 0x0101 if alpha <= 0xFF else alpha
        return struct.pack(
            ">BHHHHH",
            1,
            alpha16,
            _channel16(color["red"], "red"),
            _channel16(color["green"], "green"),
            _channel16(color["blue"], "blue"),
            0,
        )
    raise WhiteboxCodecError("QColor dict needs 'cspec'/'hex' or 'red'/'green'/'blue'")


def _qcolor_dict(hex_color: str | dict[str, Any]) -> dict[str, Any]:
    decoded, _ = decode_qcolor_qt4(encode_qcolor_qt4(hex_color))
    return decoded


# ---------------------------------------------------------------------------
# Qt QString / QVariant helpers (self-contained, no itpproj dependency)
# ---------------------------------------------------------------------------
def _read_qstring(buf: bytes, off: int) -> tuple[str | None, int]:
    _need(buf, off, 4, "QString.length")
    (length,) = struct.unpack_from(">I", buf, off)
    off += 4
    if length == 0xFFFFFFFF:
        return None, off
    _need(buf, off, length, "QString.payload")
    return buf[off : off + length].decode("utf-16-be", errors="replace"), off + length


def _write_qstring(text: str | None) -> bytes:
    if text is None:
        return struct.pack(">I", 0xFFFFFFFF)
    encoded = str(text).encode("utf-16-be")
    return struct.pack(">I", len(encoded)) + encoded


def _read_version_variant(buf: bytes, off: int = 0) -> tuple[dict[str, Any], int]:
    _need(buf, off, 5, "statusData.version")
    vtype, flag = struct.unpack_from(">IB", buf, off)
    off += 5
    if vtype == 2:
        _need(buf, off, 4, "statusData.version.payload")
        (value,) = struct.unpack_from(">i", buf, off)
        off += 4
    elif vtype == 4:
        _need(buf, off, 8, "statusData.version.payload")
        (value,) = struct.unpack_from(">q", buf, off)
        off += 8
    elif vtype == 5:
        _need(buf, off, 8, "statusData.version.payload")
        (value,) = struct.unpack_from(">Q", buf, off)
        off += 8
    else:
        raise WhiteboxCodecError(
            f"unsupported statusData version QVariant type {vtype} (expected 2/4/5)"
        )
    return {"type": vtype, "value": int(value), "flag": int(flag)}, off


def _write_version_variant(version: dict[str, Any]) -> bytes:
    vtype = int(version.get("type", 5))
    if vtype not in _STATUS_VERSION_TYPES:
        raise WhiteboxCodecError(f"unsupported version QVariant type {vtype}")
    flag = int(version.get("flag", 0))
    if not 0 <= flag <= 0xFF:
        raise WhiteboxCodecError(f"Qvariant flag out of range: {flag}")
    value = int(version["value"])
    out = bytearray(struct.pack(">IB", vtype, flag))
    if vtype == 2:
        out += struct.pack(">i", value)
    elif vtype == 4:
        out += struct.pack(">q", value)
    else:
        out += struct.pack(">Q", value)
    return bytes(out)


# ---------------------------------------------------------------------------
# statusData
# ---------------------------------------------------------------------------
def _read_font_map(buf: bytes, off: int) -> tuple[list[dict[str, Any]], int]:
    """Read the ``i18nFontMap`` (count + ``(QString lang, QString family, QFont)``)."""
    _need(buf, off, 4, "statusData.fontMap.count")
    (count,) = struct.unpack_from(">I", buf, off)
    off += 4
    if count > _MAX_FONTS:
        raise WhiteboxCodecError(f"statusData fontMap count {count} out of bounds")
    fonts: list[dict[str, Any]] = []
    for _ in range(count):
        lang, off = _read_qstring(buf, off)
        family, off = _read_qstring(buf, off)
        _need(buf, off, 28, "statusData.fontMap.QFont")
        tail = bytes(buf[off : off + 28])
        off += 28
        fonts.append(
            {
                "lang": lang,
                "family": family,
                "pointSize": struct.unpack_from(">d", tail, 0)[0],
                "pixelSize": struct.unpack_from(">i", tail, 8)[0],
                "tailHex": tail.hex(),
            }
        )
    return fonts, off


def _write_font_map(fonts: list[dict[str, Any]]) -> bytes:
    out = bytearray(struct.pack(">I", len(fonts)))
    for font in fonts:
        out += _write_qstring(font.get("lang"))
        out += _write_qstring(font.get("family"))
        try:
            tail = bytes.fromhex(str(font["tailHex"]))
        except (KeyError, ValueError) as exc:
            raise WhiteboxCodecError(f"statusData font tailHex invalid: {exc}") from exc
        if len(tail) != 28:
            raise WhiteboxCodecError("statusData QFont tailHex must be 28 bytes")
        out += tail
    return bytes(out)


def decode_status_data(raw: bytes) -> dict[str, Any]:
    """Decode a ``statusData`` ``QByteArray`` losslessly.

    Returns a document with the version QVariant, the flash flag, the detected
    per-state tail width and one dict per state (unknown/raw fields preserved
    through ``tailHex``/``mode``).

    The baseline ``V1R7C03SPC2`` catalog payloads carry a single 4-byte
    ``flashIntervalMs`` tail.  A second layout (flash interval + one extra
    int, 8 bytes) is documented by the reference reverse-engineering notes for
    other builds; the decoder tries the verified 4-byte layout first and falls
    back to the 8-byte one only when the stream cannot otherwise be consumed
    exactly, storing the detected width in ``stateTailBytes`` so re-encoding
    stays byte-exact.
    """
    buf = bytes(raw)
    version, off = _read_version_variant(buf, 0)
    has_flash = int(version["value"]) >= STATUS_VER_WITH_FLASH
    tail_sizes = (0,) if not has_flash else (4, 8)
    errors: list[WhiteboxCodecError] = []
    for tail_size in tail_sizes:
        try:
            return _decode_status_states(buf, version, off, tail_size)
        except WhiteboxCodecError as exc:
            errors.append(exc)
    raise errors[0]


def _decode_status_states(
    buf: bytes,
    version: dict[str, Any],
    off: int,
    tail_size: int,
) -> dict[str, Any]:
    _need(buf, off, 4, "statusData.stateCount")
    (count,) = struct.unpack_from(">i", buf, off)
    off += 4
    if count < 0 or count > _MAX_STATES:
        raise WhiteboxCodecError(f"statusData stateCount {count} out of range")
    states: list[dict[str, Any]] = []
    for _ in range(count):
        low, off = _read_qstring(buf, off)
        high, off = _read_qstring(buf, off)
        graphic, off = _read_qstring(buf, off)
        text, off = _read_qstring(buf, off)
        fonts, off = _read_font_map(buf, off)
        _need(buf, off, 2, "statusData.alignment")
        (alignment,) = struct.unpack_from(">H", buf, off)
        off += 2
        fg, off = decode_qcolor_qt4(buf, off)
        bg, off = decode_qcolor_qt4(buf, off)
        _need(buf, off, 2, "statusData.mode")
        (mode,) = struct.unpack_from(">H", buf, off)
        off += 2
        flash = None
        extra_tag = None
        if tail_size >= 4:
            _need(buf, off, 4, "statusData.flashIntervalMs")
            (flash,) = struct.unpack_from(">i", buf, off)
            off += 4
        if tail_size >= 8:
            _need(buf, off, 4, "statusData.extraTagOrFlag")
            (extra_tag,) = struct.unpack_from(">i", buf, off)
            off += 4
        states.append(
            {
                "lowValue": low,
                "highValue": high,
                "graphicName": graphic,
                "text": text,
                "fonts": fonts,
                "alignment": alignment,
                "foregroundColor": fg,
                "backgroundColor": bg,
                "mode": mode,
                "flashIntervalMs": flash,
                "extraTagOrFlag": extra_tag,
            }
        )
    if off != len(buf):
        raise WhiteboxCodecError(
            f"statusData has {len(buf) - off} trailing byte(s) for a "
            f"{tail_size}-byte state tail: {buf[off:].hex()}"
        )
    return {
        "versionVariant": version,
        "hasFlash": tail_size >= 4,
        "stateTailBytes": tail_size,
        "states": states,
    }


def encode_status_data(doc: dict[str, Any]) -> bytes:
    """Encode a document returned by :func:`decode_status_data` byte-exactly."""
    version = doc["versionVariant"]
    states = doc.get("states") or []
    if not isinstance(states, list) or len(states) > _MAX_STATES:
        raise WhiteboxCodecError("statusData states must be a bounded list")
    if "stateTailBytes" in doc:
        tail_size = int(doc["stateTailBytes"])
    else:
        tail_size = 4 if int(version["value"]) >= STATUS_VER_WITH_FLASH else 0
    if tail_size not in (0, 4, 8):
        raise WhiteboxCodecError(f"unsupported statusData state tail {tail_size}")
    out = bytearray(_write_version_variant(version))
    out += struct.pack(">i", len(states))
    for state in states:
        out += _write_qstring(state.get("lowValue"))
        out += _write_qstring(state.get("highValue"))
        out += _write_qstring(state.get("graphicName"))
        out += _write_qstring(state.get("text"))
        out += _write_font_map(state.get("fonts") or [])
        out += struct.pack(">H", int(state.get("alignment", 4)) & 0xFFFF)
        out += encode_qcolor_qt4(state["foregroundColor"])
        out += encode_qcolor_qt4(state["backgroundColor"])
        out += struct.pack(">H", int(state.get("mode", 0)) & 0xFFFF)
        if tail_size >= 4:
            flash = state.get("flashIntervalMs")
            out += struct.pack(">i", 1000 if flash is None else int(flash))
        if tail_size >= 8:
            extra = state.get("extraTagOrFlag")
            out += struct.pack(">i", -1 if extra is None else int(extra))
    return bytes(out)


def _as_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise WhiteboxCodecError(f"state {field} must be an integer, got a bool")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            try:
                return int(text, 0)
            except ValueError as exc:
                raise WhiteboxCodecError(
                    f"state {field} is not an integer: {value!r}"
                ) from exc
    raise WhiteboxCodecError(f"state {field} must be an integer, got {value!r}")


def _first_present(source: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        if key in source:
            return key
    return None


def _default_state() -> dict[str, Any]:
    """Vendor default for a synthetic one-state document (no template)."""
    return {
        "lowValue": None,
        "highValue": None,
        "graphicName": None,
        "text": None,
        "fonts": [],
        "alignment": 4,  # Qt::AlignHCenter
        "foregroundColor": _qcolor_dict("#000000"),
        "backgroundColor": _qcolor_dict("#ECE9D8"),
        "mode": 0,
        "flashIntervalMs": 1000,
        "extraTagOrFlag": None,
    }


def _apply_state(base: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Clone ``base`` and apply the high-level state keys present in ``state``."""
    record = deepcopy(base)
    low_key = _first_present(state, ("lowValue", "low", "min"))
    high_key = _first_present(state, ("highValue", "high", "max"))
    value_key = _first_present(state, ("value",))
    if low_key is not None:
        record["lowValue"] = str(_as_int(state[low_key], low_key))
    elif value_key is not None:
        record["lowValue"] = str(_as_int(state[value_key], value_key))
    if high_key is not None:
        record["highValue"] = str(_as_int(state[high_key], high_key))
    elif value_key is not None:
        # A single value row means "exactly this value"; the vendor templates
        # store the upper bound as a null QString.
        record["highValue"] = None

    text_key = _first_present(state, ("text",))
    if text_key is not None:
        record["text"] = None if state[text_key] is None else str(state[text_key])

    graphic_key = _first_present(state, ("graphicName", "graphic_name", "graphic", "image"))
    if graphic_key is not None:
        value = state[graphic_key]
        record["graphicName"] = None if value is None else str(value)

    fg_key = _first_present(
        state,
        ("foregroundColor", "foreground_color", "textColor", "text_color", "color"),
    )
    if fg_key is not None:
        record["foregroundColor"] = _qcolor_dict(state[fg_key])
    bg_key = _first_present(
        state,
        (
            "backgroundColor",
            "background_color",
            "bgColor",
            "bg_color",
            "fillColor",
            "fill_color",
        ),
    )
    if bg_key is not None:
        record["backgroundColor"] = _qcolor_dict(state[bg_key])

    flash_key = _first_present(
        state, ("flashIntervalMs", "flash_interval_ms", "flash_ms", "blink_ms", "blinkMs")
    )
    if flash_key is not None:
        record["flashIntervalMs"] = _as_int(state[flash_key], flash_key)

    alignment_key = _first_present(state, ("alignment",))
    if alignment_key is not None:
        record["alignment"] = _as_int(state[alignment_key], alignment_key) & 0xFFFF

    mode_key = _first_present(state, ("mode",))
    if mode_key is not None:
        record["mode"] = _as_int(state[mode_key], mode_key) & 0xFFFF
    return record


def build_status_data_from_states(
    states: list[dict[str, Any]],
    *,
    template_raw: bytes | None = None,
) -> bytes:
    """Build a native ``statusData`` blob from high-level state dicts.

    With ``template_raw`` the vendor template is the skeleton: every state is a
    deep copy of its first record (fonts, alignment, mode, unknown fields), then
    ``value``/``text``/``bg_color``/``color`` are updated in place.  Without a
    template a synthetic one-state baseline matching the captured catalog
    payloads is used.
    """
    if not isinstance(states, list) or not states:
        raise WhiteboxCodecError("states must be a non-empty list of objects")
    for index, state in enumerate(states):
        if not isinstance(state, dict):
            raise WhiteboxCodecError(f"states[{index}] must be an object")
    if template_raw is not None:
        doc = decode_status_data(template_raw)
        base = doc["states"][0] if doc["states"] else _default_state()
        version = doc["versionVariant"]
        tail_size = int(doc.get("stateTailBytes", 0))
    else:
        base = _default_state()
        version = {"type": 5, "value": DEFAULT_STATUS_VERSION, "flag": 0}
        tail_size = 4 if int(version["value"]) >= STATUS_VER_WITH_FLASH else 0
    built = [_apply_state(base, state) for state in states]
    return encode_status_data(
        {
            "versionVariant": version,
            "hasFlash": tail_size >= 4,
            "stateTailBytes": tail_size,
            "states": built,
        }
    )


# ---------------------------------------------------------------------------
# RectItem ShapeItemAnimation state colours (`stateColors`)
# ---------------------------------------------------------------------------
def encode_rect_state_colors(states: list[dict[str, Any]]) -> bytes:
    """Encode range rows for ``RectItem``'s ``ShapeItemAnimation.appData``.

    Each row is ``(qint32 min, qint32 max, QColor fill, QColor border, quint8
    flag)`` = 31 bytes, concatenated without a count prefix (vendor evidence:
    ``examples/Animate 椭圆_2`` and the recovered ``generate.py`` writer).
    """
    if not isinstance(states, list) or not states:
        raise WhiteboxCodecError("state_colors must be a non-empty list of objects")
    out = bytearray()
    for index, state in enumerate(states):
        if not isinstance(state, dict):
            raise WhiteboxCodecError(f"state_colors[{index}] must be an object")
        low_key = _first_present(state, ("min", "low", "value"))
        high_key = _first_present(state, ("max", "high"))
        if low_key is None:
            raise WhiteboxCodecError(f"state_colors[{index}] needs min/low/value")
        low = _as_int(state[low_key], low_key)
        high = _as_int(state[high_key], high_key) if high_key else low
        if high < low:
            raise WhiteboxCodecError(
                f"state_colors[{index}] has max {high} < min {low}"
            )
        fill_key = _first_present(state, ("fill_color", "fillColor"))
        border_key = _first_present(state, ("border_color", "borderColor"))
        fill = state.get(fill_key) if fill_key else "#000000"
        border = state.get(border_key) if border_key else "#000000"
        flag = _as_int(state.get("flag", 0), "flag")
        if not 0 <= flag <= 0xFF:
            raise WhiteboxCodecError(f"state_colors[{index}].flag out of range: {flag}")
        out += struct.pack(">ii", low, high)
        out += encode_qcolor_qt4(fill)
        out += encode_qcolor_qt4(border)
        out.append(flag)
    return bytes(out)


def decode_rect_state_colors(raw: bytes) -> list[dict[str, Any]]:
    """Decode a ``stateColors`` ``appData`` blob back into high-level rows."""
    buf = bytes(raw)
    if len(buf) % 31 != 0:
        raise WhiteboxCodecError(
            f"stateColors payload is {len(buf)} bytes; expected a multiple of 31"
        )
    rows: list[dict[str, Any]] = []
    off = 0
    while off < len(buf):
        low, high = struct.unpack_from(">ii", buf, off)
        off += 8
        fill, off = decode_qcolor_qt4(buf, off)
        border, off = decode_qcolor_qt4(buf, off)
        flag = buf[off]
        off += 1
        rows.append(
            {
                "min": low,
                "max": high,
                "fillColor": fill,
                "borderColor": border,
                "flag": flag,
            }
        )
    return rows


__all__ = [
    "DEFAULT_STATUS_VERSION",
    "STATUS_VER_WITH_FLASH",
    "WhiteboxCodecError",
    "build_status_data_from_states",
    "decode_qcolor_qt4",
    "decode_rect_state_colors",
    "decode_status_data",
    "encode_qcolor_qt4",
    "encode_rect_state_colors",
    "encode_status_data",
]