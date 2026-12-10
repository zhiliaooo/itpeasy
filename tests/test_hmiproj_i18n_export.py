"""v0.4 Wave 2 tests: 32-language ``i18n`` management and DB -> DSL export.

Offline half: stdlib in-memory databases that mirror the exact V1R7C03SPC2
column sets (``PRAGMA table_info`` from the installed
``examples/button/button.hmiproj``), so no vendor DLL is required.  Live half:
the installed sample project and a freshly rebuilt encrypted copy, skipped when
InoTouchPad / ``sqlite3.dll`` is unavailable.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from itpeasy.backend.file.alarms import i18n_text, write_alarms
from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.connections import (
    EngineeringDataError,
    write_connections,
)
from itpeasy.backend.file.eng_export import (
    TAG_DATA_TYPE_BY_CODE,
    EngineeringExportResult,
    export_alarms,
    export_connections,
    export_engineering_data,
    export_engineering_data_from_connection,
    export_tags,
)
from itpeasy.backend.file.header import is_encrypted
from itpeasy.backend.file.i18n import (
    LANG_COLUMNS,
    HmiprojI18nError,
    I18nAuditReport,
    I18nEntry,
    I18nUpdateResult,
    apply_i18n_to_hmiproj,
    apply_i18n_translations,
    audit_i18n_completeness,
    export_i18n_entries,
    export_i18n_from_hmiproj,
    resolve_lang_column,
)
from itpeasy.backend.file.tags import TAG_DATA_TYPE_CODES, write_tags
from itpeasy.dsl.models import (
    AlarmSpec,
    ConnectionSpec,
    ProjectSpec,
    TagSpec,
)
from itpeasy.dsl.validator import validate_project

#: Exact vendor column sets (V1R7C03SPC2 install, examples/button).
VENDOR_SCHEMA = """
CREATE TABLE "Connections" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "Driver" TEXT,
    "Online" INTEGER DEFAULT 1,
    "Data" BLOB,
    "Comment" TEXT DEFAULT '',
    "oldDriver" TEXT,
    "Interface" TEXT,
    "PLCAddress" TEXT,
    "Other" INTEGER DEFAULT 10,
    'SortId' REAL,
    TagsTree,
    'Enabled' INTEGER DEFAULT(1)
);
CREATE TABLE "Tags" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "ConnectionId" INTEGER DEFAULT 0,
    "DataType" INTEGER DEFAULT 3,
    "Length" INTEGER DEFAULT 2,
    "ArrayCount" INTEGER DEFAULT 1,
    "Address" TEXT DEFAULT ('<No address>'),
    "AcquisitionCycleId" INTEGER DEFAULT 3,
    "AcquisitionMode" INTEGER DEFAULT 1,
    "DataLogId" INTEGER DEFAULT -1,
    "LoggingCycleId" INTEGER DEFAULT 3,
    "LoggingAcquisitionMode" INTEGER DEFAULT 2,
    "UpperLimit" TEXT DEFAULT ('<No limit>#0'),
    "UpperLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LowerLimit" TEXT DEFAULT ('<No limit>#0'),
    "LowerLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LinearScaling" INTEGER DEFAULT 0,
    "UpperPLCScalingValue" INTEGER DEFAULT 10,
    "LowerPLCScalingValue" INTEGER DEFAULT 0,
    "UpperHMIScalingValue" INTEGER DEFAULT 100,
    "LowerHMIScalingValue" INTEGER DEFAULT 0,
    "StartValue" TEXT,
    "Retain" INTEGER DEFAULT 0,
    "Driver" TEXT DEFAULT('SIMATIC S7 200'),
    "GroupId" INTEGER DEFAULT 2,
    "Comment" TEXT DEFAULT '',
    'SortId' REAL,
    'IndexTagId' INTEGER DEFAULT(-1)
);
CREATE TABLE "Tags_Array" (
    "Id" INTEGER,
    "Name" TEXT,
    "ConnectionId" INTEGER DEFAULT 0,
    "DataType" INTEGER DEFAULT 3,
    "Length" INTEGER DEFAULT 2,
    "ArrayCount" INTEGER DEFAULT 1,
    "Address" TEXT DEFAULT ('<No address>'),
    "AcquisitionCycleId" INTEGER DEFAULT 3,
    "AcquisitionMode" INTEGER DEFAULT 1,
    "DataLogId" INTEGER DEFAULT -1,
    "LoggingCycleId" INTEGER DEFAULT 3,
    "LoggingAcquisitionMode" INTEGER DEFAULT 2,
    "UpperLimit" TEXT DEFAULT ('<No limit>#0'),
    "UpperLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LowerLimit" TEXT DEFAULT ('<No limit>#0'),
    "LowerLimitAlarm" TEXT DEFAULT ('0#-1'),
    "LinearScaling" INTEGER DEFAULT 0,
    "UpperPLCScalingValue" INTEGER DEFAULT 10,
    "LowerPLCScalingValue" INTEGER DEFAULT 0,
    "UpperHMIScalingValue" INTEGER DEFAULT 100,
    "LowerHMIScalingValue" INTEGER DEFAULT 0,
    "StartValue" TEXT,
    "Retain" INTEGER DEFAULT 0,
    "Driver" TEXT DEFAULT('SIMATIC S7 200'),
    "GroupId" INTEGER DEFAULT 2,
    "Comment" TEXT,
    "PId" INTEGER,
    'IndexTagId' INTEGER DEFAULT(-1)
);
CREATE TABLE "Cycles" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "CycleTime" INTEGER NOT NULL DEFAULT 1,
    "CycleUnit" INTEGER DEFAULT 1,
    "Name" TEXT,
    "Comment" TEXT DEFAULT '',
    'SortId' REAL
);
CREATE TABLE "AlarmClasses" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "DisplayName" TEXT,
    "Acknowledgment" INTEGER DEFAULT 0,
    "LogId" INTEGER DEFAULT -1,
    "C color" TEXT DEFAULT ('#ff0000'),
    "CD color" TEXT DEFAULT ('#ff0000'),
    "CA color" TEXT DEFAULT ('#000000'),
    "CDA color" TEXT DEFAULT ('#000000'),
    "C text" TEXT DEFAULT ('C'),
    "D text" TEXT DEFAULT ('D'),
    "A text" TEXT DEFAULT ('A'),
    "Number" INTEGER,
    'SortId' REAL
);
CREATE TABLE "AnalogAlarms" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Text" TEXT,
    "Number" INTEGER,
    "Class" INTEGER DEFAULT 1,
    "TriggerTag" INTEGER DEFAULT -1,
    "LimitValue" TEXT DEFAULT ('<No limit>#0'),
    "TriggerMode" INTEGER DEFAULT 1,
    "HysteresisMode" INTEGER DEFAULT 0,
    "Hysteresis" INTEGER DEFAULT 0,
    "HysteresisInPercent" INTEGER DEFAULT 0,
    "Delay" INTEGER DEFAULT 0,
    "Infotext" TEXT DEFAULT '',
    "AlarmGroup" INTEGER DEFAULT -1,
    "Acknowledgment" INTEGER DEFAULT 1,
    "DataType" INTEGER DEFAULT -1,
    'SortId' REAL
);
CREATE TABLE "DiscreteAlarms" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Text" TEXT,
    "Number" INTEGER,
    "Class" INTEGER DEFAULT 1,
    "TriggerTag" INTEGER DEFAULT -1,
    "TriggerBit" INTEGER DEFAULT -1,
    "Infotext" TEXT DEFAULT '',
    "AlarmGroup" INTEGER DEFAULT -1,
    "HMIAckTag" INTEGER DEFAULT -1,
    "HMIAckBit" INTEGER DEFAULT -1,
    "PLCAckTag" INTEGER DEFAULT -1,
    "PLCAckBit" INTEGER DEFAULT -1,
    "ConnectionId" INTEGER DEFAULT -1,
    "Acknowledgment" INTEGER DEFAULT 1,
    "DataType" INTEGER DEFAULT -1,
    'SortId' REAL,
    'TriggerMode' INTEGER DEFAULT(0)
);
CREATE TABLE "PhysicalDevices" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "Properties" BLOB
);
CREATE TABLE "i18n" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "ClassName" TEXT,
    "RefId" TEXT,
    "propName" TEXT,
    "i18n_1" TEXT,
    "i18n_2" TEXT,
    "i18n_3" TEXT,
    "i18n_4" TEXT
);
CREATE TABLE "ScreenFolder" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);
CREATE TABLE "ScreenList" (
    "Id" INTEGER PRIMARY KEY,
    "Name" TEXT,
    "Data" BLOB,
    "FolderId" INTEGER,
    "Password" BLOB
);
CREATE TABLE "Screen" (
    "Id" INTEGER PRIMARY KEY,
    "ScreenId" INTEGER,
    "Name" TEXT,
    "ClassName" TEXT,
    "Data" BLOB
);
CREATE TABLE "ScriptList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);
CREATE TABLE "DataLogs" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);
CREATE TABLE "Trends" ("Name" TEXT, "TrendType" INTEGER);
"""

#: ``i18n`` fixtures shared by the i18n tests (``-100`` is a system row).
I18N_SEED_ROWS = (
    (-100, "ScreenScene", "10", "text", "Start", "启动", None, "S4"),
    (1, "ScreenScene", "10", "text", "Start", "启动", None, "S4"),
    (2, "ScreenScene", "10", "onText", "StartPressed", "按下启动", None, "S4"),
    (3, "ScreenScene", "11", "text", "Title", "标题", None, "S4"),
    (4, "ScreenList", "1", "title", "Main", "主画面", None, "S4"),
    (5, "AnalogAlarms", "1", "Text", "Speed high", "速度超限", None, "S4"),
    (6, "ScreenScene", "12", "text", "Save", "保存", None, None),
    (7, "ScreenScene", "10", "clicked", None, "", None, None),
)


def _seed_vendor_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(VENDOR_SCHEMA)
    con.executemany(
        'INSERT INTO "Connections" (Id, Name, SortId) VALUES (?, ?, ?)',
        [(-1, "<Undefined>", -1.0), (0, "<Internal tag>", 0.0)],
    )
    con.execute(
        'INSERT INTO "Tags" (Id, Name, ConnectionId, Driver) '
        "VALUES (-1, '<Undefined>', -2, 'SIMATIC S7 200')"
    )
    con.executemany(
        'INSERT INTO "Cycles" (Id, CycleTime, CycleUnit, Name, Comment, SortId) '
        "VALUES (?, ?, ?, ?, '', ?)",
        [
            (-1, 1, 1, "<Undefined>", -1.0),
            (1, 1, 3, "1h", 1.0),
            (2, 1, 2, "1min", 2.0),
            (3, 1, 1, "1s", 3.0),
            (4, 10, 1, "10s", 4.0),
            (5, 100, 0, "100ms", 5.0),
        ],
    )
    con.executemany(
        'INSERT INTO "AlarmClasses" (Id, Name, Acknowledgment, LogId) '
        "VALUES (?, ?, ?, -1)",
        [(1, "Errors", 1), (2, "Warnings", 0), (3, "System", 0)],
    )
    con.executemany(
        'INSERT INTO "PhysicalDevices" (Id, Name, Properties) VALUES (?, ?, NULL)',
        [(1, "Ethernet"), (2, "COM1"), (3, "COM2"), (4, "COM3")],
    )
    con.executemany(
        'INSERT INTO "ScreenFolder" (Id, Name) VALUES (?, ?)',
        [(-1, "<Undefined>"), (0, "Screen in Screens"), (1, "Popup Screens"),
         (2, "Templates"), (3, "Keyboard Screens")],
    )
    con.executemany(
        'INSERT INTO "ScreenList" (Id, Name, Data, FolderId, Password) '
        "VALUES (?, ?, NULL, -1, NULL)",
        [(-2, ""), (-1, "<Undefined>"), (1, "主画面"), (2, "设置")],
    )
    con.executemany(
        'INSERT INTO "Screen" (Id, ScreenId, Name, ClassName, Data) '
        "VALUES (?, ?, ?, ?, NULL)",
        [
            (-1, -1, "<Undefined>", None),
            (10, 1, "btn_start", "BitButton"),
            (11, 1, "txt_title", "TextField"),
            (12, 2, "btn_save", "Button"),
        ],
    )
    con.executemany(
        'INSERT INTO "i18n" '
        "(Id, ClassName, RefId, propName, i18n_1, i18n_2, i18n_3, i18n_4) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        I18N_SEED_ROWS,
    )
    return con


def _write_engineering(
    con: sqlite3.Connection,
) -> tuple[dict[str, int], dict[str, int]]:
    connection_ids = write_connections(
        con,
        [
            ConnectionSpec(
                name="PLC_H5U", driver="h5u", ip="192.168.1.10", station=1,
                comment="main line",
            ),
            ConnectionSpec(
                name="PLC_MB", driver="modbus tcp", ip="192.168.1.20",
                port=502, station=1, params={"unitId": 5},
            ),
            ConnectionSpec(
                name="RTU", driver="modbus rtu", interface="COM2",
                station=2, timeout_ms=500,
            ),
        ],
    )
    tag_ids = write_tags(
        con,
        [
            TagSpec(
                name="Speed", data_type="word", connection="PLC_H5U",
                address="D100", min_value=0, max_value=100, cycle="100ms",
                comment="speed",
            ),
            TagSpec(name="Start", data_type="bit", retain=True, start_value=True),
            TagSpec(name="Code", data_type="string", length=12, start_value="ABC"),
            TagSpec(name="Count", data_type="int32", start_value=7),
            TagSpec(
                name="Level", data_type="uint16", connection="PLC_MB",
                address="4x 1",
            ),
        ],
        connection_ids,
    )
    write_alarms(
        con,
        [
            AlarmSpec(
                kind="analog", text="速度超限", tag="Speed", limit=80,
                limit_mode="high", alarm_class="Warnings", delay=2,
                info_text="检查驱动", acknowledgment=False,
            ),
            AlarmSpec(
                kind="analog", text="Speed low", tag="Speed", limit=5,
                limit_mode="low",
            ),
            AlarmSpec(
                kind="discrete", text="启动中", tag="Start", number=7,
                alarm_class="System", acknowledgment=False,
            ),
            AlarmSpec(
                kind="discrete", text="Level bit 3", tag="Level", number=9,
                trigger_bit=3, trigger_mode=1,
            ),
        ],
        tag_ids,
    )
    return connection_ids, tag_ids


def _connection_rows(con: sqlite3.Connection) -> list[tuple]:
    return con.execute(
        'SELECT Name, Driver, Online, Data, Comment, oldDriver, Interface, '
        'Other, Enabled FROM "Connections" WHERE Id > 0 ORDER BY Id'
    ).fetchall()


def _tag_rows(con: sqlite3.Connection) -> list[tuple]:
    return con.execute(
        'SELECT Name, ConnectionId, DataType, Length, Address, '
        'AcquisitionCycleId, UpperLimit, LowerLimit, StartValue, Retain, '
        'Driver, Comment FROM "Tags" WHERE Id > 0 ORDER BY Id'
    ).fetchall()


def _alarm_rows_by_name(con: sqlite3.Connection) -> dict[str, dict[str, object]]:
    tag_names = {
        int(row_id): str(name)
        for row_id, name in con.execute(
            'SELECT Id, Name FROM "Tags" WHERE Id > 0'
        ).fetchall()
    }
    class_names = {
        int(row_id): str(name)
        for row_id, name in con.execute(
            'SELECT Id, Name FROM "AlarmClasses"'
        ).fetchall()
    }
    result: dict[str, dict[str, object]] = {}
    for row in con.execute(
        'SELECT Text, Number, Class, TriggerTag, LimitValue, TriggerMode, '
        'Delay, Infotext, Acknowledgment FROM "AnalogAlarms" ORDER BY Id'
    ).fetchall():
        result[f"analog:{row[1]}"] = {
            "number": row[1],
            "class": class_names.get(int(row[2]), row[2]),
            "tag": tag_names.get(int(row[3]), row[3]),
            "limit": row[4],
            "mode": row[5],
            "delay": row[6],
            "info": row[7],
            "ack": row[8],
        }
    for row in con.execute(
        'SELECT Text, Number, Class, TriggerTag, TriggerBit, Infotext, '
        'Acknowledgment, TriggerMode FROM "DiscreteAlarms" ORDER BY Id'
    ).fetchall():
        result[f"discrete:{row[1]}"] = {
            "number": row[1],
            "class": class_names.get(int(row[2]), row[2]),
            "tag": tag_names.get(int(row[3]), row[3]),
            "bit": row[4],
            "info": row[5],
            "ack": row[6],
            "mode": row[7],
        }
    return result


def _alarm_i18n_texts(con: sqlite3.Connection) -> dict[tuple[str, str, str], str]:
    return {
        (str(class_name), str(ref_id), str(prop_name)): str(value)
        for class_name, ref_id, prop_name, value in con.execute(
            'SELECT ClassName, RefId, propName, i18n_2 FROM "i18n" '
            "WHERE ClassName IN ('AnalogAlarms', 'DiscreteAlarms')"
        ).fetchall()
        if value is not None
    }


class TestLanguageResolution(unittest.TestCase):
    def test_standard_aliases_and_explicit_columns(self) -> None:
        cases = {
            "en_US": "i18n_1",
            "en": "i18n_1",
            "EN_us": "i18n_1",
            "zh_CN": "i18n_2",
            "zh": "i18n_2",
            "ZH": "i18n_2",
            "zh_TW": "i18n_3",
            "i18n_1": "i18n_1",
            "i18n_7": "i18n_7",
            "I18N_32": "i18n_32",
            "  zh_CN  ": "i18n_2",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(resolve_lang_column(raw), expected)
                self.assertIn(expected, LANG_COLUMNS)

    def test_rejects_unknown_alias_and_out_of_range_column(self) -> None:
        for raw in ("en_GB", "fr", "i18n_0", "i18n_33", "i18n_x", "", "  ", None, 2):
            with self.subTest(raw=raw):
                with self.assertRaises(HmiprojI18nError):
                    resolve_lang_column(raw)  # type: ignore[arg-type]


class TestI18nExport(unittest.TestCase):
    def _seed(self) -> sqlite3.Connection:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        return con

    def test_export_filters_system_and_links_screen_scene(self) -> None:
        entries = export_i18n_entries(self._seed())
        self.assertEqual(
            [entry.entry_id for entry in entries], [1, 2, 3, 4, 5, 6, 7]
        )
        self.assertTrue(all(isinstance(entry, I18nEntry) for entry in entries))

        first = entries[0]
        self.assertEqual(first.class_name, "ScreenScene")
        self.assertEqual(first.ref_id, "10")
        self.assertEqual(first.prop_name, "text")
        self.assertEqual(
            first.translations,
            {"i18n_1": "Start", "i18n_2": "启动", "i18n_4": "S4"},
        )
        self.assertEqual(first.screen_name, "主画面")
        self.assertEqual(first.control_name, "btn_start")

        # Non ScreenScene rows never gain a (screen, control) attribution.
        screen_list_row = next(entry for entry in entries if entry.entry_id == 4)
        self.assertIsNone(screen_list_row.screen_name)
        self.assertIsNone(screen_list_row.control_name)

        # Blank cells are omitted from translations.
        self.assertEqual(
            next(entry for entry in entries if entry.entry_id == 7).translations, {}
        )

        scene_only = export_i18n_entries(self._seed(), class_names=["ScreenScene"])
        self.assertEqual(
            [entry.entry_id for entry in scene_only], [1, 2, 3, 6, 7]
        )
        with_system = export_i18n_entries(self._seed(), include_system=True)
        self.assertEqual(with_system[0].entry_id, -100)
        self.assertEqual(len(with_system), len(entries) + 1)

        payload = first.to_dict()
        self.assertEqual(
            payload,
            {
                "entry_id": 1,
                "class_name": "ScreenScene",
                "ref_id": "10",
                "prop_name": "text",
                "translations": {
                    "i18n_1": "Start",
                    "i18n_2": "启动",
                    "i18n_4": "S4",
                },
                "screen_name": "主画面",
                "control_name": "btn_start",
            },
        )

    def test_audit_counts_each_missing_entry_and_language(self) -> None:
        report = audit_i18n_completeness(
            export_i18n_entries(self._seed()), ["en_US", "zh_CN", "zh_TW"]
        )
        self.assertIsInstance(report, I18nAuditReport)
        self.assertEqual(report.total_entries, 7)
        self.assertEqual(
            report.active_languages, ("i18n_1", "i18n_2", "i18n_3")
        )
        self.assertEqual(
            report.missing_by_language,
            {"i18n_1": 1, "i18n_2": 1, "i18n_3": 7},
        )
        self.assertEqual(len(report.missing_entries), 9)
        entry_7 = [
            item for item in report.missing_entries if item["entry_id"] == 7
        ]
        self.assertEqual(
            sorted(item["language"] for item in entry_7),
            ["i18n_1", "i18n_2", "i18n_3"],
        )
        self.assertEqual(entry_7[0]["screen_name"], "主画面")
        self.assertEqual(entry_7[0]["control_name"], "btn_start")
        json.dumps(report.to_dict(), ensure_ascii=False)

        # Duplicate aliases collapse to one active column.
        deduped = audit_i18n_completeness(export_i18n_entries(self._seed()),
                                         ["en", "en_US", "zh"])
        self.assertEqual(deduped.active_languages, ("i18n_1", "i18n_2"))

    def test_apply_updates_only_requested_columns(self) -> None:
        con = self._seed()
        result = apply_i18n_translations(
            con, [{"entry_id": 1, "translations": {"zh_CN": "开始"}}]
        )
        self.assertEqual(
            result, I18nUpdateResult(updated_rows=1, updated_cells=1,
                                     skipped_missing_ids=())
        )
        self.assertEqual(
            con.execute(
                'SELECT i18n_1, i18n_2, i18n_3, i18n_4 FROM "i18n" WHERE Id=1'
            ).fetchone(),
            ("Start", "开始", None, "S4"),
        )

        named = apply_i18n_translations(
            con,
            [
                {
                    "screen": "主画面",
                    "control": "txt_title",
                    "prop_name": "text",
                    "translations": {"en": "Title EN"},
                }
            ],
        )
        self.assertEqual(named.updated_rows, 1)
        self.assertEqual(
            con.execute(
                'SELECT i18n_1, i18n_2, i18n_3, i18n_4 FROM "i18n" WHERE Id=3'
            ).fetchone(),
            ("Title EN", "标题", None, "S4"),
        )

        # Idempotent updates do not report a change.
        noop = apply_i18n_translations(
            con, [{"entry_id": 1, "translations": {"zh_CN": "开始"}}]
        )
        self.assertEqual(noop, I18nUpdateResult(0, 0, ()))

        # Missing ids are reported, not fatal.
        missing = apply_i18n_translations(
            con,
            [
                {"entry_id": 999, "translations": {"zh_CN": "x"}},
                {"entry_id": 1, "lang": "zh_TW", "text": "開始"},
            ],
        )
        self.assertEqual(missing.skipped_missing_ids, (999,))
        self.assertEqual((missing.updated_rows, missing.updated_cells), (1, 1))
        self.assertEqual(
            con.execute('SELECT i18n_3 FROM "i18n" WHERE Id=1').fetchone()[0],
            "開始",
        )

        # ``None`` clears a cell without touching the neighbouring languages.
        cleared = apply_i18n_translations(
            con, [{"entry_id": 1, "translations": {"zh_TW": None}}]
        )
        self.assertEqual((cleared.updated_rows, cleared.updated_cells), (1, 1))
        self.assertEqual(
            con.execute(
                'SELECT i18n_1, i18n_2, i18n_3, i18n_4 FROM "i18n" WHERE Id=1'
            ).fetchone(),
            ("Start", "开始", None, "S4"),
        )

        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(
                con, [{"entry_id": 1, "translations": {"en_GB": "x"}}]
            )
        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(
                con, [{"entry_id": 1, "translations": {"i18n_9": "x"}}]
            )
        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(
                con,
                [{"screen": "Missing", "control": "x", "translations": {"en": "x"}}],
            )
        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(
                con,
                [{"screen": "主画面", "control": "Missing",
                  "translations": {"en": "x"}}],
            )
        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(con, [{"translations": {"en": "x"}}])

    def test_missing_i18n_table_raises(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        with self.assertRaises(HmiprojI18nError):
            export_i18n_entries(con)
        with self.assertRaises(HmiprojI18nError):
            apply_i18n_translations(
                con, [{"entry_id": 1, "translations": {"en": "x"}}]
            )


class TestEngineeringConnectionExport(unittest.TestCase):
    def test_connections_roundtrip_is_byte_exact(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        _write_engineering(con)

        exported, unsupported, warnings = export_connections(con)
        self.assertEqual(unsupported, [])
        self.assertEqual(warnings, [])
        self.assertEqual([item["name"] for item in exported],
                         ["PLC_H5U", "PLC_MB", "RTU"])
        self.assertEqual([item["driver"] for item in exported], [
            "Inovance H5uTcp", "MODBUS TCP/IP", "MODBUS RTU Base1",
        ])
        h5u, mb, rtu = exported
        self.assertIsNone(h5u["interface"])
        self.assertEqual(h5u["ip"], "192.168.1.10")
        self.assertEqual(h5u["port"], 12939)
        self.assertEqual(h5u["station"], 1)
        self.assertEqual(h5u["timeout_ms"], 100)
        self.assertEqual(h5u["comment"], "main line")
        self.assertTrue(h5u["enabled"])
        self.assertEqual(h5u["params"]["readCount"], 120)
        self.assertNotIn("IP_Address", h5u["params"])
        self.assertNotIn("addrDisplayMode", h5u["params"])
        self.assertEqual(mb["port"], 502)
        self.assertIsNone(mb["timeout_ms"])
        self.assertEqual(mb["params"]["unitId"], 5)
        self.assertEqual(rtu["interface"], "COM2")
        self.assertEqual(rtu["timeout_ms"], 500)
        self.assertEqual(rtu["station"], 2)
        self.assertIsNone(rtu["ip"])
        for item in exported:
            self.assertIsInstance(ConnectionSpec.from_dict(item), ConnectionSpec)

        before = _connection_rows(con)
        fresh = _seed_vendor_db()
        self.addCleanup(fresh.close)
        write_connections(fresh, [ConnectionSpec.from_dict(item) for item in exported])
        self.assertEqual(_connection_rows(fresh), before)

    def test_unknown_driver_and_bad_blob_are_reported_not_fatal(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        write_connections(
            con, [ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.10")]
        )
        con.execute(
            'INSERT INTO "Connections" (Id, Name, Driver, Data, Interface) '
            "VALUES (?, ?, ?, ?, ?)",
            (7, "LegacyPLC", "AllenBradley DF1", None, "Ethernet"),
        )
        con.execute(
            'INSERT INTO "Connections" (Id, Name, Driver, Data, Interface) '
            "VALUES (?, ?, ?, ?, ?)",
            (8, "Broken", "MODBUS TCP/IP", b"not-a-qvariant-map", "Ethernet"),
        )
        # A legacy alias in the Driver column resolves to its canonical name.
        con.execute(
            'UPDATE "Connections" SET Driver=? WHERE Name=?', ("H5U", "PLC")
        )

        exported, unsupported, warnings = export_connections(con)
        self.assertEqual([item["name"] for item in exported], ["PLC", "LegacyPLC"])
        self.assertEqual(exported[0]["driver"], "Inovance H5uTcp")
        self.assertNotIn("driver_mode", exported[0])
        # An unknown driver with a missing (tolerated) Data blob is exported in
        # raw passthrough mode instead of being dropped.
        legacy = exported[1]
        self.assertEqual(legacy["driver"], "AllenBradley DF1")
        self.assertEqual(legacy["driver_mode"], "raw")
        self.assertEqual(legacy["interface"], "Ethernet")
        self.assertEqual(
            [(item["id"], item["name"], item["driver"]) for item in unsupported],
            [(8, "Broken", "MODBUS TCP/IP")],
        )
        self.assertIn("could not be decoded", unsupported[0]["reason"])
        self.assertEqual(len(warnings), 3)
        self.assertTrue(
            any("raw passthrough mode" in warning for warning in warnings),
            msg=warnings,
        )
        self.assertIn(8, [item["id"] for item in unsupported])


class TestEngineeringTagExport(unittest.TestCase):
    def test_tag_fields_and_roundtrip(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        _write_engineering(con)

        tags, warnings = export_tags(con)
        self.assertEqual(warnings, [])
        by_name = {tag["name"]: tag for tag in tags}
        self.assertEqual(by_name["Speed"]["data_type"], "Word")
        self.assertEqual(by_name["Speed"]["connection"], "PLC_H5U")
        self.assertEqual(by_name["Speed"]["address"], "D 100")
        self.assertEqual(by_name["Speed"]["cycle"], "100ms")
        self.assertEqual(by_name["Speed"]["min_value"], 0.0)
        self.assertEqual(by_name["Speed"]["max_value"], 100.0)
        self.assertEqual(by_name["Speed"]["comment"], "speed")
        self.assertIsNone(by_name["Start"]["connection"])
        self.assertIsNone(by_name["Start"]["address"])
        self.assertTrue(by_name["Start"]["retain"])
        self.assertIs(by_name["Start"]["start_value"], True)
        self.assertEqual(by_name["Start"]["cycle"], "1s")
        self.assertEqual(by_name["Code"]["data_type"], "String")
        self.assertEqual(by_name["Code"]["length"], 12)
        self.assertEqual(by_name["Code"]["start_value"], "ABC")
        self.assertEqual(by_name["Count"]["start_value"], 7)
        self.assertEqual(by_name["Level"]["connection"], "PLC_MB")
        self.assertEqual(by_name["Level"]["address"], "4x 1")
        for tag in tags:
            self.assertIsInstance(TagSpec.from_dict(tag), TagSpec)

        # Data-type code mapping matches the vendor table and the writer.
        self.assertEqual(
            {code: name for code, name in TAG_DATA_TYPE_BY_CODE.items()},
            {1: "Int8", 2: "UInt8", 3: "Word", 4: "UInt16", 5: "Int32",
             6: "UInt32", 7: "Float", 8: "Double", 9: "Bit", 10: "String"},
        )
        for name, code in {
            "Bit": 9, "Word": 3, "UInt16": 4, "Int32": 5,
            "Float": 7, "Double": 8, "String": 10,
        }.items():
            self.assertEqual(TAG_DATA_TYPE_CODES[name][0], code)

        before = _tag_rows(con)
        fresh = _seed_vendor_db()
        self.addCleanup(fresh.close)
        connection_ids = write_connections(
            fresh, [ConnectionSpec.from_dict(item) for item in
                    export_connections(con)[0]]
        )
        write_tags(fresh, [TagSpec.from_dict(tag) for tag in tags], connection_ids)
        self.assertEqual(_tag_rows(fresh), before)

    def test_skips_unknown_type_and_dangling_connection(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        write_connections(
            con, [ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.10")]
        )
        con.execute(
            'INSERT INTO "Tags" (Id, Name, ConnectionId, DataType, Address) '
            "VALUES (?, ?, 0, ?, '<No address>')",
            (50, "BadType", 99),
        )
        con.execute(
            'INSERT INTO "Tags" (Id, Name, ConnectionId, DataType, Address) '
            "VALUES (?, ?, ?, 3, 'D1')",
            (51, "GhostConn", 42),
        )
        con.execute(
            'INSERT INTO "Tags" (Id, Name, ConnectionId, DataType, Address) '
            "VALUES (?, ?, 0, 3, '<No address>')",
            (52, "Good"),
        )
        tags, warnings = export_tags(con)
        self.assertEqual([tag["name"] for tag in tags], ["Good"])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("unsupported DataType" in item for item in warnings))
        self.assertTrue(any("no declared connection" in item for item in warnings))


class TestEngineeringAlarmExport(unittest.TestCase):
    def test_alarm_fields_and_roundtrip(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        _write_engineering(con)

        alarms, warnings = export_alarms(con)
        self.assertEqual(warnings, [])
        self.assertEqual(
            [alarm["kind"] for alarm in alarms],
            ["discrete", "discrete", "analog", "analog"],
        )
        by_text = {alarm["text"]: alarm for alarm in alarms}
        self.assertEqual(set(by_text), {"启动中", "Level bit 3", "速度超限",
                                         "Speed low"})

        chinese = by_text["速度超限"]
        self.assertEqual(chinese["kind"], "analog")
        self.assertEqual(chinese["tag"], "Speed")
        self.assertEqual(chinese["number"], 1)
        self.assertEqual(chinese["alarm_class"], "Warnings")
        self.assertEqual(chinese["limit"], 80.0)
        self.assertEqual(chinese["limit_mode"], "high")
        self.assertEqual(chinese["delay"], 2)
        self.assertEqual(chinese["info_text"], "检查驱动")
        self.assertFalse(chinese["acknowledgment"])

        low = by_text["Speed low"]
        self.assertEqual(low["limit"], 5.0)
        self.assertEqual(low["limit_mode"], "low")
        self.assertTrue(low["acknowledgment"])

        discrete = by_text["启动中"]
        self.assertEqual(discrete["kind"], "discrete")
        self.assertEqual(discrete["tag"], "Start")
        self.assertEqual(discrete["number"], 7)
        self.assertEqual(discrete["alarm_class"], "System")
        self.assertEqual(discrete["trigger_bit"], 0)
        self.assertFalse(discrete["acknowledgment"])
        self.assertEqual(discrete["info_text"], "")

        bit3 = by_text["Level bit 3"]
        self.assertEqual(bit3["trigger_bit"], 3)
        self.assertEqual(bit3["trigger_mode"], 1)

        for alarm in alarms:
            self.assertIsInstance(AlarmSpec.from_dict(alarm), AlarmSpec)

        before = _alarm_rows_by_name(con)
        before_i18n = _alarm_i18n_texts(con)
        fresh = _seed_vendor_db()
        self.addCleanup(fresh.close)
        connections = [ConnectionSpec.from_dict(item)
                       for item in export_connections(con)[0]]
        connection_ids = write_connections(fresh, connections)
        tag_ids = write_tags(
            fresh, [TagSpec.from_dict(tag) for tag in export_tags(con)[0]],
            connection_ids,
        )
        write_alarms(
            fresh, [AlarmSpec.from_dict(alarm) for alarm in alarms], tag_ids
        )
        self.assertEqual(_alarm_rows_by_name(fresh), before)
        self.assertEqual(_alarm_i18n_texts(fresh), before_i18n)

    def test_xml_text_fallback_and_unrepresentable_rows_are_skipped(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        tag_ids = write_tags(
            con,
            [
                TagSpec(name="Speed", data_type="word"),
                TagSpec(name="Start", data_type="bit"),
                TagSpec(name="Ref", data_type="word"),
            ],
        )
        # Drop the seeded alarm i18n rows so the Text column XML is the only
        # source for the following alarms.
        con.execute(
            'DELETE FROM "i18n" WHERE ClassName IN (?, ?)',
            ("AnalogAlarms", "DiscreteAlarms"),
        )
        con.execute(
            'INSERT INTO "AlarmClasses" (Id, Name, Acknowledgment, LogId) '
            "VALUES (9, 'Custom', 0, -1)"
        )
        # Valid analog row whose text exists only in the <i18n> XML column.
        con.execute(
            'INSERT INTO "AnalogAlarms" '
            "(Id, Text, Number, Class, TriggerTag, LimitValue, TriggerMode, "
            "Delay, Infotext, Acknowledgment, DataType) "
            "VALUES (1, ?, 3, 1, ?, '12.5#1', 0, 0, '', 1, 3)",
            (i18n_text("XML 报警"), tag_ids["Speed"]),
        )
        # Tag-reference limit (#2) exports as limit_tag; dangling #2 and no-limit (#0) are skipped.
        for row_id, limit in (
            (2, f"{tag_ids['Ref']}#2"),
            (3, "<No limit>#0"),
            (4, "9999#2"),
        ):
            con.execute(
                'INSERT INTO "AnalogAlarms" '
                "(Id, Text, Number, Class, TriggerTag, LimitValue, TriggerMode, "
                "Delay, Infotext, Acknowledgment, DataType) "
                "VALUES (?, ?, ?, 1, ?, ?, 1, 0, '', 1, 3)",
                (row_id, f"alarm_{row_id}", row_id, tag_ids["Speed"], limit),
            )
        # Dangling tag reference and a custom class id.
        con.execute(
            'INSERT INTO "DiscreteAlarms" '
            "(Id, Text, Number, Class, TriggerTag, TriggerBit, Infotext, "
            "Acknowledgment, DataType, TriggerMode) "
            "VALUES (1, 'ghost', 1, 1, 999, 0, '', 1, 3, 0)"
        )
        con.execute(
            'INSERT INTO "DiscreteAlarms" '
            "(Id, Text, Number, Class, TriggerTag, TriggerBit, Infotext, "
            "Acknowledgment, DataType, TriggerMode) "
            "VALUES (2, 'custom class', 2, 9, ?, 0, '', 1, 9, 0)",
            (tag_ids["Start"],),
        )
        alarms, warnings = export_alarms(con)
        self.assertEqual(len(alarms), 3)
        xml_alarm = next(alarm for alarm in alarms if alarm["text"] == "XML 报警")
        self.assertEqual(xml_alarm["limit"], 12.5)
        self.assertEqual(xml_alarm["limit_mode"], "low")
        dyn_alarm = next(alarm for alarm in alarms if alarm["text"] == "alarm_2")
        self.assertIsNone(dyn_alarm["limit"])
        self.assertEqual(dyn_alarm["limit_tag"], "Ref")
        self.assertIsInstance(AlarmSpec.from_dict(dyn_alarm), AlarmSpec)
        custom = next(alarm for alarm in alarms if alarm["text"] == "custom class")
        self.assertEqual(custom["alarm_class"], "Errors")
        self.assertTrue(any("constant value#1" in item for item in warnings))
        self.assertTrue(any("9999" in item for item in warnings))
        self.assertTrue(any("TriggerTag 999" in item for item in warnings))
        self.assertTrue(any("not one of Errors/Warnings/System" in item
                            for item in warnings))


class TestEngineeringAggregateExport(unittest.TestCase):
    def test_result_stats_and_json_payload(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        _write_engineering(con)
        con.execute('INSERT INTO "ScriptList" (Id, Name) VALUES (1, "main")')
        con.execute('INSERT INTO "DataLogs" (Id, Name) VALUES (1, "log")')
        con.execute('INSERT INTO "Trends" (Name, TrendType) VALUES ("t1", 0)')
        con.execute(
            'INSERT INTO "ScriptList" (Id, Name) VALUES (2, "aux")'
        )

        result = export_engineering_data_from_connection(con)
        self.assertIsInstance(result, EngineeringExportResult)
        self.assertEqual(len(result.connections), 3)
        self.assertEqual(len(result.tags), 5)
        self.assertEqual(len(result.alarms), 4)
        self.assertEqual(result.unsupported_connections, ())
        self.assertEqual(result.warnings, ())
        self.assertEqual(
            result.stats,
            {
                "connections_total": 3,
                "connections": 3,
                "unsupported_connections": 0,
                "tags_total": 5,
                "tags": 5,
                "alarm_classes": 3,
                "alarms": 4,
                "discrete_alarms": 2,
                "analog_alarms": 2,
                "script_list": 2,
                "data_logs": 1,
                "trends": 1,
            },
        )
        payload = result.to_dict()
        self.assertEqual(payload["stats"]["tags"], 5)
        json.dumps(payload, ensure_ascii=False)

        # The exported dictionaries feed the canonical model and validator
        # without any further massaging.
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_name": "Main",
                        "widgets": [
                            {"type": "text", "x": 0, "y": 0, "width": 10,
                             "height": 10, "text": "x"}
                        ],
                    }
                ],
                "connections": list(result.connections),
                "tags": list(result.tags),
                "alarms": list(result.alarms),
            }
        )
        validation = validate_project(project)
        self.assertTrue(
            validation.valid,
            msg=[asdict(issue) for issue in validation.errors],
        )

    def test_missing_tables_degrade_to_warnings(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript(
            'CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"ConnectionId" INTEGER DEFAULT 0, "DataType" INTEGER, '
            '"Length" INTEGER, "Address" TEXT, "AcquisitionCycleId" INTEGER, '
            '"UpperLimit" TEXT, "LowerLimit" TEXT, "StartValue" TEXT, '
            '"Retain" INTEGER, "Driver" TEXT, "Comment" TEXT);'
        )
        con.execute(
            'INSERT INTO "Tags" (Id, Name, ConnectionId, DataType, Address) '
            "VALUES (1, 'Local', 0, 3, '<No address>')"
        )
        result = export_engineering_data_from_connection(con)
        self.assertEqual(len(result.tags), 1)
        self.assertEqual(result.connections, ())
        self.assertEqual(result.alarms, ())
        self.assertEqual(result.stats["connections"], 0)
        self.assertEqual(result.stats["tags"], 1)
        self.assertTrue(any("Connections" in item for item in result.warnings))
        self.assertTrue(any("Alarms" in item for item in result.warnings))

    def test_strict_readers_raise_on_missing_tables(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        for reader in (export_connections, export_tags, export_alarms):
            with self.subTest(reader=reader.__name__):
                with self.assertRaises(EngineeringDataError):
                    reader(con)


class TestLiveI18nAndEngineeringExport(unittest.TestCase):
    """Encrypted-project integration: export + i18n update roundtrip."""

    def _skip_reason(self) -> str | None:
        if discover_default_base_project() is None:
            return "no installed InoTouchPad examples found"
        try:
            NativeSqliteCodec()
        except HmiprojCodecError as exc:
            return f"vendor sqlite3.dll unavailable: {exc}"
        return None

    def test_default_project_i18n_and_engineering_export(self) -> None:
        reason = self._skip_reason()
        if reason:
            self.skipTest(reason)
        base = discover_default_base_project()
        assert base is not None

        entries = export_i18n_from_hmiproj(base)
        self.assertGreater(len(entries), 0)
        self.assertTrue(all(entry.entry_id >= 0 for entry in entries))
        scene_entries = [
            entry for entry in entries if entry.class_name == "ScreenScene"
        ]
        self.assertGreater(len(scene_entries), 0)
        self.assertTrue(
            any(entry.screen_name and entry.control_name
                for entry in scene_entries)
        )
        report = audit_i18n_completeness(entries, ["en_US", "zh_CN", "zh_TW"])
        self.assertEqual(report.total_entries, len(entries))
        self.assertEqual(len(report.missing_entries),
                         sum(report.missing_by_language.values()))

        result = export_engineering_data(base)
        self.assertIsInstance(result, EngineeringExportResult)
        self.assertGreaterEqual(result.stats["connections_total"], 0)
        self.assertEqual(result.stats["connections"], len(result.connections))
        self.assertEqual(result.stats["tags"], len(result.tags))
        json.dumps(result.to_dict(), ensure_ascii=False)

    def test_rebuilt_project_roundtrip_and_i18n_apply(self) -> None:
        reason = self._skip_reason()
        if reason:
            self.skipTest(reason)
        from itpeasy.backend.file.rebuild import rebuild_from_spec

        base = discover_default_base_project()
        assert base is not None
        codec = NativeSqliteCodec()
        spec = {
            "dsl_version": "1.0",
            "project_name": "V04_I18N_Live",
            "canvas": {"width": 1024, "height": 768},
            "start_screen": "Main",
            "screens": [
                {
                    "screen_name": "Main",
                    "screen_kind": "normal",
                    "screen_id": 1,
                    "canvas": {"width": 1024, "height": 768},
                    "widgets": [
                        {"type": "text", "name": "title", "x": 40, "y": 20,
                         "width": 300, "height": 40, "text": "v0.4 export"},
                        {"type": "number_field", "name": "num_speed", "x": 40,
                         "y": 80, "width": 180, "height": 44, "tag": "Speed"},
                    ],
                }
            ],
            "connections": [
                {"name": "PLC_H5U", "driver": "h5u", "ip": "192.168.1.10",
                 "station": 1},
                {"name": "PLC_MB", "driver": "modbus tcp", "ip": "192.168.1.20",
                 "port": 502, "station": 1, "params": {"unitId": 5}},
            ],
            "tags": [
                {"name": "StartFlag", "data_type": "Bit"},
                {"name": "Speed", "data_type": "Word", "connection": "PLC_H5U",
                 "address": "D100", "min_value": 0, "max_value": 100,
                 "cycle": "100ms"},
                {"name": "CodeText", "data_type": "String", "length": 16},
                {"name": "ModbusWord", "data_type": "Word",
                 "connection": "PLC_MB", "address": "4x 1"},
            ],
            "alarms": [
                {"kind": "discrete", "text": "启动中", "tag": "StartFlag",
                 "number": 1},
                {"kind": "analog", "text": "速度超限", "tag": "Speed",
                 "limit": 80, "limit_mode": "high", "alarm_class": "Warnings",
                 "info_text": "检查驱动"},
            ],
        }
        with tempfile.TemporaryDirectory(prefix="itpeasy_v04_live_") as tmp:
            root = Path(tmp)
            spec_path = root / "spec.json"
            spec_path.write_text(
                json.dumps(spec, ensure_ascii=False), encoding="utf-8"
            )
            rebuilt = rebuild_from_spec(
                spec_path,
                base_project=base,
                out_dir=root / "project",
                allow_unsafe_widgets=True,
            )
            self.assertTrue(rebuilt.integrity_ok)
            self.assertTrue(rebuilt.still_encrypted)
            source = rebuilt.out_project

            result = export_engineering_data(source, codec=codec)
            self.assertEqual(result.unsupported_connections, ())
            self.assertEqual(
                [item["name"] for item in result.connections],
                ["PLC_H5U", "PLC_MB"],
            )
            # The base sample already carries internal tags; the rebuilt copy
            # upserts the declared ones on top of them.
            exported_tag_names = [item["name"] for item in result.tags]
            for expected in ("StartFlag", "Speed", "CodeText", "ModbusWord"):
                self.assertIn(expected, exported_tag_names)
            self.assertEqual([item["kind"] for item in result.alarms],
                             ["discrete", "analog"])
            self.assertEqual(result.stats["script_list"], 1)
            by_tag = {item["name"]: item for item in result.tags}
            self.assertEqual(by_tag["Speed"]["cycle"], "100ms")
            self.assertEqual(by_tag["Speed"]["min_value"], 0.0)
            self.assertEqual(by_tag["Speed"]["max_value"], 100.0)
            self.assertEqual(by_tag["ModbusWord"]["connection"], "PLC_MB")
            analog = next(item for item in result.alarms
                          if item["kind"] == "analog")
            self.assertEqual(analog["limit"], 80.0)
            self.assertEqual(analog["info_text"], "检查驱动")
            self.assertEqual(analog["alarm_class"], "Warnings")
            self.assertEqual(analog["text"], "速度超限")

            # The exported dictionaries feed the canonical model and validator.
            project = ProjectSpec.from_dict(
                {
                    "screens": [
                        {
                            "screen_name": "Main",
                            "widgets": [
                                {"type": "text", "x": 0, "y": 0, "width": 10,
                                 "height": 10, "text": "x"}
                            ],
                        }
                    ],
                    "connections": list(result.connections),
                    "tags": list(result.tags),
                    "alarms": list(result.alarms),
                }
            )
            validation = validate_project(project)
            self.assertTrue(
                validation.valid,
                msg=[asdict(issue) for issue in validation.errors],
            )

            alarm_entries = export_i18n_from_hmiproj(
                source, class_names=["AnalogAlarms", "DiscreteAlarms"], codec=codec
            )
            self.assertEqual(len(alarm_entries), 3)
            analog_text = next(
                entry for entry in alarm_entries
                if entry.class_name == "AnalogAlarms"
                and entry.prop_name == "Text"
                and entry.translations.get("i18n_2") == "速度超限"
            )
            self.assertEqual(
                analog_text.translations["i18n_1"], "速度超限"
            )
            self.assertEqual(
                analog_text.translations["i18n_3"], "速度超限"
            )

            out = root / "project_i18n.hmiproj"
            update = apply_i18n_to_hmiproj(
                source,
                out,
                [{
                    "entry_id": analog_text.entry_id,
                    "translations": {"zh_CN": "速度过高"},
                }],
                codec=codec,
            )
            self.assertEqual(
                update, I18nUpdateResult(1, 1, ())
            )
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))

            after = export_i18n_from_hmiproj(
                out, class_names=["AnalogAlarms", "DiscreteAlarms"], codec=codec
            )
            changed = next(
                entry for entry in after
                if entry.entry_id == analog_text.entry_id
            )
            self.assertEqual(changed.translations["i18n_2"], "速度过高")
            self.assertEqual(changed.translations["i18n_1"], "速度超限")
            self.assertEqual(changed.translations["i18n_3"], "速度超限")

            # Engineering export observes the updated translation immediately.
            after_result = export_engineering_data(out, codec=codec)
            after_analog = next(
                item for item in after_result.alarms if item["kind"] == "analog"
            )
            self.assertEqual(after_analog["text"], "速度过高")


if __name__ == "__main__":
    unittest.main()