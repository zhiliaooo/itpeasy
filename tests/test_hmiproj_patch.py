"""Tests for the M2 non-destructive surgical patch engine.

The offline suite runs against temporary plain SQLite databases that mirror the
V1R7C03SPC2 schema and use real Qt4 ``QDataStream`` property blobs.  A fake
working-copy codec exercises the file-level snapshot/readback audit without
needing the vendor DLL; a live integration test uses the installed official
example project when the native 32-bit ``sqlite3.dll`` bridge is available.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest
from unittest import mock

from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.patch import (
    HmiprojPatchError,
    PatchOpResult,
    apply_hmiproj_patch,
    apply_patch_on_connection,
    patch_string_prop,
)
import itpeasy.backend.file.patch as patch_module
from itpeasy.qt.datastream import (
    QBrushValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
    write_qstring,
)

_IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
_I18N_COLUMNS = ", ".join(f"i18n_{index} TEXT" for index in range(1, 33))


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _widget_data(
    *,
    text: str = "控件",
    tag_id: int | None = None,
    pos: tuple[float, float] = (10.0, 20.0),
    write_tag_mode: int | None = None,
    active_screen_id: int | None = None,
    extra: tuple[WidgetProperty, ...] = (),
) -> bytes:
    properties = [
        WidgetProperty("section", 10, 0, "AbstractItem"),
        WidgetProperty("transform", 81, 0, _IDENTITY),
        WidgetProperty("zValue", 6, 0, 1.0),
        WidgetProperty("geometry", 20, 0, (0.0, 0.0, 100.0, 40.0)),
        WidgetProperty("pos", 26, 0, (float(pos[0]), float(pos[1]))),
        WidgetProperty("text", 10, 0, text),
    ]
    if tag_id is not None:
        properties.append(WidgetProperty("tagId", 2, 0, tag_id))
    if write_tag_mode is not None:
        properties.append(WidgetProperty("writeTagMode", 2, 0, write_tag_mode))
    if active_screen_id is not None:
        properties.append(WidgetProperty("activeScreenId", 2, 0, active_screen_id))
    properties.extend(extra)
    properties.append(WidgetProperty("section", 10, 0, "WidgetItemAnimation"))
    return encode_property_stream(properties, qt_major=4)


def _screen_list_data(z_max: float = 10.0, z_min: float = 0.0) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("zMaxValue", 6, 0, float(z_max)),
            WidgetProperty("zMinValue", 6, 0, float(z_min)),
        ],
        qt_major=4,
    )


def _connection_data(
    ip: str, interface: str = "Ethernet", write_count: int = 120
) -> bytes:
    properties = [
        WidgetProperty("writeCount", 2, 0, write_count),
        WidgetProperty("IP_Address", 10, 0, ip),
        WidgetProperty("Interface", 10, 0, interface),
    ]
    body = encode_property_stream(properties, qt_major=4)
    return struct.pack(">I", len(properties)) + body


def _script_data(code: str) -> bytes:
    raw = code.encode("utf-16-be")
    return struct.pack(">I", len(raw)) + raw


_SCHEMA = f"""
CREATE TABLE ScreenList (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, Name TEXT, Data BLOB,
    FolderId INTEGER DEFAULT -1, Password BLOB
);
CREATE TABLE Screen (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, ScreenId INTEGER, Name TEXT,
    ClassName TEXT, Data BLOB
);
CREATE TABLE Tags (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, Name TEXT,
    ConnectionId INTEGER DEFAULT 0, DataType INTEGER DEFAULT 3,
    Length INTEGER DEFAULT 2, ArrayCount INTEGER DEFAULT 1, Address TEXT,
    AcquisitionCycleId INTEGER DEFAULT 3, StartValue TEXT, Comment TEXT
);
CREATE TABLE Tags_Array (Id INTEGER PRIMARY KEY, Name TEXT, PId INTEGER);
CREATE TABLE Connections (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, Name TEXT, Driver TEXT, Data BLOB,
    Interface TEXT, PLCAddress TEXT
);
CREATE TABLE function (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, TableId INTEGER, Sender INTEGER,
    Signal TEXT, Slot TEXT, Args TEXT
);
CREATE TABLE i18n (
    Id INTEGER PRIMARY KEY AUTOINCREMENT, ClassName TEXT, RefId TEXT,
    propName TEXT, {_I18N_COLUMNS}
);
CREATE TABLE ScriptList (
    Id INTEGER PRIMARY KEY, Name TEXT, Param TEXT, Comment TEXT, Data BLOB
);
CREATE TABLE Cycles (
    Id INTEGER PRIMARY KEY, Name TEXT, CycleTime INTEGER, CycleUnit INTEGER
);
CREATE TABLE Alarms (Id INTEGER PRIMARY KEY, Name TEXT, Payload BLOB);
CREATE TABLE Unrelated (Id INTEGER PRIMARY KEY, Name TEXT, Payload BLOB);
"""


def build_fixture(path: Path, *, script_references_speed: bool = False) -> None:
    Path(path).unlink(missing_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.executescript(_SCHEMA)
        con.execute(
            "INSERT INTO ScreenList(Id, Name, Data) VALUES(1, '画面_1', ?)",
            (_screen_list_data(),),
        )
        con.execute(
            "INSERT INTO ScreenList(Id, Name, Data) VALUES(2, '画面_2', ?)",
            (_screen_list_data(),),
        )
        con.execute(
            "INSERT INTO ScreenList(Id, Name, Data) VALUES(3, '画面_3', ?)",
            (_screen_list_data(),),
        )

        screens = [
            (1, 1, "按钮_1", "Button", _widget_data(text="开始")),
            (2, 1, "数值IO域_1", "NumberIOField", _widget_data(text="000000", tag_id=9)),
            (3, 1, "文本域_1", "TextField", _widget_data(text="静态文本")),
            (4, 2, "按钮_2", "Button", _widget_data(text="返回")),
            (
                5,
                2,
                "位按钮_1",
                "BitButton",
                _widget_data(
                    text="启动",
                    tag_id=2,
                    write_tag_mode=5,
                    active_screen_id=-1,
                ),
            ),
            (6, 2, "字符IO域_1", "StringIOField", _widget_data(text="名称", tag_id=3)),
            (7, 2, "位指示灯_1", "BitIndicator", _widget_data(text="灯", tag_id=9)),
            (8, 2, "导航按钮_1", "Button", _widget_data(text="跳转")),
        ]
        con.executemany(
            "INSERT INTO Screen(Id, ScreenId, Name, ClassName, Data) "
            "VALUES(?,?,?,?,?)",
            screens,
        )

        tags = [
            (1, "速度", 1, 3, 2, 1, "LW 0", 3, "", None),
            (2, "启动位", 1, 9, 1, 1, "LB 0", 3, "", None),
            (3, "名称文本", 1, 10, 10, 1, "LW 10", 3, "", None),
            (4, "内部计数", 0, 3, 2, 1, "<No address>", 3, "", None),
            (5, "数组标签", 1, 3, 2, 4, "LW 20", 3, "", None),
            (6, "名称文本2", 1, 10, 10, 1, "LW 30", 3, "", None),
            (7, "备用位", 1, 9, 1, 1, "LB 1", 3, "", None),
        ]
        con.executemany(
            "INSERT INTO Tags(Id, Name, ConnectionId, DataType, Length, "
            "ArrayCount, Address, AcquisitionCycleId, StartValue, Comment) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            tags,
        )
        con.executemany(
            "INSERT INTO Tags_Array(Id, Name, PId) VALUES(?,?,?)",
            [
                ((1 << 16) + 1, "速度[0]", 1),
                ((1 << 16) + 2, "速度[1]", 1),
            ],
        )

        con.executemany(
            "INSERT INTO Connections(Id, Name, Driver, Data, Interface, PLCAddress) "
            "VALUES(?,?,?,?,?,?)",
            [
                (1, "PLC_1", "MODBUS TCP/IP", _connection_data("192.168.1.10"), "Ethernet", "1"),
                (2, "PLC_2", "Inovance H3uModbusTcp", _connection_data("10.0.0.5"), "Ethernet", "10.0.0.5"),
            ],
        )

        con.executemany(
            "INSERT INTO function(Id, TableId, Sender, Signal, Slot, Args) "
            "VALUES(?,?,?,?,?,?)",
            [
                (1, 1, 1, "clicked()", "ActivateScreen", "(画面_2#2%2)"),
                (2, 1, 2, "clicked()", "SetValue", "(速度#1%1)"),
                (3, 1, 2, "clicked()", "InvertBitInTag", "(启动位#2%3,0)"),
                (4, 2, 4, "clicked()", "ActivateScreen", "(画面_1#1%2)"),
                (5, 2, 5, "clicked()", "ActivateScreen", "(画面_1#1%2)"),
                (6, 2, 8, "clicked()", "SetValue", "(名称文本#3%1)"),
            ],
        )

        i18n_rows = [
            (1, 1, "", "开始", None),
            (2, 2, "Speed", "速度", None),
            (3, 4, None, "返回", None),
            (4, 5, None, "启动", None),
            (5, 6, "Name", "名称", None),
            (6, 7, None, "灯", None),
            (7, 8, None, "跳转", None),
        ]
        for row_id, ref_id, en, zh, tw in i18n_rows:
            con.execute(
                "INSERT INTO i18n(Id, ClassName, RefId, propName, i18n_1, i18n_2, i18n_3) "
                "VALUES(?, 'ScreenScene', ?, 'text', ?, ?, ?)",
                (row_id, str(ref_id), en, zh, tw),
            )

        con.execute(
            "INSERT INTO ScriptList(Id, Name, Data) VALUES(1, '脚本_1', ?)",
            (
                _script_data(
                    'var s = SmartTags("速度");'
                    if script_references_speed
                    else "var x = 1;"
                ),
            ),
        )
        con.execute(
            "INSERT INTO ScriptList(Id, Name, Data) VALUES(2, '脚本_2', ?)",
            (_script_data("var y = 2;"),),
        )

        con.executemany(
            "INSERT INTO Cycles(Id, Name) VALUES(?,?)",
            [(-1, "<Undefined>"), (1, "1h"), (3, "1s"), (5, "100ms")],
        )
        con.executemany(
            "INSERT INTO Alarms(Id, Name, Payload) VALUES(?,?,?)",
            [(1, "报警_1", b"\x01\x02\x03"), (2, "报警_2", b"\x04\x05")],
        )
        con.executemany(
            "INSERT INTO Unrelated(Id, Name, Payload) VALUES(?,?,?)",
            [(1, "keep", b"\xaa\xbb"), (2, "keep2", b"\xcc")],
        )
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


@contextmanager
def _open_db(path: Path):
    con = sqlite3.connect(str(path))
    try:
        yield con
    finally:
        con.close()


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _props(blob: bytes) -> list[WidgetProperty]:
    return parse_property_stream(bytes(blob), qt_major=4)


def _encoded_pieces(blob: bytes) -> list[bytes]:
    return [
        encode_property_stream([prop], qt_major=4) for prop in _props(blob)
    ]


def _assert_only_property_changed(
    case: unittest.TestCase, old: bytes, new: bytes, key: str
) -> None:
    old_props = _props(old)
    new_props = _props(new)
    case.assertEqual([prop.key for prop in old_props], [prop.key for prop in new_props])
    old_pieces = _encoded_pieces(old)
    new_pieces = _encoded_pieces(new)
    for position, (old_prop, old_piece, new_piece) in enumerate(
        zip(old_props, old_pieces, new_pieces)
    ):
        if old_prop.key == key:
            continue
        case.assertEqual(
            old_piece,
            new_piece,
            f"property {old_prop.key!r} (index {position}) changed bytes",
        )
    changed_values = [
        old_prop.value
        for old_prop, new_prop in zip(old_props, new_props)
        if old_prop.key == key
    ]
    new_values = [
        new_prop.value
        for old_prop, new_prop in zip(old_props, new_props)
        if old_prop.key == key
    ]
    case.assertNotEqual(changed_values, new_values)


def _assert_string_splice(
    case: unittest.TestCase,
    old_blob: bytes,
    new_blob: bytes,
    old_value: str,
    new_value: str,
) -> None:
    old_payload = write_qstring(old_value)
    new_payload = write_qstring(new_value)
    case.assertIn(old_payload, old_blob)
    position = old_blob.index(old_payload)
    expected = (
        old_blob[:position]
        + new_payload
        + old_blob[position + len(old_payload) :]
    )
    case.assertEqual(new_blob, expected)


def _screen_data(path: Path) -> dict[int, bytes | None]:
    with _open_db(path) as con:
        return {
            int(row_id): bytes(data) if data is not None else None
            for row_id, data in con.execute("SELECT Id, Data FROM Screen")
        }


def _connection_props(blob: bytes) -> list[WidgetProperty]:
    count = struct.unpack_from(">I", bytes(blob), 0)[0]
    properties = _props(bytes(blob)[4:])
    if count != len(properties):
        raise AssertionError(f"connection declares {count} props, parsed {len(properties)}")
    return properties


class _PlainWorkingCodec:
    """Offline double for ``NativeSqliteCodec.open_working_db`` on plain DBs."""

    def __init__(self, tamper=None) -> None:
        self.tamper = tamper

    @contextmanager
    def open_working_db(
        self,
        src: Path,
        *,
        out: Path | None = None,
        force: bool = False,
        write: bool = False,
    ):
        del force  # the engine validates the real output target up front
        src_path = Path(src)
        with tempfile.TemporaryDirectory(prefix="itpeasy_m2_plain_") as tmp:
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
                        raise RuntimeError("fake codec write requires out")
                    if self.tamper is not None:
                        self.tamper(work)
                    os.replace(work, Path(out))


class _RecordingWorkingCodec(_PlainWorkingCodec):
    """Records ``open_working_db`` calls and whether a write session is active."""

    def __init__(self) -> None:
        super().__init__()
        self.opens: list[tuple[Path, Path | None, bool]] = []
        self.active_writes = 0

    @contextmanager
    def open_working_db(
        self,
        src: Path,
        *,
        out: Path | None = None,
        force: bool = False,
        write: bool = False,
    ):
        self.opens.append(
            (Path(src), Path(out) if out is not None else None, bool(write))
        )
        if write:
            self.active_writes += 1
        try:
            with super().open_working_db(
                src, out=out, force=force, write=write
            ) as con:
                yield con
        finally:
            if write:
                self.active_writes -= 1


def _tamper_unrelated_table(work: Path) -> None:
    con = sqlite3.connect(str(work))
    try:
        con.execute("UPDATE Unrelated SET Name='tampered' WHERE Id=1")
        con.commit()
    finally:
        con.close()


def _tamper_untouched_control(work: Path) -> None:
    con = sqlite3.connect(str(work))
    try:
        con.execute(
            "UPDATE Screen SET Data=? WHERE Id=4",
            (_widget_data(text="被篡改"),),
        )
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Byte-level helper tests
# ---------------------------------------------------------------------------


class TestPatchStringProp(unittest.TestCase):
    def test_count_prefixed_connection_blob_is_spliced_exactly(self) -> None:
        blob = _connection_data("192.168.1.10")
        patched = patch_string_prop(
            blob, "IP_Address", "10.0.0.1", count_prefixed=True
        )
        _assert_string_splice(
            self, blob, patched, "192.168.1.10", "10.0.0.1"
        )
        values = {
            prop.key: prop.value for prop in _connection_props(patched)
        }
        self.assertEqual(values["IP_Address"], "10.0.0.1")
        self.assertEqual(values["Interface"], "Ethernet")
        self.assertEqual(values["writeCount"], 120)

    def test_widget_blob_splice_keeps_neighbouring_properties(self) -> None:
        blob = encode_property_stream(
            [
                WidgetProperty("section", 10, 0, "AbstractItem"),
                WidgetProperty("pos", 26, 0, (1.0, 2.0)),
                WidgetProperty("text", 10, 0, "旧"),
                WidgetProperty("tagId", 2, 0, 7),
                WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
            ],
            qt_major=4,
        )
        patched = patch_string_prop(blob, "text", "新文本")
        _assert_string_splice(self, blob, patched, "旧", "新文本")
        properties = _props(patched)
        self.assertEqual(properties[1].value, (1.0, 2.0))
        self.assertEqual(properties[3].value, 7)

    def test_missing_key_and_non_string_property_are_rejected(self) -> None:
        blob = encode_property_stream(
            [
                WidgetProperty("count", 2, 0, 3),
                WidgetProperty("text", 10, 0, "x"),
            ],
            qt_major=4,
        )
        with self.assertRaises(HmiprojPatchError):
            patch_string_prop(blob, "missing", "y")
        with self.assertRaises(HmiprojPatchError):
            patch_string_prop(blob, "count", "y")

    def test_wrong_declared_count_is_rejected(self) -> None:
        blob = struct.pack(">I", 99) + encode_property_stream(
            [WidgetProperty("text", 10, 0, "x")], qt_major=4
        )
        with self.assertRaises(HmiprojPatchError):
            patch_string_prop(blob, "text", "y", count_prefixed=True)


# ---------------------------------------------------------------------------
# Operation tests
# ---------------------------------------------------------------------------


class _FixtureCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_m2_unit_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "fixture.hmiproj"
        build_fixture(self.src)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def apply(self, ops, *, path: Path | None = None) -> list[PatchOpResult]:
        with _open_db(path or self.src) as con:
            results = apply_patch_on_connection(con, ops)
            con.commit()
        return results


class TestSetControlText(_FixtureCase):
    def test_explicit_language_column_updates_only_that_column(self) -> None:
        results = self.apply(
            [
                {
                    "op": "set_control_text",
                    "screen": "画面_1",
                    "control": "数值IO域_1",
                    "text": "Velocity",
                    "lang": "en_US",
                }
            ]
        )
        self.assertTrue(results[0].changed)
        self.assertEqual(results[0].touched_tables, ("i18n",))
        with _open_db(self.src) as con:
            row = con.execute(
                "SELECT i18n_1, i18n_2 FROM i18n WHERE Id=2"
            ).fetchone()
            self.assertEqual(row, ("Velocity", "速度"))

    def test_default_language_uses_the_single_non_empty_column(self) -> None:
        self.apply(
            [
                {
                    "op": "set_control_text",
                    "screen": "画面_1",
                    "control": "按钮_1",
                    "text": "启动",
                }
            ]
        )
        with _open_db(self.src) as con:
            row = con.execute(
                "SELECT i18n_1, i18n_2 FROM i18n WHERE Id=1"
            ).fetchone()
        # i18n_1 is an empty string, so only i18n_2 counts as defined.
        self.assertEqual(row, ("", "启动"))

    def test_multiple_defined_languages_require_explicit_lang(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "text": "任意",
                    }
                ]
            )

    def test_fallback_updates_screen_data_text_byte_exactly(self) -> None:
        with _open_db(self.src) as con:
            before = con.execute(
                "SELECT Data FROM Screen WHERE Id=3"
            ).fetchone()[0]
        results = self.apply(
            [
                {
                    "op": "set_control_text",
                    "screen": "画面_1",
                    "control": "文本域_1",
                    "text": "新静态文本",
                }
            ]
        )
        self.assertEqual(results[0].touched_tables, ("Screen",))
        with _open_db(self.src) as con:
            after = con.execute(
                "SELECT Data FROM Screen WHERE Id=3"
            ).fetchone()[0]
        _assert_only_property_changed(self, before, after, "text")
        self.assertEqual(
            next(prop.value for prop in _props(after) if prop.key == "text"),
            "新静态文本",
        )

    def test_missing_control_and_bad_language_are_rejected(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "不存在",
                        "text": "x",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "text": "x",
                        "lang": "fr_FR",
                    }
                ]
            )


class TestMoveControl(_FixtureCase):
    def test_absolute_move_changes_only_pos(self) -> None:
        with _open_db(self.src) as con:
            before = con.execute(
                "SELECT Data FROM Screen WHERE Id=2"
            ).fetchone()[0]
        results = self.apply(
            [
                {
                    "op": "move_control",
                    "screen": "画面_1",
                    "control": "数值IO域_1",
                    "x": 51.5,
                    "y": 62.5,
                }
            ]
        )
        self.assertTrue(results[0].changed)
        with _open_db(self.src) as con:
            after = con.execute(
                "SELECT Data FROM Screen WHERE Id=2"
            ).fetchone()[0]
        _assert_only_property_changed(self, before, after, "pos")
        pos = next(prop.value for prop in _props(after) if prop.key == "pos")
        self.assertEqual(pos, (51.5, 62.5))

    def test_delta_move_adds_to_current_position(self) -> None:
        self.apply(
            [
                {
                    "op": "move_control",
                    "screen": "画面_1",
                    "control": "数值IO域_1",
                    "dx": 5,
                    "dy": -3,
                }
            ]
        )
        with _open_db(self.src) as con:
            data = con.execute("SELECT Data FROM Screen WHERE Id=2").fetchone()[0]
        pos = next(prop.value for prop in _props(data) if prop.key == "pos")
        self.assertEqual(pos, (15.0, 17.0))

    def test_invalid_move_arguments_are_rejected(self) -> None:
        base = {"op": "move_control", "screen": "画面_1", "control": "数值IO域_1"}
        with self.assertRaises(HmiprojPatchError):
            self.apply([base])
        with self.assertRaises(HmiprojPatchError):
            self.apply([{**base, "x": 1, "y": 2, "dx": 3}])
        with self.assertRaises(HmiprojPatchError):
            self.apply([{**base, "x": True, "y": 2}])
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "move_control",
                        "screen": "画面_1",
                        "control": "不存在",
                        "x": 1,
                        "y": 2,
                    }
                ]
            )


class TestRenameScreen(_FixtureCase):
    def test_rename_updates_screen_list_and_function_args(self) -> None:
        results = self.apply(
            [
                {
                    "op": "rename_screen",
                    "screen": "画面_1",
                    "new_name": "主画面",
                }
            ]
        )
        self.assertEqual(
            results[0].touched_tables, ("ScreenList", "function")
        )
        with _open_db(self.src) as con:
            self.assertEqual(
                con.execute(
                    "SELECT Name FROM ScreenList WHERE Id=1"
                ).fetchone()[0],
                "主画面",
            )
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=4").fetchone()[0],
                "(主画面#1%2)",
            )
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=5").fetchone()[0],
                "(主画面#1%2)",
            )
            # A reference to another screen id stays untouched.
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=1").fetchone()[0],
                "(画面_2#2%2)",
            )

    def test_duplicate_and_missing_screen_are_rejected(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "rename_screen",
                        "screen": "画面_1",
                        "new_name": "画面_2",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "rename_screen",
                        "screen": "不存在",
                        "new_name": "新画面",
                    }
                ]
            )


class TestSetConnectionIp(_FixtureCase):
    def test_ip_payload_is_spliced_and_plc_address_is_preserved(self) -> None:
        with _open_db(self.src) as con:
            before = con.execute(
                "SELECT Data FROM Connections WHERE Id=1"
            ).fetchone()[0]
        results = self.apply(
            [
                {
                    "op": "set_connection_ip",
                    "connection": "PLC_1",
                    "ip": "172.16.0.9",
                }
            ]
        )
        self.assertTrue(results[0].changed)
        with _open_db(self.src) as con:
            after, plc_address = con.execute(
                "SELECT Data, PLCAddress FROM Connections WHERE Id=1"
            ).fetchone()
        _assert_string_splice(
            self, before, after, "192.168.1.10", "172.16.0.9"
        )
        self.assertEqual(plc_address, "1")
        values = {prop.key: prop.value for prop in _connection_props(after)}
        self.assertEqual(values["IP_Address"], "172.16.0.9")
        self.assertEqual(values["Interface"], "Ethernet")

    def test_plc_address_is_updated_when_it_already_holds_an_ip(self) -> None:
        self.apply(
            [
                {
                    "op": "set_connection_ip",
                    "connection": "PLC_2",
                    "ip": "10.1.1.1",
                }
            ]
        )
        with _open_db(self.src) as con:
            self.assertEqual(
                con.execute(
                    "SELECT PLCAddress FROM Connections WHERE Id=2"
                ).fetchone()[0],
                "10.1.1.1",
            )

    def test_invalid_ip_and_missing_connection_are_rejected(self) -> None:
        for bad_ip in ("256.1.1.1", "01.2.3.4", "1.2.3", "1.2.3.4.5", "abc"):
            with self.subTest(ip=bad_ip):
                with self.assertRaises(HmiprojPatchError):
                    self.apply(
                        [
                            {
                                "op": "set_connection_ip",
                                "connection": "PLC_1",
                                "ip": bad_ip,
                            }
                        ]
                    )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_connection_ip",
                        "connection": "不存在",
                        "ip": "10.0.0.1",
                    }
                ]
            )


class TestTagOperations(_FixtureCase):
    def test_set_start_value_accepts_all_documented_types(self) -> None:
        cases = [
            (42, "42"),
            (3.5, "3.5"),
            (True, "1"),
            (False, "0"),
            ("初始值", "初始值"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.apply(
                    [
                        {
                            "op": "set_tag_start_value",
                            "tag": "速度",
                            "start_value": value,
                        }
                    ]
                )
                with _open_db(self.src) as con:
                    self.assertEqual(
                        con.execute(
                            "SELECT StartValue FROM Tags WHERE Id=1"
                        ).fetchone()[0],
                        expected,
                    )

    def test_update_address_preserves_identity_columns(self) -> None:
        self.apply(
            [
                {
                    "op": "update_tag_address",
                    "tag": "速度",
                    "address": "LW 8",
                }
            ]
        )
        with _open_db(self.src) as con:
            row = con.execute(
                "SELECT Address, ConnectionId, DataType, AcquisitionCycleId, "
                "Comment FROM Tags WHERE Id=1"
            ).fetchone()
        self.assertEqual(row, ("LW 8", 1, 3, 3, None))

    def test_update_address_with_cycle_and_comment(self) -> None:
        self.apply(
            [
                {
                    "op": "update_tag_address",
                    "tag": "速度",
                    "address": "LW 8",
                    "cycle_id": 5,
                    "comment": "备注",
                }
            ]
        )
        with _open_db(self.src) as con:
            row = con.execute(
                "SELECT Address, AcquisitionCycleId, Comment FROM Tags WHERE Id=1"
            ).fetchone()
        self.assertEqual(row, ("LW 8", 5, "备注"))

    def test_internal_tag_and_unknown_cycle_are_rejected(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "update_tag_address",
                        "tag": "内部计数",
                        "address": "LW 1",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "update_tag_address",
                        "tag": "速度",
                        "address": "LW 1",
                        "cycle_id": 999,
                    }
                ]
            )

    def test_rename_tag_updates_function_args_and_array_names(self) -> None:
        results = self.apply(
            [
                {
                    "op": "rename_tag",
                    "tag": "速度",
                    "new_name": "速度X",
                }
            ]
        )
        self.assertEqual(
            results[0].touched_tables,
            ("Tags", "Tags_Array", "function"),
        )
        with _open_db(self.src) as con:
            self.assertEqual(
                con.execute("SELECT Name FROM Tags WHERE Id=1").fetchone()[0],
                "速度X",
            )
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=2").fetchone()[0],
                "(速度X#1%1)",
            )
            # A different tag-id reference keeps its own name.
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=3").fetchone()[0],
                "(启动位#2%3,0)",
            )
            names = [
                row[0]
                for row in con.execute(
                    "SELECT Name FROM Tags_Array WHERE PId=1 ORDER BY Id"
                )
            ]
        self.assertEqual(names, ["速度X[0]", "速度X[1]"])

    def test_rename_tag_refuses_when_a_script_mentions_the_identifier(self) -> None:
        build_fixture(self.src, script_references_speed=True)
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "rename_tag",
                        "tag": "速度",
                        "new_name": "速度X",
                    }
                ]
            )
        with _open_db(self.src) as con:
            self.assertEqual(
                con.execute("SELECT Name FROM Tags WHERE Id=1").fetchone()[0],
                "速度",
            )

    def test_rename_tag_rejects_duplicates_and_missing_tags(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "rename_tag",
                        "tag": "速度",
                        "new_name": "启动位",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "rename_tag",
                        "tag": "不存在",
                        "new_name": "新变量",
                    }
                ]
            )


class TestBindControlTag(_FixtureCase):
    def test_numeric_binding_changes_only_tag_id(self) -> None:
        with _open_db(self.src) as con:
            before = con.execute("SELECT Data FROM Screen WHERE Id=2").fetchone()[0]
        results = self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "数值IO域_1",
                    "tag": "速度",
                }
            ]
        )
        self.assertTrue(results[0].changed)
        with _open_db(self.src) as con:
            after = con.execute("SELECT Data FROM Screen WHERE Id=2").fetchone()[0]
        _assert_only_property_changed(self, before, after, "tagId")
        self.assertEqual(
            next(prop.value for prop in _props(after) if prop.key == "tagId"),
            1,
        )

    def test_string_and_bit_bindings_are_type_checked(self) -> None:
        self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_2",
                    "control": "字符IO域_1",
                    "tag": "名称文本2",
                }
            ]
        )
        self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_2",
                    "control": "位指示灯_1",
                    "tag": "备用位",
                }
            ]
        )
        with _open_db(self.src) as con:
            string_data = con.execute(
                "SELECT Data FROM Screen WHERE Id=6"
            ).fetchone()[0]
            bit_data = con.execute(
                "SELECT Data FROM Screen WHERE Id=7"
            ).fetchone()[0]
        self.assertEqual(
            next(prop.value for prop in _props(string_data) if prop.key == "tagId"),
            6,
        )
        self.assertEqual(
            next(prop.value for prop in _props(bit_data) if prop.key == "tagId"),
            7,
        )

    def test_incompatible_types_array_tags_and_unsupported_classes_are_rejected(
        self,
    ) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "tag": "名称文本",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "tag": "数组标签",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "文本域_1",
                        "tag": "速度",
                    }
                ]
            )


class TestBindControlTagAutoFill(_FixtureCase):
    """``bind_control_tag``补齐剪贴板粘贴行缺失的绑定属性。"""

    def _insert_control(
        self,
        row_id: int,
        screen_id: int,
        name: str,
        class_name: str,
        data: bytes,
    ) -> None:
        with _open_db(self.src) as con:
            con.execute(
                "INSERT INTO Screen(Id, ScreenId, Name, ClassName, Data) "
                "VALUES(?,?,?,?,?)",
                (row_id, screen_id, name, class_name, data),
            )
            con.commit()

    def _screen_bytes(self, row_id: int) -> bytes:
        with _open_db(self.src) as con:
            return bytes(
                con.execute(
                    "SELECT Data FROM Screen WHERE Id=?", (row_id,)
                ).fetchone()[0]
            )

    @staticmethod
    def _values(props, key: str) -> list:
        return [prop.value for prop in props if prop.key == key]

    def test_bitbutton_auto_fills_tag_id_and_bit_write_mode(self) -> None:
        self._insert_control(
            9,
            1,
            "位按钮_无绑定属性",
            "BitButton",
            _widget_data(text="启动", tag_id=None, write_tag_mode=None),
        )
        before = _screen_data(self.src)

        results = self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "位按钮_无绑定属性",
                    "tag": "启动位",
                }
            ]
        )
        self.assertTrue(results[0].changed)
        self.assertEqual(results[0].touched_tables, ("Screen",))

        after = _screen_data(self.src)
        # Every other control keeps its exact Screen.Data bytes.
        for row_id, blob in before.items():
            if row_id == 9:
                continue
            self.assertEqual(blob, after[row_id], f"control {row_id} changed")

        props = _props(after[9])
        self.assertEqual(self._values(props, "tagId"), [2])
        self.assertEqual(self._values(props, "writeTagMode"), [3])
        self.assertEqual(self._values(props, "animated"), [True])
        self.assertEqual(
            next(prop for prop in props if prop.key == "tagId").qtype, 2
        )
        self.assertEqual(
            next(prop for prop in props if prop.key == "writeTagMode").qtype, 2
        )
        self.assertEqual(
            next(prop for prop in props if prop.key == "animated").qtype, 1
        )

        keys = [prop.key for prop in props]
        animation_index = next(
            index
            for index, prop in enumerate(props)
            if prop.key == "section" and prop.value == "WidgetItemAnimation"
        )
        # The compiler writes tagId right after text and pushes raw extras in
        # front of the trailing animation section.
        self.assertEqual(keys.index("tagId"), keys.index("text") + 1)
        self.assertLess(keys.index("tagId"), animation_index)
        self.assertLess(keys.index("writeTagMode"), animation_index)
        self.assertLess(keys.index("animated"), animation_index)
        # The inserted stream is still parseable and byte-exact.
        self.assertEqual(
            encode_property_stream(props, qt_major=4), after[9]
        )

    def test_existing_tag_id_rewrite_only_changes_tag_id(self) -> None:
        self._insert_control(
            10,
            1,
            "位按钮_已有绑定",
            "BitButton",
            _widget_data(text="运行", tag_id=9, write_tag_mode=3),
        )
        before = self._screen_bytes(10)

        results = self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "位按钮_已有绑定",
                    "tag": "备用位",
                }
            ]
        )
        self.assertTrue(results[0].changed)
        after = self._screen_bytes(10)
        _assert_only_property_changed(self, before, after, "tagId")
        props = _props(after)
        self.assertEqual(self._values(props, "tagId"), [7])
        # An already present writeTagMode is never rewritten and no extra
        # animated property is injected.
        self.assertEqual(self._values(props, "writeTagMode"), [3])
        self.assertNotIn("animated", [prop.key for prop in props])

    def test_missing_tag_id_word_button_and_number_field_are_filled(self) -> None:
        self._insert_control(
            11,
            1,
            "字按钮_无绑定",
            "WordButton",
            _widget_data(text="写入", tag_id=None),
        )
        self._insert_control(
            12,
            1,
            "数值IO域_无绑定",
            "NumberIOField",
            _widget_data(text="000000", tag_id=None),
        )
        self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "字按钮_无绑定",
                    "tag": "速度",
                },
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "数值IO域_无绑定",
                    "tag": "内部计数",
                },
            ]
        )
        word_props = _props(self._screen_bytes(11))
        number_props = _props(self._screen_bytes(12))
        self.assertEqual(self._values(word_props, "tagId"), [1])
        self.assertEqual(self._values(number_props, "tagId"), [4])
        self.assertNotIn("writeTagMode", [prop.key for prop in word_props])
        self.assertNotIn("writeTagMode", [prop.key for prop in number_props])
        # tagId is inserted at the compiler slot, not appended after the
        # trailing animation marker.
        for props in (word_props, number_props):
            keys = [prop.key for prop in props]
            animation_index = next(
                index
                for index, prop in enumerate(props)
                if prop.key == "section" and prop.value == "WidgetItemAnimation"
            )
            self.assertEqual(keys.index("tagId"), keys.index("text") + 1)
            self.assertLess(keys.index("tagId"), animation_index)

    def test_existing_animated_is_not_duplicated(self) -> None:
        self._insert_control(
            15,
            1,
            "位按钮_已有动画标记",
            "BitButton",
            _widget_data(
                text="保留",
                tag_id=None,
                write_tag_mode=None,
                extra=(WidgetProperty("animated", 1, 0, False),),
            ),
        )
        self.apply(
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "位按钮_已有动画标记",
                    "tag": "启动位",
                }
            ]
        )
        props = _props(self._screen_bytes(15))
        keys = [prop.key for prop in props]
        self.assertEqual(keys.count("animated"), 1)
        self.assertEqual(self._values(props, "animated"), [False])
        self.assertEqual(self._values(props, "writeTagMode"), [3])
        self.assertEqual(self._values(props, "tagId"), [2])

    def test_type_mismatch_and_non_three_bit_mode_are_rejected(self) -> None:
        self._insert_control(
            13,
            1,
            "位按钮_切换模式",
            "BitButton",
            _widget_data(text="切换", tag_id=None, write_tag_mode=5),
        )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "tag": "名称文本",
                    }
                ]
            )
        # An existing non-3 mode is never silently rewritten to 3.
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_control_tag",
                        "screen": "画面_1",
                        "control": "位按钮_切换模式",
                        "tag": "启动位",
                    }
                ]
            )
        with _open_db(self.src) as con:
            data = con.execute(
                "SELECT Data FROM Screen WHERE Id=13"
            ).fetchone()[0]
        # The rejected operation must not have rewritten the carrier.
        self.assertEqual(
            next(prop.value for prop in _props(data) if prop.key == "writeTagMode"),
            5,
        )

    def test_file_level_patch_audit_covers_auto_filled_binding(self) -> None:
        self._insert_control(
            14,
            1,
            "位按钮_文件审计",
            "BitButton",
            _widget_data(text="审计", tag_id=None, write_tag_mode=None),
        )
        out = self.root / "patched-auto-bind.hmiproj"
        result = apply_hmiproj_patch(
            self.src,
            out,
            [
                {
                    "op": "bind_control_tag",
                    "screen": "画面_1",
                    "control": "位按钮_文件审计",
                    "tag": "备用位",
                }
            ],
            codec=_PlainWorkingCodec(),
        )
        self.assertTrue(result.audit.passed)
        self.assertEqual(result.audit.unexpected_table_changes, ())
        self.assertIn("Screen", result.audit.tables_changed)
        self.assertGreater(result.audit.untouched_controls_verified, 0)
        with _open_db(out) as con:
            data = con.execute(
                "SELECT Data FROM Screen WHERE Id=14"
            ).fetchone()[0]
        props = _props(data)
        self.assertEqual(self._values(props, "tagId"), [7])
        self.assertEqual(self._values(props, "writeTagMode"), [3])
        self.assertEqual(self._values(props, "animated"), [True])


class TestBindScreenNavigation(_FixtureCase):
    def test_inserts_a_new_activate_screen_action(self) -> None:
        results = self.apply(
            [
                {
                    "op": "bind_screen_navigation",
                    "screen": "画面_2",
                    "control": "导航按钮_1",
                    "target_screen": "画面_1",
                }
            ]
        )
        self.assertEqual(results[0].touched_tables, ("function",))
        with _open_db(self.src) as con:
            row = con.execute(
                "SELECT Slot, Args FROM function WHERE TableId=2 AND Sender=8 "
                "AND Signal='clicked()' ORDER BY Id DESC LIMIT 1"
            ).fetchone()
        self.assertEqual(row, ("ActivateScreen", "(画面_1#1%2)"))

    def test_replaces_an_existing_activate_screen_action(self) -> None:
        self.apply(
            [
                {
                    "op": "bind_screen_navigation",
                    "screen": "画面_1",
                    "control": "按钮_1",
                    "target_screen": "画面_3",
                }
            ]
        )
        with _open_db(self.src) as con:
            self.assertEqual(
                con.execute("SELECT Args FROM function WHERE Id=1").fetchone()[0],
                "(画面_3#3%2)",
            )
            self.assertEqual(
                con.execute(
                    "SELECT COUNT(*) FROM function WHERE TableId=1 AND Sender=1"
                ).fetchone()[0],
                1,
            )

    def test_bitbutton_builtin_carrier_is_retargeted_without_duplication(self) -> None:
        results = self.apply(
            [
                {
                    "op": "bind_screen_navigation",
                    "screen": "画面_2",
                    "control": "位按钮_1",
                    "target_screen": "画面_1",
                }
            ]
        )
        self.assertEqual(
            results[0].touched_tables, ("Screen", "function")
        )
        with _open_db(self.src) as con:
            data = con.execute("SELECT Data FROM Screen WHERE Id=5").fetchone()[0]
            function_count = con.execute(
                "SELECT COUNT(*) FROM function WHERE TableId=2 AND Sender=5 "
                "AND Slot='ActivateScreen'"
            ).fetchone()[0]
        self.assertEqual(
            next(
                prop.value
                for prop in _props(data)
                if prop.key == "activeScreenId"
            ),
            1,
        )
        self.assertEqual(function_count, 0)

    def test_missing_target_screen_is_rejected(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "bind_screen_navigation",
                        "screen": "画面_1",
                        "control": "按钮_1",
                        "target_screen": "不存在",
                    }
                ]
            )


class TestSetScreenBackground(_FixtureCase):
    def test_missing_background_brush_is_appended_as_qbrush(self) -> None:
        with _open_db(self.src) as con:
            before = con.execute(
                "SELECT Data FROM ScreenList WHERE Id=1"
            ).fetchone()[0]
        self.apply(
            [
                {
                    "op": "set_screen_bg_color",
                    "screen": "画面_1",
                    "bg_color": "#123456",
                }
            ]
        )
        with _open_db(self.src) as con:
            after = con.execute(
                "SELECT Data FROM ScreenList WHERE Id=1"
            ).fetchone()[0]
        # Appending keeps every existing byte as a prefix.
        self.assertEqual(after[: len(before)], before)
        brush_prop = next(
            prop for prop in _props(after) if prop.key == "backgroundBrush"
        )
        self.assertEqual(brush_prop.qtype, 66)
        self.assertIsInstance(brush_prop.value, QBrushValue)
        self.assertEqual(brush_prop.value.style, 1)
        self.assertEqual(brush_prop.value.color.to_hex_rgba(), "#123456")
        self.assertEqual(brush_prop.value.transform, _IDENTITY)

    def test_updating_an_existing_brush_changes_only_that_property(self) -> None:
        self.apply(
            [
                {
                    "op": "set_screen_bg_color",
                    "screen": "画面_1",
                    "bg_color": "#123456",
                }
            ]
        )
        with _open_db(self.src) as con:
            first = con.execute(
                "SELECT Data FROM ScreenList WHERE Id=1"
            ).fetchone()[0]
        self.apply(
            [
                {
                    "op": "set_screen_bg_color",
                    "screen": "画面_1",
                    "bg_color": "#ABCDEF",
                }
            ]
        )
        with _open_db(self.src) as con:
            second = con.execute(
                "SELECT Data FROM ScreenList WHERE Id=1"
            ).fetchone()[0]
        _assert_only_property_changed(self, first, second, "backgroundBrush")
        brush = next(
            prop.value for prop in _props(second) if prop.key == "backgroundBrush"
        )
        self.assertEqual(brush.color.to_hex_rgba(), "#ABCDEF")

    def test_invalid_colors_are_rejected(self) -> None:
        for color in ("#12345", "#1234567", "red", "123456"):
            with self.subTest(color=color):
                with self.assertRaises(HmiprojPatchError):
                    self.apply(
                        [
                            {
                                "op": "set_screen_bg_color",
                                "screen": "画面_1",
                                "bg_color": color,
                            }
                        ]
                    )


# ---------------------------------------------------------------------------
# File-level audit tests
# ---------------------------------------------------------------------------


class TestFileLevelAudit(_FixtureCase):
    def test_successful_patch_reports_only_declared_changes(self) -> None:
        source_hash = _sha256(self.src)
        out = self.root / "patched.hmiproj"
        result = apply_hmiproj_patch(
            self.src,
            out,
            [
                {"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 40, "y": 50},
                {"op": "rename_screen", "screen": "画面_2", "new_name": "第二画面"},
                {"op": "set_tag_start_value", "tag": "速度", "start_value": 7},
            ],
            codec=_PlainWorkingCodec(),
        )
        self.assertEqual(_sha256(self.src), source_hash)
        self.assertTrue(out.is_file())
        self.assertTrue(result.audit.passed)
        self.assertEqual(result.audit.unexpected_table_changes, ())
        self.assertNotIn("Unrelated", result.audit.tables_changed)
        self.assertNotIn("Alarms", result.audit.tables_changed)
        self.assertIn("Screen", result.audit.tables_changed)
        self.assertIn("ScreenList", result.audit.tables_changed)
        self.assertIn("Tags", result.audit.tables_changed)
        self.assertGreater(result.audit.untouched_controls_verified, 0)
        payload = result.to_dict()
        json.dumps(payload, ensure_ascii=False)
        self.assertEqual(len(payload["operations"]), 3)
        self.assertTrue(payload["audit"]["passed"])

    def test_unexpected_table_change_is_rejected_and_no_output_is_published(
        self,
    ) -> None:
        out = self.root / "tampered.hmiproj"
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                out,
                [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 1, "y": 2}],
                codec=_PlainWorkingCodec(tamper=_tamper_unrelated_table),
            )
        self.assertFalse(out.exists())
        self.assertFalse(
            list(self.root.glob(f".{out.name}.*.staged.hmiproj"))
        )

    def test_unexpected_control_change_is_rejected_and_no_output_is_published(
        self,
    ) -> None:
        out = self.root / "tampered-control.hmiproj"
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                out,
                [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 1, "y": 2}],
                codec=_PlainWorkingCodec(tamper=_tamper_untouched_control),
            )
        self.assertFalse(out.exists())

    def test_audit_failure_preserves_a_forced_existing_output(self) -> None:
        out = self.root / "existing.hmiproj"
        out.write_bytes(b"ORIGINAL-OUTPUT")
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                out,
                [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 1, "y": 2}],
                force=True,
                codec=_PlainWorkingCodec(tamper=_tamper_unrelated_table),
            )
        self.assertEqual(out.read_bytes(), b"ORIGINAL-OUTPUT")

    def test_copy_project_dir_copies_sidecars_but_not_build_output(self) -> None:
        (self.root / "projectInfo.xml").write_text("<context/>", encoding="utf-8")
        (self.root / "images").mkdir()
        (self.root / "images" / "logo.png").write_bytes(b"png")
        (self.root / "obj").mkdir()
        (self.root / "obj" / "build.bin").write_bytes(b"build")
        out_dir = self.root / "export"
        out_dir.mkdir()
        out = out_dir / "patched.hmiproj"
        apply_hmiproj_patch(
            self.src,
            out,
            [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 2, "y": 3}],
            codec=_PlainWorkingCodec(),
            copy_project_dir=True,
        )
        self.assertTrue((out_dir / "projectInfo.xml").is_file())
        self.assertEqual(
            (out_dir / "images" / "logo.png").read_bytes(), b"png"
        )
        self.assertFalse((out_dir / "obj").exists())
        # The export directory itself must not be recursively copied.
        self.assertFalse((out_dir / "export").exists())

    def test_copy_project_dir_defaults_to_true(self) -> None:
        (self.root / "projectInfo.xml").write_text("<context/>", encoding="utf-8")
        for name in ("fonts", "images", "plugins", "history"):
            (self.root / name).mkdir()
        (self.root / "fonts" / "ui.ttf").write_bytes(b"ttf")
        (self.root / "images" / "icon.png").write_bytes(b"png")
        (self.root / "plugins" / "proto.dll").write_bytes(b"dll")
        (self.root / "logo.png").write_bytes(b"logo")
        (self.root / "logo.hex").write_bytes(b"hex")
        (self.root / "obj").mkdir()
        (self.root / "obj" / "build.bin").write_bytes(b"build")
        (self.root / "Backups").mkdir()
        (self.root / "Backups" / "old.hmiproj").write_bytes(b"old")
        out_dir = self.root / "default-export"
        out_dir.mkdir()
        out = out_dir / "patched.hmiproj"

        apply_hmiproj_patch(
            self.src,
            out,
            [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 2, "y": 3}],
            codec=_PlainWorkingCodec(),
        )

        self.assertTrue(out.is_file())
        self.assertEqual(
            (out_dir / "projectInfo.xml").read_text(encoding="utf-8"), "<context/>"
        )
        self.assertEqual((out_dir / "fonts" / "ui.ttf").read_bytes(), b"ttf")
        self.assertEqual((out_dir / "images" / "icon.png").read_bytes(), b"png")
        self.assertEqual((out_dir / "plugins" / "proto.dll").read_bytes(), b"dll")
        self.assertTrue((out_dir / "history").is_dir())
        self.assertEqual((out_dir / "logo.png").read_bytes(), b"logo")
        self.assertEqual((out_dir / "logo.hex").read_bytes(), b"hex")
        # Build output and backups stay behind.
        self.assertFalse((out_dir / "obj").exists())
        self.assertFalse((out_dir / "Backups").exists())
        self.assertFalse((out_dir / "default-export").exists())

    def test_copy_project_dir_false_publishes_only_the_hmiproj(self) -> None:
        (self.root / "projectInfo.xml").write_text("<context/>", encoding="utf-8")
        (self.root / "images").mkdir()
        (self.root / "images" / "icon.png").write_bytes(b"png")
        (self.root / "logo.png").write_bytes(b"logo")
        out_dir = self.root / "hmiproj-only"
        out_dir.mkdir()
        out = out_dir / "patched.hmiproj"

        apply_hmiproj_patch(
            self.src,
            out,
            [{"op": "move_control", "screen": "画面_1", "control": "按钮_1", "x": 2, "y": 3}],
            codec=_PlainWorkingCodec(),
            copy_project_dir=False,
        )

        self.assertTrue(out.is_file())
        self.assertFalse((out_dir / "projectInfo.xml").exists())
        self.assertFalse((out_dir / "images").exists())
        self.assertFalse((out_dir / "logo.png").exists())

    def test_output_inside_source_project_dir_does_not_recurse(self) -> None:
        (self.root / "projectInfo.xml").write_text("<context/>", encoding="utf-8")
        (self.root / "images").mkdir()
        (self.root / "images" / "icon.png").write_bytes(b"icon")
        out_dir = self.root / "nested-export"
        out = out_dir / "patched.hmiproj"
        apply_hmiproj_patch(
            self.src,
            out,
            [{"op": "set_tag_start_value", "tag": "速度", "start_value": 1}],
            codec=_PlainWorkingCodec(),
            copy_project_dir=True,
        )
        self.assertTrue((out_dir / "projectInfo.xml").is_file())
        self.assertTrue((out_dir / "images" / "icon.png").is_file())
        self.assertFalse((out_dir / "nested-export").exists())

    def test_source_overwrite_and_existing_output_are_rejected(self) -> None:
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                self.src,
                [{"op": "set_tag_start_value", "tag": "速度", "start_value": 1}],
                force=True,
                codec=_PlainWorkingCodec(),
            )
        out = self.root / "existing.hmiproj"
        out.write_bytes(b"OLD")
        with self.assertRaises(HmiprojPatchError):
            apply_hmiproj_patch(
                self.src,
                out,
                [{"op": "set_tag_start_value", "tag": "速度", "start_value": 1}],
                codec=_PlainWorkingCodec(),
            )


# ---------------------------------------------------------------------------
# Input validation tests
# ---------------------------------------------------------------------------


class TestInputValidation(_FixtureCase):
    def test_empty_unknown_and_misnamed_operations_are_rejected(self) -> None:
        memory = sqlite3.connect(":memory:")
        try:
            with self.assertRaises(HmiprojPatchError):
                apply_patch_on_connection(memory, [])
        finally:
            memory.close()
        with self.assertRaises(HmiprojPatchError):
            self.apply([{"op": "explode"}])
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "按钮_1",
                        "text": "x",
                        "colour": "red",
                    }
                ]
            )
        with self.assertRaises(HmiprojPatchError):
            self.apply(
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "按钮_1",
                        "text": "x",
                        "lang": "zh_CN",
                        "language": "en_US",
                    }
                ]
            )

    def test_camel_case_aliases_are_accepted(self) -> None:
        results = self.apply(
            [
                {
                    "op": "setControlText",
                    "screen": "画面_1",
                    "control": "数值IO域_1",
                    "text": "Velocity",
                    "language": "en_US",
                },
                {
                    "op": "setTagStartValue",
                    "tag": "速度",
                    "startValue": 9,
                },
                {
                    "op": "renameTag",
                    "from": "启动位",
                    "to": "运行位",
                },
            ]
        )
        self.assertEqual([item.op for item in results], [
            "set_control_text",
            "set_tag_start_value",
            "rename_tag",
        ])

    def test_non_sequence_ops_are_rejected(self) -> None:
        memory = sqlite3.connect(":memory:")
        try:
            with self.assertRaises(HmiprojPatchError):
                apply_patch_on_connection(memory, {"op": "explode"})
        finally:
            memory.close()


class TestPatchSingleWorkingCopy(_FixtureCase):
    def test_before_snapshot_is_taken_in_the_only_write_session(self) -> None:
        codec = _RecordingWorkingCodec()
        out = self.root / "patched.hmiproj"
        seen_writes: list[int] = []
        basis_at_ops: list[int] = []
        real_snapshot = patch_module._snapshot
        real_execute = patch_module._execute_ops

        def _spy_snapshot(con: sqlite3.Connection):
            seen_writes.append(codec.active_writes)
            return real_snapshot(con)

        def _spy_execute(con: sqlite3.Connection, normalized):
            basis_at_ops.append(len(seen_writes))
            return real_execute(con, normalized)

        with (
            mock.patch.object(patch_module, "_snapshot", side_effect=_spy_snapshot),
            mock.patch.object(patch_module, "_execute_ops", side_effect=_spy_execute),
        ):
            result = apply_hmiproj_patch(
                self.src,
                out,
                [
                    {
                        "op": "set_control_text",
                        "screen": "画面_1",
                        "control": "数值IO域_1",
                        "text": "单次解密",
                        "lang": "zh_CN",
                    }
                ],
                codec=codec,
            )

        self.assertTrue(result.audit.passed)
        self.assertTrue(out.is_file())
        # One write session on the source plus one read-back of the staged
        # output; the old flow opened the source three times.
        self.assertEqual(len(codec.opens), 2)
        first_src, first_out, first_write = codec.opens[0]
        self.assertEqual(first_src, self.src)
        self.assertTrue(first_write)
        self.assertIsNotNone(first_out)
        self.assertEqual(first_out.parent, self.root)
        self.assertTrue(first_out.name.endswith(".staged.hmiproj"))
        second_src, second_out, second_write = codec.opens[1]
        self.assertFalse(second_write)
        self.assertIsNone(second_out)
        self.assertEqual(second_src, first_out)
        # Both pre-publish snapshots run on the same open write session: source
        # state before the ops, then the in-transaction expected state.  The
        # read-back snapshot runs after encryption (no write session).
        self.assertEqual(basis_at_ops, [1])
        self.assertEqual(seen_writes, [1, 1, 0])


# ---------------------------------------------------------------------------
# Live vendor integration
# ---------------------------------------------------------------------------


class TestLiveVendorPatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base = discover_default_base_project()
        if cls.base is None:
            raise unittest.SkipTest("no installed InoTouchPad example project")
        try:
            cls.codec = NativeSqliteCodec()
        except HmiprojCodecError as exc:
            raise unittest.SkipTest(f"vendor sqlite3.dll unavailable: {exc}")

    def _pick_inputs(self):
        base = self.base
        with self.codec.open_working_db(base, write=False) as con:
            screens = [
                (int(row[0]), str(row[1]))
                for row in con.execute(
                    "SELECT Id, Name FROM ScreenList WHERE Id>0 AND Id<40000 ORDER BY Id"
                )
            ]
            if len(screens) < 2:
                self.skipTest("example project needs at least two user screens")
            names = dict(screens)

            text_control = None
            for row_id, screen_id, name, class_name, data in con.execute(
                "SELECT Id, ScreenId, Name, ClassName, Data FROM Screen "
                "WHERE Id>0 ORDER BY Id"
            ):
                if int(screen_id) not in names or not data:
                    continue
                properties = _props(bytes(data))
                if not any(prop.key == "pos" for prop in properties):
                    continue
                has_i18n = con.execute(
                    "SELECT 1 FROM i18n WHERE ClassName='ScreenScene' AND RefId=? "
                    "AND propName IN ('text','onText')",
                    (str(row_id),),
                ).fetchone()
                if has_i18n:
                    pos = next(
                        prop.value for prop in properties if prop.key == "pos"
                    )
                    text_control = (
                        int(row_id),
                        int(screen_id),
                        str(name),
                        (float(pos[0]), float(pos[1])),
                    )
                    break
            if text_control is None:
                self.skipTest("no control with i18n text and pos found")

            nav = None
            for screen_id, screen_name in screens:
                button = con.execute(
                    "SELECT Id, Name, Data FROM Screen WHERE ScreenId=? "
                    "AND ClassName='Button' ORDER BY Id LIMIT 1",
                    (screen_id,),
                ).fetchone()
                if button is not None:
                    nav = (
                        screen_id,
                        screen_name,
                        int(button[0]),
                        str(button[1]),
                        bytes(button[2]) if button[2] is not None else b"",
                    )
                    break
            if nav is None:
                self.skipTest("no ordinary Button found")
            target_screen = next(
                (item for item in screens if item[0] != nav[0]), None
            )
            if target_screen is None:
                self.skipTest("no second screen for navigation")

            tag = con.execute(
                "SELECT Id, Name, StartValue FROM Tags WHERE Id>0 AND ArrayCount=1 "
                "AND DataType IN (3,4,5) ORDER BY Id LIMIT 1"
            ).fetchone()
            if tag is None:
                self.skipTest("no scalar numeric tag found")
        return screens, text_control, nav, target_screen, tag

    def test_combined_patch_roundtrip_on_real_project(self) -> None:
        screens, text_control, nav, target_screen, tag = self._pick_inputs()
        screen_id, screen_name = next(
            item for item in screens if item[0] == text_control[1]
        )
        new_screen_name = f"M2_{screen_id}"
        nav_screen_id, nav_screen_name, nav_control_id, nav_control_name, nav_blob = nav
        nav_screen_ref = (
            new_screen_name if nav_screen_id == screen_id else nav_screen_name
        )
        target_screen_id, target_screen_name = target_screen
        source_hash = _sha256(self.base)
        ops = [
            {
                "op": "rename_screen",
                "screen": screen_name,
                "new_name": new_screen_name,
            },
            {
                "op": "set_control_text",
                "screen": new_screen_name,
                "control": text_control[2],
                "text": "M2文本",
                "lang": "zh_CN",
            },
            {
                "op": "move_control",
                "screen": new_screen_name,
                "control": text_control[2],
                "x": text_control[3][0] + 7.0,
                "y": text_control[3][1] + 5.0,
            },
            {
                "op": "set_tag_start_value",
                "tag": tag[1],
                "start_value": 42,
            },
            {
                "op": "bind_screen_navigation",
                "screen": nav_screen_ref,
                "control": nav_control_name,
                "target_screen": target_screen_name,
            },
        ]
        with tempfile.TemporaryDirectory(prefix="itpeasy_m2_live_") as tmp:
            out = Path(tmp) / "patched.hmiproj"
            result = apply_hmiproj_patch(
                self.base, out, ops, copy_project_dir=True, codec=self.codec
            )
            self.assertTrue(result.audit.passed)
            self.assertEqual(result.audit.unexpected_table_changes, ())
            self.assertTrue(self.codec.verify_encrypted(out))
            self.assertEqual(_sha256(self.base), source_hash)
            project_info = self.base.parent / "projectInfo.xml"
            if project_info.is_file():
                self.assertTrue((Path(tmp) / "projectInfo.xml").is_file())

            with self.codec.open_working_db(
                out, write=False
            ) as con, self.codec.open_working_db(
                self.base, write=False
            ) as source_con:
                self.assertEqual(
                    con.execute(
                        "SELECT Name FROM ScreenList WHERE Id=?", (screen_id,)
                    ).fetchone()[0],
                    new_screen_name,
                )
                self.assertEqual(
                    con.execute(
                        "SELECT i18n_2 FROM i18n WHERE ClassName='ScreenScene' "
                        "AND RefId=? AND propName='text'",
                        (str(text_control[0]),),
                    ).fetchone()[0],
                    "M2文本",
                )
                self.assertEqual(
                    con.execute(
                        "SELECT StartValue FROM Tags WHERE Id=?", (tag[0],)
                    ).fetchone()[0],
                    "42",
                )
                moved_data = con.execute(
                    "SELECT Data FROM Screen WHERE Id=?", (text_control[0],)
                ).fetchone()[0]
                moved_pos = next(
                    prop.value for prop in _props(moved_data) if prop.key == "pos"
                )
                self.assertEqual(
                    moved_pos,
                    (text_control[3][0] + 7.0, text_control[3][1] + 5.0),
                )

                target_args = f"({target_screen_name}#{target_screen_id}%2)"
                navigation_row = con.execute(
                    "SELECT COUNT(*) FROM function WHERE TableId=? AND Sender=? "
                    "AND Slot='ActivateScreen' AND Args=?",
                    (nav_screen_id, nav_control_id, target_args),
                ).fetchone()[0]
                built_in_target = None
                if nav_blob:
                    properties = _props(nav_blob)
                    if any(
                        prop.key == "writeTagMode" and prop.value == 5
                        for prop in properties
                    ):
                        if navigation_row == 0:
                            out_blob = con.execute(
                                "SELECT Data FROM Screen WHERE Id=?",
                                (nav_control_id,),
                            ).fetchone()[0]
                            built_in_target = next(
                                prop.value
                                for prop in _props(out_blob)
                                if prop.key == "activeScreenId"
                            )
                self.assertTrue(
                    navigation_row >= 1 or built_in_target == target_screen_id,
                    "navigation carrier was neither a function row nor a built-in target",
                )

                before = {
                    int(row_id): bytes(data) if data is not None else None
                    for row_id, data in source_con.execute(
                        "SELECT Id, Data FROM Screen"
                    )
                }
                after = {
                    int(row_id): bytes(data) if data is not None else None
                    for row_id, data in con.execute("SELECT Id, Data FROM Screen")
                }
            self.assertEqual(set(before), set(after))
            changed = {
                row_id
                for row_id in before
                if before[row_id] != after[row_id]
            }
            self.assertTrue(changed)
            self.assertLessEqual(
                changed, {text_control[0], nav_control_id}, changed
            )
            for row_id in set(before) - changed:
                self.assertEqual(before[row_id], after[row_id])


if __name__ == "__main__":
    unittest.main()