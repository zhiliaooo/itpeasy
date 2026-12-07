"""Tests for Phase 9 .hmiproj engineering writes (property streams + duplicate screen)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402
from itpeasy.hmiproj import (  # noqa: E402
    HmiprojProject,
    NativeSqliteCodec,
    is_encrypted,
)
from itpeasy.qt.datastream import (  # noqa: E402
    QBrushValue,
    encode_property_stream,
    parse_property_stream,
)

SAMPLE_PROJECT = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj")
VENDOR_EXAMPLE = Path("D:/Application/InoTouchPad/examples/button/button.hmiproj")
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

INTEGRATION_READY = (
    sys.platform == "win32"
    and SAMPLE_PROJECT.is_file()
    and VENDOR_EXAMPLE.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)

# Frozen blobs extracted from the itpeasy_test1 sample (read-only source).
SCREEN_LIST_1_BLOB_HEX = (
    "00000012007A004D0061007800560061006C007500650000000600406660000000000000"
    "000012007A004D0069006E00560061006C00750065000000060000000000000000000000"
    "001E006200610063006B00670072006F0075006E00640042007200750073006800000042"
    "000101FFFFF0F0F0F0F0F000003FF0000000000000000000000000000000000000000000"
    "0000000000000000003FF000000000000000000000000000000000000000000000000000"
    "00000000003FF00000000000000000001600740065006D0070006C006100740065004900"
    "6400730000000B0000000000"
)
SCREEN_0_BLOB_HEX = (
    "0000000E00730065006300740069006F006E0000000A000000001C004700720061007000"
    "680069006300730057006900640067006500740000000C007A00560061006C0075006500"
    "000006003FF00000000000000000001000670065006F006D006500740072007900000014"
    "000000000000000000000000000000000040880000000000004078000000000000000000"
    "060070006F00730000001A0000000000000000000000000000000000000000180061006C"
    "00610072006D0043006C006100730073006500730000000B000000000100000002003300"
    "000016006100750074006F0044006900730070006C006100790000000100010000000E00"
    "730065006300740069006F006E0000000A00000000260057006900640067006500740049"
    "00740065006D0041006E0069006D006100740069006F006E"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class TestHmiprojPropertyStreams(unittest.TestCase):
    def test_screen_list_blob_roundtrip_with_qbrush(self) -> None:
        blob = bytes.fromhex(SCREEN_LIST_1_BLOB_HEX)
        properties = parse_property_stream(blob, qt_major=4)
        self.assertEqual(encode_property_stream(properties, qt_major=4), blob)
        self.assertEqual(
            [prop.key for prop in properties],
            ["zMaxValue", "zMinValue", "backgroundBrush", "templateIds"],
        )
        brush = next(prop.value for prop in properties if prop.key == "backgroundBrush")
        self.assertIsInstance(brush, QBrushValue)
        self.assertEqual(len(brush.transform), 9)

    def test_screen_blob_roundtrip_with_sections(self) -> None:
        blob = bytes.fromhex(SCREEN_0_BLOB_HEX)
        properties = parse_property_stream(blob, qt_major=4)
        self.assertEqual(encode_property_stream(properties, qt_major=4), blob)
        sections = [prop.value for prop in properties if prop.key == "section"]
        self.assertEqual(sections, ["GraphicsWidget", "WidgetItemAnimation"])
        self.assertEqual(
            [prop.key for prop in properties if prop.key != "section"],
            ["zValue", "geometry", "pos", "alarmClasses", "autoDisplay"],
        )


@unittest.skipUnless(INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and sample projects")
class TestHmiprojProjectWrites(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.codec = NativeSqliteCodec()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _copy_sample(self, name: str) -> Path:
        target = self.tmp / name
        shutil.copy2(SAMPLE_PROJECT, target)
        return target

    def test_vendor_example_blobs_roundtrip(self) -> None:
        source_sha = _sha256(VENDOR_EXAMPLE)
        target = self.tmp / "button.hmiproj"
        shutil.copy2(VENDOR_EXAMPLE, target)

        rows = self.codec.query(
            target, 'SELECT hex(Data) FROM "Screen" WHERE Data IS NOT NULL'
        ) + self.codec.query(
            target, 'SELECT hex(Data) FROM "ScreenList" WHERE Data IS NOT NULL'
        )
        failures: list[tuple[int, str]] = []
        checked = 0
        for index, row in enumerate(rows):
            blob = bytes.fromhex(row[0] or "")
            try:
                properties = parse_property_stream(blob, qt_major=4)
                if encode_property_stream(properties, qt_major=4) != blob:
                    failures.append((index, "byte mismatch"))
                else:
                    checked += 1
            except Exception as exc:  # noqa: BLE001 - report every failed blob
                failures.append((index, f"{type(exc).__name__}: {exc}"))

        self.assertGreaterEqual(checked, 50)
        self.assertEqual(failures, [])
        self.assertEqual(_sha256(VENDOR_EXAMPLE), source_sha)
        self.assertEqual(_sha256(target), source_sha)

    def test_screen_properties_include_popup_screen_data(self) -> None:
        target = self._copy_sample("popup_props.hmiproj")
        project = HmiprojProject(codec=self.codec, path=target)
        keys = [prop.key for prop in project.screen_properties(40000)]
        self.assertIn("sceneRect", keys)
        self.assertIn("section", keys)
        self.assertEqual(
            keys,
            [
                "zMaxValue",
                "zMinValue",
                "sceneRect",
                "isModal",
                "title",
                "section",
                "zValue",
                "geometry",
                "pos",
                "alarmClasses",
                "autoDisplay",
                "section",
            ],
        )

    def test_duplicate_screen_on_copy(self) -> None:
        target = self._copy_sample("duplicate.hmiproj")
        source_sha = _sha256(SAMPLE_PROJECT)
        target_sha = _sha256(target)
        project = HmiprojProject(codec=self.codec, path=target)

        source_data = self.codec.query(
            target, 'SELECT hex(Data) FROM "ScreenList" WHERE Id = 1'
        )
        screen_rows_before = self.codec.query(target, 'SELECT COUNT(*) FROM "Screen"')
        new_id = project.duplicate_screen(1, "画面_1-副本")

        self.assertEqual(new_id, 2)
        new_row = self.codec.query(
            target, f'SELECT Name, length(Data), hex(Data) FROM "ScreenList" WHERE Id = {new_id}'
        )
        self.assertEqual(len(new_row), 1)
        self.assertEqual(new_row[0][0], "画面_1-副本")
        self.assertEqual(new_row[0][2], source_data[0][0])
        self.assertEqual(
            self.codec.query(target, 'SELECT COUNT(*) FROM "Screen"'), screen_rows_before
        )
        integrity = self.codec.query(target, "PRAGMA integrity_check")
        self.assertEqual(integrity, [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), source_sha)
        self.assertNotEqual(_sha256(target), target_sha)

        records = {record.screen_list_id: record for record in project.list_screens()}
        self.assertEqual(records[new_id].name, "画面_1-副本")
        self.assertEqual(records[new_id].data_length, len(bytes.fromhex(source_data[0][0])))

    def test_duplicate_preserves_null_columns(self) -> None:
        target = self._copy_sample("duplicate_null.hmiproj")
        project = HmiprojProject(codec=self.codec, path=target)

        new_widget_screen = project.duplicate_screen(-1, "Undefined-副本")
        list_row = self.codec.query(
            target,
            f'SELECT Data IS NULL, Password IS NULL, Name FROM "ScreenList" '
            f"WHERE Id = {new_widget_screen}",
        )
        self.assertEqual(list_row[0][:2], ["0", "1"])
        widget_row = self.codec.query(
            target,
            f'SELECT ClassName IS NULL, Data IS NULL FROM "Screen" '
            f"WHERE ScreenId = {new_widget_screen}",
        )
        self.assertEqual(widget_row, [["1", "1"]])

        new_null_screen = project.duplicate_screen(-2, "Null-副本")
        null_list_row = self.codec.query(
            target, f'SELECT Data IS NULL FROM "ScreenList" WHERE Id = {new_null_screen}'
        )
        self.assertEqual(null_list_row, [["1"]])
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])

    def test_set_screen_property_roundtrip(self) -> None:
        target = self._copy_sample("set_property.hmiproj")
        project = HmiprojProject(codec=self.codec, path=target)
        before = project.screen_properties(1)
        before_others = [
            (prop.key, prop.qtype, prop.is_null, repr(prop.value))
            for prop in before
            if prop.key != "zMinValue"
        ]

        project.set_screen_property(1, "zMinValue", -123.5)

        after = project.screen_properties(1)
        self.assertEqual(
            [prop.key for prop in after], [prop.key for prop in before]
        )
        changed = next(prop for prop in after if prop.key == "zMinValue")
        self.assertEqual(changed.qtype, 6)
        self.assertAlmostEqual(changed.value, -123.5)
        self.assertEqual(
            [
                (prop.key, prop.qtype, prop.is_null, repr(prop.value))
                for prop in after
                if prop.key != "zMinValue"
            ],
            before_others,
        )
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))


if __name__ == "__main__":
    unittest.main()