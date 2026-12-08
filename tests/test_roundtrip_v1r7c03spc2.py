"""Golden byte-for-byte round-trip tests against real V1R7C03SPC2 clipboard dumps."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.clipboard.win32 import load_dump_dir  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.version.registry import ProfileRegistry, ResolutionStatus  # noqa: E402

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "V1R7C03SPC2" / "number_io_field"


class TestGoldenV1R7C03SPC2(unittest.TestCase):
    def setUp(self) -> None:
        self.formats = load_dump_dir(FIXTURE_DIR)
        self.registry = ProfileRegistry()
        res = self.registry.resolve("V1R7C03SPC2")
        self.assertEqual(res.status, ResolutionStatus.EXACT)
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        self.adapter = res.adapter

    def test_fixture_loads_all_four_core_formats(self) -> None:
        for key in (
            "InoTouchPad/ScreenContents/copyInfo",
            "InoTouchPad/Screen/projectName",
            "InoTouchPad/Screen/reCopy",
            "InoTouchPad/Screen/copy",
        ):
            self.assertIn(key, self.formats)

    def test_lossless_screen_copy_roundtrip(self) -> None:
        raw = self.formats["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)

        self.assertEqual(parsed.item_id, 10879)
        self.assertEqual(len(parsed.widget_props), 17)
        self.assertEqual(parsed.prop_map()["className"], "NumberIOField")
        self.assertEqual(parsed.prop_map()["objectName"], "数值IO域_1_6_3_4")
        self.assertEqual(parsed.canvas_width, 1024.0)
        self.assertEqual(parsed.canvas_height, 768.0)
        self.assertEqual(parsed.tail_pid, 30096)

        assert parsed.xml_meta is not None
        self.assertEqual(parsed.xml_meta.version, "V1R7C03SPC2")
        self.assertEqual(parsed.xml_meta.uid, "31472")
        self.assertEqual(parsed.xml_meta.project, "华创分切机屏幕V0R2")

        re_encoded = self.adapter.encode_screen_copy(parsed)
        self.assertEqual(re_encoded, raw)

    def test_copy_info_parsing(self) -> None:
        info = self.adapter.parse_copy_info(self.formats["InoTouchPad/ScreenContents/copyInfo"])
        self.assertEqual(len(info), 7)
        self.assertEqual(info["processid"].value, 31472)
        self.assertEqual(info["isCopyScreen"].value, False)
        self.assertIn("copyDevTagsMapping", info)
        self.assertIn("copyConnection", info)

    def test_property_override_reencode_and_reparse(self) -> None:
        raw = self.formats["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        mutated = self.adapter.with_property_overrides(
            parsed,
            {
                "id": 12345,
                "objectName": "AI_Test_IOField",
                "geometry": (0.0, 0.0, 150.0, 44.0),
                "pos": (260.0, 560.0),
                "styleSheet": "QSSLineEdit { color: #FFFFFF; background-color: #0078D4; }",
            },
        )
        encoded = self.adapter.encode_screen_copy(mutated)
        reparsed = self.adapter.parse_screen_copy(encoded)

        self.assertEqual(reparsed.item_id, 12345)
        pmap = reparsed.prop_map()
        self.assertEqual(pmap["id"], 12345)
        self.assertEqual(pmap["objectName"], "AI_Test_IOField")
        self.assertEqual(pmap["geometry"], (0.0, 0.0, 150.0, 44.0))
        self.assertEqual(pmap["pos"], (260.0, 560.0))
        self.assertIn("#0078D4", pmap["styleSheet"])

    def test_nav_button_golden_fixture_lossless_roundtrip_and_probe(self) -> None:
        from itpeasy.profiles.V1R7C03SPC2.adapter import parse_block3_kv_pairs
        from itpeasy.version.probe import ProbeLevel, probe_payloads

        nav_dir = Path(__file__).resolve().parent / "fixtures" / "V1R7C03SPC2" / "nav_button"
        fmts = load_dump_dir(nav_dir)
        raw = fmts["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)

        self.assertEqual(parsed.item_id, 851)
        self.assertEqual(len(parsed.events), 1)
        ev = parsed.events[0]
        self.assertEqual(ev.event_id, "17")
        self.assertEqual(ev.sender_id, 850)
        self.assertEqual(ev.signal, "pressed()")
        self.assertEqual(ev.function_name, "ActivateScreen")
        self.assertEqual(ev.args_expr, "(画面_1#1%2)")

        self.assertEqual(len(parsed.widgets), 2)
        self.assertEqual(parsed.widgets[0].class_name, "Button")
        bit_props = parsed.widgets[1].prop_map()
        self.assertEqual(parsed.widgets[1].class_name, "BitButton")
        self.assertEqual(bit_props["writeTagMode"], 5)
        self.assertEqual(bit_props["activeScreenId"], 1)

        assert isinstance(parsed.block3.value, (bytes, bytearray))
        b3_pairs = parse_block3_kv_pairs(parsed.block3.value)
        self.assertEqual(len(b3_pairs), 1)
        self.assertIn("INSERT INTO ScreenList", b3_pairs[0][0])

        re_encoded = self.adapter.encode_screen_copy(parsed)
        self.assertEqual(re_encoded, raw)

        report = probe_payloads(fmts)
        self.assertEqual(report.level, ProbeLevel.MATCH_EXACT)
        self.assertTrue(report.roundtrip_ok)

    def test_phase_c_template_popup_and_event_fixtures_lossless_roundtrip(self) -> None:
        import struct
        from itpeasy.profiles.V1R7C03SPC2.adapter import parse_block3_kv_pairs
        from itpeasy.qt.datastream import parse_property_stream, read_qstring, write_qvariant_map

        fixtures_root = Path(__file__).resolve().parent / "fixtures" / "V1R7C03SPC2"

        # 1) Template screen
        tpl_fmts = load_dump_dir(fixtures_root / "template_screen")
        tpl_raw = tpl_fmts["InoTouchPad/ScreenContents/copy"]
        tpl_parsed = self.adapter.parse_screen_copy(tpl_raw)
        self.assertEqual(self.adapter.encode_screen_copy(tpl_parsed), tpl_raw)
        tpl_ci_raw = tpl_fmts["InoTouchPad/ScreenContents/copyInfo"]
        tpl_ci = self.adapter.parse_copy_info(tpl_ci_raw)
        self.assertEqual(write_qvariant_map(tpl_ci, qt_major=5), tpl_ci_raw)
        tpl_tree = tpl_fmts["InoTouchPad/ScreenTree/copy"]
        self.assertEqual(struct.unpack_from(">i", tpl_tree, 0)[0], 40001)
        _, pos = read_qstring(tpl_tree, 4)
        self.assertEqual(struct.unpack_from(">i", tpl_tree, pos)[0], 2)

        # 2) Normal screen bound to template
        bound_fmts = load_dump_dir(fixtures_root / "screen_with_template")
        bound_raw = bound_fmts["InoTouchPad/ScreenContents/copy"]
        self.assertEqual(
            self.adapter.encode_screen_copy(self.adapter.parse_screen_copy(bound_raw)),
            bound_raw,
        )
        bound_ci = self.adapter.parse_copy_info(bound_fmts["InoTouchPad/ScreenContents/copyInfo"])
        self.assertEqual(write_qvariant_map(bound_ci, qt_major=5), bound_fmts["InoTouchPad/ScreenContents/copyInfo"])
        tinfo = bound_ci["templateScreenInfo"].value
        self.assertEqual(len(tinfo), 1)
        self.assertEqual(tinfo[0].value["Id"].value, -40001)
        spd = {p.key: p.value for p in parse_property_stream(bound_ci["screenPropertyData"].value)}
        self.assertEqual(spd["templateIds"], ["-40001"])

        # 3) Popup screen with HidePopup
        pop_fmts = load_dump_dir(fixtures_root / "popup_screen")
        pop_raw = pop_fmts["InoTouchPad/ScreenContents/copy"]
        pop_parsed = self.adapter.parse_screen_copy(pop_raw)
        self.assertEqual(self.adapter.encode_screen_copy(pop_parsed), pop_raw)
        self.assertEqual(pop_parsed.events[0].function_name, "HidePopup")
        self.assertEqual(pop_parsed.events[0].args_expr, "(画面_2#3%2)")
        pop_tree = pop_fmts["InoTouchPad/ScreenTree/copy"]
        _, ppos = read_qstring(pop_tree, 4)
        self.assertEqual(struct.unpack_from(">i", pop_tree, ppos)[0], 1)

        # 4) Popup & PreviousScreen events
        ev_fmts = load_dump_dir(fixtures_root / "popup_events")
        ev_raw = ev_fmts["InoTouchPad/ScreenContents/copy"]
        ev_parsed = self.adapter.parse_screen_copy(ev_raw)
        self.assertEqual(self.adapter.encode_screen_copy(ev_parsed), ev_raw)
        self.assertEqual(
            [(e.function_name, e.args_expr) for e in ev_parsed.events],
            [
                ("ShowPopup", "(画面_2#3%2,-1,-1)"),
                ("HideAllPopups", "()"),
                ("ActivatePreviousScreen", "()"),
            ],
        )
        assert isinstance(ev_parsed.block3.value, (bytes, bytearray))
        b3 = parse_block3_kv_pairs(ev_parsed.block3.value)
        self.assertIn("NULL, '1', NULL", b3[0][0])


if __name__ == "__main__":
    unittest.main()
