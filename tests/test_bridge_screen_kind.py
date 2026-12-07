"""P27-e: whole-screen auto-paste must carry ScreenSpec.screen_kind into the Project Tree hook."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.bridge.automation import BridgeController  # noqa: E402
from itpeasy.bridge.window import WindowInfo  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402

PROJECT_NAME = "itpeasy_test1"
HWND = 0x4444


def _window() -> WindowInfo:
    return WindowInfo(
        hwnd=HWND,
        pid=38064,
        title=f"D:/workspace/hmieasy/itpeasy/{PROJECT_NAME}/{PROJECT_NAME}.hmiproj-IT7150E(1024x768)",
        class_name="QWidget",
        rect=(0, 0, 1920, 1080),
        is_minimized=False,
        can_control=True,
        has_modal_dialog=False,
    )


def _spec(screen_kind: str) -> ScreenSpec:
    return ScreenSpec.from_dict(
        {
            "project_name": PROJECT_NAME,
            "screen_name": f"KindProbe_{screen_kind}",
            "screen_kind": screen_kind,
            "widgets": [
                {
                    "type": "text",
                    "name": "Label",
                    "x": 20,
                    "y": 20,
                    "width": 160,
                    "height": 32,
                    "text": "kind probe",
                }
            ],
        }
    )


class TestWholeScreenScreenKind(unittest.TestCase):
    def _controller(self, tree_paster) -> BridgeController:
        return BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [_window()],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [500, 300]},
            tree_paster=tree_paster,
            key_sender=lambda vk: None,
            foreground_checker=lambda: HWND,
        )

    def test_batch_whole_screen_passes_kind_for_all_screen_kinds(self) -> None:
        for kind in ("normal", "popup", "template"):
            with self.subTest(screen_kind=kind):
                calls: list[tuple[int, str]] = []

                def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
                    calls.append((hwnd, screen_kind))
                    return {"ok": True, "pasted": True, "new_screen_id": 10}

                res = self._controller(_fake_tree_paster).apply_screen(
                    _spec(kind),
                    mode="auto_paste",
                    paste_scope="whole_screen",
                    target_version="V1R7C03SPC2",
                    paste_delay_seconds=0.0,
                )
                self.assertTrue(res.ok)
                self.assertTrue(res.pasted)
                self.assertEqual(res.mode_executed, "auto_paste")
                self.assertEqual(calls, [(HWND, kind)])
                self.assertEqual(res.debug["tree"]["new_screen_id"], 10)
                self.assertFalse(any("screen_kind" in w for w in res.warnings))

    def test_widget_by_widget_whole_screen_seed_passes_kind(self) -> None:
        calls: list[str] = []

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            calls.append(screen_kind)
            return {"ok": True, "pasted": True, "new_screen": {"name": "00002:KindProbe"}}

        res = self._controller(_fake_tree_paster).apply_screen(
            _spec("popup"),
            mode="auto_paste",
            paste_scope="whole_screen",
            paste_strategy="widget_by_widget",
            step_delay_seconds=0.0,
            paste_delay_seconds=0.0,
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(res.strategy_executed, "widget_by_widget")
        self.assertEqual(calls, ["popup"])
        self.assertTrue(res.debug["steps"]["seeded_via_tree"])

    def test_legacy_tree_paster_without_screen_kind_still_works(self) -> None:
        calls: list[int] = []

        def _legacy_tree_paster(hwnd: int) -> dict:
            calls.append(hwnd)
            return {"ok": True, "pasted": True}

        res = self._controller(_legacy_tree_paster).apply_screen(
            _spec("template"),
            mode="auto_paste",
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(calls, [HWND])
        self.assertTrue(any("screen_kind" in w and "template" in w for w in res.warnings))


if __name__ == "__main__":
    unittest.main()