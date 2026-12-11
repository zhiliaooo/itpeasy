"""Wave 2 integration tests for v0.3 MCP tools, schemas, and skill mirrors."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from itpeasy.dsl.models import ProjectSpec, WidgetSpec
from itpeasy.dsl.schema import (
    PROJECT_SPEC_JSON_SCHEMA,
    WIDGET_SPEC_FIELDS,
    WIDGET_SPEC_JSON_SCHEMA,
)
from itpeasy.mcp_server.server import (
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    _tool_needs_desktop_bridge,
)
from itpeasy.runtime.controller import BridgeController

from tests._runtime_artifacts import build_qres


def _fake_controller() -> BridgeController:
    return BridgeController(
        clipboard_writer=lambda items: None,
        window_finder=lambda: [],
        canvas_clicker=lambda hwnd: None,
    )


class TestV03McpIntegration(unittest.TestCase):
    def test_v03_schema_and_widget_tag_contract(self) -> None:
        self.assertIn("tag", WIDGET_SPEC_FIELDS)
        self.assertIn("tag", WIDGET_SPEC_JSON_SCHEMA["properties"])
        for key in ("connections", "tags", "alarms"):
            self.assertIn(key, PROJECT_SPEC_JSON_SCHEMA["properties"])

        w = WidgetSpec.from_dict(
            {"type": "number_field", "x": 10, "y": 20, "width": 120, "height": 36, "tag": "Speed_PV"}
        )
        self.assertEqual(w.tag, "Speed_PV")

        proj = ProjectSpec.from_dict(
            {
                "project_name": "v03_demo",
                "connections": [{"name": "plc1", "driver": "modbus_tcp", "ip": "192.168.1.10"}],
                "tags": [{"name": "Speed_PV", "data_type": "Float", "connection": "plc1", "address": "4x 1"}],
                "alarms": [{"kind": "analog", "text": "超速报警", "tag": "Speed_PV", "limit": 500.0}],
                "screens": [{"screen_name": "Main", "widgets": [{"type": "number_field", "x": 10, "y": 20, "tag": "Speed_PV"}]}],
            }
        )
        self.assertEqual(len(proj.connections), 1)
        self.assertEqual(len(proj.tags), 1)
        self.assertEqual(len(proj.alarms), 1)

    def test_mcp_exposes_patch_and_verify_as_local_only_tools(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp is not None
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertIn("itp_hmiproj_patch", names)
        self.assertIn("itp_hmiproj_verify", names)
        self.assertIn("itp_hmiproj_patch", LOCAL_ONLY_TOOLS)
        self.assertIn("itp_hmiproj_verify", LOCAL_ONLY_TOOLS)
        self.assertFalse(_tool_needs_desktop_bridge("itp_hmiproj_patch", {}))
        self.assertFalse(_tool_needs_desktop_bridge("itp_hmiproj_verify", {}))

    def test_mcp_verify_artifacts_blocked_and_ready(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        with tempfile.TemporaryDirectory(prefix="itpeasy_v03_verify_") as tmp:
            root = Path(tmp)
            resp1 = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_verify",
                        "arguments": {"project_dir": str(root), "run_simulator": False},
                    },
                }
            )
            assert resp1 is not None
            self.assertFalse(resp1["result"]["isError"])
            data1 = json.loads(resp1["result"]["content"][0]["text"])
            self.assertFalse(data1["ok"])
            self.assertEqual(data1["status"], "blocked")

            # Populate complete compile artifacts
            (root / "obj").mkdir()
            (root / "obj" / "s1.sr").write_bytes(b"SR")
            (root / "obj" / "runtime.db").write_bytes(b"DB")
            (root / "runtime.ini").write_text("[runtime]\n", encoding="utf-8")
            (root / "runtime.db").write_bytes(b"DB")
            (root / "runtime.bin").write_bytes(build_qres(("s1.sr",)))

            resp2 = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_verify",
                        "arguments": {"project_dir": str(root), "run_simulator": False},
                    },
                }
            )
            assert resp2 is not None
            data2 = json.loads(resp2["result"]["content"][0]["text"])
            self.assertTrue(data2["ok"])
            self.assertEqual(data2["status"], "ready")

    def test_mcp_patch_dispatch_routes_to_app_service(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        fake_payload = {"ok": True, "success": True, "operations": [{"op": "rename_screen", "changed": True}]}
        with mock.patch("itpeasy.mcp_server.server.patch_hmiproj", return_value=fake_payload) as patched:
            resp = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_patch",
                        "arguments": {
                            "project_path": "a.hmiproj",
                            "out_path": "b.hmiproj",
                            "ops": [{"op": "rename_screen", "screen": "S1", "new_name": "Main"}],
                            "force": True,
                        },
                    },
                }
            )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        patched.assert_called_once()
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(data["ok"])


if __name__ == "__main__":
    unittest.main()
