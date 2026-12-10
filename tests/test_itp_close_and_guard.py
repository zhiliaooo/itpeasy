"""Tests for the ITP-open preflight guard and `itp_close_itp` controller flow."""

from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app import file_ops
from itpeasy.app import itp_preflight
from itpeasy.mcp_server.server import TOOL_DEFINITIONS, _tool_needs_desktop_bridge
from itpeasy.runtime.controller import BridgeController
from itpeasy.runtime.window import WindowInfo
from itpeasy.version.registry import ProfileRegistry


def _window(
    *,
    hwnd: int = 100,
    pid: int = 200,
    title: str = "D:/work/demo.hmiproj-IT7150E(1024x768)",
    can_control: bool = True,
    modal: bool = False,
) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd,
        pid=pid,
        title=title,
        class_name="QWidget",
        rect=(0, 0, 1600, 900),
        is_minimized=False,
        can_control=can_control,
        has_modal_dialog=modal,
    )


class TestItpPreflight(unittest.TestCase):
    def test_source_open_only_warns_and_offers_close_tool(self) -> None:
        project = Path("D:/work/demo.hmiproj")
        win = _window(title=str(project) + "-IT7150E(1024x768)")

        def _finder(path: Path) -> list[WindowInfo]:
            return [win] if Path(path) == project else []

        with mock.patch.object(itp_preflight, "find_project_windows", side_effect=_finder):
            hard, warning = itp_preflight.check_itp_open(
                project, output_path=Path("D:/out/demo.hmiproj")
            )
        self.assertIsNone(hard)
        self.assertIsNotNone(warning)
        assert warning is not None
        self.assertTrue(warning["open"])
        actions = [r.get("action") for r in warning["recommendations"]]
        self.assertIn("save_and_close_itp", actions)
        close = next(r for r in warning["recommendations"] if r["action"] == "save_and_close_itp")
        self.assertEqual(close["tool"], "itp_close_itp")
        self.assertTrue(close["arguments"]["save"])
        self.assertIn("continue_anyway", actions)

    def test_output_open_is_hard_blocked_unless_acknowledged(self) -> None:
        project = Path("D:/work/demo.hmiproj")
        out = Path("D:/out/demo.hmiproj")
        target = _window(title=str(out) + "-IT7150E(1024x768)")

        def _finder(path: Path) -> list[WindowInfo]:
            return [target] if Path(path).name == out.name else []

        with mock.patch.object(itp_preflight, "find_project_windows", side_effect=_finder):
            hard, warning = itp_preflight.check_itp_open(project, output_path=out)
            self.assertIsNotNone(hard)
            assert hard is not None
            self.assertFalse(hard["ok"])
            self.assertTrue(hard["needs_user_input"])
            self.assertEqual(hard["error_code"], "ITP_PROJECT_OPEN")
            self.assertEqual(
                hard["itp_open"]["recommendations"][0]["tool"], "itp_close_itp"
            )
            self.assertIsNone(warning)

            hard2, warning2 = itp_preflight.check_itp_open(
                project, output_path=out, acknowledge=True
            )
            self.assertIsNone(hard2)
            self.assertIsNotNone(warning2)

    def test_in_place_output_of_open_project_is_blocked(self) -> None:
        project = Path("D:/work/demo.hmiproj")
        win = _window(title=str(project) + "-IT7150E(1024x768)")
        with mock.patch.object(itp_preflight, "find_project_windows", return_value=[win]):
            hard, warning = itp_preflight.check_itp_open(
                project, output_path=project
            )
        self.assertIsNotNone(hard)
        assert hard is not None
        self.assertEqual(hard["error_code"], "ITP_PROJECT_OPEN")
        self.assertIsNone(warning)

    def test_not_open_returns_nothing(self) -> None:
        with mock.patch.object(itp_preflight, "find_project_windows", return_value=[]):
            hard, warning = itp_preflight.check_itp_open(
                Path("D:/work/demo.hmiproj"), output_path=Path("D:/out/demo.hmiproj")
            )
        self.assertIsNone(hard)
        self.assertIsNone(warning)

    def test_append_returns_hard_error_without_running_backend(self) -> None:
        hard = {
            "ok": False,
            "needs_user_input": True,
            "error_code": "ITP_PROJECT_OPEN",
            "error": "open",
        }
        with mock.patch.object(file_ops, "check_itp_open", return_value=(hard, None)):
            with mock.patch.object(file_ops, "append_to_hmiproj") as backend:
                result = file_ops.append_hmiproj_spec(
                    "D:/work/demo.hmiproj", "D:/out", action="widgets", target=1, widgets=[]
                )
        self.assertEqual(result, hard)
        backend.assert_not_called()


class TestCloseItpController(unittest.TestCase):
    def _controller(self, sent: list[list[str]]) -> BridgeController:
        return BridgeController(
            capture_dir=Path(tempfile.gettempdir()) / "itpeasy_close_test",
            registry=ProfileRegistry(),
            key_sequence_sender=lambda keys: sent.append([str(k) for k in keys]),
        )

    def test_no_open_window_is_noop(self) -> None:
        controller = self._controller([])
        with mock.patch(
            "itpeasy.runtime.controller.find_project_windows", return_value=[]
        ):
            result = controller.close_itp_project("D:/work/demo.hmiproj")
        self.assertTrue(result["ok"])
        self.assertTrue(result["already_closed"])

    def test_multiple_windows_are_refused(self) -> None:
        controller = self._controller([])
        wins = [_window(hwnd=1, pid=2), _window(hwnd=3, pid=4)]
        with mock.patch(
            "itpeasy.runtime.controller.find_project_windows", return_value=wins
        ):
            result = controller.close_itp_project("D:/work/demo.hmiproj")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "ITP_MULTIPLE_WINDOWS")

    def test_uipi_mismatch_returns_guidance(self) -> None:
        controller = self._controller([])
        win = _window(can_control=False)
        with mock.patch(
            "itpeasy.runtime.controller.find_project_windows", return_value=[win]
        ):
            result = controller.close_itp_project("D:/work/demo.hmiproj")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "UIPI_PRIVILEGE_MISMATCH")
        actions = [r.get("action") for r in result["recommendations"]]
        self.assertIn("relaunch_itp_non_elevated", actions)
        self.assertIn("install_bridge", actions)

    def test_save_then_close_with_save_dialog(self) -> None:
        sent: list[list[str]] = []
        controller = self._controller(sent)
        win = _window()
        with tempfile.TemporaryDirectory(prefix="itpeasy_close_") as tmp:
            project = Path(tmp) / "demo.hmiproj"
            project.write_bytes(b"initial")
            dialog = {
                "hwnd": 500,
                "pid": win.pid,
                "title": "",
                "class_name": "QWidget",
                "rect": (0, 0, 400, 200),
                "enabled": True,
            }
            dialog_calls = {"n": 0}
            alive_state = {"count": 0}
            before_ns = project.stat().st_mtime_ns

            def _dialogs(*_args, **_kwargs):
                dialog_calls["n"] += 1
                return [dialog] if dialog_calls["n"] == 1 else []

            def _key_sender(keys: list[str]) -> None:
                sent.append([str(k) for k in keys])
                if "ctrl+s" in keys:
                    # Deterministic mtime change: the close flow must observe it.
                    os.utime(project, ns=(before_ns + 1_000_000_000, before_ns + 1_000_000_000))
                if "alt+f4" in keys:
                    alive_state["count"] = 0

            controller._key_sequence_sender = _key_sender

            def _alive(_pid: int) -> bool:
                alive_state["count"] += 1
                return alive_state["count"] < 2

            with mock.patch(
                "itpeasy.runtime.controller.find_project_windows", return_value=[win]
            ), mock.patch(
                "itpeasy.runtime.controller.focus_window", return_value=True
            ), mock.patch(
                "itpeasy.runtime.controller.find_process_dialogs",
                side_effect=_dialogs,
            ), mock.patch(
                "itpeasy.runtime.controller.is_pid_alive", side_effect=_alive
            ):
                result = controller.close_itp_project(str(project), save=True)

        self.assertTrue(result["ok"], result)
        self.assertTrue(result["closed"])
        self.assertTrue(result["saved"])
        self.assertGreaterEqual(sent.count(["ctrl+s"]), 1)
        self.assertIn(["alt+f4"], sent)
        self.assertIn(["alt+y"], sent)

    def test_save_false_does_not_send_ctrl_s(self) -> None:
        sent: list[list[str]] = []
        controller = self._controller(sent)
        win = _window()
        with tempfile.TemporaryDirectory(prefix="itpeasy_close_") as tmp:
            project = Path(tmp) / "demo.hmiproj"
            project.write_bytes(b"initial")
            controller._key_sequence_sender = lambda keys: sent.append([str(k) for k in keys])
            with mock.patch(
                "itpeasy.runtime.controller.find_project_windows", return_value=[win]
            ), mock.patch(
                "itpeasy.runtime.controller.focus_window", return_value=True
            ), mock.patch(
                "itpeasy.runtime.controller.find_process_dialogs", return_value=[]
            ), mock.patch(
                "itpeasy.runtime.controller.is_pid_alive", return_value=False
            ):
                result = controller.close_itp_project(str(project), save=False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["saved"])
        self.assertNotIn(["ctrl+s"], sent)


class TestCloseToolDefinition(unittest.TestCase):
    def test_tool_is_registered_and_proxied_to_bridge(self) -> None:
        names = [tool["name"] for tool in TOOL_DEFINITIONS]
        self.assertIn("itp_close_itp", names)
        self.assertTrue(_tool_needs_desktop_bridge("itp_close_itp", {}))

    def test_acknowledge_flag_is_exposed(self) -> None:
        for name in (
            "itp_hmiproj_append",
            "itp_hmiproj_patch",
            "itp_hmiproj_rebuild",
            "itp_import_point_table",
        ):
            tool = next(t for t in TOOL_DEFINITIONS if t["name"] == name)
            self.assertIn("acknowledge_itp_open", tool["inputSchema"]["properties"])


if __name__ == "__main__":
    unittest.main()