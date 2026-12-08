"""Minimal process entrypoints for itpeasy (mcp / bridge / doctor).

End users interact with itpeasy through an AI client (MCP + Skill); this CLI
provides only the process launchers and environment self-check required by MCP
clients, the Windows UIAccess Desktop Bridge host, and installation guides.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from itpeasy import __version__
from itpeasy.app.doctor import run_doctor
from itpeasy.bridge.server import run_bridge_server
from itpeasy.bridge.service import (
    DEFAULT_BRIDGE_URL,
    install_uiaccess_bridge,
    is_uiaccess_bridge_installed,
    launch_bridge_uiaccess,
    probe_bridge_health,
    request_bridge_shutdown,
    uninstall_uiaccess_bridge,
)
from itpeasy.mcp_server.server import run_stdio_mcp_server


def _cmd_mcp(args: argparse.Namespace) -> int:
    run_stdio_mcp_server(
        bridge_url=args.bridge_url,
        bridge_token=args.token,
        auto_start_bridge=bool(args.auto_start_bridge),
    )
    return 0


def _cmd_bridge(args: argparse.Namespace) -> int:
    action = str(args.action or "run")
    probe_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    base_url = f"http://{probe_host}:{args.port}"

    if action == "run":
        capture_dir = Path(args.capture_dir) if args.capture_dir else None
        log_path = Path(args.log_file) if args.log_file else None
        return run_bridge_server(
            host=args.host,
            port=args.port,
            token=args.token,
            capture_dir=capture_dir,
            log_file=log_path,
            show_hud=not bool(args.no_hud),
            enable_debug_input=True if args.enable_debug_input else None,
        )

    if action == "install":
        res = install_uiaccess_bridge()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if action == "uninstall":
        res = uninstall_uiaccess_bridge()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if action == "status":
        health = probe_bridge_health(base_url, token=args.token)
        payload: dict[str, Any] = {
            "url": base_url,
            "uiaccess_installed": is_uiaccess_bridge_installed(),
            "running": health is not None,
            "health": health,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if action == "start":
        res = launch_bridge_uiaccess(host=args.host, port=args.port, token=args.token)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if action == "stop":
        health = probe_bridge_health(base_url, token=args.token)
        if health is None:
            print(json.dumps({"ok": True, "stopped": False, "message": "Bridge is not running."}, ensure_ascii=False))
            return 0
        resp = request_bridge_shutdown(base_url, token=args.token)
        print(json.dumps({"ok": True, "stopped": True, "response": resp}, ensure_ascii=False, indent=2))
        return 0

    raise ValueError(f"Unknown bridge action: {action!r}")


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(
        explicit_version=args.version,
        force_profile=args.force_profile,
        probe_bridge=not bool(args.no_bridge),
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("ok") else 1

    profile = report["itp"]["profile"]
    fb = report["file_backend"]
    db = report["desktop_bridge"]
    opt = report["optional_capabilities"]
    print(f"itpeasy v{report['itpeasy_version']} (Python {report['python']['version']}, {report['python']['arch_bits']}-bit)")
    print(f"  Data dir         : {report['paths']['data_dir']}")
    print(f"  Config file      : {report['paths']['config_path']} ({'exists' if report['paths']['config_exists'] else 'missing'})")
    print(f"  ITP detected     : {report['itp']['detected_version']} (source={report['itp']['version_source']})")
    print(f"  Profile          : {profile['status']} -> {profile['version_id']} ({profile['supported_widget_count']} widgets)")
    print(
        f"  File backend     : {'READY' if fb['ready'] else 'NOT READY'} "
        f"(sqlite3.dll={'ok' if fb['sqlite3_dll_found'] else 'missing'}, "
        f"key={'set' if fb['sqlite_key_configured'] else 'missing'})"
    )
    print(
        f"  Desktop Bridge   : {'RUNNING' if db['running'] else 'STOPPED'} "
        f"(uiaccess_installed={db['uiaccess_installed']}, url={db['url'] or DEFAULT_BRIDGE_URL})"
    )
    print(
        f"  Optional         : browser={'ok' if opt['browser_executable'] else 'missing'}, "
        f"ocr={'ok' if (opt['pillow_installed'] and opt['winocr_installed']) else 'not installed'}"
    )
    if report["recommendations"]:
        print("  Recommendations:")
        for item in report["recommendations"]:
            print(f"    - {item}")
    return 0 if report.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="itpeasy",
        description="AI-first MCP server, offline .hmiproj backend, and Desktop Bridge for Inovance InoTouchPad (ITP).",
    )
    parser.add_argument("--version", action="version", version=f"itpeasy {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_mcp = sub.add_parser("mcp", help="Run stdio MCP server (for Cursor / Claude / Antigravity).")
    p_mcp.add_argument("--bridge-url", help="Optional Desktop Bridge URL to proxy desktop tool calls to.")
    p_mcp.add_argument("--token", help="Optional Bearer token for Bridge.")
    p_mcp.add_argument(
        "--auto-start-bridge",
        action="store_true",
        help="Auto-discover or zero-UAC launch installed UIAccess Desktop Bridge on demand for desktop MCP tools.",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    p_bridge = sub.add_parser(
        "bridge",
        help="Run or manage the Windows Desktop Bridge daemon (run | install | uninstall | status | start | stop).",
    )
    p_bridge.add_argument(
        "action",
        nargs="?",
        choices=["run", "install", "uninstall", "status", "start", "stop"],
        default="run",
        help="Bridge action (default: run).",
    )
    p_bridge.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    p_bridge.add_argument("--port", type=int, default=17890, help="Bind port (default: 17890).")
    p_bridge.add_argument("--token", help="Required Bearer token when binding non-loopback host.")
    p_bridge.add_argument("--capture-dir", help="Override directory for captured PNG screenshots.")
    p_bridge.add_argument("--log-file", help="Optional log file path for Desktop Bridge output.")
    p_bridge.add_argument("--no-hud", action="store_true", help="Disable the floating desktop status HUD.")
    p_bridge.add_argument(
        "--enable-debug-input",
        action="store_true",
        help="Enable raw mouse/keyboard debug routes (/api/click, /api/keys).",
    )
    p_bridge.set_defaults(func=_cmd_bridge)

    p_doc = sub.add_parser("doctor", help="Inspect Python, ITP, .hmiproj backend, and Desktop Bridge readiness.")
    p_doc.add_argument("--version", help="Explicit target ITP version.")
    p_doc.add_argument("--force-profile", help="Force a specific profile ID.")
    p_doc.add_argument("--no-bridge", action="store_true", help="Skip probing local Desktop Bridge.")
    p_doc.add_argument("--json", action="store_true", help="Output JSON.")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
