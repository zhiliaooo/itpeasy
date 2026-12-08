"""Unit tests for BridgeController.launch_itp, Bridge /api/launch, and MCP itp_launch_itp."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from itpeasy.mcp_server.server import MCPDispatcher, _tool_needs_desktop_bridge
from itpeasy.runtime.controller import BridgeController
from itpeasy.runtime.window import WindowInfo


def _make_win(title: str = "InoTouchPad - demo.hmiproj", *, can_control: bool = True) -> WindowInfo:
    return WindowInfo(
        hwnd=12345,
        pid=4242,
        title=title,
        class_name="QWidget",
        rect=(0, 0, 1280, 800),
        is_minimized=False,
        can_control=can_control,
        has_modal_dialog=False,
    )


class TestLaunchItp(unittest.TestCase):
    def test_launch_itp_focuses_existing_window(self) -> None:
        focused_hwnds: list[int] = []
        launch_calls: list[tuple] = []

        ctrl = BridgeController(
            window_finder=lambda: [_make_win("InoTouchPad - demo.hmiproj")],
            window_focuser=lambda hwnd: (focused_hwnds.append(hwnd) or True),
            process_launcher=lambda exe, project_path=None: (launch_calls.append((exe, project_path)) or {"ok": True}),
            exe_finder=lambda _=None: Path("InoTouchPad.exe"),
        )
        res = ctrl.launch_itp(focus_if_running=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["already_running"])
        self.assertFalse(res["launched"])
        self.assertTrue(res["auto_paste_ready"])
        self.assertEqual(focused_hwnds, [12345])
        self.assertEqual(launch_calls, [])

    def test_launch_itp_spawns_and_waits_for_window(self) -> None:
        polls = {"n": 0}
        launch_calls: list[tuple[Path, str | None]] = []

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "InoTouchPad.exe"
            fake_proj = Path(tmp) / "line_a.hmiproj"
            fake_exe.write_bytes(b"MZ")
            fake_proj.write_bytes(b"SQLite")

            def _finder() -> list[WindowInfo]:
                polls["n"] += 1
                if polls["n"] >= 3:
                    return [_make_win("InoTouchPad - line_a")]
                return []

            def _launcher(exe: Path, *, project_path: str | None = None) -> dict:
                launch_calls.append((Path(exe), project_path))
                return {"ok": True, "launched": True}

            ctrl = BridgeController(
                window_finder=_finder,
                window_focuser=lambda _hwnd: True,
                process_launcher=_launcher,
                exe_finder=lambda _=None: fake_exe,
            )
            res = ctrl.launch_itp(project_path=str(fake_proj), wait_seconds=5.0)
            self.assertTrue(res["ok"])
            self.assertTrue(res["launched"])
            self.assertFalse(res["already_running"])
            self.assertTrue(res["auto_paste_ready"])
            self.assertEqual(len(launch_calls), 1)
            self.assertEqual(launch_calls[0][0], fake_exe)
            self.assertEqual(Path(launch_calls[0][1] or ""), fake_proj.resolve())

    def test_mcp_itp_launch_itp_is_proxied_and_dispatched(self) -> None:
        self.assertTrue(_tool_needs_desktop_bridge("itp_launch_itp", {}))
        ctrl = BridgeController(
            window_finder=lambda: [_make_win("InoTouchPad - test")],
            window_focuser=lambda _hwnd: True,
        )
        mcp = MCPDispatcher(controller=ctrl)
        resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "itp_launch_itp", "arguments": {}},
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(data["ok"])
        self.assertTrue(data["already_running"])


if __name__ == "__main__":
    unittest.main()
