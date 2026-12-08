"""Tests for Phase 16 compiler-DB bridge (serialize.py, add_widget_data, desourced rebuild)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    HmiprojProject,
    HmiprojProjectError,
    NativeSqliteCodec,
    is_encrypted,
)
from itpeasy.hmiproj.export import default_widget_catalog  # noqa: E402
from itpeasy.hmiproj.serialize import (  # noqa: E402
    ACTIVE_SCREEN_ID_FRAGMENT_SIZE,
    BIT_BUTTON_NAV_MODE,
    CLIPBOARD_ENVELOPE_KEYS,
    SerializeBridgeError,
    bit_button_nav_target,
    rewrite_widget_screen_ref,
    rewrite_widget_zvalue,
    widget_class_and_row_data,
    widget_class_name,
    widget_row_data,
)
from itpeasy.hmiproj.rebuild import rebuild_from_spec, compare_specs  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

SAMPLE_DIR = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1")
SAMPLE_PROJECT = SAMPLE_DIR / "itpeasy_test1.hmiproj"
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32"
    and SAMPLE_PROJECT.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class TestSerializePureUnits(unittest.TestCase):
    """Geometry semantics, envelope stripping, section order, zValue rewrite."""

    def test_button_row_centered_geometry(self) -> None:
        """Button compiles to pos=center and origin-centred geometry (DB semantics)."""
        blob = widget_row_data(
            {"type": "button", "x": 100, "y": 200, "width": 100, "height": 40,
             "name": "钮", "text": "OK"}
        )
        props = parse_property_stream(blob, qt_major=4)
        by_key = {p.key: p.value for p in props}
        self.assertEqual(by_key["pos"], (150.0, 220.0))  # centre = x + w/2, y + h/2
        self.assertEqual(by_key["geometry"], (-50.0, -20.0, 100.0, 40.0))
        # top-left corner is recovered as pos + geometry.x/y on both sides
        self.assertEqual(
            (by_key["pos"][0] + by_key["geometry"][0], by_key["pos"][1] + by_key["geometry"][1]),
            (100.0, 200.0),
        )

    def test_text_row_topleft_geometry(self) -> None:
        blob = widget_row_data(
            {"type": "text", "x": 300, "y": 200, "width": 100, "height": 40, "name": "文"}
        )
        props = parse_property_stream(blob, qt_major=4)
        by_key = {p.key: p.value for p in props}
        self.assertEqual(by_key["pos"], (300.0, 200.0))
        self.assertEqual(by_key["geometry"], (0.0, 0.0, 100.0, 40.0))

    def test_row_strips_clipboard_envelope(self) -> None:
        blob = widget_row_data(
            {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "n"}
        )
        props = parse_property_stream(blob, qt_major=4)
        keys = [p.key for p in props]
        for key in CLIPBOARD_ENVELOPE_KEYS:
            self.assertNotIn(key, keys, f"envelope key {key!r} must not appear in the DB row")

    def test_row_keeps_section_markers_in_order(self) -> None:
        blob = widget_row_data(
            {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "n"}
        )
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual(props[0].key, "section")
        self.assertEqual(props[0].value, "AbstractItem")  # class-boundary marker
        self.assertEqual(props[-1].key, "section")
        self.assertEqual(props[-1].value, "WidgetItemAnimation")  # animation segment
        self.assertEqual(
            [p.key for p in props].count("section"), 2
        )

    def test_row_zvalue_placeholder_after_transform(self) -> None:
        blob = widget_row_data(
            {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "n"}
        )
        props = parse_property_stream(blob, qt_major=4)
        keys = [p.key for p in props]
        self.assertIn("zValue", keys)
        zvalue = next(p for p in props if p.key == "zValue")
        self.assertEqual(zvalue.qtype, 6)  # double, vendor DB convention
        self.assertEqual(float(zvalue.value), 0.0)  # placeholder until add_widget_data
        transform_index = keys.index("transform")
        self.assertEqual(keys.index("zValue"), transform_index + 1)

    def test_row_roundtrips_through_parse(self) -> None:
        blob = widget_row_data(
            {"type": "text", "x": 10, "y": 20, "width": 120, "height": 36,
             "name": "r", "text": "abc"}
        )
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual(encode_property_stream(props, qt_major=4), blob)
        text = next(p.value for p in props if p.key == "text")
        self.assertEqual(text, "abc")

    def test_native_template_row_preserves_captured_keys(self) -> None:
        """A native-template kind keeps its captured key order after stripping."""
        blob = widget_row_data({"type": "gauge", "x": 0, "y": 0, "width": 150, "height": 150})
        props = parse_property_stream(blob, qt_major=4)
        keys = [p.key for p in props]
        self.assertEqual(keys[0], "section")
        self.assertEqual(keys[1], "autoResize")
        self.assertEqual(keys[2], "transform")
        self.assertEqual(keys[3], "zValue")  # inserted, vendor position
        self.assertEqual(keys.count("section"), 2)
        self.assertEqual(keys[-1], "section")
        tag_id = next(p.value for p in props if p.key == "tagId")
        self.assertEqual(int(tag_id), -1)

    def test_graphics_proxy_tail_classes_pass(self) -> None:
        """Captured classes ending 'section, section(GraphicsProxyWidget), transform' keep the tail."""
        for kind in ("alarm_bar", "canvas", "pie_chart", "report_view", "data_view"):
            blob = widget_row_data(
                {"type": kind, "x": 0, "y": 0, "width": 100, "height": 40}
            )
            props = parse_property_stream(blob, qt_major=4)
            values = [str(p.value) for p in props if p.key == "section"]
            self.assertGreaterEqual(len(values), 2, kind)
            self.assertEqual(props[0].key, "section", kind)

    def test_widget_class_and_row_data_batch(self) -> None:
        results = widget_class_and_row_data(
            [
                {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "a"},
                {"type": "text", "x": 0, "y": 0, "width": 100, "height": 40, "name": "b"},
                {"type": "gauge", "x": 0, "y": 0, "width": 150, "height": 150, "name": "c"},
            ]
        )
        self.assertEqual(
            [class_name for class_name, _ in results], ["Button", "TextField", "Gauge"]
        )
        for _, blob in results:
            self.assertTrue(blob)

    def test_widget_class_name_matches_block_class(self) -> None:
        self.assertEqual(widget_class_name({"type": "text_switch", "x": 0, "y": 0}), "TextSwitch")
        self.assertEqual(widget_class_name({"type": "rect", "x": 0, "y": 0}), "RectItem")

    def test_invalid_kind_raises(self) -> None:
        with self.assertRaises(SerializeBridgeError):
            widget_row_data({"type": "not_a_kind", "x": 0, "y": 0})

    def test_widget_row_data_single_widget_equivalence(self) -> None:
        spec = {"type": "button", "x": 5, "y": 6, "width": 100, "height": 40, "name": "s"}
        blob = widget_row_data(spec)
        (class_name, batch_blob), = widget_class_and_row_data([spec])
        self.assertEqual(class_name, "Button")
        self.assertEqual(blob, batch_blob)


class TestRewriteWidgetZValue(unittest.TestCase):
    def _blob(self) -> bytes:
        return widget_row_data(
            {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "z"}
        )

    def test_rewrites_only_zvalue(self) -> None:
        blob = self._blob()
        new_blob = rewrite_widget_zvalue(blob, 42.0, qt_major=4)
        before = parse_property_stream(blob, qt_major=4)
        after = parse_property_stream(new_blob, qt_major=4)
        self.assertEqual([p.key for p in before], [p.key for p in after])
        self.assertEqual(float(next(p.value for p in after if p.key == "zValue")), 42.0)
        self.assertEqual(
            [p.value for p in before if p.key != "zValue"],
            [p.value for p in after if p.key != "zValue"],
        )

    def test_same_value_is_a_noop(self) -> None:
        blob = self._blob()
        self.assertEqual(rewrite_widget_zvalue(blob, 0.0, qt_major=4), blob)

    def test_rejects_stream_without_zvalue(self) -> None:
        props = [
            WidgetProperty("section", 10, 0, "AbstractItem"),
            WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
        ]
        blob = encode_property_stream(props, qt_major=4)
        with self.assertRaises(SerializeBridgeError):
            rewrite_widget_zvalue(blob, 1.0, qt_major=4)


def _bit_button_widget(target_screen_id: int = 2) -> dict:
    return {
        "type": "bit_button",
        "x": 100,
        "y": 200,
        "width": 100,
        "height": 40,
        "name": "位按钮",
        "events": [
            {
                "trigger": "press",
                "actions": [
                    {
                        "type": "navigate",
                        "target_screen": "目标",
                        "screen_id": target_screen_id,
                        "screen_name": "目标",
                    }
                ],
            }
        ],
    }


class TestBitButtonBuiltinCarrier(unittest.TestCase):
    """Single-carrier helpers: built-in detection + byte-guarded remap."""

    def _blob(self, target_screen_id: int = 2) -> bytes:
        return widget_row_data(_bit_button_widget(target_screen_id))

    def test_compiled_row_carries_builtin_switch(self) -> None:
        blob = self._blob(2)
        props = parse_property_stream(blob, qt_major=4)
        by_key = {prop.key: prop.value for prop in props}
        self.assertEqual([prop.key for prop in props].count("activeScreenId"), 1)
        self.assertEqual([prop.key for prop in props].count("writeTagMode"), 1)
        self.assertEqual(by_key["writeTagMode"], BIT_BUTTON_NAV_MODE)
        self.assertEqual(int(by_key["activeScreenId"]), 2)
        self.assertEqual(bit_button_nav_target(props), 2)

    def test_nav_target_guards(self) -> None:
        def target(mode: object, target_id: object) -> int | None:
            return bit_button_nav_target(
                [
                    WidgetProperty("writeTagMode", 2, 0, mode),
                    WidgetProperty("activeScreenId", 2, 0, target_id),
                ]
            )

        self.assertEqual(target(5, 3), 3)
        self.assertIsNone(target(2, 3))  # other writeTagMode
        self.assertIsNone(target(5, -1))  # "no target" sentinel
        self.assertIsNone(target(5, None))
        self.assertIsNone(bit_button_nav_target([]))

    def test_rewrite_changes_only_active_screen_id(self) -> None:
        blob = self._blob(2)
        new_blob = rewrite_widget_screen_ref(blob, 7, old_screen_id=2, qt_major=4)
        before = parse_property_stream(blob, qt_major=4)
        after = parse_property_stream(new_blob, qt_major=4)
        self.assertEqual([p.key for p in before], [p.key for p in after])
        for left, right in zip(before, after):
            if left.key == "activeScreenId":
                self.assertEqual(int(left.value), 2)
                self.assertEqual(int(right.value), 7)
                self.assertEqual(left.qtype, right.qtype)
                continue
            self.assertEqual(
                encode_property_stream([left], qt_major=4),
                encode_property_stream([right], qt_major=4),
                left.key,
            )
        # Untouched property segments keep their bytes and the property size.
        self.assertEqual(len(new_blob), len(blob))
        target_index = next(
            i for i, prop in enumerate(before) if prop.key == "activeScreenId"
        )
        old_piece = encode_property_stream([before[target_index]], qt_major=4)
        new_piece = encode_property_stream([after[target_index]], qt_major=4)
        self.assertEqual(len(old_piece), ACTIVE_SCREEN_ID_FRAGMENT_SIZE)
        # The format probe: only the trailing int32 BE value changes.
        self.assertEqual(old_piece[:-4], new_piece[:-4])
        self.assertEqual(new_piece[-4:], (7).to_bytes(4, "big"))

    def test_same_target_is_a_noop(self) -> None:
        blob = self._blob(2)
        self.assertEqual(
            rewrite_widget_screen_ref(blob, 2, old_screen_id=2, qt_major=4), blob
        )

    def test_old_target_guard_refuses_unexpected_id(self) -> None:
        blob = self._blob(2)
        with self.assertRaises(SerializeBridgeError):
            rewrite_widget_screen_ref(blob, 7, old_screen_id=9, qt_major=4)

    def test_missing_property_is_refused(self) -> None:
        blob = widget_row_data(
            {"type": "button", "x": 0, "y": 0, "width": 100, "height": 40, "name": "b"}
        )
        with self.assertRaises(SerializeBridgeError):
            rewrite_widget_screen_ref(blob, 7, qt_major=4)

    def test_qtype_guard_refuses_non_int_property(self) -> None:
        blob = encode_property_stream(
            [
                WidgetProperty("section", 10, 0, "AbstractItem"),
                WidgetProperty("activeScreenId", 10, 0, "2"),
                WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
            ],
            qt_major=4,
        )
        with self.assertRaises(SerializeBridgeError):
            rewrite_widget_screen_ref(blob, 7, qt_major=4)

    def test_non_positive_target_is_refused(self) -> None:
        blob = self._blob(2)
        with self.assertRaises(SerializeBridgeError):
            rewrite_widget_screen_ref(blob, -1, old_screen_id=2, qt_major=4)


@unittest.skipUnless(INTEGRATION_READY, "requires the vendor DLL bridge and the local sample project")
class TestBridgeIntegration(unittest.TestCase):
    """Pilot insert + all-kind matrix on a temporary copy of the sample project."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        self.work_dir = work / "copy"
        shutil.copytree(SAMPLE_DIR, self.work_dir)
        self.project_path = self.work_dir / SAMPLE_PROJECT.name
        self.base_sha = _sha256(SAMPLE_PROJECT)
        self.addCleanup(self._tmp.cleanup)

    def test_add_widget_data_button_pilot(self) -> None:
        codec = NativeSqliteCodec()
        project = HmiprojProject(codec=codec, path=self.project_path, qt_major=4)
        screen_id = project.create_screen("normal", "桥试点")
        data = widget_row_data(
            {"type": "button", "x": 100, "y": 200, "width": 100, "height": 40,
             "name": "桥试钮_1", "text": "桥试钮"}
        )
        widget_id = project.add_widget_data(screen_id, "Button", data, name="桥试钮_1")
        rows = codec.query(
            self.project_path,
            "SELECT ClassName, Data IS NULL, hex(Data) FROM \"Screen\" "
            f"WHERE Id = {widget_id}",
        )
        self.assertEqual(len(rows), 1)
        class_name, data_null, data_hex = rows[0]
        self.assertEqual(class_name, "Button")
        self.assertNotIn(data_null, ("1", 1))
        blob = bytes.fromhex(data_hex or "")
        props = parse_property_stream(blob, qt_major=4)
        by_key = {p.key: p.value for p in props}
        self.assertEqual(float(by_key["zValue"]), float(widget_id))  # vendor convention
        self.assertEqual(by_key["pos"], (150.0, 220.0))
        self.assertEqual(by_key["geometry"], (-50.0, -20.0, 100.0, 40.0))
        keys = [p.key for p in props]
        self.assertEqual(props[0].value, "AbstractItem")
        self.assertEqual(props[-1].value, "WidgetItemAnimation")
        self.assertFalse(CLIPBOARD_ENVELOPE_KEYS & set(keys))
        self.assertEqual(next(p.value for p in props if p.key == "text"), "桥试钮")
        integrity = codec.query(self.project_path, "PRAGMA integrity_check")
        self.assertEqual(integrity[0][0], "ok")
        self.assertTrue(is_encrypted(self.project_path.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), self.base_sha)

    def test_add_widget_data_rejects_bad_class_name_and_empty_data(self) -> None:
        codec = NativeSqliteCodec()
        project = HmiprojProject(codec=codec, path=self.project_path, qt_major=4)
        screen_id = project.create_screen("normal", "桥校验")
        with self.assertRaises(HmiprojProjectError):
            project.add_widget_data(screen_id, "", b"x")
        with self.assertRaises(HmiprojProjectError):
            project.add_widget_data(screen_id, "Button", b"")
        with self.assertRaises(HmiprojProjectError):
            project.add_widget_data(999999, "Button", b"\x00\x01")

    def test_matrix_all_catalog_kinds_compile_and_insert(self) -> None:
        catalog = default_widget_catalog()
        kinds = sorted(catalog.keys())
        self.assertEqual(len(kinds), 59)
        widgets = []
        for index, kind in enumerate(kinds):
            widget = {
                "type": kind,
                "x": 16 + (index % 6) * 166,
                "y": 16 + (index // 6) * 72,
                "width": 120,
                "height": 60,
                "name": f"m_{index:02d}_{kind}",
            }
            if kind == "line":
                widget.pop("width")
                widget.pop("height")
                widget["x2"] = widget["x"] + 120
                widget["y2"] = widget["y"] + 8
            widgets.append(widget)
        rows = widget_class_and_row_data(widgets)
        self.assertEqual(len(rows), len(kinds))
        for kind, (class_name, blob) in zip(kinds, rows):
            expected = catalog[kind]["class_name"]
            self.assertEqual(class_name, expected, kind)

        codec = NativeSqliteCodec()
        project = HmiprojProject(codec=codec, path=self.project_path, qt_major=4)
        screen_id = project.create_screen("normal", "矩阵画面")
        inserted: list[tuple[str, int]] = []
        for widget, (class_name, blob) in zip(widgets, rows):
            widget_id = project.add_widget_data(
                screen_id, class_name, blob, name=widget["name"]
            )
            inserted.append((kind_of(widget), widget_id))

        count = codec.query(
            self.project_path,
            f"SELECT COUNT(*) FROM \"Screen\" WHERE ScreenId = {screen_id}",
        )
        self.assertEqual(int(count[0][0]), len(kinds))
        for kind, widget_id in inserted:
            rows_q = codec.query(
                self.project_path,
                "SELECT ClassName, Data IS NULL, hex(Data) FROM \"Screen\" "
                f"WHERE Id = {widget_id}",
            )
            self.assertEqual(len(rows_q), 1, kind)
            row_class, data_null, data_hex = rows_q[0]
            self.assertNotIn(data_null, ("1", 1), kind)
            blob = bytes.fromhex(data_hex or "")
            props = parse_property_stream(blob, qt_major=4)
            self.assertEqual(props[0].key, "section", kind)
            keys = [p.key for p in props]
            self.assertFalse(CLIPBOARD_ENVELOPE_KEYS & set(keys), kind)
            zvalue = next(p.value for p in props if p.key == "zValue")
            self.assertEqual(float(zvalue), float(widget_id), kind)
            self.assertEqual(row_class, catalog[kind]["class_name"], kind)
        integrity = codec.query(self.project_path, "PRAGMA integrity_check")
        self.assertEqual(integrity[0][0], "ok")
        self.assertTrue(is_encrypted(self.project_path.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), self.base_sha)

    def test_rebuild_without_source_project_is_equivalent(self) -> None:
        """Spec-only rebuild (source_project=None) reproduces the exported geometry."""
        codec = NativeSqliteCodec()
        project = HmiprojProject(codec=codec, path=self.project_path, qt_major=4)
        screen_id = project.create_screen("normal", "源画面")
        nav_screen_id = project.create_screen("normal", "目标画面")
        widget_id = project.add_widget_data(
            screen_id,
            "Button",
            widget_row_data(
                {"type": "button", "x": 100, "y": 200, "width": 100, "height": 40,
                 "name": "返回钮", "text": "返回"}
            ),
            name="返回钮",
        )
        project.add_event(
            screen_id,
            sender_screen_id=widget_id,
            slot="ActivateScreen",
            args=f"(目标画面#{nav_screen_id}%2)",
            signal="clicked()",
        )
        from itpeasy.hmiproj.export import HmiprojExporter

        exporter = HmiprojExporter(codec=codec)
        export = exporter.export_project(self.project_path)
        spec_path = Path(self._tmp.name) / "spec.json"
        spec_path.write_text(
            json.dumps(export.spec, ensure_ascii=False), encoding="utf-8"
        )
        result = rebuild_from_spec(
            spec_path, None, Path(self._tmp.name) / "out", base_project=self.project_path
        )
        self.assertIsNone(result.source_project)
        self.assertIsNone(result.source_sha256)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertIn(screen_id, result.screen_id_map)
        # 画面_1 (base project) + 源画面 + 目标画面 are all part of the export
        self.assertEqual(result.screens_created, 3)
        self.assertEqual(result.widgets_created, 1)
        self.assertEqual(result.events_created, 1)
        rebuilt_export = exporter.export_project(result.out_project)
        comparison = compare_specs(export.spec, rebuilt_export.spec)
        self.assertEqual(comparison["differences"], [])
        self.assertTrue(comparison["equivalent"])


class TestSerializeNavigationTargets(unittest.TestCase):
    """Phase 25-a: optional compiler targets forwarded by the bridge."""

    WIDGET = {
        "type": "bit_button",
        "x": 0,
        "y": 0,
        "width": 80,
        "height": 30,
        "name": "位按钮",
        "navigate_to": "目标",
    }

    def test_named_target_default_still_raises(self) -> None:
        """Without target maps the pre-Phase-25 bridge contract is unchanged."""
        with self.assertRaises(SerializeBridgeError) as ctx:
            widget_class_and_row_data([dict(self.WIDGET)])
        self.assertIn("Cannot resolve navigation target", str(ctx.exception))

    def test_named_target_resolves_with_screen_targets(self) -> None:
        [(class_name, blob)] = widget_class_and_row_data(
            [dict(self.WIDGET)], screen_targets={"目标": (7, "目标")}
        )
        self.assertEqual(class_name, "BitButton")
        props = parse_property_stream(blob, qt_major=4)
        by_key = {prop.key: prop.value for prop in props}
        self.assertEqual(int(by_key["activeScreenId"]), 7)

    def test_popup_self_needs_hosting_screen_context(self) -> None:
        widget = {
            "type": "button",
            "x": 0,
            "y": 0,
            "width": 80,
            "height": 30,
            "name": "自关",
            "close_popup": "self",
        }
        with self.assertRaises(SerializeBridgeError) as ctx:
            widget_class_and_row_data([widget])
        self.assertIn("Cannot resolve navigation target", str(ctx.exception))
        [(class_name, _blob)] = widget_class_and_row_data(
            [widget],
            screen_name="弹窗画面",
            screen_kind="popup",
            screen_id=5,
        )
        self.assertEqual(class_name, "Button")

    def test_expand_styled_text_lowers_to_rect_frame_and_transparent_textfield(self) -> None:
        styled_text = {
            "type": "text",
            "x": 20,
            "y": 30,
            "width": 120,
            "height": 36,
            "name": "badge_val",
            "text": "108",
            "align": "center",
            "bg_color": "#FFF7D6",
            "border_color": "#D5E3EE",
            "border_width": 1,
            "border_radius": 8,
            "color": "#8A5A00",
        }
        # Default 1-to-1 contract stays unchanged for legacy callers
        single = widget_class_and_row_data([styled_text])
        self.assertEqual([c for c, _ in single], ["TextField"])

        # Rebuild mode (`expand_styled_text=True`) lowers to RectItem + transparent TextField
        expanded = widget_class_and_row_data([styled_text], expand_styled_text=True)
        self.assertEqual([c for c, _ in expanded], ["RectItem", "TextField"])
        frame_props = {p.key: p.value for p in parse_property_stream(expanded[0][1], qt_major=4)}
        text_props = {p.key: p.value for p in parse_property_stream(expanded[1][1], qt_major=4)}
        self.assertEqual(frame_props.get("drawShape"), 1)
        self.assertEqual(text_props.get("text"), "108")
        self.assertNotEqual(text_props.get("fillStyle"), 1)


def kind_of(widget: dict) -> str:
    return widget["type"]


if __name__ == "__main__":
    unittest.main()
