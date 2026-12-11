"""Win32 InoTouchPad executable discovery and interactive-desktop launcher."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from collections.abc import Mapping
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import struct
import subprocess
import sys
from typing import Any

from itpeasy.version.detector import detect_registry_versions

SW_SHOWNORMAL = 1

UIPI_ERROR_CODE = "UIPI_PRIVILEGE_MISMATCH"
RUNTIME_DB_LOCKED = "RUNTIME_DB_LOCKED"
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
    # 资源打包完整性：runtime.bin 的名字表必须覆盖 obj/images/ 下已生成的
    # .qm/.css。ITP 在 runtime.db 被占用时会静默跳过打包，只留下 .sr 条目。
    resource_pack_ok: bool = False
    runtime_bin_entries: int = 0
    resource_missing: tuple[str, ...] = ()
    runtime_bin_parse_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RuntimeDbLockStatus:
    """``runtime.db`` 文件锁探测结果（编译/模拟前置门禁）。"""

    locked: bool
    paths: tuple[str, ...] = ()
    error_code: str | None = None
    error: str | None = None


@dataclass(slots=True)
class _RuntimeBinInspection:
    parsed: bool
    entries: tuple[str, ...] = ()
    parse_error: str | None = None


# runtime.bin 是厂商 qres 容器；5 个样本实测魔数为 ``qres``，故障记录也出现过
# ``gres`` 的说法，因此两种魔数都接受，但仍按同一布局解析。
_QRES_MAGICS = (b"qres", b"gres")
_QRES_VERSION = 1
# 资源类条目后缀：翻译（.qm）与样式表（.css）是「文字丢失」的直接证据。
_RUNTIME_RESOURCE_SUFFIXES = (".qm", ".css")
_MAX_NAME_TABLE_BYTES = 8 * 1024 * 1024


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _inspect_runtime_bin(path: Path) -> _RuntimeBinInspection:
    """最小只读解析 ``runtime.bin``，只读名字表，不碰块流与目录索引。

    格式依据 ``docs/re/phase-10d-runtime-resources.md`` §2：
    ``[24 字节大端头][root 数据区][[u32 长度][blob] 块流][名字表][14 字节尾索引]``。
    名字表项为 ``[u16 UTF-16 码元数][u32 哈希][UTF-16BE 名字]``。这里只验证
    头偏移与名字表边界；任何解析失败都返回 ``parsed=False``，由上层按
    「资源未确认打包」保守处理，绝不猜测为完整。
    """
    try:
        size = path.stat().st_size
        if size < 24:
            return _RuntimeBinInspection(False, (), "runtime.bin 不足 24 字节，缺少容器头")
        with path.open("rb") as fh:
            magic, version, tail_off, _key_len, name_off, rel = struct.unpack(
                ">4sIIIII", fh.read(24)
            )
            if magic not in _QRES_MAGICS:
                return _RuntimeBinInspection(False, (), f"容器魔数不是 qres/gres：{magic!r}")
            if version != _QRES_VERSION:
                return _RuntimeBinInspection(False, (), f"未验证的容器版本 {version}")
            data_start = 24 + rel
            if not (24 <= name_off <= tail_off <= size) or data_start > name_off:
                return _RuntimeBinInspection(False, (), "名字表/尾索引偏移越界")
            table_len = tail_off - name_off
            if table_len == 0:
                return _RuntimeBinInspection(True, (), None)
            if table_len > _MAX_NAME_TABLE_BYTES:
                return _RuntimeBinInspection(False, (), "名字表异常过大")
            fh.seek(name_off)
            table = fh.read(table_len)
            if len(table) != table_len:
                return _RuntimeBinInspection(False, (), "名字表读取不完整（文件可能正被写入）")
    except OSError as exc:
        return _RuntimeBinInspection(False, (), f"读取 runtime.bin 失败：{exc}")

    names: list[str] = []
    pos = 0
    while pos < len(table):
        if pos + 6 > len(table):
            return _RuntimeBinInspection(False, tuple(names), "名字表项头被截断")
        units, _hash = struct.unpack(">HI", table[pos : pos + 6])
        pos += 6
        end = pos + units * 2
        if units == 0 or end > len(table):
            return _RuntimeBinInspection(False, tuple(names), "名字表项长度越界")
        names.append(table[pos:end].decode("utf-16-be", errors="replace"))
        pos = end
    return _RuntimeBinInspection(True, tuple(names), None)


def _expected_resource_names(obj_dir: Path) -> tuple[str, ...]:
    """收集 ``obj/images/`` 下厂商已生成、理应打进 runtime.bin 的资源文件。"""
    images = obj_dir / "images"
    if not images.is_dir():
        return ()
    try:
        names = {
            item.name
            for item in images.iterdir()
            if item.is_file()
            and item.suffix.lower() in _RUNTIME_RESOURCE_SUFFIXES
            and _nonempty_file(item)
        }
    except OSError:
        return ()
    return tuple(sorted(names))


PROJECT_RESOURCE_DIRS = ("fonts", "images", "plugins")


def inspect_project_resources(project_dir: Path) -> tuple[str, ...]:
    """Return the compile-relevant project resources missing from ``project_dir``.

    InoTouchPad can compile projects that reference no external assets even
    when these entries are absent (verified against vendor examples), so the
    tuple is diagnostic: :func:`is_bare_project_output` decides whether the
    whole directory is a patch output that cannot be compiled.
    """

    root = Path(project_dir).expanduser()
    missing: list[str] = []
    for name in PROJECT_RESOURCE_DIRS:
        if not (root / name).is_dir():
            missing.append(name)
    try:
        has_logo = any(
            path.is_file()
            for pattern in ("logo.*", "default_logo.*")
            for path in root.glob(pattern)
        )
    except OSError:
        has_logo = False
    if not has_logo:
        missing.append("logo.*")
    return tuple(missing)


def is_bare_project_output(project_dir: Path) -> bool:
    """Return ``True`` when the directory holds only ``.hmiproj`` copies.

    ``patch(copy_project_dir=false)`` publishes exactly one encrypted file and
    no sibling resources.  Such a directory cannot produce the runtime bundle;
    the verify precheck rejects it before ITP starts.  Any other top-level file
    or directory (``projectInfo.xml``, ``images/``, ``default_logo.png``,
    ``runtime.ini`` …) means the caller supplied a real project layout, so the
    compile is attempted and the ``partial-output`` fast-fail covers failures.
    """

    root = Path(project_dir).expanduser()
    try:
        entries = list(root.iterdir())
    except OSError:
        return False
    for entry in entries:
        name = entry.name.casefold()
        if entry.is_dir():
            return False
        if name.endswith(".hmiproj") or ".hmiproj." in name:
            continue
        if name.startswith("."):
            continue
        return False
    return True


def inspect_compile_artifacts(project_dir: Path) -> CompileArtifactsStatus:
    """Check the vendor compiler output required to run ``HMISimulator.exe``.

    Empty (0-byte) files are treated as missing so a half-written compile can
    never be reported as complete.  Stages mirror the vendor pipeline:
    ``no-output`` -> ``partial-output`` -> ``compiled-objects-only`` ->
    ``resource-pack-incomplete`` -> ``runtime-bundle``.

    资源完整性按结构判定：``obj/images/`` 下每个非空 ``.qm``/``.css`` 都必须
    出现在 ``runtime.bin`` 名字表中，而不比较任何项目专属大小或条目数。
    ``runtime.db`` 被占用时 ITP 会静默跳过资源打包（``runtime.bin`` 只剩
    ``.sr``），此时即使五个结构文件都存在也判为不完整。
    """

    root = Path(project_dir).expanduser()

    obj = root / "obj"
    obj_dir = obj.is_dir()
    try:
        sr_count = sum(1 for path in obj.glob("*.sr") if _nonempty_file(path)) if obj_dir else 0
    except OSError:
        sr_count = 0

    obj_runtime_db = _nonempty_file(obj / "runtime.db")
    runtime_ini = _nonempty_file(root / "runtime.ini")
    runtime_db = _nonempty_file(root / "runtime.db")
    runtime_bin = _nonempty_file(root / "runtime.bin")

    expected_resources = _expected_resource_names(obj)
    if runtime_bin:
        bin_inspection = _inspect_runtime_bin(root / "runtime.bin")
    else:
        bin_inspection = _RuntimeBinInspection(False, (), "runtime.bin 缺失或为空")
    packed_names = {name.casefold() for name in bin_inspection.entries}
    resource_missing = tuple(
        name for name in expected_resources if name.casefold() not in packed_names
    )
    # 容器不可解析时无法确认资源是否进包，一律按缺失处理（保守）。
    resource_pack_ok = bin_inspection.parsed and not resource_missing

    compile_objects = bool(sr_count and obj_runtime_db)
    runtime_bundle = runtime_ini and runtime_db and runtime_bin
    complete = compile_objects and runtime_bundle and resource_pack_ok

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

    if compile_objects and runtime_bundle:
        stage = "runtime-bundle" if resource_pack_ok else "resource-pack-incomplete"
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
        resource_pack_ok=resource_pack_ok,
        runtime_bin_entries=len(bin_inspection.entries),
        resource_missing=resource_missing,
        runtime_bin_parse_error=bin_inspection.parse_error,
    )


def check_runtime_db_locks(project_dir: Path) -> RuntimeDbLockStatus:
    """在编译/模拟前探测 ``runtime.db`` 与 ``obj/runtime.db`` 是否被独占。

    ITP 的资源打包步骤写不进被占用的 ``runtime.db`` 时会静默失败，产出的
    ``runtime.bin`` 缺少 ``.qm``/``.css``，模拟器里非起始页文字全部为空。
    这里复用文件后端的 :func:`~itpeasy.backend.file.codec.ensure_not_locked`
    （``CreateFileW`` 共享冲突探测），一旦占用就返回明确错误码，禁止静默继续。
    """
    root = Path(project_dir).expanduser()
    targets = (root / "runtime.db", root / "obj" / "runtime.db")
    try:
        from itpeasy.backend.file.codec import HmiprojCodecError, ensure_not_locked
    except Exception:  # 文件后端不可用时不阻断桌面路径
        return RuntimeDbLockStatus(locked=False)

    locked_paths: list[str] = []
    for target in targets:
        try:
            ensure_not_locked(target)
        except HmiprojCodecError:
            locked_paths.append(str(target))

    if not locked_paths:
        return RuntimeDbLockStatus(locked=False)

    paths = tuple(locked_paths)
    error = (
        "runtime.db 被其它进程独占，InoTouchPad 编译会静默跳过资源打包"
        "（.qm/.css 不进入 runtime.bin），模拟器将丢失非起始页文字；"
        "请用 Restart Manager / Process Explorer 定位并关闭占用进程后重试。"
        f"被占用文件：{', '.join(paths)}"
    )
    return RuntimeDbLockStatus(
        locked=True,
        paths=paths,
        error_code=RUNTIME_DB_LOCKED,
        error=error,
    )


__all__ = [
    "CompileArtifactsStatus",
    "RUNTIME_DB_LOCKED",
    "RuntimeDbLockStatus",
    "PROJECT_RESOURCE_DIRS",
    "UIPI_ERROR_CODE",
    "UIPI_PRIVILEGE_MISMATCH_MESSAGE",
    "check_runtime_db_locks",
    "find_itp_executable",
    "find_simulator_executable",
    "inspect_compile_artifacts",
    "inspect_project_resources",
    "is_bare_project_output",
    "launch_itp_non_elevated",
    "launch_itp_process",
    "uipi_recovery_guidance",
]
