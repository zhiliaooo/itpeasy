"""v0.4 Wave 2 tests: history logs, trend channels and recipes.

The offline half builds a stdlib in-memory SQLite database with the exact
V1R7C03SPC2 column sets captured from the installed ``examples/Trend``,
``examples/AlarmLog`` and ``examples/recipe`` projects, so it needs no vendor
DLL.  The live half writes encrypted copies through the M0 plaintext bridge
and skips when InoTouchPad / ``sqlite3.dll`` is unavailable.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.header import is_encrypted
from itpeasy.backend.file.history import (
    AlarmLogSpec,
    DataLogSpec,
    HistoryWriteResult,
    HmiprojHistoryError,
    read_alarm_logs,
    read_data_logs,
    write_alarm_logs,
    write_data_logs,
    write_history_to_hmiproj,
)
from itpeasy.backend.file.recipes import (
    HmiprojRecipeError,
    RecipeElementSpec,
    RecipeRecordSpec,
    RecipeSpec,
    decode_datarecord_values,
    encode_datarecord_values,
    read_recipes,
    write_recipes,
    write_recipes_to_hmiproj,
)
from itpeasy.backend.file.trends import (
    HmiprojTrendError,
    TrendChannelSpec,
    read_trends,
    write_trends,
    write_trends_to_hmiproj,
)
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

#: Exact vendor column sets (V1R7C03SPC2 install; examples/Trend,
#: examples/AlarmLog, examples/recipe, examples/Recipe_func).
VENDOR_SCHEMA = """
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
    "Driver" TEXT DEFAULT('<Internal tag>'),
    "GroupId" INTEGER DEFAULT 2,
    "Comment" TEXT DEFAULT '',
    'SortId' REAL,
    'IndexTagId' INTEGER DEFAULT(-1),
    "IsSwapHLByte" INTEGER DEFAULT(0),
    "StructId" INTEGER DEFAULT(-1),
    "EnableOperationRecord" INTEGER DEFAULT(0)
);
CREATE TABLE "Cycles" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "CycleTime" INTEGER NOT NULL DEFAULT 1,
    "CycleUnit" INTEGER DEFAULT 1,
    "Name" TEXT,
    "Comment" TEXT DEFAULT '',
    'SortId' REAL
);
CREATE TABLE "DataLogs" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "NumOfDataRecordsPerLog" INTEGER DEFAULT 500,
    "Path" INTEGER DEFAULT 0,
    "LoggingMethod" INTEGER DEFAULT 2,
    "FillLevel" INTEGER DEFAULT 90,
    "EnableLoggingAtRuntimeStart" INTEGER DEFAULT 1,
    "ResponseAtRuntimeStart" INTEGER DEFAULT 0,
    "Comment" TEXT DEFAULT '',
    'SortId' REAL
);
CREATE TABLE "AlarmLogs" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "NumOfDataRecordsPerLog" INTEGER DEFAULT 500,
    "Path" INTEGER DEFAULT 0,
    "LogAlarmTextAndErrorLocation" INTEGER DEFAULT 1,
    "LoggingMethod" INTEGER DEFAULT 2,
    "FillLevel" INTEGER DEFAULT 90,
    "EnableLoggingAtRuntimeStart" INTEGER DEFAULT 1,
    "ResponseAtRuntimeStart" INTEGER DEFAULT 0,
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
CREATE TABLE "ScreenList" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Name" TEXT,
    "Data" BLOB,
    "FolderId" INTEGER DEFAULT -1,
    'Password' BLOB
);
CREATE TABLE "Screen" (
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "ScreenId" INTEGER,
    "Name" TEXT,
    "ClassName" TEXT,
    "Data" BLOB
);
CREATE TABLE "Trends" (
    "Name" TEXT,
    "Display" INTEGER DEFAULT 3,
    "LineType" INTEGER DEFAULT 1,
    "BarWidth" INTEGER DEFAULT 50,
    "Samples" INTEGER DEFAULT 100,
    "DisplayLimitLine" INTEGER DEFAULT 0,
    "TrendType" INTEGER DEFAULT 2,
    "TrendTag" INTEGER DEFAULT -1,
    "Side" INTEGER DEFAULT 0,
    "ForegroundColor" TEXT DEFAULT ('#000000'),
    "UpperLimitColor" TEXT DEFAULT ('#ff0000'),
    "LowerLimitColor" TEXT DEFAULT ('#ffff00'),
    "UncertainStatusColor" TEXT DEFAULT ('#0000ff'),
    "TrendViewId" INTEGER,
    "Pulse" REAL DEFAULT 1,
    "TrendRequest" INTEGER DEFAULT -1,
    "TrendTransfer1" INTEGER DEFAULT -1,
    "TrendBuffer2" INTEGER DEFAULT -1,
    "TrendTransfer2" INTEGER DEFAULT -1,
    "Bit" INTEGER DEFAULT 1,
    "SelectTrendBuffer2" INTEGER DEFAULT 0,
    "RecordEntry" INTEGER DEFAULT -1,
    "ArrayCount" INTEGER DEFAULT 1,
    "ScreenNumber" INTEGER,
    "Id" INTEGER,
    CONSTRAINT TrendId PRIMARY KEY(TrendViewId, Id)
);
CREATE TABLE "RecipeList" (
    "Name" TEXT,
    "DisplayName" TEXT,
    "Id" INTEGER PRIMARY KEY AUTOINCREMENT,
    "Version" TEXT,
    "StorageLocation" TEXT,
    "Path" TEXT,
    "SynchronizeOffline" INTEGER DEFAULT 3,
    "SynchronizeConnection" INTEGER DEFAULT -1,
    "Infotext" TEXT DEFAULT '',
    "FolderId" INTEGER DEFAULT -1,
    'Password' BLOB,
    'NumOfElements' INTEGER DEFAULT(0),
    'NumOfDataRecords' INTEGER DEFAULT(0)
);
CREATE TABLE "Elements" (
    "Id" INTEGER,
    "Name" TEXT,
    "DisplayName" TEXT,
    "TagId" INTEGER DEFAULT -1,
    "DefaultValue" TEXT DEFAULT '0',
    "Decimal" INTEGER DEFAULT 0,
    "Infotext" TEXT DEFAULT '',
    "RecipeId" INTEGER,
    "TagType" INTEGER DEFAULT 0,
    "ArrayCount" INTEGER DEFAULT 1,
    "OldArrayCount" INTEGER DEFAULT 1,
    "TagLength" INTEGER
);
CREATE TABLE "DataRecords" (
    "Name" TEXT,
    "DisplayName" TEXT,
    "Id" INTEGER,
    "Data" BLOB,
    "recipeId" INTEGER,
    "UpdateDisplayName" INTEGER
);
"""


def _trend_view_blob(screen_id: int, widget_id: int, info: str = "") -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("zValue", 6, 0, 1.0),
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, 300.0, 200.0)),
            WidgetProperty("trendId", 25, 0, (int(screen_id), int(widget_id))),
            WidgetProperty("trendInfomation", 10, 0, info),
        ],
        qt_major=4,
    )


def _seed_vendor_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(VENDOR_SCHEMA)
    con.executemany(
        'INSERT INTO "Tags" (Id, Name, DataType, Length, ArrayCount) '
        "VALUES (?, ?, ?, ?, ?)",
        [
            (-1, "<Undefined>", 3, 2, 1),
            (1, "Speed", 3, 2, 1),
            (2, "Temp", 3, 2, 1),
            (3, "Level", 4, 2, 1),
            (4, "Flag", 9, 1, 1),
            (5, "Real", 7, 4, 1),
            (6, "Text", 10, 10, 1),
        ],
    )
    con.executemany(
        'INSERT INTO "Cycles" (Id, CycleTime, CycleUnit, Name, Comment, SortId) '
        "VALUES (?, ?, ?, ?, '', ?)",
        [
            (-1, 1, 1, "<Undefined>", -1.0),
            (3, 1, 1, "1s", 3.0),
            (5, 100, 0, "100ms", 5.0),
            (8, 500, 0, "500ms", 8.0),
        ],
    )
    con.executemany(
        'INSERT INTO "DataLogs" (Id, Name, SortId) VALUES (?, ?, ?)',
        [(-1, "<Undefined>", -1.0)],
    )
    con.executemany(
        'INSERT INTO "AlarmLogs" (Id, Name, SortId) VALUES (?, ?, ?)',
        [(-1, "<Undefined>", -1.0)],
    )
    con.executemany(
        'INSERT INTO "AlarmClasses" (Id, Name, LogId) VALUES (?, ?, ?)',
        [(1, "Errors", -1), (2, "Warnings", -1), (3, "System", -1)],
    )
    con.executemany(
        'INSERT INTO "ScreenList" (Id, Name) VALUES (?, ?)',
        [(1, "Main"), (2, "History"), (40000, "System alarm")],
    )
    con.executemany(
        'INSERT INTO "Screen" (Id, ScreenId, Name, ClassName, Data) '
        "VALUES (?, ?, ?, ?, ?)",
        [
            (-1, -1, "<Undefined>", None, None),
            (1, 1, "trend_realtime", "TrendView", _trend_view_blob(1, 1)),
            (2, 1, "trend_bit", "TrendView", _trend_view_blob(1, 2)),
            (3, 2, "trend_history", "TrendView", _trend_view_blob(2, 3)),
            (4, 1, "title", "TextField", None),
        ],
    )
    con.execute(
        'INSERT INTO "RecipeList" (Id, Name, SynchronizeOffline, '
        "SynchronizeConnection, FolderId, NumOfElements, NumOfDataRecords) "
        "VALUES (-1, '<Undefined>', 3, -1, -1, 0, 0)"
    )
    return con


def _screen_props(con: sqlite3.Connection, widget_id: int) -> dict[str, object]:
    blob = con.execute(
        'SELECT Data FROM "Screen" WHERE Id = ?', (widget_id,)
    ).fetchone()[0]
    return {
        prop.key: prop.value
        for prop in parse_property_stream(bytes(blob), qt_major=4)
    }


class TestHistoryWriter(unittest.TestCase):
    def test_data_logs_semantics_and_tag_bindings(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        ids = write_data_logs(
            con,
            [
                DataLogSpec(
                    name="MainLog",
                    records=1000,
                    path="sd",
                    logging_method="event",
                    fill_level=80,
                    enable_at_start=False,
                    response_at_start="reset",
                    comment="shift data",
                    tags=[
                        "Speed",
                        {
                            "name": "Temp",
                            "cycle": "100ms",
                            "mode": "on_change",
                        },
                    ],
                ),
                DataLogSpec(
                    name="AuditLog",
                    path="usb",
                    logging_method="alarm",
                ),
            ],
        )
        self.assertEqual(ids, {"MainLog": 1, "AuditLog": 2})
        system = con.execute(
            'SELECT Id, Name FROM "DataLogs" WHERE Id = -1'
        ).fetchone()
        self.assertEqual(system, (-1, "<Undefined>"))
        main = con.execute(
            'SELECT Id, Name, NumOfDataRecordsPerLog, Path, LoggingMethod, '
            "FillLevel, EnableLoggingAtRuntimeStart, ResponseAtRuntimeStart, "
            'Comment FROM "DataLogs" WHERE Name = "MainLog"'
        ).fetchone()
        self.assertEqual(
            main,
            (1, "MainLog", 1000, 1, 0, 80, 0, 1, "shift data"),
        )
        audit = con.execute(
            'SELECT Path, LoggingMethod, FillLevel FROM "DataLogs" '
            'WHERE Name = "AuditLog"'
        ).fetchone()
        self.assertEqual(audit, (2, 1, 90))
        bindings = {
            row[0]: row[1:]
            for row in con.execute(
                'SELECT Name, DataLogId, LoggingCycleId, LoggingAcquisitionMode '
                'FROM "Tags" WHERE Id IN (1, 2)'
            )
        }
        self.assertEqual(bindings["Speed"], (1, 3, 2))
        self.assertEqual(bindings["Temp"], (1, 5, 0))
        self.assertEqual(len(read_data_logs(con)), 3)
        # The reference-style ``reset_at_start`` dict key is accepted too.
        alias = DataLogSpec.from_dict(
            {"name": "AliasLog", "reset_at_start": "reset"}
        )
        self.assertEqual(alias.response_at_start, "reset")

        # Re-running upserts by name and keeps ids stable.
        again = write_data_logs(
            con,
            [
                DataLogSpec(name="MainLog", records=2000, tags=["Speed"]),
                DataLogSpec(name="AuditLog"),
            ],
        )
        self.assertEqual(again, ids)
        self.assertEqual(
            con.execute('SELECT COUNT(*) FROM "DataLogs"').fetchone()[0], 3
        )
        self.assertEqual(
            con.execute(
                'SELECT NumOfDataRecordsPerLog FROM "DataLogs" '
                'WHERE Name = "MainLog"'
            ).fetchone()[0],
            2000,
        )
        # Declaring only Speed clears the previous Temp binding.
        self.assertEqual(
            con.execute('SELECT DataLogId FROM "Tags" WHERE Id = 2').fetchone()[0],
            -1,
        )
        self.assertEqual(
            con.execute('SELECT DataLogId FROM "Tags" WHERE Id = 1').fetchone()[0],
            1,
        )

    def test_data_log_errors_are_rejected_before_write(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        before = con.execute('SELECT COUNT(*) FROM "DataLogs"').fetchone()[0]
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(
                con,
                [
                    DataLogSpec(name="GoodLog", tags=["Speed"]),
                    DataLogSpec(name="BadLog", tags=["Missing"]),
                ],
            )
        self.assertEqual(
            con.execute('SELECT COUNT(*) FROM "DataLogs"').fetchone()[0], before
        )
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(
                con,
                [
                    DataLogSpec(name="A", tags=["Speed"]),
                    DataLogSpec(name="B", tags=["Speed"]),
                ],
            )
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(con, [DataLogSpec(name="Bad", path="network")])
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(
                con, [DataLogSpec(name="Bad", logging_method="manual")]
            )
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(con, [DataLogSpec(name="Bad", records=0)])
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(con, [DataLogSpec(name="Bad", fill_level=101)])
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(con, [DataLogSpec(name="Bad", tags=["Temp"],
                                              response_at_start="overwrite")])
        with self.assertRaises(HmiprojHistoryError):
            write_data_logs(
                con, [DataLogSpec(name="Bad", tags=[{"name": "Temp",
                                                     "mode": "sometimes"}])]
            )

    def test_alarm_logs_bind_classes_and_preserve_system_row(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        ids = write_alarm_logs(
            con,
            [
                AlarmLogSpec(
                    name="AlarmLog_1",
                    records=800,
                    path="storage_card",
                    log_alarm_text_and_error_location=False,
                    alarm_classes=["Errors", 2],
                )
            ],
        )
        self.assertEqual(ids, {"AlarmLog_1": 1})
        self.assertEqual(
            con.execute(
                'SELECT Id, Name FROM "AlarmLogs" WHERE Id = -1'
            ).fetchone(),
            (-1, "<Undefined>"),
        )
        row = con.execute(
            'SELECT NumOfDataRecordsPerLog, Path, '
            "LogAlarmTextAndErrorLocation, LoggingMethod "
            'FROM "AlarmLogs" WHERE Id = 1'
        ).fetchone()
        self.assertEqual(row, (800, 1, 0, 2))
        self.assertEqual(
            con.execute(
                'SELECT Id, LogId FROM "AlarmClasses" ORDER BY Id'
            ).fetchall(),
            [(1, 1), (2, 1), (3, -1)],
        )
        self.assertEqual(len(read_alarm_logs(con)), 2)

        # Re-declaring only Errors unbinds Warnings from this log.
        write_alarm_logs(
            con, [AlarmLogSpec(name="AlarmLog_1", alarm_classes=["Errors"])]
        )
        self.assertEqual(
            con.execute(
                'SELECT Id, LogId FROM "AlarmClasses" ORDER BY Id'
            ).fetchall(),
            [(1, 1), (2, -1), (3, -1)],
        )
        with self.assertRaises(HmiprojHistoryError):
            write_alarm_logs(
                con, [AlarmLogSpec(name="Other", alarm_classes=["Nope"])]
            )
        with self.assertRaises(HmiprojHistoryError):
            write_alarm_logs(
                con,
                [
                    AlarmLogSpec(name="A", alarm_classes=["Errors"]),
                    AlarmLogSpec(name="B", alarm_classes=["Errors"]),
                ],
            )


class TestTrendsWriter(unittest.TestCase):
    def _seed_with_data_log(self) -> tuple[sqlite3.Connection, dict[str, int]]:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        log_ids = write_data_logs(
            con, [DataLogSpec(name="HistoryLog", tags=["Temp"])]
        )
        write_data_logs(con, [DataLogSpec(name="OtherLog")])
        return con, log_ids

    def test_writes_all_four_trend_types_and_links_views(self) -> None:
        con, _log_ids = self._seed_with_data_log()
        channels = [
            TrendChannelSpec(
                name="Speed_Real",
                trend_view_id=1,
                tag="Speed",
                display="lines",
                line_type="solid",
                trend_type="realtime_cyclic",
                side="right",
                color="#112233",
                upper_limit_color="#AABBCC",
                lower_limit_color="#CCBBAA",
                uncertain_status_color="#010203",
                pulse=0.5,
                samples=200,
            ),
            TrendChannelSpec(
                name="Temp_History",
                screen="History",
                control="trend_history",
                tag="Temp",
                trend_type="data_log",
                data_log="HistoryLog",
            ),
            TrendChannelSpec(
                name="Speed_Bit",
                trend_view_id=2,
                tag="Speed",
                trend_type="realtime_bit",
                request_tag="Temp",
                transfer_tag="Level",
                trigger_bit=3,
                display="bars",
            ),
            TrendChannelSpec(
                name="Speed_Buffer",
                trend_view_id=2,
                tag="Speed",
                trend_type="buffer_bit",
                request_tag="Temp",
                transfer_tag="Level",
                trigger_bit=5,
                array_count=30,
                samples=30,
                color="#ABCDEF",
            ),
        ]
        result = write_trends(con, channels, replace_view=True)
        self.assertEqual(result, [(1, 1), (3, 2), (2, 3), (2, 4)])

        rows = {
            (row["TrendViewId"], row["Id"]): row
            for row in read_trends(con)
        }
        realtime = rows[(1, 1)]
        self.assertEqual(realtime["TrendType"], 2)
        self.assertEqual(realtime["TrendTag"], 1)
        self.assertEqual(realtime["Display"], 3)
        self.assertEqual(realtime["LineType"], 1)
        self.assertEqual(realtime["BarWidth"], 1)
        self.assertEqual(realtime["Side"], 1)
        self.assertEqual(realtime["Pulse"], 0.5)
        self.assertEqual(realtime["Samples"], 200)
        self.assertEqual(realtime["ForegroundColor"], "#112233")
        self.assertEqual(realtime["UpperLimitColor"], "#AABBCC")
        self.assertEqual(realtime["LowerLimitColor"], "#CCBBAA")
        self.assertEqual(realtime["UncertainStatusColor"], "#010203")
        self.assertEqual(realtime["ScreenNumber"], 1)

        historical = rows[(3, 2)]
        self.assertEqual(historical["TrendType"], 3)
        self.assertEqual(historical["TrendTag"], 2)
        self.assertEqual(historical["RecordEntry"], 1)
        self.assertEqual(historical["ScreenNumber"], 2)

        bit = rows[(2, 3)]
        self.assertEqual(bit["TrendType"], 1)
        self.assertEqual(bit["TrendRequest"], 2)
        self.assertEqual(bit["TrendTransfer1"], 3)
        self.assertEqual(bit["Bit"], 3)
        self.assertEqual(bit["Display"], 0)
        self.assertEqual(bit["BarWidth"], 50)
        self.assertEqual(bit["RecordEntry"], -1)

        buffered = rows[(2, 4)]
        self.assertEqual(buffered["TrendType"], 0)
        self.assertEqual(buffered["ArrayCount"], 30)
        self.assertEqual(buffered["Samples"], 30)
        self.assertEqual(buffered["TrendRequest"], 2)
        self.assertEqual(buffered["TrendTransfer1"], 3)
        self.assertEqual(buffered["Bit"], 5)

        props = _screen_props(con, 1)
        self.assertEqual(props["trendId"], (1, 1))
        self.assertEqual(props["trendInfomation"], "Speed_Real,1")
        self.assertEqual(props["zValue"], 1.0)
        self.assertEqual(props["geometry"], (0.0, 0.0, 300.0, 200.0))
        self.assertEqual(_screen_props(con, 2)["trendId"], (1, 2))
        self.assertEqual(
            _screen_props(con, 2)["trendInfomation"],
            "Speed_Bit,3;Speed_Buffer,4",
        )
        self.assertEqual(_screen_props(con, 3)["trendId"], (2, 3))
        self.assertEqual(
            _screen_props(con, 3)["trendInfomation"], "Temp_History,2"
        )
        self.assertEqual(len(read_trends(con, trend_view_id=2)), 2)

    def test_upsert_keeps_ids_and_replace_view_reassigns(self) -> None:
        con, _log_ids = self._seed_with_data_log()
        write_trends(
            con,
            [
                TrendChannelSpec(
                    name="Speed_Real", trend_view_id=1, tag="Speed",
                    trend_type="realtime_cyclic", color="#112233",
                ),
                TrendChannelSpec(
                    name="Speed_Bit", trend_view_id=2, tag="Speed",
                    trend_type="realtime_bit", request_tag="Temp",
                    transfer_tag="Level",
                ),
            ],
            replace_view=True,
        )
        write_trends(
            con,
            [
                TrendChannelSpec(
                    name="Speed_Real", trend_view_id=1, tag="Speed",
                    trend_type="realtime_cyclic", color="#445566",
                ),
                TrendChannelSpec(
                    name="Speed_New", trend_view_id=1, tag="Temp",
                    trend_type="realtime_cyclic",
                ),
            ],
        )
        rows = read_trends(con, trend_view_id=1)
        self.assertEqual([row["Name"] for row in rows], ["Speed_Real", "Speed_New"])
        self.assertEqual([row["Id"] for row in rows], [1, 3])
        self.assertEqual(rows[0]["ForegroundColor"], "#445566")
        self.assertEqual(
            _screen_props(con, 1)["trendInfomation"],
            "Speed_Real,1;Speed_New,3",
        )

        write_trends(
            con,
            [
                TrendChannelSpec(
                    name="Only_Bit", trend_view_id=2, tag="Speed",
                    trend_type="realtime_bit", request_tag="Temp",
                    transfer_tag="Level",
                )
            ],
            replace_view=True,
        )
        view_two = read_trends(con, trend_view_id=2)
        self.assertEqual([(row["Id"], row["Name"]) for row in view_two], [(4, "Only_Bit")])
        self.assertEqual(len(read_trends(con, trend_view_id=1)), 2)
        self.assertEqual(
            _screen_props(con, 2)["trendInfomation"], "Only_Bit,4"
        )

    def test_invalid_channels_are_rejected_before_write(self) -> None:
        con, _log_ids = self._seed_with_data_log()
        before = len(read_trends(con))
        base = dict(trend_view_id=1, tag="Speed", trend_type="realtime_cyclic")
        invalid = [
            TrendChannelSpec(name="Bad", **{**base, "color": "#12345"}),
            TrendChannelSpec(name="Bad", **{**base, "pulse": 0.05}),
            TrendChannelSpec(name="Bad", **{**base, "pulse": 70_000}),
            TrendChannelSpec(name="Bad", **{**base, "samples": 0}),
            TrendChannelSpec(name="Bad", **{**base, "array_count": 0}),
        ]
        for channel in invalid:
            with self.subTest(channel=channel):
                with self.assertRaises(HmiprojTrendError):
                    write_trends(
                        con,
                        [
                            TrendChannelSpec(
                                name="Good", trend_view_id=1, tag="Speed",
                                trend_type="realtime_cyclic",
                            ),
                            channel,
                        ],
                    )
        self.assertEqual(len(read_trends(con)), before)

        cases = [
            dict(name="Bad", trend_view_id=1, tag="Missing",
                 trend_type="realtime_cyclic"),
            dict(name="Bad", trend_view_id=1, tag="Flag",
                 trend_type="realtime_cyclic"),
            dict(name="Bad", trend_view_id=1, tag="Speed",
                 trend_type="realtime_bit"),
            dict(name="Bad", trend_view_id=1, tag="Speed",
                 trend_type="realtime_cyclic", request_tag="Temp"),
            dict(name="Bad", trend_view_id=1, tag="Speed",
                 trend_type="realtime_bit", request_tag="Temp",
                 transfer_tag="Level", trigger_bit=16),
            dict(name="Bad", trend_view_id=999, tag="Speed",
                 trend_type="realtime_cyclic"),
            dict(name="Bad", trend_view_id=4, tag="Speed",
                 trend_type="realtime_cyclic"),
            dict(name="Bad", screen="Missing", control="trend_realtime",
                 tag="Speed", trend_type="realtime_cyclic"),
            dict(name="Bad", trend_view_id=1, tag="Speed",
                 trend_type="data_log", data_log="HistoryLog"),
            dict(name="Bad", trend_view_id=1, tag="Temp",
                 trend_type="data_log", data_log="OtherLog"),
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(HmiprojTrendError):
                    write_trends(con, [TrendChannelSpec(**case)])

    def test_duplicate_view_channel_names_are_rejected(self) -> None:
        con, _log_ids = self._seed_with_data_log()
        with self.assertRaises(HmiprojTrendError):
            write_trends(
                con,
                [
                    TrendChannelSpec(
                        name="Same", trend_view_id=1, tag="Speed",
                        trend_type="realtime_cyclic",
                    ),
                    TrendChannelSpec(
                        name="Same", trend_view_id=1, tag="Temp",
                        trend_type="realtime_cyclic",
                    ),
                ],
            )


class TestRecipesWriter(unittest.TestCase):
    def test_writes_recipe_elements_and_records(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        ids = write_recipes(
            con,
            [
                RecipeSpec(
                    name="RecipeA",
                    elements=[
                        RecipeElementSpec(name="E1", tag="Speed"),
                        RecipeElementSpec(
                            name="E2", tag="Temp", default_value=10,
                            decimal=2,
                        ),
                    ],
                    records=[
                        RecipeRecordSpec(values=[10, 20]),
                        RecipeRecordSpec(values=[30, 40], name="High"),
                    ],
                ),
                RecipeSpec(
                    name="RecipeB",
                    elements=[RecipeElementSpec(name="E1", tag="Level")],
                    records=[RecipeRecordSpec(values=[65_535])],
                ),
            ],
        )
        self.assertEqual(ids, {"RecipeA": 1, "RecipeB": 2})
        system = con.execute(
            'SELECT Id, Name FROM "RecipeList" WHERE Id = -1'
        ).fetchone()
        self.assertEqual(system, (-1, "<Undefined>"))
        recipe_a = con.execute(
            'SELECT NumOfElements, NumOfDataRecords, SynchronizeOffline, '
            "SynchronizeConnection, StorageLocation, Version "
            'FROM "RecipeList" WHERE Name = "RecipeA"'
        ).fetchone()
        self.assertEqual(recipe_a, (2, 2, 3, -1, None, None))
        recipe_b = con.execute(
            'SELECT NumOfElements, NumOfDataRecords FROM "RecipeList" '
            'WHERE Name = "RecipeB"'
        ).fetchone()
        self.assertEqual(recipe_b, (1, 1))
        elements = con.execute(
            'SELECT Id, Name, TagId, TagType, TagLength, ArrayCount, '
            'OldArrayCount, RecipeId, DefaultValue, Decimal, DisplayName '
            'FROM "Elements" ORDER BY RecipeId, Id'
        ).fetchall()
        self.assertEqual(
            [row[:8] for row in elements],
            [
                (1, "E1", 1, 3, 2, 1, 1, 1),
                (2, "E2", 2, 3, 2, 1, 1, 1),
                (1, "E1", 3, 4, 2, 1, 1, 2),
            ],
        )
        self.assertEqual(elements[0][8:10], ("0", 0))
        self.assertEqual(elements[1][8:10], ("10", 2))
        self.assertTrue(elements[0][10].startswith("<i18n>"))
        records = con.execute(
            'SELECT Id, Name, recipeId, Data, UpdateDisplayName '
            'FROM "DataRecords" ORDER BY recipeId, Id'
        ).fetchall()
        self.assertEqual(
            [(row[0], row[1], row[2], row[4]) for row in records],
            [
                (1, "DataRecord_1", 1, 0),
                (2, "High", 1, 0),
                (1, "DataRecord_1", 2, 0),
            ],
        )
        self.assertEqual(decode_datarecord_values(records[0][3]), [10, 20])
        self.assertEqual(decode_datarecord_values(records[1][3]), [30, 40])
        self.assertEqual(decode_datarecord_values(records[2][3]), [65_535])

        read = {recipe["Name"]: recipe for recipe in read_recipes(con)}
        self.assertEqual(
            [element["TagName"] for element in read["RecipeA"]["Elements"]],
            ["Speed", "Temp"],
        )
        self.assertEqual(
            [record["Values"] for record in read["RecipeA"]["DataRecords"]],
            [[10, 20], [30, 40]],
        )
        self.assertEqual(
            read["RecipeB"]["DataRecords"][0]["Values"], [65_535]
        )

    def test_rerun_replaces_children_and_updates_counts(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        first = write_recipes(
            con,
            [
                RecipeSpec(
                    name="RecipeA",
                    elements=[
                        RecipeElementSpec(name="E1", tag="Speed"),
                        RecipeElementSpec(name="E2", tag="Temp"),
                    ],
                    records=[RecipeRecordSpec(values=[1, 2])],
                )
            ],
        )
        second = write_recipes(
            con,
            [
                RecipeSpec(
                    name="RecipeA",
                    elements=[RecipeElementSpec(name="Only", tag="Level")],
                    records=[RecipeRecordSpec(values=[9])],
                )
            ],
        )
        self.assertEqual(first, second)
        self.assertEqual(
            con.execute(
                'SELECT NumOfElements, NumOfDataRecords FROM "RecipeList" '
                'WHERE Name = "RecipeA"'
            ).fetchone(),
            (1, 1),
        )
        self.assertEqual(
            con.execute(
                'SELECT Name, TagId FROM "Elements" WHERE RecipeId = 1'
            ).fetchall(),
            [("Only", 3)],
        )
        self.assertEqual(
            decode_datarecord_values(
                con.execute(
                    'SELECT Data FROM "DataRecords" WHERE recipeId = 1'
                ).fetchone()[0]
            ),
            [9],
        )

    def test_invalid_recipes_are_rejected_before_write(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        before = con.execute('SELECT COUNT(*) FROM "RecipeList"').fetchone()[0]
        cases = [
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Missing")],
                records=[RecipeRecordSpec(values=[1])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Flag")],
                records=[RecipeRecordSpec(values=[1])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Real")],
                records=[RecipeRecordSpec(values=[1])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Text")],
                records=[RecipeRecordSpec(values=[1])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[
                    RecipeElementSpec(name="E", tag="Speed"),
                    RecipeElementSpec(name="E", tag="Temp"),
                ],
                records=[RecipeRecordSpec(values=[1, 2])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Speed")],
                records=[RecipeRecordSpec(values=[1, 2])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Speed")],
                records=[RecipeRecordSpec(values=[65_536])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[RecipeElementSpec(name="E", tag="Speed")],
                records=[RecipeRecordSpec(values=[True])],
            ),
            RecipeSpec(
                name="Bad",
                elements=[
                    RecipeElementSpec(name="E", tag="Speed", default_value=True)
                ],
                records=[],
            ),
        ]
        for recipe in cases:
            with self.subTest(recipe=recipe.name):
                with self.assertRaises(HmiprojRecipeError):
                    write_recipes(
                        con,
                        [
                            RecipeSpec(
                                name="Good",
                                elements=[RecipeElementSpec(name="E", tag="Speed")],
                                records=[RecipeRecordSpec(values=[1])],
                            ),
                            recipe,
                        ],
                    )
        self.assertEqual(
            con.execute('SELECT COUNT(*) FROM "RecipeList"').fetchone()[0],
            before,
        )
        with self.assertRaises(HmiprojRecipeError):
            write_recipes(
                con,
                [
                    RecipeSpec(
                        name="Same",
                        elements=[RecipeElementSpec(name="E", tag="Speed")],
                        records=[RecipeRecordSpec(values=[1])],
                    ),
                    RecipeSpec(
                        name="Same",
                        elements=[RecipeElementSpec(name="E", tag="Temp")],
                        records=[RecipeRecordSpec(values=[2])],
                    ),
                ],
            )

    def test_accepts_reference_style_shorthands(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        ids = write_recipes(
            con,
            [
                RecipeSpec(
                    name="Shorthand",
                    elements=["Speed", "Temp"],
                    records=[[1, 2]],
                )
            ],
        )
        self.assertEqual(ids, {"Shorthand": 1})
        elements = con.execute(
            'SELECT Name, TagId FROM "Elements" WHERE RecipeId = 1 ORDER BY Id'
        ).fetchall()
        self.assertEqual(elements, [("Speed", 1), ("Temp", 2)])
        record = con.execute(
            'SELECT Name, Data FROM "DataRecords" WHERE recipeId = 1'
        ).fetchone()
        self.assertEqual(record[0], "DataRecord_1")
        self.assertEqual(decode_datarecord_values(record[1]), [1, 2])

    def test_datarecord_payload_matches_vendor_sample_bytes(self) -> None:
        # examples/recipe, recipe 1 record 1: values [1, 4, 7].
        sample = bytes.fromhex("00000006789c6364606160670000002a000d")
        self.assertEqual(decode_datarecord_values(sample), [1, 4, 7])
        self.assertEqual(encode_datarecord_values([1, 4, 7]), sample)
        for values in ([0], [0, 255, 256, 65_535], [1, 2, 3, 4, 5]):
            self.assertEqual(
                decode_datarecord_values(encode_datarecord_values(values)),
                list(values),
            )
        with self.assertRaises(HmiprojRecipeError):
            decode_datarecord_values(b"\x00\x00\x00\x05xx")


def _live_skip_reason() -> str | None:
    if discover_default_base_project() is None:
        return "no installed InoTouchPad examples found"
    try:
        NativeSqliteCodec()
    except HmiprojCodecError as exc:
        return f"vendor sqlite3.dll unavailable: {exc}"
    return None


class TestLiveHistoryTrendsRecipes(unittest.TestCase):
    """Encrypted round trips through ``NativeSqliteCodec.open_working_db``."""

    def _codec(self) -> NativeSqliteCodec:
        reason = _live_skip_reason()
        if reason:
            self.skipTest(reason)
        return NativeSqliteCodec()

    def _first_scalar_16bit_tag(self, con: sqlite3.Connection) -> tuple[int, str]:
        row = con.execute(
            'SELECT Id, Name FROM "Tags" WHERE Id > 0 '
            "AND DataType IN (3, 4) AND ArrayCount = 1 ORDER BY Id LIMIT 1"
        ).fetchone()
        if row is None:
            self.skipTest("the base project has no 16-bit scalar tag")
        return int(row[0]), str(row[1])

    def test_data_logs_and_alarm_logs_encrypted_roundtrip(self) -> None:
        codec = self._codec()
        base = discover_default_base_project()
        assert base is not None
        with codec.open_working_db(base, write=False) as con:
            tag_name = con.execute(
                'SELECT Name FROM "Tags" WHERE Id > 0 ORDER BY Id LIMIT 1'
            ).fetchone()[0]
        with tempfile.TemporaryDirectory(prefix="itpeasy_m4_history_") as tmp:
            out = Path(tmp) / "history.hmiproj"
            result = write_history_to_hmiproj(
                base,
                out,
                data_logs=[
                    DataLogSpec(
                        name="M4_DataLog",
                        records=1200,
                        path="storage_card",
                        logging_method="circular",
                        tags=[tag_name],
                    )
                ],
                alarm_logs=[
                    AlarmLogSpec(name="M4_AlarmLog", alarm_classes=["Errors"])
                ],
                force=True,
            )
            self.assertIsInstance(result, HistoryWriteResult)
            self.assertEqual(result.out_project, out)
            self.assertEqual(result.tag_bindings, 1)
            self.assertEqual(result.alarm_class_bindings, 1)
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))
            with codec.open_working_db(out, write=False) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                data_log = con.execute(
                    'SELECT Id, NumOfDataRecordsPerLog, Path, LoggingMethod '
                    'FROM "DataLogs" WHERE Name = "M4_DataLog"'
                ).fetchone()
                self.assertIsNotNone(data_log)
                self.assertEqual(data_log[1:], (1200, 1, 2))
                self.assertEqual(
                    con.execute(
                        'SELECT DataLogId, LoggingAcquisitionMode '
                        'FROM "Tags" WHERE Name = ?',
                        (tag_name,),
                    ).fetchone(),
                    (data_log[0], 2),
                )
                alarm_log = con.execute(
                    'SELECT Id FROM "AlarmLogs" WHERE Name = "M4_AlarmLog"'
                ).fetchone()
                self.assertIsNotNone(alarm_log)
                self.assertEqual(
                    con.execute(
                        'SELECT LogId FROM "AlarmClasses" WHERE Name = "Errors"'
                    ).fetchone()[0],
                    alarm_log[0],
                )
                self.assertEqual(
                    con.execute(
                        'SELECT COUNT(*) FROM "DataLogs" WHERE Id = -1'
                    ).fetchone()[0],
                    1,
                )

    def test_trends_encrypted_roundtrip(self) -> None:
        codec = self._codec()
        base = discover_default_base_project()
        assert base is not None
        with tempfile.TemporaryDirectory(prefix="itpeasy_m4_trends_") as tmp:
            root = Path(tmp)
            seed = root / "trend_seed.hmiproj"
            with codec.open_working_db(
                base, out=seed, write=True, force=True
            ) as con:
                _, tag_name = self._first_scalar_16bit_tag(con)
                screen_id = int(
                    con.execute(
                        'SELECT COALESCE(MAX(Id), 0) + 1 FROM "ScreenList" '
                        "WHERE Id > 0 AND Id < 40000"
                    ).fetchone()[0]
                )
                con.execute(
                    'INSERT INTO "ScreenList" (Id, Name) VALUES (?, ?)',
                    (screen_id, "M4_TrendScreen"),
                )
                widget_id = int(
                    con.execute(
                        'SELECT COALESCE(MAX(Id), 0) + 1 FROM "Screen" '
                        "WHERE Id > 0"
                    ).fetchone()[0]
                )
                con.execute(
                    'INSERT INTO "Screen" (Id, ScreenId, Name, ClassName, Data) '
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        widget_id,
                        screen_id,
                        "M4_TrendView",
                        "TrendView",
                        _trend_view_blob(screen_id, widget_id),
                    ),
                )
                write_data_logs(
                    con,
                    [DataLogSpec(name="M4_History", tags=[tag_name])],
                )
            self.assertTrue(codec.verify_encrypted(seed))

            out = root / "trends.hmiproj"
            result = write_trends_to_hmiproj(
                seed,
                out,
                [
                    TrendChannelSpec(
                        name="M4_Real",
                        trend_view_id=widget_id,
                        tag=tag_name,
                        trend_type="realtime_cyclic",
                        color="#336699",
                        pulse=2.0,
                    ),
                    TrendChannelSpec(
                        name="M4_History_Trend",
                        screen="M4_TrendScreen",
                        control="M4_TrendView",
                        tag=tag_name,
                        trend_type="data_log",
                        data_log="M4_History",
                    ),
                ],
                force=True,
            )
            self.assertEqual(result, [(widget_id, 1), (widget_id, 2)])
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))
            with codec.open_working_db(out, write=False) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                rows = con.execute(
                    'SELECT Id, Name, TrendType, TrendTag, RecordEntry, '
                    'ForegroundColor, Pulse, ScreenNumber FROM "Trends" '
                    "ORDER BY Id"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                tag_id = con.execute(
                    'SELECT Id FROM "Tags" WHERE Name = ?', (tag_name,)
                ).fetchone()[0]
                self.assertEqual(rows[0][0:4], (1, "M4_Real", 2, tag_id))
                self.assertEqual(
                    rows[1][1:5],
                    ("M4_History_Trend", 3, tag_id, 1),
                )
                self.assertEqual(rows[0][5:7], ("#336699", 2.0))
                self.assertEqual(rows[0][7], screen_id)
                props = _screen_props(con, widget_id)
                self.assertEqual(props["trendId"], (screen_id, widget_id))
                self.assertEqual(
                    props["trendInfomation"],
                    "M4_Real,1;M4_History_Trend,2",
                )

    def test_recipes_encrypted_roundtrip(self) -> None:
        codec = self._codec()
        base = discover_default_base_project()
        assert base is not None
        with codec.open_working_db(base, write=False) as con:
            _, tag_name = self._first_scalar_16bit_tag(con)
        with tempfile.TemporaryDirectory(prefix="itpeasy_m4_recipes_") as tmp:
            out = Path(tmp) / "recipes.hmiproj"
            ids = write_recipes_to_hmiproj(
                base,
                out,
                [
                    RecipeSpec(
                        name="M4_Recipe",
                        elements=[
                            RecipeElementSpec(name="E1", tag=tag_name),
                        ],
                        records=[
                            RecipeRecordSpec(values=[42]),
                            RecipeRecordSpec(values=[65_535], name="Max"),
                        ],
                    )
                ],
                force=True,
            )
            self.assertEqual(ids, {"M4_Recipe": 1})
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(codec.verify_encrypted(out))
            with codec.open_working_db(out, write=False) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                recipe = con.execute(
                    'SELECT Id, NumOfElements, NumOfDataRecords, '
                    'SynchronizeOffline FROM "RecipeList" '
                    'WHERE Name = "M4_Recipe"'
                ).fetchone()
                self.assertIsNotNone(recipe)
                self.assertEqual(recipe[1:], (1, 2, 3))
                element = con.execute(
                    'SELECT TagId, TagType, TagLength FROM "Elements" '
                    'WHERE RecipeId = ?',
                    (recipe[0],),
                ).fetchone()
                tag_row = con.execute(
                    'SELECT Id, DataType, Length FROM "Tags" WHERE Name = ?',
                    (tag_name,),
                ).fetchone()
                self.assertEqual(
                    element, (tag_row[0], tag_row[1], tag_row[2])
                )
                records = con.execute(
                    'SELECT Id, Name, Data FROM "DataRecords" '
                    'WHERE recipeId = ? ORDER BY Id',
                    (recipe[0],),
                ).fetchall()
                self.assertEqual(
                    [(row[0], row[1]) for row in records],
                    [(1, "DataRecord_1"), (2, "Max")],
                )
                self.assertEqual(
                    [decode_datarecord_values(row[2]) for row in records],
                    [[42], [65_535]],
                )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()