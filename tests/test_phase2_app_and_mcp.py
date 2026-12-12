"""Phase 2 (P32-2) tests: app service layer, MCP file/doctor/schema tools, resources, and capability gates."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app import (  # noqa: E402
    get_widget_schema,
    list_mcp_resources,
    read_mcp_resource,
    rebuild_hmiproj_spec,
    run_doctor,
    validate_project_plan,
    validate_screen_plan,
)
from itpeasy.bridge.server import create_bridge_server  # noqa: E402
from itpeasy.dsl.models import ProjectSpec, ScreenSpec  # noqa: E402
from itpeasy.mcp_server.server import (  # noqa: E402
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    _tool_needs_desktop_bridge,
)
from itpeasy.runtime.controller import BridgeController  # noqa: E402
from itpeasy.runtime.models import ProjectApplyResult  # noqa: E402


def _fake_controller() -> BridgeController:
    return BridgeController(
        clipboard_writer=lambda items: None,
        window_finder=lambda: [],
        canvas_clicker=lambda hwnd: None,
    )


class TestAppServices(unittest.TestCase):
    def test_get_widget_schema_summary_and_single_kind(self) -> None:
        summary = get_widget_schema()
        self.assertEqual(summary["profile"], "V1R7C03SPC2")
        self.assertGreaterEqual(summary["widget_count"], 50)
        self.assertGreaterEqual(summary["unsafe_class_count"], 10)
        kinds = {w["kind"] for w in summary["widgets"]}
        self.assertIn("number_field", kinds)
        self.assertIn("button", kinds)

        detail = get_widget_schema("number_field")
        self.assertEqual(detail["class_name"], "NumberIOField")
        self.assertGreater(detail["property_count"], 0)
        self.assertFalse(detail["context_dependent_crash"])

        by_class = get_widget_schema("AlarmQueryView")
        self.assertEqual(by_class["class_name"], "AlarmQueryView")
        self.assertTrue(by_class["context_dependent_crash"])

        with self.assertRaises(KeyError):
            get_widget_schema("nonexistent_widget_xyz")

    def test_run_doctor_returns_structured_sections(self) -> None:
        report = run_doctor(probe_bridge=False)
        for key in (
            "ok",
            "itpeasy_version",
            "python",
            "paths",
            "itp",
            "file_backend",
            "desktop_bridge",
            "optional_capabilities",
            "recommendations",
        ):
            self.assertIn(key, report)
        self.assertIn("capabilities", report["file_backend"])
        self.assertIn("capabilities", report["desktop_bridge"])

    def test_validate_plan_helpers(self) -> None:
        screen = {
            "dsl_version": "1.0",
            "project_name": "demo",
            "screen_name": "Main",
            "widgets": [],
        }
        legacy = validate_screen_plan(screen)
        self.assertNotIn("capability_issues", legacy)

        checked = validate_screen_plan(screen, backend="file", include_backend_name=True)
        self.assertEqual(checked["backend"], "file")
        codes = {i["code"] for i in checked["capability_issues"]}
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", codes)

        proj = {"dsl_version": "1.1", "project_name": "demo", "screens": [screen]}
        proj_checked = validate_project_plan(proj, backend="clipboard")
        self.assertIn(
            "EMPTY_SCREEN_UNSUPPORTED",
            {i["code"] for i in proj_checked["capability_issues"]},
        )


class TestCapabilityGatesAtExecution(unittest.TestCase):
    def test_file_rebuild_gate_rejects_empty_normal_screen_before_disk_write(self) -> None:
        bad_spec = {
            "dsl_version": "1.1",
            "project_name": "demo",
            "screens": [
                {
                    "screen_name": "EmptyMain",
                    "screen_kind": "normal",
                    "widgets": [],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("itpeasy.app.file_ops.rebuild_from_spec") as mock_rebuild:
                with self.assertRaises(ValueError) as ctx:
                    rebuild_hmiproj_spec(
                        bad_spec,
                        Path(tmp) / "out",
                        base_project=Path(tmp) / "base.hmiproj",
                    )
                self.assertIn("EMPTY_SCREEN_UNSUPPORTED", str(ctx.exception))
                mock_rebuild.assert_not_called()

    def test_clipboard_apply_screen_gate_blocks_empty_normal_screen_before_clipboard(self) -> None:
        writes: list = []
        ctrl = BridgeController(
            clipboard_writer=lambda items: writes.append(items),
            window_finder=lambda: [],
        )
        empty_screen = ScreenSpec(screen_name="Empty", screen_kind="normal", widgets=[])
        with self.assertRaises(ValueError) as ctx:
            ctrl.apply_screen(empty_screen, mode="clipboard_only")
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", str(ctx.exception))
        self.assertEqual(writes, [])


class TestMCPToolsAndResources(unittest.TestCase):
    def test_patch_copy_project_dir_defaults_to_true(self) -> None:
        from itpeasy.mcp_server.server import TOOL_DEFINITIONS

        patch_tool = next(
            tool for tool in TOOL_DEFINITIONS if tool["name"] == "itp_hmiproj_patch"
        )
        schema = patch_tool["inputSchema"]["properties"]["copy_project_dir"]
        self.assertIs(schema["default"], True)
        self.assertIn("false", schema["description"])

        mcp = MCPDispatcher(
            controller=_fake_controller(),
            bridge_ensurer=mock.Mock(),
        )
        with mock.patch(
            "itpeasy.mcp_server.server.patch_hmiproj", return_value={"ok": True}
        ) as patched:
            response = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_patch",
                        "arguments": {
                            "project_path": "a.hmiproj",
                            "out_path": "b.hmiproj",
                            "ops": [],
                        },
                    },
                }
            )
        self.assertIsNotNone(response)
        self.assertIs(patched.call_args.kwargs["copy_project_dir"], True)

    def test_app_patch_copy_project_dir_defaults_to_true(self) -> None:
        from itpeasy.app.file_ops import patch_hmiproj

        result = mock.Mock()
        result.to_dict.return_value = {"ok": True}
        result.audit.passed = True
        with mock.patch(
            "itpeasy.app.file_ops.check_itp_open", return_value=(None, None)
        ), mock.patch(
            "itpeasy.app.file_ops.apply_hmiproj_patch", return_value=result
        ) as backend:
            patch_hmiproj("a.hmiproj", "b.hmiproj", [])
        self.assertIs(backend.call_args.kwargs["copy_project_dir"], True)

    def test_initialize_resources_and_local_only_tools(self) -> None:
        ensurer = mock.Mock()
        mcp = MCPDispatcher(
            controller=_fake_controller(),
            auto_start_bridge=True,
            bridge_ensurer=ensurer,
        )
        init_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init_resp is not None
        self.assertIn("resources", init_resp["result"]["capabilities"])
        self.assertIn("tools", init_resp["result"]["capabilities"])

        tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools_resp is not None
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        for expected in (
            "itp_doctor",
            "itp_widget_schema",
            "itp_hmiproj_info",
            "itp_hmiproj_export",
            "itp_hmiproj_rebuild",
        ):
            self.assertIn(expected, tool_names)
            self.assertIn(expected, LOCAL_ONLY_TOOLS)
            self.assertFalse(_tool_needs_desktop_bridge(expected, {}))

        # Calling itp_doctor and itp_widget_schema never wakes the desktop bridge
        doc_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "itp_doctor", "arguments": {"probe_bridge": False}},
            }
        )
        assert doc_resp is not None
        self.assertFalse(doc_resp["result"]["isError"])
        doc_payload = json.loads(doc_resp["result"]["content"][0]["text"])
        self.assertIn("file_backend", doc_payload)

        schema_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "itp_widget_schema", "arguments": {"kind": "button"}},
            }
        )
        assert schema_resp is not None
        self.assertFalse(schema_resp["result"]["isError"])
        schema_payload = json.loads(schema_resp["result"]["content"][0]["text"])
        self.assertEqual(schema_payload["class_name"], "Button")
        ensurer.assert_not_called()

    def test_mcp_resources_list_and_read(self) -> None:
        mcp = MCPDispatcher(controller=_fake_controller())
        list_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
        assert list_resp is not None
        uris = {r["uri"] for r in list_resp["result"]["resources"]}
        self.assertEqual(
            uris,
            {
                "itpeasy://docs/dsl-schema",
                "itpeasy://docs/design-system",
                "itpeasy://docs/qss-cookbook",
                "itpeasy://docs/backend-capabilities",
            },
        )
        for uri in uris:
            read_resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "resources/read",
                    "params": {"uri": uri},
                }
            )
            assert read_resp is not None
            contents = read_resp["result"]["contents"]
            self.assertEqual(len(contents), 1)
            self.assertTrue(contents[0]["text"].strip())

        bad_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "itpeasy://docs/unknown"},
            }
        )
        assert bad_resp is not None
        self.assertEqual(bad_resp["error"]["code"], -32602)

    def test_mcp_hmiproj_tools_delegate_to_app_file_ops(self) -> None:
        mcp = MCPDispatcher(controller=_fake_controller())
        with mock.patch(
            "itpeasy.mcp_server.server.inspect_hmiproj",
            return_value={"ok": True, "screen_count": 3},
        ) as mock_info:
            resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "itp_hmiproj_info", "arguments": {"project_path": "a.hmiproj"}},
                }
            )
            assert resp is not None
            self.assertFalse(resp["result"]["isError"])
            self.assertEqual(json.loads(resp["result"]["content"][0]["text"])["screen_count"], 3)
            mock_info.assert_called_once_with(
                "a.hmiproj",
                include_tags=True,
                tag_query=None,
                tag_offset=0,
                tag_limit=200,
            )

        with mock.patch(
            "itpeasy.mcp_server.server.export_hmiproj_spec",
            return_value={"ok": True, "mode": "project"},
        ) as mock_export:
            resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_export",
                        "arguments": {"project_path": "a.hmiproj", "include_spec": False},
                    },
                }
            )
            assert resp is not None
            self.assertFalse(resp["result"]["isError"])
            mock_export.assert_called_once()

        with mock.patch(
            "itpeasy.mcp_server.server.rebuild_hmiproj_spec",
            return_value={"ok": True, "screens_created": 2},
        ) as mock_rebuild:
            resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_rebuild",
                        "arguments": {
                            "spec": {"screens": []},
                            "out_dir": "out_copy",
                            "base_project": "base.hmiproj",
                        },
                    },
                }
            )
            assert resp is not None
            self.assertFalse(resp["result"]["isError"])
            mock_rebuild.assert_called_once()

    def test_mcp_apply_project_inline_images_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            shots = []
            for idx in range(4):
                fp = Path(tmp) / f"shot_{idx}.png"
                fp.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
                shots.append(str(fp))

            fake_res = ProjectApplyResult(
                ok=True,
                project_name="demo",
                profile_version="V1R7C03SPC2",
                mode_requested="auto_paste",
                mode_executed="auto_paste",
                pasted=True,
                screen_count=4,
                screens=[{"screen_name": f"S{i}", "screenshot_path": s} for i, s in enumerate(shots)],
            )
            ctrl = _fake_controller()
            ctrl.apply_project = mock.Mock(return_value=fake_res)  # type: ignore[method-assign]
            mcp = MCPDispatcher(controller=ctrl)

            proj_dict = {
                "dsl_version": "1.1",
                "project_name": "demo",
                "screens": [
                    {
                        "screen_key": "s0",
                        "screen_name": "S0",
                        "widgets": [
                            {"type": "text", "name": "T1", "x": 10, "y": 10, "width": 80, "height": 30, "text": "Hi"}
                        ],
                    }
                ],
            }

            # Default summary caps at 2 inline images
            resp_default = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "itp_apply_project", "arguments": {"project": proj_dict}},
                }
            )
            assert resp_default is not None
            imgs_default = [c for c in resp_default["result"]["content"] if c["type"] == "image"]
            self.assertEqual(len(imgs_default), 2)

            # inline_images='none' attaches 0 images
            resp_none = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_apply_project",
                        "arguments": {"project": proj_dict, "inline_images": "none"},
                    },
                }
            )
            assert resp_none is not None
            imgs_none = [c for c in resp_none["result"]["content"] if c["type"] == "image"]
            self.assertEqual(len(imgs_none), 0)

            # inline_images='all' attaches all 4 images
            resp_all = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_apply_project",
                        "arguments": {"project": proj_dict, "inline_images": "all"},
                    },
                }
            )
            assert resp_all is not None
            imgs_all = [c for c in resp_all["result"]["content"] if c["type"] == "image"]
            self.assertEqual(len(imgs_all), 4)

    def test_http_bridge_doctor_endpoint(self) -> None:
        server = create_bridge_server(host="127.0.0.1", port=0, controller=_fake_controller())
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/api/doctor", timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertIn("file_backend", data)
                self.assertIn("desktop_bridge", data)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
