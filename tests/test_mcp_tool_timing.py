"""Structured per-tool duration logging on the MCP stdio dispatcher."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest import mock

from itpeasy.mcp_server.server import MCPDispatcher


def _tool_call(
    dispatcher: MCPDispatcher,
    name: str,
    arguments: dict | None = None,
) -> dict:
    response = dispatcher.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert response is not None
    return response


def _log_records(stderr: str) -> list[dict]:
    records: list[dict] = []
    for line in stderr.splitlines():
        marker = line.find("{")
        if marker < 0 or "mcp_tool_call" not in line:
            continue
        records.append(json.loads(line[marker:]))
    return records


class TestMcpToolTiming(unittest.TestCase):
    def test_successful_tool_call_logs_duration_without_changing_contract(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = None
        stderr = io.StringIO()
        with (
            mock.patch.object(
                dispatcher,
                "_dispatch_tool",
                return_value=[{"type": "text", "text": "ok"}],
            ),
            contextlib.redirect_stderr(stderr),
        ):
            response = _tool_call(dispatcher, "itp_probe_fake")

        self.assertFalse(response["result"]["isError"])
        self.assertEqual(
            response["result"]["content"], [{"type": "text", "text": "ok"}]
        )
        records = _log_records(stderr.getvalue())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["event"], "mcp_tool_call")
        self.assertEqual(records[0]["tool"], "itp_probe_fake")
        self.assertEqual(records[0]["arg_summary"], {})
        self.assertTrue(records[0]["ok"])
        self.assertIsInstance(records[0]["duration_ms"], (int, float))
        self.assertGreaterEqual(records[0]["duration_ms"], 0.0)

    def test_arg_summary_counts_patch_ops_without_payload_leak(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = None
        stderr = io.StringIO()
        arguments = {
            "project_path": "C:/Users/customer/secret.hmiproj",
            "out_path": "C:/out/secret.hmiproj",
            "ops": [
                {"op": "set_control_text", "text": "SECRET_TEXT"},
                {"op": "move_control", "x": 1, "y": 2},
                {"op": "set_screen_bg_color", "bg_color": "#FFFFFF"},
            ],
            "copy_project_dir": False,
            "acknowledge_itp_open": True,
        }
        with (
            mock.patch.object(
                dispatcher,
                "_dispatch_tool",
                return_value=[{"type": "text", "text": "ok"}],
            ),
            contextlib.redirect_stderr(stderr),
        ):
            response = _tool_call(dispatcher, "itp_hmiproj_patch", arguments)

        self.assertFalse(response["result"]["isError"])
        record = _log_records(stderr.getvalue())[0]
        self.assertEqual(
            record["arg_summary"],
            {
                "copy_project_dir": False,
                "acknowledge_itp_open": True,
                "ops_count": 3,
            },
        )
        raw = stderr.getvalue()
        self.assertNotIn("SECRET_TEXT", raw)
        self.assertNotIn("customer", raw)
        self.assertNotIn("project_path", raw)
        self.assertLess(len(raw), 1000)

    def test_arg_summary_records_verify_and_export_scalars(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = None
        stderr = io.StringIO()
        with (
            mock.patch.object(
                dispatcher,
                "_dispatch_tool",
                return_value=[{"type": "text", "text": "ok"}],
            ),
            contextlib.redirect_stderr(stderr),
        ):
            _tool_call(
                dispatcher,
                "itp_hmiproj_export",
                {
                    "project_path": "C:/hidden/customer.hmiproj",
                    "out_spec_path": "C:/out/spec.json",
                    "screen_id": 12,
                    "include_spec": False,
                    "include_engineering_data": False,
                },
            )
            _tool_call(
                dispatcher,
                "itp_hmiproj_verify",
                {
                    "project_dir": "C:/hidden/customer",
                    "auto_compile": True,
                    "force_compile": False,
                    "run_simulator": False,
                },
            )

        export_record, verify_record = _log_records(stderr.getvalue())
        self.assertEqual(
            export_record["arg_summary"],
            {
                "screen_id": 12,
                "include_spec": False,
                "include_engineering_data": False,
                "has_out_spec_path": True,
            },
        )
        self.assertEqual(
            verify_record["arg_summary"],
            {
                "auto_compile": True,
                "force_compile": False,
                "run_simulator": False,
            },
        )

    def test_arg_summary_never_serializes_large_inline_objects(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = None
        stderr = io.StringIO()
        leaked = "SENSITIVE_" + ("x" * 200_000)
        arguments = {
            "spec": {
                "project_name": leaked,
                "screens": [{"screen_name": leaked}, {"screen_name": leaked}],
            },
            "project": {"screens": [{"widgets": [{"text": leaked}]}]},
            "screen": {"widgets": [{"text": leaked}, {"text": leaked}]},
        }
        with (
            mock.patch.object(
                dispatcher,
                "_dispatch_tool",
                return_value=[{"type": "text", "text": "ok"}],
            ),
            contextlib.redirect_stderr(stderr),
        ):
            _tool_call(dispatcher, "itp_apply_screen", arguments)

        raw = stderr.getvalue()
        record = _log_records(raw)[0]
        self.assertEqual(
            record["arg_summary"],
            {
                "screens_count": 1,
                "widgets_count": 2,
                "spec_source": "inline",
            },
        )
        self.assertNotIn("SENSITIVE_", raw)
        self.assertLess(len(raw), 1000)

    def test_failed_tool_call_still_logs_duration_and_ok_false(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = None
        stderr = io.StringIO()
        with (
            mock.patch.object(
                dispatcher, "_dispatch_tool", side_effect=RuntimeError("boom")
            ),
            contextlib.redirect_stderr(stderr),
        ):
            response = _tool_call(dispatcher, "itp_probe_fail")

        self.assertTrue(response["result"]["isError"])
        records = _log_records(stderr.getvalue())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["tool"], "itp_probe_fail")
        self.assertFalse(records[0]["ok"])
        self.assertGreaterEqual(records[0]["duration_ms"], 0.0)

    def test_proxied_tool_call_is_also_logged(self) -> None:
        dispatcher = MCPDispatcher()
        dispatcher.bridge_url = "http://127.0.0.1:17890"
        stderr = io.StringIO()
        proxied = {
            "jsonrpc": "2.0",
            "id": 7,
            "result": {"content": [], "isError": False},
        }
        with (
            mock.patch.object(
                dispatcher, "_proxy_to_bridge", return_value=proxied
            ) as proxy,
            contextlib.redirect_stderr(stderr),
        ):
            response = _tool_call(
                dispatcher, "itp_focus_window", {"auto_compile": True}
            )

        self.assertIs(response, proxied)
        proxy.assert_called_once()
        records = _log_records(stderr.getvalue())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["tool"], "itp_focus_window")
        self.assertEqual(records[0]["arg_summary"], {"auto_compile": True})
        self.assertTrue(records[0]["ok"])


if __name__ == "__main__":
    unittest.main()