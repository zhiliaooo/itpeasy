"""Native ``sqlite3.dll`` bridge for encrypted InoTouchPad ``.hmiproj`` files.

The vendor DLL is 32-bit, so the bridge executes through a cached 32-bit x86
.NET helper executable (``sqlite_bridge_x86_<hash>.exe``) with automatic
fallback to 32-bit Windows PowerShell (``SysWOW64/.../powershell.exe``) backed
by a cached C# DLL (``sqlite_bridge_lib_<hash>.dll``) and in-memory ``Add-Type``.
Python writes a UTF-8 request file, the 32-bit runner loads the vendor DLL via
P/Invoke, executes the requested statements or codec conversions, and writes a
UTF-8 response file.  stdout is never parsed.

Two transport modes are supported:
- Direct encrypted SQL execution (``query`` / ``_execute``): opens the file with
  ``sqlite3_key`` and runs SQL statements in place without writing plaintext.
- Temporary plaintext working-copy bridge (``open_working_db`` /
  ``decrypt_to_plain`` / ``encrypt_from_plain``): decrypts a staged temporary
  copy via ``sqlite3_key`` + ``PRAGMA integrity_check`` + ``sqlite3_rekey(NULL)``,
  yields a native Python ``sqlite3.Connection`` for fast multi-table BLOB
  read/write, then re-encrypts, verifies header + integrity, and atomically
  replaces the target output copy.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Iterator, Sequence

from itpeasy.config import get_config_value, resolve_setting
from itpeasy.paths import get_config_path

from .bridge_cache import _POWERSHELL_SCRIPT, run_native_bridge
from .header import HmiprojHeaderError, is_encrypted, read_file_header
from .models import HmiprojInfo, WriteProbeResult

ENV_VENDOR_DIR = "ITP_VENDOR_DIR"
ENV_PROTECTED_DIRS = "ITP_PROTECTED_DIRS"

# Internal baseline `.hmiproj` codec key for InoTouchPad V1R7C03SPC2.
DEFAULT_SQLITE_KEY = (
    "a577e6cd-959a-427b-a7f1-c8da0ef1eadd-cf53d8d4-13e4-48b4-9c00-e84faa00e9a3-"
    "a4846913-5a04-440d-a234-c140da6a327b-54659ae3-f6474faa"
)

#: Optional static protected write roots (kept empty in source; merged at runtime
#: with discovered vendor install directories, ``ITP_PROTECTED_DIRS``, and
#: ``config.json["protected_dirs"]``).  Tests may monkeypatch this tuple.
PROTECTED_WRITE_DIRS: tuple[Path, ...] = ()

SQLITE_OPEN_READONLY = 1
SQLITE_OPEN_READWRITE = 2

_PROBE_TABLE = "__itpeasy_probe"
_PROBE_VALUE = "itpeasy-probe"


class HmiprojCodecError(RuntimeError):
    """Raised when the native bridge cannot locate or talk to the vendor DLL."""


class HmiprojKeyMissingError(HmiprojCodecError):
    """Raised when no ``.hmiproj`` SQLite key is configured via env or local config."""


class HmiprojSafetyError(HmiprojCodecError):
    """Raised when a write target violates the read-only safety guard."""


_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = -1


def _win32_file_is_locked(path: Path) -> bool:
    """Probe exclusive read/write access via ``CreateFileW`` (``dwShareMode=0``)."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file_w = kernel32.CreateFileW
    create_file_w.argtypes = (
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    )
    create_file_w.restype = ctypes.c_void_p
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = ctypes.c_int

    handle = create_file_w(
        str(path),
        _GENERIC_READ | _GENERIC_WRITE,
        0,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle is None or handle == ctypes.c_void_p(_INVALID_HANDLE_VALUE).value:
        return ctypes.get_last_error() in (
            _ERROR_SHARING_VIOLATION,
            _ERROR_LOCK_VIOLATION,
        )
    close_handle(handle)
    return False


def ensure_not_locked(path: Path) -> None:
    """Refuse to touch a project file that another process holds open.

    ITP keeps the ``.hmiproj`` exclusively open while editing; replacing it on
    disk either fails or is silently undone by ITP's next save.  The probe only
    treats ``ERROR_SHARING_VIOLATION`` / ``ERROR_LOCK_VIOLATION`` as locked, so
    missing or read-only files and non-Windows hosts are unaffected.
    """
    if sys.platform != "win32":
        return
    target = Path(path)
    if not target.exists():
        return
    if _win32_file_is_locked(target):
        raise HmiprojCodecError(
            f"工程当前被其它进程占用（通常是 InoTouchPad 正在打开）：{target}；"
            "请先关闭 ITP 后重试。"
        )


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def discover_vendor_dirs() -> list[Path]:
    """Return candidate InoTouchPad install directories in priority order."""
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(raw: str | Path | None) -> None:
        if not raw:
            return
        text = str(raw).strip()
        if not text:
            return
        norm = os.path.normcase(os.path.normpath(text))
        if norm not in seen:
            seen.add(norm)
            candidates.append(Path(text))

    _add(os.environ.get(ENV_VENDOR_DIR))
    cfg_vendor = get_config_value("vendor_dir")
    if isinstance(cfg_vendor, str):
        _add(cfg_vendor)

    if os.name == "nt":
        try:
            from itpeasy.version.detector import detect_registry_versions

            for entry in detect_registry_versions():
                _add(entry.get("install_location"))
        except Exception:
            pass

        for env_root in ("ProgramFiles(x86)", "ProgramFiles"):
            root = (os.environ.get(env_root) or "").strip()
            if root:
                _add(Path(root) / "InoTouchPad")
                _add(Path(root) / "Inovance" / "InoTouchPad")

    return candidates


def discover_default_base_project(vendor_dir: Path | None = None) -> Path | None:
    """Locate a read-only official sample ``.hmiproj`` under the installed ITP ``examples/`` dir.

    Used as a zero-config donor ``base_project`` when building a brand-new project
    offline via ``rebuild_hmiproj_spec`` without shipping proprietary binaries in
    the package.  The returned file is never modified in place (it lives inside the
    protected vendor directory and is only copied into the user's output folder).
    """
    roots: list[Path] = []
    if vendor_dir is not None:
        roots.append(Path(vendor_dir))
    else:
        roots.extend(discover_vendor_dirs())

    preferred_rel = (
        Path("examples") / "button" / "button.hmiproj",
        Path("examples") / "demo" / "demo.hmiproj",
    )
    for root in roots:
        if not root.is_dir():
            continue
        for rel in preferred_rel:
            candidate = root / rel
            if candidate.is_file():
                return candidate
        examples_dir = root / "examples"
        if examples_dir.is_dir():
            found = sorted(examples_dir.rglob("*.hmiproj"))
            if found:
                return found[0]
    return None


def get_effective_protected_dirs(
    base: tuple[Path, ...] | None = None,
) -> tuple[Path, ...]:
    """Merge static protected dirs with env/config overrides and installed vendor dirs."""
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(raw: str | Path | None) -> None:
        if not raw:
            return
        text = str(raw).strip()
        if not text:
            return
        norm = os.path.normcase(os.path.normpath(text))
        if norm not in seen:
            seen.add(norm)
            roots.append(Path(text))

    for root in PROTECTED_WRITE_DIRS if base is None else base:
        _add(root)

    env_protected = (os.environ.get(ENV_PROTECTED_DIRS) or "").strip()
    if env_protected:
        for item in env_protected.split(os.pathsep):
            _add(item)

    cfg_protected = get_config_value("protected_dirs")
    if isinstance(cfg_protected, list):
        for item in cfg_protected:
            if isinstance(item, str):
                _add(item)

    for vendor_dir in discover_vendor_dirs():
        if (vendor_dir / "sqlite3.dll").is_file():
            _add(vendor_dir)

    return tuple(roots)


def ensure_write_target_allowed(
    *,
    src: Path,
    out: Path,
    force: bool = False,
    protected_dirs: tuple[Path, ...] | None = None,
) -> None:
    """Validate an ``out`` path for write operations without touching the disk.

    Reads are allowed anywhere; only writes are constrained.  The source file is
    never a legal target, protected/vendor directories are refused outright, and
    an existing output needs ``force=True``.
    """

    src_path = Path(src)
    out_path = Path(out)
    if out_path.resolve() == src_path.resolve():
        raise HmiprojSafetyError(f"refusing to write over the source file: {src_path}")
    effective_protected = (
        get_effective_protected_dirs()
        if protected_dirs is None
        else tuple(protected_dirs)
    )
    for root in effective_protected:
        if _is_within(out_path, root):
            raise HmiprojSafetyError(f"refusing to write inside protected directory: {root}")
    if out_path.exists() and not force:
        raise HmiprojSafetyError(f"output already exists (use --force to overwrite): {out_path}")


class NativeSqliteCodec:
    """Runs SQL against an ``.hmiproj`` through the vendor 32-bit ``sqlite3.dll``."""

    def __init__(
        self,
        *,
        vendor_dir: Path | None = None,
        key: str | None = None,
        powershell_path: Path | None = None,
        timeout_s: float = 120.0,
        cache_dir: Path | None = None,
        prefer_exe: bool | None = None,
        use_worker: bool | None = None,
    ) -> None:
        self.vendor_dir = _resolve_vendor_dir(vendor_dir)
        self.key = _resolve_key(key)
        self._explicit_powershell = powershell_path is not None
        self.powershell_path = _resolve_powershell(powershell_path)
        self.timeout_s = float(timeout_s)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.prefer_exe = (
            (not self._explicit_powershell) if prefer_exe is None else bool(prefer_exe)
        )
        self.use_worker = use_worker

    # -- low-level transport -------------------------------------------------

    def _run_bridge_request(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            return run_native_bridge(
                request=request,
                powershell_path=self.powershell_path,
                timeout_s=self.timeout_s,
                cache_dir=getattr(self, "cache_dir", None),
                prefer_exe=getattr(self, "prefer_exe", True),
                use_worker=getattr(self, "use_worker", None),
            )
        except subprocess.TimeoutExpired as exc:
            raise HmiprojCodecError(
                f"native sqlite bridge timed out after {self.timeout_s:.0f}s"
            ) from exc
        except (RuntimeError, ValueError) as exc:
            raise HmiprojCodecError(str(exc)) from exc

    def _execute(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict[str, Any]:
        request = {
            "operation": "exec",
            "vendor_dir": str(self.vendor_dir),
            "key": self.key,
            "db_path": str(Path(db_path)),
            "read_only": bool(read_only),
            "open_flags": SQLITE_OPEN_READONLY if read_only else SQLITE_OPEN_READWRITE,
            "continue_on_error": bool(continue_on_error),
            "statements": list(statements),
        }
        return self._run_bridge_request(request)

    def _convert(self, *, db_path: Path, operation: str) -> None:
        request = {
            "operation": operation,
            "vendor_dir": str(self.vendor_dir),
            "key": self.key,
            "db_path": str(Path(db_path)),
        }
        response = self._run_bridge_request(request)
        if not response.get("ok"):
            raise HmiprojCodecError(
                str(response.get("error") or f"native sqlite bridge {operation} failed")
            )

    def _checked(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict[str, Any]:
        response = self._execute(
            db_path=db_path,
            read_only=read_only,
            statements=statements,
            continue_on_error=continue_on_error,
        )
        if not response.get("ok"):
            raise HmiprojCodecError(str(response.get("error") or "native sqlite bridge failed"))
        return response

    @staticmethod
    def _rows(response: dict[str, Any], index: int) -> list[list[str | None]]:
        results = response.get("results") or []
        if index >= len(results):
            return []
        return [list(row) for row in (results[index].get("rows") or [])]

    # -- plaintext working-copy fast lane (M0) -------------------------------

    def verify_encrypted(self, path: Path) -> bool:
        """Verify an encrypted ``.hmiproj`` opens cleanly with key and passes integrity_check."""
        db_path = Path(path)
        if not db_path.is_file():
            raise HmiprojCodecError(f"project file not found: {db_path}")
        self._convert(db_path=db_path, operation="verify")
        return True

    def decrypt_to_plain(
        self,
        src: Path,
        plain_out: Path,
        *,
        force: bool = False,
    ) -> Path:
        """Decrypt an encrypted ``.hmiproj`` copy into a standard SQLite 3 file.

        ``src`` is never modified.  Decryption happens on a staged temporary
        copy and is atomically moved into ``plain_out`` only after passing
        ``PRAGMA integrity_check`` and header verification.
        """
        src_path = Path(src)
        out_path = Path(plain_out)
        if not src_path.is_file():
            raise HmiprojCodecError(f"source project not found: {src_path}")
        ensure_not_locked(src_path)
        ensure_write_target_allowed(src=src_path, out=out_path, force=force)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix=".itpeasy-dec-", dir=str(out_path.parent)) as tmp:
            staged = Path(tmp) / "work.db"
            shutil.copy2(src_path, staged)
            if is_encrypted(staged.read_bytes()[:16]):
                self._convert(db_path=staged, operation="decrypt")
            header = staged.read_bytes()[:16]
            if header != b"SQLite format 3\x00":
                raise HmiprojCodecError(
                    f"decrypted file does not have SQLite 3 plaintext header: {header.hex()}"
                )
            os.replace(staged, out_path)
        return out_path

    def encrypt_from_plain(
        self,
        plain_src: Path,
        encrypted_out: Path,
        *,
        force: bool = False,
        source_guard: Path | None = None,
    ) -> Path:
        """Encrypt a plaintext SQLite 3 file into a verified ``.hmiproj``.

        Re-encryption runs in a staged sibling directory, checks the encrypted
        magic header and ``PRAGMA integrity_check`` under ``sqlite3_key``, and
        atomically replaces ``encrypted_out`` only on full verification.
        """
        plain_path = Path(plain_src)
        out_path = Path(encrypted_out)
        if not plain_path.is_file():
            raise HmiprojCodecError(f"plaintext database not found: {plain_path}")
        ensure_not_locked(plain_path)
        ensure_write_target_allowed(
            src=Path(source_guard) if source_guard is not None else plain_path,
            out=out_path,
            force=force,
        )
        if out_path.exists():
            ensure_not_locked(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix=".itpeasy-enc-", dir=str(out_path.parent)) as tmp:
            staged = Path(tmp) / "work.hmiproj"
            shutil.copy2(plain_path, staged)
            self._convert(db_path=staged, operation="encrypt")
            header = staged.read_bytes()[:24]
            if not is_encrypted(header[:16]) or header[:8] != bytes.fromhex("1fbe32e5f7a4a9d0"):
                raise HmiprojCodecError(
                    f"re-encrypted file has unexpected header: {header.hex()}"
                )
            os.replace(staged, out_path)
        return out_path

    @contextmanager
    def open_working_db(
        self,
        src: Path,
        *,
        out: Path | None = None,
        force: bool = False,
        write: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        """Yield a native Python ``sqlite3.Connection`` over a temporary decrypted copy.

        * When ``write=False`` (default): the temporary plaintext copy is
          discarded cleanly on exit; ``src`` is untouched.
        * When ``write=True``: ``out`` must be provided and validated up front
          via :func:`ensure_write_target_allowed`.  On normal exit the
          connection is committed, closed, re-encrypted with integrity & header
          checks, and atomically delivered to ``out``.  Any exception leaves
          ``out`` completely untouched.
        """
        src_path = Path(src)
        if not src_path.is_file():
            raise HmiprojCodecError(f"source project not found: {src_path}")
        ensure_not_locked(src_path)
        out_path: Path | None = None
        if write:
            if out is None:
                raise HmiprojCodecError("open_working_db(write=True) requires an explicit out path")
            out_path = Path(out)
            ensure_write_target_allowed(src=src_path, out=out_path, force=force)
            if out_path.exists():
                ensure_not_locked(out_path)

        with tempfile.TemporaryDirectory(prefix="itpeasy_workdb_") as tmp:
            plain_work = Path(tmp) / "work.db"
            self.decrypt_to_plain(src_path, plain_work, force=True)
            con = sqlite3.connect(str(plain_work))
            try:
                yield con
                if write:
                    con.commit()
            except BaseException:
                con.close()
                raise
            else:
                con.close()
                if write and out_path is not None:
                    self.encrypt_from_plain(
                        plain_work,
                        out_path,
                        force=force,
                        source_guard=src_path,
                    )

    # -- public API ----------------------------------------------------------

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        """Run one read-only statement and return its rows (SQL NULL becomes ``None``)."""

        response = self._checked(
            db_path=Path(path),
            read_only=True,
            statements=[sql],
            continue_on_error=False,
        )
        return self._rows(response, 0)

    def query_many(
        self, path: Path, statements: Sequence[str]
    ) -> list[list[list[str | None]]]:
        """Run multiple read-only statements in one native-bridge request.

        Results are returned in statement order.  A failing statement aborts the
        request and raises :class:`HmiprojCodecError`, exactly like
        :meth:`query`; batching therefore does not weaken error reporting.
        """

        sql = [str(statement) for statement in statements]
        if not sql:
            return []
        response = self._checked(
            db_path=Path(path),
            read_only=True,
            statements=sql,
            continue_on_error=False,
        )
        return [self._rows(response, index) for index in range(len(sql))]

    def read_info(self, path: Path) -> HmiprojInfo:
        """Read the project summary without modifying the file."""

        db_path = Path(path)
        try:
            header = read_file_header(db_path)
        except HmiprojHeaderError as exc:
            raise HmiprojCodecError(f"not an hmiproj file (short header): {db_path}") from exc

        statements = [
            "SELECT sqlite_version()",
            "PRAGMA page_size",
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'",
            'SELECT COUNT(*) FROM "Screen"',
            'SELECT "Name" FROM "Screen" ORDER BY "Name"',
            'SELECT COUNT(*) FROM "Font"',
            'SELECT COUNT(*) FROM "qss"',
            "PRAGMA integrity_check",
        ]
        response = self._checked(
            db_path=db_path,
            read_only=True,
            statements=statements,
            continue_on_error=True,
        )

        def first_value(index: int, default: str = "") -> str:
            rows = self._rows(response, index)
            value = rows[0][0] if rows and rows[0] else default
            return default if value is None else value

        def count(index: int) -> int:
            value = first_value(index)
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0

        page_size = header.page_size or count(1)
        file_size = db_path.stat().st_size
        page_count = file_size // page_size if page_size > 0 else 0
        screen_names = tuple(
            row[0] for row in self._rows(response, 4) if row and row[0]
        )
        integrity_value = first_value(7).strip().lower()

        return HmiprojInfo(
            file_size=file_size,
            header_hex=header.raw_hex,
            encrypted=header.encrypted,
            sqlite_version=first_value(0),
            page_size=page_size,
            page_count=page_count,
            table_count=count(2),
            screen_count=count(3),
            screen_names=screen_names,
            font_count=count(5),
            qss_count=count(6),
            integrity_ok=integrity_value == "ok",
        )

    def write_probe(self, src: Path, out: Path, *, force: bool = False) -> WriteProbeResult:
        """Copy ``src`` to ``out`` and prove CREATE/INSERT/SELECT/DROP works.

        ``src`` is only read; every modification happens on ``out``.
        """

        src_path = Path(src)
        out_path = Path(out)
        ensure_write_target_allowed(src=src_path, out=out_path, force=force)

        original_sha256 = _sha256_file(src_path)
        header = read_file_header(src_path)
        shutil.copy2(src_path, out_path)

        statements = [
            f'CREATE TABLE IF NOT EXISTS "{_PROBE_TABLE}" (id INTEGER PRIMARY KEY, value TEXT)',
            f'INSERT INTO "{_PROBE_TABLE}"(value) VALUES (\'{_PROBE_VALUE}\')',
            f'SELECT value FROM "{_PROBE_TABLE}" ORDER BY id DESC LIMIT 1',
            f'DROP TABLE "{_PROBE_TABLE}"',
            "PRAGMA integrity_check",
        ]
        notes: list[str] = []
        statement_errors: list[str] = []
        integrity_ok = False
        probe_value_ok = False

        try:
            response = self._execute(
                db_path=out_path,
                read_only=False,
                statements=statements,
                continue_on_error=True,
            )
        except HmiprojCodecError as exc:
            response = {"ok": False, "error": str(exc), "results": []}

        if not response.get("ok"):
            notes.append(str(response.get("error") or "native sqlite bridge failed"))
        else:
            results = response.get("results") or []
            for index, result in enumerate(results):
                error = result.get("error")
                if error:
                    statement_errors.append(f"statement {index}: {error}")
            if len(results) > 2:
                rows = results[2].get("rows") or []
                probe_value_ok = bool(rows) and bool(rows[0]) and rows[0][0] == _PROBE_VALUE
            if not probe_value_ok:
                notes.append("probe value was not read back from the copy")
            if len(results) > 4:
                rows = results[4].get("rows") or []
                integrity_ok = bool(rows) and bool(rows[0]) and str(rows[0][0]).lower() == "ok"
            notes.extend(statement_errors)

        out_bytes = out_path.read_bytes()
        still_encrypted = is_encrypted(out_bytes[:16])
        page_size = header.page_size if header.page_size > 0 else 4096
        differing_pages, max_page = _diff_pages(src_path, out_path, page_size)
        output_sha256 = _sha256_file(out_path)
        notes.append("vendor sqlite3_rekey(db, NULL, 0) is a no-op on this build; output stays encrypted")

        success = (
            bool(response.get("ok"))
            and probe_value_ok
            and integrity_ok
            and still_encrypted
            and not statement_errors
        )
        return WriteProbeResult(
            success=success,
            out_path=out_path,
            out_size=len(out_bytes),
            still_encrypted=still_encrypted,
            integrity_ok=integrity_ok,
            original_sha256=original_sha256,
            output_sha256=output_sha256,
            differing_pages=differing_pages,
            max_page=max_page,
            notes=tuple(notes),
        )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _diff_pages(src: Path, out: Path, page_size: int) -> tuple[tuple[int, ...], int]:
    src_bytes = Path(src).read_bytes()
    out_bytes = Path(out).read_bytes()
    max_page = (max(len(src_bytes), len(out_bytes)) - 1) // page_size if page_size > 0 else 0
    limit = min(len(src_bytes), len(out_bytes))
    differing: list[int] = []
    for index in range(0, limit // page_size):
        start = index * page_size
        if src_bytes[start : start + page_size] != out_bytes[start : start + page_size]:
            differing.append(index)
    return tuple(differing), max_page


def _resolve_vendor_dir(explicit: Path | None) -> Path:
    if explicit is not None:
        candidate = Path(explicit)
        if not (candidate / "sqlite3.dll").is_file():
            raise HmiprojCodecError(f"sqlite3.dll not found in vendor dir: {candidate}")
        return candidate
    candidates = discover_vendor_dirs()
    for candidate in candidates:
        if (candidate / "sqlite3.dll").is_file():
            return candidate
    searched = ", ".join(str(item) for item in candidates) or "<none>"
    raise HmiprojCodecError(
        f"vendor sqlite3.dll not found (searched: {searched}). "
        f"Install InoTouchPad or set {ENV_VENDOR_DIR} / 'vendor_dir' in {get_config_path()}."
    )


def has_sqlite_key(explicit: str | None = None) -> bool:
    """Return True when an ``.hmiproj`` codec key is available."""
    return bool((explicit or "").strip() or DEFAULT_SQLITE_KEY)


def _resolve_key(explicit: str | None) -> str:
    resolved = (explicit or "").strip() or DEFAULT_SQLITE_KEY
    if resolved:
        return resolved
    raise HmiprojKeyMissingError("No .hmiproj codec key available.")


def _resolve_powershell(explicit: Path | None) -> Path:
    if os.name != "nt":
        raise HmiprojCodecError("the native sqlite3.dll bridge requires Windows")
    if explicit is not None:
        candidate = Path(explicit)
        if not candidate.is_file():
            raise HmiprojCodecError(f"powershell not found: {candidate}")
        return candidate
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidate = system_root / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not candidate.is_file():
        raise HmiprojCodecError(
            "32-bit Windows PowerShell not found (expected at "
            f"{candidate}); install the SysWOW64 Windows PowerShell component"
        )
    return candidate