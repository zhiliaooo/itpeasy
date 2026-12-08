"""Big-endian Qt QDataStream encoder/decoder (zero external dependencies)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import struct
from typing import Any

from .metatypes import get_metatype_name


@dataclass(slots=True)
class QColorValue:
    """Lossless representation of Qt QColor serialized via QDataStream (11 bytes)."""

    spec: int
    alpha: int
    red: int
    green: int
    blue: int
    pad: int = 0

    def to_hex_rgba(self) -> str:
        r = self.red >> 8
        g = self.green >> 8
        b = self.blue >> 8
        a = self.alpha >> 8
        if a == 255:
            return f"#{r:02X}{g:02X}{b:02X}"
        return f"#{r:02X}{g:02X}{b:02X}{a:02X}"

    @classmethod
    def from_hex(cls, hex_color: str) -> "QColorValue":
        h = hex_color.strip().lstrip("#")
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        if len(h) == 6:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            a = 255
        elif len(h) == 8:
            r, g, b, a = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16)
        else:
            raise ValueError(f"Invalid hex color: {hex_color!r}")
        return cls(
            spec=1,
            alpha=a * 257,
            red=r * 257,
            green=g * 257,
            blue=b * 257,
            pad=0,
        )


@dataclass(slots=True)
class QBitArrayValue:
    """Lossless representation of Qt QBitArray."""

    num_bits: int
    raw_bytes: bytes


@dataclass(slots=True)
class QFontValue:
    """Lossless representation of Qt 5 QFont serialized via QDataStream (QString family + 28B)."""

    family: str | None
    raw_tail: bytes  # 28 bytes (pointSizeF, pixelSize, style/weight/stretch/spacing)

    @classmethod
    def make(
        cls,
        *,
        family: str = "Droid Sans Fallback",
        pixel_size: int = 14,
        bold: bool = False,
    ) -> "QFontValue":
        weight = 75 if bold else 50
        tail = struct.pack(
            ">diBHBBHBii",
            -1.0,           # pointSizeF (-1 => use pixelSize)
            int(pixel_size),
            5,              # styleHint (AnyStyle)
            0x0100,         # styleStrategy
            weight,         # weight (50=Normal, 75=Bold)
            0x10,           # style/flags bits
            100,            # stretch (100%)
            0x01,           # extended bits
            0,              # letterSpacing
            0,              # wordSpacing
        )
        return cls(family=family, raw_tail=tail)


@dataclass(slots=True)
class QBrushValue:
    """Lossless representation of solid Qt QBrush (style + QColor + QTransform)."""

    style: int
    color: QColorValue
    transform: tuple[float, ...] = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


# Qt::BrushStyle values with a plain (style + QColor + QTransform) payload.
# TexturePattern (24) and the gradient styles carry extra payload that is not
# modelled yet; they are rejected explicitly instead of being misparsed.
_SIMPLE_BRUSH_STYLES: frozenset[int] = frozenset(range(0, 15))

PEN_STYLES: tuple[str, ...] = (
    "NoPen",
    "SolidLine",
    "DashLine",
    "DotLine",
    "DashDotLine",
    "DashDotDotLine",
    "CustomDashLine",
)
PEN_CAP_STYLES: tuple[str, ...] = ("FlatCap", "SquareCap", "RoundCap")
PEN_JOIN_STYLES: tuple[str, ...] = ("MiterJoin", "BevelJoin", "RoundJoin")


@dataclass(slots=True)
class QPenValue:
    """Lossless representation of Qt QPen (QDataStream::Qt_4_3+ layout).

    Field order matches `operator<<(QDataStream &, const QPen &)` in Qt 4.8
    (src/gui/painting/qpen.cpp): quint16 style flags, bool cosmetic,
    double widthF, QBrush, double miterLimit, QVector<qreal> dashPattern,
    double dashOffset. The style flags pack pen style (bits 0..3), cap style
    (bits 4..5) and join style (bits 6..8).
    """

    style_flags: int
    cosmetic: bool
    width: float
    brush: QBrushValue
    miter_limit: float = 2.0
    dash_pattern: tuple[float, ...] = ()
    dash_offset: float = 0.0

    @property
    def style(self) -> int:
        return self.style_flags & 0x0F

    @property
    def cap_style(self) -> int:
        return (self.style_flags >> 4) & 0x03

    @property
    def join_style(self) -> int:
        return (self.style_flags >> 6) & 0x07

    @property
    def style_name(self) -> str:
        return PEN_STYLES[self.style] if self.style < len(PEN_STYLES) else f"Unknown({self.style})"

    @property
    def cap_style_name(self) -> str:
        return PEN_CAP_STYLES[self.cap_style]

    @property
    def join_style_name(self) -> str:
        return PEN_JOIN_STYLES[self.join_style]

    @classmethod
    def make(
        cls,
        *,
        color: str = "#000000",
        width: float = 1.0,
        style: int = 1,
        cap_style: int = 1,
        join_style: int = 1,
        miter_limit: float = 2.0,
    ) -> "QPenValue":
        """Build a pen matching the values InoTouchPad writes by default."""
        flags = (int(style) & 0x0F) | ((int(cap_style) & 0x03) << 4) | ((int(join_style) & 0x07) << 6)
        return cls(
            style_flags=flags,
            cosmetic=False,
            width=float(width),
            brush=QBrushValue(style=1, color=QColorValue.from_hex(color)),
            miter_limit=float(miter_limit),
        )


def read_qbrush(buf: bytes, pos: int) -> tuple[QBrushValue, int]:
    """Read a QBrush as written by Qt (QDataStream::Qt_4_3 and newer)."""
    start = pos
    style = buf[pos]
    pos += 1
    spec, alpha, red, green, blue, pad = struct.unpack_from(">B5H", buf, pos)
    color = QColorValue(spec=spec, alpha=alpha, red=red, green=green, blue=blue, pad=pad)
    pos += 11
    if style not in _SIMPLE_BRUSH_STYLES:
        raise ValueError(
            f"Unsupported QBrush style={style} (texture/gradient payload) at offset 0x{start:X}"
        )
    transform = struct.unpack_from(">9d", buf, pos)
    pos += 72
    return QBrushValue(style=style, color=color, transform=transform), pos


def write_qbrush(brush: QBrushValue) -> bytes:
    style = int(brush.style)
    if style not in _SIMPLE_BRUSH_STYLES:
        raise ValueError(f"Unsupported QBrush style={style} for encoding (texture/gradient payload)")
    c = brush.color
    return (
        struct.pack("B", style)
        + struct.pack(">B5H", c.spec, c.alpha, c.red, c.green, c.blue, c.pad)
        + struct.pack(">9d", *brush.transform)
    )


def read_qpen(buf: bytes, pos: int) -> tuple[QPenValue, int]:
    """Read a QPen written with QDataStream::Qt_4_3 or newer (verified on ITP 4.8.6)."""
    start = pos
    (style_flags,) = struct.unpack_from(">H", buf, pos)
    pos += 2
    cosmetic = bool(buf[pos])
    pos += 1
    (width,) = struct.unpack_from(">d", buf, pos)
    pos += 8
    brush, pos = read_qbrush(buf, pos)
    (miter_limit,) = struct.unpack_from(">d", buf, pos)
    pos += 8
    (dash_count,) = struct.unpack_from(">I", buf, pos)
    pos += 4
    if dash_count > max(0, (len(buf) - pos) // 8):
        raise ValueError(
            f"QPen dash pattern count {dash_count} exceeds buffer at offset 0x{start:X}"
        )
    dash_pattern = (
        tuple(struct.unpack_from(f">{dash_count}d", buf, pos)) if dash_count else ()
    )
    pos += 8 * dash_count
    (dash_offset,) = struct.unpack_from(">d", buf, pos)
    pos += 8
    pen = QPenValue(
        style_flags=style_flags,
        cosmetic=cosmetic,
        width=width,
        brush=brush,
        miter_limit=miter_limit,
        dash_pattern=tuple(float(v) for v in dash_pattern),
        dash_offset=dash_offset,
    )
    return pen, pos


def write_qpen(pen: QPenValue) -> bytes:
    """Write a QPen in the QDataStream::Qt_4_3+ layout used by InoTouchPad."""
    return (
        struct.pack(">H", int(pen.style_flags) & 0xFFFF)
        + struct.pack("B", 1 if pen.cosmetic else 0)
        + struct.pack(">d", float(pen.width))
        + write_qbrush(pen.brush)
        + struct.pack(">d", float(pen.miter_limit))
        + struct.pack(">I", len(pen.dash_pattern))
        + b"".join(struct.pack(">d", float(v)) for v in pen.dash_pattern)
        + struct.pack(">d", float(pen.dash_offset))
    )


# Qt 4.8 QPalette::ColorRole declaration order (src/gui/kernel/qpalette.h):
# WindowText, Button, Light, Midlight, Dark, Mid, Text, BrightText, ButtonText,
# Base, Window, Shadow, Highlight, HighlightedText, Link, LinkVisited,
# AlternateBase, NoRole, ToolTipBase, ToolTipText; NColorRoles = ToolTipText+1.
PALETTE_GROUPS: tuple[str, ...] = ("Active", "Disabled", "Inactive")
PALETTE_ROLES: tuple[str, ...] = (
    "WindowText",
    "Button",
    "Light",
    "Midlight",
    "Dark",
    "Mid",
    "Text",
    "BrightText",
    "ButtonText",
    "Base",
    "Window",
    "Shadow",
    "Highlight",
    "HighlightedText",
    "Link",
    "LinkVisited",
    "AlternateBase",
    "NoRole",
    "ToolTipBase",
    "ToolTipText",
)


@dataclass(slots=True)
class QPaletteValue:
    """Lossless QPalette: 3 color groups x 19 color roles of QBrush (Qt_4_3+)."""

    groups: tuple[tuple[QBrushValue, ...], ...]

    def brush(self, group: str | int, role: str | int) -> QBrushValue:
        gi = PALETTE_GROUPS.index(group) if isinstance(group, str) else int(group)
        ri = PALETTE_ROLES.index(role) if isinstance(role, str) else int(role)
        return self.groups[gi][ri]

    def __repr__(self) -> str:  # keep inspect output readable (57 brushes)
        return f"QPaletteValue({len(self.groups)} groups x {len(self.groups[0])} roles)"


def read_qpalette(buf: bytes, pos: int) -> tuple[QPaletteValue, int]:
    groups = []
    for _ in PALETTE_GROUPS:
        roles = []
        for _ in PALETTE_ROLES:
            brush, pos = read_qbrush(buf, pos)
            roles.append(brush)
        groups.append(tuple(roles))
    return QPaletteValue(groups=tuple(groups)), pos


def write_qpalette(palette: QPaletteValue) -> bytes:
    if len(palette.groups) != len(PALETTE_GROUPS):
        raise ValueError(f"QPalette needs {len(PALETTE_GROUPS)} color groups")
    out = bytearray()
    for roles in palette.groups:
        if len(roles) != len(PALETTE_ROLES):
            raise ValueError(f"QPalette needs {len(PALETTE_ROLES)} color roles per group")
        for brush in roles:
            out += write_qbrush(brush)
    return bytes(out)


@dataclass(slots=True)
class QVariantValue:
    qtype: int
    is_null: int
    value: Any


@dataclass(slots=True)
class WidgetProperty:
    key: str
    qtype: int
    is_null: int
    value: Any

    def type_name(self, qt_major: int = 5) -> str:
        return get_metatype_name(self.qtype, qt_major)


def read_qstring(buf: bytes, pos: int) -> tuple[str | None, int]:
    (byte_len,) = struct.unpack_from(">I", buf, pos)
    pos += 4
    if byte_len == 0xFFFFFFFF:
        return None, pos
    end = pos + byte_len
    if end > len(buf):
        raise ValueError(f"QString length {byte_len} exceeds buffer at offset 0x{pos:X}")
    return buf[pos:end].decode("utf-16-be"), end


def write_qstring(val: str | None) -> bytes:
    if val is None:
        return struct.pack(">I", 0xFFFFFFFF)
    encoded = val.encode("utf-16-be")
    return struct.pack(">I", len(encoded)) + encoded


def read_qbytearray(buf: bytes, pos: int) -> tuple[bytes | None, int]:
    (byte_len,) = struct.unpack_from(">I", buf, pos)
    pos += 4
    if byte_len == 0xFFFFFFFF:
        return None, pos
    end = pos + byte_len
    if end > len(buf):
        raise ValueError(f"QByteArray length {byte_len} exceeds buffer at offset 0x{pos:X}")
    return buf[pos:end], end


def write_qbytearray(val: bytes | None) -> bytes:
    if val is None:
        return struct.pack(">I", 0xFFFFFFFF)
    return struct.pack(">I", len(val)) + val


def read_qvariant(buf: bytes, pos: int, qt_major: int = 5) -> tuple[QVariantValue, int]:
    qtype, is_null = struct.unpack_from(">IB", buf, pos)
    pos += 5
    type_name = get_metatype_name(qtype, qt_major)

    if type_name == "Invalid":
        # QVariant::Invalid stores a 4-byte placeholder (typically 0xFFFFFFFF)
        (val,) = struct.unpack_from(">I", buf, pos)
        pos += 4
    elif type_name == "bool":
        val = bool(buf[pos])
        pos += 1
    elif type_name == "int":
        (val,) = struct.unpack_from(">i", buf, pos)
        pos += 4
    elif type_name == "uint":
        (val,) = struct.unpack_from(">I", buf, pos)
        pos += 4
    elif type_name == "qlonglong":
        (val,) = struct.unpack_from(">q", buf, pos)
        pos += 8
    elif type_name == "qulonglong":
        (val,) = struct.unpack_from(">Q", buf, pos)
        pos += 8
    elif type_name == "double":
        (val,) = struct.unpack_from(">d", buf, pos)
        pos += 8
    elif type_name == "QChar":
        (code_unit,) = struct.unpack_from(">H", buf, pos)
        val = chr(code_unit)
        pos += 2
    elif type_name == "QVariantMap":
        val, pos = read_qvariant_map(buf, pos, qt_major=qt_major)
    elif type_name == "QVariantHash":
        # QVariantHash (QMetaType 28) uses the same wire layout as
        # QVariantMap (count + QString key + QVariant).  ``read_qvariant_map``
        # inserts entries in stream order, which is QHash iteration order --
        # never sorted here, so a re-encode reproduces the captured bytes.
        val, pos = read_qvariant_map(buf, pos, qt_major=qt_major)
    elif type_name == "QVariantList":
        (count,) = struct.unpack_from(">I", buf, pos)
        pos += 4
        items: list[QVariantValue] = []
        for _ in range(count):
            item, pos = read_qvariant(buf, pos, qt_major=qt_major)
            items.append(item)
        val = items
    elif type_name == "QString":
        val, pos = read_qstring(buf, pos)
    elif type_name == "QStringList":
        (count,) = struct.unpack_from(">I", buf, pos)
        pos += 4
        strings: list[str | None] = []
        for _ in range(count):
            s, pos = read_qstring(buf, pos)
            strings.append(s)
        val = strings
    elif type_name == "QByteArray":
        val, pos = read_qbytearray(buf, pos)
    elif type_name == "QBitArray":
        (num_bits,) = struct.unpack_from(">I", buf, pos)
        pos += 4
        nbytes = (num_bits + 7) // 8
        val = QBitArrayValue(num_bits=num_bits, raw_bytes=buf[pos : pos + nbytes])
        pos += nbytes
    elif type_name == "QRect":
        val = struct.unpack_from(">4i", buf, pos)
        pos += 16
    elif type_name == "QRectF":
        val = struct.unpack_from(">4d", buf, pos)
        pos += 32
    elif type_name == "QSize":
        val = struct.unpack_from(">2i", buf, pos)
        pos += 8
    elif type_name == "QSizeF":
        val = struct.unpack_from(">2d", buf, pos)
        pos += 16
    elif type_name == "QLine":
        val = struct.unpack_from(">4i", buf, pos)
        pos += 16
    elif type_name == "QLineF":
        val = struct.unpack_from(">4d", buf, pos)
        pos += 32
    elif type_name == "QPoint":
        val = struct.unpack_from(">2i", buf, pos)
        pos += 8
    elif type_name == "QPointF":
        val = struct.unpack_from(">2d", buf, pos)
        pos += 16
    elif type_name == "QFont":
        family, pos = read_qstring(buf, pos)
        val = QFontValue(family=family, raw_tail=buf[pos : pos + 28])
        pos += 28
    elif type_name == "QBrush":
        val, pos = read_qbrush(buf, pos)
    elif type_name == "QPen":
        val, pos = read_qpen(buf, pos)
    elif type_name == "QPalette":
        val, pos = read_qpalette(buf, pos)
    elif type_name == "QColor":
        spec, alpha, red, green, blue, pad = struct.unpack_from(">B5H", buf, pos)
        val = QColorValue(spec=spec, alpha=alpha, red=red, green=green, blue=blue, pad=pad)
        pos += 11
    elif type_name == "QPolygon":
        (count,) = struct.unpack_from(">I", buf, pos)
        pos += 4
        pts: list[tuple[int, int]] = []
        for _ in range(count):
            pts.append(struct.unpack_from(">2i", buf, pos))
            pos += 8
        val = pts
    elif type_name == "QPolygonF":
        (count,) = struct.unpack_from(">I", buf, pos)
        pos += 4
        ptsf: list[tuple[float, float]] = []
        for _ in range(count):
            ptsf.append(struct.unpack_from(">2d", buf, pos))
            pos += 16
        val = ptsf
    elif type_name == "QTransform":
        val = struct.unpack_from(">9d", buf, pos)
        pos += 72
    else:
        raise ValueError(
            f"Unsupported QMetaType={qtype} ({type_name}) at offset 0x{pos - 5:X} (qt_major={qt_major})"
        )

    return QVariantValue(qtype=qtype, is_null=is_null, value=val), pos


def write_qvariant(variant: QVariantValue, qt_major: int = 5) -> bytes:
    type_name = get_metatype_name(variant.qtype, qt_major)
    out = bytearray(struct.pack(">IB", variant.qtype, variant.is_null))
    val = variant.value

    if type_name == "Invalid":
        out += struct.pack(">I", int(val) if val is not None else 0xFFFFFFFF)
    elif type_name == "bool":
        out += struct.pack("B", 1 if val else 0)
    elif type_name == "int":
        out += struct.pack(">i", int(val))
    elif type_name == "uint":
        out += struct.pack(">I", int(val))
    elif type_name == "qlonglong":
        out += struct.pack(">q", int(val))
    elif type_name == "qulonglong":
        out += struct.pack(">Q", int(val))
    elif type_name == "double":
        out += struct.pack(">d", float(val))
    elif type_name == "QChar":
        out += struct.pack(">H", ord(val) if isinstance(val, str) else int(val))
    elif type_name == "QVariantMap":
        out += write_qvariant_map(val, qt_major=qt_major)
    elif type_name == "QVariantHash":
        # Same wire shape as QVariantMap; the dict insertion order is the
        # captured QHash iteration order and is written back unchanged.
        out += write_qvariant_map(val, qt_major=qt_major)
    elif type_name == "QVariantList":
        out += struct.pack(">I", len(val))
        for item in val:
            out += write_qvariant(item, qt_major=qt_major)
    elif type_name == "QString":
        out += write_qstring(val)
    elif type_name == "QStringList":
        out += struct.pack(">I", len(val))
        for s in val:
            out += write_qstring(s)
    elif type_name == "QByteArray":
        out += write_qbytearray(val)
    elif type_name == "QBitArray":
        if isinstance(val, QBitArrayValue):
            out += struct.pack(">I", val.num_bits) + val.raw_bytes
        else:
            num_bits, raw_bytes = val
            out += struct.pack(">I", int(num_bits)) + bytes(raw_bytes)
    elif type_name == "QRect":
        out += struct.pack(">4i", *val)
    elif type_name == "QRectF":
        out += struct.pack(">4d", *val)
    elif type_name == "QSize":
        out += struct.pack(">2i", *val)
    elif type_name == "QSizeF":
        out += struct.pack(">2d", *val)
    elif type_name == "QLine":
        out += struct.pack(">4i", *val)
    elif type_name == "QLineF":
        out += struct.pack(">4d", *val)
    elif type_name == "QPoint":
        out += struct.pack(">2i", *val)
    elif type_name == "QPointF":
        out += struct.pack(">2d", *val)
    elif type_name == "QFont":
        if isinstance(val, QFontValue):
            out += write_qstring(val.family) + val.raw_tail
        else:
            fam, tail = val
            out += write_qstring(fam) + bytes(tail)
    elif type_name == "QBrush":
        out += write_qbrush(val)
    elif type_name == "QPen":
        out += write_qpen(val)
    elif type_name == "QPalette":
        out += write_qpalette(val)
    elif type_name == "QColor":
        if isinstance(val, QColorValue):
            out += struct.pack(">B5H", val.spec, val.alpha, val.red, val.green, val.blue, val.pad)
        else:
            out += struct.pack(">B5H", *val)
    elif type_name == "QPolygon":
        out += struct.pack(">I", len(val))
        for x, y in val:
            out += struct.pack(">2i", int(x), int(y))
    elif type_name == "QPolygonF":
        out += struct.pack(">I", len(val))
        for x, y in val:
            out += struct.pack(">2d", float(x), float(y))
    elif type_name == "QTransform":
        out += struct.pack(">9d", *val)
    else:
        raise ValueError(f"Unsupported QMetaType={variant.qtype} ({type_name}) for encoding")

    return bytes(out)


def read_qvariant_map(
    buf: bytes,
    pos: int = 0,
    qt_major: int = 5,
) -> tuple[dict[str, QVariantValue], int]:
    (count,) = struct.unpack_from(">I", buf, pos)
    pos += 4
    result: dict[str, QVariantValue] = {}
    for _ in range(count):
        key, pos = read_qstring(buf, pos)
        val, pos = read_qvariant(buf, pos, qt_major=qt_major)
        result[key or ""] = val
    return result, pos


def write_qvariant_map(mapping: dict[str, QVariantValue], qt_major: int = 5) -> bytes:
    out = bytearray(struct.pack(">I", len(mapping)))
    for key, val in mapping.items():
        out += write_qstring(key)
        out += write_qvariant(val, qt_major=qt_major)
    return bytes(out)


DEFAULT_I18N_FONT_LOCALES: tuple[str, ...] = ("i18n_1", "i18n_2", "i18n_3")


def encode_i18n_fonts(
    font: QFontValue,
    *,
    locales: Sequence[str] = DEFAULT_I18N_FONT_LOCALES,
) -> bytes:
    """Encode a `QMap<QString, QFont>` payload for ITP `i18nFonts` property."""
    ordered_locales = sorted(dict.fromkeys(str(loc) for loc in locales))
    font_bytes = write_qstring(font.family) + font.raw_tail
    out = bytearray(struct.pack(">I", len(ordered_locales)))
    for locale in ordered_locales:
        out += write_qstring(locale)
        out += font_bytes
    return bytes(out)


def decode_i18n_fonts(data: bytes) -> dict[str, QFontValue]:
    """Decode a `QMap<QString, QFont>` payload from ITP `i18nFonts` property."""
    if len(data) < 4:
        raise ValueError(f"i18nFonts payload too short: {len(data)} bytes")
    (count,) = struct.unpack_from(">I", data, 0)
    pos = 4
    result: dict[str, QFontValue] = {}
    for _ in range(count):
        locale, pos = read_qstring(data, pos)
        family, pos = read_qstring(data, pos)
        if pos + 28 > len(data):
            raise ValueError(
                f"i18nFonts QFont tail truncated at offset 0x{pos:X} (len={len(data)})"
            )
        raw_tail = data[pos : pos + 28]
        pos += 28
        result[locale or ""] = QFontValue(family=family, raw_tail=raw_tail)
    if pos != len(data):
        raise ValueError(f"i18nFonts trailing bytes: parsed {pos} of {len(data)}")
    return result


DEFAULT_STATUS_DATA_HEADER: bytes = bytes.fromhex("00000005000000010070030205")


@dataclass(slots=True)
class StatusEntry:
    """Single state entry in ITP `statusData` (`BitButton`/`WordButton`/`BitIndicator`/`WordIndicator`)."""

    state_value: str | None
    icon_name: str | None
    extra_str: str | None
    text: str | None
    mid_bytes: bytes
    fg_color: QColorValue
    bg_color: QColorValue
    tail_bytes: bytes


@dataclass(slots=True)
class StatusDataValue:
    """Lossless representation of ITP `statusData` (`QByteArray`)."""

    header: bytes
    entries: list[StatusEntry]


def decode_status_data(data: bytes) -> StatusDataValue:
    """Decode an ITP `statusData` binary payload."""
    if len(data) < 17:
        raise ValueError(f"statusData payload too short: {len(data)} bytes")
    header = data[:13]
    (count,) = struct.unpack_from(">I", data, 13)
    pos = 17
    entries: list[StatusEntry] = []
    for _ in range(count):
        state_value, pos = read_qstring(data, pos)
        icon_name, pos = read_qstring(data, pos)
        extra_str, pos = read_qstring(data, pos)
        text, pos = read_qstring(data, pos)
        if pos + 34 > len(data):
            raise ValueError(
                f"statusData entry truncated at offset 0x{pos:X} (len={len(data)})"
            )
        mid_bytes = data[pos : pos + 6]
        fg_color = QColorValue(*struct.unpack_from(">B5H", data, pos + 6))
        bg_color = QColorValue(*struct.unpack_from(">B5H", data, pos + 17))
        tail_bytes = data[pos + 28 : pos + 34]
        pos += 34
        entries.append(
            StatusEntry(
                state_value=state_value,
                icon_name=icon_name,
                extra_str=extra_str,
                text=text,
                mid_bytes=mid_bytes,
                fg_color=fg_color,
                bg_color=bg_color,
                tail_bytes=tail_bytes,
            )
        )
    if pos != len(data):
        raise ValueError(f"statusData trailing bytes: parsed {pos} of {len(data)}")
    return StatusDataValue(header=header, entries=entries)


def encode_status_data(status: StatusDataValue) -> bytes:
    """Encode an ITP `statusData` payload losslessly."""
    if len(status.header) != 13:
        raise ValueError(f"statusData header must be 13 bytes, got {len(status.header)}")
    out = bytearray(status.header)
    out += struct.pack(">I", len(status.entries))
    for entry in status.entries:
        if len(entry.mid_bytes) != 6 or len(entry.tail_bytes) != 6:
            raise ValueError("statusData entry mid_bytes and tail_bytes must be 6 bytes each")
        out += write_qstring(entry.state_value)
        out += write_qstring(entry.icon_name)
        out += write_qstring(entry.extra_str)
        out += write_qstring(entry.text)
        out += entry.mid_bytes
        fg = entry.fg_color
        bg = entry.bg_color
        out += struct.pack(">B5H", fg.spec, fg.alpha, fg.red, fg.green, fg.blue, fg.pad)
        out += struct.pack(">B5H", bg.spec, bg.alpha, bg.red, bg.green, bg.blue, bg.pad)
        out += entry.tail_bytes
    return bytes(out)


def parse_property_stream(block: bytes, qt_major: int = 5) -> list[WidgetProperty]:
    """Parse a sequential `(QString key, QVariant value)` widget property stream."""
    pos = 0
    props: list[WidgetProperty] = []
    while pos < len(block):
        key, pos = read_qstring(block, pos)
        variant, pos = read_qvariant(block, pos, qt_major=qt_major)
        props.append(
            WidgetProperty(
                key=key or "",
                qtype=variant.qtype,
                is_null=variant.is_null,
                value=variant.value,
            )
        )
    return props


def encode_property_stream(props: Sequence[WidgetProperty], qt_major: int = 5) -> bytes:
    """Encode a sequential `(QString key, QVariant value)` widget property stream."""
    out = bytearray()
    for prop in props:
        out += write_qstring(prop.key)
        out += write_qvariant(
            QVariantValue(qtype=prop.qtype, is_null=prop.is_null, value=prop.value),
            qt_major=qt_major,
        )
    return bytes(out)
