"""Tests for Canonical HMI Screen DSL validation, multi-widget compilation, and pure-UI fixtures."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.clipboard.win32 import load_dump_dir  # noqa: E402
from itpeasy.dsl.compiler import compile_screen  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.dsl.validator import validate_screen  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    DEFAULT_I18N_FONT_LOCALES,
    QFontValue,
    decode_i18n_fonts,
    decode_status_data,
)
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SINGLE_TEXT_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "V1R7C03SPC2" / "single_text"
DEMO_SCREEN_JSON = REPO_ROOT / "examples" / "demo_monitor_screen.json"


class TestDslAndCompiler(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ProfileRegistry()
        res = self.registry.resolve("V1R7C03SPC2")
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        assert res.manifest is not None
        self.adapter = res.adapter
        self.manifest = res.manifest
        self.catalog = self.adapter.load_widget_catalog()

    def test_single_text_golden_fixture_roundtrip(self) -> None:
        fmts = load_dump_dir(SINGLE_TEXT_FIXTURE)
        raw = fmts["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(len(parsed.widgets), 1)
        self.assertEqual(parsed.widgets[0].class_name, "TextField")
        self.assertEqual(parsed.widgets[0].prop_map()["text"], "文本")
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

    def test_demo_monitor_screen_compile_and_reparse(self) -> None:
        raw_spec = json.loads(DEMO_SCREEN_JSON.read_text(encoding="utf-8"))
        spec = ScreenSpec.from_dict(raw_spec)

        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(val.valid, msg=f"Unexpected errors: {val.errors}")
        self.assertEqual(len(val.warnings), 0, msg=f"Unexpected warnings: {val.warnings}")

        compiled = compile_screen(spec, target_version="V1R7C03SPC2", pid=12345, uid=777)
        self.assertEqual(len(compiled.clipboard_items), 4)
        fmt_map = dict(compiled.clipboard_items)

        # Verify copyInfo
        info = self.adapter.parse_copy_info(fmt_map["InoTouchPad/ScreenContents/copyInfo"])
        self.assertEqual(info["processid"].value, 12345)
        self.assertEqual(info["isCopyScreen"].value, False)

        # Verify Screen/copy re-parse & exact byte-for-byte round-trip
        screen_raw = fmt_map["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(screen_raw)
        self.assertEqual(len(parsed.widgets), len(spec.widgets))
        self.assertEqual(self.adapter.encode_screen_copy(parsed), screen_raw)
        self.assertEqual(parsed.canvas_width, 1024.0)
        self.assertEqual(parsed.canvas_height, 768.0)

        # Verify centered geometry for Button and BitIndicator
        by_name = {w.object_name: w for w in parsed.widgets}
        btn_start = by_name["Btn_Start"].prop_map()
        self.assertEqual(btn_start["className"], "Button")
        self.assertEqual(btn_start["geometry"], (-66.0, -24.0, 132.0, 48.0))
        self.assertEqual(btn_start["pos"], (544.0 + 66.0, 240.0 + 24.0))
        self.assertIn("#107C10", btn_start["styleSheet"])

        ind_run = by_name["Ind_Run"].prop_map()
        self.assertEqual(ind_run["className"], "BitIndicator")
        self.assertEqual(ind_run["geometry"], (-24.0, -24.0, 48.0, 48.0))
        self.assertIn("statusData", ind_run)

        # Verify rounded card compiles to native RectItem with QColor fill/border + drawShape/xRadius/yRadius
        card_tension = by_name["CardTension"].prop_map()
        self.assertEqual(card_tension["className"], "RectItem")
        self.assertEqual(card_tension["backgroundColor"].to_hex_rgba(), "#FFFFFF")
        self.assertEqual(card_tension["foregroundColor"].to_hex_rgba(), "#CFE0EC")
        self.assertEqual(card_tension["penWidth"], 1)
        self.assertEqual(card_tension["drawShape"], 1)
        self.assertEqual(card_tension["xRadius"], 8)
        self.assertEqual(card_tension["yRadius"], 8)
        self.assertIs(card_tension["percent"], False)

        header_bg = by_name["HeaderBg"].prop_map()
        self.assertEqual(header_bg["className"], "RectItem")
        self.assertEqual(header_bg["backgroundColor"].to_hex_rgba(), "#0F4C81")
        self.assertEqual(header_bg["penStyle"], 0)
        self.assertEqual(header_bg["penWidth"], 0)

        # Verify i18n XML includes Chinese labels
        assert parsed.xml_meta is not None
        self.assertEqual(parsed.xml_meta.version, "V1R7C03SPC2")
        self.assertEqual(parsed.xml_meta.project, "itpeasy_test1")
        self.assertIn("一键启动", parsed.xml_meta.raw_xml)
        self.assertIn("收放卷张力控制参数", parsed.xml_meta.raw_xml)

    def test_rect_item_radius_and_borderless_properties(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "rect",
                        "name": "SharpRect",
                        "x": 20,
                        "y": 20,
                        "width": 150,
                        "height": 80,
                        "bg_color": "#FFFFFF",
                        "border_color": "#38BDF8",
                        "border_width": 1,
                        "border_radius": 0,
                    },
                    {
                        "type": "rect",
                        "name": "Radius4Rect",
                        "x": 190,
                        "y": 20,
                        "width": 150,
                        "height": 80,
                        "bg_color": "#FFFFFF",
                        "border_color": "#38BDF8",
                        "border_width": 1,
                        "border_radius": 4,
                    },
                    {
                        "type": "rect",
                        "name": "Radius16Rect",
                        "x": 360,
                        "y": 20,
                        "width": 150,
                        "height": 80,
                        "bg_color": "#FFFFFF",
                        "border_color": "#38BDF8",
                        "border_width": 2,
                        "border_radius": 16,
                    },
                    {
                        "type": "card",
                        "name": "ClampedPillNoBorder",
                        "x": 530,
                        "y": 20,
                        "width": 160,
                        "height": 48,
                        "bg_color": "#10B981",
                        "border_width": 0,
                        "border_radius": 999,
                    },
                    {
                        "type": "rect",
                        "name": "TransparentRounded",
                        "x": 710,
                        "y": 20,
                        "width": 160,
                        "height": 80,
                        "bg_color": "transparent",
                        "border_color": "#F59E0B",
                        "border_width": 2,
                        "border_radius": 8,
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}
        self.assertNotIn("drawShape", by_name["SharpRect"])
        self.assertNotIn("xRadius", by_name["SharpRect"])
        self.assertEqual(by_name["SharpRect"]["penWidth"], 1)

        self.assertEqual(by_name["Radius4Rect"]["drawShape"], 1)
        self.assertEqual(by_name["Radius4Rect"]["xRadius"], 4)
        self.assertEqual(by_name["Radius4Rect"]["yRadius"], 4)
        self.assertIs(by_name["Radius4Rect"]["percent"], False)

        self.assertEqual(by_name["Radius16Rect"]["xRadius"], 16)
        self.assertEqual(by_name["Radius16Rect"]["yRadius"], 16)
        self.assertEqual(by_name["Radius16Rect"]["penWidth"], 2)

        self.assertEqual(by_name["ClampedPillNoBorder"]["penStyle"], 0)
        self.assertEqual(by_name["ClampedPillNoBorder"]["penWidth"], 0)
        self.assertEqual(by_name["ClampedPillNoBorder"]["xRadius"], 24)
        self.assertEqual(by_name["ClampedPillNoBorder"]["yRadius"], 24)

        self.assertEqual(by_name["TransparentRounded"]["fillStyle"], 0)
        self.assertEqual(by_name["TransparentRounded"]["penWidth"], 2)
        self.assertEqual(by_name["TransparentRounded"]["xRadius"], 8)
        self.assertEqual(by_name["TransparentRounded"]["yRadius"], 8)

    def test_all_supported_widgets_compile_and_reparse(self) -> None:
        # The catalog is the live widget table: handwritten kinds from catalog.json
        # plus the classes recovered as native templates from captured payloads.
        native = {kind for kind, meta in self.catalog.items() if meta.get("template") == "native"}
        self.assertEqual(
            set(self.catalog), set(self.manifest.supported_widgets) | native
        )
        self.assertTrue(set(self.manifest.supported_widgets) <= set(self.catalog))

        for widget_type in self.manifest.supported_widgets:
            with self.subTest(widget_type=widget_type):
                spec = ScreenSpec.from_dict(
                    {
                        "widgets": [
                            {
                                "type": widget_type,
                                "name": f"Verify_{widget_type}",
                                "x": 20,
                                "y": 20,
                                "width": 120,
                                "height": 44,
                            }
                        ]
                    }
                )
                validation = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
                self.assertTrue(validation.valid, msg=f"Unexpected errors: {validation.errors}")

                compiled = compile_screen(spec, target_version="V1R7C03SPC2")
                raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
                parsed = self.adapter.parse_screen_copy(raw)

                self.assertEqual(len(parsed.widgets), 1)
                self.assertEqual(parsed.widgets[0].class_name, self.catalog[widget_type]["class_name"])
                self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

    def test_styled_card_text_golden_fixture_and_solid_text_fill(self) -> None:
        fixture = REPO_ROOT / "tests" / "fixtures" / "V1R7C03SPC2" / "styled_card_text"
        fmts = load_dump_dir(fixture)
        raw = fmts["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(len(parsed.widgets), 2)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        # Sharp unbordered solid-background TextField stays a single native TextField (fillStyle=1 + backgroundColor),
        # while rounded/bordered text (e.g. badge_success) automatically lowers into RectItem frame + transparent TextField.
        badge_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "text",
                        "name": "SharpSolid",
                        "x": 10,
                        "y": 10,
                        "width": 90,
                        "height": 28,
                        "bg_color": "#107C10",
                        "color": "#FFFFFF",
                        "text": "运行中",
                    },
                    {
                        "type": "text",
                        "name": "BadgeRun",
                        "x": 120,
                        "y": 10,
                        "width": 90,
                        "height": 28,
                        "variant": "badge_success",
                        "text": "运行中",
                    },
                    {
                        "type": "text",
                        "name": "DashedTextBox",
                        "x": 230,
                        "y": 10,
                        "width": 120,
                        "height": 32,
                        "bg_color": "#1E293B",
                        "border_color": "#38BDF8",
                        "border_width": 2,
                        "border_style": "dashed",
                        "border_radius": 8,
                        "color": "#FFFFFF",
                        "text": "虚线框文本",
                    },
                ]
            }
        )
        compiled = compile_screen(badge_spec, target_version="V1R7C03SPC2")
        reparsed = self.adapter.parse_screen_copy(dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"])
        by_name = {w.object_name: w.prop_map() for w in reparsed.widgets}

        sharp = by_name["SharpSolid"]
        self.assertEqual(sharp["className"], "TextField")
        self.assertEqual(sharp["fillStyle"], 1)
        self.assertEqual(sharp["backgroundColor"].to_hex_rgba(), "#107C10")

        badge_frame = by_name["BadgeRun_Frame"]
        self.assertEqual(badge_frame["className"], "RectItem")
        self.assertEqual(badge_frame["xRadius"], 10)
        self.assertEqual(badge_frame["yRadius"], 10)
        self.assertEqual(badge_frame["backgroundColor"].to_hex_rgba(), "#107C10")
        self.assertEqual(badge_frame["penStyle"], 0)
        badge_inner = by_name["BadgeRun"]
        self.assertEqual(badge_inner["className"], "TextField")
        self.assertNotIn("fillStyle", badge_inner)
        self.assertIn("background-color: transparent;", badge_inner["styleSheet"])

        dashed_frame = by_name["DashedTextBox_Frame"]
        self.assertEqual(dashed_frame["className"], "RectItem")
        self.assertEqual(dashed_frame["penStyle"], 2)
        self.assertEqual(dashed_frame["penWidth"], 2)
        self.assertEqual(dashed_frame["xRadius"], 8)
        dashed_inner = by_name["DashedTextBox"]
        self.assertEqual(dashed_inner["pos"], (232.0, 12.0))
        self.assertEqual(dashed_inner["geometry"], (0.0, 0.0, 116.0, 28.0))
        self.assertIn("border: none;", dashed_inner["styleSheet"])

    def test_whole_screen_golden_roundtrip_and_compile(self) -> None:
        fixture = REPO_ROOT / "tests" / "fixtures" / "V1R7C03SPC2" / "whole_screen_copy"
        fmts = load_dump_dir(fixture)
        raw_info = fmts["InoTouchPad/ScreenContents/copyInfo"]
        raw_contents = fmts["InoTouchPad/ScreenContents/copy"]

        # Exact lossless round-trip of copyInfo (including QFont & screenPropertyData QBrush!)
        from itpeasy.qt.datastream import (
            encode_property_stream,
            parse_property_stream,
            write_qvariant_map,
        )

        info_map = self.adapter.parse_copy_info(raw_info)
        self.assertEqual(info_map["isCopyScreen"].value, True)
        self.assertEqual(write_qvariant_map(info_map, qt_major=5), raw_info)

        spd_raw = info_map["screenPropertyData"].value
        spd_props = parse_property_stream(spd_raw, qt_major=5)
        self.assertEqual(encode_property_stream(spd_props, qt_major=5), spd_raw)

        # Exact lossless round-trip of ScreenContents/copy
        parsed_contents = self.adapter.parse_screen_copy(raw_contents)
        self.assertEqual(self.adapter.encode_screen_copy(parsed_contents), raw_contents)

        # Compile demo screen as a whole screen (with custom dark_scada canvas background!)
        raw_spec = json.loads(DEMO_SCREEN_JSON.read_text(encoding="utf-8"))
        raw_spec["screen_name"] = "AI_Dark_Monitor"
        raw_spec["theme"] = "dark_scada"
        spec = ScreenSpec.from_dict(raw_spec)
        compiled = compile_screen(spec, paste_scope="whole_screen", target_version="V1R7C03SPC2")
        cmap = dict(compiled.clipboard_items)
        self.assertIn("InoTouchPad/ScreenTree/copy", cmap)
        self.assertIn("InoTouchPad/ScreenContents/copy", cmap)
        self.assertIn("InoTouchPad/ScreenContents/copyInfo", cmap)

        ci_parsed = self.adapter.parse_copy_info(cmap["InoTouchPad/ScreenContents/copyInfo"])
        self.assertEqual(ci_parsed["isCopyScreen"].value, True)
        spd_compiled = parse_property_stream(ci_parsed["screenPropertyData"].value, qt_major=5)
        bg_brush = {p.key: p.value for p in spd_compiled}["backgroundBrush"]
        self.assertEqual(bg_brush.color.to_hex_rgba(), "#0B1220")

    def test_validator_catches_errors_and_warnings(self) -> None:
        bad_spec = ScreenSpec.from_dict(
            {
                "dsl_version": "1.0",
                "canvas": {"width": 800, "height": 480},
                "widgets": [
                    {"type": "button", "name": "B1", "x": 10, "y": 10, "width": 30, "height": 24, "text": "小"},
                    {
                        "type": "button",
                        "name": "B2",
                        "x": 15,
                        "y": 15,
                        "width": 60,
                        "height": 44,
                        "text": "重叠",
                        "qss": "QPushButton { display: flex; }",
                    },
                    {"type": "text", "name": "Off", "x": 900, "y": 10, "width": 100, "height": 30, "text": "越界"},
                ],
            }
        )
        val = validate_screen(bad_spec, manifest=self.manifest, catalog=self.catalog)
        self.assertFalse(val.valid)
        err_codes = {e.code for e in val.errors}
        warn_codes = {w.code for w in val.warnings}
        self.assertIn("OUT_OF_CANVAS", err_codes)
        self.assertIn("SMALL_TOUCH_TARGET", warn_codes)
        self.assertIn("INTERACTIVE_OVERLAP", warn_codes)
        self.assertIn("UNSUPPORTED_QSS_PROPERTY", warn_codes)

    def test_strict_version_rejection_on_compile(self) -> None:
        spec = ScreenSpec.from_dict(
            {"widgets": [{"type": "text", "x": 10, "y": 10, "width": 100, "height": 30, "text": "Hi"}]}
        )
        with self.assertRaises(RuntimeError):
            compile_screen(spec, target_version="V9R9C99SPC1")

    def test_compile_dual_mode_navigation_widgets_and_whole_screen(self) -> None:
        from itpeasy.dsl.compiler import compile_widget_steps
        from itpeasy.profiles.V1R7C03SPC2.adapter import parse_block3_kv_pairs

        spec = ScreenSpec.from_dict(
            {
                "dsl_version": "1.1",
                "screen_name": "导航测试",
                "widgets": [
                    {
                        "type": "button",
                        "name": "BtnGoParams",
                        "x": 20,
                        "y": 20,
                        "width": 140,
                        "height": 44,
                        "text": "参数设定",
                        "navigate_to": "param_setting",
                    },
                    {
                        "type": "bit_button",
                        "name": "BitGoAlarm",
                        "x": 180,
                        "y": 20,
                        "width": 80,
                        "height": 44,
                        "navigate_to": "alarm_view",
                    },
                    {
                        "type": "bit_button",
                        "name": "BitEventGoHome",
                        "x": 280,
                        "y": 20,
                        "width": 80,
                        "height": 44,
                        "nav_mode": "event",
                        "events": [
                            {
                                "trigger": "click",
                                "actions": [{"type": "navigate", "target_screen": "main_monitor"}],
                            }
                        ],
                    },
                ],
            }
        )
        targets = {
            "main_monitor": (1, "主监控"),
            "param_setting": (2, "参数设定"),
            "alarm_view": (3, "报警记录"),
        }

        for scope, copy_fmt in (
            ("widgets", "InoTouchPad/Screen/copy"),
            ("whole_screen", "InoTouchPad/ScreenContents/copy"),
        ):
            compiled = compile_screen(
                spec,
                paste_scope=scope,
                target_version="V1R7C03SPC2",
                screen_targets=targets,
            )
            cmap = dict(compiled.clipboard_items)
            parsed = self.adapter.parse_screen_copy(cmap[copy_fmt])
            self.assertEqual(self.adapter.encode_screen_copy(parsed), cmap[copy_fmt])
            self.assertEqual(len(parsed.events), 2)
            self.assertEqual(parsed.events[0].signal, "pressed()")
            self.assertEqual(parsed.events[0].function_name, "ActivateScreen")
            self.assertEqual(parsed.events[0].args_expr, "(参数设定#2%2)")
            self.assertEqual(parsed.events[1].signal, "clicked()")
            self.assertEqual(parsed.events[1].args_expr, "(主监控#1%2)")

            bit_builtin = parsed.widgets[1].prop_map()
            self.assertEqual(bit_builtin["writeTagMode"], 5)
            self.assertEqual(bit_builtin["activeScreenId"], 3)

            bit_event = parsed.widgets[2].prop_map()
            self.assertNotIn("activeScreenId", bit_event)

            assert isinstance(parsed.block3.value, (bytes, bytearray))
            b3_pairs = parse_block3_kv_pairs(parsed.block3.value)
            self.assertEqual(len(b3_pairs), 3)

        steps = compile_widget_steps(
            spec,
            paste_scope="widgets",
            target_version="V1R7C03SPC2",
            screen_targets=targets,
        )
        p0 = self.adapter.parse_screen_copy(dict(steps.per_widget_items[0])["InoTouchPad/Screen/copy"])
        p1 = self.adapter.parse_screen_copy(dict(steps.per_widget_items[1])["InoTouchPad/Screen/copy"])
        self.assertEqual(len(p0.events), 1)
        self.assertEqual(len(p1.events), 0)
        self.assertEqual(p1.widgets[0].prop_map()["activeScreenId"], 3)

    def test_screen_in_screen_and_keyboard_project_kinds(self) -> None:
        import struct

        from itpeasy.dsl.compiler import compile_project
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.dsl.validator import validate_project
        from itpeasy.qt.datastream import parse_property_stream, read_qstring

        proj = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "home",
                        "widgets": [
                            {"type": "text", "name": "Lbl", "x": 8, "y": 8, "width": 120, "height": 30, "text": "首页"}
                        ],
                    }
                ],
                "screen_in_screens": [
                    {
                        "screen_key": "embed",
                        "screen_id": 20,
                        "canvas": {"width": 400, "height": 480},
                        "widgets": [
                            {"type": "rect", "name": "EmbedBg", "x": 0, "y": 0, "width": 400, "height": 480}
                        ],
                    }
                ],
                "keyboards": [
                    {
                        "screen_key": "keypad",
                        "screen_id": 30,
                        "widgets": [],
                    }
                ],
            }
        )
        val, compiled_map = compile_project(proj, target_version="V1R7C03SPC2")
        self.assertTrue(val.valid, msg=f"Errors: {val.errors}")
        self.assertEqual(val.warnings, [])
        self.assertEqual(set(compiled_map), {"home", "embed", "keypad"})

        for key, expected_flag in (("embed", 0), ("keypad", 3)):
            items = dict(compiled_map[key].clipboard_items)
            tree = items["InoTouchPad/ScreenTree/copy"]
            self.assertEqual(struct.unpack_from(">i", tree, 0)[0], 20 if key == "embed" else 30)
            _name, pos = read_qstring(tree, 4)
            self.assertEqual(struct.unpack_from(">i", tree, pos)[0], expected_flag)
            info = self.adapter.parse_copy_info(items["InoTouchPad/ScreenContents/copyInfo"])
            spd = parse_property_stream(info["screenPropertyData"].value)
            keys = [p.key for p in spd]
            if key == "embed":
                self.assertEqual(
                    keys,
                    ["zMaxValue", "zMinValue", "sceneRect", "backgroundBrush"],
                )
                self.assertEqual(spd[3].qtype, 67)
            else:
                self.assertEqual(keys, ["zMaxValue", "zMinValue"])

        # Empty keyboard screens are valid; empty normal screens are still not.
        keyboard_only = ProjectSpec.from_dict(
            {
                "screens": [{"screen_key": "home", "widgets": [{"type": "text", "name": "L", "x": 1, "y": 1, "width": 10, "height": 10, "text": "x"}]}],
                "keyboards": [{"screen_key": "pad", "widgets": []}],
            }
        )
        self.assertTrue(validate_project(keyboard_only, manifest=self.manifest, catalog=self.catalog).valid)

        empty_normal = ProjectSpec.from_dict(
            {"screens": [{"screen_key": "home", "widgets": []}]}
        )
        empty_val = validate_project(empty_normal, manifest=self.manifest, catalog=self.catalog)
        self.assertIn("EMPTY_SCREEN", {e.code for e in empty_val.errors})

    def test_project_validation_and_demo_multi_screen_compile(self) -> None:
        from itpeasy.dsl.compiler import compile_project
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.dsl.validator import validate_project

        demo_path = REPO_ROOT / "examples" / "demo_multi_screen_project.json"
        proj = ProjectSpec.from_dict(json.loads(demo_path.read_text(encoding="utf-8")))
        val, compiled_map = compile_project(proj, target_version="V1R7C03SPC2")
        self.assertTrue(val.valid, msg=f"Errors: {val.errors}")
        self.assertEqual(len(val.warnings), 0, msg=f"Warnings: {val.warnings}")
        self.assertEqual(set(compiled_map.keys()), {"main_monitor", "param_setting", "io_diag"})

        # Broken target + unreachable screen + duplicate key checks
        bad_proj = ProjectSpec.from_dict(
            {
                "start_screen": "home",
                "screens": [
                    {
                        "screen_key": "home",
                        "widgets": [
                            {
                                "type": "button",
                                "name": "BadNav",
                                "x": 10,
                                "y": 10,
                                "width": 120,
                                "height": 44,
                                "text": "跳转",
                                "navigate_to": "nonexistent_page",
                            }
                        ],
                    },
                    {
                        "screen_key": "orphan",
                        "widgets": [
                            {"type": "text", "name": "Lbl", "x": 10, "y": 10, "width": 100, "height": 30, "text": "孤立"}
                        ],
                    },
                ],
            }
        )
        bad_val = validate_project(bad_proj, manifest=self.manifest, catalog=self.catalog)
        self.assertFalse(bad_val.valid)
        self.assertIn("BROKEN_NAV_TARGET", {e.code for e in bad_val.errors})
        self.assertIn("UNREACHABLE_SCREEN", {w.code for w in bad_val.warnings})

    def test_template_popup_and_popup_events_compile_and_project_validation(self) -> None:
        import struct
        from itpeasy.dsl.compiler import compile_project
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.dsl.validator import validate_project
        from itpeasy.profiles.V1R7C03SPC2.adapter import parse_block3_kv_pairs
        from itpeasy.qt.datastream import parse_property_stream, read_qstring

        demo_tpl_path = REPO_ROOT / "examples" / "demo_template_and_popup_project.json"
        proj = ProjectSpec.from_dict(json.loads(demo_tpl_path.read_text(encoding="utf-8")))
        val, compiled_map = compile_project(proj, target_version="V1R7C03SPC2")
        self.assertTrue(val.valid, msg=f"Errors: {val.errors}")
        self.assertEqual(len(val.warnings), 0, msg=f"Warnings: {val.warnings}")
        self.assertEqual(
            set(compiled_map.keys()),
            {"main_chrome", "confirm_reset", "main_monitor", "param_setting"},
        )

        # Verify template screen metadata (type_flag=2, id=40001, z=-65536..-65535, events)
        tpl_cmap = dict(compiled_map["main_chrome"].clipboard_items)
        tpl_tree = tpl_cmap["InoTouchPad/ScreenTree/copy"]
        self.assertEqual(struct.unpack_from(">i", tpl_tree, 0)[0], 40001)
        _, pos = read_qstring(tpl_tree, 4)
        self.assertEqual(struct.unpack_from(">i", tpl_tree, pos)[0], 2)
        tpl_ci = self.adapter.parse_copy_info(tpl_cmap["InoTouchPad/ScreenContents/copyInfo"])
        tpl_spd = {p.key: p.value for p in parse_property_stream(tpl_ci["screenPropertyData"].value)}
        self.assertEqual(tpl_spd["zMinValue"], -65536.0)
        self.assertEqual(tpl_spd["zMaxValue"], -65535.0)
        tpl_contents = self.adapter.parse_screen_copy(tpl_cmap["InoTouchPad/ScreenContents/copy"])
        self.assertEqual(
            [(e.function_name, e.args_expr) for e in tpl_contents.events],
            [
                ("ActivateScreen", "(模板主监控#1%2)"),
                ("ActivateScreen", "(模板工艺设定#2%2)"),
                ("ActivatePreviousScreen", "()"),
                ("ShowPopup", "(清零确认弹窗#1%2,-1,-1)"),
            ],
        )

        # Verify popup screen metadata (type_flag=1, sceneRect=480x260, isTitleEnabled=True, HidePopup & HideAllPopups)
        pop_cmap = dict(compiled_map["confirm_reset"].clipboard_items)
        pop_tree = pop_cmap["InoTouchPad/ScreenTree/copy"]
        _, ppos = read_qstring(pop_tree, 4)
        self.assertEqual(struct.unpack_from(">i", pop_tree, ppos)[0], 1)
        pop_ci = self.adapter.parse_copy_info(pop_cmap["InoTouchPad/ScreenContents/copyInfo"])
        self.assertEqual(pop_ci["deviceScreenSize"].value, (1024, 768))
        pop_spd = {p.key: p.value for p in parse_property_stream(pop_ci["screenPropertyData"].value)}
        self.assertEqual(pop_spd["sceneRect"], (0.0, 0.0, 480.0, 260.0))
        self.assertEqual(pop_spd["isTitleEnabled"], True)
        pop_contents = self.adapter.parse_screen_copy(pop_cmap["InoTouchPad/ScreenContents/copy"])
        self.assertEqual(pop_contents.canvas_width, 480.0)
        self.assertEqual(pop_contents.canvas_height, 260.0)
        self.assertEqual(
            [(e.function_name, e.args_expr) for e in pop_contents.events],
            [("HidePopup", "(清零确认弹窗#1%2)"), ("HideAllPopups", "()")],
        )
        assert isinstance(pop_contents.block3.value, (bytes, bytearray))
        self.assertIn("NULL, '1', NULL", parse_block3_kv_pairs(pop_contents.block3.value)[0][0])

        # Verify normal screen bound to template (-40001)
        main_cmap = dict(compiled_map["main_monitor"].clipboard_items)
        main_ci = self.adapter.parse_copy_info(main_cmap["InoTouchPad/ScreenContents/copyInfo"])
        main_spd = {p.key: p.value for p in parse_property_stream(main_ci["screenPropertyData"].value)}
        self.assertEqual(main_spd["templateIds"], ["-40001"])
        self.assertEqual(main_ci["templateScreenInfo"].value[0].value["Id"].value, -40001)

        # Broken template & popup refs must fail validation
        bad_tpl_proj = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "s1",
                        "templates": ["missing_tpl"],
                        "widgets": [
                            {
                                "type": "button",
                                "name": "BPop",
                                "x": 10,
                                "y": 10,
                                "width": 120,
                                "height": 44,
                                "text": "弹窗",
                                "open_popup": "missing_pop",
                            }
                        ],
                    }
                ]
            }
        )
        bad_res = validate_project(bad_tpl_proj, manifest=self.manifest, catalog=self.catalog)
        self.assertFalse(bad_res.valid)
        bad_codes = {e.code for e in bad_res.errors}
        self.assertIn("BROKEN_TEMPLATE_REF", bad_codes)
        self.assertIn("BROKEN_POPUP_TARGET", bad_codes)

    def test_empty_project_name_uses_generic_default(self) -> None:
        from itpeasy.dsl.compiler import compile_project, compile_screen
        from itpeasy.dsl.models import ProjectSpec, ScreenSpec

        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "text", "name": "LblA", "x": 20, "y": 20, "width": 160, "height": 40, "text": "测试"}
                ]
            }
        )
        self.assertEqual(spec.project_name, "")
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        cmap = dict(compiled.clipboard_items)
        self.assertEqual(cmap["InoTouchPad/Screen/projectName"], b"itpeasy_project")
        parsed = self.adapter.parse_screen_copy(cmap["InoTouchPad/Screen/copy"])
        assert parsed.xml_meta is not None
        self.assertEqual(parsed.xml_meta.project, "itpeasy_project")

        proj = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "main",
                        "screen_name": "主画面",
                        "widgets": [
                            {"type": "text", "name": "LblM", "x": 20, "y": 20, "width": 160, "height": 40, "text": "主页"}
                        ],
                    }
                ]
            }
        )
        self.assertEqual(proj.project_name, "")
        val, compiled_map = compile_project(proj, target_version="V1R7C03SPC2")
        self.assertTrue(val.valid)
        whole_parsed = self.adapter.parse_screen_copy(
            dict(compiled_map["main"].clipboard_items)["InoTouchPad/ScreenContents/copy"]
        )
        assert whole_parsed.xml_meta is not None
        self.assertEqual(whole_parsed.xml_meta.project, "itpeasy_project")

    def test_transparent_shape_multiline_xml_and_qss_padding(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "rect",
                        "name": "TransparentBox",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 60,
                        "bg_color": "transparent",
                        "border_color": "#0F6A80",
                        "border_width": 2,
                        "border_radius": 0,
                    },
                    {
                        "type": "text",
                        "name": "MultiLineLbl",
                        "x": 20,
                        "y": 100,
                        "width": 180,
                        "height": 50,
                        "text": "基础张力\nN/m",
                        "align": "center",
                    },
                    {
                        "type": "number_field",
                        "name": "PaddedNum",
                        "x": 220,
                        "y": 100,
                        "width": 120,
                        "height": 34,
                        "text": "320",
                        "align": "right",
                    },
                    {
                        "type": "button",
                        "name": "FlatTab",
                        "x": 20,
                        "y": 180,
                        "width": 120,
                        "height": 48,
                        "text": "参数设定",
                        "bg_color": "transparent",
                        "border_color": "transparent",
                        "border_width": 0,
                        "border_radius": 0,
                        "align": "left",
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        parsed = self.adapter.parse_screen_copy(dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"])
        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}

        # Transparent rect emits fillStyle=0, no backgroundColor, and no drawShape=1 when radius=0
        tbox = by_name["TransparentBox"]
        self.assertEqual(tbox["fillStyle"], 0)
        self.assertNotIn("backgroundColor", tbox)
        self.assertNotIn("drawShape", tbox)

        # Multiline TextField preserves newline as &#10; in <i18n> XML
        assert parsed.xml_meta is not None
        self.assertIn("基础张力&#10;N/m", parsed.xml_meta.raw_xml)

        # number_field gets padding and transparent left-aligned button gets transparent bg + border: none + text-align
        self.assertIn("padding: 0px 8px;", by_name["PaddedNum"]["styleSheet"])
        flat_qss = by_name["FlatTab"]["styleSheet"]
        self.assertIn("background-color: transparent;", flat_qss)
        self.assertIn("border: none;", flat_qss)
        self.assertIn("text-align: left;", flat_qss)


    def test_recovered_property_schema_is_exposed_by_catalog(self) -> None:
        meta = self.catalog["number_field"]
        self.assertEqual(meta["class_name"], "NumberIOField")
        self.assertIn("AbstractShapeItem", meta["class_chain"])
        props = meta["properties"]
        self.assertEqual(len(props), 65)
        self.assertEqual(props["editMode"]["type"], "EditMode")
        self.assertEqual(props["editMode"]["qtype"], 2)
        self.assertEqual(props["decimals"]["type"], "int")
        self.assertEqual(props["upperLimitColor"]["type"], "QColor")
        self.assertEqual(
            meta["enums"]["EditMode"], {"Input": 0, "InOutput": 1, "Output": 2}
        )
        # Fields declared only in moc metadata (never seen in any clipboard sample)
        self.assertIn("direction", self.catalog["text"]["properties"])
        self.assertIn("offsetSpeed", self.catalog["text"]["properties"])

    def test_recovered_method_schema_is_exposed_by_catalog(self) -> None:
        # Events/signals recovered from the Qt 4 moc method tables: signatures
        # keep their argument types (Qt 4 stores types inside the signature
        # string, not a metatype id array), signals carry is_signal, and the
        # catalog merges the whole superclass chain.
        button = self.catalog["button"]
        signals = [m["signature"] for m in button["methods"] if m["is_signal"]]
        self.assertIn("clicked()", signals)
        self.assertIn("pressed()", signals)
        self.assertIn("toggled(bool)", signals)
        self.assertGreater(button["signal_count"], 0)
        inherited = [
            m["signature"]
            for m in button["methods"]
            if m["is_signal"] and m["declared_in"] == "AbstractItem"
        ]
        self.assertIn("activate()", inherited)

        by_signature = {m["signature"]: m for m in button["methods"]}
        self.assertEqual(by_signature["toggled(bool)"]["args"], ["bool"])
        self.assertEqual(
            by_signature["slot_tagIdChanged(QVariant,int,int)"]["args"],
            ["QVariant", "int", "int"],
        )

        # Screen switching ships as a real signal on BitButton, matching the
        # writeTagMode/activeScreenId clipboard protocol evidence.
        bit_signals = [
            m["signature"]
            for m in self.catalog["bit_button"]["methods"]
            if m["is_signal"]
        ]
        self.assertIn("setScreen()", bit_signals)
        self.assertIn("signal_MousePressedState(int)", bit_signals)

        # Property qtype ids packed into the moc flags high byte match the
        # QMetaType mapping (9205/9205 consistent across the full inventory).
        props = self.catalog["number_field"]["properties"]
        self.assertEqual(props["upperLimitColor"]["qtype_id"], 67)
        self.assertEqual(props["decimals"]["qtype_id"], 2)

    def test_extra_enum_name_compiles_to_integer(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "name": "NumMode",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 36,
                        "text": "0",
                        "extra": {"editMode": "Output", "showMode": "BCD"},
                    }
                ]
            }
        )
        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(val.valid, msg=f"Unexpected errors: {val.errors}")

        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        props = {w.object_name: w for w in parsed.widgets}["NumMode"].prop_map()
        self.assertEqual(props["editMode"], 2)
        self.assertEqual(props["showMode"], 3)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

    def test_validator_flags_unknown_property_and_bad_enum(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 36,
                        "extra": {"bogusKey": 1, "editMode": "Nope"},
                    }
                ]
            }
        )
        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertIn("UNKNOWN_ENUM_VALUE", {issue.code for issue in val.errors})
        self.assertIn("UNKNOWN_PROPERTY", {issue.code for issue in val.warnings})

    def test_screen_events_native_action_dsl_roundtrip(self) -> None:
        raw = {
            "screen_name": "事件画面",
            "widgets": [],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "load_1",
                            "args": "()",
                            "signal": "loaded()",
                        }
                    ],
                },
                {
                    "trigger": "click",
                    "actions": [
                        {"type": "navigate", "target_screen": "目标", "screen_id": 2}
                    ],
                },
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "imagesScan",
                            "args": None,
                            "signal": "loaded()",
                        }
                    ],
                },
            ],
        }
        spec = ScreenSpec.from_dict(raw)
        native = spec.screen_events[0].actions[0]
        self.assertEqual(
            (native.slot, native.args, native.signal), ("load_1", "()", "loaded()")
        )
        self.assertEqual(spec.screen_events[0].signal, "loaded()")
        self.assertIsNone(spec.screen_events[2].actions[0].args)

        again = ScreenSpec.from_dict(spec.to_dict())
        self.assertEqual(again.screen_events, spec.screen_events)
        self.assertEqual(again.screen_events[0].signal, "loaded()")
        self.assertIsNone(again.screen_events[2].actions[0].args)
        self.assertEqual(spec.to_dict()["screen_events"][0]["actions"][0]["slot"], "load_1")

    def test_authored_data_record_actions_compile_without_raw_args(self) -> None:
        raw = {
            "screen_name": "配方事件",
            "widgets": [],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "load_data_record",
                            "params": {
                                "items": [
                                    {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                                    {"kind": "ref", "name": "status", "id": 20, "namespace": 1},
                                ]
                            },
                        },
                        {
                            "type": "save_data_record",
                            "params": {
                                "items": [
                                    {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                                    {"kind": "ref", "name": "count", "id": 27, "namespace": 1},
                                    {"kind": "ref", "name": "status", "id": 20, "namespace": 1},
                                    {"kind": "literal", "value": "1"},
                                    {"kind": "literal", "value": "0"},
                                ]
                            },
                        },
                        {
                            "type": "delete_data_record",
                            "params": {
                                "items": [
                                    {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3}
                                ]
                            },
                        },
                        {
                            "type": "get_password",
                            "params": {"tag": "变量_6", "tag_id": 3, "namespace": 1},
                        },
                        {
                            "type": "invert_bit",
                            "params": {"tag": "BitIndicator", "tag_id": 2, "namespace": 1},
                        },
                        {
                            "type": "activate_screen_by_number",
                            "params": {"tag": "参数窗口变量", "tag_id": 22, "namespace": 1},
                        },
                        {
                            "type": "alarm_view_acknowledge_alarm",
                            "params": {"widget": "报警视图_1", "widget_id": 100001},
                        },
                        {
                            "type": "decrease_value",
                            "params": {"placeholder": True, "delta": 1, "flag": 0},
                        },
                    ],
                }
            ],
        }
        spec = ScreenSpec.from_dict(raw)
        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertFalse(val.errors, val.errors)
        compiled = compile_screen(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            registry=self.registry,
        )
        cmap = dict(compiled.clipboard_items)
        parsed = self.adapter.parse_screen_copy(cmap["InoTouchPad/ScreenContents/copy"])
        self.assertEqual(
            [(event.function_name, event.args_expr) for event in parsed.events],
            [
                ("LoadDataRecord", "(配方_1#1%3,status#20%1)"),
                ("SaveDataRecord", "(配方_1#1%3,count#27%1,status#20%1,1,0)"),
                ("DeleteDataRecord", "(配方_1#1%3)"),
                ("GetPassword", "(变量_6#3%1)"),
                ("InvertBit", "(BitIndicator#2%1)"),
                ("ActivateScreenByNumber", "(参数窗口变量#22%1)"),
                ("AlarmViewAcknowledgeAlarm", "(报警视图_1#100001%6)"),
                ("DecreaseValue", "(<No value>,1,0)"),
            ],
        )
        assembled = [
            w for w in compiled.validation.warnings if w.code == "SEMANTIC_ACTION_ARGS_ASSEMBLED"
        ]
        self.assertEqual(len(assembled), 8)

    def test_semantic_script_and_variable_actions_dsl_roundtrip(self) -> None:
        raw = {
            "screen_name": "语义事件",
            "widgets": [],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "run_script",
                            "slot": "load_1",
                            "args": "()",
                            "signal": "loaded()",
                            "params": {"script": "load_1"},
                        },
                        {
                            "type": "set_value",
                            "slot": "SetValue",
                            "args": "(变量_1#1%1,150)",
                            "signal": "loaded()",
                            "params": {
                                "tag": "变量_1",
                                "tag_id": 1,
                                "namespace": 1,
                                "value": "150",
                            },
                        },
                        {
                            "type": "set_bit_in_tag",
                            "slot": "SetBitInTag",
                            "args": "(D 0#1%1,1)",
                            "signal": "loaded()",
                            "params": {
                                "tag": "D 0",
                                "tag_id": 1,
                                "namespace": 1,
                                "bit": 1,
                            },
                        },
                        {
                            "type": "random",
                            "slot": "Random",
                            "args": "(D 5#6%1)",
                            "signal": "loaded()",
                            "params": {"tag": "D 5", "tag_id": 6, "namespace": 1},
                        },
                    ],
                }
            ],
        }
        spec = ScreenSpec.from_dict(raw)
        again = ScreenSpec.from_dict(spec.to_dict())
        self.assertEqual(again.screen_events, spec.screen_events)
        payload = spec.to_dict()["screen_events"][0]["actions"]
        self.assertEqual(payload[0]["type"], "run_script")
        self.assertEqual(payload[0]["params"], {"script": "load_1"})
        self.assertEqual(payload[1]["args"], "(变量_1#1%1,150)")
        self.assertEqual(payload[2]["params"]["bit"], 1)
        self.assertEqual(payload[3]["params"], {"tag": "D 5", "tag_id": 6, "namespace": 1})

        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(
            val.valid, msg="\n".join(f"{e.code}: {e.message}" for e in val.errors)
        )

    def test_screen_show_template_and_title_dsl_roundtrip(self) -> None:
        base = {"screen_name": "弹窗_1", "screen_kind": "popup", "widgets": []}

        # Absent keys stay ``None`` but still serialize as explicit JSON nulls:
        # the rebuild contract reads the keys, not the dataclass.
        plain = ScreenSpec.from_dict(base)
        self.assertIsNone(plain.show_template)
        self.assertIsNone(plain.title)
        self.assertIsNone(plain.to_dict()["show_template"])
        self.assertIsNone(plain.to_dict()["title"])

        for value in (False, True):
            spec = ScreenSpec.from_dict(
                {**base, "show_template": value, "title": "自定义标题"}
            )
            self.assertIs(spec.show_template, value)
            self.assertEqual(spec.title, "自定义标题")
            payload = spec.to_dict()
            self.assertIs(payload["show_template"], value)
            self.assertEqual(payload["title"], "自定义标题")
            again = ScreenSpec.from_dict(payload)
            self.assertIs(again.show_template, value)
            self.assertEqual(again.title, "自定义标题")

        # Non-bool / non-string values are parse errors, never coerced.
        for bad in ("false", 1, 0, []):
            with self.assertRaises(ValueError):
                ScreenSpec.from_dict({**base, "show_template": bad})
        for bad in (123, True, []):
            with self.assertRaises(ValueError):
                ScreenSpec.from_dict({**base, "title": bad})

    def test_validator_screen_show_template_and_title_types(self) -> None:
        widget = {
            "type": "text",
            "name": "Tx",
            "x": 10,
            "y": 10,
            "width": 120,
            "height": 30,
            "text": "ok",
        }
        valid = ScreenSpec.from_dict(
            {
                "widgets": [widget],
                "screen_kind": "popup",
                "show_template": False,
                "title": "自定义标题",
            }
        )
        val = validate_screen(valid, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(
            val.valid, msg="\n".join(f"{e.code}: {e.message}" for e in val.errors)
        )
        self.assertTrue(
            validate_screen(
                ScreenSpec.from_dict({"widgets": [widget]}),
                manifest=self.manifest,
                catalog=self.catalog,
            ).valid
        )

        # ``from_dict`` rejects these at parse time, so exercise the validator
        # with programmatically built specs too (compiler/bridge consumers).
        bad_show = ScreenSpec.from_dict({"widgets": [widget]})
        bad_show.show_template = "false"  # type: ignore[assignment]
        show_codes = {
            issue.code
            for issue in validate_screen(
                bad_show, manifest=self.manifest, catalog=self.catalog
            ).errors
        }
        self.assertIn("INVALID_SHOW_TEMPLATE_TYPE", show_codes)

        bad_title = ScreenSpec.from_dict({"widgets": [widget]})
        bad_title.title = 123  # type: ignore[assignment]
        title_codes = {
            issue.code
            for issue in validate_screen(
                bad_title, manifest=self.manifest, catalog=self.catalog
            ).errors
        }
        self.assertIn("INVALID_TITLE_TYPE", title_codes)

    def test_validator_accepts_native_screen_events_and_reports_bad_shape(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [],
                "screen_events": [
                    {
                        "trigger": "loaded()",
                        "actions": [
                            {"type": "native", "slot": "load_1", "args": "()"},
                            {
                                "type": "native",
                                "slot": "imagesScan",
                                "args": None,
                                "signal": "loaded()",
                            },
                        ],
                    }
                ],
            }
        )
        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(
            val.valid, msg="\n".join(f"{e.code}: {e.message}" for e in val.errors)
        )

        bad = ScreenSpec.from_dict(
            {
                "widgets": [],
                "screen_events": [
                    {
                        "trigger": "loaded()",
                        "actions": [{"type": "native", "slot": "", "args": "()"}],
                    },
                    {
                        "trigger": "timeout()",
                        "actions": [
                            {"type": "navigate", "target_screen": "x", "screen_id": 1}
                        ],
                    },
                ],
            }
        )
        bad_val = validate_screen(bad, manifest=self.manifest, catalog=self.catalog)
        codes = {issue.code for issue in bad_val.errors}
        self.assertIn("NATIVE_ACTION_MISSING_SLOT", codes)
        self.assertIn("INVALID_EVENT_TRIGGER", codes)
        self.assertNotIn("EMPTY_SCREEN", codes)

    def test_screen_event_navigation_counts_for_reachability(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.dsl.validator import validate_project

        def _screen(key: str, target: str) -> dict:
            return {
                "screen_key": key,
                "widgets": [],
                "screen_events": [
                    {
                        "trigger": "loaded()",
                        "actions": [
                            {"type": "navigate", "target_screen": target}
                        ],
                    }
                ],
            }

        project = ProjectSpec.from_dict(
            {"screens": [_screen("a", "b"), _screen("b", "a")]}
        )
        validation = validate_project(
            project, manifest=self.manifest, catalog=self.catalog
        )
        self.assertNotIn(
            "UNREACHABLE_SCREEN", {w.code for w in validation.warnings}
        )

    def test_extra_type_mismatch_and_color_conversion(self) -> None:
        bad_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 36,
                        "extra": {"decimals": "2"},
                    }
                ]
            }
        )
        bad_val = validate_screen(bad_spec, manifest=self.manifest, catalog=self.catalog)
        self.assertIn("PROPERTY_TYPE_MISMATCH", {issue.code for issue in bad_val.errors})

        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "name": "NumColor",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 36,
                        "extra": {"upperLimitColor": "#112233"},
                    }
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        prop = {w.object_name: w for w in parsed.widgets}["NumColor"].prop_map()
        self.assertEqual(prop["upperLimitColor"].to_hex_rgba(), "#112233")
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

    def test_text_field_emits_i18n_fonts_with_pixel_size_and_bold(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "text",
                        "name": "T12Normal",
                        "x": 20,
                        "y": 20,
                        "width": 140,
                        "height": 32,
                        "text": "12px常规",
                        "font_size": 12,
                        "bold": False,
                    },
                    {
                        "type": "text",
                        "name": "T32Bold",
                        "x": 20,
                        "y": 70,
                        "width": 180,
                        "height": 48,
                        "text": "32px粗体",
                        "font_size": 32,
                        "bold": True,
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}
        expected_cases = (
            ("T12Normal", 12, False, 50),
            ("T32Bold", 32, True, 75),
        )
        for name, pixel_size, bold, expected_weight in expected_cases:
            pmap = by_name[name]
            expected_font = QFontValue.make(pixel_size=pixel_size, bold=bold)
            self.assertEqual(pmap["font"], expected_font)
            self.assertEqual(expected_font.raw_tail[15], expected_weight)
            decoded_i18n = decode_i18n_fonts(pmap["i18nFonts"])
            self.assertEqual(tuple(decoded_i18n.keys()), DEFAULT_I18N_FONT_LOCALES)
            for locale in DEFAULT_I18N_FONT_LOCALES:
                self.assertEqual(decoded_i18n[locale], expected_font)

    def test_button_and_bit_button_emit_i18n_fonts_and_status_data(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "button",
                        "name": "Btn24Bold",
                        "x": 20,
                        "y": 20,
                        "width": 160,
                        "height": 48,
                        "text": "24px Bold",
                        "font_size": 24,
                        "bold": True,
                    },
                    {
                        "type": "bit_button",
                        "name": "BitSwitch",
                        "x": 20,
                        "y": 90,
                        "width": 160,
                        "height": 48,
                        "text": "运行开关",
                        "color": "#FFFFFF",
                        "bg_color": "#059669",
                        "font_size": 18,
                        "bold": True,
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}
        btn_pmap = by_name["Btn24Bold"]
        expected_btn_font = QFontValue.make(pixel_size=24, bold=True)
        self.assertEqual(btn_pmap["font"], expected_btn_font)
        self.assertEqual(
            decode_i18n_fonts(btn_pmap["i18nFonts"]),
            {loc: expected_btn_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )

        bit_pmap = by_name["BitSwitch"]
        expected_bit_font = QFontValue.make(pixel_size=18, bold=True)
        self.assertEqual(bit_pmap["font"], expected_bit_font)
        self.assertEqual(
            decode_i18n_fonts(bit_pmap["i18nFonts"]),
            {loc: expected_bit_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )
        status = decode_status_data(bit_pmap["statusData"])
        self.assertEqual(len(status.entries), 2)
        for entry in status.entries:
            self.assertEqual(entry.text, "运行开关")
            self.assertEqual(entry.fg_color.to_hex_rgba(), "#FFFFFF")
            self.assertEqual(entry.bg_color.to_hex_rgba(), "#059669")

    def test_number_and_string_fields_emit_i18n_fonts_and_max_length(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "name": "Num24Bold",
                        "x": 20,
                        "y": 20,
                        "width": 180,
                        "height": 48,
                        "text": "123.45",
                        "font_size": 24,
                        "bold": True,
                        "max_length": 6,
                        "decimals": 2,
                        "align": "right",
                    },
                    {
                        "type": "string_field",
                        "name": "Str18Bold",
                        "x": 20,
                        "y": 84,
                        "width": 180,
                        "height": 48,
                        "text": "IGNORED",
                        "font_size": 18,
                        "bold": True,
                        "max_length": 12,
                        "align": "left",
                        "bg_color": "transparent",
                    },
                    {
                        "type": "string_field",
                        "name": "StrPlain",
                        "x": 20,
                        "y": 148,
                        "width": 180,
                        "height": 48,
                        "text": "运行配方A",
                        "font_size": 16,
                        "bold": False,
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}

        num_pmap = by_name["Num24Bold"]
        expected_num_font = QFontValue.make(pixel_size=24, bold=True)
        self.assertEqual(num_pmap["font"], expected_num_font)
        self.assertEqual(
            decode_i18n_fonts(num_pmap["i18nFonts"]),
            {loc: expected_num_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )
        self.assertEqual(num_pmap["maxLength"], 6)
        self.assertEqual(num_pmap["decimals"], 2)
        self.assertEqual(num_pmap["alignment"], 130)
        self.assertIn("QSSLineEdit", num_pmap["styleSheet"])

        str_pmap = by_name["Str18Bold"]
        expected_str_font = QFontValue.make(pixel_size=18, bold=True)
        self.assertEqual(str_pmap["font"], expected_str_font)
        self.assertEqual(
            decode_i18n_fonts(str_pmap["i18nFonts"]),
            {loc: expected_str_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )
        self.assertEqual(str_pmap["maxLength"], 12)
        self.assertEqual(str_pmap["alignment"], 129)
        self.assertIn("background-color: transparent;", str_pmap["styleSheet"])
        self.assertNotIn("fillStyle", str_pmap)

        plain_pmap = by_name["StrPlain"]
        expected_plain_font = QFontValue.make(pixel_size=16, bold=False)
        self.assertNotIn("maxLength", plain_pmap)
        self.assertEqual(plain_pmap["text"], "运行配方A")
        self.assertEqual(plain_pmap["font"], expected_plain_font)
        self.assertEqual(
            decode_i18n_fonts(plain_pmap["i18nFonts"]),
            {loc: expected_plain_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )

    def test_padded_text_number_and_string_fields_lower_to_frame_plus_inset_widget(self) -> None:
        # 1) Boxed padded widgets lower into RectItem frame + inset transparent borderless widget
        padded_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "number_field",
                        "name": "PadNumSym",
                        "x": 40,
                        "y": 40,
                        "width": 212,
                        "height": 52,
                        "text": "000.00",
                        "max_length": 6,
                        "decimals": 2,
                        "tag_id": 101,
                        "align": "left",
                        "padding_x": 16,
                        "font_size": 16,
                        "bold": True,
                        "color": "#FFFFFF",
                        "bg_color": "#1E293B",
                        "border_color": "#38BDF8",
                        "border_width": 2,
                        "border_radius": 8,
                    },
                    {
                        "type": "number_field",
                        "name": "PadNumRight",
                        "x": 280,
                        "y": 40,
                        "width": 212,
                        "height": 52,
                        "text": "000.00",
                        "max_length": 6,
                        "decimals": 2,
                        "tag_id": 102,
                        "align": "right",
                        "padding_right": 20,
                        "font_size": 16,
                        "bold": True,
                        "color": "#FEF08A",
                        "bg_color": "#1E293B",
                        "border_color": "#F59E0B",
                        "border_width": 2,
                        "border_radius": 12,
                    },
                    {
                        "type": "string_field",
                        "name": "PadStr",
                        "x": 40,
                        "y": 110,
                        "width": 212,
                        "height": 52,
                        "text": "运行配方A",
                        "max_length": 12,
                        "tag_id": 103,
                        "align": "left",
                        "padding_x": 16,
                        "font_size": 16,
                        "bold": True,
                        "color": "#16232E",
                        "bg_color": "#F8FAFC",
                        "border_color": "#94A3B8",
                        "border_width": 1,
                        "border_radius": 8,
                    },
                    {
                        "type": "text",
                        "name": "PadTxt",
                        "x": 280,
                        "y": 110,
                        "width": 212,
                        "height": 52,
                        "text": "圆角带边距",
                        "align": "left",
                        "padding_x": 16,
                        "font_size": 16,
                        "bold": True,
                        "color": "#FFFFFF",
                        "bg_color": "#0284C7",
                        "border_color": "#38BDF8",
                        "border_width": 2,
                        "border_radius": 10,
                    },
                ]
            }
        )
        compiled = compile_screen(padded_spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)
        self.assertEqual(len(parsed.widgets), 8)
        self.assertEqual(
            [w.object_name for w in parsed.widgets],
            [
                "PadNumSym_Frame",
                "PadNumSym",
                "PadNumRight_Frame",
                "PadNumRight",
                "PadStr_Frame",
                "PadStr",
                "PadTxt_Frame",
                "PadTxt",
            ],
        )
        ids = [w.prop_map()["id"] for w in parsed.widgets]
        self.assertEqual(ids, list(range(20001, 20009)))

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}

        f_num = by_name["PadNumSym_Frame"]
        i_num = by_name["PadNumSym"]
        self.assertEqual(f_num["className"], "RectItem")
        self.assertEqual(f_num["pos"], (40.0, 40.0))
        self.assertEqual(f_num["rect"], (0.0, 0.0, 212.0, 52.0))
        self.assertEqual(f_num["backgroundColor"].to_hex_rgba(), "#1E293B")
        self.assertEqual(f_num["foregroundColor"].to_hex_rgba(), "#38BDF8")
        self.assertEqual(f_num["penWidth"], 2)
        self.assertEqual(f_num["xRadius"], 8)
        self.assertEqual(i_num["className"], "NumberIOField")
        self.assertEqual(i_num["pos"], (52.0, 42.0))
        self.assertEqual(i_num["geometry"], (0.0, 0.0, 188.0, 48.0))
        self.assertIn("background-color: transparent;", i_num["styleSheet"])
        self.assertIn("border: none;", i_num["styleSheet"])
        self.assertEqual(i_num["tagId"], 101)
        self.assertEqual(i_num["maxLength"], 6)
        self.assertEqual(i_num["decimals"], 2)
        self.assertEqual(i_num["alignment"], 129)
        self.assertIn("i18nFonts", i_num)

        f_num_r = by_name["PadNumRight_Frame"]
        i_num_r = by_name["PadNumRight"]
        self.assertEqual(f_num_r["xRadius"], 12)
        self.assertEqual(i_num_r["pos"], (282.0, 42.0))
        self.assertEqual(i_num_r["geometry"], (0.0, 0.0, 194.0, 48.0))
        self.assertEqual(i_num_r["alignment"], 130)
        self.assertEqual(i_num_r["tagId"], 102)

        f_str = by_name["PadStr_Frame"]
        i_str = by_name["PadStr"]
        self.assertEqual(f_str["backgroundColor"].to_hex_rgba(), "#F8FAFC")
        self.assertEqual(f_str["penWidth"], 1)
        self.assertEqual(i_str["className"], "StringIOField")
        self.assertEqual(i_str["pos"], (52.0, 111.0))
        self.assertEqual(i_str["geometry"], (0.0, 0.0, 188.0, 50.0))
        self.assertEqual(i_str["maxLength"], 12)
        self.assertEqual(i_str["tagId"], 103)
        self.assertIn("background-color: transparent;", i_str["styleSheet"])
        self.assertIn("border: none;", i_str["styleSheet"])

        f_txt = by_name["PadTxt_Frame"]
        i_txt = by_name["PadTxt"]
        self.assertEqual(f_txt["className"], "RectItem")
        self.assertEqual(f_txt["backgroundColor"].to_hex_rgba(), "#0284C7")
        self.assertEqual(f_txt["foregroundColor"].to_hex_rgba(), "#38BDF8")
        self.assertEqual(f_txt["penWidth"], 2)
        self.assertEqual(f_txt["xRadius"], 10)
        self.assertEqual(i_txt["className"], "TextField")
        self.assertEqual(i_txt["pos"], (292.0, 112.0))
        self.assertEqual(i_txt["geometry"], (0.0, 0.0, 188.0, 48.0))
        self.assertNotIn("fillStyle", i_txt)
        self.assertNotIn("backgroundColor", i_txt)
        self.assertEqual(
            decode_i18n_fonts(i_txt["i18nFonts"]),
            {loc: QFontValue.make(pixel_size=16, bold=True) for loc in DEFAULT_I18N_FONT_LOCALES},
        )

        # 2) Unpadded centered widgets remain single native widgets (no _Frame)
        single_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "number_field", "name": "CNum", "x": 20, "y": 20, "width": 160, "height": 40, "align": "center"},
                    {"type": "string_field", "name": "CStr", "x": 20, "y": 80, "width": 160, "height": 40, "align": "center"},
                    {"type": "text", "name": "CTxt", "x": 20, "y": 140, "width": 160, "height": 40, "align": "center", "bg_color": "#10B981"},
                ]
            }
        )
        single_parsed = self.adapter.parse_screen_copy(
            dict(compile_screen(single_spec, target_version="V1R7C03SPC2").clipboard_items)["InoTouchPad/Screen/copy"]
        )
        self.assertEqual([w.object_name for w in single_parsed.widgets], ["CNum", "CStr", "CTxt"])

        # 3) Transparent borderless text with padding_x emits 1 inset TextField (no _Frame)
        trans_txt_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "text",
                        "name": "TransPadTxt",
                        "x": 20,
                        "y": 20,
                        "width": 160,
                        "height": 40,
                        "bg_color": "transparent",
                        "padding_x": 12,
                        "text": "无底卡缩进",
                    }
                ]
            }
        )
        trans_parsed = self.adapter.parse_screen_copy(
            dict(compile_screen(trans_txt_spec, target_version="V1R7C03SPC2").clipboard_items)["InoTouchPad/Screen/copy"]
        )
        self.assertEqual(len(trans_parsed.widgets), 1)
        t_pmap = trans_parsed.widgets[0].prop_map()
        self.assertEqual(t_pmap["objectName"], "TransPadTxt")
        self.assertEqual(t_pmap["pos"], (28.0, 20.0))
        self.assertEqual(t_pmap["geometry"], (0.0, 0.0, 144.0, 40.0))

        # 4) Validator catches negative padding and padding >= width
        neg_val = validate_screen(
            ScreenSpec.from_dict(
                {"widgets": [{"type": "number_field", "x": 0, "y": 0, "width": 100, "height": 40, "padding_x": -2}]}
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        self.assertIn("INVALID_PADDING", {e.code for e in neg_val.errors})

        wide_val = validate_screen(
            ScreenSpec.from_dict(
                {"widgets": [{"type": "string_field", "x": 0, "y": 0, "width": 80, "height": 40, "padding_left": 50, "padding_right": 30}]}
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        self.assertIn("INVALID_PADDING", {e.code for e in wide_val.errors})

    def test_ellipse_and_line_border_style_and_box_geometry(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "ellipse",
                        "name": "EllDashRing",
                        "x": 20,
                        "y": 20,
                        "width": 80,
                        "height": 80,
                        "bg_color": "transparent",
                        "border_color": "#38BDF8",
                        "border_width": 2,
                        "border_style": "dashed",
                    },
                    {
                        "type": "ellipse",
                        "name": "EllNoBdr",
                        "x": 120,
                        "y": 20,
                        "width": 80,
                        "height": 80,
                        "bg_color": "#10B981",
                        "border_color": "#F43F5E",
                        "border_width": 0,
                    },
                    {
                        "type": "line",
                        "name": "LineDotted",
                        "x": 20,
                        "y": 140,
                        "x2": 220,
                        "y2": 140,
                        "color": "#EC4899",
                        "border_width": 2,
                        "border_style": "dotted",
                    },
                    {
                        "type": "line",
                        "name": "LineDashDot",
                        "x": 20,
                        "y": 160,
                        "x2": 220,
                        "y2": 160,
                        "color": "#38BDF8",
                        "border_width": 3,
                        "border_style": "dash_dot",
                    },
                    {
                        "type": "line",
                        "name": "LineZeroWidth",
                        "x": 20,
                        "y": 180,
                        "x2": 220,
                        "y2": 180,
                        "color": "#94A3B8",
                        "border_width": 0,
                    },
                    {
                        "type": "line",
                        "name": "LineStyleNone",
                        "x": 20,
                        "y": 200,
                        "x2": 220,
                        "y2": 200,
                        "color": "#94A3B8",
                        "border_width": 2,
                        "border_style": "none",
                    },
                    {
                        "type": "line",
                        "name": "LineBoxHoriz",
                        "x": 300,
                        "y": 140,
                        "width": 160,
                        "height": 2,
                        "color": "#E2E8F0",
                        "border_width": 2,
                    },
                    {
                        "type": "line",
                        "name": "LineBoxVert",
                        "x": 480,
                        "y": 140,
                        "width": 2,
                        "height": 150,
                        "color": "#34D399",
                        "border_width": 2,
                    },
                    {
                        "type": "line",
                        "name": "LineNegDiag",
                        "x": 940,
                        "y": 560,
                        "x2": 800,
                        "y2": 420,
                        "color": "#FBBF24",
                        "border_width": 3,
                    },
                ]
            }
        )
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}

        ell_dash = by_name["EllDashRing"]
        self.assertEqual(ell_dash["fillStyle"], 0)
        self.assertEqual(ell_dash["penStyle"], 2)
        self.assertEqual(ell_dash["penWidth"], 2)

        ell_nobdr = by_name["EllNoBdr"]
        self.assertEqual(ell_nobdr["penStyle"], 0)
        self.assertEqual(ell_nobdr["penWidth"], 0)

        self.assertEqual(by_name["LineDotted"]["penStyle"], 3)
        self.assertEqual(by_name["LineDotted"]["penWidth"], 2)
        self.assertEqual(by_name["LineDashDot"]["penStyle"], 4)
        self.assertEqual(by_name["LineDashDot"]["penWidth"], 3)
        self.assertEqual(by_name["LineZeroWidth"]["penStyle"], 0)
        self.assertEqual(by_name["LineZeroWidth"]["penWidth"], 0)
        self.assertEqual(by_name["LineStyleNone"]["penStyle"], 0)
        self.assertEqual(by_name["LineStyleNone"]["penWidth"], 0)

        self.assertEqual(by_name["LineBoxHoriz"]["pos"], (300.0, 140.0))
        self.assertEqual(by_name["LineBoxHoriz"]["line"], (0.0, 0.0, 160.0, 0.0))
        self.assertEqual(by_name["LineBoxVert"]["pos"], (480.0, 140.0))
        self.assertEqual(by_name["LineBoxVert"]["line"], (0.0, 0.0, 0.0, 150.0))
        self.assertEqual(by_name["LineNegDiag"]["pos"], (940.0, 560.0))
        self.assertEqual(by_name["LineNegDiag"]["line"], (0.0, 0.0, -140.0, -140.0))

        bad_style_val = validate_screen(
            ScreenSpec.from_dict(
                {"widgets": [{"type": "line", "x": 10, "y": 10, "x2": 100, "y2": 10, "border_style": "zigzag"}]}
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        self.assertIn("INVALID_BORDER_STYLE", {e.code for e in bad_style_val.errors})

    def test_datetime_and_progress_bar_first_class_properties_and_qss(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {
                        "type": "datetime",
                        "name": "DTFull",
                        "x": 20,
                        "y": 20,
                        "width": 260,
                        "height": 42,
                        "font_size": 22,
                        "bold": True,
                        "color": "#FFFFFF",
                        "bg_color": "transparent",
                        "align": "left",
                    },
                    {
                        "type": "datetime",
                        "name": "DTDateUpper",
                        "x": 300,
                        "y": 20,
                        "width": 180,
                        "height": 40,
                        "show_date": True,
                        "show_time": False,
                        "date_format": "YYYY-MM-DD",
                    },
                    {
                        "type": "datetime",
                        "name": "DTDateLowerM",
                        "x": 500,
                        "y": 20,
                        "width": 180,
                        "height": 40,
                        "show_date": True,
                        "show_time": False,
                        "date_format": "yyyy-mm-dd",
                    },
                    {
                        "type": "datetime",
                        "name": "DTTimeUpper",
                        "x": 20,
                        "y": 80,
                        "width": 180,
                        "height": 40,
                        "show_date": False,
                        "show_time": True,
                        "show_weekday": True,
                        "time_format": "HH:MM:SS",
                    },
                    {
                        "type": "datetime",
                        "name": "DTTimeShort",
                        "x": 220,
                        "y": 80,
                        "width": 140,
                        "height": 40,
                        "show_date": False,
                        "show_time": True,
                        "time_format": "HH:MM",
                    },
                    {
                        "type": "datetime",
                        "name": "DTPadded",
                        "x": 430,
                        "y": 80,
                        "width": 220,
                        "height": 40,
                        "show_date": False,
                        "show_time": True,
                        "padding_x": 16,
                        "align": "left",
                        "font_size": 16,
                        "color": "#FFFFFF",
                        "bg_color": "#1E293B",
                        "border_color": "#94A3B8",
                        "border_width": 1,
                        "border_radius": 8,
                    },
                    {
                        "type": "progress_bar",
                        "name": "PBDefault",
                        "x": 20,
                        "y": 150,
                        "width": 260,
                        "height": 34,
                        "value": 65,
                    },
                    {
                        "type": "progress_bar",
                        "name": "PBCustom",
                        "x": 20,
                        "y": 200,
                        "width": 260,
                        "height": 38,
                        "variant": "success",
                        "min_value": 0,
                        "max_value": 200,
                        "value": 125.5,
                        "font_size": 18,
                        "bold": True,
                        "color": "#FFFFFF",
                        "bg_color": "#1E293B",
                        "border_color": "#475569",
                        "border_width": 2,
                        "border_radius": 8,
                        "align": "left",
                        "format": "%v / %m",
                        "show_decimal": True,
                    },
                    {
                        "type": "progress_bar",
                        "name": "PBVertNoText",
                        "x": 310,
                        "y": 150,
                        "width": 24,
                        "height": 200,
                        "orientation": "vertical",
                        "inverted": True,
                        "text_visible": False,
                        "fill_color": "#EF4444",
                        "bg_color": "#334155",
                        "border_width": 0,
                        "border_radius": 10,
                        "value": 70,
                    },
                    {
                        "type": "progress_bar",
                        "name": "PBExtraOverride",
                        "x": 360,
                        "y": 150,
                        "width": 200,
                        "height": 24,
                        "extra": {"textVisible": False},
                    },
                ]
            }
        )
        val = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(val.valid, msg=f"Unexpected errors: {val.errors}")
        self.assertEqual(len(val.warnings), 0, msg=f"Unexpected warnings: {val.warnings}")

        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)
        self.assertEqual(len(parsed.widgets), len(spec.widgets) + 1)  # +1 for DTPadded_Frame

        by_obj = {w.object_name: w for w in parsed.widgets}
        by_name = {w.object_name: w.prop_map() for w in parsed.widgets}

        dt_full = by_name["DTFull"]
        expected_dt_font = QFontValue.make(pixel_size=22, bold=True)
        self.assertEqual(dt_full["className"], "DateTimeField")
        self.assertEqual(dt_full["font"], expected_dt_font)
        self.assertIn("QSSLineEdit {", dt_full["styleSheet"])
        self.assertNotIn("QLabel", dt_full["styleSheet"])
        self.assertIn("border: none;", dt_full["styleSheet"])
        self.assertEqual(dt_full["alignment"], 129)
        self.assertEqual(
            decode_i18n_fonts(dt_full["i18nFonts"]),
            {loc: expected_dt_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )

        dt_upper = by_name["DTDateUpper"]
        self.assertIs(dt_upper["displayDate"], True)
        self.assertIs(dt_upper["displayTime"], False)
        self.assertEqual(dt_upper["dateDisplayMode"], "yyyy-MM-dd")
        self.assertEqual(by_name["DTDateLowerM"]["dateDisplayMode"], "yyyy-MM-dd")

        dt_time = by_name["DTTimeUpper"]
        self.assertIs(dt_time["displayDate"], False)
        self.assertIs(dt_time["displayTime"], True)
        self.assertIs(dt_time["displayDay"], True)
        self.assertEqual(dt_time["timeDisplayMode"], "hh:mm:ss")
        self.assertEqual(by_name["DTTimeShort"]["timeDisplayMode"], "hh:mm")

        pad_frame = by_name["DTPadded_Frame"]
        self.assertEqual(pad_frame["className"], "RectItem")
        self.assertEqual(pad_frame["pos"], (430.0, 80.0))
        self.assertEqual(pad_frame["rect"], (0.0, 0.0, 220.0, 40.0))
        self.assertEqual(pad_frame["xRadius"], 8)
        pad_inner = by_name["DTPadded"]
        self.assertEqual(pad_inner["className"], "DateTimeField")
        self.assertEqual(pad_inner["pos"], (442.0, 81.0))
        self.assertEqual(pad_inner["geometry"], (0.0, 0.0, 196.0, 38.0))
        self.assertIs(pad_inner["displayDate"], False)
        self.assertIs(pad_inner["displayTime"], True)
        self.assertIn("background-color: transparent;", pad_inner["styleSheet"])
        self.assertIn("border: none;", pad_inner["styleSheet"])

        pb_def = by_name["PBDefault"]
        self.assertEqual(pb_def["className"], "ProgressBarItem")
        self.assertIs(pb_def["textVisible"], True)
        self.assertEqual(pb_def["value"], 65.0)
        self.assertIn("QProgressBar {", pb_def["styleSheet"])
        self.assertIn("QProgressBar::chunk {", pb_def["styleSheet"])
        self.assertIn("#0078D4", pb_def["styleSheet"])

        pb_custom = by_name["PBCustom"]
        expected_pb_font = QFontValue.make(pixel_size=18, bold=True)
        self.assertEqual(pb_custom["font"], expected_pb_font)
        self.assertEqual(
            decode_i18n_fonts(pb_custom["i18nFonts"]),
            {loc: expected_pb_font for loc in DEFAULT_I18N_FONT_LOCALES},
        )
        self.assertEqual(pb_custom["minimum"], 0.0)
        self.assertEqual(pb_custom["maximum"], 200.0)
        self.assertEqual(pb_custom["value"], 125.5)
        self.assertEqual(pb_custom["format"], "%v / %m")
        self.assertIs(pb_custom["showDecimalPoint"], True)
        self.assertEqual(pb_custom["alignment"], 129)
        self.assertIn("text-align: left;", pb_custom["styleSheet"])
        self.assertIn("QProgressBar::chunk {\r\n    background-color: #107C10;\r\n    border-radius: 6px;\r\n}", pb_custom["styleSheet"])

        pb_vert = by_name["PBVertNoText"]
        self.assertEqual(pb_vert["orientation"], 2)
        self.assertIs(pb_vert["invertedAppearance"], True)
        self.assertIs(pb_vert["textVisible"], False)
        self.assertEqual(sum(1 for p in by_obj["PBVertNoText"].props if p.key == "textVisible"), 1)
        self.assertIn("border: none;", pb_vert["styleSheet"])
        self.assertIn("QProgressBar::chunk {\r\n    background-color: #EF4444;\r\n    border-radius: 10px;\r\n}", pb_vert["styleSheet"])

        self.assertIs(by_name["PBExtraOverride"]["textVisible"], False)
        self.assertEqual(sum(1 for p in by_obj["PBExtraOverride"].props if p.key == "textVisible"), 1)

        bad_dt_display = validate_screen(
            ScreenSpec.from_dict(
                {"widgets": [{"type": "datetime", "x": 10, "y": 10, "show_date": False, "show_time": False}]}
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        self.assertIn("INVALID_DATETIME_DISPLAY", {e.code for e in bad_dt_display.errors})

        bad_dt_fmt = validate_screen(
            ScreenSpec.from_dict(
                {"widgets": [{"type": "datetime", "x": 10, "y": 10, "date_format": "   ", "time_format": ""}]}
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        self.assertIn("INVALID_DATETIME_FORMAT", {e.code for e in bad_dt_fmt.errors})

        bad_pb = validate_screen(
            ScreenSpec.from_dict(
                {
                    "widgets": [
                        {
                            "type": "progress_bar",
                            "x": 10,
                            "y": 10,
                            "orientation": "diagonal",
                            "min_value": 100,
                            "max_value": 50,
                        },
                        {
                            "type": "progress_bar",
                            "x": 10,
                            "y": 60,
                            "value": 150,
                        },
                    ]
                }
            ),
            manifest=self.manifest,
            catalog=self.catalog,
        )
        err_codes = {e.code for e in bad_pb.errors}
        warn_codes = {w.code for w in bad_pb.warnings}
        self.assertIn("INVALID_ORIENTATION", err_codes)
        self.assertIn("INVALID_RANGE", err_codes)
        self.assertIn("VALUE_OUT_OF_RANGE", warn_codes)


if __name__ == "__main__":
    unittest.main()
