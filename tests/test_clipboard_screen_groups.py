"""P29-d — native ``Group`` rows in whole-screen clipboard payloads."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.bridge.automation import BridgeController, VK_V  # noqa: E402
from itpeasy.bridge.window import WindowInfo  # noqa: E402
from itpeasy.dsl.compiler import compile_screen  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

SCREEN_COPY = "InoTouchPad/ScreenContents/copy"
COPY_INFO = "InoTouchPad/ScreenContents/copyInfo"


def _button(name: str, x: int = 10) -> dict:
    return {
        "type": "button",
        "name": name,
        "x": x,
        "y": 10,
        "width": 120,
        "height": 44,
        "text": name,
    }


class _GroupClipboardTestBase(unittest.TestCase):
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

    def _parsed(self, items: list[tuple[str, bytes]]):
        return self.adapter.parse_screen_copy(dict(items)[SCREEN_COPY])


class TestGroupClipboardPayload(_GroupClipboardTestBase):
    def test_group_is_appended_with_child_ids_and_no_geometry(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "S",
                "widgets": [_button("A", 10), _button("B", 160)],
                "groups": [{"name": "G", "children": ["B", "A"]}],
            },
            paste_scope="whole_screen",
        )
        parsed = self._parsed(compiled.clipboard_items)
        self.assertEqual([w.class_name for w in parsed.widgets], ["Button", "Button", "Group"])
        self.assertEqual(parsed.item_id, parsed.widgets[-1].item_id)

        button_ids = [w.item_id for w in parsed.widgets[:2]]
        group = parsed.widgets[-1]
        props = group.prop_map()
        self.assertEqual(
            [p.key for p in group.props],
            [
                "className",
                "section",
                "id",
                "objectName",
                "childIds",
                "controlName",
                "childRroperty",
                "section",
            ],
        )
        self.assertEqual(group.object_name, "G")
        self.assertEqual(int(group.item_id), max(button_ids) + 1)
        self.assertEqual(props["childIds"], f"{button_ids[1]},{button_ids[0]},")
        self.assertNotIn("geometry", props)
        self.assertNotIn("pos", props)
        self.assertNotIn("z", props)
        self.assertNotIn("transform", props)

        # The whole-screen stream still round-trips byte-identically.
        self.assertEqual(self.adapter.encode_screen_copy(parsed), dict(compiled.clipboard_items)[SCREEN_COPY])

    def test_multiple_groups_get_sequential_ids(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "S",
                "widgets": [_button("A"), _button("B", 150), _button("C", 290)],
                "groups": [
                    {"name": "G1", "children": ["A", "B"]},
                    {"name": "G2", "children": ["C"]},
                ],
            },
            paste_scope="whole_screen",
        )
        parsed = self._parsed(compiled.clipboard_items)
        groups = [w for w in parsed.widgets if w.class_name == "Group"]
        self.assertEqual([g.object_name for g in groups], ["G1", "G2"])
        self.assertEqual([g.item_id for g in groups], [20004, 20005])
        self.assertEqual(groups[0].prop_map()["childIds"], "20001,20002,")
        self.assertEqual(groups[1].prop_map()["childIds"], "20003,")
        self.assertEqual(parsed.item_id, 20005)

    def test_widgets_scope_does_not_carry_groups(self) -> None:
        compiled = self._compile(
            {
                "screen_name": "S",
                "widgets": [_button("A"), _button("B", 150)],
                "groups": [{"name": "G", "children": ["A", "B"]}],
            },
            paste_scope="widgets",
        )
        parsed = self.adapter.parse_screen_copy(
            dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        )
        self.assertEqual([w.class_name for w in parsed.widgets], ["Button", "Button"])
        self.assertEqual(len(compiled.widgets), 2)
        self.assertNotIn("screenPropertyData", self.adapter.parse_copy_info(dict(compiled.clipboard_items)[COPY_INFO]))

    def test_one_widget_seed_skips_group_with_missing_children(self) -> None:
        """The widget-by-widget seed compiles only one block; no dangling childIds."""
        # Simulate the seed's one-widget payload through the public compiler API.
        from itpeasy.dsl.compiler import compile_widget_steps

        spec = ScreenSpec.from_dict(
            {
                "screen_name": "S",
                "widgets": [_button("A"), _button("B", 150)],
                "groups": [{"name": "G", "children": ["A", "B"]}],
            }
        )
        steps = compile_widget_steps(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        seed = self._parsed(steps.whole_screen_seed_items)
        self.assertEqual([w.class_name for w in seed.widgets], ["Button"])
        self.assertNotIn("Group", [w.class_name for w in seed.widgets])

    def test_group_completeness_guard_rejects_partial_payload(self) -> None:
        from itpeasy.bridge.automation import _group_payload_is_complete
        from itpeasy.dsl.compiler import compile_widget_steps

        spec = ScreenSpec.from_dict(
            {
                "screen_name": "S",
                "widgets": [_button("A"), _button("B", 150)],
                "groups": [{"name": "G", "children": ["A", "B"]}],
            }
        )
        steps = compile_widget_steps(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        self.assertFalse(
            _group_payload_is_complete(
                self.adapter, steps.whole_screen_seed_items, spec.groups
            )
        )
        full = compile_screen(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(
            _group_payload_is_complete(self.adapter, full.clipboard_items, spec.groups)
        )


class _ApplyProjectHarness:
    """Fake desktop seam that models one tree paste per screen plus widget pastes."""

    def __init__(self, adapter: V1R7C03SPC2Adapter) -> None:
        self.adapter = adapter
        self.window = WindowInfo(
            hwnd=0x5555,
            pid=38065,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        self.written: list[dict[str, bytes]] = []
        self.screen_widgets: dict[int, list[str]] = {}
        self.seed_order: list[int] = []
        self.opened: list[int | str] = []
        self.next_sid = 10
        self.current_sid: int | None = None

    def writer(self, items) -> None:
        self.written.append(dict(items))

    def tree_paster(self, hwnd: int, *, screen_kind: str = "normal") -> dict:
        sid = self.next_sid
        self.next_sid += 1
        seed = self.adapter.parse_screen_copy(self.written[-1][SCREEN_COPY])
        self.screen_widgets[sid] = [w.object_name for w in seed.widgets]
        self.seed_order.append(sid)
        return {"ok": True, "pasted": True, "new_screen_id": sid, "new_screen_name": f"OCR_{sid}"}

    def opener(self, hwnd: int, target: int | str, *, screen_kind: str = "normal") -> dict:
        self.opened.append(target)
        self.current_sid = int(target)
        return {"ok": True, "opened": True}

    def canvas(self, hwnd: int) -> dict:
        return {"clicked": True}

    def key_sender(self, vk: int) -> None:
        if vk == VK_V and self.current_sid is not None:
            pasted = self.adapter.parse_screen_copy(
                self.written[-1]["InoTouchPad/Screen/copy"]
            )
            self.screen_widgets[self.current_sid].extend(w.object_name for w in pasted.widgets)

    def key_sequence(self, steps: list[str]) -> None:
        if self.current_sid is None:
            return
        if any(str(step).strip().lower() == "delete" for step in steps):
            self.screen_widgets[self.current_sid] = []

    def controller(self) -> BridgeController:
        return BridgeController(
            clipboard_writer=self.writer,
            window_finder=lambda: [self.window],
            window_focuser=lambda hwnd: True,
            canvas_clicker=self.canvas,
            tree_paster=self.tree_paster,
            tree_inspector=lambda hwnd: {"screen_items": [], "screen_count": 0, "max_screens": 512},
            screen_opener=self.opener,
            key_sender=self.key_sender,
            key_sequence_sender=self.key_sequence,
        )


class TestGroupApplyProjectWiring(_GroupClipboardTestBase):
    def test_apply_project_pastes_group_rows_once_and_skips_stage_two(self) -> None:
        from itpeasy.dsl.models import ProjectSpec

        harness = _ApplyProjectHarness(self.adapter)
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "grouped",
                        "screen_name": "分组画面",
                        "widgets": [_button("A"), _button("B", 150)],
                        "groups": [{"name": "G", "children": ["A", "B"]}],
                    }
                ]
            }
        )
        res = harness.controller().apply_project(
            project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )

        self.assertTrue(res.ok, msg=res.warnings)
        # One whole-screen payload, one tree paste, no stage-2 open/paste.
        self.assertEqual(len(harness.written), 1)
        self.assertEqual(harness.seed_order, [10])
        self.assertEqual(harness.opened, [])
        self.assertEqual(harness.screen_widgets[10], ["A", "B", "G"])
        self.assertEqual(harness.screen_widgets[10].count("A"), 1)
        self.assertEqual(harness.screen_widgets[10].count("B"), 1)

        parsed = self.adapter.parse_screen_copy(harness.written[0][SCREEN_COPY])
        group = parsed.widgets[-1]
        self.assertEqual(group.class_name, "Group")
        self.assertEqual(group.object_name, "G")
        self.assertEqual(group.prop_map()["childIds"], "20001,20002,")
        self.assertFalse(
            any("did not create Group rows" in warning for warning in res.warnings),
            msg=res.warnings,
        )

    def test_clipboard_only_keeps_group_warning(self) -> None:
        from itpeasy.dsl.models import ProjectSpec

        harness = _ApplyProjectHarness(self.adapter)
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "grouped",
                        "screen_name": "分组预览",
                        "widgets": [_button("A")],
                        "groups": [{"name": "G", "children": ["A"]}],
                    }
                ]
            }
        )
        res = harness.controller().apply_project(
            project,
            mode="clipboard_only",
            target_version="V1R7C03SPC2",
        )

        self.assertTrue(res.ok, msg=res.warnings)
        self.assertEqual(res.mode_executed, "clipboard_only")
        self.assertEqual(len(harness.written), 1)
        group_warnings = [
            warning for warning in res.warnings if "did not create Group rows" in warning
        ]
        self.assertEqual(len(group_warnings), 1, msg=res.warnings)
        self.assertIn("clipboard_only", group_warnings[0])
        self.assertIn("分组预览", group_warnings[0])

    def test_apply_project_falls_back_and_keeps_warning_when_group_is_unsafe(self) -> None:
        from itpeasy.dsl.models import ProjectSpec

        harness = _ApplyProjectHarness(self.adapter)
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "grouped_nav",
                        "screen_name": "分组导航",
                        "widgets": [
                            {
                                "type": "button",
                                "name": "NavBtn",
                                "x": 10,
                                "y": 10,
                                "width": 100,
                                "height": 40,
                                "text": "跳转",
                                "navigate_to": "plain",
                            },
                            {"type": "text", "name": "Lbl", "x": 10, "y": 60, "width": 100, "height": 30, "text": "L"},
                        ],
                        "groups": [{"name": "G", "children": ["NavBtn", "Lbl"]}],
                    },
                    {
                        "screen_key": "plain",
                        "screen_name": "落点",
                        "widgets": [
                            {"type": "text", "name": "T", "x": 10, "y": 10, "width": 100, "height": 30, "text": "T"}
                        ],
                    },
                ]
            }
        )
        res = harness.controller().apply_project(
            project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )

        self.assertTrue(res.ok, msg=res.warnings)
        grouped_sid, plain_sid = harness.seed_order
        # The Group-free stage-2 payload carries the real widgets exactly once and
        # never claims to have created a Group row.
        self.assertEqual(harness.screen_widgets[grouped_sid], ["NavBtn", "Lbl"])
        self.assertNotIn("G", harness.screen_widgets[grouped_sid])
        self.assertEqual(harness.screen_widgets[grouped_sid].count("NavBtn"), 1)
        self.assertNotIn("__itpeasy_seed__", harness.screen_widgets[grouped_sid])
        self.assertEqual(harness.screen_widgets[plain_sid], ["T"])

        group_warnings = [
            warning for warning in res.warnings if "did not create Group rows" in warning
        ]
        self.assertEqual(len(group_warnings), 1, msg=res.warnings)
        self.assertIn("分组导航", group_warnings[0])


class TestGroupBridgeWiring(_GroupClipboardTestBase):
    def _fake_win(self) -> WindowInfo:
        return WindowInfo(
            hwnd=0x4444,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

    def test_apply_screen_whole_screen_carries_group(self) -> None:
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
                "screen_name": "S",
                "widgets": [_button("A"), _button("B", 150)],
                "groups": [{"name": "G", "children": ["A", "B"]}],
            }
        )
        res = ctrl.apply_screen(
            spec,
            mode="auto_paste",
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok, msg=res.warnings)
        parsed = self._parsed(written[0])
        self.assertEqual(parsed.widgets[-1].class_name, "Group")
        self.assertEqual(parsed.widgets[-1].prop_map()["childIds"], "20001,20002,")


if __name__ == "__main__":
    unittest.main()