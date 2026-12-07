"""Tests for the Phase 12b screen-kind classifier (read side only).

The unit cases pin :func:`classify_folder` and :func:`screen_is_visible`; the
integration cases read the vendor demo and the local sample project with the
native 32-bit SQLite bridge and never write to either file.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    FOLDER_ID_TO_KIND,
    FOLDER_NAME_TO_KIND,
    TEMPLATE_ID_MAX,
    HmiprojProject,
    NativeSqliteCodec,
    ScreenKind,
    ScreenRecord,
    classify_folder,
    screen_is_visible,
)

VENDOR_DEMO = Path("D:/Application/InoTouchPad/examples/demo/demo.hmiproj")
SAMPLE_PROJECT = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj")
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32"
    and VENDOR_DEMO.is_file()
    and SAMPLE_PROJECT.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)


class TestClassifyFolder(unittest.TestCase):
    def test_known_folder_names(self) -> None:
        cases = {
            "<Undefined>": ScreenKind.NORMAL,
            "Screen in Screens": ScreenKind.SCREEN_IN_SCREEN,
            "Popup Screens": ScreenKind.POPUP,
            "Templates": ScreenKind.TEMPLATE,
            "Keyboard Screens": ScreenKind.KEYBOARD,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(classify_folder(-1, name), expected)

    def test_name_matching_is_case_and_spacing_tolerant(self) -> None:
        for name in ("popup screens", "POPUP SCREENS", "Popup_Screens", "  Popup   Screens  "):
            with self.subTest(name=name):
                self.assertEqual(classify_folder(9, name), ScreenKind.POPUP)
        for name in ("screen in screens", "Screen_In_Screen", "SCREENS IN SCREENS"):
            with self.subTest(name=name):
                self.assertEqual(classify_folder(9, name), ScreenKind.SCREEN_IN_SCREEN)

    def test_id_fallback_when_name_unknown_or_missing(self) -> None:
        cases = {
            -1: ScreenKind.NORMAL,
            0: ScreenKind.SCREEN_IN_SCREEN,
            1: ScreenKind.POPUP,
            2: ScreenKind.TEMPLATE,
            3: ScreenKind.KEYBOARD,
        }
        for folder_id, expected in cases.items():
            with self.subTest(folder_id=folder_id):
                self.assertEqual(classify_folder(folder_id, ""), expected)
                self.assertEqual(classify_folder(folder_id, None), expected)
                self.assertEqual(classify_folder(folder_id, "Localised Folder"), expected)

    def test_name_wins_over_id(self) -> None:
        self.assertEqual(classify_folder(1, "Templates"), ScreenKind.TEMPLATE)
        self.assertEqual(classify_folder(2, "Popup Screens"), ScreenKind.POPUP)
        self.assertEqual(classify_folder(-1, "Keyboard Screens"), ScreenKind.KEYBOARD)
        self.assertEqual(classify_folder(2, "<Undefined>"), ScreenKind.NORMAL)

    def test_unknown_when_name_and_id_are_unknown(self) -> None:
        self.assertEqual(classify_folder(99, ""), ScreenKind.UNKNOWN)
        self.assertEqual(classify_folder(-5, "Something Else"), ScreenKind.UNKNOWN)

    def test_id_and_name_maps_cover_the_five_folders(self) -> None:
        five = {
            ScreenKind.NORMAL,
            ScreenKind.SCREEN_IN_SCREEN,
            ScreenKind.POPUP,
            ScreenKind.TEMPLATE,
            ScreenKind.KEYBOARD,
        }
        self.assertEqual(set(FOLDER_ID_TO_KIND), {-1, 0, 1, 2, 3})
        self.assertEqual(set(FOLDER_ID_TO_KIND.values()), five)
        self.assertEqual(set(FOLDER_NAME_TO_KIND.values()), five)


class TestScreenVisibility(unittest.TestCase):
    def test_positive_ids_are_visible(self) -> None:
        self.assertTrue(screen_is_visible(1, ScreenKind.NORMAL))
        self.assertTrue(screen_is_visible(40000, ScreenKind.POPUP))
        self.assertTrue(screen_is_visible(2, ScreenKind.TEMPLATE))

    def test_template_id_range_is_visible_even_when_negative(self) -> None:
        self.assertEqual(TEMPLATE_ID_MAX, -40000)
        self.assertTrue(screen_is_visible(-40001, ScreenKind.TEMPLATE))
        self.assertTrue(screen_is_visible(-40000, ScreenKind.TEMPLATE))

    def test_small_negative_ids_are_tombstones(self) -> None:
        for identifier in (-1, -2, -55, -39999):
            with self.subTest(identifier=identifier):
                self.assertFalse(screen_is_visible(identifier, ScreenKind.NORMAL))

    def test_same_negative_id_depends_on_kind(self) -> None:
        # A small negative id is a tombstone; the template range is not.
        self.assertFalse(screen_is_visible(-40001, ScreenKind.NORMAL))
        self.assertFalse(screen_is_visible(-40001, ScreenKind.POPUP))
        self.assertTrue(screen_is_visible(-40001, ScreenKind.TEMPLATE))
        # A negative id in the template kind but outside the template range stays hidden.
        self.assertFalse(screen_is_visible(-1, ScreenKind.TEMPLATE))

    def test_record_defaults_keep_construction_compatible(self) -> None:
        record = ScreenRecord(
            screen_list_id=1,
            name="画面_1",
            class_name=None,
            has_screen_row=False,
            data_length=0,
            widget_count=0,
        )
        self.assertEqual(record.folder_id, -1)
        self.assertEqual(record.kind, ScreenKind.UNKNOWN)
        self.assertTrue(record.visible)
        payload = record.to_dict()
        self.assertEqual(
            list(payload),
            [
                "screen_list_id",
                "name",
                "class_name",
                "has_screen_row",
                "data_length",
                "widget_count",
                "folder_id",
                "kind",
                "visible",
            ],
        )


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and both sample projects"
)
class TestListScreensKinds(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.codec = NativeSqliteCodec()

    def _records(self, path: Path) -> dict[int, ScreenRecord]:
        project = HmiprojProject(codec=self.codec, path=path)
        return {record.screen_list_id: record for record in project.list_screens()}

    def test_vendor_demo_folders(self) -> None:
        records = self._records(VENDOR_DEMO)

        template_rows = [record for record in records.values() if record.folder_id == 2]
        self.assertEqual([record.screen_list_id for record in template_rows], [-40001])
        self.assertEqual(template_rows[0].kind, ScreenKind.TEMPLATE)
        self.assertTrue(template_rows[0].visible)

        popup_ids = sorted(
            record.screen_list_id for record in records.values() if record.folder_id == 1
        )
        self.assertEqual(popup_ids, [40000, 40001])
        for identifier in popup_ids:
            self.assertEqual(records[identifier].kind, ScreenKind.POPUP)
            self.assertTrue(records[identifier].visible)

        normal_positive = [
            record
            for record in records.values()
            if record.folder_id == -1 and record.screen_list_id > 0
        ]
        self.assertTrue(normal_positive)
        for record in normal_positive:
            self.assertEqual(record.kind, ScreenKind.NORMAL)
            self.assertTrue(record.visible)

    def test_vendor_demo_tombstones_are_not_templates(self) -> None:
        records = self._records(VENDOR_DEMO)
        # -2 and -1 sit in the undefined folder; only -40001 is a template.
        for identifier in (-1, -2):
            record = records[identifier]
            self.assertEqual(record.folder_id, -1)
            self.assertEqual(record.kind, ScreenKind.NORMAL)
            self.assertFalse(record.visible)
        self.assertEqual(
            [record.screen_list_id for record in records.values() if record.kind == ScreenKind.TEMPLATE],
            [-40001],
        )

    def test_user_sample_keyboard_folder_without_rows(self) -> None:
        folder_ids = {
            int(row[0]) for row in self.codec.query(SAMPLE_PROJECT, 'SELECT Id FROM "ScreenFolder"')
        }
        self.assertIn(3, folder_ids)

        records = self._records(SAMPLE_PROJECT)
        self.assertFalse([record for record in records.values() if record.folder_id == 3])
        self.assertFalse([record for record in records.values() if record.kind == ScreenKind.KEYBOARD])
        self.assertFalse([record for record in records.values() if record.folder_id == 2])

    def test_user_sample_popup_and_tombstone_rows(self) -> None:
        records = self._records(SAMPLE_PROJECT)

        self.assertEqual(records[40000].kind, ScreenKind.POPUP)
        self.assertEqual(records[40001].kind, ScreenKind.POPUP)
        self.assertTrue(records[40000].visible)
        # -7/-5 are in the popup folder but carry tombstone-range ids.
        self.assertEqual(records[-7].kind, ScreenKind.POPUP)
        self.assertFalse(records[-7].visible)

        self.assertEqual(records[1].kind, ScreenKind.NORMAL)
        self.assertTrue(records[1].visible)
        for identifier in (-55, -4, -1):
            with self.subTest(identifier=identifier):
                self.assertFalse(records[identifier].visible)
                self.assertNotEqual(records[identifier].kind, ScreenKind.TEMPLATE)

    def test_user_sample_no_row_is_misclassified_as_template(self) -> None:
        records = self._records(SAMPLE_PROJECT)
        templates = [record for record in records.values() if record.kind == ScreenKind.TEMPLATE]
        self.assertEqual(templates, [])
        # The screen literally named 模板_1_1 still belongs to FolderId=-1;
        # classification follows the folder, not the screen name.
        named_template = next(
            record for record in records.values() if record.name.startswith("模板")
        )
        self.assertEqual(named_template.folder_id, -1)
        self.assertEqual(named_template.kind, ScreenKind.NORMAL)


if __name__ == "__main__":
    unittest.main()