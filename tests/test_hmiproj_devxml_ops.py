"""Field-workflow regressions: DevXml auto-import, delete_control, BitButton modes, rebuild gate."""

from __future__ import annotations

from contextlib import closing, contextmanager
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from itpeasy.app.file_ops import import_plc_point_table, rebuild_hmiproj_spec
from itpeasy.backend.file.append import append_to_hmiproj
from itpeasy.backend.file.patch import (
    HmiprojPatchError,
    apply_hmiproj_patch,
)
from itpeasy.dsl.point_table import parse_point_table
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

RAW_DRIVER = "EIPTagsAccess"
RAW_CONN_NAME = "标签通讯_301_1"
TAG_GROUP_ID = 301
TAGS_TREE = bytes.fromhex(
    "0121000000010000000000000000000401010867726f757049640001042d010000"
)


def _widget_data(
    *,
    text: str = "按钮",
    tag_id: int = -1,
    write_tag_mode: int | None = None,
) -> bytes:
    props = [
        WidgetProperty("section", 10, 0, "AbstractItem"),
        WidgetProperty("pos", 26, 0, (10.0, 20.0)),
        WidgetProperty("text", 10, 0, text),
        WidgetProperty("tagId", 2, 0, tag_id),
    ]
    if write_tag_mode is not None:
        props.append(WidgetProperty("writeTagMode", 2, 0, write_tag_mode))
        props.append(WidgetProperty("animated", 1, 0, False))
    props.append(WidgetProperty("section", 10, 0, "WidgetItemAnimation"))
    return encode_property_stream(props, qt_major=4)


def _devxml_text() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
<Symbolconfiguration xmlns="http://www.3s-software.com/schemas/Symbolconfiguration.xsd">
  <TypeList>
    <TypeSimple name="T_BOOL" size="1" iecname="BOOL" typeclass="Bool" />
    <TypeSimple name="T_INT" size="2" iecname="INT" typeclass="Int" />
    <TypeSimple name="T_LREAL" size="8" iecname="LREAL" typeclass="LReal" />
    <TypeUserDef name="T_Motor" size="9" iecname="ST_MOTOR" typeclass="Userdef" pouclass="STRUCTURE">
      <UserDefElement name="run" iecname="run" type="T_BOOL" access="readwrite" byteoffset="0" />
      <UserDefElement name="speed" iecname="speed" type="T_LREAL" access="readwrite" byteoffset="8" />
    </TypeUserDef>
    <TypeArray name="T_ARRAY__1__2__OF_T_Motor" size="18" iecname="ARRAY [1..2] OF ST_MOTOR"
               typeclass="Array" basetype="T_Motor" />
  </TypeList>
  <NodeList>
    <Node name="Application">
      <Node name="g_Motor">
        <Node name="astMotor" type="T_ARRAY__1__2__OF_T_Motor" access="readwrite">
          <Comment>电机符号</Comment>
        </Node>
        <Node name="count" type="T_INT" access="readwrite" />
      </Node>
    </Node>
  </NodeList>
</Symbolconfiguration>
"""


_SCHEMA = """
CREATE TABLE "ScreenFolder" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);
CREATE TABLE "ScreenList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, "Data" BLOB,
    "FolderId" INTEGER, "Password" BLOB);
CREATE TABLE "Screen" ("Id" INTEGER PRIMARY KEY, "ScreenId" INTEGER, "Name" TEXT,
    "ClassName" TEXT, "Data" BLOB);
CREATE TABLE "Connections" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, "Driver" TEXT,
    "Data" BLOB, "TagsTree" BLOB);
CREATE TABLE "TagList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);
CREATE TABLE "Cycles" ("Id" INTEGER PRIMARY KEY, "CycleTime" INTEGER,
    "CycleUnit" INTEGER, "Name" TEXT, "Comment" TEXT, "SortId" REAL);
CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, "ConnectionId" INTEGER,
    "DataType" INTEGER, "Length" INTEGER, "ArrayCount" INTEGER, "Address" TEXT,
    "AcquisitionCycleId" INTEGER, "AcquisitionMode" INTEGER, "DataLogId" INTEGER,
    "LoggingCycleId" INTEGER, "LoggingAcquisitionMode" INTEGER, "UpperLimit" TEXT,
    "UpperLimitAlarm" TEXT, "LowerLimit" TEXT, "LowerLimitAlarm" TEXT,
    "LinearScaling" INTEGER, "UpperPLCScalingValue" INTEGER,
    "LowerPLCScalingValue" INTEGER, "UpperHMIScalingValue" INTEGER,
    "LowerHMIScalingValue" INTEGER, "StartValue" TEXT, "Retain" INTEGER,
    "Driver" TEXT, "GroupId" INTEGER, "Comment" TEXT, "SortId" REAL,
    "IndexTagId" INTEGER, "IsSwapHLByte" INTEGER, "StructId" INTEGER,
    "EnableOperationRecord" INTEGER);
CREATE TABLE "Tags_Array" ("Id" INTEGER, "Name" TEXT, "PId" INTEGER);
CREATE TABLE "i18n" ("Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ClassName" TEXT,
    "RefId" TEXT, "propName" TEXT, "i18n_1" TEXT, "i18n_2" TEXT, "i18n_3" TEXT);
CREATE TABLE "function" ("Id" INTEGER PRIMARY KEY AUTOINCREMENT, "TableId" INTEGER,
    "Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT);
"""


class _PlainCodec:
    """Plain SQLite codec double for working-copy and bridge-style APIs."""

    @contextmanager
    def open_working_db(
        self,
        src: Path,
        *,
        out: Path | None = None,
        force: bool = False,
        write: bool = False,
    ):
        del force
        src_path = Path(src)
        with tempfile.TemporaryDirectory(prefix="itpeasy_devxml_plain_") as tmp:
            work = Path(tmp) / "work.db"
            shutil.copy2(src_path, work)
            con = sqlite3.connect(str(work))
            try:
                yield con
                if write:
                    con.commit()
            except BaseException:
                con.close()
                raise
            else:
                con.close()
                if write:
                    if out is None:
                        raise RuntimeError("write requires out")
                    os.replace(work, Path(out))

    @staticmethod
    def _query_rows(path: Path, sql: str) -> list[list[str | None]]:
        con = sqlite3.connect(str(path))
        try:
            rows = con.execute(sql).fetchall()
        finally:
            con.close()
        return [[None if value is None else str(value) for value in row] for row in rows]

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        return self._query_rows(Path(path), sql)

    def query_many(self, path: Path, statements: list[str]) -> list[list[list[str | None]]]:
        return [self._query_rows(Path(path), statement) for statement in statements]

    def _execute(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict:
        del read_only, continue_on_error
        con = sqlite3.connect(str(db_path))
        con.isolation_level = None
        try:
            for statement in statements:
                con.execute(statement)
        except sqlite3.Error as exc:
            try:
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return {"ok": False, "error": str(exc), "results": []}
        finally:
            con.close()
        return {"ok": True, "results": []}


def _seed_project(root: Path, *, empty_extra_screen: bool = False) -> Path:
    project_dir = root / "proj"
    project_dir.mkdir(parents=True)
    (project_dir / "images").mkdir()
    devxml = project_dir / "DevXml"
    devxml.mkdir()
    (devxml / "6.xml").write_text(_devxml_text(), encoding="utf-8")
    path = project_dir / "demo.hmiproj"
    con = sqlite3.connect(str(path))
    try:
        con.executescript(_SCHEMA)
        con.executemany(
            'INSERT INTO "ScreenFolder"("Id","Name") VALUES (?,?)',
            [
                (-1, "<Undefined>"),
                (0, "Screen in Screens"),
                (1, "Popup Screens"),
                (2, "Templates"),
                (3, "Keyboard Screens"),
            ],
        )
        screen_rows = [
            (
                1,
                "画面_1",
                encode_property_stream(
                    [WidgetProperty("zMaxValue", 6, 0, 10.0)], qt_major=4
                ),
                -1,
                None,
            ),
        ]
        if empty_extra_screen:
            screen_rows.append(
                (
                    2,
                    "空画面",
                    encode_property_stream(
                        [WidgetProperty("zMaxValue", 6, 0, 10.0)], qt_major=4
                    ),
                    -1,
                    None,
                )
            )
        con.executemany(
            'INSERT INTO "ScreenList"("Id","Name","Data","FolderId","Password") VALUES (?,?,?,?,?)',
            screen_rows,
        )
        con.executemany(
            'INSERT INTO "Screen"("Id","ScreenId","Name","ClassName","Data") VALUES (?,?,?,?,?)',
            [
                (
                    10,
                    1,
                    "toggle_btn",
                    "BitButton",
                    _widget_data(text="切换", tag_id=-1, write_tag_mode=2),
                ),
                (
                    11,
                    1,
                    "moment_btn",
                    "BitButton",
                    _widget_data(text="点动", tag_id=-1, write_tag_mode=3),
                ),
                (
                    12,
                    1,
                    "nav_btn",
                    "BitButton",
                    _widget_data(text="切页", tag_id=-1, write_tag_mode=5),
                ),
            ],
        )
        con.executemany(
            'INSERT INTO "Connections"("Id","Name","Driver","Data","TagsTree") VALUES (?,?,?,?,?)',
            [(6, RAW_CONN_NAME, RAW_DRIVER, None, TAGS_TREE)],
        )
        con.executemany(
            'INSERT INTO "TagList"("Id","Name") VALUES (?,?)',
            [(1, "系统变量"), (2, "变量组_2"), (TAG_GROUP_ID, "标签变量组_301")],
        )
        con.execute(
            'INSERT INTO "Cycles"("Id","CycleTime","CycleUnit","Name","Comment","SortId") '
            "VALUES (3, 1, 1, '1s', '', 3.0)"
        )
        con.execute(
            'INSERT INTO "Tags"("Id","Name","ConnectionId","DataType","Length","ArrayCount",'
            '"Address","Driver","GroupId","SortId") VALUES (5,?,?,?,?,?,?,?,?,?)',
            (
                "Application.Existing.Run",
                6,
                9,
                1,
                1,
                "BOOL",
                RAW_DRIVER,
                TAG_GROUP_ID,
                5.0,
            ),
        )
        con.executemany(
            'INSERT INTO "Tags_Array"("Id","Name","PId") VALUES (?,?,?)',
            [(-1, "<Undefined>", -1)],
        )
        con.executemany(
            'INSERT INTO "i18n"("ClassName","RefId","propName","i18n_2") VALUES (?,?,?,?)',
            [
                ("ScreenScene", "10", "text", "切换"),
                ("ScreenScene", "11", "text", "点动"),
                ("ScreenScene", "12", "text", "切页"),
            ],
        )
        con.executemany(
            'INSERT INTO "function"("TableId","Sender","Signal","Slot","Args") VALUES (?,?,?,?,?)',
            [
                (1, 10, "clicked()", "SetValue", "(Existing#5%1)"),
                (1, 11, "clicked()", "SetValue", "(Existing#5%1)"),
                (1, 12, "clicked()", "ActivateScreen", "(画面_1#1%2)"),
            ],
        )
        con.commit()
    finally:
        con.close()
    return path


def _props(blob: bytes) -> list[WidgetProperty]:
    return parse_property_stream(bytes(blob), qt_major=4)


class TestDevXmlPatchBinding(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_devxml_patch_")
        self.root = Path(self._tmp.name)
        self.src = _seed_project(self.root)
        self.out = self.root / "patched.hmiproj"
        self.codec = _PlainCodec()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_bind_imports_missing_devxml_symbol_and_keeps_toggle_mode(self) -> None:
        result = apply_hmiproj_patch(
            self.src,
            self.out,
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "toggle_btn",
                    "tag": "Application.g_Motor.astMotor[1].run",
                }
            ],
            codec=self.codec,
        )
        self.assertTrue(result.audit.passed)
        row = result.operations[0]
        self.assertIn("DevXml", row.summary)
        with closing(sqlite3.connect(str(self.out))) as con:
            tag = con.execute(
                'SELECT Id, Name, ConnectionId, DataType, Length, Address, Driver, GroupId '
                'FROM "Tags" WHERE Name=?',
                ("Application.g_Motor.astMotor[1].run",),
            ).fetchone()
            self.assertIsNotNone(tag)
            self.assertEqual(tag[2:], (6, 9, 1, "BOOL", RAW_DRIVER, TAG_GROUP_ID))
            blob = con.execute('SELECT Data FROM "Screen" WHERE Id=10').fetchone()[0]
        props = {prop.key: prop.value for prop in _props(blob)}
        self.assertEqual(props["tagId"], tag[0])
        self.assertEqual(props["writeTagMode"], 2)

    def test_explicit_write_tag_mode_switches_existing_button(self) -> None:
        result = apply_hmiproj_patch(
            self.src,
            self.out,
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "toggle_btn",
                    "tag": "Application.Existing.Run",
                    "write_tag_mode": 3,
                },
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "moment_btn",
                    "tag": "Application.Existing.Run",
                    "writeTagMode": 2,
                },
            ],
            codec=self.codec,
        )
        self.assertTrue(result.audit.passed)
        with closing(sqlite3.connect(str(self.out))) as con:
            toggle = _props(con.execute('SELECT Data FROM "Screen" WHERE Id=10').fetchone()[0])
            moment = _props(con.execute('SELECT Data FROM "Screen" WHERE Id=11').fetchone()[0])
        self.assertEqual({p.key: p.value for p in toggle}["writeTagMode"], 3)
        self.assertEqual({p.key: p.value for p in moment}["writeTagMode"], 2)

    def test_navigation_mode_still_rejected_without_explicit_switch(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                self.out,
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "nav_btn",
                        "tag": "Application.Existing.Run",
                    }
                ],
                codec=self.codec,
            )

    def test_delete_control_removes_widget_events_i18n_and_passes_audit(self) -> None:
        result = apply_hmiproj_patch(
            self.src,
            self.out,
            [
                {
                    "op": "delete_control",
                    "screen": "画面_1",
                    "control": "toggle_btn",
                }
            ],
            codec=self.codec,
        )
        self.assertTrue(result.audit.passed)
        op = result.operations[0]
        self.assertEqual(op.touched_tables, ("Screen", "function", "i18n"))
        with closing(sqlite3.connect(str(self.out))) as con:
            self.assertIsNone(con.execute('SELECT 1 FROM "Screen" WHERE Id=10').fetchone())
            self.assertEqual(
                con.execute('SELECT COUNT(*) FROM "i18n" WHERE RefId=\'10\'').fetchone()[0],
                0,
            )
            self.assertEqual(
                con.execute('SELECT COUNT(*) FROM "function" WHERE Sender=10').fetchone()[0],
                0,
            )
            self.assertIsNotNone(con.execute('SELECT 1 FROM "Screen" WHERE Id=11').fetchone())


class TestPointTableSymbolicDuplicates(unittest.TestCase):
    def test_multiple_boolean_symbolic_tags_are_not_duplicate_addresses(self) -> None:
        parsed = parse_point_table(
            {
                "connections": [],
                "points": [
                    {"name": "RunA", "connection": RAW_CONN_NAME, "type": "Bit", "address": "BOOL"},
                    {"name": "RunB", "connection": RAW_CONN_NAME, "type": "Bit", "address": "BOOL"},
                    {"name": "Level", "connection": RAW_CONN_NAME, "type": "Double", "address": "LREAL"},
                ],
            },
            existing_connections={RAW_CONN_NAME: RAW_DRIVER},
        )
        self.assertEqual([tag["name"] for tag in parsed.tags], ["RunA", "RunB", "Level"])
        self.assertEqual([tag["address"] for tag in parsed.tags], ["BOOL", "BOOL", "LREAL"])

    def test_apply_hmiproj_writes_multiple_symbolic_tags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_devxml_points_") as tmp:
            root = Path(tmp)
            src = _seed_project(root)
            out = root / "out.hmiproj"
            csv_text = (
                "name,connection,address,type\n"
                f"RunA,{RAW_CONN_NAME},BOOL,Bit\n"
                f"RunB,{RAW_CONN_NAME},BOOL,Bit\n"
                f"Level,{RAW_CONN_NAME},LREAL,Double\n"
            )
            with mock.patch(
                "itpeasy.app.file_ops.check_itp_open",
                return_value=(None, None),
            ):
                payload = import_plc_point_table(
                    csv_text,
                    mode="apply_hmiproj",
                    format="csv",
                    project_path=src,
                    out_path=out,
                    force=True,
                    codec=_PlainCodec(),
                )
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["tags_written"], 3)
            with closing(sqlite3.connect(str(out))) as con:
                rows = con.execute(
                    'SELECT Name, DataType, Length, Address, ConnectionId FROM "Tags" '
                    "WHERE Name IN ('RunA','RunB','Level') ORDER BY Name"
                ).fetchall()
            self.assertEqual(
                rows,
                [
                    ("Level", 8, 8, "LREAL", 6),
                    ("RunA", 9, 1, "BOOL", 6),
                    ("RunB", 9, 1, "BOOL", 6),
                ],
            )


class TestAppendDevXmlImport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_devxml_append_")
        self.root = Path(self._tmp.name)
        self.base = _seed_project(self.root)
        self.codec = _PlainCodec()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_append_widget_binding_imports_devxml_tag(self) -> None:
        payload = append_to_hmiproj(
            self.base,
            self.root / "out",
            action="widgets",
            target="画面_1",
            widgets=[
                {
                    "type": "bit_button",
                    "name": "new_btn",
                    "x": 20,
                    "y": 80,
                    "width": 120,
                    "height": 42,
                    "text": "新按钮",
                }
            ],
            bindings=[
                {
                    "widget": "new_btn",
                    "tag": "Application.g_Motor.astMotor[2].speed",
                }
            ],
            codec=self.codec,
        )
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["audit"]["passed"])
        self.assertIn(
            "Application.g_Motor.astMotor[2].speed", payload["tags_imported"]
        )
        with closing(sqlite3.connect(str(payload["out_project"]))) as con:
            tag_id = con.execute(
                'SELECT Id FROM "Tags" WHERE Name=?',
                ("Application.g_Motor.astMotor[2].speed",),
            ).fetchone()[0]
            new_id = payload["widget_ids"][0]
            blob = con.execute('SELECT Data FROM "Screen" WHERE Id=?', (new_id,)).fetchone()[0]
            props = {prop.key: prop.value for prop in _props(blob)}
            self.assertEqual(props["tagId"], tag_id)


class TestRebuildEmptyPreservedScreen(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_rebuild_empty_")
        self.root = Path(self._tmp.name)
        self.src = _seed_project(self.root, empty_extra_screen=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_source_mode_allows_existing_empty_screen(self) -> None:
        spec = {
            "dsl_version": "1.1",
            "project_name": "demo",
            "screens": [
                {"screen_name": "画面_1", "screen_id": 1, "widgets": [{"type": "header", "text": "x"}]},
                {"screen_name": "空画面", "screen_id": 2, "widgets": []},
            ],
        }
        fake_result = mock.Mock()
        fake_result.integrity_ok = True
        fake_result.still_encrypted = True
        fake_result.out_project = self.root / "out" / "demo.hmiproj"
        fake_result.to_dict.return_value = {
            "out_project": str(self.root / "out" / "demo.hmiproj"),
            "warnings": [],
        }
        with mock.patch(
            "itpeasy.app.file_ops.rebuild_from_spec", return_value=fake_result
        ) as mocked, mock.patch(
            "itpeasy.app.file_ops.check_itp_open", return_value=(None, None)
        ), mock.patch(
            "itpeasy.app.file_ops.read_project_device", side_effect=RuntimeError("skip")
        ):
            payload = rebuild_hmiproj_spec(
                spec,
                self.root / "out",
                source_project=self.src,
                codec=_PlainCodec(),
            )
        mocked.assert_called_once()
        self.assertTrue(payload["ok"])

    def test_source_mode_still_rejects_new_empty_screen(self) -> None:
        spec = {
            "dsl_version": "1.1",
            "project_name": "demo",
            "screens": [
                {"screen_name": "画面_1", "screen_id": 1, "widgets": [{"type": "header", "text": "x"}]},
                {"screen_name": "不存在的新空画面", "widgets": []},
            ],
        }
        with mock.patch(
            "itpeasy.app.file_ops.rebuild_from_spec"
        ), mock.patch(
            "itpeasy.app.file_ops.check_itp_open", return_value=(None, None)
        ):
            with self.assertRaises(ValueError) as ctx:
                rebuild_hmiproj_spec(
                    spec,
                    self.root / "out",
                    source_project=self.src,
                    codec=_PlainCodec(),
                )
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
