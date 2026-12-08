"""Round-trip tests for ``WidgetSpec.extra`` dict payloads (P22 W4).

``hmiproj.export`` serializes decoded QVariant payloads into JSON-safe dicts.
``--no-source`` rebuilds feed those dicts back through ``WidgetSpec.extra``, so
``_extra_widget_property`` must rebuild the QDataStream value types instead of
dropping them, and the compiler must not append an extra whose key it already
generated.

The metatype ids asserted here come from ``src/itpeasy/qt/metatypes.py`` /
``qt/datastream.py`` (baseline V1R7C03SPC2, Qt 4.8.6):

* QByteArray 12, QBitArray 13, QFont 64, QBrush 66, QColor 67, QPen 77.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.compiler import (  # noqa: E402
    ExtraFidelityWarning,
    _extra_widget_property,
)
from itpeasy.hmiproj.export import _json_value  # noqa: E402
from itpeasy.hmiproj.serialize import widget_class_and_row_data  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    PALETTE_GROUPS,
    PALETTE_ROLES,
    QBitArrayValue,
    QBrushValue,
    QColorValue,
    QFontValue,
    QPaletteValue,
    QPenValue,
    QVariantValue,
    encode_property_stream,
    parse_property_stream,
    write_qstring,
    write_qvariant,
)

QT_BYTE_ARRAY = 12
QT_BIT_ARRAY = 13
QT_FONT = 64
QT_BRUSH = 66
QT_COLOR = 67
QT_PALETTE = 68
QT_POLYGON = 71
QT_POLYGON_F = 87
QT_PEN = 77
QT_VARIANT_MAP = 8
QT_VARIANT_HASH = 28
QT_VARIANT_LIST = 9
QT_STRING_LIST = 11
QT_RECT_F = 20
QT_TRANSFORM = 81

FONT_TAIL = bytes(range(28))
BYTE_PAYLOAD = bytes.fromhex("00ff10deadbeef")
BRUSH_TRANSFORM = (1.0, 0.5, 0.0, -0.5, 1.0, 0.0, 3.0, 4.0, 1.0)

FONT_DICT = {"family": "Source Han Sans SC", "raw_tail_hex": FONT_TAIL.hex()}
BRUSH_DICT = {
    "style": 1,
    "color": "#11223344",
    "transform": list(BRUSH_TRANSFORM),
}
PEN_BRUSH_DICT = {
    "style": 1,
    "color": "#445566",
    "transform": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
}
PEN_DICT = {
    "style_flags": 0x0011,
    "cosmetic": True,
    "width": 2.5,
    "color": "#445566",
    "brush": PEN_BRUSH_DICT,
    "miter_limit": 2.0,
    "dash_pattern": [],
    "dash_offset": 0.0,
}
#: P22-era JSON shape: no brush and no QPen tail fields.
LEGACY_PEN_DICT = {
    "style_flags": 0x0011,
    "cosmetic": True,
    "width": 2.5,
    "color": "#445566",
}
BIT_ARRAY_DICT = {"num_bits": 10, "raw_hex": "ff03"}


def _encode(
    value: object,
    spec: dict[str, object] | None = None,
    enum_tables: dict[str, dict[str, int]] | None = None,
):
    return _extra_widget_property(
        "probe", value, spec or {}, enum_tables or {}
    )


def _props_by_key(props):
    """Return ``{key: prop}`` plus duplicate non-``section`` keys.

    Two ``section`` markers are the class-boundary/animation contract, so they
    repeat in every valid stream and are not duplicates.
    """
    by_key = {}
    duplicates: list[str] = []
    for prop in props:
        if prop.key in by_key and prop.key != "section":
            duplicates.append(prop.key)
        by_key[prop.key] = prop
    return by_key, duplicates


def _variant_bytes(key: str, qtype: int, value: object, is_null: int = 0) -> bytes:
    """Bytes Qt writes for one ``(QString key, QVariant value)`` property."""
    return write_qstring(key) + write_qvariant(
        QVariantValue(qtype=qtype, is_null=is_null, value=value), qt_major=4
    )


class ExtraDictTypeTests(unittest.TestCase):
    """Pure-function coverage for every exported dict shape."""

    def test_scalar_and_enum_behaviour_is_unchanged(self) -> None:
        self.assertEqual(_encode(True).qtype, 1)
        self.assertEqual(_encode(5).qtype, 2)
        self.assertEqual(_encode(5, {"qtype": 3}).qtype, 3)
        self.assertEqual(_encode(2.5).qtype, 6)
        self.assertEqual(_encode("hello").qtype, 10)

        enum_prop = _encode(
            "Output", {"enum": "EditMode", "qtype": 2}, {"EditMode": {"Output": 2}}
        )
        self.assertEqual((enum_prop.qtype, enum_prop.value), (2, 2))

        color_prop = _encode("#0a0b0c", {"type": "QColor", "qtype": QT_COLOR})
        self.assertEqual(color_prop.qtype, QT_COLOR)
        self.assertIsInstance(color_prop.value, QColorValue)
        self.assertEqual(color_prop.value.to_hex_rgba(), "#0A0B0C")

    def test_qbytearray_hex_dict(self) -> None:
        declared = _encode(
            {"encoding": "hex", "hex": BYTE_PAYLOAD.hex()},
            {"type": "QByteArray", "qtype": QT_BYTE_ARRAY},
        )
        self.assertEqual(declared.qtype, QT_BYTE_ARRAY)
        self.assertEqual(declared.value, BYTE_PAYLOAD)

        undeclared = _encode({"encoding": "hex", "hex": BYTE_PAYLOAD.hex()})
        self.assertEqual(undeclared.qtype, QT_BYTE_ARRAY)
        self.assertEqual(undeclared.value, BYTE_PAYLOAD)

    def test_qfont_dict_and_tail_length_guard(self) -> None:
        prop = _encode(FONT_DICT, {"type": "QFont", "qtype": QT_FONT})
        self.assertEqual(prop.qtype, QT_FONT)
        self.assertEqual(prop.value, QFontValue(family="Source Han Sans SC", raw_tail=FONT_TAIL))
        self.assertEqual(len(prop.value.raw_tail), 28)

        short_tail = {"family": "X", "raw_tail_hex": bytes(27).hex()}
        self.assertIsNone(
            _encode(short_tail, {"type": "QFont", "qtype": QT_FONT})
        )

    def test_qbrush_dict_and_transform_guard(self) -> None:
        prop = _encode(BRUSH_DICT, {"type": "QBrush", "qtype": QT_BRUSH})
        self.assertEqual(prop.qtype, QT_BRUSH)
        self.assertIsInstance(prop.value, QBrushValue)
        self.assertEqual(prop.value.style, 1)
        self.assertEqual(prop.value.color.to_hex_rgba(), "#11223344")
        self.assertEqual(prop.value.transform, BRUSH_TRANSFORM)

        short_transform = dict(BRUSH_DICT, transform=list(BRUSH_TRANSFORM)[:8])
        self.assertIsNone(
            _encode(short_transform, {"type": "QBrush", "qtype": QT_BRUSH})
        )

        texture_style = dict(BRUSH_DICT, style=24)
        self.assertIsNone(
            _encode(texture_style, {"type": "QBrush", "qtype": QT_BRUSH})
        )

    def test_qpen_dict_with_value_level_defaults(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            prop = _encode(LEGACY_PEN_DICT, {"type": "QPen", "qtype": QT_PEN})
        self.assertEqual(prop.qtype, QT_PEN)
        self.assertIsInstance(prop.value, QPenValue)
        self.assertEqual(prop.value.style_flags, 0x0011)
        self.assertIs(prop.value.cosmetic, True)
        self.assertEqual(prop.value.width, 2.5)
        self.assertEqual(prop.value.brush.style, 1)
        self.assertEqual(prop.value.brush.color.to_hex_rgba(), "#445566")
        # P22 JSON lacks miter_limit/dash_pattern/dash_offset and the full
        # brush: verified defaults are used and the loss is warned about.
        self.assertEqual(prop.value.miter_limit, 2.0)
        self.assertEqual(prop.value.dash_pattern, ())
        self.assertEqual(prop.value.dash_offset, 0.0)
        fidelity_warnings = [
            warning
            for warning in caught
            if issubclass(warning.category, ExtraFidelityWarning)
        ]
        self.assertEqual(len(fidelity_warnings), 1)
        message = str(fidelity_warnings[0].message)
        for field in ("brush", "miter_limit", "dash_pattern", "dash_offset"):
            self.assertIn(field, message)
        self.assertIn("not byte-for-byte", message)

    def test_qbitarray_dict_and_byte_length_guard(self) -> None:
        prop = _encode(BIT_ARRAY_DICT, {"type": "QBitArray", "qtype": QT_BIT_ARRAY})
        self.assertEqual(prop.qtype, QT_BIT_ARRAY)
        self.assertEqual(
            prop.value, QBitArrayValue(num_bits=10, raw_bytes=b"\xff\x03")
        )

        # 10 bits need 2 bytes; one byte cannot carry the declared length.
        self.assertIsNone(
            _encode(
                {"num_bits": 10, "raw_hex": "ff"},
                {"type": "QBitArray", "qtype": QT_BIT_ARRAY},
            )
        )

    def test_qvariant_nested_payloads(self) -> None:
        color_prop = _encode(
            {"qtype": QT_COLOR, "value": "#010203"}, {"type": "QVariant"}
        )
        self.assertEqual(color_prop.qtype, QT_COLOR)
        self.assertIsInstance(color_prop.value, QColorValue)
        self.assertEqual(color_prop.value.to_hex_rgba(), "#010203")

        font_prop = _encode(
            {"qtype": QT_FONT, "value": FONT_DICT}, {"type": "QVariant"}
        )
        self.assertEqual(font_prop.qtype, QT_FONT)
        self.assertIsInstance(font_prop.value, QFontValue)
        self.assertEqual(font_prop.value.raw_tail, FONT_TAIL)

        brush_prop = _encode(
            {"qtype": QT_BRUSH, "value": BRUSH_DICT}, {"type": "QVariant"}
        )
        self.assertEqual(brush_prop.qtype, QT_BRUSH)
        self.assertIsInstance(brush_prop.value, QBrushValue)

        undeclared = _encode({"qtype": QT_COLOR, "value": "#010203"})
        self.assertEqual(undeclared.qtype, QT_COLOR)

        # Nested QVariant containers keep QVariantValue wrappers because
        # write_qvariant expects them per list/map element.
        list_prop = _encode(
            {
                "qtype": 9,
                "value": [{"qtype": QT_COLOR, "value": "#0A0B0C"}],
            },
            {"type": "QVariant"},
        )
        self.assertEqual(list_prop.qtype, 9)
        self.assertEqual(len(list_prop.value), 1)
        self.assertIsInstance(list_prop.value[0], QVariantValue)
        self.assertEqual(list_prop.value[0].qtype, QT_COLOR)
        self.assertEqual(list_prop.value[0].value.to_hex_rgba(), "#0A0B0C")

    def test_declaration_shape_conflicts_are_ignored(self) -> None:
        self.assertIsNone(
            _encode(FONT_DICT, {"type": "QByteArray", "qtype": QT_BYTE_ARRAY})
        )
        self.assertIsNone(
            _encode(BRUSH_DICT, {"type": "QColor", "qtype": QT_COLOR})
        )
        self.assertIsNone(
            _encode(PEN_DICT, {"type": "QBrush", "qtype": QT_BRUSH})
        )
        self.assertIsNone(
            _encode(
                {"qtype": QT_FONT, "value": FONT_DICT},
                {"type": "QPen", "qtype": QT_PEN},
            )
        )
        # Declared enum entries are concrete ints, so a dict payload is dropped.
        self.assertIsNone(
            _encode(FONT_DICT, {"enum": "EditMode", "qtype": 2})
        )
        # A declared type this compiler cannot map is not guessed either.
        self.assertIsNone(_encode(FONT_DICT, {"type": "QList<QVariant>"}))

    def test_unknown_and_malformed_dicts_are_safely_ignored(self) -> None:
        self.assertIsNone(_encode({"unexpected": True}, {"type": "QFont", "qtype": QT_FONT}))
        self.assertIsNone(_encode({"unexpected": True}))
        self.assertIsNone(
            _encode({"encoding": "hex", "hex": "not-hex!"}, {"type": "QByteArray"})
        )
        self.assertIsNone(
            _encode({"qtype": "67", "value": "#010203"}, {"type": "QVariant"})
        )

    def test_quirky_bool_values_are_rejected(self) -> None:
        self.assertIsNone(
            _encode(
                {"style": True, "color": "#010203", "transform": [0.0] * 9},
                {"type": "QBrush"},
            )
        )
        self.assertIsNone(
            _encode(
                {"num_bits": True, "raw_hex": "ff"},
                {"type": "QBitArray"},
            )
        )

    def test_wide_integers_respect_declared_qtype(self) -> None:
        # Gauge's captured ``isHorizonal`` bool carries 0xFFFFFFFF; the
        # declared bool schema must win over the raw int value.
        bool_prop = _encode(0xFFFFFFFF, {"type": "bool", "qtype": 1})
        self.assertEqual(bool_prop.qtype, 1)
        self.assertIs(bool_prop.value, True)

        uint_prop = _encode(0xFFFFFFFF, {"type": "uint", "qtype": 3})
        self.assertEqual(uint_prop.qtype, 3)
        self.assertEqual(uint_prop.value, 0xFFFFFFFF)

        # Declared int32 but the value does not fit: widen to uint32.
        widened = _encode(0xFFFFFFFF, {"type": "int", "qtype": 2})
        self.assertEqual(widened.qtype, 3)
        self.assertEqual(widened.value, 0xFFFFFFFF)

        # Outside uint32 and declared int32: safe ignore, no struct overflow.
        self.assertIsNone(_encode(2**40, {"type": "int", "qtype": 2}))

        # qtype 0 / null is an invalid captured variant type; keep the template.
        self.assertIsNone(_encode(0xFFFFFFFF, {"qtype": 0}))

        long_prop = _encode(2**40, {"type": "qlonglong", "qtype": 4})
        self.assertEqual(long_prop.qtype, 4)
        self.assertEqual(long_prop.value, 2**40)

    def test_string_values_respect_declared_qtype(self) -> None:
        self.assertEqual(_encode("hello", {"type": "QString", "qtype": 10}).qtype, 10)
        # QPalette's exported string repr cannot be written back as QString;
        # the native template value must be kept instead.
        self.assertIsNone(_encode("QPaletteValue(3 groups x 20 roles)", {"type": "QPalette", "qtype": 8}))


class ExtraRoundtripEndToEndTests(unittest.TestCase):
    """``widget_class_and_row_data`` -> ``parse_property_stream`` round-trips."""

    def test_native_template_rebuilds_all_exported_shapes(self) -> None:
        widget = {
            "type": "gauge",
            "name": "GaugeExtra",
            "x": 10,
            "y": 12,
            "width": 200,
            "height": 150,
            "extra": {
                "font": FONT_DICT,
                "i18nFonts": {"encoding": "hex", "hex": BYTE_PAYLOAD.hex()},
                "brush": BRUSH_DICT,
                "pen": PEN_DICT,
                "operationRecord": {"qtype": QT_FONT, "value": FONT_DICT},
                "bogusShape": {"still": "ignored"},
            },
        }
        [(class_name, blob)] = widget_class_and_row_data([widget])
        self.assertEqual(class_name, "Gauge")

        props = parse_property_stream(blob, qt_major=4)
        by_key, duplicates = _props_by_key(props)
        self.assertEqual(duplicates, [])
        self.assertNotIn("bogusShape", by_key)

        font = by_key["font"]
        self.assertEqual(font.qtype, QT_FONT)
        self.assertEqual(font.value, QFontValue(family=FONT_DICT["family"], raw_tail=FONT_TAIL))

        i18n_fonts = by_key["i18nFonts"]
        self.assertEqual(i18n_fonts.qtype, QT_BYTE_ARRAY)
        self.assertEqual(i18n_fonts.value, BYTE_PAYLOAD)

        brush = by_key["brush"]
        self.assertEqual(brush.qtype, QT_BRUSH)
        self.assertEqual(brush.value.style, BRUSH_DICT["style"])
        self.assertEqual(brush.value.color.to_hex_rgba(), BRUSH_DICT["color"])
        self.assertEqual(brush.value.transform, BRUSH_TRANSFORM)

        pen = by_key["pen"]
        self.assertEqual(pen.qtype, QT_PEN)
        self.assertEqual(pen.value.style_flags, PEN_DICT["style_flags"])
        self.assertIs(pen.value.cosmetic, PEN_DICT["cosmetic"])
        self.assertEqual(pen.value.width, PEN_DICT["width"])
        self.assertEqual(pen.value.brush.color.to_hex_rgba(), PEN_DICT["color"])

        record = by_key["operationRecord"]
        self.assertEqual(record.qtype, QT_FONT)
        self.assertEqual(record.value.family, FONT_DICT["family"])

    def test_qbitarray_override_keeps_the_native_template_key(self) -> None:
        widget = {
            "type": "alarm_view",
            "name": "AlarmBits",
            "x": 10,
            "y": 12,
            "width": 200,
            "height": 100,
            "extra": {"columnStatus": BIT_ARRAY_DICT},
        }
        [(class_name, blob)] = widget_class_and_row_data([widget])
        self.assertEqual(class_name, "AlarmView")
        by_key, duplicates = _props_by_key(parse_property_stream(blob, qt_major=4))
        self.assertEqual(duplicates, [])
        column_status = by_key["columnStatus"]
        self.assertEqual(column_status.qtype, QT_BIT_ARRAY)
        self.assertEqual(column_status.value.num_bits, 10)
        self.assertEqual(column_status.value.raw_bytes, b"\xff\x03")

    def test_compiler_generated_keys_win_over_extra(self) -> None:
        widget = {
            "type": "text",
            "name": "DedupeText",
            "x": 10,
            "y": 12,
            "width": 120,
            "height": 36,
            "text": "hello",
            "extra": {
                "font": FONT_DICT,
                "i18nFonts": {"encoding": "hex", "hex": BYTE_PAYLOAD.hex()},
            },
        }
        [(class_name, blob)] = widget_class_and_row_data([widget])
        self.assertEqual(class_name, "TextField")

        props = parse_property_stream(blob, qt_major=4)
        by_key, duplicates = _props_by_key(props)
        self.assertEqual(duplicates, [])
        self.assertEqual([prop.key for prop in props].count("font"), 1)
        self.assertEqual([prop.key for prop in props].count("i18nFonts"), 1)

        # The compiler's theme-derived font/i18nFonts are kept, not the extra.
        self.assertEqual(by_key["font"].qtype, QT_FONT)
        self.assertEqual(by_key["font"].value.family, "Droid Sans Fallback")
        self.assertEqual(by_key["i18nFonts"].qtype, QT_BYTE_ARRAY)
        self.assertNotEqual(by_key["i18nFonts"].value, BYTE_PAYLOAD)


class ExtraExportCompileByteRoundtripTests(unittest.TestCase):
    """``export._json_value`` -> compiler -> QDataStream byte equality (P24-c)."""

    def _assert_byte_roundtrip(
        self,
        key: str,
        source: object,
        qtype: int,
        spec: dict[str, object],
        *,
        is_null: int = 0,
    ) -> object:
        payload = _json_value(source, qtype=qtype, is_null=is_null)
        prop = _extra_widget_property(key, payload, spec, {})
        self.assertIsNotNone(prop)
        assert prop is not None
        self.assertEqual(prop.qtype, qtype)
        self.assertEqual(prop.is_null, is_null)
        self.assertEqual(prop.value, source)
        self.assertEqual(
            encode_property_stream([prop], qt_major=4),
            _variant_bytes(key, qtype, source, is_null),
        )
        return payload

    def test_qpen_tail_fields_and_full_brush_byte_roundtrip(self) -> None:
        source = QPenValue(
            style_flags=0x00D3,
            cosmetic=True,
            width=3.25,
            brush=QBrushValue(
                style=2,
                color=QColorValue(
                    spec=1, alpha=0x1234, red=0x5678, green=0x9ABC, blue=0xDEF0, pad=0
                ),
                transform=(1.0, 0.25, 0.0, -0.25, 1.0, 0.0, 2.0, 3.0, 1.0),
            ),
            miter_limit=4.5,
            dash_pattern=(1.0, 2.5, 0.5),
            dash_offset=0.25,
        )
        payload = self._assert_byte_roundtrip(
            "pen", source, QT_PEN, {"type": "QPen", "qtype": QT_PEN}
        )
        assert isinstance(payload, dict)
        self.assertEqual(payload["miter_limit"], 4.5)
        self.assertEqual(payload["dash_pattern"], [1.0, 2.5, 0.5])
        self.assertEqual(payload["dash_offset"], 0.25)
        self.assertEqual(payload["brush"]["style"], 2)
        # The dash pattern keeps both order and length (three values here).
        self.assertEqual(payload["brush"]["transform"], list(source.brush.transform))

    def test_qcolor_16bit_channels_byte_roundtrip(self) -> None:
        source = QColorValue(
            spec=1, alpha=0x1234, red=0x5678, green=0x9ABC, blue=0xDEF0, pad=0
        )
        payload = self._assert_byte_roundtrip(
            "color", source, QT_COLOR, {"type": "QColor", "qtype": QT_COLOR}
        )
        assert isinstance(payload, dict)
        self.assertEqual(payload["encoding"], "qcolor16")
        self.assertEqual(payload["red"], 0x5678)

        # spec/pad are header bytes too: a non-canonical header is not folded
        # into the 8-bit hex string.
        header_source = QColorValue(
            spec=2, alpha=0xFFFF, red=0x0101, green=0x0202, blue=0x0303, pad=7
        )
        header_payload = self._assert_byte_roundtrip(
            "headerColor",
            header_source,
            QT_COLOR,
            {"type": "QColor", "qtype": QT_COLOR},
        )
        assert isinstance(header_payload, dict)
        self.assertEqual((header_payload["spec"], header_payload["pad"]), (2, 7))

        # The existing 8-bit path is unchanged and still emits hex.
        legacy = QColorValue.from_hex("#10203040")
        self.assertEqual(_json_value(legacy, qtype=QT_COLOR), "#10203040")
        legacy_prop = _encode(legacy.to_hex_rgba(), {"type": "QColor", "qtype": QT_COLOR})
        self.assertEqual(legacy_prop.value, legacy)

    def test_qvariant_map_and_hash_byte_roundtrip_keeps_order(self) -> None:
        color = QColorValue.from_hex("#0A0B0C")
        mapping = {
            "zeta": QVariantValue(qtype=2, is_null=0, value=7),
            "alpha": QVariantValue(qtype=10, is_null=0, value="中文"),
            "nested": QVariantValue(
                qtype=QT_VARIANT_MAP,
                is_null=0,
                value={"inner": QVariantValue(qtype=67, is_null=0, value=color)},
            ),
        }
        for qtype, type_name in ((QT_VARIANT_MAP, "QVariantMap"), (QT_VARIANT_HASH, "QVariantHash")):
            payload = self._assert_byte_roundtrip(
                "mapping",
                mapping,
                qtype,
                {"type": type_name, "qtype": qtype},
            )
            assert isinstance(payload, dict)
            self.assertEqual(payload["qtype"], qtype)
            # QMap is sorted by Qt; QHash keeps its wire order.  Either way the
            # exporter must not re-sort what the decoder produced.
            self.assertEqual(
                list(payload["value"].keys()), ["zeta", "alpha", "nested"]
            )
            compiled = _extra_widget_property(
                "mapping", payload, {"type": type_name, "qtype": qtype}, {}
            )
            assert compiled is not None
            self.assertEqual(
                list(compiled.value.keys()), ["zeta", "alpha", "nested"]
            )

        nested_hash = {
            "b": QVariantValue(qtype=2, is_null=0, value=1),
            "a": QVariantValue(qtype=2, is_null=0, value=2),
        }
        self._assert_byte_roundtrip(
            "hash",
            nested_hash,
            QT_VARIANT_HASH,
            {"type": "QVariantHash", "qtype_id": QT_VARIANT_HASH},
        )

    def test_qvariant_list_and_string_list_byte_roundtrip(self) -> None:
        items = [
            QVariantValue(qtype=2, is_null=0, value=5),
            QVariantValue(qtype=10, is_null=0, value="列表"),
            QVariantValue(qtype=67, is_null=0, value=QColorValue.from_hex("#010203")),
        ]
        self._assert_byte_roundtrip(
            "items", items, QT_VARIANT_LIST, {"type": "QVariantList", "qtype": QT_VARIANT_LIST}
        )
        self._assert_byte_roundtrip(
            "locales",
            ["i18n_1", "i18n_2", None],
            QT_STRING_LIST,
            {"type": "QStringList", "qtype": QT_STRING_LIST},
        )

    def test_qpalette_byte_roundtrip(self) -> None:
        brushes = []
        for group_index, _group in enumerate(PALETTE_GROUPS):
            roles = []
            for role_index, _role in enumerate(PALETTE_ROLES):
                color = QColorValue(
                    spec=1,
                    alpha=0xFFFF,
                    red=(group_index * 0x1000 + role_index * 0x0101) & 0xFFFF,
                    green=(role_index * 0x0202) & 0xFFFF,
                    blue=(group_index * 0x0303) & 0xFFFF,
                    pad=0,
                )
                roles.append(
                    QBrushValue(
                        style=1,
                        color=color,
                        transform=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
                    )
                )
            brushes.append(tuple(roles))
        palette = QPaletteValue(groups=tuple(brushes))
        payload = self._assert_byte_roundtrip(
            "palette", palette, QT_PALETTE, {"type": "QPalette", "qtype": QT_PALETTE}
        )
        assert isinstance(payload, dict)
        self.assertEqual(len(payload["value"]["groups"]), 3)
        self.assertEqual(len(payload["value"]["groups"][0]), 20)

    def test_qpolygon_and_geometry_byte_roundtrip(self) -> None:
        polygon = [(0, 0), (10, -4), (65535, 32767)]
        self._assert_byte_roundtrip(
            "points", polygon, QT_POLYGON, {"type": "QPolygon", "qtype": QT_POLYGON}
        )
        polygon_f = [(0.5, -0.25), (10.75, 20.5)]
        self._assert_byte_roundtrip(
            "pointsF",
            polygon_f,
            QT_POLYGON_F,
            {"type": "QPolygonF", "qtype": QT_POLYGON_F},
        )
        self._assert_byte_roundtrip(
            "rectF",
            (0.0, 0.0, 100.5, 40.25),
            QT_RECT_F,
            {"type": "QRectF", "qtype": QT_RECT_F},
        )
        self._assert_byte_roundtrip(
            "transform",
            (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 3.0, 4.0, 1.0),
            QT_TRANSFORM,
            {"type": "QTransform", "qtype": QT_TRANSFORM},
        )

    def test_qtype_zero_and_undeclared_lists_are_not_guessed(self) -> None:
        for value in (True, 5, 2.5, "x"):
            self.assertIsNone(_encode(value, {"qtype": 0}))
        self.assertIsNone(_encode([{"qtype": 2, "value": 1}], {}))
        self.assertIsNone(
            _encode([{"qtype": 2, "value": 1}], {"type": "QVariant"})
        )
        # A declared concrete list type is encoded, not guessed from shape.
        string_list = _encode(
            ["a", "b"], {"type": "QStringList", "qtype": QT_STRING_LIST}
        )
        self.assertEqual((string_list.qtype, string_list.value), (QT_STRING_LIST, ["a", "b"]))
        # Malformed polygon pairs are rejected instead of coerced.
        self.assertIsNone(
            _encode([[1, True]], {"type": "QPolygon", "qtype": QT_POLYGON})
        )

    def test_lossy_and_unknown_types_warn_and_keep_template(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            icon = _encode(
                {"encoding": "hex", "hex": "00"}, {"type": "QIcon", "qtype": 69}
            )
            pixmap = _encode(
                {"encoding": "hex", "hex": "00"}, {"qtype_id": 65}
            )
            nested_unknown = _encode(
                {"qtype": 65, "value": {"encoding": "hex", "hex": "00"}},
                {"type": "QVariant"},
            )
        self.assertIsNone(icon)
        self.assertIsNone(pixmap)
        self.assertIsNone(nested_unknown)
        messages = [
            str(warning.message)
            for warning in caught
            if issubclass(warning.category, ExtraFidelityWarning)
        ]
        self.assertTrue(any("QIcon" in message for message in messages))
        self.assertTrue(any("QPixmap" in message for message in messages))
        self.assertTrue(any("metatype 65" in message for message in messages))

    def test_map_extra_appends_to_native_template(self) -> None:
        mapping = {
            "first": QVariantValue(qtype=2, is_null=0, value=11),
            "second": QVariantValue(qtype=10, is_null=0, value="ok"),
        }
        widget = {
            "type": "gauge",
            "name": "GaugeMap",
            "x": 10,
            "y": 12,
            "width": 200,
            "height": 150,
            "extra": {"customMap": _json_value(mapping, qtype=QT_VARIANT_MAP)},
        }
        [(class_name, blob)] = widget_class_and_row_data([widget])
        self.assertEqual(class_name, "Gauge")
        by_key, _duplicates = _props_by_key(parse_property_stream(blob, qt_major=4))
        self.assertIn("customMap", by_key)
        prop = by_key["customMap"]
        self.assertEqual(prop.qtype, QT_VARIANT_MAP)
        self.assertEqual(list(prop.value.keys()), ["first", "second"])
        self.assertEqual(prop.value["first"].value, 11)
        self.assertEqual(prop.value["second"].value, "ok")


if __name__ == "__main__":
    unittest.main()