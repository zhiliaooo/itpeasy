"""Unit tests for big-endian Qt QDataStream codec (Qt 5 & Qt 6)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.qt.datastream import (  # noqa: E402
    DEFAULT_I18N_FONT_LOCALES,
    PALETTE_GROUPS,
    PALETTE_ROLES,
    QBrushValue,
    QColorValue,
    QFontValue,
    QPaletteValue,
    QPenValue,
    QVariantValue,
    WidgetProperty,
    decode_i18n_fonts,
    decode_status_data,
    encode_i18n_fonts,
    encode_property_stream,
    encode_status_data,
    parse_property_stream,
    read_qbytearray,
    read_qstring,
    read_qvariant,
    read_qvariant_map,
    write_qbytearray,
    write_qstring,
    write_qvariant,
    write_qvariant_map,
)


class TestQDataStream(unittest.TestCase):
    def test_qstring_roundtrip_and_null(self) -> None:
        for text in ("", "NumberIOField", "华创分切机屏幕V0R2", None):
            raw = write_qstring(text)
            decoded, end = read_qstring(raw, 0)
            self.assertEqual(decoded, text)
            self.assertEqual(end, len(raw))

    def test_qbytearray_roundtrip_and_null(self) -> None:
        for payload in (b"", b"\x00\x01\xfe\xff", None):
            raw = write_qbytearray(payload)
            decoded, end = read_qbytearray(raw, 0)
            self.assertEqual(decoded, payload)
            self.assertEqual(end, len(raw))

    def test_qvariant_common_qt5_types(self) -> None:
        color = QColorValue(spec=1, alpha=65535, red=0x1616, green=0x2323, blue=0x2E2E, pad=0)
        self.assertEqual(color.to_hex_rgba(), "#16232E")

        samples = [
            QVariantValue(1, 0, True),
            QVariantValue(2, 0, -42),
            QVariantValue(3, 0, 30096),
            QVariantValue(6, 0, 1024.5),
            QVariantValue(10, 0, "QSSLineEdit { color: #FFF; }"),
            QVariantValue(11, 0, ["a", "中文", None]),
            QVariantValue(12, 0, b"raw-bytes"),
            QVariantValue(19, 0, (1, 2, 300, 400)),
            QVariantValue(20, 0, (0.0, 0.0, 150.0, 44.0)),
            QVariantValue(21, 0, (100, 50)),
            QVariantValue(22, 0, (100.5, 50.25)),
            QVariantValue(25, 0, (10, 20)),
            QVariantValue(26, 0, (182.0, 631.0)),
            QVariantValue(67, 0, color),
            QVariantValue(81, 0, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)),
        ]
        for variant in samples:
            raw = write_qvariant(variant, qt_major=5)
            decoded, end = read_qvariant(raw, 0, qt_major=5)
            self.assertEqual(end, len(raw))
            self.assertEqual(decoded, variant)

    def test_qt6_metatype_separation(self) -> None:
        # Qt6 QColor is 4099 (whereas Qt5 is 67)
        color = QColorValue(spec=1, alpha=65535, red=0xFFFF, green=0, blue=0, pad=0)
        v_qt6 = QVariantValue(4099, 0, color)
        raw = write_qvariant(v_qt6, qt_major=6)
        decoded, end = read_qvariant(raw, 0, qt_major=6)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded, v_qt6)

    def test_qfont_make_matches_qt5_layout(self) -> None:
        f = QFontValue.make(family="Droid Sans Fallback", pixel_size=16, bold=False)
        self.assertEqual(
            f.raw_tail.hex(),
            "bff00000000000000000001005010032100064010000000000000000",
        )
        fb = QFontValue.make(family="Droid Sans Fallback", pixel_size=24, bold=True)
        v = QVariantValue(64, 0, fb)
        raw = write_qvariant(v, qt_major=5)
        dec, end = read_qvariant(raw, 0, qt_major=5)
        self.assertEqual(end, len(raw))
        self.assertEqual(dec, v)

    def test_qvariant_map_and_property_stream(self) -> None:
        mapping = {
            "processid": QVariantValue(2, 0, 31472),
            "isCopyScreen": QVariantValue(1, 0, False),
            "copyStructArray": QVariantValue(12, 0, b"\x00\x00\x00\x00"),
        }
        raw = write_qvariant_map(mapping)
        decoded, end = read_qvariant_map(raw, 0)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded, mapping)

        props = [
            WidgetProperty("className", 10, 0, "TextItem"),
            WidgetProperty("pos", 26, 0, (10.0, 20.0)),
        ]
        p_raw = encode_property_stream(props)
        p_dec = parse_property_stream(p_raw)
        self.assertEqual(p_dec, props)

    def test_qvariant_hash_preserves_wire_order(self) -> None:
        # QVariantHash is QMetaType 28 and shares the QVariantMap wire layout
        # (count + QString key + QVariant).  QHash iteration order is not
        # sorted, so the decoder must keep stream order for a byte-identical
        # re-encode.  Keys below are deliberately not in sorted order.
        mapping = {
            "zLast": QVariantValue(2, 0, 7),
            "aFirst": QVariantValue(10, 0, "中文"),
            "mMiddle": QVariantValue(1, 0, True),
        }
        variant = QVariantValue(28, 0, mapping)
        raw = write_qvariant(variant, qt_major=4)
        self.assertEqual(raw[:5], bytes.fromhex("0000001c00"))
        decoded, end = read_qvariant(raw, 0, qt_major=4)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded, variant)
        self.assertEqual(list(decoded.value.keys()), ["zLast", "aFirst", "mMiddle"])
        self.assertEqual(write_qvariant(decoded, qt_major=4), raw)


    def test_qpen_qt43_layout_golden_bytes(self) -> None:
        # 120 bytes captured from ITP V1R7C03SPC2 (multi_all, property "secondColor"):
        # variant header (qtype 77) + Qt_4_3+ QPen payload.
        raw = bytes.fromhex(
            "0000004d000051003ff00000000000000101ffff00000000000000003ff0000000"
            "0000000000000000000000000000000000000000000000000000003ff000000000"
            "00000000000000000000000000000000000000000000000000003ff00000000000"
            "004000000000000000000000000000000000000000"
        )
        decoded, end = read_qvariant(raw, 0, qt_major=4)
        self.assertEqual(end, len(raw))
        pen = decoded.value
        self.assertIsInstance(pen, QPenValue)
        self.assertEqual(pen.style_name, "SolidLine")
        self.assertEqual(pen.cap_style_name, "SquareCap")
        self.assertEqual(pen.join_style_name, "BevelJoin")
        self.assertEqual(pen.width, 1.0)
        self.assertFalse(pen.cosmetic)
        self.assertEqual(pen.miter_limit, 2.0)
        self.assertEqual(pen.dash_pattern, ())
        self.assertEqual(pen.dash_offset, 0.0)
        self.assertEqual(pen.brush.style, 1)
        self.assertEqual(pen.brush.color.to_hex_rgba(), "#000000")
        self.assertEqual(write_qvariant(decoded, qt_major=4), raw)

    def test_qpen_make_roundtrip(self) -> None:
        pen = QPenValue.make(color="#0F4C81", width=2.0)
        self.assertEqual(pen.style_flags, 0x0051)  # SolidLine | SquareCap | BevelJoin
        variant = QVariantValue(77, 0, pen)
        raw = write_qvariant(variant, qt_major=4)
        self.assertEqual(len(raw), 5 + 115)
        decoded, end = read_qvariant(raw, 0, qt_major=4)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded, variant)

    def test_qpalette_qt4_layout_roundtrip(self) -> None:
        # Qt 4.8 streams 3 color groups x NColorRoles (20) brushes per palette.
        self.assertEqual(len(PALETTE_GROUPS), 3)
        self.assertEqual(len(PALETTE_ROLES), 20)
        self.assertEqual(PALETTE_ROLES[0], "WindowText")
        self.assertEqual(PALETTE_ROLES[-1], "ToolTipText")
        brush = QBrushValue(style=1, color=QColorValue.from_hex("#123456"))
        palette = QPaletteValue(
            groups=tuple(tuple(brush for _ in PALETTE_ROLES) for _ in PALETTE_GROUPS)
        )
        self.assertEqual(palette.brush("Active", "WindowText").color.to_hex_rgba(), "#123456")
        variant = QVariantValue(68, 0, palette)
        raw = write_qvariant(variant, qt_major=4)
        self.assertEqual(len(raw), 5 + 3 * 20 * 84)
        decoded, end = read_qvariant(raw, 0, qt_major=4)
        self.assertEqual(end, len(raw))
        self.assertEqual(decoded, variant)
        self.assertEqual(repr(palette), "QPaletteValue(3 groups x 20 roles)")

    def test_i18n_fonts_golden_bytes_and_roundtrip(self) -> None:
        # Captured verbatim from ITP V1R7C03SPC2 TextField (28px Bold, single i18n_2 key).
        golden_hex = (
            "000000010000000c006900310038006e005f00320000002600440072006f00690064"
            "002000530061006e0073002000460061006c006c006200610063006bbff000000000"
            "00000000001c0501004b100064010000000000000000"
        )
        font_28_bold = QFontValue.make(
            family="Droid Sans Fallback",
            pixel_size=28,
            bold=True,
        )
        raw_single = encode_i18n_fonts(font_28_bold, locales=("i18n_2",))
        self.assertEqual(raw_single.hex(), golden_hex)
        decoded_single = decode_i18n_fonts(raw_single)
        self.assertEqual(decoded_single, {"i18n_2": font_28_bold})

        font_16 = QFontValue.make(
            family="Droid Sans Fallback",
            pixel_size=16,
            bold=False,
        )
        raw_multi = encode_i18n_fonts(font_16, locales=("i18n_3", "i18n_1", "i18n_2"))
        decoded_multi = decode_i18n_fonts(raw_multi)
        self.assertEqual(list(decoded_multi.keys()), list(DEFAULT_I18N_FONT_LOCALES))
        for locale in DEFAULT_I18N_FONT_LOCALES:
            self.assertEqual(decoded_multi[locale], font_16)

    def test_status_data_catalog_roundtrip_and_mutate(self) -> None:
        import base64
        import json

        catalog_path = (
            Path(__file__).resolve().parent.parent
            / "src"
            / "itpeasy"
            / "profiles"
            / "V1R7C03SPC2"
            / "widgets"
            / "catalog.json"
        )
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))["widgets"]
        for key in ("bit_button", "word_button", "bit_indicator", "word_indicator"):
            raw = base64.b64decode(catalog[key]["status_data_b64"])
            decoded = decode_status_data(raw)
            self.assertEqual(encode_status_data(decoded), raw)

        bit_status = decode_status_data(base64.b64decode(catalog["bit_button"]["status_data_b64"]))
        self.assertEqual([e.text for e in bit_status.entries], ["OFF", "ON"])
        for entry in bit_status.entries:
            entry.text = "运行开关"
            entry.fg_color = QColorValue.from_hex("#FFFFFF")
            entry.bg_color = QColorValue.from_hex("#059669")
        mutated = encode_status_data(bit_status)
        reparsed = decode_status_data(mutated)
        self.assertEqual([e.text for e in reparsed.entries], ["运行开关", "运行开关"])
        self.assertEqual([e.fg_color.to_hex_rgba() for e in reparsed.entries], ["#FFFFFF", "#FFFFFF"])
        self.assertEqual([e.bg_color.to_hex_rgba() for e in reparsed.entries], ["#059669", "#059669"])


if __name__ == "__main__":
    unittest.main()
