"""Tests for the Phase 13 ``create_screen`` API (five screen kinds).

Unit cases pin the id-segment allocation, kind-to-folder mapping, minimal
``Data`` construction, argument validation, and the ``runtime.ini`` preinit
editor.  Integration cases run the real writes against a temporary copy of
the local sample project through the native 32-bit SQLite bridge and never
touch the source file.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    FOLDER_ID_TO_KIND,
    KIND_TO_FOLDER_ID,
    HmiprojProject,
    HmiprojProjectError,
    NativeSqliteCodec,
    ScreenKind,
    build_minimal_screen_data,
    is_encrypted,
    next_positive_screen_list_id,
    next_template_screen_list_id,
    register_popup_preinit,
)
from itpeasy.hmiproj import project as hmiproj_project  # noqa: E402
from itpeasy.qt.datastream import parse_property_stream  # noqa: E402

QT_TYPE_DOUBLE = 6  # QVariant::Double, as recovered from the sample streams.

SAMPLE_PROJECT = Path("D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj")
VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
SYSTEM_ROOT = Path(os.environ.get("SystemRoot", r"C:\Windows"))
POWERSHELL_32 = SYSTEM_ROOT / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32"
    and SAMPLE_PROJECT.is_file()
    and VENDOR_DLL.is_file()
    and POWERSHELL_32.is_file()
    and has_sqlite_key()
)

SAMPLE_INI = (
    b"[General]\r\n"
    b"BackLight=90\r\n"
    b"PreInitPopupList=40000, 40001\r\n"
    b"ScreenList=1\r\n"
    b"\r\n"
    b"[ScreenSaver]\r\n"
    b"OnScreenId=-1\r\n"
)

CREATION_ORDER: tuple[tuple[str, str], ...] = (
    ("normal", "验收_普通"),
    ("screen_in_screen", "验收_画中画"),
    ("popup", "验收_弹出"),
    ("template", "验收_模板"),
    ("keyboard", "验收_键盘"),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class _ScriptedCodec:
    """Codec stub that answers ``query`` calls from a queued result list."""

    def __init__(self, query_results: list[list[list[str | None]]]) -> None:
        self._queue = list(query_results)
        self.queries: list[str] = []
        self.write_calls: list[list[str]] = []

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        self.queries.append(sql)
        if not self._queue:
            raise AssertionError(f"unexpected codec.query: {sql}")
        return self._queue.pop(0)

    def _execute(self, **kwargs):  # noqa: ANN002, ANN003 - stub signature
        self.write_calls.append(list(kwargs["statements"]))
        return {"ok": True, "results": []}


class TestKindToFolderId(unittest.TestCase):
    def test_five_kinds_map_to_their_folders(self) -> None:
        expected = {
            ScreenKind.NORMAL: -1,
            ScreenKind.SCREEN_IN_SCREEN: 0,
            ScreenKind.POPUP: 1,
            ScreenKind.TEMPLATE: 2,
            ScreenKind.KEYBOARD: 3,
        }
        self.assertEqual(KIND_TO_FOLDER_ID, expected)

    def test_mapping_is_the_inverse_of_folder_id_to_kind(self) -> None:
        for kind_value, folder_id in KIND_TO_FOLDER_ID.items():
            with self.subTest(kind=kind_value):
                self.assertEqual(FOLDER_ID_TO_KIND[folder_id], kind_value)

    def test_unknown_kind_is_not_creatable(self) -> None:
        with self.assertRaises(HmiprojProjectError):
            build_minimal_screen_data("unknown", "x")


class TestMinimalScreenData(unittest.TestCase):
    def test_normal_shape_roundtrips(self) -> None:
        blob = build_minimal_screen_data("normal", "画面", qt_major=4)
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual(
            [prop.key for prop in props],
            ["zMaxValue", "zMinValue", "templateIds", "showTemplate"],
        )
        self.assertEqual(props[0].qtype, QT_TYPE_DOUBLE)
        self.assertEqual(props[2].value, [])
        self.assertEqual(props[3].value, True)
        self.assertEqual(parse_property_stream(blob, qt_major=4), props)

    def test_popup_shape_roundtrips_with_title(self) -> None:
        blob = build_minimal_screen_data("popup", "验收_弹出", qt_major=4)
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual(
            [prop.key for prop in props],
            ["zMaxValue", "zMinValue", "sceneRect", "isModal", "title"],
        )
        self.assertEqual(props[2].value, (0.0, 0.0, 768.0, 384.0))
        self.assertEqual(props[3].value, False)
        self.assertEqual(props[4].value, "验收_弹出")

    def test_template_shape_is_the_70_byte_vendor_shape(self) -> None:
        blob = build_minimal_screen_data("template", "验收_模板", qt_major=4)
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual([prop.key for prop in props], ["zMaxValue", "zMinValue"])
        self.assertEqual(len(blob), 70)
        # The z bounds match the vendor demo template whose shape survived the
        # Phase 12a ITP acceptance.
        self.assertEqual(props[0].value, -127521.0)
        self.assertEqual(props[1].value, -127535.0)

    def test_plain_kinds_only_carry_z_bounds(self) -> None:
        for kind in ("screen_in_screen", "keyboard"):
            with self.subTest(kind=kind):
                blob = build_minimal_screen_data(kind, "x", qt_major=4)
                props = parse_property_stream(blob, qt_major=4)
                self.assertEqual([prop.key for prop in props], ["zMaxValue", "zMinValue"])
                self.assertEqual(len(blob), 70)


class TestIdAllocation(unittest.TestCase):
    def test_positive_ids_start_after_the_segment_max(self) -> None:
        self.assertEqual(next_positive_screen_list_id(None), 1)
        self.assertEqual(next_positive_screen_list_id(0), 1)
        self.assertEqual(next_positive_screen_list_id(1), 2)
        self.assertEqual(next_positive_screen_list_id(39998), 39999)

    def test_positive_ids_refuse_the_system_range(self) -> None:
        for current_max in (39999, 40000):
            with self.subTest(current_max=current_max):
                with self.assertRaises(HmiprojProjectError):
                    next_positive_screen_list_id(current_max)

    def test_template_ids_decrement_from_40001(self) -> None:
        self.assertEqual(next_template_screen_list_id(None), -40001)
        self.assertEqual(next_template_screen_list_id(-40001), -40002)
        self.assertEqual(next_template_screen_list_id(-40010), -40011)


class TestCreateScreenValidation(unittest.TestCase):
    def test_unknown_kind_fails_before_any_database_access(self) -> None:
        codec = _ScriptedCodec([])
        project = HmiprojProject(codec=codec, path=Path("nowhere.hmiproj"))
        with self.assertRaises(HmiprojProjectError) as ctx:
            project.create_screen("bogus", "x")
        self.assertIn("unknown screen kind", str(ctx.exception))
        self.assertEqual(codec.queries, [])
        self.assertEqual(codec.write_calls, [])

    def test_missing_screen_folder_fails_before_writes(self) -> None:
        # First (and only) query: COUNT(*) for the ScreenFolder row -> 0.
        codec = _ScriptedCodec([[["0"]]])
        project = HmiprojProject(codec=codec, path=Path("nowhere.hmiproj"))
        with self.assertRaises(HmiprojProjectError) as ctx:
            project.create_screen("keyboard", "x")
        self.assertIn("ScreenFolder.Id=3", str(ctx.exception))
        self.assertEqual(len(codec.queries), 1)
        self.assertEqual(codec.write_calls, [])

    def test_register_popup_preinit_rejects_non_popup_before_db_access(self) -> None:
        codec = _ScriptedCodec([])
        project = HmiprojProject(codec=codec, path=Path("nowhere.hmiproj"))
        with self.assertRaises(HmiprojProjectError) as ctx:
            project.create_screen("normal", "x", register_popup_preinit=True)
        self.assertIn("only applies to popup screens", str(ctx.exception))
        self.assertEqual(codec.queries, [])
        self.assertEqual(codec.write_calls, [])

    def test_create_screen_popup_calls_register_popup_preinit(self) -> None:
        tmp_root = Path(tempfile.mkdtemp(prefix="itpeasy_p18_"))
        try:
            nested = tmp_root / "_acceptance_create" / "itpeasy_test1"
            nested.mkdir(parents=True)
            (nested / "runtime.ini").write_bytes(SAMPLE_INI)
            codec = _ScriptedCodec(
                [
                    [["1"]],
                    [["1", "Popup Screens"]],
                    [],
                    [],
                    [["1"]],
                ]
            )
            project = HmiprojProject(codec=codec, path=nested / "copy.hmiproj")
            new_id = project.create_screen("popup", "弹窗", register_popup_preinit=True)
            self.assertEqual(new_id, 2)
            self.assertEqual(len(codec.write_calls), 1)
            raw = (nested / "runtime.ini").read_bytes()
            self.assertIn(b"PreInitPopupList=40000, 40001, 2\r\n", raw)
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)


class TestRegisterPopupPreinit(unittest.TestCase):
    def _scratch_dir(self, name: str, ini: bytes = SAMPLE_INI) -> Path:
        directory = Path(tempfile.mkdtemp(prefix="itpeasy_p13_")) / name
        directory.mkdir()
        (directory / "runtime.ini").write_bytes(ini)
        return directory

    def test_appends_id_to_existing_list(self) -> None:
        directory = self._scratch_dir("_acceptance_test")
        register_popup_preinit(directory, 40002)
        raw = (directory / "runtime.ini").read_bytes()
        self.assertIn(b"PreInitPopupList=40000, 40001, 40002\r\n", raw)
        # Every other byte survives: the changed line is the only difference.
        self.assertEqual(
            raw.replace(b"40000, 40001, 40002", b"40000, 40001"),
            SAMPLE_INI,
        )

    def test_appending_an_existing_id_is_a_noop(self) -> None:
        directory = self._scratch_dir("_acceptance_test")
        register_popup_preinit(directory, 40001)
        self.assertEqual((directory / "runtime.ini").read_bytes(), SAMPLE_INI)

    def test_inserts_line_when_key_is_absent(self) -> None:
        ini = b"[General]\r\nScreenList=1\r\n\r\n[ScreenSaver]\r\n"
        directory = self._scratch_dir("_scratch_test", ini)
        register_popup_preinit(directory, 40002)
        self.assertIn(
            b"[General]\r\nScreenList=1\r\nPreInitPopupList=40002\r\n\r\n[ScreenSaver]\r\n",
            (directory / "runtime.ini").read_bytes(),
        )

    def test_requires_general_section(self) -> None:
        directory = self._scratch_dir("_scratch_test", b"[ScreenSaver]\r\n")
        with self.assertRaises(HmiprojProjectError):
            register_popup_preinit(directory, 40002)

    def test_refuses_plain_directories(self) -> None:
        directory = self._scratch_dir("itpeasy_test1")
        with self.assertRaises(HmiprojProjectError) as ctx:
            register_popup_preinit(directory, 40002)
        self.assertIn("_acceptance_", str(ctx.exception))

    def test_refuses_protected_directories(self) -> None:
        directory = self._scratch_dir("_scratch_test")
        with patch.object(hmiproj_project, "PROTECTED_WRITE_DIRS", (directory.parent,)):
            with self.assertRaises(HmiprojProjectError) as ctx:
                register_popup_preinit(directory, 40002)
        self.assertIn("protected directory", str(ctx.exception))

    def test_refuses_missing_runtime_ini(self) -> None:
        directory = Path(tempfile.mkdtemp(prefix="itpeasy_p13_")) / "_scratch_empty"
        directory.mkdir()
        with self.assertRaises(HmiprojProjectError):
            register_popup_preinit(directory, 40002)

    def test_accepts_nested_acceptance_project_subdir(self) -> None:
        tmp_root = Path(tempfile.mkdtemp(prefix="itpeasy_p18_"))
        try:
            nested = tmp_root / "_acceptance_nested" / "itpeasy_test1"
            nested.mkdir(parents=True)
            (nested / "runtime.ini").write_bytes(SAMPLE_INI)
            register_popup_preinit(nested, 2)
            raw = (nested / "runtime.ini").read_bytes()
            self.assertIn(b"PreInitPopupList=40000, 40001, 2\r\n", raw)
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, the vendor sqlite3.dll, and the sample project"
)
class TestCreateScreenOnCopy(unittest.TestCase):
    def setUp(self) -> None:
        self.codec = NativeSqliteCodec()
        self.workdir = Path(tempfile.mkdtemp(prefix="itpeasy_p13_"))
        self.out = self.workdir / "copy.hmiproj"
        shutil.copy2(SAMPLE_PROJECT, self.out)
        self.source_sha256_before = _sha256(SAMPLE_PROJECT)
        self.project = HmiprojProject(codec=self.codec, path=self.out)

    def tearDown(self) -> None:
        shutil.rmtree(self.workdir, ignore_errors=True)

    def _row(self, screen_list_id: int) -> tuple[str | None, str | None, str | None]:
        rows = self.codec.query(
            self.out,
            'SELECT Name, FolderId, length(Data) FROM "ScreenList" '
            f"WHERE Id = {screen_list_id}",
        )
        self.assertTrue(rows, f"ScreenList.Id={screen_list_id} missing")
        return rows[0]

    def _data_hex(self, screen_list_id: int) -> str:
        rows = self.codec.query(
            self.out, f'SELECT hex(Data) FROM "ScreenList" WHERE Id = {screen_list_id}'
        )
        return rows[0][0] or ""

    def test_create_each_kind_on_copy(self) -> None:
        rows_before = self.codec.query(self.out, 'SELECT COUNT(*) FROM "ScreenList"')[0][0]
        sequence_before = dict(
            (row[0], row[1])
            for row in self.codec.query(self.out, "SELECT name, seq FROM sqlite_sequence")
        )

        created = {}
        for kind, name in CREATION_ORDER:
            created[kind] = self.project.create_screen(kind, name)

        self.assertEqual(
            created,
            {
                "normal": 2,
                "screen_in_screen": 3,
                "popup": 4,
                "template": -40001,
                "keyboard": 5,
            },
        )

        folder_by_kind = {
            "normal": -1,
            "screen_in_screen": 0,
            "popup": 1,
            "template": 2,
            "keyboard": 3,
        }
        name_by_kind = dict(CREATION_ORDER)
        for kind, screen_list_id in created.items():
            name, folder_id, data_length = self._row(screen_list_id)
            with self.subTest(kind=kind, id=screen_list_id):
                self.assertEqual(name, name_by_kind[kind])
                self.assertEqual(int(folder_id), folder_by_kind[kind])
                self.assertGreater(int(data_length), 0)
                blob = bytes.fromhex(self._data_hex(screen_list_id))
                self.assertTrue(parse_property_stream(blob, qt_major=4))

        records = {
            record.screen_list_id: record for record in self.project.list_screens()
        }
        for kind, screen_list_id in created.items():
            record = records[screen_list_id]
            with self.subTest(kind=kind):
                self.assertEqual(record.kind, ScreenKind(kind))
                self.assertTrue(record.visible)

        # Copy semantics: the first visible same-kind row's Data is reused.
        self.assertEqual(self._data_hex(2), self._data_hex(1))
        self.assertEqual(self._data_hex(4), self._data_hex(40000))

        rows_after = self.codec.query(self.out, 'SELECT COUNT(*) FROM "ScreenList"')[0][0]
        self.assertEqual(int(rows_after), int(rows_before) + 5)
        # Explicit-id inserts must not move the screens' own AUTOINCREMENT
        # sequences; TableTrigger's seq does grow because the
        # trigger_Screenlist_* triggers write their audit rows (expected).
        sequence_after = dict(
            (row[0], row[1])
            for row in self.codec.query(self.out, "SELECT name, seq FROM sqlite_sequence")
        )
        for table_name in ("ScreenList", "Screen", "function"):
            if table_name in sequence_before:
                self.assertEqual(sequence_after.get(table_name), sequence_before[table_name])
        self.assertEqual(
            self.codec.query(self.out, "PRAGMA integrity_check")[0][0], "ok"
        )
        self.assertTrue(is_encrypted(self.out.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), self.source_sha256_before)

    def test_create_screen_twice_allocates_ids(self) -> None:
        first = self.project.create_screen("normal", "第二画面")
        second = self.project.create_screen("normal", "第三画面")
        self.assertEqual(first, 2)
        self.assertEqual(second, 3)

        template_first = self.project.create_screen("template", "模板甲")
        template_second = self.project.create_screen("template", "模板乙")
        self.assertEqual(template_first, -40001)
        self.assertEqual(template_second, -40002)

        self.assertEqual(
            self.codec.query(self.out, "PRAGMA integrity_check")[0][0], "ok"
        )

    def test_bind_template_updates_template_ids(self) -> None:
        # The new normal screen copies 画面_1's 228-byte Data (templateIds=[]).
        screen_id = self.project.create_screen("normal", "绑定画面")
        before = bytes.fromhex(self._data_hex(screen_id))
        props_before = parse_property_stream(before, qt_major=4)

        self.project.bind_template(screen_id, -40001)

        after = bytes.fromhex(self._data_hex(screen_id))
        props_after = parse_property_stream(after, qt_major=4)
        self.assertEqual(len(props_after), len(props_before))
        for before_prop, after_prop in zip(props_before, props_after):
            if before_prop.key == "templateIds":
                self.assertEqual(after_prop.value, ["-40001"])
                self.assertEqual(after_prop.qtype, before_prop.qtype)
            else:
                self.assertEqual(after_prop, before_prop)

        # Binding again is a no-op.
        self.project.bind_template(screen_id, -40001)
        self.assertEqual(bytes.fromhex(self._data_hex(screen_id)), after)
        self.assertEqual(
            self.codec.query(self.out, "PRAGMA integrity_check")[0][0], "ok"
        )

    def test_bind_template_appends_missing_property(self) -> None:
        # The minimal 70-byte normal shape carries no templateIds property.
        screen_id = self.project.create_screen("keyboard", "键面")
        self.project.bind_template(screen_id, -40001)
        blob = bytes.fromhex(self._data_hex(screen_id))
        props = parse_property_stream(blob, qt_major=4)
        self.assertEqual(props[-1].key, "templateIds")
        self.assertEqual(props[-1].value, ["-40001"])
        # Everything before the appended property is unchanged.
        rebuilt = parse_property_stream(blob, qt_major=4)
        self.assertEqual(
            [prop.key for prop in rebuilt], ["zMaxValue", "zMinValue", "templateIds"]
        )
        self.assertEqual(
            self.codec.query(self.out, "PRAGMA integrity_check")[0][0], "ok"
        )

    def test_create_popup_with_register_popup_preinit_on_copy(self) -> None:
        copy_dir = self.workdir / "_scratch_p18_copy" / "itpeasy_test1"
        copy_dir.mkdir(parents=True)
        copy_hmiproj = copy_dir / "itpeasy_test1.hmiproj"
        shutil.copy2(SAMPLE_PROJECT, copy_hmiproj)
        shutil.copy2(SAMPLE_PROJECT.parent / "runtime.ini", copy_dir / "runtime.ini")

        project = HmiprojProject(codec=self.codec, path=copy_hmiproj)
        popup_id = project.create_screen(
            "popup",
            "验收弹窗",
            data=build_minimal_screen_data("popup", "验收弹窗"),
            register_popup_preinit=True,
        )
        self.assertEqual(popup_id, 2)
        rows = self.codec.query(
            copy_hmiproj,
            f'SELECT Name, FolderId FROM "ScreenList" WHERE Id = {popup_id}',
        )
        self.assertEqual(rows, [["验收弹窗", "1"]])
        ini_text = (copy_dir / "runtime.ini").read_text(encoding="utf-8")
        self.assertIn("PreInitPopupList=40000, 40001, 2", ini_text)
        self.assertEqual(
            self.codec.query(copy_hmiproj, "PRAGMA integrity_check")[0][0], "ok"
        )
        self.assertTrue(is_encrypted(copy_hmiproj.read_bytes()[:16]))
        self.assertEqual(_sha256(SAMPLE_PROJECT), self.source_sha256_before)


if __name__ == "__main__":
    unittest.main()
