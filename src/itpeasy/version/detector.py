"""Multi-source InoTouchPad (ITP) version & Windows UIPI environment detector."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
import os
import re
import sys
from typing import Any

from itpeasy.clipboard.win32 import read_itp_formats
from itpeasy.profiles.base import scan_clipboard_xml

ENV_TARGET_VERSION = "ITP_TARGET_VERSION"
ITP_VERSION_PATTERN = re.compile(r"(V\d+R\d+(?:C\d+)?(?:SPC\d+)?)", re.IGNORECASE)


@dataclass(slots=True)
class ProcessInfo:
    pid: int
    name: str
    can_query: bool
    exe_path: str | None = None
    integrity_rid: int | None = None


@dataclass(slots=True)
class EnvironmentReport:
    detected_version: str | None
    version_source: str | None
    clipboard_project: str | None = None
    clipboard_uid: str | None = None
    clipboard_version: str | None = None
    registry_versions: list[dict[str, str]] = field(default_factory=list)
    running_processes: list[ProcessInfo] = field(default_factory=list)
    is_current_process_admin: bool = False
    is_current_process_uiaccess: bool = False
    uipi_ok: bool | None = None
    uipi_warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_current_process_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_current_process_uiaccess() -> bool:
    """Return True if the current Windows process token has TokenUIAccess=1."""
    if sys.platform != "win32":
        return False
    TOKEN_QUERY = 0x0008
    TokenUIAccess = 26
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL

    htok = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(htok)):
        return False
    try:
        uiaccess = wintypes.DWORD(0)
        needed = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            htok,
            TokenUIAccess,
            ctypes.byref(uiaccess),
            ctypes.sizeof(uiaccess),
            ctypes.byref(needed),
        )
        return bool(ok and uiaccess.value != 0)
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(htok)


def detect_registry_versions() -> list[dict[str, str]]:
    """Query Windows Uninstall registry keys for installed InoTouchPad versions."""
    if sys.platform != "win32":
        return []
    import winreg

    hives_and_paths = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for hive, base_path in hives_and_paths:
        try:
            with winreg.OpenKey(hive, base_path) as key:
                subkey_count = winreg.QueryInfoKey(key)[0]
                for i in range(subkey_count):
                    try:
                        subname = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, subname) as subkey:
                            display_name = _reg_str(winreg, subkey, "DisplayName")
                            if not display_name or not re.search(
                                r"InoTouch|Inovance", display_name, re.IGNORECASE
                            ):
                                continue
                            display_ver = _reg_str(winreg, subkey, "DisplayVersion")
                            if not display_ver:
                                m = ITP_VERSION_PATTERN.search(display_name)
                                display_ver = m.group(1) if m else ""
                            install_loc = _reg_str(winreg, subkey, "InstallLocation")
                            if not install_loc:
                                install_loc = _dir_from_reg_command(
                                    _reg_str(winreg, subkey, "DisplayIcon")
                                ) or _dir_from_reg_command(
                                    _reg_str(winreg, subkey, "UninstallString")
                                )
                            dedupe_key = (display_name, display_ver)
                            if dedupe_key not in seen:
                                seen.add(dedupe_key)
                                found.append(
                                    {
                                        "display_name": display_name,
                                        "display_version": display_ver,
                                        "install_location": install_loc,
                                    }
                                )
                    except OSError:
                        continue
        except OSError:
            continue

    return found


def _dir_from_reg_command(raw: str) -> str:
    """Extract parent directory from a registry DisplayIcon or UninstallString value."""
    text = raw.strip()
    if not text:
        return ""
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            text = text[1:end]
    else:
        # Strip trailing icon index like ",0" or CLI args after ".exe"
        m = re.match(r"^(.*?\.(?:exe|dll|ico))(?:\s|,|$)", text, re.IGNORECASE)
        if m:
            text = m.group(1)
        elif "," in text:
            text = text.split(",", 1)[0]
    text = text.strip().strip('"')
    if not text:
        return ""
    try:
        from pathlib import Path

        parent = Path(text).parent
        return str(parent) if str(parent) not in ("", ".") else ""
    except Exception:
        return ""


def _reg_str(winreg_mod, key, value_name: str) -> str:
    try:
        val, _ = winreg_mod.QueryValueEx(key, value_name)
        return str(val).strip() if val is not None else ""
    except OSError:
        return ""


def get_process_integrity_rid(pid: int) -> int | None:
    """Return Windows TokenIntegrityLevel RID (e.g. 0x2000=Medium, 0x3000=High/Admin), or None."""
    if sys.platform != "win32" or pid <= 0:
        return None

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TokenIntegrityLevel = 25

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class TOKEN_MANDATORY_LABEL(ctypes.Structure):
        _fields_ = [("Label", SID_AND_ATTRIBUTES)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return None
    try:
        htok = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(htok)):
            return None
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(htok, TokenIntegrityLevel, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                return None
            buf = (ctypes.c_ubyte * needed.value)()
            if not advapi32.GetTokenInformation(
                htok, TokenIntegrityLevel, buf, needed, ctypes.byref(needed)
            ):
                return None
            tml = ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents
            if not tml.Label.Sid:
                return None
            cnt = advapi32.GetSidSubAuthorityCount(tml.Label.Sid)[0]
            if cnt == 0:
                return None
            rid = advapi32.GetSidSubAuthority(tml.Label.Sid, cnt - 1)[0]
            return int(rid)
        finally:
            kernel32.CloseHandle(htok)
    finally:
        kernel32.CloseHandle(hproc)


def detect_running_itp_processes() -> list[ProcessInfo]:
    """Enumerate running InoTouchPad processes via Win32 Toolhelp snapshot."""
    if sys.platform != "win32":
        return []

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []

    my_rid = get_process_integrity_rid(os.getpid())
    has_uiaccess = is_current_process_uiaccess()
    results: list[ProcessInfo] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return []
        while True:
            exe_name = entry.szExeFile
            if "inotouchpad" in exe_name.lower():
                pid = int(entry.th32ProcessID)
                can_query = False
                exe_path: str | None = None
                hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if hproc:
                    can_query = True
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(len(buf))
                        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                            exe_path = buf.value
                    finally:
                        kernel32.CloseHandle(hproc)
                proc_rid = get_process_integrity_rid(pid)
                if not has_uiaccess and my_rid is not None and proc_rid is not None and proc_rid > my_rid:
                    can_query = False
                results.append(
                    ProcessInfo(
                        pid=pid,
                        name=exe_name,
                        can_query=can_query,
                        exe_path=exe_path,
                        integrity_rid=proc_rid,
                    )
                )
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return results


def detect_environment(
    *,
    explicit_version: str | None = None,
    clipboard_payloads: dict[str, bytes] | None = None,
    read_live_clipboard: bool = True,
) -> EnvironmentReport:
    """Detect target ITP version and desktop automation readiness across all sources.

    Precedence:
      1. Explicit argument / `ITP_TARGET_VERSION` env var
      2. Live or supplied clipboard `<ClipBoard Version="...">` XML
      3. Windows Registry `Uninstall` DisplayVersion
    """
    env_override = explicit_version or os.environ.get(ENV_TARGET_VERSION) or None
    if env_override:
        env_override = env_override.strip() or None

    if clipboard_payloads is None and read_live_clipboard and sys.platform == "win32":
        try:
            clipboard_payloads = read_itp_formats()
        except OSError:
            clipboard_payloads = {}
    clipboard_payloads = clipboard_payloads or {}

    clip_project: str | None = None
    clip_uid: str | None = None
    clip_version: str | None = None

    if "InoTouchPad/Screen/projectName" in clipboard_payloads:
        try:
            clip_project = (
                clipboard_payloads["InoTouchPad/Screen/projectName"]
                .decode("utf-8", errors="replace")
                .strip("\x00")
            )
        except Exception:
            pass

    if "InoTouchPad/Screen/copy" in clipboard_payloads:
        meta = scan_clipboard_xml(clipboard_payloads["InoTouchPad/Screen/copy"])
        if meta is not None:
            clip_version = meta.version
            clip_uid = meta.uid
            if meta.project:
                clip_project = meta.project

    reg_versions = detect_registry_versions()
    processes = detect_running_itp_processes()
    is_admin = is_current_process_admin()
    has_uiaccess = is_current_process_uiaccess()

    detected_version: str | None = None
    version_source: str | None = None
    if env_override:
        detected_version = env_override
        version_source = "explicit"
    elif clip_version:
        detected_version = clip_version
        version_source = "clipboard_xml"
    elif reg_versions:
        for item in reg_versions:
            if item.get("display_version"):
                detected_version = item["display_version"]
                version_source = "registry"
                break

    uipi_ok: bool | None = None
    uipi_warning: str | None = None
    if processes:
        if has_uiaccess or all(p.can_query for p in processes):
            uipi_ok = True
        else:
            uipi_ok = False
            my_rid = get_process_integrity_rid(os.getpid())
            my_rid_str = f"0x{my_rid:04X}" if my_rid is not None else "unknown"
            proc_rids = ", ".join(
                f"PID {p.pid}=0x{p.integrity_rid:04X}"
                if p.integrity_rid is not None
                else f"PID {p.pid}=unknown"
                for p in processes
            )
            uipi_warning = (
                f"UIPI privilege mismatch: InoTouchPad ({proc_rids}) is running at higher "
                f"integrity (Admin/UAC) than this process ({my_rid_str}). Clipboard writeback "
                "works normally, but automated clicks & Ctrl+V require the UIAccess host "
                "(`install_uiaccess_bridge.bat` + MCP `--auto-start-bridge`)."
            )

    return EnvironmentReport(
        detected_version=detected_version,
        version_source=version_source,
        clipboard_project=clip_project,
        clipboard_uid=clip_uid,
        clipboard_version=clip_version,
        registry_versions=reg_versions,
        running_processes=processes,
        is_current_process_admin=is_admin,
        is_current_process_uiaccess=has_uiaccess,
        uipi_ok=uipi_ok,
        uipi_warning=uipi_warning,
    )
