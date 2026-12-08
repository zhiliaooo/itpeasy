"""Desktop Bridge auto-discovery and zero-UAC UIAccess launch helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse

DEFAULT_BRIDGE_HOST = "127.0.0.1"
DEFAULT_BRIDGE_PORT = 17890
DEFAULT_BRIDGE_URL = f"http://{DEFAULT_BRIDGE_HOST}:{DEFAULT_BRIDGE_PORT}"
UIACCESS_INSTALL_DIR = Path(r"C:\Program Files\itpeasy")
UIACCESS_EXE_PATH = UIACCESS_INSTALL_DIR / "itpeasy-bridge-uiaccess.exe"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    headers: dict[str, str] = {}
    data: bytes | None = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    elif method.upper() == "POST":
        headers["Content-Type"] = "application/json"
        data = b"{}"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urlrequest.Request(url, data=data, headers=headers, method=method.upper())
    opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw) if raw else {}


def probe_bridge_health(
    bridge_url: str = DEFAULT_BRIDGE_URL,
    *,
    token: str | None = None,
    timeout: float = 1.2,
) -> dict[str, Any] | None:
    """Probe `<bridge_url>/api/health` and return the parsed payload if healthy, else `None`."""
    base = bridge_url.rstrip("/")
    try:
        data = _http_json(f"{base}/api/health", method="GET", token=token, timeout=timeout)
    except (urlerror.URLError, OSError, ValueError, TimeoutError):
        return None
    if isinstance(data, dict) and data.get("ok"):
        return data
    return None


def resolve_bridge_url(
    explicit_url: str | None = None,
    *,
    token: str | None = None,
    auto_discover: bool = True,
    default_url: str = DEFAULT_BRIDGE_URL,
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve the Bridge URL from explicit flag, `ITP_BRIDGE_URL`, or local loopback discovery."""
    if explicit_url is not None and explicit_url.strip():
        cleaned = explicit_url.strip().rstrip("/")
        if cleaned.lower() in ("none", "local", "off"):
            return None, None
        return cleaned, probe_bridge_health(cleaned, token=token)

    env_url = (os.environ.get("ITP_BRIDGE_URL") or "").strip().rstrip("/")
    if env_url:
        if env_url.lower() in ("none", "local", "off"):
            return None, None
        return env_url, probe_bridge_health(env_url, token=token)

    if auto_discover:
        cleaned_default = default_url.rstrip("/")
        health = probe_bridge_health(cleaned_default, token=token)
        if health is not None:
            return cleaned_default, health
    return None, None


def request_bridge_shutdown(
    bridge_url: str = DEFAULT_BRIDGE_URL,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    """Request a running Bridge to shut down cleanly."""
    base = bridge_url.rstrip("/")
    return _http_json(f"{base}/api/shutdown", method="POST", body={}, token=token, timeout=5.0)


def is_uiaccess_bridge_installed(exe_path: Path = UIACCESS_EXE_PATH) -> bool:
    """Return True if the signed `uiAccess=true` host executable is installed."""
    return sys.platform == "win32" and Path(exe_path).is_file()


def launch_bridge_uiaccess(
    *,
    host: str = DEFAULT_BRIDGE_HOST,
    port: int = DEFAULT_BRIDGE_PORT,
    token: str | None = None,
    exe_path: Path = UIACCESS_EXE_PATH,
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Launch the signed `uiAccess=true` Bridge host with zero UAC prompts."""
    if sys.platform != "win32":
        return {"ok": False, "started": False, "error": "UIAccess launch is only available on Windows."}

    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    base_url = f"http://{probe_host}:{port}"
    existing = probe_bridge_health(base_url, token=token, timeout=1.0)
    if existing is not None and (existing.get("is_admin") or existing.get("uiaccess")):
        return {"ok": True, "already_running": True, "url": base_url, "health": existing}
    if existing is not None:
        try:
            request_bridge_shutdown(base_url, token=token)
            time.sleep(0.4)
        except Exception:
            pass

    exe = Path(exe_path)
    if not exe.is_file():
        return {
            "ok": False,
            "started": False,
            "installed": False,
            "url": base_url,
            "error": f"UIAccess Bridge host not installed at {exe}.",
        }

    arg_parts = ["--host", host, "--port", str(port)]
    if token:
        arg_parts.extend(["--token", f'"{token}"'])
    params = " ".join(arg_parts)

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_size_t
    rc = int(shell32.ShellExecuteW(None, "open", str(exe), params, str(exe.parent), 0))
    if rc <= 32:
        return {
            "ok": False,
            "started": False,
            "installed": True,
            "url": base_url,
            "error": f"ShellExecuteW({exe}) failed with code {rc}.",
        }

    if wait_seconds <= 0:
        return {"ok": True, "started": True, "installed": True, "url": base_url, "health": None}

    deadline = time.monotonic() + wait_seconds
    health: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        health = probe_bridge_health(base_url, token=token, timeout=0.8)
        if health is not None:
            break
        time.sleep(0.25)

    if health is None:
        return {
            "ok": False,
            "started": False,
            "installed": True,
            "url": base_url,
            "error": f"Timed out waiting {wait_seconds:.1f}s for UIAccess Bridge at {base_url}.",
        }

    desktop = health.get("desktop")
    if isinstance(desktop, str) and desktop and desktop.lower() != "default":
        try:
            request_bridge_shutdown(base_url, token=token)
        except Exception:
            pass
        return {
            "ok": False,
            "started": False,
            "installed": True,
            "desktop_isolated": True,
            "desktop": desktop,
            "uiaccess": bool(health.get("uiaccess")),
            "url": base_url,
            "error": (
                f"UIAccess host started in isolated desktop {desktop!r} instead of 'Default'; "
                "cannot see main desktop InoTouchPad windows."
            ),
        }

    if not health.get("uiaccess"):
        return {
            "ok": False,
            "started": True,
            "installed": True,
            "uiaccess": False,
            "desktop": desktop,
            "url": base_url,
            "health": health,
            "error": (
                "UIAccess host started without TokenUIAccess=1; verify signature and "
                "Program Files location, or re-run install_uiaccess_bridge.bat."
            ),
        }

    return {
        "ok": True,
        "started": True,
        "installed": True,
        "uiaccess": True,
        "desktop": desktop,
        "url": base_url,
        "health": health,
    }


def ensure_bridge_running(
    *,
    explicit_url: str | None = None,
    token: str | None = None,
    auto_discover: bool = True,
    auto_start_uiaccess: bool = True,
    default_url: str = DEFAULT_BRIDGE_URL,
    uiaccess_launcher=launch_bridge_uiaccess,
    uiaccess_installed_checker=is_uiaccess_bridge_installed,
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """Resolve a healthy Bridge URL, auto-launching the zero-UAC UIAccess host when installed."""
    url, health = resolve_bridge_url(
        explicit_url,
        token=token,
        auto_discover=auto_discover,
        default_url=default_url,
    )
    if url is not None and health is not None:
        return url, health, None
    if url is not None:
        return url, None, None

    cleaned_explicit = (explicit_url or "").strip().lower()
    env_url = (os.environ.get("ITP_BRIDGE_URL") or "").strip().lower()
    if cleaned_explicit in ("none", "local", "off") or env_url in ("none", "local", "off"):
        return None, None, None
    if not auto_discover or not auto_start_uiaccess or not uiaccess_installed_checker():
        return None, None, None

    parsed = urlparse(default_url)
    host = parsed.hostname or DEFAULT_BRIDGE_HOST
    port = parsed.port or DEFAULT_BRIDGE_PORT
    res = uiaccess_launcher(host=host, port=port, token=token)
    if res.get("ok"):
        return str(res.get("url") or default_url.rstrip("/")), res.get("health"), None
    return None, None, str(res.get("error") or "Failed to launch UIAccess Bridge.")


def get_uiaccess_assets_dir() -> Path:
    """Locate the directory holding UIAccess host sources and PowerShell scripts."""
    pkg_assets = Path(__file__).resolve().parent.parent / "assets" / "uiaccess"
    if (pkg_assets / "install_uiaccess_bridge.ps1").is_file():
        return pkg_assets
    repo_assets = Path(__file__).resolve().parent.parent.parent.parent / "tools" / "uiaccess"
    if (repo_assets / "install_uiaccess_bridge.ps1").is_file():
        return repo_assets
    raise FileNotFoundError(
        f"UIAccess installer assets not found in {pkg_assets} or {repo_assets}."
    )


def _run_elevated_powershell(script_path: Path, args: list[str]) -> dict[str, Any]:
    """Run a PowerShell script directly (if admin) or elevated via UAC ``ShellExecuteW``."""
    if sys.platform != "win32":
        return {"ok": False, "error": "UIAccess installer is only available on Windows."}
    import subprocess
    from itpeasy.version.detector import is_current_process_admin

    ps_args = [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        *args,
    ]
    if is_current_process_admin():
        proc = subprocess.run(
            ["powershell.exe", *ps_args],
            capture_output=True,
            text=True,
        )
        return {
            "ok": proc.returncode == 0,
            "elevated": False,
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }

    def _quote(s: str) -> str:
        return f'"{s}"' if (" " in s or "\t" in s) else s

    params = " ".join(_quote(a) for a in ps_args)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.argtypes = [
        wintypes.HWND,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_size_t
    rc = int(shell32.ShellExecuteW(None, "runas", "powershell.exe", params, str(script_path.parent), 1))
    if rc <= 32:
        return {"ok": False, "elevated": True, "error": f"UAC elevation cancelled or failed (code {rc})."}
    return {
        "ok": True,
        "elevated": True,
        "message": "Elevated PowerShell installer launched. Wait for it to finish, then re-run doctor.",
    }


def install_uiaccess_bridge(*, python_exe: str | None = None) -> dict[str, Any]:
    """Install and sign the zero-UAC UIAccess Desktop Bridge host into Program Files."""
    assets = get_uiaccess_assets_dir()
    script = assets / "install_uiaccess_bridge.ps1"
    py = python_exe or sys.executable
    return _run_elevated_powershell(script, ["-PythonExe", str(py)])


def uninstall_uiaccess_bridge() -> dict[str, Any]:
    """Remove the installed UIAccess Desktop Bridge host and its local signing certificate."""
    assets = get_uiaccess_assets_dir()
    script = assets / "uninstall_uiaccess_bridge.ps1"
    return _run_elevated_powershell(script, [])
