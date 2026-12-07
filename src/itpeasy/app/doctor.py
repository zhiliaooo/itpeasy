"""Environment self-diagnosis shared by MCP (`itp_doctor`) and CLI (`itpeasy doctor`)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import platform
import struct
import sys
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION, __version__
from itpeasy.backend.capabilities import CLIPBOARD_BACKEND, FILE_BACKEND
from itpeasy.backend.file.bridge_cache import cached_exe_path, resolve_csc32
from itpeasy.backend.file.codec import (
    ENV_VENDOR_DIR,
    discover_default_base_project,
    discover_vendor_dirs,
)
from itpeasy.bridge.service import (
    DEFAULT_BRIDGE_URL,
    is_uiaccess_bridge_installed,
    resolve_bridge_url,
)
from itpeasy.paths import (
    get_cache_dir,
    get_capture_dir,
    get_config_path,
    get_data_dir,
    get_default_bridge_log_path,
)
from itpeasy.version.detector import detect_environment
from itpeasy.version.registry import ProfileRegistry


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _detect_browser_path() -> str | None:
    try:
        from itpeasy.importers.dom_collector import find_browser_executable

        found = find_browser_executable()
        return str(found) if found else None
    except Exception:
        return None


def _detect_powershell_32() -> Path | None:
    if os.name != "nt":
        return None
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidate = system_root / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return candidate if candidate.is_file() else None


def run_doctor(
    *,
    explicit_version: str | None = None,
    force_profile: str | None = None,
    read_live_clipboard: bool = False,
    probe_bridge: bool = True,
    registry: ProfileRegistry | None = None,
) -> dict[str, Any]:
    """Run a fast, read-only diagnostic covering both offline file and live desktop backends."""
    reg = registry or ProfileRegistry()
    env = detect_environment(
        explicit_version=explicit_version,
        read_live_clipboard=read_live_clipboard,
    )
    res = reg.resolve(env.detected_version, force_profile=force_profile)

    data_dir = get_data_dir()
    cfg_path = get_config_path()

    # File backend checks
    vendor_candidates = discover_vendor_dirs()
    vendor_dir = next((p for p in vendor_candidates if (p / "sqlite3.dll").is_file()), None)
    default_base = discover_default_base_project(vendor_dir) if vendor_dir is not None else None
    ps32 = _detect_powershell_32()
    csc32 = resolve_csc32()
    exe_cache = cached_exe_path()
    file_issues: list[str] = []
    if os.name != "nt":
        file_issues.append("Native .hmiproj SQLite bridge requires Windows.")
    if vendor_dir is None:
        file_issues.append(
            f"sqlite3.dll not found. Install InoTouchPad or set {ENV_VENDOR_DIR} / 'vendor_dir' in {cfg_path}."
        )
    if os.name == "nt" and ps32 is None:
        file_issues.append("32-bit SysWOW64 Windows PowerShell not found.")
    file_ready = (os.name == "nt") and (vendor_dir is not None) and (ps32 is not None)

    # Desktop bridge checks
    uiaccess_installed = is_uiaccess_bridge_installed()
    bridge_url: str | None = None
    bridge_health: dict[str, Any] | None = None
    if probe_bridge:
        bridge_url, bridge_health = resolve_bridge_url(None, auto_discover=True)

    # Optional capabilities
    browser_path = _detect_browser_path()
    pillow_ok = _has_module("PIL")
    winocr_ok = _has_module("winocr")

    recommendations: list[str] = []
    if not res.is_usable:
        recommendations.append(
            "No supported ITP version detected. Ensure InoTouchPad is installed (baseline V1R7C03SPC2) "
            "or pass target_version / ITP_TARGET_VERSION."
        )
    if not file_ready:
        recommendations.extend(file_issues)
    if os.name == "nt" and not uiaccess_installed and bridge_health is None:
        recommendations.append(
            "For live auto-paste & screenshot verification into InoTouchPad, install the optional "
            "UIAccess Desktop Bridge once (run `itpeasy bridge install`)."
        )
    if os.name == "nt" and not (pillow_ok and winocr_ok):
        recommendations.append(
            "Optional: install `itpeasy[ocr]` (pillow + winocr) to enable Project Tree OCR for "
            "multi-screen live desktop orchestration."
        )

    catalog = (
        res.adapter.load_widget_catalog()
        if res.adapter and hasattr(res.adapter, "load_widget_catalog")
        else {}
    )
    supported_widget_count = len(catalog) or (
        len(res.manifest.supported_widgets) if res.manifest else 0
    )

    return {
        "ok": bool(res.is_usable and (file_ready or bridge_health is not None or uiaccess_installed)),
        "itpeasy_version": __version__,
        "dsl_schema_version": DSL_SCHEMA_VERSION,
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "arch_bits": struct.calcsize("P") * 8,
            "platform": sys.platform,
        },
        "paths": {
            "data_dir": str(data_dir),
            "cache_dir": str(get_cache_dir()),
            "config_path": str(cfg_path),
            "config_exists": cfg_path.is_file(),
            "capture_dir": str(get_capture_dir()),
            "bridge_log": str(get_default_bridge_log_path()),
        },
        "itp": {
            "detected_version": env.detected_version,
            "version_source": env.version_source,
            "registry_versions": env.registry_versions,
            "running_processes": [
                {"pid": p.pid, "name": p.name, "exe_path": p.exe_path}
                for p in env.running_processes
            ],
            "profile": {
                "status": res.status.value,
                "version_id": res.manifest.version_id if res.manifest else None,
                "qt_major": res.manifest.qt_major if res.manifest else None,
                "supported_widget_count": supported_widget_count,
                "warning": res.warning,
                "error": res.error,
            },
        },
        "file_backend": {
            "ready": file_ready,
            "vendor_dir": str(vendor_dir) if vendor_dir else None,
            "default_base_project": str(default_base) if default_base else None,
            "sqlite3_dll_found": vendor_dir is not None,
            "powershell_32_found": ps32 is not None,
            "csc_32_found": csc32 is not None,
            "bridge_exe_cached": exe_cache.is_file(),
            "issues": file_issues,
            "capabilities": FILE_BACKEND.to_dict(),
        },
        "desktop_bridge": {
            "uiaccess_installed": uiaccess_installed,
            "running": bridge_health is not None,
            "url": bridge_url or DEFAULT_BRIDGE_URL,
            "uiaccess": bridge_health.get("uiaccess") if isinstance(bridge_health, dict) else False,
            "is_admin": bridge_health.get("is_admin") if isinstance(bridge_health, dict) else False,
            "desktop": bridge_health.get("desktop") if isinstance(bridge_health, dict) else None,
            "capabilities": CLIPBOARD_BACKEND.to_dict(),
        },
        "optional_capabilities": {
            "browser_executable": browser_path,
            "pillow_installed": pillow_ok,
            "winocr_installed": winocr_ok,
        },
        "recommendations": recommendations,
    }


__all__ = ["run_doctor"]
