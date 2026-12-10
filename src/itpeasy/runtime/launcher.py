"""Win32 InoTouchPad executable discovery and interactive-desktop launcher."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from collections.abc import Mapping
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from itpeasy.version.detector import detect_registry_versions

SW_SHOWNORMAL = 1

UIPI_ERROR_CODE = "UIPI_PRIVILEGE_MISMATCH"
UIPI_PRIVILEGE_MISMATCH_MESSAGE = (
    "UIPI privilege mismatch: InoTouchPad is running with higher privileges than Bridge. "
    "Relaunch Bridge as Administrator for automated Ctrl+V."
)


def _window_can_control(window: Any) -> bool | None:
    """Read ``can_control`` from a WindowInfo, a window dict, or a plain bool."""
    if isinstance(window, bool):
        return window
    if window is None:
        return None
    if isinstance(window, Mapping):
        value = window.get("can_control")
    else:
        value = getattr(window, "can_control", None)
    return None if value is None else bool(value)


def uipi_recovery_guidance(
    window: Any = None,
    *,
    project_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build structured recovery guidance when UIPI blocks automated Ctrl+V.

    ``window`` accepts a :class:`~itpeasy.runtime.window.WindowInfo`, a window
    dict (as returned by routing / MCP JSON), or a plain ``bool``.  A controllable
    window returns ``{"ok": True, ...}``; ``can_control=False`` returns the
    ``UIPI_PRIVILEGE_MISMATCH`` diagnostic with actionable recommendations.
    This helper is pure and never touches a real InoTouchPad process.
    """
    can_control = _window_can_control(window)
    if can_control is not False:
        return {
            "ok": True,
            "can_control": can_control,
            "error_code": None,
            "error": None,
            "recommendations": [],
        }

    launch_arguments: dict[str, Any] = {}
    if project_path is not None and str(project_path).strip():
        launch_arguments["project_path"] = str(project_path)

    return {
        "ok": False,
        "can_control": False,
        "error_code": UIPI_ERROR_CODE,
        "error": UIPI_PRIVILEGE_MISMATCH_MESSAGE,
        "recommendations": [
            {
                "action": "relaunch_itp_non_elevated",
                "tool": "itp_launch_itp",
                "arguments": launch_arguments,
                "note": "以 RunAsInvoker 重启 InoTouchPad，避免提权窗口",
            },
            {
                "action": "install_bridge",
                "command": "itpeasy bridge install",
                "note": "安装 UIAccess 宿主后可跨完整性级别自动化",
            },
            {
                "action": "clipboard_only",
                "note": "先用 clipboard_only 由用户手动 Ctrl+V",
            },
        ],
    }


def find_itp_executable(explicit_exe: str | Path | None = None) -> Path | None:
    """Locate `InoTouchPad.exe` via explicit path, `ITP_VENDOR_DIR`, or Windows registry."""
    candidates: list[Path] = []
    if explicit_exe:
        p = Path(str(explicit_exe)).expanduser()
        if p.is_dir():
            candidates.append(p / "InoTouchPad.exe")
        else:
            candidates.append(p)

    env_dir = (os.environ.get("ITP_VENDOR_DIR") or "").strip()
    if env_dir:
        ep = Path(env_dir).expanduser()
        candidates.append(ep / "InoTouchPad.exe" if ep.is_dir() else ep)

    try:
        for item in detect_registry_versions():
            loc = str(item.get("install_location") or "").strip()
            if loc:
                candidates.append(Path(loc) / "InoTouchPad.exe")
    except Exception:
        pass

    for root in (
        Path(r"C:\Program Files\InoTouchPad"),
        Path(r"C:\Program Files (x86)\InoTouchPad"),
    ):
        candidates.append(root / "InoTouchPad.exe")

    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def launch_itp_process(
    exe_path: str | Path,
    *,
    project_path: str | Path | None = None,
) -> dict[str, Any]:
    """Launch `InoTouchPad.exe` via documented Win32 `ShellExecuteW` with its install dir as cwd."""
    if sys.platform != "win32":
        return {"ok": False, "error": "InoTouchPad launch is only supported on Windows."}

    exe = Path(str(exe_path)).expanduser()
    if not exe.is_file():
        return {"ok": False, "error": f"InoTouchPad executable not found: {exe}"}

    params = ""
    resolved_project: str | None = None
    if project_path is not None and str(project_path).strip():
        proj = Path(str(project_path)).expanduser().resolve()
        if not proj.is_file():
            return {"ok": False, "error": f"Project file not found: {proj}"}
        resolved_project = str(proj)
        params = f'"{resolved_project}"'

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
    rc = int(shell32.ShellExecuteW(None, "open", str(exe), params, str(exe.parent), SW_SHOWNORMAL))
    if rc <= 32:
        return {
            "ok": False,
            "error": f"ShellExecuteW failed to launch {exe} (code={rc}).",
            "shell_code": rc,
            "exe_path": str(exe),
            "project_path": resolved_project,
        }
    return {
        "ok": True,
        "launched": True,
        "shell_code": rc,
        "exe_path": str(exe),
        "working_dir": str(exe.parent),
        "project_path": resolved_project,
    }


def find_simulator_executable(vendor_dir: Path | None = None) -> Path | None:
    """Locate the vendor ``HMISimulator.exe`` (explicit dir, ITP sibling, or discovered installs)."""
    candidates: list[Path] = []

    if vendor_dir is not None:
        p = Path(str(vendor_dir)).expanduser()
        candidates.append(p / "HMISimulator.exe" if p.is_dir() else p)

    itp_exe = find_itp_executable()
    if itp_exe is not None:
        candidates.append(itp_exe.parent / "HMISimulator.exe")

    # Imported lazily: the file backend is comparatively heavy and the
    # launcher module is imported by ``itpeasy.runtime`` at startup.
    try:
        from itpeasy.backend.file.codec import discover_vendor_dirs

        for install_dir in discover_vendor_dirs():
            candidates.append(Path(install_dir) / "HMISimulator.exe")
    except Exception:
        pass

    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def launch_itp_non_elevated(
    exe_path: str | Path | None = None,
    *,
    project_path: str | Path | None = None,
    desktop_name: str | None = None,
) -> dict[str, Any]:
    """Launch ``InoTouchPad.exe`` without UAC elevation via ``__COMPAT_LAYER=RunAsInvoker``.

    When ``desktop_name`` is given it is assigned to ``subprocess.STARTUPINFO().lpDesktop``.
    CPython forwards only a subset of the ``STARTUPINFO`` fields, so genuine
    hidden-desktop hosting of the simulator uses
    :func:`itpeasy.runtime.simulator._default_process_launcher` (raw
    ``CreateProcessW``) instead.
    """
    if sys.platform != "win32":
        return {"ok": False, "error": "InoTouchPad launch is only supported on Windows."}

    exe = Path(str(exe_path)).expanduser() if exe_path else find_itp_executable()
    if exe is None or not exe.is_file():
        return {"ok": False, "error": f"InoTouchPad executable not found: {exe}"}

    resolved_project: str | None = None
    argv = [str(exe)]
    if project_path is not None and str(project_path).strip():
        proj = Path(str(project_path)).expanduser().resolve()
        if not proj.is_file():
            return {"ok": False, "error": f"Project file not found: {proj}"}
        resolved_project = str(proj)
        argv.append(resolved_project)

    env = dict(os.environ)
    env["__COMPAT_LAYER"] = "RunAsInvoker"

    kwargs: dict[str, Any] = {"cwd": str(exe.parent), "env": env}
    if desktop_name:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.lpDesktop = str(desktop_name)
        kwargs["startupinfo"] = startupinfo

    try:
        process = subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        return {
            "ok": False,
            "error": f"Failed to launch {exe} non-elevated: {exc}",
            "executable": str(exe),
            "project_path": resolved_project,
        }

    return {
        "ok": True,
        "pid": process.pid,
        "executable": str(exe),
        "working_dir": str(exe.parent),
        "project_path": resolved_project,
        "non_elevated": True,
        "desktop_name": desktop_name,
        "compat_layer": env["__COMPAT_LAYER"],
    }


@dataclass(slots=True)
class CompileArtifactsStatus:
    """Freshness-independent inspection of the vendor compiler output tree."""

    project_dir: str
    obj_dir: bool
    sr_count: int
    obj_runtime_db: bool
    runtime_ini: bool
    runtime_db: bool
    runtime_bin: bool
    compile_objects: bool
    runtime_bundle: bool
    complete: bool
    stage: str
    missing: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def inspect_compile_artifacts(project_dir: Path) -> CompileArtifactsStatus:
    """Check the vendor compiler output required to run ``HMISimulator.exe``.

    Empty (0-byte) files are treated as missing so a half-written compile can
    never be reported as complete.  Stages mirror the vendor pipeline:
    ``no-output`` -> ``partial-output`` -> ``compiled-objects-only`` ->
    ``runtime-bundle``.
    """

    root = Path(project_dir).expanduser()

    def _nonempty(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    obj = root / "obj"
    obj_dir = obj.is_dir()
    try:
        sr_count = sum(1 for path in obj.glob("*.sr") if _nonempty(path)) if obj_dir else 0
    except OSError:
        sr_count = 0

    obj_runtime_db = _nonempty(obj / "runtime.db")
    runtime_ini = _nonempty(root / "runtime.ini")
    runtime_db = _nonempty(root / "runtime.db")
    runtime_bin = _nonempty(root / "runtime.bin")

    compile_objects = bool(sr_count and obj_runtime_db)
    runtime_bundle = runtime_ini and runtime_db and runtime_bin
    complete = compile_objects and runtime_bundle

    missing: list[str] = []
    if not sr_count:
        missing.append("obj/*.sr")
    if not obj_runtime_db:
        missing.append("obj/runtime.db")
    if not runtime_ini:
        missing.append("runtime.ini")
    if not runtime_db:
        missing.append("runtime.db")
    if not runtime_bin:
        missing.append("runtime.bin")

    if complete:
        stage = "runtime-bundle"
    elif compile_objects:
        stage = "compiled-objects-only"
    elif sr_count or obj_runtime_db:
        stage = "partial-output"
    else:
        stage = "no-output"

    return CompileArtifactsStatus(
        project_dir=str(root),
        obj_dir=obj_dir,
        sr_count=sr_count,
        obj_runtime_db=obj_runtime_db,
        runtime_ini=runtime_ini,
        runtime_db=runtime_db,
        runtime_bin=runtime_bin,
        compile_objects=compile_objects,
        runtime_bundle=runtime_bundle,
        complete=complete,
        stage=stage,
        missing=tuple(missing),
    )


__all__ = [
    "CompileArtifactsStatus",
    "UIPI_ERROR_CODE",
    "UIPI_PRIVILEGE_MISMATCH_MESSAGE",
    "find_itp_executable",
    "find_simulator_executable",
    "inspect_compile_artifacts",
    "launch_itp_non_elevated",
    "launch_itp_process",
    "uipi_recovery_guidance",
]
