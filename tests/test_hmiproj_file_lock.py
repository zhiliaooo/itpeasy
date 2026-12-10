"""Tests for pre-write ``.hmiproj`` file-occupancy detection."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from itpeasy.backend.file import codec as codec_module
from itpeasy.backend.file.codec import HmiprojCodecError, NativeSqliteCodec, ensure_not_locked

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80


class _FakePlainCodec(NativeSqliteCodec):
    """Offline double that simulates decrypt/encrypt header toggling without PowerShell."""

    FAKE_MAGIC = bytes.fromhex("1fbe32e5f7a4a9d000000000000000001000010100402020")

    def __init__(self, work_root: Path) -> None:
        self.vendor_dir = work_root
        self.key = "fake-key"
        self.powershell_path = work_root / "ps.exe"
        self.timeout_s = 10.0
        self.ops: list[str] = []

    def _convert(self, *, db_path: Path, operation: str) -> None:
        self.ops.append(operation)
        raw = bytearray(db_path.read_bytes())
        if operation == "decrypt":
            raw[:16] = b"SQLite format 3\x00"
        elif operation == "encrypt":
            raw[:16] = self.FAKE_MAGIC[:16]
        elif operation == "verify":
            if raw[:8] != self.FAKE_MAGIC[:8]:
                raise HmiprojCodecError("bad encrypted header")
        db_path.write_bytes(bytes(raw))


def _make_plain_db(path: Path) -> None:
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("INSERT INTO demo VALUES (1, 'init')")
        con.commit()
    finally:
        con.close()


class _ExclusiveLock:
    """Hold a Windows file handle with ``dwShareMode=0`` for the test scope."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._kernel32 = None
        self._handle = None

    def __enter__(self) -> "_ExclusiveLock":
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
        handle = create_file_w(
            str(self._path),
            _GENERIC_READ | _GENERIC_WRITE,
            0,
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        invalid = ctypes.c_void_p(-1).value
        if handle is None or handle == invalid:
            raise OSError(ctypes.get_last_error(), f"CreateFileW failed: {self._path}")
        self._kernel32 = kernel32
        self._handle = handle
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._kernel32 is not None and self._handle is not None:
            close_handle = self._kernel32.CloseHandle
            close_handle.argtypes = (ctypes.c_void_p,)
            close_handle.restype = ctypes.c_int
            close_handle(self._handle)
        self._kernel32 = None
        self._handle = None


def _assert_lock_message(test: unittest.TestCase, message: str, path: Path) -> None:
    test.assertIn(str(path), message)
    test.assertIn("请先关闭 ITP", message)
    test.assertIn("InoTouchPad", message)


@unittest.skipUnless(sys.platform == "win32", "Windows sharing semantics required")
class TestFileLockWindows(unittest.TestCase):
    def test_locked_source_rejected_then_allowed_after_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            root = Path(tmp)
            codec = _FakePlainCodec(root)
            src = root / "locked.hmiproj"
            plain_out = root / "plain.db"
            _make_plain_db(src)

            with _ExclusiveLock(src):
                with self.assertRaises(HmiprojCodecError) as ctx:
                    codec.decrypt_to_plain(src, plain_out)
                _assert_lock_message(self, str(ctx.exception), src)

                with self.assertRaises(HmiprojCodecError) as ctx:
                    with codec.open_working_db(src):
                        pass
                _assert_lock_message(self, str(ctx.exception), src)
                self.assertFalse(plain_out.exists())

            # Once the external handle is gone the same calls must succeed.
            codec.decrypt_to_plain(src, plain_out)
            self.assertTrue(plain_out.is_file())
            with codec.open_working_db(src) as con:
                row = con.execute("SELECT name FROM demo WHERE id=1").fetchone()
            self.assertEqual(row, ("init",))

    def test_unlocked_file_is_not_reported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            root = Path(tmp)
            codec = _FakePlainCodec(root)
            src = root / "free.hmiproj"
            _make_plain_db(src)

            ensure_not_locked(src)
            plain_out = root / "plain.db"
            codec.decrypt_to_plain(src, plain_out)
            self.assertTrue(plain_out.is_file())
            with codec.open_working_db(src) as con:
                row = con.execute("SELECT name FROM demo WHERE id=1").fetchone()
            self.assertEqual(row, ("init",))

    def test_encrypt_rejects_locked_plain_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            root = Path(tmp)
            codec = _FakePlainCodec(root)
            plain_src = root / "plain_src.db"
            encrypted_out = root / "out.hmiproj"
            _make_plain_db(plain_src)

            with _ExclusiveLock(plain_src):
                with self.assertRaises(HmiprojCodecError) as ctx:
                    codec.encrypt_from_plain(plain_src, encrypted_out)
                _assert_lock_message(self, str(ctx.exception), plain_src)
            self.assertFalse(encrypted_out.exists())

    def test_encrypt_rejects_locked_existing_target(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            root = Path(tmp)
            codec = _FakePlainCodec(root)
            plain_src = root / "plain_src.db"
            encrypted_out = root / "target.hmiproj"
            _make_plain_db(plain_src)
            encrypted_out.write_bytes(b"existing")

            with _ExclusiveLock(encrypted_out):
                with self.assertRaises(HmiprojCodecError) as ctx:
                    codec.encrypt_from_plain(plain_src, encrypted_out, force=True)
                _assert_lock_message(self, str(ctx.exception), encrypted_out)

    def test_non_windows_platform_is_noop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            root = Path(tmp)
            src = root / "locked.hmiproj"
            _make_plain_db(src)

            with _ExclusiveLock(src), mock.patch.object(codec_module.sys, "platform", "linux"):
                ensure_not_locked(src)


@unittest.skipIf(sys.platform == "win32", "non-Windows no-op branch")
class TestFileLockNonWindows(unittest.TestCase):
    def test_probe_is_noop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_lock_") as tmp:
            src = Path(tmp) / "free.hmiproj"
            _make_plain_db(src)
            ensure_not_locked(src)


if __name__ == "__main__":
    unittest.main()