"""M1 engineering-data tests: Connections / Tags / Alarms / widget tag binding.

The offline half uses a stdlib in-memory SQLite database created with the exact
V1R7C03SPC2 column sets (``PRAGMA table_info`` from the installed
``examples/button/button.hmiproj``), so it needs no vendor DLL.  The live half
rebuilds an encrypted project copy through the M0 plaintext bridge and skips
when InoTouchPad / ``sqlite3.dll`` is unavailable.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from itpeasy.backend.capabilities import (
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    check_capabilities,
)
from itpeasy.backend.file.alarms import write_alarms
from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.connections import (
    EngineeringDataError,
    connection_data_blob,
    decode_connection_data,
    write_connections,
)
from itpeasy.backend.file.tags import (
    TAG_DATA_TYPE_CODES,
    rewrite_tag_refs_in_text,
    rewrite_widget_tag_id,
    write_tags,
)
from itpeasy.dsl.models import (
    AlarmSpec,
    ConnectionSpec,
    ProjectSpec,
    ScreenSpec,
    TagSpec,
    WidgetSpec,
    normalize_connection_driver,
    normalize_tag_data_type,
)
from itpeasy.dsl.validator import validate_project
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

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
    "i18n_3" TEXT
);
"""

#: Vendor ``Connections.Data`` constant for MODBUS TCP/IP (reference evidence).
MODBUS_TCP_VENDOR_BLOB = (
    "0000000800000014007700720069007400650043006f0075006e0074000000020000"
    "0000780000001400730074006100740069006f006e004e0075006d00000002000000"
    "00010000001200720065006100640043006f0075006e007400000002000000007800"
    "0000100069006e00740065007200760061006c0000000200000000050000000e0055"
    "006e00690074005f00490044000000020000000001000000080050006f0072007400"
    "00000200000001f6000000120049006e00740065007200660061006300650000000a"
    "000000001000450074006800650072006e006500740000001400490050005f004100"
    "64006400720065007300730000000a0000000012003100320037002e0030002e0030"
    "002e0031"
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
        'INSERT INTO "AlarmClasses" (Id, Name, Acknowledgment, LogId) VALUES (?, ?, ?, -1)',
        [(1, "Errors", 1), (2, "Warnings", 0), (3, "System", 0)],
    )
    con.executemany(
        'INSERT INTO "PhysicalDevices" (Id, Name, Properties) VALUES (?, ?, NULL)',
        [(1, "Ethernet"), (2, "COM1"), (3, "COM2"), (4, "COM3")],
    )
    return con


class TestEngineeringModels(unittest.TestCase):
    def test_driver_aliases_cover_the_m1_families(self) -> None:
        cases = {
            "H5U": "Inovance H5uTcp",
            "Inovance H5uTcp": "Inovance H5uTcp",
            "汇川 H5U": "Inovance H5uTcp",
            "Easy": "Inovance EasyTcp",
            "Inovance EasyTcp": "Inovance EasyTcp",
            "AM600": "Inovance Am600Tcp",
            "Inovance Am600Tcp": "Inovance Am600Tcp",
            "Modbus TCP": "MODBUS TCP/IP",
            "modbus tcp/ip": "MODBUS TCP/IP",
            "MODBUS TCP/IP": "MODBUS TCP/IP",
            "Modbus RTU": "MODBUS RTU Base1",
            "MODBUS RTU Base1": "MODBUS RTU Base1",
            "S7-1200": "Siemens S7-1200(ETHERNET)",
            "S7-1500": "Siemens S7-1200(ETHERNET)",
            "Siemens S7-1500(ETHERNET)": "Siemens S7-1200(ETHERNET)",
            "西门子 S7-1500": "Siemens S7-1200(ETHERNET)",
            "Siemens S7-1200(ETHERNET)": "Siemens S7-1200(ETHERNET)",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_connection_driver(raw), expected)
        self.assertIsNone(normalize_connection_driver("AllenBradley DF1"))
        self.assertIsNone(normalize_connection_driver(None))

    def test_tag_types_are_case_insensitive(self) -> None:
        for raw in ("Bit", "bit", "BOOL"):
            self.assertEqual(normalize_tag_data_type(raw), "Bit")
        for raw in ("Int8", "UInt8", "Word", "word", "Int16", "int16", "UInt16", "uint16",
                    "Int32", "int32", "UInt32", "uint32", "Float", "float", "Double", "double",
                    "String", "string"):
            self.assertIsNotNone(normalize_tag_data_type(raw))
        self.assertIsNone(normalize_tag_data_type("Int64"))
        self.assertEqual(
            {name: code for name, (code, _length) in TAG_DATA_TYPE_CODES.items()},
            {"Int8": 1, "UInt8": 2, "Bit": 9, "Word": 3, "Int16": 3, "UInt16": 4,
             "Int32": 5, "UInt32": 6, "Float": 7, "Double": 8, "String": 10},
        )

    def test_widget_spec_accepts_tag_without_schema_change(self) -> None:
        widget = WidgetSpec.from_dict(
            {
                "type": "number_field",
                "x": 10,
                "y": 20,
                "width": 100,
                "height": 40,
                "tag": "Speed",
            }
        )
        self.assertEqual(widget.tag, "Speed")
        self.assertEqual(widget.tag_id, -1)
        self.assertEqual(asdict(widget)["tag"], "Speed")
        with self.assertRaises(ValueError):
            WidgetSpec.from_dict({"type": "text", "x": 0, "y": 0, "tag": 5})
        with self.assertRaises(ValueError):
            WidgetSpec.from_dict({"type": "text", "x": 0, "y": 0, "bogus": 1})

    def test_project_spec_parses_engineering_lists(self) -> None:
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_name": "Main",
                        "widgets": [
                            {
                                "type": "number_field",
                                "x": 10,
                                "y": 10,
                                "width": 100,
                                "height": 40,
                                "tag": "Speed",
                            }
                        ],
                    }
                ],
                "connections": [
                    {"name": "PLC", "driver": "h5u", "ip": "192.168.1.10"}
                ],
                "tags": [
                    {
                        "name": "Speed",
                        "data_type": "word",
                        "connection": "PLC",
                        "address": "D100",
                        "cycle": "100ms",
                    },
                    {"name": "RetainFlag", "data_type": "bit", "retain": True},
                ],
                "alarms": [
                    {
                        "kind": "analog",
                        "text": "Speed high",
                        "tag": "Speed",
                        "limit": 80,
                    }
                ],
            }
        )
        self.assertEqual(project.connections[0].driver, "Inovance H5uTcp")
        self.assertEqual(project.tags[0].data_type, "Word")
        self.assertEqual(project.tags[0].cycle, "100ms")
        self.assertTrue(project.tags[1].retain)
        self.assertEqual(project.alarms[0].kind, "analog")
        self.assertEqual(project.alarms[0].limit_mode, "high")
        self.assertEqual(project.screens[0].widgets[0].tag, "Speed")


class TestConnectionsWriter(unittest.TestCase):
    def test_modbus_tcp_blob_matches_vendor_bytes(self) -> None:
        blob = connection_data_blob(
            ConnectionSpec(
                name="MB",
                driver="modbus tcp",
                ip="127.0.0.1",
                port=502,
                station=1,
            )
        )
        self.assertEqual(blob.hex(), MODBUS_TCP_VENDOR_BLOB.lower())
        decoded = decode_connection_data(blob)
        self.assertEqual(decoded["writeCount"], 120)
        self.assertEqual(decoded["readCount"], 120)
        self.assertEqual(decoded["Unit_ID"], 1)
        self.assertEqual(decoded["Port"], 502)
        self.assertEqual(decoded["Interface"], "Ethernet")
        self.assertEqual(decoded["IP_Address"], "127.0.0.1")

    def test_writes_all_six_driver_families(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        connections = [
            ConnectionSpec(name="H5U", driver="h5u", ip="192.168.1.10", station=1),
            ConnectionSpec(name="Easy", driver="easy", ip="192.168.1.11"),
            ConnectionSpec(name="AM600", driver="am600", ip="192.168.1.12"),
            ConnectionSpec(
                name="ModbusTCP", driver="modbus tcp", ip="192.168.1.20",
                port=502, station=1,
            ),
            ConnectionSpec(
                name="ModbusRTU", driver="modbus rtu", interface="COM2",
                station=2, timeout_ms=500,
            ),
            ConnectionSpec(
                name="S7", driver="s7-1500", ip="192.168.1.30", port=102,
                station=1,
            ),
        ]
        ids = write_connections(con, connections)
        self.assertEqual(ids, {
            "H5U": 1, "Easy": 2, "AM600": 3, "ModbusTCP": 4,
            "ModbusRTU": 5, "S7": 6,
        })
        rows = con.execute(
            'SELECT Id, Name, Driver, Interface, oldDriver, Online, Enabled, Data '
            'FROM "Connections" ORDER BY Id'
        ).fetchall()
        self.assertEqual(rows[0][1], "<Undefined>")
        self.assertEqual(rows[1][1], "<Internal tag>")
        self.assertEqual([row[2] for row in rows[2:]], [
            "Inovance H5uTcp", "Inovance EasyTcp", "Inovance Am600Tcp",
            "MODBUS TCP/IP", "MODBUS RTU Base1", "Siemens S7-1200(ETHERNET)",
        ])
        self.assertEqual([row[3] for row in rows[2:]], [
            "Ethernet", "Ethernet", "Ethernet", "Ethernet", "COM2", "Ethernet",
        ])
        self.assertEqual(rows[-1][4], "Inovance H3uModbusTcp")
        for row in rows[2:]:
            self.assertEqual((row[5], row[6]), (1, 1))
        h5u = decode_connection_data(rows[2][7])
        self.assertEqual(h5u["IP_Address"], "192.168.1.10")
        self.assertEqual(h5u["Port"], 12939)
        self.assertEqual(h5u["timeout"], 100)
        rtu = decode_connection_data(rows[6][7])
        self.assertEqual(rtu["Interface"], "COM2")
        self.assertEqual(rtu["stationNum"], 2)
        self.assertEqual(rtu["timeout"], 500)

        # Re-running upserts by name and keeps ids stable.
        again = write_connections(con, connections)
        self.assertEqual(again, ids)
        self.assertEqual(
            con.execute('SELECT COUNT(*) FROM "Connections" WHERE Id > 0').fetchone()[0],
            6,
        )

    def test_serial_physical_device_properties_written_once(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        write_connections(
            con,
            [
                ConnectionSpec(
                    name="RTU",
                    driver="modbus rtu",
                    interface="COM3",
                    params={
                        "baudRate": 19200,
                        "dataBits": 8,
                        "parity": "Odd",
                        "stopBits": "2",
                        "maxCapacity": 16,
                    },
                )
            ],
        )
        blob = con.execute(
            'SELECT Properties FROM "PhysicalDevices" WHERE Name = "COM3"'
        ).fetchone()[0]
        self.assertIsNotNone(blob)
        decoded = decode_connection_data(blob)
        self.assertEqual(decoded, {
            "stopBits": "2",
            "parity": "Odd",
            "modes": ["RS485"],
            "mode": "RS485",
            "maxCapacity": 16,
            "dataBits": 8,
            "baudRate": 19200,
        })
        # Existing user serial configuration is never overwritten.
        previous = blob
        write_connections(
            con,
            [
                ConnectionSpec(
                    name="RTU2", driver="modbus rtu", interface="COM3",
                    params={"baudRate": 9600},
                )
            ],
        )
        self.assertEqual(
            con.execute(
                'SELECT Properties FROM "PhysicalDevices" WHERE Name = "COM3"'
            ).fetchone()[0],
            previous,
        )
        # A used COM port without a row gets the vendor default blob.
        write_connections(
            con,
            [ConnectionSpec(name="RTU1", driver="modbus serial", interface="COM1")],
        )
        default_blob = con.execute(
            'SELECT Properties FROM "PhysicalDevices" WHERE Name = "COM1"'
        ).fetchone()[0]
        self.assertEqual(decode_connection_data(default_blob)["modes"],
                         ["RS485", "RS422"])
        self.assertEqual(decode_connection_data(default_blob)["baudRate"], 9600)

    def test_rejects_unknown_driver_and_duplicate_names(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        with self.assertRaises(EngineeringDataError):
            write_connections(
                con, [ConnectionSpec(name="X", driver="AllenBradley DF1")]
            )
        with self.assertRaises(EngineeringDataError):
            write_connections(
                con,
                [
                    ConnectionSpec(name="A", driver="modbus tcp", ip="127.0.0.1"),
                    ConnectionSpec(name="A", driver="modbus tcp", ip="127.0.0.2"),
                ],
            )
        with self.assertRaises(EngineeringDataError):
            write_connections(
                con,
                [ConnectionSpec(name="S", driver="modbus rtu", interface="COM9")],
            )


class TestTagsWriter(unittest.TestCase):
    def test_writes_eight_types_internal_and_external(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        connection_ids = write_connections(
            con,
            [
                ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.10"),
            ],
        )
        tags = [
            TagSpec(name="T_Bit", data_type="bit", retain=True, start_value=True),
            TagSpec(name="T_Word", data_type="word", min_value=0, max_value=100),
            TagSpec(name="T_Int16", data_type="Int16"),
            TagSpec(name="T_UInt16", data_type="uint16"),
            TagSpec(name="T_Int32", data_type="int32"),
            TagSpec(name="T_Float", data_type="float"),
            TagSpec(name="T_Double", data_type="double"),
            TagSpec(name="T_String", data_type="string", length=20),
            TagSpec(
                name="P_Word", data_type="word", connection="PLC",
                address="D100", cycle="1s", comment="speed",
            ),
            TagSpec(
                name="P_Array", data_type="uint16", connection="PLC",
                address="D200", cycle="500ms",
            ),
        ]
        ids = write_tags(con, tags, connection_ids)
        self.assertEqual(sorted(ids), sorted(tag.name for tag in tags))
        self.assertEqual(
            con.execute('SELECT COUNT(*) FROM "Tags" WHERE Id > 0').fetchone()[0],
            10,
        )
        columns = [row[1] for row in con.execute('PRAGMA table_info("Tags")')]
        for compat, _default in (
            ("IsSwapHLByte", 0),
            ("StructId", -1),
            ("EnableOperationRecord", 0),
        ):
            self.assertIn(compat, columns)
        rows = {
            row[1]: row
            for row in con.execute(
                'SELECT Id, Name, ConnectionId, DataType, Length, Address, Driver, '
                'Retain, StartValue, UpperLimit, LowerLimit, AcquisitionCycleId, '
                'GroupId, Comment FROM "Tags" WHERE Id > 0'
            )
        }
        self.assertEqual(rows["T_Bit"][3:6], (9, 1, "<No address>"))
        self.assertEqual(rows["T_Word"][3:6], (3, 2, "<No address>"))
        self.assertEqual(rows["T_Int16"][3], 3)
        self.assertEqual(rows["T_UInt16"][3:5], (4, 2))
        self.assertEqual(rows["T_Int32"][3:5], (5, 4))
        self.assertEqual(rows["T_Float"][3:5], (7, 4))
        self.assertEqual(rows["T_Double"][3:5], (8, 8))
        self.assertEqual(rows["T_String"][3:5], (10, 20))
        self.assertEqual(rows["T_Bit"][7], 1)
        self.assertEqual(rows["T_Bit"][8], "1")
        self.assertEqual(rows["T_Bit"][6], "<Internal tag>")
        self.assertEqual(rows["T_Word"][9], "100#1")
        self.assertEqual(rows["T_Word"][10], "0#1")
        self.assertEqual(rows["T_Word"][12], 2)  # GroupId
        self.assertEqual(rows["P_Word"][2], connection_ids["PLC"])
        self.assertEqual(rows["P_Word"][5:7], ("D 100", "Inovance H5uTcp"))
        self.assertEqual(rows["P_Word"][11], 3)
        self.assertEqual(rows["P_Word"][13], "speed")
        self.assertNotEqual(rows["P_Array"][11], 3)
        cycles = dict(con.execute('SELECT Name, Id FROM "Cycles"').fetchall())
        self.assertEqual(rows["P_Array"][11], cycles["500ms"])

    def test_tolerant_of_reduced_table_revision(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript(
            'CREATE TABLE "Connections" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"Driver" TEXT);'
            'CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"ConnectionId" INTEGER DEFAULT 0, "DataType" INTEGER, "Length" INTEGER, '
            '"Address" TEXT, "Driver" TEXT, "GroupId" INTEGER, "SortId" REAL);'
            'CREATE TABLE "Cycles" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);'
        )
        write_connections(
            con, [ConnectionSpec(name="PLC", driver="modbus tcp", ip="127.0.0.1")]
        )
        ids = write_tags(
            con,
            [
                TagSpec(name="A", data_type="word"),
                TagSpec(name="B", data_type="string", length=12),
            ],
        )
        self.assertEqual(len(ids), 2)
        self.assertEqual(
            con.execute('SELECT DataType, Length FROM "Tags" WHERE Name = "B"').fetchone(),
            (10, 12),
        )
        self.assertIn(
            "IsSwapHLByte",
            [row[1] for row in con.execute('PRAGMA table_info("Tags")')],
        )

    def test_external_tags_require_declared_connection_and_address(self) -> None:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        write_connections(
            con, [ConnectionSpec(name="PLC", driver="h5u", ip="127.0.0.1")]
        )
        with self.assertRaises(EngineeringDataError):
            write_tags(
                con,
                [TagSpec(name="X", data_type="word", connection="Missing",
                         address="D1")],
            )
        with self.assertRaises(EngineeringDataError):
            write_tags(
                con,
                [TagSpec(name="X", data_type="word", connection="PLC")],
            )

    def test_rewrite_widget_tag_id_preserves_every_other_byte(self) -> None:
        original = encode_property_stream(
            [
                WidgetProperty("section", 10, 0, "x"),
                WidgetProperty("index", 2, 0, 3),
                WidgetProperty("tagId", 2, 0, -1),
                WidgetProperty("zValue", 6, 0, 1.0),
            ],
            qt_major=4,
        )
        rewritten = rewrite_widget_tag_id(original, 7)
        self.assertEqual(len(rewritten), len(original))
        props = parse_property_stream(rewritten, qt_major=4)
        self.assertEqual([prop.key for prop in props if prop.key != "tagId"],
                         ["section", "index", "zValue"])
        self.assertEqual(
            next(prop.value for prop in props if prop.key == "tagId"), 7
        )
        # Bytes outside the tagId payload are unchanged.
        before = encode_property_stream(
            [prop for prop in parse_property_stream(original, qt_major=4)
             if prop.key != "tagId"],
            qt_major=4,
        )
        after = encode_property_stream(
            [prop for prop in parse_property_stream(rewritten, qt_major=4)
             if prop.key != "tagId"],
            qt_major=4,
        )
        self.assertEqual(before, after)

        # Missing tagId is appended (BitButton & co. inherit tagId from
        # AbstractItem but the clipboard catalog marks no supports_tag_id).
        appended = rewrite_widget_tag_id(original.replace(
            encode_property_stream([WidgetProperty("tagId", 2, 0, -1)], qt_major=4),
            b"",
        ), 9)
        props = parse_property_stream(appended, qt_major=4)
        self.assertEqual(props[-1].key, "tagId")
        self.assertEqual(props[-1].value, 9)
        self.assertEqual(
            encode_property_stream(props[:-1], qt_major=4), original.replace(
                encode_property_stream([WidgetProperty("tagId", 2, 0, -1)], qt_major=4),
                b"",
            )
        )

    def test_rewrite_tag_refs_only_touches_namespace_1(self) -> None:
        text = (
            "(Speed#1%1)(ScreenA#2%2)(Sprite#3%6)(Speed#1%1,4)"
            "(Unknown#5%1)(Group#6%7)(Speed#1%10)"
        )
        rewritten = rewrite_tag_refs_in_text(text, {"Speed": 42})
        self.assertEqual(
            rewritten,
            "(Speed#42%1)(ScreenA#2%2)(Sprite#3%6)(Speed#42%1,4)"
            "(Unknown#5%1)(Group#6%7)(Speed#1%10)",
        )
        self.assertEqual(rewrite_tag_refs_in_text(text, {}), text)


class TestAlarmsWriter(unittest.TestCase):
    def _seed(self) -> tuple[sqlite3.Connection, dict[str, int]]:
        con = _seed_vendor_db()
        self.addCleanup(con.close)
        connection_ids = write_connections(
            con, [ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.10")]
        )
        tag_ids = write_tags(
            con,
            [
                TagSpec(name="Speed", data_type="word", connection="PLC",
                        address="D100"),
                TagSpec(name="Start", data_type="bit"),
                TagSpec(name="Text", data_type="string", length=10),
            ],
            connection_ids,
        )
        return con, tag_ids

    def test_writes_discrete_and_analog_alarms_with_i18n(self) -> None:
        con, tag_ids = self._seed()
        written = write_alarms(
            con,
            [
                AlarmSpec(kind="analog", text="Speed high", tag="Speed",
                          limit=80, limit_mode="high", alarm_class="Warnings",
                          delay=2, info_text="check drive"),
                AlarmSpec(kind="analog", text="Speed low", tag="Speed",
                          limit=5, limit_mode="low"),
                AlarmSpec(kind="discrete", text="Start pressed", tag="Start",
                          number=7),
            ],
            tag_ids,
        )
        self.assertEqual(written, [("analog", 1), ("analog", 2), ("discrete", 1)])
        analog = con.execute(
            'SELECT Id, Number, Class, TriggerTag, LimitValue, TriggerMode, '
            'Delay, Acknowledgment, DataType, Infotext FROM "AnalogAlarms" ORDER BY Id'
        ).fetchall()
        self.assertEqual(analog[0][:6], (1, 1, 2, tag_ids["Speed"], "80#1", 1))
        self.assertEqual(analog[0][6:9], (2, 1, 3))
        self.assertIn("<i18n>", analog[0][9])
        self.assertEqual(analog[1][:6], (2, 2, 1, tag_ids["Speed"], "5#1", 0))
        discrete = con.execute(
            'SELECT Id, Number, Class, TriggerTag, TriggerBit, ConnectionId, '
            'Acknowledgment, DataType, TriggerMode FROM "DiscreteAlarms"'
        ).fetchone()
        self.assertEqual(
            discrete,
            (1, 7, 1, tag_ids["Start"], 0, -1, 1, 9, 0),
        )
        i18n = con.execute(
            'SELECT ClassName, RefId, propName, i18n_1, i18n_2, i18n_3 '
            'FROM "i18n" ORDER BY Id'
        ).fetchall()
        # 3 AlarmClasses DisplayName rows + 3 alarm texts + 1 InfoText
        self.assertEqual(len(i18n), 7)
        class_rows = [row for row in i18n if row[0] == "AlarmClasses" and row[2] == "DisplayName"]
        self.assertEqual(len(class_rows), 3)
        text_rows = [row for row in i18n if row[2] == "Text"]
        self.assertEqual(len(text_rows), 3)
        self.assertEqual(text_rows[0][:3], ("AnalogAlarms", "1", "Text"))
        info = [row for row in i18n if row[2] == "Infotext"]
        self.assertEqual(len(info), 1)
        self.assertEqual(info[0][:3], ("AnalogAlarms", "1", "Infotext"))
        self.assertIsNone(info[0][3])
        self.assertIsNone(info[0][5])

    def test_rejects_invalid_alarm_bindings(self) -> None:
        con, tag_ids = self._seed()
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [AlarmSpec(kind="analog", text="X", tag="Speed")],
                tag_ids,
            )
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [AlarmSpec(kind="analog", text="X", tag="Text", limit=1)],
                tag_ids,
            )
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [AlarmSpec(kind="discrete", text="X", tag="Text")],
                tag_ids,
            )
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [AlarmSpec(kind="discrete", text="X", tag="Start",
                           trigger_bit=3)],
                tag_ids,
            )
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [AlarmSpec(kind="analog", text="X", tag="Missing", limit=1)],
                tag_ids,
            )


def _valid_project() -> ProjectSpec:
    return ProjectSpec(
        screens=[
            ScreenSpec(
                screen_name="Main",
                widgets=[
                    WidgetSpec(
                        type="number_field", x=10, y=10, width=100, height=40,
                        name="num_speed", tag="Speed",
                    ),
                    WidgetSpec(
                        type="number_field", x=130, y=10, width=100, height=40,
                        name="num_bar", tag="Speed",
                    ),
                    WidgetSpec(
                        type="string_field", x=250, y=10, width=120, height=40,
                        name="txt_code", tag="Code",
                    ),
                    WidgetSpec(
                        type="progress_bar", x=10, y=60, width=200, height=24,
                        name="bar_speed", tag="Speed",
                    ),
                    WidgetSpec(
                        type="bit_button", x=250, y=60, width=100, height=40,
                        name="btn_start", tag="Start",
                    ),
                ],
            )
        ],
        connections=[
            ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.10"),
            ConnectionSpec(name="RTU", driver="modbus rtu", interface="COM3",
                           station=2),
        ],
        tags=[
            TagSpec(name="Speed", data_type="Word", connection="PLC",
                    address="D100"),
            TagSpec(name="Start", data_type="Bit"),
            TagSpec(name="Code", data_type="String", length=12),
        ],
        alarms=[
            AlarmSpec(kind="analog", text="Speed high", tag="Speed", limit=80),
            AlarmSpec(kind="discrete", text="Start", tag="Start"),
        ],
    )


class TestEngineeringValidation(unittest.TestCase):
    def test_valid_project_passes(self) -> None:
        result = validate_project(_valid_project())
        self.assertTrue(result.valid, msg=[asdict(e) for e in result.errors])
        self.assertEqual(result.errors, [])

    def test_rejects_every_documented_rule(self) -> None:
        project = _valid_project()
        project.connections.extend(
            [
                ConnectionSpec(name="PLC", driver="h5u", ip="192.168.1.11"),
                ConnectionSpec(name="BadDriver", driver="AllenBradley DF1"),
                ConnectionSpec(name="BadIP", driver="modbus tcp", ip="999.1.1.1"),
                ConnectionSpec(name="SerialIP", driver="modbus rtu",
                               interface="COM1", ip="10.0.0.1"),
            ]
        )
        project.tags.extend(
            [
                TagSpec(name="Speed", data_type="word"),
                TagSpec(name="BadType", data_type="Int64"),
                TagSpec(name="GhostConn", data_type="Word",
                        connection="Missing", address="D1"),
                TagSpec(name="NoAddr", data_type="Word", connection="PLC"),
                TagSpec(name="BadRange", data_type="Word", min_value=10,
                        max_value=1),
            ]
        )
        project.alarms.extend(
            [
                AlarmSpec(kind="analog", text="no limit", tag="Speed"),
                AlarmSpec(kind="analog", text="string tag", tag="Code",
                          limit=1),
                AlarmSpec(kind="discrete", text="string tag", tag="Code"),
                AlarmSpec(kind="analog", text="ghost", tag="Missing", limit=1),
            ]
        )
        project.screens[0].widgets.extend(
            [
                WidgetSpec(type="number_field", x=0, y=0, width=10, height=10,
                           name="bad_num", tag="Code"),
                WidgetSpec(type="string_field", x=20, y=0, width=10, height=10,
                           name="bad_str", tag="Speed"),
                WidgetSpec(type="bit_indicator", x=40, y=0, width=10, height=10,
                           name="bad_ref", tag="Missing"),
            ]
        )
        result = validate_project(project)
        codes = {issue.code for issue in result.errors}
        expected = {
            "DUPLICATE_CONNECTION_NAME",
            "UNSUPPORTED_CONNECTION_DRIVER",
            "INVALID_CONNECTION_IP",
            "DUPLICATE_TAG_NAME",
            "UNSUPPORTED_TAG_DATA_TYPE",
            "UNKNOWN_TAG_CONNECTION",
            "TAG_ADDRESS_REQUIRED",
            "INVALID_TAG_RANGE",
            "ALARM_LIMIT_REQUIRED",
            "ALARM_TAG_TYPE_MISMATCH",
            "UNKNOWN_ALARM_TAG",
            "UNKNOWN_WIDGET_TAG",
            "WIDGET_TAG_TYPE_MISMATCH",
        }
        self.assertTrue(expected <= codes, msg=sorted(expected - codes))
        self.assertFalse(result.valid)


class TestCapabilityGate(unittest.TestCase):
    def test_clipboard_rejects_engineering_data_file_allows_it(self) -> None:
        spec = ProjectSpec(
            screens=[
                ScreenSpec(
                    screen_name="Main",
                    widgets=[
                        WidgetSpec(type="number_field", x=0, y=0, width=10,
                                   height=10, tag="Speed")
                    ],
                )
            ],
            tags=[TagSpec(name="Speed", data_type="word")],
        )
        clipboard = check_capabilities(spec, CLIPBOARD_BACKEND)
        issues = [
            issue for issue in clipboard
            if issue.code == "engineering_data_unsupported"
        ]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].severity, "error")
        self.assertEqual(issues[0].context["tags"], 1)
        self.assertEqual(issues[0].context["tagged_widgets"], ["Main.0"])
        self.assertTrue(FILE_BACKEND.engineering_data)
        self.assertFalse(CLIPBOARD_BACKEND.engineering_data)
        self.assertTrue(FILE_BACKEND.to_dict()["engineering_data"])
        self.assertEqual(check_capabilities(spec, FILE_BACKEND), [])

    def test_plain_screen_still_passes_clipboard(self) -> None:
        plain = ProjectSpec(
            screens=[ScreenSpec(widgets=[
                WidgetSpec(type="text", x=0, y=0, width=10, height=10)
            ])]
        )
        self.assertEqual(check_capabilities(plain, CLIPBOARD_BACKEND), [])


class TestLiveRebuildEngineeringData(unittest.TestCase):
    """Full encrypted rebuild: connections + tags + alarms + tagId + event Args."""

    def _skip_reason(self) -> str | None:
        if discover_default_base_project() is None:
            return "no installed InoTouchPad examples found"
        try:
            NativeSqliteCodec()
        except HmiprojCodecError as exc:
            return f"vendor sqlite3.dll unavailable: {exc}"
        return None

    def test_rebuild_persists_engineering_data_and_bindings(self) -> None:
        reason = self._skip_reason()
        if reason:
            self.skipTest(reason)
        from itpeasy.backend.file.rebuild import rebuild_from_spec
        from itpeasy.backend.file.header import is_encrypted

        base = discover_default_base_project()
        assert base is not None
        codec = NativeSqliteCodec()
        spec = {
            "dsl_version": "1.0",
            "project_name": "M1_Live",
            "canvas": {"width": 1024, "height": 768},
            "start_screen": "M1_Main",
            "screens": [
                {
                    "screen_name": "M1_Main",
                    "screen_kind": "normal",
                    "screen_id": 1,
                    "canvas": {"width": 1024, "height": 768},
                    "widgets": [
                        {"type": "text", "name": "title", "x": 40, "y": 20,
                         "width": 300, "height": 40, "text": "M1 engineering"},
                        {"type": "bit_button", "name": "btn_start", "x": 40,
                         "y": 90, "width": 120, "height": 48, "text": "启动",
                         "tag": "StartFlag",
                         "events": [{"trigger": "press", "actions": [
                             {"type": "set_bit", "params": {"tag": "FlagBit"}}
                         ]}]},
                        {"type": "number_field", "name": "num_speed", "x": 200,
                         "y": 90, "width": 180, "height": 44, "tag": "Speed",
                         "decimals": 1},
                        {"type": "word_indicator", "name": "ind_state", "x": 400,
                         "y": 90, "width": 48, "height": 48, "tag": "Speed"},
                        {"type": "progress_bar", "name": "bar_speed", "x": 40,
                         "y": 170, "width": 300, "height": 24, "tag": "Speed",
                         "min_value": 0, "max_value": 100},
                        {"type": "string_field", "name": "txt_code", "x": 400,
                         "y": 170, "width": 180, "height": 36, "tag": "CodeText",
                         "max_length": 16},
                    ],
                }
            ],
            "connections": [
                {"name": "PLC_H5U", "driver": "h5u", "ip": "192.168.1.10",
                 "station": 1},
                {"name": "PLC_MB", "driver": "modbus tcp", "ip": "192.168.1.20",
                 "port": 502, "station": 1},
            ],
            "tags": [
                {"name": "StartFlag", "data_type": "Bit"},
                {"name": "FlagBit", "data_type": "Bit", "connection": "PLC_H5U",
                 "address": "M0"},
                {"name": "Speed", "data_type": "Word",
                 "connection": "PLC_H5U", "address": "D100", "min_value": 0,
                 "max_value": 100},
                {"name": "CodeText", "data_type": "String", "length": 16},
                {"name": "ModbusWord", "data_type": "Word",
                 "connection": "PLC_MB", "address": "4x 1"},
            ],
            "alarms": [
                {"kind": "discrete", "text": "启动中", "tag": "StartFlag",
                 "number": 1},
                {"kind": "analog", "text": "速度超限", "tag": "Speed",
                 "limit": 80, "limit_mode": "high", "alarm_class": "Warnings"},
            ],
        }
        with tempfile.TemporaryDirectory(prefix="itpeasy_m1_live_") as tmp:
            root = Path(tmp)
            spec_path = root / "spec.json"
            spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            out_dir = root / "project"
            result = rebuild_from_spec(
                spec_path,
                base_project=base,
                out_dir=out_dir,
                allow_unsafe_widgets=True,
            )
            self.assertTrue(result.integrity_ok)
            self.assertTrue(result.still_encrypted)
            self.assertEqual(result.screens_created, 1)
            self.assertEqual(result.widgets_created, 6)
            self.assertEqual(result.events_created, 1)
            out_project = result.out_project
            self.assertTrue(is_encrypted(out_project.read_bytes()[:16]))

            with codec.open_working_db(out_project, write=False) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                connections = {
                    name: decode_connection_data(blob)
                    for name, blob in con.execute(
                        'SELECT Name, Data FROM "Connections" WHERE Id > 0'
                    )
                }
                self.assertEqual(connections["PLC_H5U"]["IP_Address"],
                                 "192.168.1.10")
                self.assertEqual(connections["PLC_H5U"]["Port"], 12939)
                self.assertEqual(connections["PLC_MB"]["IP_Address"],
                                 "192.168.1.20")
                self.assertEqual(connections["PLC_MB"]["Port"], 502)

                tags = {
                    row[0]: {
                        "id": int(row[1]),
                        "connection_id": int(row[2]),
                        "data_type": int(row[3]),
                        "length": int(row[4]),
                        "address": row[5],
                    }
                    for row in con.execute(
                        'SELECT Name, Id, ConnectionId, DataType, Length, Address '
                        'FROM "Tags" WHERE Id > 0'
                    )
                }
                self.assertEqual(tags["StartFlag"]["connection_id"], 0)
                self.assertEqual(tags["StartFlag"]["data_type"], 9)
                self.assertEqual(tags["Speed"]["data_type"], 3)
                self.assertEqual(tags["Speed"]["address"], "D 100")
                self.assertGreater(tags["Speed"]["connection_id"], 0)
                self.assertEqual(tags["CodeText"]["data_type"], 10)
                self.assertEqual(tags["CodeText"]["length"], 16)

                analog = con.execute(
                    'SELECT Number, Class, TriggerTag, LimitValue, TriggerMode, '
                    'Acknowledgment, DataType FROM "AnalogAlarms"'
                ).fetchall()
                self.assertEqual(len(analog), 1)
                self.assertEqual(analog[0][:5], (
                    1, 2, tags["Speed"]["id"], "80#1", 1,
                ))
                self.assertEqual(analog[0][6], 3)
                discrete = con.execute(
                    'SELECT Number, Class, TriggerTag, TriggerBit, ConnectionId, '
                    'DataType FROM "DiscreteAlarms"'
                ).fetchall()
                self.assertEqual(discrete, [(1, 1, tags["StartFlag"]["id"], 0, -1, 9)])

                screen_id = con.execute(
                    'SELECT Id FROM "ScreenList" WHERE Name = ?', ("M1_Main",)
                ).fetchone()[0]
                widget_rows = con.execute(
                    'SELECT Id, Name, ClassName, Data IS NULL, hex(Data) '
                    'FROM "Screen" WHERE ScreenId = ? ORDER BY Id',
                    (int(screen_id),),
                ).fetchall()
                by_name = {row[1]: row for row in widget_rows}
                self.assertEqual(
                    {name for name in by_name},
                    {"title", "btn_start", "num_speed", "ind_state",
                     "bar_speed", "txt_code"},
                )
                expected_tag = {
                    "btn_start": tags["StartFlag"]["id"],
                    "num_speed": tags["Speed"]["id"],
                    "ind_state": tags["Speed"]["id"],
                    "bar_speed": tags["Speed"]["id"],
                    "txt_code": tags["CodeText"]["id"],
                }
                for name, expected_id in expected_tag.items():
                    blob = bytes.fromhex(by_name[name][4] or "")
                    props = parse_property_stream(blob, qt_major=4)
                    tag_id = next(
                        (prop.value for prop in props if prop.key == "tagId"),
                        None,
                    )
                    self.assertEqual(
                        tag_id, expected_id,
                        msg=f"{name} tagId mismatch; props={[p.key for p in props]}",
                    )

                events = con.execute(
                    'SELECT Sender, Slot, Args, Signal FROM "function" '
                    'WHERE TableId = ?', (int(screen_id),)
                ).fetchall()
                set_bit = [row for row in events if row[1] == "SetBit"]
                self.assertEqual(len(set_bit), 1)
                self.assertEqual(set_bit[0][0], by_name["btn_start"][0])
                self.assertEqual(
                    set_bit[0][2],
                    f"(FlagBit#{tags['FlagBit']['id']}%1)",
                )


if __name__ == "__main__":
    unittest.main()