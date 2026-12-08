"""Tests for the .hmiproj MVP: clear header, write safety guard, and native SQLite bridge."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402
from itpeasy.hmiproj import (  # noqa: E402
    HmiprojHeaderError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    ensure_write_target_allowed,
    is_encrypted,
    parse_header,
)
from itpeasy.hmiproj.header import MAGIC, SCHEME  # noqa: E402

SAMPLE_PROJECT = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj")
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
PAGE_SIZE = 4096

INTEGRATION_READY = (
    sys.platform == "win32"
    and SAMPLE_PROJECT.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)


def _sample_header(page_size: int = PAGE_SIZE, scheme: bytes = SCHEME) -> bytes:
    page_field = page_size.to_bytes(2, "big") if page_size != 65536 else b"\x00\x01"
    return MAGIC + bytes.fromhex("d6ae4117a8363cc3") + page_field + scheme[2:]


class TestHmiprojHeader(unittest.TestCase):
    def test_magic_and_scheme_decode(self) -> None:
        header = parse_header(_sample_header())
        self.assertTrue(header.magic_ok)
        self.assertTrue(header.scheme_ok)
        self.assertTrue(header.encrypted)
        self.assertEqual(header.page_size, PAGE_SIZE)
        self.assertEqual(header.write_version, 1)
        self.assertEqual(header.read_version, 1)
        self.assertEqual(header.reserved_bytes_per_page, 0)
        self.assertEqual(header.max_payload_fraction, 64)
        self.assertEqual(header.min_payload_fraction, 32)
        self.assertEqual(header.leaf_payload_fraction, 32)
        self.assertEqual(len(header.file_specific_hex), 16)

    def test_encrypted_heuristic(self) -> None:
        self.assertTrue(is_encrypted(b"\x1f\xbe2\xe5"))
        self.assertFalse(is_encrypted(b"SQLite format 3\x00" + b"\x10\x00" + b"\x00" * 8))

    def test_short_header_rejected(self) -> None:
        with self.assertRaises(HmiprojHeaderError):
            parse_header(b"\x00" * 23)

    def test_page_size_one_means_65536(self) -> None:
        header = parse_header(_sample_header(page_size=65536))
        self.assertEqual(header.page_size, 65536)


class TestHmiprojSafetyGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_rejects_protected_project_dir(self) -> None:
        protected = self.tmp / "protected_project"
        protected.mkdir()
        with self.assertRaises(HmiprojSafetyError):
            ensure_write_target_allowed(
                src=self.tmp / "src.hmiproj",
                out=protected / "probe.hmiproj",
                protected_dirs=(protected,),
            )

    def test_rejects_vendor_dir(self) -> None:
        vendor = self.tmp / "fake_vendor"
        vendor.mkdir()
        (vendor / "sqlite3.dll").write_bytes(b"dll")
        old = os.environ.get("ITP_VENDOR_DIR")
        os.environ["ITP_VENDOR_DIR"] = str(vendor)
        try:
            with self.assertRaises(HmiprojSafetyError):
                ensure_write_target_allowed(
                    src=self.tmp / "src.hmiproj",
                    out=vendor / "probe.hmiproj",
                )
        finally:
            if old is None:
                os.environ.pop("ITP_VENDOR_DIR", None)
            else:
                os.environ["ITP_VENDOR_DIR"] = old

    def test_rejects_same_path(self) -> None:
        src = self.tmp / "same.hmiproj"
        src.write_bytes(b"x")
        with self.assertRaises(HmiprojSafetyError):
            ensure_write_target_allowed(src=src, out=src, force=True)

    def test_rejects_existing_output_without_force(self) -> None:
        out = self.tmp / "exists.hmiproj"
        out.write_bytes(b"x")
        with self.assertRaises(HmiprojSafetyError):
            ensure_write_target_allowed(src=self.tmp / "src.hmiproj", out=out)

    def test_force_allows_existing_output(self) -> None:
        out = self.tmp / "exists.hmiproj"
        out.write_bytes(b"x")
        ensure_write_target_allowed(src=self.tmp / "src.hmiproj", out=out, force=True)

    def test_allows_regular_output(self) -> None:
        ensure_write_target_allowed(src=self.tmp / "src.hmiproj", out=self.tmp / "out.hmiproj")


@unittest.skipUnless(INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and the itpeasy_test1 sample")
class TestHmiprojNativeBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.copy_path = cls.tmp / "itpeasy_test1_copy.hmiproj"
        shutil.copy2(SAMPLE_PROJECT, cls.copy_path)
        cls.source_sha256 = hashlib.sha256(cls.copy_path.read_bytes()).hexdigest()
        cls.codec = NativeSqliteCodec()
        cls.info = cls.codec.read_info(cls.copy_path)
        cls.schema_rows = cls.codec.query(
            cls.copy_path, "SELECT name, type, sql FROM sqlite_master ORDER BY type, name"
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_read_info_on_copy(self) -> None:
        info = self.info
        self.assertGreaterEqual(info.table_count, 50)
        self.assertTrue(info.integrity_ok)
        self.assertTrue(info.encrypted)
        self.assertEqual(info.page_size, PAGE_SIZE)
        self.assertGreaterEqual(info.screen_count, 1)
        self.assertTrue(info.header_hex.startswith(MAGIC.hex()))
        self.assertGreater(info.file_size, 0)
        self.assertEqual(info.page_count, info.file_size // PAGE_SIZE)

    def test_write_probe_on_copy(self) -> None:
        out = self.tmp / "itpeasy_test1_probe.hmiproj"
        self.assertFalse(out.exists())
        result = self.codec.write_probe(self.copy_path, out)

        self.assertTrue(result.success, msg="; ".join(result.notes))
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.out_size, self.copy_path.stat().st_size)
        self.assertEqual(result.differing_pages, tuple(sorted(result.differing_pages)))
        self.assertTrue(result.differing_pages)
        self.assertLess(len(result.differing_pages), 20)
        self.assertEqual(result.original_sha256, self.source_sha256)
        self.assertEqual(hashlib.sha256(self.copy_path.read_bytes()).hexdigest(), self.source_sha256)
        self.assertNotEqual(result.output_sha256, result.original_sha256)

    def test_info_json_stdout_is_utf8(self) -> None:
        from itpeasy.app.file_ops import inspect_hmiproj

        payload = inspect_hmiproj(self.copy_path, codec=self.codec)
        self.assertTrue(payload["ok"])
        names = payload["info"]["screen_names"]
        self.assertTrue(
            any(not name.isascii() for name in names),
            msg=f"expected a non-ASCII screen name, got {names!r}",
        )

    def test_null_and_empty_string_are_distinct(self) -> None:
        # write_probe's SQL is fixed, so drive the same bridge transport directly
        # to create a write fixture on a throwaway copy.
        null_copy = self.tmp / "null_probe.hmiproj"
        shutil.copy2(SAMPLE_PROJECT, null_copy)
        response = self.codec._execute(
            db_path=null_copy,
            read_only=False,
            statements=[
                'CREATE TABLE "__itpeasy_null_probe" (id INTEGER PRIMARY KEY, value TEXT)',
                'INSERT INTO "__itpeasy_null_probe"(value) VALUES (NULL)',
                "INSERT INTO \"__itpeasy_null_probe\"(value) VALUES ('')",
            ],
            continue_on_error=False,
        )
        self.assertTrue(response.get("ok"), response.get("error"))
        rows = self.codec.query(
            null_copy, 'SELECT value FROM "__itpeasy_null_probe" ORDER BY id'
        )
        self.assertEqual(rows, [[None], [""]])

    def test_schema_dump_on_copy(self) -> None:
        statements = [row[2] or "" for row in self.schema_rows]
        joined = "\n".join(statements)
        self.assertIn('CREATE TABLE "Screen"', joined)
        self.assertIn('CREATE TABLE "Tags"', joined)


if __name__ == "__main__":
    unittest.main()