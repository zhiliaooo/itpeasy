"""Wave 3 integration tests for v0.4 MCP tools (QtScript linter, i18n, subsystems configure, eng export)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.mcp_server.server import (
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    TOOL_DEFINITIONS,
    _tool_needs_desktop_bridge,
)
from itpeasy.runtime.controller import BridgeController


def _fake_controller() -> BridgeController:
    return BridgeController(
        clipboard_writer=lambda items: None,
        window_finder=lambda: [],
        canvas_clicker=lambda hwnd: None,
    )


class TestV04McpIntegration(unittest.TestCase):
    def test_mcp_exposes_v04_local_only_tools(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp is not None
        names = {t["name"] for t in resp["result"]["tools"]}
        for tool in ("itp_lint_qtscript", "itp_hmiproj_i18n", "itp_hmiproj_configure"):
            self.assertIn(tool, names)
            self.assertIn(tool, LOCAL_ONLY_TOOLS)
            self.assertFalse(_tool_needs_desktop_bridge(tool, {}))

    def test_mcp_lint_qtscript_catches_vendor_traps_and_accepts_clean_script(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())

        bad = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "itp_lint_qtscript",
                    "arguments": {
                        "script_name": "BadScript",
                        "known_tags": {"RunBit": "Bit"},
                        "source": 'for (var i = 0; i < 3; i++) { if (SmartTags("RunBit") === 1) { let x = 1; } }',
                    },
                },
            }
        )
        assert bad is not None
        self.assertFalse(bad["result"]["isError"])
        bad_data = json.loads(bad["result"]["content"][0]["text"])
        self.assertFalse(bad_data["ok"])
        self.assertFalse(bad_data["valid"])
        self.assertGreaterEqual(len(bad_data["issues"]), 2)

        good = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "itp_lint_qtscript",
                    "arguments": {
                        "script_name": "GoodScript",
                        "known_tags": {"RunBit": "Bit", "Speed": "Float"},
                        "source": 'var i;\nfor (i = 0; i < 3; i++) {\n  if (SmartTags("RunBit")) {\n    SmartTags("Speed") = i;\n  }\n}\n',
                    },
                },
            }
        )
        assert good is not None
        self.assertFalse(good["result"]["isError"])
        good_data = json.loads(good["result"]["content"][0]["text"])
        self.assertTrue(good_data["ok"])
        self.assertTrue(good_data["valid"])
        self.assertEqual(good_data["referenced_tags"], ["RunBit", "Speed"])

    def test_live_vendor_i18n_and_configure_roundtrip_via_mcp(self) -> None:
        base = discover_default_base_project()
        if base is None:
            self.skipTest("no installed InoTouchPad examples found")
        try:
            NativeSqliteCodec()
        except HmiprojCodecError as exc:
            self.skipTest(f"vendor sqlite3.dll unavailable: {exc}")

        dispatcher = MCPDispatcher(controller=_fake_controller())

        # 1. Read existing i18n entries
        resp_i18n = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "itp_hmiproj_i18n",
                    "arguments": {"project_path": str(base), "action": "export"},
                },
            }
        )
        assert resp_i18n is not None
        self.assertFalse(resp_i18n["result"]["isError"])
        i18n_data = json.loads(resp_i18n["result"]["content"][0]["text"])
        self.assertTrue(i18n_data["ok"])

        # 2. Configure scripts + data_logs + mqtt atomically onto a new copy, then read back
        with tempfile.TemporaryDirectory(prefix="itpeasy_v04_mcp_") as tmp:
            out_proj = Path(tmp) / "configured.hmiproj"
            resp_write = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_configure",
                        "arguments": {
                            "project_path": str(base),
                            "action": "write",
                            "out_path": str(out_proj),
                            "scripts": [
                                {
                                    "name": "InitDefaults",
                                    "body": "var v = 1;\n",
                                    "comment": "v0.4 mcp test",
                                }
                            ],
                            "data_logs": [{"name": "ProdLog", "path": "local", "records": 500}],
                            "mqtt": {
                                "broker": {"host": "192.168.1.50", "port": 1883, "clientId": "hmi01"},
                                "publishes": [
                                    {
                                        "name": "Pub1",
                                        "topic": "plant/hmi/status",
                                        "qos": 1,
                                        "entries": [{"name": "v1", "tag": "变量_1"}],
                                    }
                                ],
                            },
                        },
                    },
                }
            )
            assert resp_write is not None
            self.assertFalse(resp_write["result"]["isError"], resp_write["result"]["content"])
            write_data = json.loads(resp_write["result"]["content"][0]["text"])
            self.assertTrue(write_data["ok"])
            self.assertEqual(write_data["summary"]["scripts"]["written"], 1)
            self.assertEqual(write_data["summary"]["data_logs"]["written"], 1)

            resp_read = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_configure",
                        "arguments": {"project_path": str(out_proj), "action": "read"},
                    },
                }
            )
            assert resp_read is not None
            self.assertFalse(resp_read["result"]["isError"])
            read_data = json.loads(resp_read["result"]["content"][0]["text"])
            self.assertTrue(read_data["ok"])
            script_names = {s["name"] for s in read_data["scripts"]}
            self.assertIn("InitDefaults", script_names)
            log_names = {d["Name"] for d in read_data["data_logs"]}
            self.assertIn("ProdLog", log_names)
            self.assertEqual(read_data["mqtt"]["broker"]["host"], "192.168.1.50")


class TestRebuildAllowPartialWiring(unittest.TestCase):
    """v0.7.5 D1: ``itp_hmiproj_rebuild`` exposes and forwards ``allow_partial``."""

    def _call(self, **extra: object) -> tuple[dict, mock.Mock]:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        with mock.patch(
            "itpeasy.mcp_server.server.rebuild_hmiproj_spec",
            return_value={"ok": True},
        ) as rebuild:
            resp = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 20,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_rebuild",
                        "arguments": {
                            "spec": "spec.json",
                            "out_dir": "out",
                            **extra,
                        },
                    },
                }
            )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        return json.loads(resp["result"]["content"][0]["text"]), rebuild

    def test_schema_advertises_allow_partial_default_false(self) -> None:
        tool = next(
            t for t in TOOL_DEFINITIONS if t["name"] == "itp_hmiproj_rebuild"
        )
        prop = tool["inputSchema"]["properties"]["allow_partial"]
        self.assertEqual(prop["type"], "boolean")
        self.assertFalse(prop["default"])
        self.assertIn("clear", prop["description"].lower())

    def test_dispatcher_forwards_allow_partial_true(self) -> None:
        _, rebuild = self._call(allow_partial=True)
        self.assertIs(rebuild.call_args.kwargs["allow_partial"], True)

    def test_dispatcher_forwards_allow_partial_default_false(self) -> None:
        _, rebuild = self._call()
        self.assertIs(rebuild.call_args.kwargs["allow_partial"], False)


if __name__ == "__main__":
    unittest.main()
