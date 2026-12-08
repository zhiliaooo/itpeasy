"""Zero-dependency local HTTP/MCP Desktop Bridge server (headless IPC + Streamable HTTP /mcp + desktop HUD)."""

from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
from urllib.parse import urlparse

from itpeasy import DSL_SCHEMA_VERSION, __version__
from itpeasy.app.doctor import run_doctor
from itpeasy.app.validation import validate_project_plan, validate_screen_plan
from itpeasy.clipboard.win32 import read_itp_formats
from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.importers.workflow import execute_import_request
from itpeasy.runtime.controller import BridgeController
from itpeasy.runtime.window import get_current_desktop_name
from itpeasy.version.detector import is_current_process_admin, is_current_process_uiaccess
from itpeasy.version.probe import probe_payloads

from .hud import BridgeHudWindow
from .service import is_uiaccess_bridge_installed, launch_bridge_uiaccess

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
ENV_ENABLE_DEBUG_INPUT = "ITP_BRIDGE_ENABLE_DEBUG_INPUT"

SERVICE_ENDPOINTS = (
    "/mcp",
    "/api/health",
    "/api/doctor",
    "/api/env",
    "/api/history",
    "/api/launch",
    "/api/focus",
    "/api/apply",
    "/api/undo",
    "/api/screenshot",
    "/api/restart",
    "/api/shutdown",
)


def _resolve_debug_input_enabled(explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    raw = (os.environ.get(ENV_ENABLE_DEBUG_INPUT) or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def create_bridge_server(
    *,
    host: str = "127.0.0.1",
    port: int = 17890,
    token: str | None = None,
    controller: BridgeController | None = None,
    enable_debug_input: bool | None = None,
) -> ThreadingHTTPServer:
    if host not in LOOPBACK_HOSTS and not token:
        raise ValueError(
            f"Refusing to bind non-loopback host {host!r} without an explicit auth token (--token)."
        )
    ctrl = controller or BridgeController()
    debug_input_enabled = _resolve_debug_input_enabled(enable_debug_input)
    started_at = datetime.now().isoformat(timespec="seconds")

    # Lazy import to avoid circular dependency with mcp_server
    from itpeasy.mcp_server.server import MCPDispatcher

    mcp_dispatcher = MCPDispatcher(controller=ctrl)

    class BridgeHandler(BaseHTTPRequestHandler):
        server_version = f"itpeasy-bridge/{__version__}"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _check_auth(self) -> bool:
            if not token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {token}":
                return True
            self._send_json({"error": "Unauthorized"}, HTTPStatus.UNAUTHORIZED)
            return False

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            path = urlparse(self.path).path
            if path == "/":
                self._send_json(
                    {
                        "ok": True,
                        "service": "itpeasy-bridge",
                        "version": __version__,
                        "dsl_schema_version": DSL_SCHEMA_VERSION,
                        "pid": os.getpid(),
                        "uiaccess": is_current_process_uiaccess(),
                        "desktop": get_current_desktop_name(),
                        "endpoints": list(SERVICE_ENDPOINTS),
                    }
                )
            elif path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "service": "itpeasy-bridge",
                        "version": __version__,
                        "dsl_schema_version": DSL_SCHEMA_VERSION,
                        "pid": os.getpid(),
                        "is_admin": is_current_process_admin(),
                        "uiaccess": is_current_process_uiaccess(),
                        "desktop": get_current_desktop_name(),
                        "started_at": started_at,
                    }
                )
            elif path == "/api/env":
                self._send_json(ctrl.get_environment_status())
            elif path == "/api/doctor":
                self._send_json(run_doctor(probe_bridge=False, registry=ctrl.registry))
            elif path == "/api/history":
                self._send_json({"history": ctrl.list_history(), "activity": ctrl.list_activity()})
            elif path == "/api/clipboard":
                try:
                    formats = read_itp_formats()
                    report = probe_payloads(formats)
                    self._send_json({"ok": True, "probe": report.to_dict()})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            elif path == "/api/tree":
                try:
                    res = ctrl.inspect_tree()
                    if not res.get("ok"):
                        self._send_json(
                            {"ok": False, "error": res.get("error")},
                            HTTPStatus.CONFLICT,
                        )
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            elif path == "/api/screens":
                res = ctrl.list_screens()
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
                self._send_json(res, status)
            else:
                self._send_json({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                return
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/mcp":
                response = mcp_dispatcher.handle_request(body)
                if response is None:
                    self.send_response(int(HTTPStatus.ACCEPTED))
                    self.end_headers()
                else:
                    self._send_json(response)
                return

            if path == "/api/validate":
                try:
                    payload = validate_screen_plan(
                        body.get("screen", body),
                        target_version=body.get("target_version"),
                        force_profile=body.get("force_profile"),
                        backend=body.get("backend"),
                        registry=ctrl.registry,
                    )
                    self._send_json({"ok": True, "validation": payload})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/click":
                if not debug_input_enabled:
                    self._send_json(
                        {
                            "ok": False,
                            "error": (
                                "Raw input endpoint /api/click is disabled by default. "
                                "Restart bridge with --enable-debug-input or set "
                                f"{ENV_ENABLE_DEBUG_INPUT}=1."
                            ),
                        },
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                try:
                    res = ctrl.send_raw_click(
                        int(body.get("x", 0)),
                        int(body.get("y", 0)),
                        button=str(body.get("button", "left")),
                        double=bool(body.get("double", False)),
                        allow_modal=bool(body.get("allow_modal", False)),
                    )
                    if not res.get("ok"):
                        self._send_json(
                            {"ok": False, "error": res.get("error")},
                            HTTPStatus.CONFLICT,
                        )
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/keys":
                if not debug_input_enabled:
                    self._send_json(
                        {
                            "ok": False,
                            "error": (
                                "Raw input endpoint /api/keys is disabled by default. "
                                "Restart bridge with --enable-debug-input or set "
                                f"{ENV_ENABLE_DEBUG_INPUT}=1."
                            ),
                        },
                        HTTPStatus.FORBIDDEN,
                    )
                    return
                try:
                    explicit_hwnd = body.get("hwnd")
                    res = ctrl.send_raw_keys(
                        [str(s) for s in body.get("keys", [])],
                        hwnd=int(explicit_hwnd) if explicit_hwnd else None,
                        allow_modal=bool(body.get("allow_modal", False)),
                    )
                    if not res.get("ok"):
                        self._send_json(
                            {"ok": False, "error": res.get("error")},
                            HTTPStatus.CONFLICT,
                        )
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/tree/activate":
                target = str(body.get("target_text") or "")
                if not target:
                    self._send_json({"ok": False, "error": "target_text is required"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    res = ctrl.activate_tree_row(target)
                    if not res.get("ok"):
                        self._send_json({"ok": False, "error": res.get("error")}, HTTPStatus.CONFLICT)
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/tree/uia":
                try:
                    res = ctrl.inspect_tree_uia(
                        max_depth=int(body.get("max_depth", 14)),
                        max_nodes=int(body.get("max_nodes", 900)),
                    )
                    if not res.get("ok"):
                        self._send_json({"ok": False, "error": res.get("error")}, HTTPStatus.CONFLICT)
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/tree/reset":
                try:
                    kinds = tuple(body.get("kinds") or ("normal", "popup", "template"))
                    res = ctrl.reset_tree_view(kinds=kinds)
                    if not res.get("ok"):
                        self._send_json({"ok": False, "error": res.get("error")}, HTTPStatus.CONFLICT)
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/tree/paste":
                try:
                    kind = str(body.get("screen_kind", "normal"))
                    res = ctrl.paste_tree_screen(
                        screen_kind=kind,
                        probe=bool(body.get("probe", False)),
                    )
                    if not res.get("ok"):
                        self._send_json({"ok": False, "error": res.get("error")}, HTTPStatus.CONFLICT)
                    else:
                        self._send_json(res)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/apply":
                try:
                    spec = ScreenSpec.from_dict(body.get("screen", body))
                    result = ctrl.apply_screen(
                        spec,
                        mode=str(body.get("mode", "auto_paste")),
                        paste_scope=str(body.get("paste_scope", "widgets")),
                        paste_strategy=str(body.get("paste_strategy", "batch")),
                        step_delay_seconds=float(body.get("step_delay_seconds", 0.18)),
                        capture_screenshot=bool(body.get("capture_screenshot", False)),
                        target_version=body.get("target_version"),
                        force_profile=body.get("force_profile"),
                        screen_targets=body.get("screen_targets"),
                        popup_targets=body.get("popup_targets"),
                        template_targets=body.get("template_targets"),
                    )
                    self._send_json(result.to_dict())
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/screens/open":
                try:
                    if "target" not in body:
                        raise ValueError("Missing required field 'target'.")
                    res = ctrl.open_screen(
                        body["target"],
                        screen_kind=str(body.get("screen_kind", "normal")),
                        project_name=body.get("project_name"),
                    )
                    status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
                    self._send_json(res, status)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/project/validate":
                try:
                    payload = validate_project_plan(
                        body.get("project", body),
                        target_version=body.get("target_version"),
                        force_profile=body.get("force_profile"),
                        backend=body.get("backend"),
                        registry=ctrl.registry,
                    )
                    self._send_json({"ok": True, "validation": payload})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/project/apply":
                try:
                    proj = ProjectSpec.from_dict(body.get("project", body))
                    result = ctrl.apply_project(
                        proj,
                        mode=str(body.get("mode", "auto_paste")),
                        capture_screenshot=bool(body.get("capture_screenshot", False)),
                        target_version=body.get("target_version"),
                        force_profile=body.get("force_profile"),
                    )
                    self._send_json(result.to_dict())
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/import":
                try:
                    wf_res = execute_import_request(body, controller=ctrl)
                    status = HTTPStatus.OK if wf_res.ok else HTTPStatus.BAD_REQUEST
                    self._send_json(wf_res.to_dict(), status)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/launch":
                res = ctrl.launch_itp(
                    project_path=body.get("project_path"),
                    exe_path=body.get("exe_path"),
                    wait_seconds=float(body.get("wait_seconds", 30.0)),
                    focus_if_running=bool(body.get("focus_if_running", True)),
                )
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
                self._send_json(res, status)
                return

            if path == "/api/focus":
                res = ctrl.focus_itp(
                    project_name=body.get("project_name"),
                    click_canvas=bool(body.get("click_canvas", False)),
                )
                status = HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT
                self._send_json(res, status)
                return

            if path == "/api/undo":
                result = ctrl.undo(
                    capture_screenshot=bool(body.get("capture_screenshot", False)),
                    project_name=body.get("project_name"),
                )
                status = HTTPStatus.OK if result.ok else HTTPStatus.CONFLICT
                self._send_json(result.to_dict(), status)
                return

            if path == "/api/screenshot":
                shot_path, err = ctrl.capture_screenshot(
                    label=str(body.get("label", "canvas")),
                    project_name=body.get("project_name"),
                    ensure_visible=bool(body.get("ensure_visible", True)),
                )
                if err:
                    self._send_json({"ok": False, "error": err}, HTTPStatus.CONFLICT)
                else:
                    self._send_json({"ok": True, "screenshot_path": shot_path})
                return

            if path == "/api/probe":
                try:
                    formats = read_itp_formats()
                    report = probe_payloads(
                        formats,
                        baseline_version=str(body.get("baseline", "V1R7C03SPC2")),
                    )
                    self._send_json({"ok": True, "probe": report.to_dict()})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/restart":
                if not is_uiaccess_bridge_installed():
                    self._send_json(
                        {"ok": False, "error": "UIAccess Bridge host is not installed; cannot self-restart."},
                        HTTPStatus.CONFLICT,
                    )
                    return
                self._send_json({"ok": True, "restarting": True, "message": "Restarting UIAccess Bridge on current desktop..."})

                def _do_restart() -> None:
                    server.shutdown()
                    server.server_close()
                    launch_bridge_uiaccess(host=host, port=port, token=token, wait_seconds=0.0)

                threading.Thread(target=_do_restart, daemon=True).start()
                return

            if path == "/api/shutdown":
                self._send_json({"ok": True, "message": "Shutting down Bridge..."})
                threading.Thread(target=server.shutdown, daemon=True).start()
                return

            self._send_json({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

    server = ThreadingHTTPServer((host, port), BridgeHandler)
    server.bridge_controller = ctrl  # type: ignore[attr-defined]
    return server


def run_bridge_server(
    *,
    host: str = "127.0.0.1",
    port: int = 17890,
    token: str | None = None,
    capture_dir: Path | None = None,
    log_file: Path | None = None,
    show_hud: bool = True,
    enable_debug_input: bool | None = None,
) -> int:
    log_fh = None
    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = log_path.open("a", encoding="utf-8", buffering=1)
        sys.stdout = log_fh
        sys.stderr = log_fh
    elif sys.stdout is None:
        log_fh = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = log_fh
        if sys.stderr is None:
            sys.stderr = log_fh

    hud: BridgeHudWindow | None = None
    try:
        if show_hud and sys.platform == "win32" and (get_current_desktop_name() or "").lower() == "default":
            if is_current_process_uiaccess():
                badge = "UIAccess"
            elif is_current_process_admin():
                badge = "Admin"
            else:
                badge = "Local"
            hud = BridgeHudWindow(host=host, port=port, mode_badge=badge)
            if not hud.start():
                hud = None

        ctrl = BridgeController(
            capture_dir=capture_dir,
            status_callback=hud.update_from_event if hud is not None else None,
        )
        server = create_bridge_server(
            host=host,
            port=port,
            token=token,
            controller=ctrl,
            enable_debug_input=enable_debug_input,
        )
        print(f"itpeasy Desktop Bridge v{__version__} listening on http://{host}:{port}")
        print(f"  REST API  : http://{host}:{port}/api/env | /api/focus | /api/apply | /api/undo | /api/screenshot")
        print(f"  HTTP MCP  : http://{host}:{port}/mcp")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down itpeasy Desktop Bridge...")
        finally:
            server.server_close()
        return 0
    finally:
        if hud is not None:
            hud.stop()
        if log_fh is not None:
            sys.stdout = orig_stdout
            sys.stderr = orig_stderr
            log_fh.close()
