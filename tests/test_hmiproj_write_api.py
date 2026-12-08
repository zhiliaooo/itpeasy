"""Tests for Phase 11 .hmiproj write API (copy widget / add event / duplicate events)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    HmiprojProject,
    HmiprojProjectError,
    NativeSqliteCodec,
    append_group_child_id,
    is_encrypted,
    rewrite_widget_position,
)
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

SAMPLE_PROJECT = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj")
VENDOR_EXAMPLE = Path("D:/Application/InoTouchPad/examples/button/button.hmiproj")
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32"
    and SAMPLE_PROJECT.is_file()
    and VENDOR_EXAMPLE.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)

# Vendor button row Screen.Id=22 from button.hmiproj (357 B, read-only source).
VENDOR_BUTTON_BLOB_HEX = (
    "0000000E00730065006300740069006F006E0000000A0000000018004100620073007400720061006300740049007400"
    "65006D00000012007400720061006E00730066006F0072006D00000051003FF000000000000000000000000000000000"
    "00000000000000000000000000003FF00000000000000000000000000000000000000000000000000000000000003FF0"
    "0000000000000000000C007A00560061006C00750065000000060040360000000000000000001000670065006F006D00"
    "650074007200790000001400C050400000000000C0390000000000004060400000000000404900000000000000000006"
    "0070006F00730000001A00405B80000000000040777000000000000000000800740065007800740000000A0000000004"
    "630994AE0000000E00730065006300740069006F006E0000000A00000000260057006900640067006500740049007400"
    "65006D0041006E0069006D006100740069006F006E"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _group_blob(child_ids: str) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("section", 10, 0, "AbstractItem"),
            WidgetProperty("childIds", 10, 0, child_ids),
            WidgetProperty("zValue", 6, 0, 5.0),
            WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
        ],
        qt_major=4,
    )


class TestWriteApiPure(unittest.TestCase):
    def test_activate_screen_args_format(self) -> None:
        self.assertEqual(
            HmiprojProject.activate_screen_args("画面_2", 2), "(画面_2#2%2)"
        )
        self.assertEqual(
            HmiprojProject.activate_screen_args("画面_3", 3, mode=1), "(画面_3#3%1)"
        )
        self.assertIsInstance(
            HmiprojProject.activate_screen_args("x", 1), str
        )

    def test_rewrite_widget_position_changes_only_pos(self) -> None:
        blob = bytes.fromhex(VENDOR_BUTTON_BLOB_HEX)
        before = parse_property_stream(blob, qt_major=4)
        before_by_key = {prop.key: prop for prop in before}
        self.assertEqual(before_by_key["pos"].value, (110.0, 375.0))
        self.assertEqual(before_by_key["geometry"].value, (-65.0, -25.0, 130.0, 50.0))

        updated = rewrite_widget_position(blob, x=512, y=384, qt_major=4)

        self.assertEqual(len(updated), len(blob))
        after = parse_property_stream(updated, qt_major=4)
        self.assertEqual([prop.key for prop in after], [prop.key for prop in before])
        after_by_key = {prop.key: prop for prop in after}
        self.assertEqual(after_by_key["pos"].value, (512.0, 384.0))
        self.assertEqual(after_by_key["geometry"].value, (-65.0, -25.0, 130.0, 50.0))
        for index, (prop, updated_prop) in enumerate(zip(before, after)):
            if prop.key == "pos":
                continue
            self.assertEqual(
                encode_property_stream([prop], qt_major=4),
                encode_property_stream([updated_prop], qt_major=4),
                f"{index}:{prop.key}",
            )

    def test_rewrite_widget_position_noop_without_coordinates(self) -> None:
        blob = bytes.fromhex(VENDOR_BUTTON_BLOB_HEX)
        self.assertIs(rewrite_widget_position(blob), blob)

    def test_rewrite_widget_position_requires_pos(self) -> None:
        blob = _group_blob("")
        with self.assertRaises(HmiprojProjectError):
            rewrite_widget_position(blob, x=1, y=2)

    def test_append_group_child_id_keeps_trailing_comma(self) -> None:
        blob = _group_blob("2,1,")
        updated = append_group_child_id(blob, 5, qt_major=4)
        props = {prop.key: prop for prop in parse_property_stream(updated, qt_major=4)}
        self.assertEqual(props["childIds"].value, "2,1,5,")
        # All other properties stay byte-identical.
        original = {prop.key: prop for prop in parse_property_stream(blob, qt_major=4)}
        self.assertEqual(
            encode_property_stream([original["zValue"]], qt_major=4),
            encode_property_stream([props["zValue"]], qt_major=4),
        )

    def test_append_group_child_id_empty_and_idempotent(self) -> None:
        updated = append_group_child_id(_group_blob(""), 7, qt_major=4)
        props = {prop.key: prop for prop in parse_property_stream(updated, qt_major=4)}
        self.assertEqual(props["childIds"].value, "7,")
        blob = _group_blob("2,1,")
        self.assertIs(append_group_child_id(blob, 2, qt_major=4), blob)


@unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects + sqlite key required")
class TestHmiprojWriteApiIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.codec = NativeSqliteCodec()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _copy(self, source: Path, name: str) -> Path:
        target = self.tmp / name
        shutil.copy2(source, target)
        return target

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_add_widget_on_copy(self) -> None:
        target = self._copy(SAMPLE_PROJECT, "write_widget.hmiproj")
        source_sha = _sha256(SAMPLE_PROJECT)
        target_sha = _sha256(target)
        project = HmiprojProject(codec=self.codec, path=target)

        new_id = project.add_widget(
            1,
            source_project=VENDOR_EXAMPLE,
            source_screen_row_id=22,
            x=512,
            y=384,
        )

        self.assertEqual(new_id, 2)
        row = self.codec.query(
            target,
            'SELECT ScreenId, Name, ClassName, length(Data), hex(Data) '
            f'FROM "Screen" WHERE Id = {new_id}',
        )
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0][0], "1")
        self.assertEqual(row[0][1], "按钮_7")
        self.assertEqual(row[0][2], "Button")
        self.assertEqual(int(row[0][3]), 357)
        blob = bytes.fromhex(row[0][4])
        props = {prop.key: prop for prop in parse_property_stream(blob, qt_major=4)}
        self.assertEqual(props["pos"].value, (512.0, 384.0))
        self.assertEqual(props["geometry"].value, (-65.0, -25.0, 130.0, 50.0))
        # Screen 1 in the user sample has no Group row, so no childIds row was added.
        self.assertEqual(
            self.codec.query(
                target, 'SELECT COUNT(*) FROM "Screen" WHERE ScreenId = 1 AND ClassName = \'Group\''
            ),
            [["0"]],
        )
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), source_sha)
        self.assertNotEqual(_sha256(target), target_sha)

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_add_widget_updates_group_child_ids(self) -> None:
        target = self._copy(VENDOR_EXAMPLE, "group_update.hmiproj")
        source_sha = _sha256(VENDOR_EXAMPLE)
        project = HmiprojProject(codec=self.codec, path=target)

        before = self.codec.query(target, 'SELECT hex(Data) FROM "Screen" WHERE Id = 12')
        new_id = project.add_widget(
            1, source_project=VENDOR_EXAMPLE, source_screen_row_id=22
        )
        self.assertEqual(new_id, 78)
        after_row = self.codec.query(
            target, 'SELECT hex(Data) FROM "Screen" WHERE Id = 12'
        )
        before_props = parse_property_stream(bytes.fromhex(before[0][0]), qt_major=4)
        after_props = parse_property_stream(bytes.fromhex(after_row[0][0]), qt_major=4)
        before_child = next(prop.value for prop in before_props if prop.key == "childIds")
        after_child = next(prop.value for prop in after_props if prop.key == "childIds")
        self.assertEqual(before_child, "2,1,")
        self.assertEqual(after_child, "2,1,78,")
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))
        self.assertEqual(_sha256(VENDOR_EXAMPLE), source_sha)

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_add_event_on_copy(self) -> None:
        target = self._copy(SAMPLE_PROJECT, "write_event.hmiproj")
        source_sha = _sha256(SAMPLE_PROJECT)
        project = HmiprojProject(codec=self.codec, path=target)
        args = HmiprojProject.activate_screen_args("画面_1-副本", 2)

        new_id = project.add_event(
            1,
            sender_screen_id=2,
            slot="ActivateScreen",
            args=args,
        )

        self.assertEqual(new_id, 1)
        row = self.codec.query(
            target,
            'SELECT Id, TableId, Sender, hex(Signal), hex(Slot), hex(Args) '
            f'FROM "function" WHERE Id = {new_id}',
        )
        self.assertEqual(
            row,
            [[
                "1",
                "1",
                "2",
                "clicked()".encode("utf-8").hex().upper(),
                "ActivateScreen".encode("utf-8").hex().upper(),
                args.encode("utf-8").hex().upper(),
            ]],
        )
        self.assertEqual(
            self.codec.query(target, 'SELECT COUNT(*) FROM "function"'), [["1"]]
        )
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), source_sha)

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_add_event_rejects_missing_screen(self) -> None:
        target = self._copy(SAMPLE_PROJECT, "write_event_missing.hmiproj")
        project = HmiprojProject(codec=self.codec, path=target)
        with self.assertRaises(HmiprojProjectError):
            project.add_event(999, sender_screen_id=2, slot="ActivateScreen", args="()")
        self.assertEqual(
            self.codec.query(target, 'SELECT COUNT(*) FROM "function"'), [["0"]]
        )

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_duplicate_screen_copies_events(self) -> None:
        target = self._copy(VENDOR_EXAMPLE, "duplicate_events.hmiproj")
        source_sha = _sha256(VENDOR_EXAMPLE)
        project = HmiprojProject(codec=self.codec, path=target)

        source_event = self.codec.query(
            target,
            'SELECT Sender, hex(Signal), hex(Slot), hex(Args) FROM "function" '
            "WHERE TableId = 1",
        )
        function_before = int(
            self.codec.query(target, 'SELECT COUNT(*) FROM "function"')[0][0]
        )
        widget_ids = [
            int(row[0])
            for row in self.codec.query(
                target, 'SELECT Id FROM "Screen" WHERE ScreenId = 1 ORDER BY Id'
            )
        ]
        self.assertEqual(len(widget_ids), 21)

        result = project.duplicate_screen_with_events(1, "画面_1-副本")

        self.assertEqual(result.new_screen_list_id, 4)
        self.assertEqual(result.widgets_copied, 21)
        self.assertEqual(result.events_copied, 1)
        self.assertEqual(result.events_skipped, 0)
        new_ids = [
            int(row[0])
            for row in self.codec.query(
                target, f'SELECT Id FROM "Screen" WHERE ScreenId = {result.new_screen_list_id} ORDER BY Id'
            )
        ]
        expected_sender = new_ids[widget_ids.index(int(source_event[0][0]))]
        copied = self.codec.query(
            target,
            'SELECT TableId, Sender, hex(Signal), hex(Slot), hex(Args) FROM "function" '
            "WHERE TableId = 4",
        )
        self.assertEqual(len(copied), 1)
        self.assertEqual(copied[0][1], str(expected_sender))
        self.assertEqual(copied[0][2:], list(source_event[0][1:]))
        self.assertEqual(
            int(self.codec.query(target, 'SELECT COUNT(*) FROM "function"')[0][0]),
            function_before + result.events_copied,
        )
        self.assertEqual(self.codec.query(target, "PRAGMA integrity_check"), [["ok"]])
        self.assertTrue(is_encrypted(target.read_bytes()[:16]))
        self.assertEqual(_sha256(VENDOR_EXAMPLE), source_sha)

    @unittest.skipUnless(INTEGRATION_READY, "Windows + vendor DLL + sample projects required")
    def test_duplicate_screen_keeps_int_return(self) -> None:
        target = self._copy(SAMPLE_PROJECT, "duplicate_return.hmiproj")
        project = HmiprojProject(codec=self.codec, path=target)
        self.assertIsInstance(project.duplicate_screen(1, "画面_1-副本"), int)
        self.assertEqual(project.duplicate_screen(1, "画面_1-副本2"), 3)


if __name__ == "__main__":
    unittest.main()