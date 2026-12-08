"""P30-1 capability wiring: CLI, REST, and MCP validate transports.

The capability check is opt-in: without a ``backend`` argument every transport
keeps its legacy output byte-for-byte.  With one, the validation payload gains
a structured ``capability_issues`` list.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib import error as urlerror
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app.validation import validate_project_plan, validate_screen_plan  # noqa: E402
from itpeasy.backend.capabilities import (  # noqa: E402
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    check_capabilities,
)
from itpeasy.bridge.automation import BridgeController  # noqa: E402
from itpeasy.bridge.server import create_bridge_server  # noqa: E402
from itpeasy.dsl.models import GroupSpec, ProjectSpec, ScreenSpec  # noqa: E402
from itpeasy.mcp_server.server import MCPDispatcher  # noqa: E402


def _sample_screen_dict() -> dict:
    return {
        "dsl_version": "1.0",
        "project_name": "itpeasy_test1",
        "theme": "industrial_light_blue",
        "canvas": {"width": 1024, "height": 768},
        "screen_name": "Main",
        "widgets": [
            {"type": "card", "name": "Card1", "x": 20, "y": 20, "width": 300, "height": 120, "text": ""},
            {"type": "text", "name": "Lbl1", "x": 36, "y": 36, "width": 160, "height": 32, "text": "测试标签"},
            {
                "type": "button",
                "name": "Btn1",
                "x": 36,
                "y": 80,
                "width": 110,
                "height": 44,
                "variant": "primary",
                "text": "启动",
            },
        ],
    }


def _empty_normal_screen_dict() -> dict:
    return {
        "dsl_version": "1.0",
        "project_name": "itpeasy_test1",
        "theme": "industrial_light_blue",
        "canvas": {"width": 1024, "height": 768},
        "screen_name": "Empty",
        "widgets": [],
    }


def _sample_project_dict() -> dict:
    return {
        "dsl_version": "1.1",
        "project_name": "itpeasy_test1",
        "theme": "industrial_light_blue",
        "canvas": {"width": 1024, "height": 768},
        "start_screen": "main",
        "screens": [
            {
                "screen_key": "main",
                "screen_name": "Main",
                "widgets": [
                    {"type": "card", "name": "Card1", "x": 20, "y": 20, "width": 300, "height": 120, "text": ""},
                ],
            }
        ],
    }


def _fake_controller() -> BridgeController:
    return BridgeController(
        clipboard_writer=lambda items: None,
        window_finder=lambda: [],
        canvas_clicker=lambda hwnd: None,
    )


class TestAppCapabilityWiring(unittest.TestCase):
    def test_validate_default_output_has_no_capability_keys(self) -> None:
        payload = validate_screen_plan(_sample_screen_dict())
        self.assertTrue(payload["valid"])
        self.assertNotIn("capability_issues", payload)
        self.assertNotIn("backend", payload)

    def test_validate_with_backend_adds_only_the_new_keys(self) -> None:
        default_payload = validate_screen_plan(_sample_screen_dict())
        wired_payload = validate_screen_plan(
            _sample_screen_dict(), backend="clipboard", include_backend_name=True
        )
        self.assertEqual(wired_payload["backend"], "clipboard")
        self.assertIsInstance(wired_payload["capability_issues"], list)
        self.assertEqual(
            set(wired_payload) - set(default_payload),
            {"backend", "capability_issues"},
        )
        for key, value in default_payload.items():
            self.assertEqual(wired_payload[key], value)

    def test_validate_with_backend_reports_a_real_issue(self) -> None:
        payload = validate_screen_plan(
            _empty_normal_screen_dict(), backend="clipboard", include_backend_name=True
        )
        codes = {issue["code"] for issue in payload["capability_issues"]}
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", codes)
        self.assertEqual(payload["backend"], "clipboard")

    def test_validate_project_backend_wiring(self) -> None:
        default_payload = validate_project_plan(_sample_project_dict())
        wired_payload = validate_project_plan(
            _sample_project_dict(), backend="file", include_backend_name=True
        )
        self.assertNotIn("capability_issues", default_payload)
        self.assertEqual(wired_payload["backend"], "file")
        self.assertEqual(wired_payload["capability_issues"], [])
        for key, value in default_payload.items():
            self.assertEqual(wired_payload[key], value)

    def test_app_rejects_unknown_backend(self) -> None:
        with self.assertRaises(ValueError):
            validate_screen_plan(_sample_screen_dict(), backend="bogus")


class TestRestCapabilityWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_bridge_server(
            host="127.0.0.1",
            port=0,
            token=None,
            controller=_fake_controller(),
        )
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urlrequest.Request(
            f"{self.base}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlrequest.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post_error(self, path: str, payload: dict) -> tuple[int, dict]:
        with self.assertRaises(urlerror.HTTPError) as ctx:
            self._post(path, payload)
        return ctx.exception.code, json.loads(ctx.exception.read().decode("utf-8"))

    def test_validate_default_response_has_no_capability_issues(self) -> None:
        status, body = self._post("/api/validate", {"screen": _sample_screen_dict()})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertNotIn("capability_issues", body["validation"])

    def test_validate_with_backend_adds_capability_issues(self) -> None:
        status, body = self._post(
            "/api/validate",
            {"screen": _sample_screen_dict(), "backend": "clipboard"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertIsInstance(body["validation"]["capability_issues"], list)
        self.assertEqual(body["validation"]["capability_issues"], [])

    def test_validate_with_backend_reports_a_real_issue(self) -> None:
        status, body = self._post(
            "/api/validate",
            {"screen": _empty_normal_screen_dict(), "backend": "clipboard"},
        )
        self.assertEqual(status, 200)
        codes = {issue["code"] for issue in body["validation"]["capability_issues"]}
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", codes)

    def test_project_validate_default_response_has_no_capability_issues(self) -> None:
        status, body = self._post("/api/project/validate", {"project": _sample_project_dict()})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertNotIn("capability_issues", body["validation"])

    def test_project_validate_with_backend_adds_capability_issues(self) -> None:
        status, body = self._post(
            "/api/project/validate",
            {"project": _sample_project_dict(), "backend": "file"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["validation"]["capability_issues"], [])

    def test_unknown_backend_returns_structured_400(self) -> None:
        for path, field, value in (
            ("/api/validate", "screen", _sample_screen_dict()),
            ("/api/project/validate", "project", _sample_project_dict()),
        ):
            status, body = self._post_error(
                path, {field: value, "backend": "bogus"}
            )
            self.assertEqual(status, 400)
            self.assertFalse(body["ok"])
            self.assertIn("Unknown backend", body["error"])


class TestMcpCapabilityWiring(unittest.TestCase):
    def setUp(self) -> None:
        self.dispatcher = MCPDispatcher(controller=_fake_controller())

    def _request(self, message: dict) -> dict:
        response = self.dispatcher.handle_request(message)
        assert response is not None
        return response

    def _call(self, name: str, arguments: dict) -> dict:
        response = self._request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return response["result"]

    def _payload(self, result: dict) -> dict:
        return json.loads(result["content"][0]["text"])

    def test_validate_tool_schemas_advertise_backend(self) -> None:
        response = self._request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        for name in ("itp_validate_screen", "itp_validate_project"):
            schema = tools[name]["inputSchema"]
            backend = schema["properties"]["backend"]
            self.assertEqual(backend["type"], "string")
            self.assertEqual(backend["enum"], ["file", "clipboard"])
            self.assertNotIn("backend", schema.get("required", []))

    def test_validate_screen_default_output_has_no_capability_issues(self) -> None:
        result = self._call("itp_validate_screen", {"screen": _sample_screen_dict()})
        self.assertFalse(result["isError"])
        payload = self._payload(result)
        self.assertTrue(payload["valid"])
        self.assertNotIn("capability_issues", payload)

    def test_validate_screen_with_backend_adds_capability_issues(self) -> None:
        result = self._call(
            "itp_validate_screen",
            {"screen": _sample_screen_dict(), "backend": "clipboard"},
        )
        self.assertFalse(result["isError"])
        payload = self._payload(result)
        self.assertIsInstance(payload["capability_issues"], list)

    def test_validate_project_with_backend_adds_capability_issues(self) -> None:
        result = self._call(
            "itp_validate_project",
            {"project": _sample_project_dict(), "backend": "file"},
        )
        self.assertFalse(result["isError"])
        payload = self._payload(result)
        self.assertEqual(payload["capability_issues"], [])

    def test_validate_project_default_output_has_no_capability_issues(self) -> None:
        result = self._call("itp_validate_project", {"project": _sample_project_dict()})
        self.assertFalse(result["isError"])
        self.assertNotIn("capability_issues", self._payload(result))

    def test_unknown_backend_is_a_structured_mcp_error(self) -> None:
        result = self._call(
            "itp_validate_project",
            {"project": _sample_project_dict(), "backend": "bogus"},
        )
        self.assertTrue(result["isError"])
        self.assertIn("Unknown backend", self._payload(result)["error"])


class TestCapabilityCheckProducesGroupIssue(unittest.TestCase):
    """The wiring path is only useful if the check can emit real issues."""

    def test_group_append_to_existing_screen_for_clipboard(self) -> None:
        spec = ProjectSpec(
            screens=[],
            keyboards=[
                ScreenSpec(
                    widgets=[],
                    screen_kind="keyboard",
                    screen_id=7,
                    groups=[GroupSpec(name="G", children=[])],
                )
            ],
        )
        issues = check_capabilities(spec, CLIPBOARD_BACKEND, existing_screen_ids={7})
        self.assertIn("GROUP_UPDATE_UNSUPPORTED", {issue.code for issue in issues})
        self.assertEqual(check_capabilities(spec, FILE_BACKEND, existing_screen_ids={7}), [])


if __name__ == "__main__":
    unittest.main()