"""P29 — screen-level properties carried in whole-screen clipboard payloads.

Covers the ``InoTouchPad/ScreenContents/copyInfo`` ``screenPropertyData``
property stream for whole-screen (Project Tree) pastes:

* ``showTemplate`` (explicit ``False`` only, P22 semantics),
* popup ``isModal``,
* ``ScreenAnimation`` (int),
* explicit ``zMaxValue`` / ``zMinValue`` overrides,
* screen-level ``i18nFonts`` QByteArray (raw hex),
* popup ``title`` (single-language ``screenPropertyData.title``;
  the sibling ``screenI18n`` item is not written yet).

It also asserts the default (no extra fields) stream stays key/order/qtype
equivalent to the existing whole-screen fixtures, that ``paste_scope="widgets"``
never carries screen properties, and that the bridge ``apply_screen`` /
``apply_project`` seeds wire the properties through.  No ITP desktop session is
required or started.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.bridge.automation import BridgeController  # noqa: E402
from itpeasy.bridge.window import WindowInfo  # noqa: E402
from itpeasy.clipboard.win32 import load_dump_dir  # noqa: E402
from itpeasy.dsl.compiler import (  # noqa: E402
    compile_project,
    compile_screen,
    compile_widget_steps,
)
from itpeasy.dsl.models import ProjectSpec, ScreenSpec  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    encode_property_stream,
    parse_property_stream,
)
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "V1R7C03SPC2"
COPY_INFO = "InoTouchPad/ScreenContents/copyInfo"


def _widget(**overrides: object) -> dict:
    base = {
        "type": "text",
        "name": "Lbl",
        "x": 10,
        "y": 10,
        "width": 160,
        "height": 32,
        "text": "标签",
    }
    base.update(overrides)
    return base


class _ScreenPropsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        res = ProfileRegistry().resolve("V1R7C03SPC2")
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        self.adapter = res.adapter

    def _compile(self, raw: dict, **kwargs: object):
        return compile_screen(
            ScreenSpec.from_dict(raw),
            target_version="V1R7C03SPC2",
            **kwargs,
        )

    def _spd(self, items: list[tuple[str, bytes]]) -> list:
        """Return the parsed ``screenPropertyData`` property list from copyInfo."""
        ci = self.adapter.parse_copy_info(dict(items)[COPY_INFO])
        return parse_property_stream(ci["screenPropertyData"].value, qt_major=5)

    def _spd_map(self, items: list[tuple[str, bytes]]) -> dict:
        return {p.key: p.value for p in self._spd(items)}

    def _keys(self, items: list[tuple[str, bytes]]) -> list[str]:
        return [p.key for p in self._spd(items)]


class TestDefaultByteEquivalence(_ScreenPropsTestBase):
    """No extra fields -> the stream matches the existing fixtures."""

    def test_normal_default_keys_match_fixture(self) -> None:
        fmts = load_dump_dir(FIXTURES / "whole_screen_copy")
        fixture_keys = self._keys([(COPY_INFO, fmts[COPY_INFO])])
        self.assertEqual(
            fixture_keys, ["zMaxValue", "zMinValue", "backgroundBrush", "templateIds"]
        )
        compiled = self._compile(
            {"screen_name": "N", "widgets": [_widget()]}, paste_scope="whole_screen"
        )
        self.assertEqual(self._keys(compiled.clipboard_items), fixture_keys)

    def test_popup_default_keys_match_fixture(self) -> None:
        fmts = load_dump_dir(FIXTURES / "popup_screen")
        fixture_keys = self._keys([(COPY_INFO, fmts[COPY_INFO])])
        self.assertEqual(
            fixture_keys,
            ["zMaxValue", "zMinValue", "backgroundBrush", "sceneRect", "isTitleEnabled"],
        )
        compiled = self._compile(
            {"screen_name": "P", "screen_kind": "popup", "widgets": [_widget()]},
            paste_scope="whole_screen",
        )
        self.assertEqual(self._keys(compiled.clipboard_items), fixture_keys)

    def test_template_default_keys_and_z_sentinels(self) -> None:
        fmts = load_dump_dir(FIXTURES / "template_screen")
        fixture = self._spd_map([(COPY_INFO, fmts[COPY_INFO])])
        self.assertEqual(fixture["zMaxValue"], -65535.0)
        self.assertEqual(fixture["zMinValue"], -65536.0)
        compiled = self._compile(
            {"screen_name": "T", "screen_kind": "template", "widgets": [_widget()]},
            paste_scope="whole_screen",
        )
        spd = self._spd_map(compiled.clipboard_items)
        self.assertEqual(list(spd), ["zMaxValue", "zMinValue", "backgroundBrush"])
        self.assertEqual(spd["zMaxValue"], -65535.0)
        self.assertEqual(spd["zMinValue"], -65536.0)

    def test_screen_property_stream_roundtrips_byte_identically(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "R",
                "widgets": [_widget()],
                "show_template": False,
                "screen_animation": 6,
                "z_max_value": 19.0,
                "z_min_value": 2.0,
                "i18n_fonts_hex": "00ff10ae",
            },
            paste_scope="whole_screen",
        )
        ci = self.adapter.parse_copy_info(dict(compiled.clipboard_items)[COPY_INFO])
        raw = ci["screenPropertyData"].value
        props = parse_property_stream(raw, qt_major=5)
        self.assertEqual(encode_property_stream(props, qt_major=5), raw)


class TestIndividualProperties(_ScreenPropsTestBase):
    def test_show_template_only_false_is_carried(self) -> None:
        false_compiled = self._compile(
            {"screen_name": "N", "widgets": [_widget()], "show_template": False},
            paste_scope="whole_screen",
        )
        self.assertEqual(self._spd_map(false_compiled.clipboard_items)["showTemplate"], False)
        self.assertEqual(
            self._spd(false_compiled.clipboard_items)[-1].key, "showTemplate"
        )

        for value in (True, None):
            with self.subTest(show_template=value):
                raw = {"screen_name": "N", "widgets": [_widget()]}
                if value is not None:
                    raw["show_template"] = value
                compiled = self._compile(raw, paste_scope="whole_screen")
                self.assertNotIn("showTemplate", self._spd_map(compiled.clipboard_items))

    def test_is_modal_popup_only_and_skipped_with_warning_on_others(self) -> None:
        popup = self._compile(
            {
                "screen_name": "P",
                "screen_kind": "popup",
                "widgets": [_widget()],
                "is_modal": False,
            },
            paste_scope="whole_screen",
        )
        self.assertEqual(self._spd_map(popup.clipboard_items)["isModal"], False)

        normal = self._compile(
            {"screen_name": "N", "widgets": [_widget()], "is_modal": True},
            paste_scope="whole_screen",
        )
        self.assertNotIn("isModal", self._spd_map(normal.clipboard_items))
        codes = {w.code for w in normal.validation.warnings}
        self.assertIn("SCREEN_IS_MODAL_SKIPPED", codes)

    def test_screen_animation_int_any_kind(self) -> None:
        for kind in ("normal", "popup", "template"):
            with self.subTest(kind=kind):
                compiled = self._compile(
                    {
                        "screen_name": "A",
                        "screen_kind": kind,
                        "widgets": [_widget()],
                        "screen_animation": 6,
                    },
                    paste_scope="whole_screen",
                )
                spd = self._spd(compiled.clipboard_items)
                anim = [p for p in spd if p.key == "ScreenAnimation"][0]
                self.assertEqual(anim.qtype, 2)
                self.assertEqual(anim.value, 6)

    def test_explicit_z_bounds_override_derived_defaults(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "Z",
                "widgets": [_widget()],
                "z_max_value": 19.0,
                "z_min_value": 2.0,
            },
            paste_scope="whole_screen",
        )
        spd = self._spd_map(compiled.clipboard_items)
        self.assertEqual(spd["zMaxValue"], 19.0)
        self.assertEqual(spd["zMinValue"], 2.0)
        # Defaults would have been len(widgets)+2 == 3 / 0.
        self.assertNotEqual(spd["zMaxValue"], 3.0)

    def test_i18n_fonts_hex_is_last_qbytearray(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "F",
                "widgets": [_widget()],
                "i18n_fonts_hex": "0000000c00ff",
            },
            paste_scope="whole_screen",
        )
        spd = self._spd(compiled.clipboard_items)
        self.assertEqual(spd[-1].key, "i18nFonts")
        self.assertEqual(spd[-1].qtype, 12)
        self.assertEqual(bytes(spd[-1].value), bytes.fromhex("0000000c00ff"))

    def test_invalid_i18n_fonts_hex_warns_and_is_dropped(self) -> None:
        compiled = self._compile(
            {"screen_name": "F", "widgets": [_widget()], "i18n_fonts_hex": "not-hex"},
            paste_scope="whole_screen",
        )
        self.assertNotIn("i18nFonts", self._spd_map(compiled.clipboard_items))
        codes = {w.code for w in compiled.validation.warnings}
        self.assertIn("SCREEN_I18N_FONTS_INVALID_HEX", codes)

    def test_popup_title_is_carried_before_is_title_enabled(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "P",
                "screen_kind": "popup",
                "widgets": [_widget()],
                "is_modal": True,
                "title": "独立标题",
            },
            paste_scope="whole_screen",
        )
        spd = self._spd(compiled.clipboard_items)
        self.assertEqual(
            [p.key for p in spd],
            [
                "zMaxValue",
                "zMinValue",
                "backgroundBrush",
                "sceneRect",
                "isModal",
                "title",
                "isTitleEnabled",
            ],
        )
        title = [p for p in spd if p.key == "title"][0]
        self.assertEqual(title.qtype, 10)
        self.assertEqual(title.value, "独立标题")
        i18n = self.adapter.parse_copy_info(dict(compiled.clipboard_items)[COPY_INFO])[
            "screenI18n"
        ].value
        self.assertIn(b'zh_CN="\xe7\x8b\xac\xe7\xab\x8b\xe6\xa0\x87\xe9\xa2\x98"', i18n)
        self.assertIn(b'refId="100"', i18n)
        self.assertIn(b'propName="title"', i18n)
        codes = {w.code for w in compiled.validation.warnings}
        self.assertNotIn("SCREEN_POPUP_TITLE_NOT_CARRIED", codes)


class TestScopeAndSteps(_ScreenPropsTestBase):
    def test_widgets_scope_never_carries_screen_props(self) -> None:
        raw = {
            "screen_name": "N",
            "widgets": [_widget()],
            "show_template": False,
            "is_modal": True,
            "screen_animation": 6,
            "z_max_value": 19.0,
            "i18n_fonts_hex": "00ff",
        }
        compiled = self._compile(raw, paste_scope="widgets")
        # Canvas paste copyInfo exists but has no screenPropertyData carrier.
        ci = self.adapter.parse_copy_info(dict(compiled.clipboard_items)[COPY_INFO])
        self.assertNotIn("screenPropertyData", ci)
        # The whole-screen-only warnings must not fire for the widgets scope.
        codes = {w.code for w in compiled.validation.warnings}
        self.assertNotIn("SCREEN_IS_MODAL_SKIPPED", codes)
        self.assertNotIn("SCREEN_POPUP_TITLE_NOT_CARRIED", codes)

    def test_widget_steps_seed_carries_props_steps_do_not(self) -> None:
        raw = {
            "screen_name": "N",
            "widgets": [_widget(name="A"), _widget(name="B", y=60)],
            "screen_animation": 6,
            "z_max_value": 19.0,
            "i18n_fonts_hex": "00ff10",
        }
        steps = compile_widget_steps(
            ScreenSpec.from_dict(raw),
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        seed = self._spd_map(steps.whole_screen_seed_items)
        self.assertEqual(seed["ScreenAnimation"], 6)
        self.assertEqual(seed["zMaxValue"], 19.0)
        self.assertEqual(bytes(seed["i18nFonts"]), bytes.fromhex("00ff10"))
        # Per-widget canvas payloads carry no screenPropertyData.
        for per_widget in steps.per_widget_items:
            ci = self.adapter.parse_copy_info(dict(per_widget)[COPY_INFO])
            self.assertNotIn("screenPropertyData", ci)
        # The whole-screen-only warning is emitted once, not per payload build.
        codes = [w.code for w in steps.validation.warnings]
        self.assertEqual(codes.count("SCREEN_POPUP_TITLE_NOT_CARRIED"), 0)

    def test_project_compile_carries_props_per_screen(self) -> None:
        project = ProjectSpec.from_dict(
            {
                "popups": [
                    {
                        "screen_key": "pop",
                        "screen_name": "弹窗",
                        "widgets": [_widget()],
                        "is_modal": False,
                        "title": "弹窗标题",
                        "screen_animation": 3,
                    }
                ],
                "screens": [
                    {
                        "screen_key": "main",
                        "screen_name": "主画面",
                        "widgets": [_widget()],
                        "show_template": False,
                        "z_max_value": 19.0,
                        "z_min_value": 2.0,
                    }
                ],
            }
        )
        val, compiled_map = compile_project(
            project, target_version="V1R7C03SPC2"
        )
        self.assertTrue(val.valid, msg=[e.message for e in val.errors])
        pop = self._spd_map(compiled_map["pop"].clipboard_items)
        self.assertEqual(pop["isModal"], False)
        self.assertEqual(pop["title"], "弹窗标题")
        self.assertEqual(pop["ScreenAnimation"], 3)
        main = self._spd_map(compiled_map["main"].clipboard_items)
        self.assertEqual(main["showTemplate"], False)
        self.assertEqual(main["zMaxValue"], 19.0)
        self.assertEqual(main["zMinValue"], 2.0)


class TestBridgeWiring(_ScreenPropsTestBase):
    def _fake_win(self, hwnd: int = 0x4444) -> WindowInfo:
        return WindowInfo(
            hwnd=hwnd,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

    def test_apply_screen_whole_screen_carries_props(self) -> None:
        written: list[list[tuple[str, bytes]]] = []
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(list(items)),
            window_finder=lambda: [self._fake_win()],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=lambda hwnd, *, screen_kind="normal": {
                "ok": True,
                "pasted": True,
                "new_screen_id": 7,
                "new_screen_name": "画面_7",
            },
            key_sender=lambda vk: None,
        )
        spec = ScreenSpec.from_dict(
            {
                "screen_name": "N",
                "widgets": [_widget()],
                "screen_animation": 6,
                "z_max_value": 19.0,
                "i18n_fonts_hex": "00ff10",
            }
        )
        res = ctrl.apply_screen(
            spec,
            mode="auto_paste",
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        spd = self._spd_map(written[0])
        self.assertEqual(spd["ScreenAnimation"], 6)
        self.assertEqual(spd["zMaxValue"], 19.0)
        self.assertEqual(bytes(spd["i18nFonts"]), bytes.fromhex("00ff10"))

    def test_apply_project_seed_carries_props(self) -> None:
        written: list[dict[str, bytes]] = []
        counters = {"normal": 10, "popup": 20, "template": 40001}

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            sid = counters[screen_kind]
            counters[screen_kind] += 1
            return {
                "ok": True,
                "pasted": True,
                "new_screen_id": sid,
                "new_screen_name": f"OCR_{screen_kind}_{sid}",
            }

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [self._fake_win(0x5555)],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=lambda hwnd: {
                "screen_items": [],
                "popup_items": [],
                "template_items": [],
            },
            screen_opener=lambda hwnd, target, *, screen_kind="normal": {
                "ok": True,
                "opened": True,
            },
            key_sender=lambda vk: None,
        )
        proj = ProjectSpec.from_dict(
            {
                "popups": [
                    {
                        "screen_key": "pop",
                        "screen_name": "弹窗",
                        "widgets": [_widget()],
                        "is_modal": False,
                        "title": "弹窗标题",
                    }
                ],
                "screens": [
                    {
                        "screen_key": "main",
                        "screen_name": "主画面",
                        "widgets": [_widget()],
                        "show_template": False,
                        "screen_animation": 6,
                        "z_max_value": 19.0,
                    }
                ],
            }
        )
        res = ctrl.apply_project(
            proj,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok, msg=res.warnings)
        # Seed order is popup then normal (no templates).
        pop_seed = self._spd_map([(COPY_INFO, written[0][COPY_INFO])])
        self.assertEqual(pop_seed["isModal"], False)
        self.assertEqual(pop_seed["title"], "弹窗标题")
        main_seed = self._spd_map([(COPY_INFO, written[1][COPY_INFO])])
        self.assertEqual(main_seed["showTemplate"], False)
        self.assertEqual(main_seed["ScreenAnimation"], 6)
        self.assertEqual(main_seed["zMaxValue"], 19.0)


if __name__ == "__main__":
    unittest.main()