"""Structured UIPI privilege-mismatch diagnostics and recovery guidance.

These tests never touch a real InoTouchPad process: window discovery, focus,
clipboard writes and key injection are all injected fakes.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app.routing import plan_execution_backend  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.runtime.controller import BridgeController, WindowSelection  # noqa: E402
from itpeasy.runtime.launcher import (  # noqa: E402
    UIPI_ERROR_CODE,
    UIPI_PRIVILEGE_MISMATCH_MESSAGE,
    uipi_recovery_guidance,
)
from itpeasy.runtime.window import WindowInfo  # noqa: E402


def _window(*, can_control: bool) -> WindowInfo:
    return WindowInfo(
        hwnd=0x9999,
        pid=999,
        title="InoTouchPad - demo.hmiproj",
        class_name="QWidget",
        rect=(0, 0, 1280, 800),
        is_minimized=False,
        can_control=can_control,
        has_modal_dialog=False,
    )


def _spec_dict() -> dict:
    return {
        "dsl_version": "1.0",
        "project_name": "demo",
        "canvas": {"width": 1024, "height": 768},
        "widgets": [
            {
                "type": "text",
                "name": "Lbl1",
                "x": 36,
                "y": 36,
                "width": 160,
                "height": 32,
                "text": "hello",
            }
        ],
    }


def _fake_doctor(*, file_ready: bool = True) -> dict:
    return {
        "file_backend": {
            "ready": file_ready,
            "default_base_project": "C:/itp/examples/button/button.hmiproj",
            "issues": [],
        },
        "desktop_bridge": {"uiaccess_installed": True, "running": True},
    }


class TestUipiRecoveryGuidance(unittest.TestCase):
    def test_elevated_window_yields_structured_recommendations(self) -> None:
        payload = uipi_recovery_guidance(_window(can_control=False))

        self.assertFalse(payload["ok"])
        self.assertFalse(payload["can_control"])
        self.assertEqual(payload["error_code"], "UIPI_PRIVILEGE_MISMATCH")
        self.assertEqual(payload["error_code"], UIPI_ERROR_CODE)
        self.assertEqual(payload["error"], UIPI_PRIVILEGE_MISMATCH_MESSAGE)

        actions = {rec["action"]: rec for rec in payload["recommendations"]}
        self.assertEqual(
            set(actions),
            {"relaunch_itp_non_elevated", "install_bridge", "clipboard_only"},
        )
        self.assertEqual(actions["relaunch_itp_non_elevated"]["tool"], "itp_launch_itp")
        self.assertEqual(actions["relaunch_itp_non_elevated"]["arguments"], {})
        self.assertIn("RunAsInvoker", actions["relaunch_itp_non_elevated"]["note"])
        self.assertEqual(actions["install_bridge"]["command"], "itpeasy bridge install")
        self.assertIn("UIAccess", actions["install_bridge"]["note"])
        self.assertIn("clipboard_only", actions["clipboard_only"]["note"])

    def test_project_path_is_forwarded_to_relaunch_arguments(self) -> None:
        payload = uipi_recovery_guidance(
            _window(can_control=False),
            project_path="D:/proj/demo/demo.hmiproj",
        )
        relaunch = payload["recommendations"][0]
        self.assertEqual(relaunch["action"], "relaunch_itp_non_elevated")
        self.assertEqual(
            relaunch["arguments"], {"project_path": "D:/proj/demo/demo.hmiproj"}
        )

    def test_controllable_window_returns_ok(self) -> None:
        payload = uipi_recovery_guidance(_window(can_control=True))
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["can_control"])
        self.assertIsNone(payload["error_code"])
        self.assertEqual(payload["recommendations"], [])

    def test_accepts_routing_window_dicts(self) -> None:
        payload = uipi_recovery_guidance({"hwnd": 1, "can_control": False})
        self.assertEqual(payload["error_code"], UIPI_ERROR_CODE)
        self.assertEqual(len(payload["recommendations"]), 3)


class TestControllerUipiDiagnostics(unittest.TestCase):
    def _controller(self, window: WindowInfo, *, keys: list[int] | None = None) -> BridgeController:
        return BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [window],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: None,
            tree_paster=lambda hwnd: {"ok": True, "pasted": True},
            key_sender=lambda vk: (keys if keys is not None else []).append(vk),
        )

    def test_select_safe_window_keeps_legacy_tuple_and_carries_diagnostic(self) -> None:
        ctrl = self._controller(_window(can_control=False))

        selection = ctrl._select_safe_window()

        # Legacy callers still unpack exactly as before.
        win, reason = selection
        self.assertIsNone(win)
        self.assertIn("UIPI", reason or "")
        self.assertEqual(reason, UIPI_PRIVILEGE_MISMATCH_MESSAGE)

        self.assertIsInstance(selection, WindowSelection)
        self.assertIsNone(selection.window)
        self.assertEqual(selection.reason, reason)
        assert selection.diagnostic is not None
        self.assertEqual(selection.diagnostic["error_code"], UIPI_ERROR_CODE)
        self.assertEqual(len(selection.diagnostic["recommendations"]), 3)

    def test_select_safe_window_has_no_diagnostic_when_controllable(self) -> None:
        ctrl = self._controller(_window(can_control=True))

        selection = ctrl._select_safe_window()

        self.assertIsNotNone(selection.window)
        self.assertIsNone(selection.reason)
        self.assertIsNone(selection.diagnostic)
        self.assertIsNone(ctrl.last_window_diagnostic())

    def test_focus_path_returns_uipi_structure(self) -> None:
        ctrl = self._controller(_window(can_control=False))

        result = ctrl.focus_itp()

        self.assertFalse(result["ok"])
        self.assertFalse(result["focused"])
        self.assertIn("UIPI", result["error"] or "")
        self.assertEqual(result["error_code"], UIPI_ERROR_CODE)
        actions = {rec["action"] for rec in result["recommendations"]}
        self.assertEqual(
            actions,
            {"relaunch_itp_non_elevated", "install_bridge", "clipboard_only"},
        )

    def test_paste_path_degrades_and_exposes_diagnostic(self) -> None:
        keys: list[int] = []
        ctrl = self._controller(_window(can_control=False), keys=keys)

        result = ctrl.apply_screen(
            ScreenSpec.from_dict(_spec_dict()),
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )

        self.assertTrue(result.ok)
        self.assertTrue(result.clipboard_written)
        self.assertFalse(result.pasted)
        self.assertEqual(result.mode_executed, "clipboard_only")
        self.assertIn("UIPI", result.downgrade_reason or "")
        self.assertEqual(keys, [])

        diagnostic = ctrl.last_window_diagnostic()
        assert diagnostic is not None
        self.assertEqual(diagnostic["error_code"], UIPI_ERROR_CODE)
        self.assertEqual(len(diagnostic["recommendations"]), 3)


class TestRoutingReusesUipiGuidance(unittest.TestCase):
    def test_elevated_open_window_attaches_guidance_and_reuses_notes(self) -> None:
        plan = plan_execution_backend(
            intent="new_screens",
            project_path="D:/proj/demo/demo.hmiproj",
            doctor_report=_fake_doctor(),
            open_windows=[
                {
                    "hwnd": 1001,
                    "pid": 2002,
                    "title": "D:/proj/demo/demo.hmiproj-IT7150E",
                    "can_control": False,
                    "has_modal_dialog": False,
                }
            ],
        )

        self.assertEqual(plan["clipboard_mode"], "clipboard_only")
        guidance = plan["uipi_guidance"]
        assert guidance is not None
        self.assertEqual(guidance["error_code"], UIPI_ERROR_CODE)
        self.assertEqual(len(guidance["recommendations"]), 3)
        self.assertIn(
            "RunAsInvoker",
            guidance["recommendations"][0]["note"],
        )
        joined_steps = " ".join(plan["next_steps"])
        self.assertIn("RunAsInvoker", joined_steps)
        self.assertIn("UIAccess", joined_steps)

    def test_controllable_open_window_has_no_guidance(self) -> None:
        plan = plan_execution_backend(
            intent="new_screens",
            project_path="D:/proj/demo/demo.hmiproj",
            doctor_report=_fake_doctor(),
            open_windows=[
                {
                    "hwnd": 1001,
                    "pid": 2002,
                    "title": "D:/proj/demo/demo.hmiproj-IT7150E",
                    "can_control": True,
                    "has_modal_dialog": False,
                }
            ],
        )

        self.assertEqual(plan["clipboard_mode"], "auto_paste")
        self.assertIsNone(plan["uipi_guidance"])


if __name__ == "__main__":
    unittest.main()