"""v0.4 Wave 2: chart/curve white-box codecs and MQTT topic persistence.

Covers:

* ``PieChart.pieData`` / ``XYCurve.xyChannelData`` (schema levels 0 and 1) /
  ``DynCurve.dynCurveData`` / ``TagMonitorView.tagMonitorData`` /
  ``OperationRecordView.columnWidths`` (``QList<int>``) byte-exact round-trips,
  real vendor payloads captured from the ``V1R7C03SPC2`` corpus, and
  truncated / over-long input rejection;
* ``PublishList`` / ``PublishEntry`` / ``SubscribeList`` / ``SubscribeEntry`` /
  ``IOTPublishList`` / ``IOTPublishEntry`` plus broker-XML persistence against
  both deployed table revisions, with validation and atomicity checks;
* an encrypted ``.hmiproj`` integration test that skips cleanly when the local
  32-bit vendor ``sqlite3.dll`` bridge is unavailable.
"""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.clipboard.whitebox import WhiteboxCodecError  # noqa: E402
from itpeasy.backend.clipboard.whitebox_charts import (  # noqa: E402
    WhiteboxChartCodecError,
    build_xy_channel_data,
    decode_dyn_curve_data,
    decode_int_list,
    decode_pie_data,
    decode_tag_monitor_data,
    decode_xy_channel_data,
    encode_dyn_curve_data,
    encode_int_list,
    encode_pie_data,
    encode_tag_monitor_data,
    encode_xy_channel_data,
)
from itpeasy.backend.file.codec import (  # noqa: E402
    HmiprojCodecError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.backend.file.header import is_encrypted  # noqa: E402
from itpeasy.backend.file.mqtt import (  # noqa: E402
    HmiprojMqttError,
    MqttPublishTopicSpec,
    MqttSubscribeTopicSpec,
    build_broker_xml,
    read_mqtt_config,
    write_mqtt_to_hmiproj,
    write_mqtt_topics,
)

#: Real ``PieChart.pieData`` (4 channels, 108 B) from the vendor ``demo`` project.
PIE_VENDOR_HEX = (
    "00000008997c56fe005f00310000000101ffffffff555500000000000000"
    "08997c56fe005f00320000000201ffffaaaa5555ffff000000000008997c"
    "56fe005f00330000000301ffff0000aaaaffff000000000008997c56fe00"
    "5f00340000000401ffffffffaaaa00000000"
)
#: Real ``XYCurve.xyChannelData`` (2 channels, schema level 1, 213 B).
XY_VENDOR_HEX = (
    "000000020000000001000000020000000002000000030000000100000003"
    "00000001ffffffff00000005ffffffffffffffffffffffffffffffff0000"
    "000000000000405900000000000000000000000000004059000000000000"
    "01ffffffff999900000000ffffffffffffffffffffffff0100000005ffff"
    "ffff000000040000000300000001ffffffff00000006ffffffffffffffff"
    "ffffffffffffffff000000000000000040590000000000000000000000"
    "000000405900000000000001ffff33336666ffff0000ffffffffffffffff"
    "ffffffff"
)
#: Real empty ``TagMonitorView.tagMonitorData`` (17 B) from the native catalog.
TAG_MONITOR_EMPTY_HEX = "0000000500000001007003020500000000"

DEFAULT_STATUS_VERSION = 0x10070030205


class TestWhiteboxChartErrors(unittest.TestCase):
    def test_error_is_a_value_error_and_whitebox_error(self) -> None:
        self.assertTrue(issubclass(WhiteboxChartCodecError, ValueError))
        self.assertTrue(issubclass(WhiteboxChartCodecError, WhiteboxCodecError))


# ---------------------------------------------------------------------------
# PieChart.pieData
# ---------------------------------------------------------------------------
class TestPieChartCodec(unittest.TestCase):
    def test_real_vendor_payload_roundtrip(self) -> None:
        raw = bytes.fromhex(PIE_VENDOR_HEX)
        channels = decode_pie_data(raw)
        self.assertEqual(len(channels), 4)
        self.assertEqual(
            [channel["name"] for channel in channels],
            ["饼图_1", "饼图_2", "饼图_3", "饼图_4"],
        )
        self.assertEqual([channel["tagId"] for channel in channels], [1, 2, 3, 4])
        self.assertEqual(encode_pie_data(channels), raw)

    def test_high_level_color_shortcuts_roundtrip(self) -> None:
        channels = [
            {"name": "运行", "tagId": 11, "color": "#22C55E"},
            {"name": "停止", "tagId": -1, "color": "#94A3B8"},
            {"name": "告警", "tagId": 12, "color": "#EF444480"},
        ]
        raw = encode_pie_data(channels)
        decoded = decode_pie_data(raw)
        self.assertEqual(decoded[0]["color"]["hex"], "#22c55e")
        self.assertEqual(decoded[1]["color"]["hex"], "#94a3b8")
        self.assertEqual(decoded[2]["color"]["alpha"], 0x8080)
        self.assertEqual(encode_pie_data(decoded), raw)

    def test_truncated_payload_raises(self) -> None:
        raw = bytes.fromhex(PIE_VENDOR_HEX)
        for cut in (1, 3, 5, 10, 26, len(raw) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(WhiteboxChartCodecError):
                    decode_pie_data(raw[:cut])

    def test_invalid_encodings_raise(self) -> None:
        cases = (
            [{"name": "x", "tagId": 1, "color": "not-a-color"}],
            [{"name": "x", "tagId": True, "color": "#000000"}],
            [{"name": "x", "color": "#000000"}],
            [{"tagId": 1, "color": "#000000"}],
            [{"name": "x", "tagId": 1}],
            "not-a-list",
        )
        for channels in cases:
            with self.subTest(channels=channels):
                with self.assertRaises(WhiteboxChartCodecError):
                    encode_pie_data(channels)


# ---------------------------------------------------------------------------
# XYCurve.xyChannelData
# ---------------------------------------------------------------------------
class TestXYCurveCodec(unittest.TestCase):
    def test_real_vendor_payload_level1_roundtrip(self) -> None:
        raw = bytes.fromhex(XY_VENDOR_HEX)
        doc = decode_xy_channel_data(raw)
        self.assertEqual(doc["schemaLevel"], 1)
        self.assertEqual(doc["versionVariant"], {"type": 2, "value": 1, "flag": 0})
        self.assertEqual(len(doc["channels"]), 2)
        channel = doc["channels"][0]
        self.assertEqual(channel["channelIndex"], 0)
        self.assertEqual(channel["xSourceTagId"], 2)
        self.assertEqual(channel["ySourceTagId"], 3)
        self.assertEqual(channel["lineWidth"], 3)
        self.assertEqual(channel["samplePoints"], 5)
        self.assertEqual(channel["xMax"], 100.0)
        self.assertEqual(channel["v1Ext"], [-1, -1, -1])
        self.assertEqual(encode_xy_channel_data(doc), raw)

    def test_level0_builder_roundtrip(self) -> None:
        raw = build_xy_channel_data(
            [{"xSourceTagId": 1, "ySourceTagId": 2, "color": "#22C55E"}],
            schema_level=0,
        )
        doc = decode_xy_channel_data(raw)
        self.assertEqual(doc["schemaLevel"], 0)
        self.assertEqual(doc["versionVariant"], {"type": 2, "value": 0, "flag": 0})
        self.assertIsNone(doc["channels"][0]["v1Ext"])
        self.assertEqual(encode_xy_channel_data(doc), raw)

    def test_level1_builder_defaults_are_safe(self) -> None:
        raw = build_xy_channel_data([{}], schema_level=1)
        doc = decode_xy_channel_data(raw)
        channel = doc["channels"][0]
        self.assertEqual(channel["channelIndex"], 0)
        self.assertEqual(channel["lineWidth"], 2)
        self.assertEqual(channel["lineStyle"], 1)
        self.assertEqual(channel["samplePoints"], 20)
        self.assertEqual(channel["xMin"], 0.0)
        self.assertEqual(channel["xMax"], 100.0)
        self.assertEqual(channel["yMin"], 0.0)
        self.assertEqual(channel["yMax"], 100.0)
        self.assertEqual(channel["v1Ext"], [-1, -1, -1])
        self.assertEqual(channel["color"]["hex"], "#22c55e")
        self.assertEqual(encode_xy_channel_data(doc), raw)

    def test_builder_uses_distinct_palette_colors(self) -> None:
        raw = build_xy_channel_data([{}, {}, {}], schema_level=1)
        doc = decode_xy_channel_data(raw)
        colors = [channel["color"]["hex"] for channel in doc["channels"]]
        self.assertEqual(len(set(colors)), 3)
        self.assertEqual(encode_xy_channel_data(doc), raw)

    def test_truncated_payload_raises(self) -> None:
        raw = bytes.fromhex(XY_VENDOR_HEX)
        for cut in (1, 4, 8, 9, 12, 13, 14, 20, 60, 100, 200, len(raw) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(WhiteboxChartCodecError):
                    decode_xy_channel_data(raw[:cut])

    def test_trailing_bytes_raise(self) -> None:
        with self.assertRaises(WhiteboxChartCodecError):
            decode_xy_channel_data(bytes.fromhex(XY_VENDOR_HEX) + b"\x00")

    def test_unsupported_version_and_level_raise(self) -> None:
        unsupported_type = struct.pack(">IBd", 6, 0, 1.0) + struct.pack(">i", 0)
        with self.assertRaises(WhiteboxChartCodecError):
            decode_xy_channel_data(unsupported_type)
        unsupported_level = struct.pack(">IBi", 2, 0, 2) + struct.pack(">i", 0)
        with self.assertRaises(WhiteboxChartCodecError):
            decode_xy_channel_data(unsupported_level)

    def test_channel_count_overflow_raises(self) -> None:
        raw = struct.pack(">IBi", 2, 0, 1) + struct.pack(">i", 65)
        with self.assertRaises(WhiteboxChartCodecError):
            decode_xy_channel_data(raw)

    def test_encoder_rejects_missing_or_invalid_fields(self) -> None:
        base = {
            "versionVariant": {"type": 2, "value": 1, "flag": 0},
            "schemaLevel": 1,
            "channels": [
                {
                    "channelIndex": 0,
                    "xSourceTagId": 1,
                    "ySourceTagId": 2,
                    "controlTagId": -1,
                    "lineWidth": 2,
                    "lineStyle": 1,
                    "pointCountTagId": -1,
                    "samplePoints": 20,
                    "xMinTagId": -1,
                    "xMaxTagId": -1,
                    "yMinTagId": -1,
                    "yMaxTagId": -1,
                    "xMin": 0.0,
                    "xMax": 100.0,
                    "yMin": 0.0,
                    "yMax": 100.0,
                    "color": "#22C55E",
                    "v1Ext": [-1, -1, -1],
                }
            ],
        }
        with self.assertRaises(WhiteboxChartCodecError):
            encode_xy_channel_data({**base, "schemaLevel": 0})
        incomplete = {**base, "channels": [dict(base["channels"][0])]}
        del incomplete["channels"][0]["lineWidth"]
        with self.assertRaises(WhiteboxChartCodecError):
            encode_xy_channel_data(incomplete)
        bad_ext = {**base, "channels": [dict(base["channels"][0], v1Ext=[1, 2])]}
        with self.assertRaises(WhiteboxChartCodecError):
            encode_xy_channel_data(bad_ext)
        with self.assertRaises(WhiteboxChartCodecError):
            build_xy_channel_data([{}], schema_level=2)


# ---------------------------------------------------------------------------
# DynCurve.dynCurveData
# ---------------------------------------------------------------------------
class TestDynCurveCodec(unittest.TestCase):
    def _document(self) -> dict:
        return {
            "versionVariant": {
                "type": 5,
                "value": DEFAULT_STATUS_VERSION,
                "flag": 0,
            },
            "segments": [
                {"fields": [1, -2, 3, -4, 5]},
                {"fields": [0, 0, 0, 0, 0]},
            ],
            "trailingParam": -1,
        }

    def test_roundtrip_is_byte_exact(self) -> None:
        doc = self._document()
        raw = encode_dyn_curve_data(doc)
        self.assertEqual(len(raw), 13 + 4 + 2 * 20 + 4)
        decoded = decode_dyn_curve_data(raw)
        self.assertEqual(decoded, doc)
        self.assertEqual(encode_dyn_curve_data(decoded), raw)

    def test_truncated_payload_raises(self) -> None:
        raw = encode_dyn_curve_data(self._document())
        for cut in (1, 4, 8, 12, 13, 16, 17, 20, 40, len(raw) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(WhiteboxChartCodecError):
                    decode_dyn_curve_data(raw[:cut])

    def test_trailing_bytes_raise(self) -> None:
        raw = encode_dyn_curve_data(self._document())
        with self.assertRaises(WhiteboxChartCodecError):
            decode_dyn_curve_data(raw + b"\x00")

    def test_overflow_and_bad_segments_raise(self) -> None:
        too_many = (
            struct.pack(">IBQ", 5, 0, DEFAULT_STATUS_VERSION)
            + struct.pack(">i", 4097)
        )
        with self.assertRaises(WhiteboxChartCodecError):
            decode_dyn_curve_data(too_many)
        bad_doc = self._document()
        bad_doc["segments"][0]["fields"] = [1, 2, 3]
        with self.assertRaises(WhiteboxChartCodecError):
            encode_dyn_curve_data(bad_doc)


# ---------------------------------------------------------------------------
# TagMonitorView.tagMonitorData
# ---------------------------------------------------------------------------
class TestTagMonitorCodec(unittest.TestCase):
    def _document(self) -> dict:
        return {
            "versionVariant": {
                "type": 5,
                "value": DEFAULT_STATUS_VERSION,
                "flag": 0,
            },
            "items": [
                {
                    "tag": "Motor1_Speed",
                    "description": "Line 1 speed",
                    "states": [
                        {"flag": 0, "label": "停止"},
                        {"flag": 1, "label": "运行"},
                    ],
                },
                {
                    "tag": "Tank_Level",
                    "description": None,
                    "states": [
                        {"flag": 0, "label": "低"},
                        {"flag": 1, "label": "高"},
                    ],
                },
            ],
        }

    def test_real_empty_vendor_payload_roundtrip(self) -> None:
        raw = bytes.fromhex(TAG_MONITOR_EMPTY_HEX)
        doc = decode_tag_monitor_data(raw)
        self.assertEqual(doc["items"], [])
        self.assertEqual(doc["versionVariant"]["type"], 5)
        self.assertEqual(doc["versionVariant"]["value"], DEFAULT_STATUS_VERSION)
        self.assertEqual(encode_tag_monitor_data(doc), raw)

    def test_roundtrip_is_byte_exact(self) -> None:
        doc = self._document()
        raw = encode_tag_monitor_data(doc)
        decoded = decode_tag_monitor_data(raw)
        self.assertEqual(decoded, doc)
        self.assertEqual(encode_tag_monitor_data(decoded), raw)

    def test_truncated_payload_raises(self) -> None:
        raw = encode_tag_monitor_data(self._document())
        for cut in (1, 4, 8, 12, 13, 15, 17, 20, 30, len(raw) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(WhiteboxChartCodecError):
                    decode_tag_monitor_data(raw[:cut])

    def test_trailing_bytes_raise(self) -> None:
        raw = encode_tag_monitor_data(self._document())
        with self.assertRaises(WhiteboxChartCodecError):
            decode_tag_monitor_data(raw + b"\x00")

    def test_two_state_pairs_are_required(self) -> None:
        doc = self._document()
        doc["items"] = [
            {
                "tag": "Motor1_Speed",
                "description": None,
                "states": [{"flag": 0, "label": "停止"}],
            }
        ]
        with self.assertRaises(WhiteboxChartCodecError):
            encode_tag_monitor_data(doc)

    def test_item_count_overflow_raises(self) -> None:
        too_many = (
            struct.pack(">IBQ", 5, 0, DEFAULT_STATUS_VERSION)
            + struct.pack(">i", 4097)
        )
        with self.assertRaises(WhiteboxChartCodecError):
            decode_tag_monitor_data(too_many)


# ---------------------------------------------------------------------------
# QList<int> columnWidths
# ---------------------------------------------------------------------------
class TestIntListCodec(unittest.TestCase):
    def test_roundtrip_is_byte_exact(self) -> None:
        values = [120, 80, 0, -1, 32767, -32768]
        raw = encode_int_list(values)
        self.assertEqual(len(raw), 4 + 4 * len(values))
        self.assertEqual(decode_int_list(raw), values)
        self.assertEqual(encode_int_list(decode_int_list(raw)), raw)

    def test_empty_list_roundtrip(self) -> None:
        raw = encode_int_list([])
        self.assertEqual(raw, b"\x00\x00\x00\x00")
        self.assertEqual(decode_int_list(raw), [])

    def test_truncated_or_mismatched_count_raises(self) -> None:
        good = encode_int_list([1, 2])
        for payload in (b"", b"\x00\x00", good[:-1], good + b"\x00"):
            with self.subTest(payload=payload):
                with self.assertRaises(WhiteboxChartCodecError):
                    decode_int_list(payload)
        wrong_count = struct.pack(">I", 3) + struct.pack(">2i", 1, 2)
        with self.assertRaises(WhiteboxChartCodecError):
            decode_int_list(wrong_count)
        too_many = struct.pack(">I", 4097) + b"\x00" * (4 * 4097)
        with self.assertRaises(WhiteboxChartCodecError):
            decode_int_list(too_many)

    def test_encoder_rejects_out_of_range_or_non_sequence(self) -> None:
        for values in ([2**31], [-(2**31) - 1], "not-a-list", [True]):
            with self.subTest(values=values):
                with self.assertRaises(WhiteboxChartCodecError):
                    encode_int_list(values)


# ---------------------------------------------------------------------------
# MQTT offline tests
# ---------------------------------------------------------------------------
_TAG_ROWS = (
    (1, "Motor1_Speed"),
    (2, "Motor1_Status"),
    (3, "Tank_Level"),
    (10, "MQTT_Host"),
    (11, "MQTT_Port"),
    (12, "MQTT_Status"),
    (13, "MQTT_Error"),
)


def _make_db(*, legacy: bool = False) -> sqlite3.Connection:
    """Create the empirical MQTT schema in memory (modern or legacy revision)."""
    con = sqlite3.connect(":memory:")
    con.execute('CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT)')
    con.executemany('INSERT INTO "Tags" ("Id", "Name") VALUES (?, ?)', _TAG_ROWS)

    list_sort = "" if legacy else ', "SortId" REAL'
    entry_sort = ', "SortId" TEXT' if legacy else ""
    con.execute(
        'CREATE TABLE "PublishList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"SendMode" INTEGER DEFAULT 0, "Cycle" INTEGER DEFAULT 5, '
        '"Retain" INTEGER DEFAULT 0, "Qos" INTEGER DEFAULT 0, '
        '"Compress" INTEGER DEFAULT 0, "CheckDateTime" INTEGER DEFAULT 0'
        f"{list_sort})"
    )
    con.execute(
        'CREATE TABLE "PublishEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1'
        f"{entry_sort})"
    )
    con.execute(
        'CREATE TABLE "SubscribeList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"Qos" INTEGER DEFAULT 0, "Compress" INTEGER DEFAULT 0, '
        '"CheckDateTime" INTEGER DEFAULT 0'
        f"{list_sort})"
    )
    con.execute(
        'CREATE TABLE "SubscribeEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1'
        f"{entry_sort})"
    )
    con.execute(
        'CREATE TABLE "IOTPublishList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"SendMode" INTEGER DEFAULT 0, "Cycle" INTEGER DEFAULT 5, '
        '"Retain" INTEGER DEFAULT 0, "Qos" INTEGER DEFAULT 0, '
        '"Compress" INTEGER DEFAULT 0, "CheckDateTime" INTEGER DEFAULT 0'
        f"{list_sort})"
    )
    con.execute(
        'CREATE TABLE "IOTPublishEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1, '
        '"Unit" TEXT, "Description" TEXT, "DisplayFormat" TEXT)'
    )
    return con


def _sample_publishes() -> list[dict]:
    return [
        {
            "name": "pub_status",
            "topic": "factory/line1/status",
            "sendMode": "cyclic",
            "cycle": 10,
            "retain": True,
            "qos": 0,
            "entries": [
                {"name": "speed", "tag": "Motor1_Speed"},
                {"name": "state", "tag": "Motor1_Status"},
            ],
        },
        {
            "name": "pub_level",
            "topic": "factory/line1/level",
            "sendMode": "onChange",
            "qos": 1,
            "compress": True,
            "entries": [{"name": "level", "tag": "Tank_Level"}],
        },
        {
            "name": "pub_alert",
            "topic": "factory/line1/alert",
            "sendMode": 1,
            "cycle": 5,
            "qos": 2,
            "entries": [{"name": "alert", "tag": "Motor1_Status"}],
        },
    ]


def _sample_subscribes() -> list[dict]:
    return [
        {
            "name": "sub_cmd",
            "topic": "factory/line1/cmd/#",
            "qos": 1,
            "entries": [{"name": "cmd", "tag": "Motor1_Speed"}],
        }
    ]


class TestMqttOffline(unittest.TestCase):
    def _db(self, *, legacy: bool = False) -> sqlite3.Connection:
        con = _make_db(legacy=legacy)
        self.addCleanup(con.close)
        return con

    def test_publish_and_subscribe_roundtrip(self) -> None:
        con = self._db()
        result = write_mqtt_topics(
            con,
            publishes=_sample_publishes(),
            subscribes=_sample_subscribes(),
        )
        self.assertEqual(result.publish_topics, 3)
        self.assertEqual(result.subscribe_topics, 1)
        self.assertEqual(result.publish_entries, 4)
        self.assertEqual(result.subscribe_entries, 1)
        self.assertFalse(result.broker_written)

        config = read_mqtt_config(con)
        self.assertIsNone(config["broker"])
        publishes = {item["name"]: item for item in config["publish"]}
        self.assertEqual(set(publishes), {"pub_status", "pub_level", "pub_alert"})
        status = publishes["pub_status"]
        self.assertEqual(status["sendMode"], 0)
        self.assertEqual(status["cycle"], 10)
        self.assertTrue(status["retain"])
        self.assertEqual(status["qos"], 0)
        self.assertEqual(
            [(entry["name"], entry["tag"], entry["tagId"]) for entry in status["entries"]],
            [("speed", "Motor1_Speed", 1), ("state", "Motor1_Status", 2)],
        )
        level = publishes["pub_level"]
        self.assertEqual(level["sendMode"], 1)
        self.assertEqual(level["qos"], 1)
        self.assertTrue(level["compress"])
        alert = publishes["pub_alert"]
        self.assertEqual(alert["sendMode"], 1)
        self.assertEqual(alert["qos"], 2)
        subscribe = config["subscribe"][0]
        self.assertEqual(subscribe["name"], "sub_cmd")
        self.assertEqual(subscribe["topic"], "factory/line1/cmd/#")
        self.assertEqual(subscribe["qos"], 1)
        self.assertEqual(subscribe["entries"][0]["tagId"], 1)

        # ParentId + qos + entry tag ids are persisted exactly.
        rows = con.execute(
            'SELECT "Id", "ParentId", "Name", "TagName", "TagId" '
            'FROM "PublishEntry" ORDER BY "Id"'
        ).fetchall()
        self.assertEqual(rows[0], (1, status["id"], "speed", "Motor1_Speed", 1))
        self.assertEqual(
            sorted({row[1] for row in rows}),
            sorted(item["id"] for item in config["publish"]),
        )

    def test_read_output_can_be_written_back(self) -> None:
        con = self._db()
        write_mqtt_topics(
            con, publishes=_sample_publishes(), subscribes=_sample_subscribes()
        )
        config = read_mqtt_config(con)
        result = write_mqtt_topics(
            con,
            publishes=config["publish"],
            subscribes=config["subscribe"],
            replace_existing=True,
        )
        self.assertEqual(result.publish_topics, 3)
        self.assertEqual(result.subscribe_topics, 1)
        rewritten = read_mqtt_config(con)

        def summary(items: list[dict]) -> list[tuple]:
            return [
                (
                    item["name"],
                    item["topic"],
                    item["qos"],
                    [(entry["name"], entry["tag"], entry["tagId"]) for entry in item["entries"]],
                )
                for item in items
            ]

        self.assertEqual(summary(rewritten["publish"]), summary(config["publish"]))
        self.assertEqual(summary(rewritten["subscribe"]), summary(config["subscribe"]))

    def test_broker_xml_roundtrip_and_tag_binding(self) -> None:
        con = self._db()
        result = write_mqtt_topics(
            con,
            publishes=_sample_publishes()[:1],
            broker={
                "hostTag": "MQTT_Host",
                "portTag": "MQTT_Port",
                "clientId": "HMI01",
                "username": "admin",
                "password": "secret",
                "verify": True,
                "statusTag": "MQTT_Status",
                "errorTag": "MQTT_Error",
                "autoConnect": True,
                "heartCycle": 15,
                "idleTime": 2,
                "comment": "Line1 broker",
            },
        )
        self.assertTrue(result.broker_written)
        config = read_mqtt_config(con)
        self.assertIsNotNone(config["broker"])
        broker = config["broker"]
        self.assertEqual(broker["version"], "3.1")
        self.assertEqual(broker["hostMode"], 2)
        self.assertEqual(broker["hostTagId"], 10)
        self.assertEqual(broker["portMode"], 2)
        self.assertEqual(broker["portTagId"], 11)
        self.assertEqual(broker["clientId"], "HMI01")
        self.assertEqual(broker["username"], "admin")
        self.assertEqual(broker["password"], "secret")
        self.assertEqual(broker["verify"], 1)
        self.assertEqual(broker["statusTagId"], 12)
        self.assertEqual(broker["errorTagId"], 13)
        self.assertEqual(broker["heartCycle"], 15)
        self.assertEqual(broker["idleTime"], 2)
        self.assertEqual(broker["comment"], "Line1 broker")
        root = ET.fromstring(config["broker_xml"])
        self.assertEqual(root.tag, "MQTTServer")
        self.assertEqual(root.get("MQTTVersion"), "3.1")

    def test_build_broker_xml_literal_fields(self) -> None:
        xml_text = build_broker_xml(
            {
                "host": "192.168.1.20",
                "port": 1884,
                "clientId": "Panel-7",
                "username": "operator",
                "password": "pw",
                "verify": False,
                "autoConnect": False,
            }
        )
        root = ET.fromstring(xml_text)
        self.assertEqual(root.find("IP").attrib["ipValueMode"], "1")
        self.assertEqual(root.find("IP").attrib["ipValue"], "192.168.1.20")
        self.assertEqual(root.find("Port").attrib["portValue"], "1884")
        self.assertEqual(root.find("Registration").attrib["registrationValue"], "Panel-7")
        self.assertEqual(root.find("Verify").attrib["verifyMark"], "0")
        self.assertEqual(root.find("Other").attrib["autoConnect"], "0")

    def test_dataclass_specs_are_accepted(self) -> None:
        con = self._db()
        publish = MqttPublishTopicSpec(
            name="dc_pub",
            topic="dc/pub",
            qos=2,
            entries=[{"name": "e", "tag": "Motor1_Speed"}],
        )
        subscribe = MqttSubscribeTopicSpec(
            name="dc_sub",
            topic="dc/sub/#",
            qos=0,
            entries=[{"name": "e2", "tag": "Tank_Level"}],
        )
        result = write_mqtt_topics(con, publishes=[publish], subscribes=[subscribe])
        self.assertEqual(result.publish_topics, 1)
        self.assertEqual(result.subscribe_topics, 1)
        config = read_mqtt_config(con)
        self.assertEqual(config["publish"][0]["qos"], 2)
        self.assertEqual(config["subscribe"][0]["qos"], 0)

    def test_replace_existing_keeps_broker_row(self) -> None:
        con = self._db()
        write_mqtt_topics(
            con,
            publishes=_sample_publishes(),
            subscribes=_sample_subscribes(),
            broker={"host": "127.0.0.1"},
        )
        result = write_mqtt_topics(
            con,
            publishes=[
                {
                    "name": "only",
                    "topic": "only/topic",
                    "entries": [{"name": "x", "tag": "Motor1_Speed"}],
                }
            ],
            replace_existing=True,
        )
        self.assertTrue(result.replaced_existing)
        config = read_mqtt_config(con)
        self.assertEqual([item["name"] for item in config["publish"]], ["only"])
        self.assertEqual(config["subscribe"], [])
        self.assertEqual(config["iot_publish"], [])
        self.assertIsNotNone(config["broker"])
        self.assertEqual(config["broker"]["host"], "127.0.0.1")

    def test_merge_updates_topic_by_name_and_rewrites_entries(self) -> None:
        con = self._db()
        write_mqtt_topics(con, publishes=_sample_publishes())
        original = {item["name"]: item["id"] for item in read_mqtt_config(con)["publish"]}
        result = write_mqtt_topics(
            con,
            publishes=[
                {
                    "name": "pub_status",
                    "topic": "factory/line1/status-v2",
                    "qos": 2,
                    "entries": [{"name": "only", "tag": "Tank_Level"}],
                }
            ],
        )
        self.assertEqual(result.publish_topics, 1)
        config = read_mqtt_config(con)
        self.assertEqual(len(config["publish"]), 3)
        status = next(item for item in config["publish"] if item["name"] == "pub_status")
        self.assertEqual(status["id"], original["pub_status"])
        self.assertEqual(status["topic"], "factory/line1/status-v2")
        self.assertEqual(status["qos"], 2)
        self.assertEqual([entry["name"] for entry in status["entries"]], ["only"])

    def test_legacy_entry_sortid_revision_is_supported(self) -> None:
        con = self._db(legacy=True)
        result = write_mqtt_topics(
            con, publishes=_sample_publishes(), subscribes=_sample_subscribes()
        )
        self.assertEqual(result.publish_topics, 3)
        rows = con.execute(
            'SELECT "Name", "TagName", "SortId" FROM "PublishEntry" ORDER BY "Id"'
        ).fetchall()
        self.assertEqual(rows[0][2], "speed")
        sub_rows = con.execute(
            'SELECT "Name", "SortId" FROM "SubscribeEntry" ORDER BY "Id"'
        ).fetchall()
        self.assertEqual(sub_rows[0], ("cmd", "cmd"))
        # The long-lived column is absent on this revision and must be skipped.
        list_columns = {
            row[1] for row in con.execute('PRAGMA table_info("PublishList")')
        }
        self.assertNotIn("SortId", list_columns)

    def test_iot_publish_tables(self) -> None:
        con = self._db()
        result = write_mqtt_topics(
            con,
            iot_publishes=[
                {
                    "name": "iot_status",
                    "topic": "iot/line1/status",
                    "sendMode": "cyclic",
                    "cycle": 5,
                    "qos": 1,
                    "entries": [
                        {
                            "name": "speed",
                            "tag": "Motor1_Speed",
                            "unit": "rpm",
                            "description": "Line 1 speed",
                            "displayFormat": "%.1f",
                        }
                    ],
                }
            ],
        )
        self.assertEqual(result.iot_publish_topics, 1)
        self.assertEqual(result.iot_publish_entries, 1)
        config = read_mqtt_config(con)
        self.assertEqual(len(config["iot_publish"]), 1)
        entry = config["iot_publish"][0]["entries"][0]
        self.assertEqual(entry["tagId"], 1)
        self.assertEqual(entry["unit"], "rpm")
        self.assertEqual(entry["description"], "Line 1 speed")
        self.assertEqual(entry["displayFormat"], "%.1f")

    def test_read_missing_tables_returns_empty_config(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        self.assertEqual(
            read_mqtt_config(con),
            {
                "broker": None,
                "broker_xml": None,
                "publish": [],
                "subscribe": [],
                "iot_publish": [],
            },
        )

    def test_validation_failure_leaves_rows_untouched(self) -> None:
        con = self._db()
        write_mqtt_topics(con, publishes=_sample_publishes()[:1])

        def counts() -> tuple[int, int]:
            publish = con.execute('SELECT COUNT(*) FROM "PublishList"').fetchone()[0]
            entries = con.execute('SELECT COUNT(*) FROM "PublishEntry"').fetchone()[0]
            return int(publish), int(entries)

        before = counts()
        bad = _sample_publishes()[1]
        bad = {**bad, "qos": 3}
        with self.assertRaises(HmiprojMqttError):
            write_mqtt_topics(con, publishes=[_sample_publishes()[0], bad])
        self.assertEqual(counts(), before)

    def test_invalid_specs_are_rejected(self) -> None:
        con = self._db()
        valid = {
            "name": "topic",
            "topic": "a/b",
            "entries": [{"name": "e", "tag": "Motor1_Speed"}],
        }
        cases = (
            {**valid, "topic": ""},
            {**valid, "topic": "   "},
            {**valid, "qos": 3},
            {**valid, "qos": True},
            {**valid, "sendMode": "sometimes"},
            {**valid, "cycle": 0},
            {**valid, "cycle": 40000},
            {**valid, "retain": 1},
            {**valid, "entries": []},
            {**valid, "entries": [{"name": "e", "tag": "NoSuchTag"}]},
            {**valid, "entries": [{"name": "e", "tag": "Motor1_Speed", "extra": 1}]},
            {**valid, "entries": [{"name": "e", "tag": "Motor1_Speed"}, {"name": "e", "tag": "Tank_Level"}]},
            {**valid, "name": "x", "unknown": 1},
        )
        for bad in cases:
            with self.subTest(bad=bad):
                with self.assertRaises(HmiprojMqttError):
                    write_mqtt_topics(con, publishes=[bad])

    def test_duplicate_topic_names_are_rejected(self) -> None:
        con = self._db()
        topic = {
            "name": "same",
            "topic": "a/b",
            "entries": [{"name": "e", "tag": "Motor1_Speed"}],
        }
        with self.assertRaises(HmiprojMqttError):
            write_mqtt_topics(con, publishes=[topic, dict(topic)])

    def test_invalid_broker_specs_are_rejected(self) -> None:
        cases = (
            {"port": 1883},
            {"host": "127.0.0.1", "hostTag": "MQTT_Host"},
            {"host": "127.0.0.1", "version": "3.1.1"},
            {"host": "127.0.0.1", "port": 0},
            {"host": "127.0.0.1", "hostTag": "NoSuchTag"},
            {"host": "127.0.0.1", "unknown": True},
            {"host": "127.0.0.1", "verify": 1},
        )
        for broker in cases:
            with self.subTest(broker=broker):
                with self.assertRaises(HmiprojMqttError):
                    build_broker_xml(broker, {"MQTT_Host": 10})

    def test_tag_ids_override_project_table(self) -> None:
        con = self._db()
        con.execute('INSERT INTO "Tags" ("Id", "Name") VALUES (99, ?)', ("Runtime_Tag",))
        result = write_mqtt_topics(
            con,
            publishes=[
                {
                    "name": "override",
                    "topic": "override/topic",
                    "entries": [{"name": "e", "tag": "Runtime_Tag"}],
                }
            ],
            tag_ids={"Runtime_Tag": 42},
        )
        self.assertEqual(result.publish_entries, 1)
        row = con.execute(
            'SELECT "TagId" FROM "PublishEntry" WHERE "Name" = ?', ("e",)
        ).fetchone()
        self.assertEqual(row[0], 42)


# ---------------------------------------------------------------------------
# Real encrypted ``.hmiproj`` integration
# ---------------------------------------------------------------------------
class TestMqttHmiprojIntegration(unittest.TestCase):
    codec: NativeSqliteCodec
    base: Path
    tag_name: str
    tag_id: int

    @classmethod
    def setUpClass(cls) -> None:
        if os.name != "nt":
            raise unittest.SkipTest("native sqlite3.dll bridge requires Windows")
        try:
            cls.codec = NativeSqliteCodec()
            cls.base = discover_default_base_project()  # type: ignore[assignment]
        except (HmiprojCodecError, OSError) as exc:
            raise unittest.SkipTest(f"native sqlite3.dll bridge unavailable: {exc}")
        if cls.base is None:
            raise unittest.SkipTest("no vendor example .hmiproj available")
        try:
            with cls.codec.open_working_db(cls.base) as con:
                row = con.execute(
                    'SELECT "Name", "Id" FROM "Tags" '
                    'WHERE "Id" > 0 AND "Name" IS NOT NULL ORDER BY "Id" LIMIT 1'
                ).fetchone()
        except Exception as exc:  # noqa: BLE001 - any bridge failure means skip
            raise unittest.SkipTest(f"cannot read the vendor base project: {exc}")
        if row is None:
            raise unittest.SkipTest("vendor base project has no tags to bind")
        cls.tag_name = str(row[0])
        cls.tag_id = int(row[1])

    def test_write_encrypted_output_and_read_back(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_mqtt_") as tmp:
            out = Path(tmp) / "mqtt_out.hmiproj"
            result = write_mqtt_to_hmiproj(
                self.base,
                out,
                publishes=[
                    {
                        "name": "itp_pub_status",
                        "topic": "itpeasy/v04/status",
                        "sendMode": "cyclic",
                        "cycle": 10,
                        "retain": True,
                        "qos": 0,
                        "entries": [{"name": "v", "tag": self.tag_name}],
                    },
                    {
                        "name": "itp_pub_alert",
                        "topic": "itpeasy/v04/alert",
                        "sendMode": "onChange",
                        "qos": 2,
                        "entries": [{"name": "v2", "tag": self.tag_name}],
                    },
                ],
                subscribes=[
                    {
                        "name": "itp_sub_cmd",
                        "topic": "itpeasy/v04/cmd/#",
                        "qos": 1,
                        "entries": [{"name": "v3", "tag": self.tag_name}],
                    }
                ],
                broker={
                    "host": "127.0.0.1",
                    "port": 1883,
                    "clientId": "itpeasy-v04-test",
                    "autoConnect": True,
                },
            )

            self.assertTrue(result.encrypted_verified)
            self.assertEqual(result.publish_topics, 2)
            self.assertEqual(result.subscribe_topics, 1)
            self.assertEqual(result.publish_entries, 2)
            self.assertEqual(result.subscribe_entries, 1)
            self.assertEqual(result.output_path, out)
            self.assertTrue(out.is_file())
            self.assertTrue(is_encrypted(out.read_bytes()[:16]))
            self.assertTrue(self.codec.verify_encrypted(out))

            with self.codec.open_working_db(out) as con:
                config = read_mqtt_config(con)

            publishes = {item["name"]: item for item in config["publish"]}
            self.assertIn("itp_pub_status", publishes)
            status = publishes["itp_pub_status"]
            self.assertEqual(status["topic"], "itpeasy/v04/status")
            self.assertEqual(status["cycle"], 10)
            self.assertTrue(status["retain"])
            self.assertEqual(status["qos"], 0)
            self.assertEqual(status["entries"][0]["tag"], self.tag_name)
            self.assertEqual(status["entries"][0]["tagId"], self.tag_id)
            alert = publishes["itp_pub_alert"]
            self.assertEqual(alert["qos"], 2)
            self.assertEqual(alert["sendMode"], 1)

            subscribes = {item["name"]: item for item in config["subscribe"]}
            self.assertIn("itp_sub_cmd", subscribes)
            self.assertEqual(subscribes["itp_sub_cmd"]["qos"], 1)
            self.assertEqual(
                subscribes["itp_sub_cmd"]["entries"][0]["tagId"], self.tag_id
            )
            self.assertIsNotNone(config["broker"])
            self.assertEqual(config["broker"]["host"], "127.0.0.1")
            self.assertEqual(config["broker"]["clientId"], "itpeasy-v04-test")

    def test_refuses_to_overwrite_the_source_project(self) -> None:
        with self.assertRaises(HmiprojSafetyError):
            write_mqtt_to_hmiproj(
                self.base,
                self.base,
                publishes=[
                    {
                        "name": "unsafe",
                        "topic": "unsafe/topic",
                        "entries": [{"name": "v", "tag": self.tag_name}],
                    }
                ],
            )


if __name__ == "__main__":
    unittest.main()