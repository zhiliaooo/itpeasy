"""M4 verification: white-box multi-state codecs, padded number_field bridge, multiline text split."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
import unittest
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.clipboard import whitebox  # noqa: E402
from itpeasy.backend.clipboard.whitebox import (  # noqa: E402
    build_status_data_from_states,
    decode_qcolor_qt4,
    decode_rect_state_colors,
    decode_status_data,
    encode_qcolor_qt4,
    encode_rect_state_colors,
    encode_status_data,
)
from itpeasy.backend.file.serialize import (  # noqa: E402
    widget_class_and_row_data,
    widget_class_name,
)
from itpeasy.dsl.compiler import compile_screen  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.importers import ImportOptions, run_import_workflow  # noqa: E402
from itpeasy.importers.sources.vector_tree import ArdotImporter  # noqa: E402
from itpeasy.qt.datastream import parse_property_stream  # noqa: E402

CATALOG_PATH = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "itpeasy"
    / "profiles"
    / "V1R7C03SPC2"
    / "widgets"
    / "catalog.json"
)


def _catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))["widgets"]


def _solid(hex_color: str) -> list[dict]:
    return [
        {
            "type": "SOLID",
            "color": {
                "r": int(hex_color[1:3], 16) / 255.0,
                "g": int(hex_color[3:5], 16) / 255.0,
                "b": int(hex_color[5:7], 16) / 255.0,
            },
            "opacity": 1.0,
        }
    ]


def _compile_widget(widget: dict) -> tuple[object, dict]:
    spec = ScreenSpec.from_dict({"widgets": [widget]})
    compiled = compile_screen(spec, target_version="V1R7C03SPC2")
    return compiled, {p.key: p.value for p in compiled.widgets[0].props}


class TestWhiteboxQColor(unittest.TestCase):
    def test_qcolor_roundtrip_is_byte_exact(self) -> None:
        for hex_color in ("#22C55E", "#94A3B8", "#000000", "#22C55E80"):
            raw = encode_qcolor_qt4(hex_color)
            self.assertEqual(len(raw), 11)
            decoded, end = decode_qcolor_qt4(raw)
            self.assertEqual(end, 11)
            self.assertEqual(encode_qcolor_qt4(decoded), raw)
            self.assertEqual(decoded["cspec"], 1)
            self.assertEqual(decoded["hex"], hex_color[:7].lower())

    def test_qcolor_accepts_raw_channel_dict(self) -> None:
        hex_raw = encode_qcolor_qt4("#22C55E")
        decoded, _ = decode_qcolor_qt4(hex_raw)
        self.assertEqual(
            encode_qcolor_qt4(
                {
                    "cspec": decoded["cspec"],
                    "alpha": decoded["alpha"],
                    "r": decoded["r"],
                    "g": decoded["g"],
                    "b": decoded["b"],
                    "pad": decoded["pad"],
                }
            ),
            hex_raw,
        )


class TestWhiteboxStatusData(unittest.TestCase):
    def test_catalog_payloads_roundtrip_byte_exact(self) -> None:
        catalog = _catalog()
        for key in ("bit_indicator", "word_indicator", "bit_button", "word_button"):
            raw = base64.b64decode(catalog[key]["status_data_b64"])
            doc = decode_status_data(raw)
            self.assertTrue(doc["hasFlash"])
            self.assertEqual(encode_status_data(doc), raw, msg=key)
        bit = decode_status_data(base64.b64decode(catalog["bit_button"]["status_data_b64"]))
        self.assertEqual([s["text"] for s in bit["states"]], ["OFF", "ON"])
        self.assertEqual([s["lowValue"] for s in bit["states"]], ["0", "1"])
        self.assertEqual(bit["states"][0]["alignment"], 4)
        self.assertEqual(bit["states"][0]["mode"], 0)
        self.assertEqual(bit["states"][0]["flashIntervalMs"], 1000)

    def test_build_from_template_preserves_skeleton(self) -> None:
        template = base64.b64decode(_catalog()["bit_indicator"]["status_data_b64"])
        raw = build_status_data_from_states(
            [
                {"value": 0, "text": "停止", "bg_color": "#94A3B8", "color": "#FFFFFF"},
                {"value": 1, "text": "运行", "bg_color": "#22C55E", "color": "#FFFFFF"},
            ],
            template_raw=template,
        )
        doc = decode_status_data(raw)
        self.assertEqual(len(doc["states"]), 2)
        self.assertEqual(doc["versionVariant"]["value"], whitebox.DEFAULT_STATUS_VERSION)
        first, second = doc["states"]
        self.assertEqual(first["lowValue"], "0")
        self.assertIsNone(first["highValue"])
        self.assertEqual(first["text"], "停止")
        self.assertEqual(first["foregroundColor"]["hex"], "#ffffff")
        self.assertEqual(first["backgroundColor"]["hex"], "#94a3b8")
        self.assertEqual(second["text"], "运行")
        self.assertEqual(second["backgroundColor"]["hex"], "#22c55e")
        # Template-only fields stay intact.
        self.assertEqual(first["alignment"], 4)
        self.assertEqual(first["mode"], 0)
        self.assertEqual(first["fonts"], [])
        self.assertEqual(first["flashIntervalMs"], 1000)

    def test_build_without_template_uses_baseline_header(self) -> None:
        raw = build_status_data_from_states(
            [{"value": 0, "text": "A"}, {"value": 1, "text": "B"}]
        )
        doc = decode_status_data(raw)
        self.assertEqual(doc["versionVariant"]["type"], 5)
        self.assertEqual(doc["versionVariant"]["value"], whitebox.DEFAULT_STATUS_VERSION)
        self.assertEqual([s["lowValue"] for s in doc["states"]], ["0", "1"])
        self.assertEqual(encode_status_data(doc), raw)

    def test_eight_byte_tail_variant_roundtrip(self) -> None:
        # Some builds append a second int after the flash interval; the
        # decoder falls back to the 8-byte layout and remembers it for encode.
        raw = encode_status_data(
            {
                "versionVariant": {"type": 5, "value": whitebox.DEFAULT_STATUS_VERSION, "flag": 0},
                "stateTailBytes": 8,
                "states": [
                    {
                        "lowValue": "0",
                        "highValue": None,
                        "graphicName": None,
                        "text": "停止",
                        "fonts": [],
                        "alignment": 4,
                        "foregroundColor": "#FFFFFF",
                        "backgroundColor": "#94A3B8",
                        "mode": 0,
                        "flashIntervalMs": 500,
                        "extraTagOrFlag": -1,
                    }
                ],
            }
        )
        doc = decode_status_data(raw)
        self.assertEqual(doc["stateTailBytes"], 8)
        self.assertEqual(doc["states"][0]["flashIntervalMs"], 500)
        self.assertEqual(doc["states"][0]["extraTagOrFlag"], -1)
        self.assertEqual(encode_status_data(doc), raw)

    def test_compile_indicator_states_emits_native_status_data(self) -> None:
        states = [
            {"value": 0, "text": "停止", "bg_color": "#94A3B8", "color": "#FFFFFF"},
            {"value": 1, "text": "运行", "bg_color": "#22C55E", "color": "#FFFFFF"},
        ]
        for kind in ("bit_indicator", "word_indicator", "bit_button", "word_button"):
            with self.subTest(kind=kind):
                _, values = _compile_widget(
                    {
                        "type": kind,
                        "name": f"{kind}_state",
                        "x": 100,
                        "y": 100,
                        "width": 64,
                        "height": 48,
                        "extra": {"states": states},
                    }
                )
                self.assertIn("statusData", values)
                doc = decode_status_data(values["statusData"])
                self.assertEqual([s["text"] for s in doc["states"]], ["停止", "运行"])
                self.assertEqual(
                    [s["lowValue"] for s in doc["states"]], ["0", "1"]
                )
                self.assertEqual(
                    [s["foregroundColor"]["hex"] for s in doc["states"]],
                    ["#ffffff", "#ffffff"],
                )
                self.assertEqual(
                    [s["backgroundColor"]["hex"] for s in doc["states"]],
                    ["#94a3b8", "#22c55e"],
                )
                self.assertNotIn("states", values)


class TestWhiteboxRectStateColors(unittest.TestCase):
    def test_state_color_rows_roundtrip(self) -> None:
        states = [
            {"min": 0, "max": 0, "fill_color": "#F87171", "border_color": "#B91C1C"},
            {"min": 1, "max": 1, "fill_color": "#22C55E", "border_color": "#15803D"},
        ]
        raw = encode_rect_state_colors(states)
        self.assertEqual(len(raw), 62)
        rows = decode_rect_state_colors(raw)
        self.assertEqual([row["min"] for row in rows], [0, 1])
        self.assertEqual([row["max"] for row in rows], [0, 1])
        self.assertEqual(rows[0]["fillColor"]["hex"], "#f87171")
        self.assertEqual(rows[1]["borderColor"]["hex"], "#15803d")
        self.assertEqual([row["flag"] for row in rows], [0, 0])

    def test_compile_rect_writes_shape_animation_props(self) -> None:
        for kind in ("rect", "card"):
            with self.subTest(kind=kind):
                compiled, values = _compile_widget(
                    {
                        "type": kind,
                        "name": f"{kind}_lamp",
                        "x": 10,
                        "y": 10,
                        "width": 80,
                        "height": 40,
                        "tag_id": 321,
                        "border_radius": 6,
                        "extra": {
                            "state_colors": [
                                {
                                    "min": 0,
                                    "max": 0,
                                    "fill_color": "#F87171",
                                    "border_color": "#B91C1C",
                                },
                                {
                                    "min": 1,
                                    "max": 1,
                                    "fill_color": "#22C55E",
                                    "border_color": "#15803D",
                                },
                            ]
                        },
                    }
                )
                self.assertIn("appData", values)
                self.assertIs(values["appEnabled"], True)
                self.assertEqual(values["appTagId"], 321)
                self.assertEqual(values["appTagType"], 0)
                self.assertNotIn("state_colors", values)
                rows = decode_rect_state_colors(values["appData"])
                self.assertEqual([row["min"] for row in rows], [0, 1])
                # The animation row list must follow the ShapeItemAnimation
                # section marker (the section before it is the class boundary).
                keys = [p.key for p in compiled.widgets[0].props]
                marker = max(i for i, key in enumerate(keys) if key == "section")
                sections = [p.value for p in compiled.widgets[0].props if p.key == "section"]
                self.assertEqual(sections[-1], "ShapeItemAnimation")
                self.assertEqual(keys[marker + 1], "appEnabled")
                app_start = keys.index("appEnabled")
                self.assertGreater(app_start, marker)


class TestWhiteboxTrendSliderStyling(unittest.TestCase):
    def test_trend_view_dark_mode_maps_native_properties(self) -> None:
        _, values = _compile_widget(
            {
                "type": "trend_view",
                "name": "TrendDark",
                "x": 40,
                "y": 40,
                "width": 420,
                "height": 220,
                "bg_color": "#0B1220",
                "extra": {"dark_mode": True, "axis_color": "#22C55E"},
            }
        )
        self.assertIs(values["trendTransparent"], True)
        self.assertEqual(values["backgroundView"].to_hex_rgba(), "#0B1220")
        self.assertEqual(values["scaleColor"].to_hex_rgba(), "#ABBABF")
        self.assertEqual(values["rulerColor"].to_hex_rgba(), "#344248")
        self.assertEqual(values["Y1AxisColor"].to_hex_rgba(), "#22C55E")

    def test_trend_view_defaults_stay_untouched(self) -> None:
        compiled, values = _compile_widget(
            {
                "type": "trend_view",
                "name": "TrendPlain",
                "x": 40,
                "y": 40,
                "width": 420,
                "height": 220,
            }
        )
        self.assertNotIn("trendTransparent", values)
        self.assertNotIn("dark_mode", values)
        template = compiled.widgets[0]
        self.assertEqual(template.prop_map()["backgroundView"].to_hex_rgba(), "#FFFFFF")

    def test_slider_orientation_and_track_colours(self) -> None:
        _, values = _compile_widget(
            {
                "type": "slider",
                "name": "Speed",
                "x": 40,
                "y": 40,
                "width": 64,
                "height": 200,
                "orientation": "vertical",
                "bg_color": "#1E293B",
                "fill_color": "#22C55E",
                "color": "#FFFFFF",
                "border_color": "#0F172A",
                "extra": {"tick_position": "below", "current_value_show": True},
            }
        )
        self.assertEqual(values["orientation"], 2)
        self.assertEqual(values["tickPosition"], 2)
        self.assertIs(values["currentValueShow"], True)
        self.assertEqual(values["barBackColor"].to_hex_rgba(), "#1E293B")
        self.assertEqual(values["barColor"].to_hex_rgba(), "#22C55E")
        self.assertEqual(values["sliderColor"].to_hex_rgba(), "#FFFFFF")
        self.assertEqual(values["sliderPenColor"].to_hex_rgba(), "#0F172A")
        self.assertNotIn("tick_position", values)

    def test_slider_defaults_stay_untouched(self) -> None:
        _, values = _compile_widget(
            {
                "type": "slider",
                "name": "PlainSlider",
                "x": 40,
                "y": 40,
                "width": 100,
                "height": 200,
            }
        )
        for key in (
            "orientation",
            "tickPosition",
            "currentValueShow",
            "barBackColor",
            "barColor",
            "sliderColor",
            "sliderPenColor",
        ):
            self.assertNotIn(key, values)


class TestPaddedNumberFieldBridge(unittest.TestCase):
    def test_padded_number_field_compiles_to_single_row(self) -> None:
        widget = {
            "type": "number_field",
            "name": "PaddedNum",
            "x": 20,
            "y": 20,
            "width": 160,
            "height": 40,
            "text": "320.5",
            "padding_x": 12,
            "border_radius": 6,
            "border_color": "#CBD5E1",
            "border_width": 2,
            "bg_color": "#FFFFFF",
            "font_size": 16,
            "bold": True,
            "align": "right",
        }
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            rows = widget_class_and_row_data([widget])
        self.assertEqual([str(w.message) for w in caught], [])
        self.assertEqual(len(rows), 1)
        class_name, blob = rows[0]
        self.assertEqual(class_name, "NumberIOField")
        self.assertEqual(widget_class_name(widget), "NumberIOField")
        props = {p.key: p for p in parse_property_stream(blob, qt_major=4)}
        qss = props["styleSheet"].value
        self.assertIn("padding-left:", qss)
        self.assertIn("padding-right:", qss)
        self.assertIn("background-color: #FFFFFF;", qss)
        self.assertIn("border: 2px solid #CBD5E1;", qss)
        self.assertIn("border-radius: 6px;", qss)
        self.assertIn("font-size: 16px;", qss)
        self.assertIn("font-weight: bold;", qss)
        # A single native row never carries the two-block frame.
        self.assertEqual(
            [p.key for p in parse_property_stream(blob, qt_major=4)].count("section"), 2
        )

    def test_padding_left_right_also_coalesce(self) -> None:
        widget = {
            "type": "number_field",
            "name": "SplitPads",
            "x": 20,
            "y": 80,
            "width": 160,
            "height": 40,
            "text": "0",
            "padding_left": 18,
            "padding_right": 4,
            "bg_color": "#F8FAFC",
        }
        rows = widget_class_and_row_data([widget])
        self.assertEqual(len(rows), 1)
        props = {p.key: p.value for p in parse_property_stream(rows[0][1], qt_major=4)}
        self.assertIn("padding-left:", props["styleSheet"])

    def test_unpadded_number_field_keeps_native_default_qss(self) -> None:
        widget = {
            "type": "number_field",
            "name": "PlainNum",
            "x": 20,
            "y": 20,
            "width": 140,
            "height": 36,
        }
        rows = widget_class_and_row_data([widget])
        props = {p.key: p for p in parse_property_stream(rows[0][1], qt_major=4)}
        self.assertIn("padding: 0px 8px;", props["styleSheet"].value)
        self.assertNotIn("padding-left", props["styleSheet"].value)


class TestMultilineLineHeightSplit(unittest.TestCase):
    def _payload(self) -> dict:
        return {
            "id": "root",
            "type": "FRAME",
            "name": "主画面",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": _solid("#F0F4F8"),
            "children": [
                {
                    "id": "col",
                    "type": "TEXT",
                    "name": "表格列",
                    "characters": "第一行\n第二行\n第三行",
                    "x": 100,
                    "y": 100,
                    "width": 200,
                    "height": 114,
                    "fontSize": 16,
                    "lineHeight": {"unit": "PIXELS", "value": 38},
                    "fills": _solid("#0F172A"),
                    "textAlignHorizontal": "CENTER",
                    "fontWeight": 700,
                },
                {
                    "id": "plain",
                    "type": "TEXT",
                    "name": "普通段落",
                    "characters": "甲\n乙",
                    "x": 400,
                    "y": 100,
                    "width": 200,
                    "height": 60,
                    "fontSize": 16,
                    "fills": _solid("#0F172A"),
                },
                {
                    "id": "css",
                    "type": "TEXT",
                    "name": "CSS行高",
                    "characters": "上\n下",
                    "x": 700,
                    "y": 100,
                    "width": 200,
                    "height": 76,
                    "fontSize": 16,
                    "fills": _solid("#0F172A"),
                },
            ],
        }

    def _parse(self):
        extra_props = {
            "data": {
                "results": [
                    {"nodeId": "css", "css": {"typography": {"line-height": "38px"}}}
                ]
            }
        }
        return ArdotImporter().parse(
            self._payload(),
            options=ImportOptions(source="ardot", extra_props_payload=extra_props),
        )

    def test_multiline_text_splits_with_pixel_line_height(self) -> None:
        doc = self._parse()
        self.assertEqual(doc.tokens["multiline_text_splits"], 2)
        root = doc.pages[0].nodes[0]
        children = {node.node_id: node for node in root.children}
        line_nodes = [children[f"col__line_{idx}"] for idx in range(3)]
        self.assertEqual([node.text for node in line_nodes], ["第一行", "第二行", "第三行"])
        self.assertEqual([node.box.y for node in line_nodes], [100.0, 138.0, 176.0])
        self.assertEqual([node.box.height for node in line_nodes], [38.0, 38.0, 38.0])
        for node in line_nodes:
            self.assertEqual(node.box.x, 100.0)
            self.assertEqual(node.box.width, 200.0)
            self.assertEqual(node.style.font_size, 16)
            self.assertTrue(node.style.bold)
            self.assertEqual(node.style.color, "#0F172A")
            self.assertEqual(node.style.align, "center")
        self.assertNotIn("col", children)

    def test_plain_multiline_without_line_height_is_not_split(self) -> None:
        doc = self._parse()
        root = doc.pages[0].nodes[0]
        children = {node.node_id: node for node in root.children}
        self.assertIn("plain", children)
        self.assertEqual(children["plain"].text, "甲\n乙")
        self.assertFalse(any(key.startswith("plain__line_") for key in children))

    def test_dev_css_line_height_is_split(self) -> None:
        doc = self._parse()
        root = doc.pages[0].nodes[0]
        children = {node.node_id: node for node in root.children}
        self.assertIn("css__line_0", children)
        self.assertIn("css__line_1", children)
        self.assertEqual(children["css__line_0"].box.y, 100.0)
        self.assertEqual(children["css__line_1"].box.y, 138.0)

    def test_extract_ir_fidelity_reports_split_count(self) -> None:
        wf = run_import_workflow(
            self._payload(),
            options=ImportOptions(source="ardot", target_width=1024, target_height=768),
        )
        self.assertTrue(wf.ok, msg=wf.error)
        extract = next(stage for stage in wf.stages if stage["stage"] == "extract_ir")
        self.assertEqual(extract["summary"]["fidelity"]["multiline_text_splits"], 1)


if __name__ == "__main__":
    unittest.main()