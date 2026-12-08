"""Tests for M0 plaintext working-copy fast lane on NativeSqliteCodec."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    discover_default_base_project,
    is_encrypted,
)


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
            if raw[:8] == self.FAKE_MAGIC[:8]:
                raw[:16] = b"SQLite format 3\x00"
                db_path.write_bytes(bytes(raw))
        elif operation == "encrypt":
            raw[:16] = self.FAKE_MAGIC[:16]
            db_path.write_bytes(bytes(raw))
        elif operation == "verify":
            if raw[:8] != self.FAKE_MAGIC[:8]:
                raise HmiprojCodecError("bad encrypted header")


def _make_fake_encrypted_db(path: Path) -> None:
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, name TEXT, payload BLOB)")
    con.execute("INSERT INTO demo VALUES (1, 'init', ?)", (b"\x01\x02\x03",))
    con.commit()
    con.close()
    raw = bytearray(path.read_bytes())
    raw[:16] = _FakePlainCodec.FAKE_MAGIC[:16]
    path.write_bytes(bytes(raw))


class TestPlainBridgeOffline(unittest.TestCase):
    def test_read_and_write_roundtrip_and_safety_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_m0_unit_") as tmp:
            root = Path(tmp)
            codec = _FakePlainCodec(root)
            src = root / "src.hmiproj"
            out = root / "out.hmiproj"
            _make_fake_encrypted_db(src)
            src_bytes_before = src.read_bytes()

            # Read-only mode yields native sqlite3 connection without touching src
            with codec.open_working_db(src, write=False) as con:
                row = con.execute("SELECT name, payload FROM demo WHERE id=1").fetchone()
            self.assertEqual(row, ("init", b"\x01\x02\x03"))
            self.assertEqual(src.read_bytes(), src_bytes_before)

            # Write mode requires explicit out
            with self.assertRaises(HmiprojCodecError):
                with codec.open_working_db(src, write=True):
                    pass

            # Refuses overwriting source file
            with self.assertRaises(HmiprojSafetyError):
                with codec.open_working_db(src, out=src, write=True, force=True):
                    pass

            # Exception inside context leaves out uncreated
            with self.assertRaises(RuntimeError):
                with codec.open_working_db(src, out=out, write=True) as con:
                    con.execute("UPDATE demo SET name='broken' WHERE id=1")
                    raise RuntimeError("boom")
            self.assertFalse(out.exists())

            # Successful write commits, re-encrypts, and delivers atomically
            with codec.open_working_db(src, out=out, write=True) as con:
                con.execute("UPDATE demo SET name=?, payload=? WHERE id=1", ("updated", b"\xaa\xbb"))
            self.assertTrue(out.is_file())
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertEqual(src.read_bytes(), src_bytes_before)

            # Re-open out and confirm mutation persisted
            with codec.open_working_db(out, write=False) as con:
                row2 = con.execute("SELECT name, payload FROM demo WHERE id=1").fetchone()
            self.assertEqual(row2, ("updated", b"\xaa\xbb"))

            # Existing output refused unless force=True
            with self.assertRaises(HmiprojSafetyError):
                with codec.open_working_db(src, out=out, write=True, force=False):
                    pass


class TestPlainBridgeLiveVendor(unittest.TestCase):
    def test_real_vendor_dll_working_db_roundtrip(self) -> None:
        base = discover_default_base_project()
        if base is None:
            self.skipTest("no installed InoTouchPad examples found")
        try:
            codec = NativeSqliteCodec()
        except HmiprojCodecError as exc:
            self.skipTest(f"vendor sqlite3.dll unavailable: {exc}")

        with tempfile.TemporaryDirectory(prefix="itpeasy_m0_live_") as tmp:
            out = Path(tmp) / "copy.hmiproj"
            with codec.open_working_db(base, out=out, write=True) as con:
                tables = {
                    r[0]
                    for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                self.assertIn("Screen", tables)
                self.assertIn("ScreenList", tables)
                self.assertIn("Tags", tables)
                con.execute("CREATE TABLE __itpeasy_m0_roundtrip (id INTEGER PRIMARY KEY, data BLOB)")
                con.execute("INSERT INTO __itpeasy_m0_roundtrip VALUES (1, ?)", (b"\xde\xad\xbe\xef",))

            self.assertTrue(out.is_file())
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))

            with codec.open_working_db(out, write=False) as con:
                row = con.execute("SELECT data FROM __itpeasy_m0_roundtrip WHERE id=1").fetchone()
            self.assertEqual(row, (b"\xde\xad\xbe\xef",))

            info = codec.read_info(out)
            self.assertTrue(info.encrypted)
            self.assertTrue(info.integrity_ok)


if __name__ == "__main__":
    unittest.main()
