"""Tests for deterministic dual-backend routing and automatic vendor base_project discovery."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app import plan_execution_backend, rebuild_hmiproj_spec  # noqa: E402
from itpeasy.backend.file.codec import discover_default_base_project  # noqa: E402
from itpeasy.mcp_server.server import (  # noqa: E402
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    _tool_needs_desktop_bridge,
)
from itpeasy.runtime.controller import BridgeController  # noqa: E402


def _fake_doctor(*, file_ready: bool, default_base: str | None = None, issues: list[str] | None = None) -> dict:
    return {
        "file_backend": {
            "ready": file_ready,
            "default_base_project": default_base,
            "issues": list(issues or ([] if file_ready else ["sqlite_key not configured"])),
        },
        "desktop_bridge": {
            "uiaccess_installed": True,
            "running": True,
        },
    }


def _open_window(title: str = "D:/proj/demo/demo.hmiproj-IT7150E(1024x768)", *, can_control: bool = True) -> dict:
    return {
        "hwnd": 1001,
        "pid": 2002,
        "title": title,
        "can_control": can_control,
        "has_modal_dialog": False,
    }


class TestBackendRoutingPolicy(unittest.TestCase):
    def test_open_project_uses_clipboard_backend(self) -> None:
        plan = plan_execution_backend(
            intent="new_screens",
            project_path="D:/proj/demo/demo.hmiproj",
            doctor_report=_fake_doctor(file_ready=True, default_base="C:/itp/examples/button/button.hmiproj"),
            open_windows=[_open_window()],
        )
        self.assertEqual(plan["preferred_backend"], "clipboard")
        self.assertEqual(plan["recommended_backend"], "clipboard")
        self.assertIsNone(plan["downgraded_from"])
        self.assertTrue(plan["project_is_open"])
        self.assertEqual(plan["clipboard_mode"], "auto_paste")

    def test_closed_project_defaults_to_file_backend_when_ready(self) -> None:
        plan = plan_execution_backend(
            intent="auto",
            project_path="D:/proj/other/other.hmiproj",
            doctor_report=_fake_doctor(file_ready=True, default_base="C:/itp/examples/button/button.hmiproj"),
            open_windows=[_open_window("D:/proj/demo/demo.hmiproj-IT7150E")],
        )
        self.assertFalse(plan["project_is_open"])
        self.assertEqual(plan["preferred_backend"], "file")
        self.assertEqual(plan["recommended_backend"], "file")
        self.assertIsNone(plan["downgraded_from"])

    def test_new_project_defaults_to_file_backend_even_if_another_project_open(self) -> None:
        plan = plan_execution_backend(
            intent="new_project",
            doctor_report=_fake_doctor(file_ready=True, default_base="C:/itp/examples/button/button.hmiproj"),
            open_windows=[_open_window()],
        )
        self.assertFalse(plan["project_is_open"])
        self.assertEqual(plan["preferred_backend"], "file")
        self.assertEqual(plan["recommended_backend"], "file")
        self.assertEqual(plan["default_base_project"], "C:/itp/examples/button/button.hmiproj")

    def test_file_backend_not_ready_always_downgrades_to_clipboard(self) -> None:
        plan = plan_execution_backend(
            intent="new_project",
            doctor_report=_fake_doctor(
                file_ready=False,
                default_base=None,
                issues=[".hmiproj SQLite key is not configured."],
            ),
            open_windows=[_open_window()],
        )
        self.assertEqual(plan["preferred_backend"], "file")
        self.assertEqual(plan["recommended_backend"], "clipboard")
        self.assertEqual(plan["downgraded_from"], "file")
        self.assertIn("SQLite key", plan["downgrade_reason"])
        self.assertEqual(plan["clipboard_mode"], "auto_paste")

    def test_new_project_without_any_base_project_downgrades_to_clipboard(self) -> None:
        plan = plan_execution_backend(
            intent="new_project",
            doctor_report=_fake_doctor(file_ready=True, default_base=None),
            open_windows=[],
            auto_paste_ready=False,
        )
        self.assertEqual(plan["preferred_backend"], "file")
        self.assertEqual(plan["recommended_backend"], "clipboard")
        self.assertEqual(plan["downgraded_from"], "file")
        self.assertIn("base_project", plan["downgrade_reason"])
        self.assertEqual(plan["clipboard_mode"], "clipboard_only")

    def test_open_project_inplace_edit_uses_file_when_ready_else_downgrades_clipboard(self) -> None:
        ready_plan = plan_execution_backend(
            intent="edit_existing_screen",
            project_path="D:/proj/demo/demo.hmiproj",
            doctor_report=_fake_doctor(file_ready=True),
            open_windows=[_open_window()],
        )
        self.assertEqual(ready_plan["recommended_backend"], "file")
        self.assertIsNone(ready_plan["downgraded_from"])

        fallback_plan = plan_execution_backend(
            intent="edit_existing_screen",
            project_path="D:/proj/demo/demo.hmiproj",
            doctor_report=_fake_doctor(file_ready=False, issues=["sqlite_key missing"]),
            open_windows=[_open_window()],
        )
        self.assertEqual(fallback_plan["recommended_backend"], "clipboard")
        self.assertEqual(fallback_plan["downgraded_from"], "file")

    def test_capability_issues_attached_when_spec_provided(self) -> None:
        empty_screen = {
            "dsl_version": "1.0",
            "project_name": "demo",
            "screen_name": "Empty",
            "widgets": [],
        }
        plan = plan_execution_backend(
            intent="new_screens",
            spec=empty_screen,
            doctor_report=_fake_doctor(file_ready=False),
            open_windows=[_open_window()],
        )
        codes = {i["code"] for i in plan["capability_issues"]}
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", codes)


class TestDefaultBaseProjectDiscovery(unittest.TestCase):
    def test_discovers_button_then_demo_then_any_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vendor = Path(tmp)
            other = vendor / "examples" / "aaa" / "aaa.hmiproj"
            other.parent.mkdir(parents=True)
            other.write_bytes(b"hdr")
            self.assertEqual(discover_default_base_project(vendor), other)

            demo = vendor / "examples" / "demo" / "demo.hmiproj"
            demo.parent.mkdir(parents=True)
            demo.write_bytes(b"hdr")
            self.assertEqual(discover_default_base_project(vendor), demo)

            button = vendor / "examples" / "button" / "button.hmiproj"
            button.parent.mkdir(parents=True)
            button.write_bytes(b"hdr")
            self.assertEqual(discover_default_base_project(vendor), button)

    def test_rebuild_hmiproj_spec_uses_auto_discovered_base(self) -> None:
        fake_res = mock.Mock()
        fake_res.integrity_ok = True
        fake_res.still_encrypted = True
        fake_res.to_dict.return_value = {"out_project": "out/button.hmiproj"}
        spec = {
            "dsl_version": "1.1",
            "project_name": "new_proj",
            "screens": [
                {
                    "screen_name": "Main",
                    "widgets": [
                        {"type": "text", "name": "T1", "x": 10, "y": 10, "width": 80, "height": 30, "text": "Hi"}
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            fake_base = Path(tmp) / "button.hmiproj"
            fake_base.write_bytes(b"x")
            with mock.patch(
                "itpeasy.app.file_ops.discover_default_base_project",
                return_value=fake_base,
            ), mock.patch(
                "itpeasy.app.file_ops.rebuild_from_spec",
                return_value=fake_res,
            ) as mock_rebuild:
                payload = rebuild_hmiproj_spec(spec, Path(tmp) / "out")
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["base_project_auto_discovered"])
            self.assertEqual(mock_rebuild.call_args.kwargs["base_project"], fake_base)


class TestMcpPlanBackendTool(unittest.TestCase):
    def test_mcp_exposes_local_itp_plan_backend(self) -> None:
        self.assertIn("itp_plan_backend", LOCAL_ONLY_TOOLS)
        self.assertFalse(_tool_needs_desktop_bridge("itp_plan_backend", {}))
        ctrl = BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [],
        )
        ensurer = mock.Mock()
        mcp = MCPDispatcher(
            controller=ctrl,
            auto_start_bridge=True,
            bridge_ensurer=ensurer,
        )
        with mock.patch(
            "itpeasy.mcp_server.server.plan_execution_backend",
            return_value={"ok": True, "recommended_backend": "clipboard", "downgraded_from": "file"},
        ) as mock_plan:
            resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "itp_plan_backend", "arguments": {"intent": "new_project"}},
                }
            )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["recommended_backend"], "clipboard")
        self.assertEqual(payload["downgraded_from"], "file")
        mock_plan.assert_called_once()
        ensurer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
