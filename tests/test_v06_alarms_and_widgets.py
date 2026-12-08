"""Tests for v0.6 Path A: advanced alarm configuration & high-frequency widget shorthands."""

from __future__ import annotations

import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.capabilities import CLIPBOARD_BACKEND, FILE_BACKEND, check_capabilities
from itpeasy.backend.clipboard.compiler import compile_screen
from itpeasy.backend.file.alarms import (
    sync_alarm_class_i18n,
    write_alarm_classes,
    write_alarms,
)
from itpeasy.backend.file.codec import (
    NativeSqliteCodec,
    discover_default_base_project,
    discover_vendor_dirs,
    has_sqlite_key,
)
from itpeasy.backend.file.connections import EngineeringDataError, write_connections
from itpeasy.backend.file.eng_export import (
    export_alarm_classes,
    export_alarms,
    export_engineering_data,
)
from itpeasy.backend.file.rebuild import rebuild_from_spec
from itpeasy.backend.file.rebuild_parts.qss_sync import (
    find_alarm_bar_theme,
    patch_qss_style_blob,
    sync_alarm_bar_qss,
)
from itpeasy.backend.file.tags import write_tags
from itpeasy.dsl.models import AlarmClassSpec, AlarmSpec, ProjectSpec, ScreenSpec
from itpeasy.dsl.validator import validate_project, validate_screen
from itpeasy.version.registry import ProfileRegistry


def _has_real_bridge() -> bool:
    return bool(has_sqlite_key() and discover_vendor_dirs() and discover_default_base_project())


def _seed_alarm_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE "Connections" (
            "Id" INTEGER PRIMARY KEY, "Name" TEXT, "Driver" TEXT,
            "Data" BLOB, "Comment" TEXT DEFAULT '', "SortId" REAL DEFAULT 0
        );
        CREATE TABLE "Cycle" (
            "Id" INTEGER PRIMARY KEY, "Name" TEXT, "Time" INTEGER
        );
        INSERT INTO "Cycle" (Id, Name, Time) VALUES (1, '1s', 1000);
        CREATE TABLE "Tags" (
            "Id" INTEGER PRIMARY KEY, "Name" TEXT, "ConnectionId" INTEGER DEFAULT -1,
            "Address" TEXT DEFAULT '', "DataType" INTEGER, "Length" INTEGER DEFAULT 2,
            "StartValue" TEXT DEFAULT '', "AcquisitionCycle" INTEGER DEFAULT 1,
            "LowerLimit" TEXT DEFAULT '<No limit>#0',
            "UpperLimit" TEXT DEFAULT '<No limit>#0',
            "LinearScaling" INTEGER DEFAULT 0, "PLCMin" TEXT DEFAULT '0',
            "PLCMax" TEXT DEFAULT '100', "HMIMin" TEXT DEFAULT '0',
            "HMIMax" TEXT DEFAULT '100', "Retain" INTEGER DEFAULT 0,
            "Comment" TEXT DEFAULT '', "SortId" REAL DEFAULT 0,
            "FolderId" INTEGER DEFAULT -1, "DataLogId" INTEGER DEFAULT -1,
            "AddrBase" INTEGER DEFAULT 10, "IsSwapHLByte" INTEGER DEFAULT 0,
            "IsSwapHLWord" INTEGER DEFAULT 0, "IndirectAddr" INTEGER DEFAULT 0,
            "IndirectTagId" INTEGER DEFAULT -1
        );
        CREATE TABLE "AlarmClasses" (
            "Id" INTEGER PRIMARY KEY,
            "Name" TEXT,
            "DisplayName" TEXT,
            "Acknowledgment" INTEGER DEFAULT 0,
            "LogId" INTEGER DEFAULT -1,
            "C color" TEXT DEFAULT '#ff0000',
            "CD color" TEXT DEFAULT '#ff0000',
            "CA color" TEXT DEFAULT '#000000',
            "CDA color" TEXT DEFAULT '#000000',
            "C text" TEXT DEFAULT 'C',
            "D text" TEXT DEFAULT 'D',
            "A text" TEXT DEFAULT 'A',
            "Number" INTEGER,
            "SortId" REAL
        );
        INSERT INTO "AlarmClasses" VALUES
            (1, 'Errors', "<i18n>\n    <text lang='i18n_1'>!</text>\n    <text lang='i18n_2'>!</text>\n    <text lang='i18n_3'>!</text>\n</i18n>\n", 1, -1, '#ff0000', '#ff0000', '#000000', '#000000', 'C', 'D', 'A', 1, 1.0),
            (2, 'Warnings', "<i18n>\n    <text lang='i18n_1'>#</text>\n    <text lang='i18n_2'>#</text>\n    <text lang='i18n_3'>#</text>\n</i18n>\n", 0, -1, '#ffff00', '#ffff00', '#000000', '#000000', 'C', 'D', 'A', 2, 2.0),
            (3, 'System', "<i18n>\n    <text lang='i18n_1'>$</text>\n    <text lang='i18n_2'>$</text>\n    <text lang='i18n_3'>$</text>\n</i18n>\n", 0, -1, '#ff00ff', '#000000', '#000000', '#000000', 'C', 'D', 'A', 3, 3.0);
        CREATE TABLE "AnalogAlarms" (
            "Id" INTEGER PRIMARY KEY, "Text" TEXT, "Number" INTEGER,
            "Class" INTEGER DEFAULT 1, "TriggerTag" INTEGER DEFAULT -1,
            "LimitValue" TEXT DEFAULT '<No limit>#0', "TriggerMode" INTEGER DEFAULT 1,
            "HysteresisMode" INTEGER DEFAULT 0, "Hysteresis" INTEGER DEFAULT 0,
            "HysteresisInPercent" INTEGER DEFAULT 0, "Delay" INTEGER DEFAULT 0,
            "Infotext" TEXT DEFAULT '', "AlarmGroup" INTEGER DEFAULT -1,
            "Acknowledgment" INTEGER DEFAULT 1, "DataType" INTEGER DEFAULT -1,
            "SortId" REAL DEFAULT 0
        );
        CREATE TABLE "DiscreteAlarms" (
            "Id" INTEGER PRIMARY KEY, "Text" TEXT, "Number" INTEGER,
            "Class" INTEGER DEFAULT 1, "TriggerTag" INTEGER DEFAULT -1,
            "TriggerBit" INTEGER DEFAULT -1, "Infotext" TEXT DEFAULT '',
            "AlarmGroup" INTEGER DEFAULT -1,
            "HMIAckTag" INTEGER DEFAULT -1, "HMIAckBit" INTEGER DEFAULT -1,
            "PLCAckTag" INTEGER DEFAULT -1, "PLCAckBit" INTEGER DEFAULT -1,
            "ConnectionId" INTEGER DEFAULT -1, "Acknowledgment" INTEGER DEFAULT 1,
            "DataType" INTEGER DEFAULT -1, "SortId" REAL DEFAULT 0,
            "TriggerMode" INTEGER DEFAULT 0
        );
        CREATE TABLE "i18n" (
            "Id" INTEGER PRIMARY KEY, "ClassName" TEXT, "RefId" TEXT,
            "propName" TEXT, "i18n_1" TEXT, "i18n_2" TEXT, "i18n_3" TEXT
        );
        CREATE TABLE "qss" (
            "Name" TEXT, "Id" INTEGER PRIMARY KEY, "Style" BLOB,
            "Comment" TEXT DEFAULT '', "SortId" REAL DEFAULT 0
        );
        """
    )
    return con


def _compile_props(widget_dict: dict, *, theme: str = "industrial_light_blue") -> dict[str, object]:
    screen = ScreenSpec.from_dict(
        {
            "screen_name": "Test",
            "theme": theme,
            "canvas": {"width": 1024, "height": 768},
            "widgets": [widget_dict],
        }
    )
    compiled = compile_screen(screen, target_version="V1R7C03SPC2")
    return {p.key: p.value for p in compiled.widgets[-1].props}


class TestAdvancedAlarmModelsAndValidation(unittest.TestCase):
    def test_alarm_class_spec_parses_snake_and_camel_case(self) -> None:
        cls = AlarmClassSpec.from_dict(
            {
                "name": "errors",
                "displayName": "严重故障",
                "acknowledgment": True,
                "cColor": "#DC2626",
                "cdColor": "#F97316",
                "caColor": "#64748B",
                "cdaColor": "#16A34A",
                "cText": "发生",
                "dText": "恢复",
                "aText": "已确认",
            }
        )
        self.assertEqual(cls.name, "Errors")
        self.assertEqual(cls.display_name, "严重故障")
        self.assertEqual(cls.c_color, "#dc2626")
        self.assertEqual(cls.a_text, "已确认")

    def test_alarm_class_spec_rejects_custom_class_and_invalid_ack_combo(self) -> None:
        with self.assertRaises(ValueError):
            AlarmClassSpec.from_dict({"name": "CustomClass"})
        with self.assertRaises(ValueError):
            AlarmClassSpec.from_dict(
                {"name": "Warnings", "acknowledgment": False, "ca_color": "#112233"}
            )
        with self.assertRaises(ValueError):
            AlarmClassSpec.from_dict({"name": "Errors", "c_color": "red"})

    def test_alarm_spec_parses_limit_tag_and_ack_pairs(self) -> None:
        analog = AlarmSpec.from_dict(
            {
                "kind": "analog",
                "text": "超温报警",
                "tag": "TempPV",
                "limitTag": "TempSP",
                "limit_mode": "high",
            }
        )
        self.assertEqual(analog.limit_tag, "TempSP")
        self.assertIsNone(analog.limit)

        discrete = AlarmSpec.from_dict(
            {
                "kind": "discrete",
                "text": "急停触发",
                "tag": "AlarmWord",
                "trigger_bit": 0,
                "hmiAckTag": "HmiAckWord",
                "hmiAckBit": 0,
                "plcAckTag": "AlarmWord",
                "plcAckBit": 8,
            }
        )
        self.assertEqual(discrete.hmi_ack_tag, "HmiAckWord")
        self.assertEqual(discrete.hmi_ack_bit, 0)
        self.assertEqual(discrete.plc_ack_tag, "AlarmWord")
        self.assertEqual(discrete.plc_ack_bit, 8)

        with self.assertRaises(ValueError):
            AlarmSpec.from_dict(
                {"kind": "analog", "text": "x", "tag": "T", "limit": 80, "limit_tag": "SP"}
            )
        with self.assertRaises(ValueError):
            AlarmSpec.from_dict(
                {"kind": "discrete", "text": "x", "tag": "W", "hmi_ack_tag": "H"}
            )

    def test_validate_project_advanced_alarms_and_capabilities(self) -> None:
        base_spec = {
            "project_name": "AlarmTest",
            "connections": [{"name": "PLC1", "driver": "modbus_tcp", "ip": "192.168.1.10"}],
            "tags": [
                {"name": "TempPV", "data_type": "Float", "connection": "PLC1", "address": "4x 1"},
                {"name": "TempSP", "data_type": "Float", "connection": "PLC1", "address": "4x 3"},
                {"name": "AlarmWord", "data_type": "Word", "connection": "PLC1", "address": "4x 10"},
                {"name": "HmiAckWord", "data_type": "Word", "connection": "PLC1", "address": "4x 11"},
                {"name": "InternalWord", "data_type": "Word"},
                {"name": "LabelStr", "data_type": "String"},
            ],
            "alarm_classes": [
                {
                    "name": "Errors",
                    "display_name": "故障",
                    "acknowledgment": True,
                    "c_color": "#DC2626",
                    "cd_color": "#F59E0B",
                    "ca_color": "#475569",
                    "cda_color": "#16A34A",
                    "c_text": "发生",
                    "d_text": "恢复",
                    "a_text": "确认",
                }
            ],
            "alarms": [
                {
                    "kind": "analog",
                    "text": "温度超高",
                    "tag": "TempPV",
                    "limit_tag": "TempSP",
                    "limit_mode": "high",
                    "alarm_class": "Errors",
                },
                {
                    "kind": "discrete",
                    "text": "电机故障",
                    "tag": "AlarmWord",
                    "trigger_bit": 0,
                    "hmi_ack_tag": "HmiAckWord",
                    "hmi_ack_bit": 0,
                    "plc_ack_tag": "AlarmWord",
                    "plc_ack_bit": 8,
                    "alarm_class": "Errors",
                },
            ],
            "screens": [
                {
                    "screen_key": "main",
                    "screen_name": "主画面",
                    "bg_color": "#0B1220",
                    "widgets": [{"type": "text", "name": "t1", "x": 16, "y": 16, "text": "OK"}],
                }
            ],
        }
        project = ProjectSpec.from_dict(base_spec)
        res = validate_project(project)
        self.assertTrue(res.valid, res.errors)

        # Clipboard backend must reject alarm_classes-only engineering specs too
        cls_only = ProjectSpec.from_dict(
            {
                "project_name": "OnlyCls",
                "alarm_classes": [{"name": "Errors", "c_color": "#DC2626"}],
                "screens": [
                {
                    "screen_key": "main",
                    "screen_name": "主画面",
                    "bg_color": "#0B1220",
                    "widgets": [{"type": "text", "name": "t1", "x": 16, "y": 16, "text": "OK"}],
                }
            ],
            }
        )
        cb_issues = check_capabilities(cls_only, CLIPBOARD_BACKEND)
        self.assertTrue(any(i.code == "engineering_data_unsupported" for i in cb_issues))
        self.assertEqual(check_capabilities(cls_only, FILE_BACKEND), [])

        # Invalid cases: internal trigger tag with ack, plc_ack_bit == trigger_bit, non-numeric limit_tag
        bad = ProjectSpec.from_dict(
            {
                **base_spec,
                "alarms": [
                    {
                        "kind": "analog",
                        "text": "坏限值",
                        "tag": "TempPV",
                        "limit_tag": "LabelStr",
                    },
                    {
                        "kind": "discrete",
                        "text": "内部确认错",
                        "tag": "InternalWord",
                        "trigger_bit": 1,
                        "hmi_ack_tag": "HmiAckWord",
                        "hmi_ack_bit": 1,
                    },
                    {
                        "kind": "discrete",
                        "text": "PLC位冲突",
                        "tag": "AlarmWord",
                        "trigger_bit": 2,
                        "plc_ack_tag": "AlarmWord",
                        "plc_ack_bit": 2,
                    },
                ],
            }
        )
        bad_res = validate_project(bad)
        codes = {e.code for e in bad_res.errors}
        self.assertIn("ALARM_TAG_TYPE_MISMATCH", codes)
        self.assertIn("INVALID_ALARM_ACK_BINDING", codes)
        self.assertIn("INVALID_ALARM_ACK_BIT", codes)


class TestAlarmDbWriteAndExportRoundtrip(unittest.TestCase):
    def test_write_and_export_alarm_classes_and_advanced_alarms(self) -> None:
        con = _seed_alarm_db()
        self.addCleanup(con.close)

        conn_ids = write_connections(
            con, [{"name": "PLC1", "driver": "modbus_tcp", "ip": "192.168.1.20"}]
        )
        tag_ids = write_tags(
            con,
            [
                {"name": "TempPV", "data_type": "Float", "connection": "PLC1", "address": "4x 1"},
                {"name": "TempSP", "data_type": "Float", "connection": "PLC1", "address": "4x 3"},
                {"name": "AlarmWord", "data_type": "Word", "connection": "PLC1", "address": "4x 10"},
                {"name": "HmiAck", "data_type": "UInt16", "connection": "PLC1", "address": "4x 11"},
                {"name": "SmallByte", "data_type": "UInt8"},
            ],
            conn_ids,
        )

        updated_ids = write_alarm_classes(
            con,
            [
                {
                    "name": "Errors",
                    "display_name": "严重报警",
                    "acknowledgment": True,
                    "c_color": "#DC2626",
                    "cd_color": "#EA580C",
                    "ca_color": "#64748B",
                    "cda_color": "#16A34A",
                    "c_text": "发生",
                    "d_text": "恢复",
                    "a_text": "确认",
                }
            ],
        )
        self.assertEqual(updated_ids, [1])

        # Verify DB columns with spaces & i18n seeding for all 3 built-in classes
        row = con.execute(
            'SELECT "C color", "CD color", "CA color", "CDA color", '
            '"C text", "D text", "A text", Acknowledgment FROM "AlarmClasses" WHERE Id = 1'
        ).fetchone()
        self.assertEqual(
            row, ("#dc2626", "#ea580c", "#64748b", "#16a34a", "发生", "恢复", "确认", 1)
        )
        i18n_rows = con.execute(
            'SELECT RefId, i18n_2 FROM "i18n" WHERE ClassName = "AlarmClasses" AND propName = "DisplayName" ORDER BY CAST(RefId AS INTEGER)'
        ).fetchall()
        self.assertEqual(i18n_rows, [("1", "严重报警"), ("2", "#"), ("3", "$")])

        # Write advanced alarms (limit_tag, Int8/UInt8 numeric, hmi_ack + plc_ack)
        written = write_alarms(
            con,
            [
                {
                    "kind": "analog",
                    "text": "动态上限",
                    "tag": "TempPV",
                    "limit_tag": "TempSP",
                    "limit_mode": "high",
                    "alarm_class": "Errors",
                },
                {
                    "kind": "analog",
                    "text": "字节高限",
                    "tag": "SmallByte",
                    "limit": 200,
                    "limit_mode": "high",
                    "alarm_class": "Warnings",
                },
                {
                    "kind": "discrete",
                    "text": "主轴过载",
                    "tag": "AlarmWord",
                    "trigger_bit": 0,
                    "info_text": "检查主轴变频器",
                    "hmi_ack_tag": "HmiAck",
                    "hmi_ack_bit": 3,
                    "plc_ack_tag": "AlarmWord",
                    "plc_ack_bit": 8,
                    "alarm_class": "Errors",
                },
            ],
            tag_ids,
        )
        self.assertEqual(len(written), 3)

        # Verify raw SQLite values
        lv = con.execute(
            'SELECT LimitValue FROM "AnalogAlarms" WHERE Number = 1'
        ).fetchone()[0]
        self.assertEqual(lv, f"{tag_ids['TempSP']}#2")
        ack_row = con.execute(
            'SELECT HMIAckTag, HMIAckBit, PLCAckTag, PLCAckBit FROM "DiscreteAlarms" WHERE Number = 1'
        ).fetchone()
        self.assertEqual(ack_row, (tag_ids["HmiAck"], 3, tag_ids["AlarmWord"], 8))

        # Round-trip export
        exported_classes, cls_warns = export_alarm_classes(con)
        self.assertEqual(cls_warns, [])
        self.assertEqual(len(exported_classes), 3)
        for item in exported_classes:
            # Every exported class (including Warnings with acknowledgment=False) must parse cleanly!
            self.assertIsInstance(AlarmClassSpec.from_dict(item), AlarmClassSpec)
        err_cls = next(c for c in exported_classes if c["name"] == "Errors")
        self.assertEqual(err_cls["display_name"], "严重报警")
        self.assertEqual(err_cls["c_color"], "#dc2626")
        self.assertEqual(err_cls["a_text"], "确认")

        exported_alarms, alm_warns = export_alarms(con)
        self.assertEqual(alm_warns, [])
        self.assertEqual(len(exported_alarms), 3)
        dyn = next(a for a in exported_alarms if a["text"] == "动态上限")
        self.assertIsNone(dyn["limit"])
        self.assertEqual(dyn["limit_tag"], "TempSP")
        disc = next(a for a in exported_alarms if a["text"] == "主轴过载")
        self.assertEqual(disc["hmi_ack_tag"], "HmiAck")
        self.assertEqual(disc["hmi_ack_bit"], 3)
        self.assertEqual(disc["plc_ack_tag"], "AlarmWord")
        self.assertEqual(disc["plc_ack_bit"], 8)
        self.assertEqual(disc["info_text"], "检查主轴变频器")
        for item in exported_alarms:
            self.assertIsInstance(AlarmSpec.from_dict(item), AlarmSpec)

        # Calling sync_alarm_class_i18n again is idempotent
        self.assertEqual(sync_alarm_class_i18n(con), 0)

        # Writing invalid ack tag (internal trigger) raises EngineeringDataError
        with self.assertRaises(EngineeringDataError):
            write_alarms(
                con,
                [
                    {
                        "kind": "discrete",
                        "text": "错",
                        "tag": "SmallByte",
                        "trigger_bit": 0,
                        "hmi_ack_tag": "HmiAck",
                        "hmi_ack_bit": 0,
                    }
                ],
                tag_ids,
            )


class TestHighFrequencyWidgetFixes(unittest.TestCase):
    def test_number_field_zero_decimal_mask_cleanup_and_hex_mode(self) -> None:
        # decimals=0 strips default .00 mask
        p_int = _compile_props(
            {"type": "number_field", "name": "nf_int", "x": 20, "y": 20, "decimals": 0}
        )
        self.assertEqual(p_int["text"], "00000")
        self.assertEqual(p_int["decimals"], 0)

        # decimals=0 with max_length=4 -> "0000"
        p_int4 = _compile_props(
            {"type": "number_field", "name": "nf_int4", "x": 20, "y": 20, "decimals": 0, "max_length": 4}
        )
        self.assertEqual(p_int4["text"], "0000")

        # decimals=0 with stale "00000.00" mask -> cleaned to "00000"
        p_stale = _compile_props(
            {
                "type": "number_field",
                "name": "nf_stale",
                "x": 20,
                "y": 20,
                "decimals": 0,
                "text": "00000.00",
            }
        )
        self.assertEqual(p_stale["text"], "00000")

        # decimals=1 -> "00000.0"
        p_dec1 = _compile_props(
            {"type": "number_field", "name": "nf_dec1", "x": 20, "y": 20, "decimals": 1}
        )
        self.assertEqual(p_dec1["text"], "00000.0")

        # decimals=2 -> "00000.00" (unchanged)
        p_dec2 = _compile_props(
            {"type": "number_field", "name": "nf_dec2", "x": 20, "y": 20, "decimals": 2}
        )
        self.assertEqual(p_dec2["text"], "00000.00")

        # Hex mode (verify zero UNKNOWN_PROPERTY warnings even with full V1R7C03SPC2 catalog)
        catalog = ProfileRegistry().resolve("V1R7C03SPC2").adapter.load_widget_catalog()
        hex_w = {
            "type": "number_field",
            "name": "nf_hex",
            "x": 20,
            "y": 20,
            "extra": {"number_format": "hex"},
        }
        res = validate_screen(
            ScreenSpec.from_dict({"screen_name": "T", "widgets": [hex_w]}),
            catalog=catalog,
        )
        self.assertTrue(res.valid, res.errors)
        self.assertFalse(any(w.code == "UNKNOWN_PROPERTY" for w in res.warnings))
        p_hex = _compile_props(hex_w)
        self.assertEqual(p_hex["showMode"], 0)
        self.assertEqual(p_hex["maxLength"], 4)
        self.assertEqual(p_hex["decimals"], 0)
        self.assertEqual(p_hex["text"], "0000")
        self.assertNotIn("number_format", p_hex)

    def test_alarm_bar_style_and_qss_sync(self) -> None:
        ab_w = {
            "type": "alarm_bar",
            "name": "ab_top",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 40,
            "bg_color": "#1E293B",
            "color": "#FEF08A",
            "font_size": 16,
            "bold": True,
            "extra": {
                "move_speed": 4,
                "move_direction": "left_to_right",
                "text_mode": "message_and_time",
                "auto_hide": True,
            },
        }
        catalog = ProfileRegistry().resolve("V1R7C03SPC2").adapter.load_widget_catalog()
        res = validate_screen(
            ScreenSpec.from_dict({"screen_name": "T", "widgets": [ab_w]}),
            catalog=catalog,
        )
        self.assertTrue(res.valid, res.errors)
        self.assertFalse(any(w.code == "UNKNOWN_PROPERTY" for w in res.warnings))

        props = _compile_props(ab_w)
        self.assertEqual(props["backgroundColor"].to_hex_rgba(), "#1E293B")
        self.assertEqual(props["foregroundColor"].to_hex_rgba(), "#FEF08A")
        self.assertFalse(props["isSystemStyle"])
        self.assertEqual(props["moveSpeed"], 4)
        self.assertEqual(props["moveDirection"], 2)
        self.assertEqual(props["textMode"], 4)
        self.assertTrue(props["autoHide"])
        self.assertIn("font", props)
        self.assertIn("i18nFonts", props)

        # QSS table sync: both append (when absent) and replace (when present)
        con = _seed_alarm_db()
        self.addCleanup(con.close)
        txt1 = "QSSWidget { border: 1px solid #ccc; }\r\n"
        txt2 = "QSSWidget {}\r\n#AlarmBarFrame {\r\n    background: #ffffff;\r\n}\r\n"
        for qid, name, txt in ((1, "style1", txt1), (2, "style2", txt2)):
            enc = txt.encode("utf-16-be")
            con.execute(
                'INSERT INTO "qss" (Name, Id, Style) VALUES (?, ?, ?)',
                (name, qid, struct.pack(">I", len(enc)) + enc),
            )
        spec = {"theme": "dark_scada", "screens": [{"widgets": [ab_w]}]}
        self.assertEqual(find_alarm_bar_theme(spec), ("#1e293b", "#fef08a"))
        updated = sync_alarm_bar_qss(con, spec)
        self.assertEqual(updated, 2)

        for (raw,) in con.execute('SELECT Style FROM "qss" ORDER BY Id').fetchall():
            n = struct.unpack(">I", raw[:4])[0]
            self.assertEqual(n, len(raw) - 4)
            decoded = raw[4:].decode("utf-16-be")
            self.assertIn("#AlarmBarFrame {", decoded)
            self.assertIn("background: #1e293b;", decoded)
            self.assertIn("color: #fef08a;", decoded)

        # Invalid blob returns None cleanly
        self.assertIsNone(patch_qss_style_blob(b"bad", "#112233", "#ffffff"))

    def test_timer_and_trend_view_shorthands(self) -> None:
        timer_w = {
            "type": "timer",
            "name": "tmr_poll",
            "x": 20,
            "y": 20,
            "extra": {"interval_ms": 500, "single_shot": True},
        }
        catalog = ProfileRegistry().resolve("V1R7C03SPC2").adapter.load_widget_catalog()
        res_t = validate_screen(
            ScreenSpec.from_dict({"screen_name": "T", "widgets": [timer_w]}),
            catalog=catalog,
        )
        self.assertTrue(res_t.valid, res_t.errors)
        self.assertFalse(any(w.code == "UNKNOWN_PROPERTY" for w in res_t.warnings))
        p_t = _compile_props(timer_w)
        self.assertEqual(p_t["interval"], 500)
        self.assertTrue(p_t["singleShot"])

        # Bad timer interval rejected
        bad_t = validate_screen(
            ScreenSpec.from_dict(
                {"screen_name": "T", "widgets": [{**timer_w, "extra": {"interval_ms": 0}}]}
            )
        )
        self.assertFalse(bad_t.valid)

        trend_w = {
            "type": "trend_view",
            "name": "tr_main",
            "x": 20,
            "y": 80,
            "width": 600,
            "height": 300,
            "decimals": 1,
            "extra": {
                "dark_mode": True,
                "x_mode": "constant",
                "x_min": 10.0,
                "x_max": 100.0,
                "point_amount": 250,
                "show_ruler": True,
                "show_table": True,
                "show_right_y_axis": True,
                "left_y_min": 0,
                "left_y_max": 120.5,
            },
        }
        res_tr = validate_screen(
            ScreenSpec.from_dict({"screen_name": "T", "widgets": [trend_w]}),
            catalog=catalog,
        )
        self.assertTrue(res_tr.valid, res_tr.errors)
        self.assertFalse(any(w.code == "UNKNOWN_PROPERTY" for w in res_tr.warnings))
        p_tr = _compile_props(trend_w)
        self.assertEqual(p_tr["xMode"], 2)
        self.assertAlmostEqual(p_tr["xMin"], 10.0)
        self.assertAlmostEqual(p_tr["xMax"], 100.0)
        self.assertEqual(p_tr["pointAmount"], 250)
        self.assertTrue(p_tr["showRuler"])
        self.assertTrue(p_tr["showTable"])
        self.assertTrue(p_tr["showRightYAxis"])
        self.assertAlmostEqual(p_tr["leftYMin"], 0.0)
        self.assertAlmostEqual(p_tr["leftYMax"], 120.5)
        self.assertEqual(p_tr["decimals"], 1)

        # Invalid x_min with non-constant x_mode rejected
        bad_tr = validate_screen(
            ScreenSpec.from_dict(
                {
                    "screen_name": "T",
                    "widgets": [
                        {
                            "type": "trend_view",
                            "name": "tr_bad",
                            "x": 20,
                            "y": 80,
                            "extra": {"x_mode": "time", "x_min": 5, "point_amount": 0},
                        }
                    ],
                }
            )
        )
        codes = {e.code for e in bad_tr.errors}
        self.assertIn("INVALID_TREND_X_MIN", codes)
        self.assertIn("PROPERTY_TYPE_MISMATCH", codes)

        # Whitebox meta keys (e.g. alarm_view.column_widths) produce zero UNKNOWN_PROPERTY warnings
        av_res = validate_screen(
            ScreenSpec.from_dict(
                {
                    "screen_name": "T",
                    "widgets": [
                        {
                            "type": "alarm_view",
                            "name": "av_1",
                            "x": 20,
                            "y": 20,
                            "width": 600,
                            "height": 240,
                            "extra": {"column_widths": [80, 160, 260]},
                        }
                    ],
                }
            ),
            catalog=catalog,
        )
        self.assertTrue(av_res.valid, av_res.errors)
        self.assertFalse(any(w.code == "UNKNOWN_PROPERTY" for w in av_res.warnings))


@unittest.skipUnless(_has_real_bridge(), "Real 32-bit ITP sqlite3.dll bridge not available")
class TestRealHmiprojV06EndToEnd(unittest.TestCase):
    def test_rebuild_persists_alarm_classes_advanced_alarms_and_alarmbar_qss(self) -> None:
        base = discover_default_base_project()
        assert base is not None
        spec = {
            "project_name": "V06Demo",
            "theme": "dark_scada",
            "canvas": {"width": 1024, "height": 768},
            "start_screen": "main",
            "connections": [{"name": "PLC1", "driver": "modbus_tcp", "ip": "192.168.1.10"}],
            "tags": [
                {"name": "TempPV", "data_type": "Float", "connection": "PLC1", "address": "4x 1"},
                {"name": "TempSP", "data_type": "Float", "connection": "PLC1", "address": "4x 3"},
                {"name": "FaultWord", "data_type": "Word", "connection": "PLC1", "address": "4x 10"},
                {"name": "HmiAckWord", "data_type": "Word", "connection": "PLC1", "address": "4x 11"},
            ],
            "alarm_classes": [
                {
                    "name": "Errors",
                    "display_name": "关键故障",
                    "acknowledgment": True,
                    "c_color": "#EF4444",
                    "cd_color": "#F97316",
                    "ca_color": "#64748B",
                    "cda_color": "#22C55E",
                    "c_text": "触发",
                    "d_text": "消除",
                    "a_text": "已签",
                }
            ],
            "alarms": [
                {
                    "kind": "analog",
                    "text": "炉温超限",
                    "tag": "TempPV",
                    "limit_tag": "TempSP",
                    "limit_mode": "high",
                    "alarm_class": "Errors",
                },
                {
                    "kind": "discrete",
                    "text": "安全门打开",
                    "tag": "FaultWord",
                    "trigger_bit": 0,
                    "hmi_ack_tag": "HmiAckWord",
                    "hmi_ack_bit": 0,
                    "plc_ack_tag": "FaultWord",
                    "plc_ack_bit": 8,
                    "alarm_class": "Errors",
                },
            ],
            "screens": [
                {
                    "screen_key": "main",
                    "screen_name": "主画面",
                    "bg_color": "#0B1220",
                    "widgets": [
                        {
                            "type": "alarm_bar",
                            "name": "ab_main",
                            "x": 0,
                            "y": 0,
                            "width": 1024,
                            "height": 40,
                            "bg_color": "#1E293B",
                            "color": "#FDE047",
                            "extra": {"move_speed": 3, "move_direction": "right_to_left"},
                        },
                        {
                            "type": "number_field",
                            "name": "nf_count",
                            "x": 40,
                            "y": 80,
                            "width": 140,
                            "height": 40,
                            "decimals": 0,
                            "max_length": 5,
                            "tag": "FaultWord",
                        },
                        {
                            "type": "timer",
                            "name": "tmr_1",
                            "x": 220,
                            "y": 80,
                            "extra": {"interval_ms": 1000, "single_shot": False},
                        },
                        {
                            "type": "trend_view",
                            "name": "tr_1",
                            "x": 40,
                            "y": 150,
                            "width": 600,
                            "height": 320,
                            "extra": {"x_mode": "points", "point_amount": 120, "show_ruler": True},
                        },
                    ],
                }
            ],
        }
        self.assertTrue(validate_project(ProjectSpec.from_dict(spec)).valid)

        codec = NativeSqliteCodec()
        with tempfile.TemporaryDirectory(prefix="itpeasy_v06_") as tmp:
            spec_path = Path(tmp) / "spec.json"
            spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
            out_dir = Path(tmp) / "out"
            result = rebuild_from_spec(
                spec_path,
                None,
                out_dir,
                base_project=base,
                codec=codec,
            )
            out_proj = Path(result.out_project)
            self.assertTrue(out_proj.is_file())
            self.assertEqual(result.warnings, ())
            self.assertEqual(result.screen_properties["backgroundBrush"]["written"], 1)

            # Inspect encrypted DB directly for qss #AlarmBarFrame sync, i18n AlarmClasses,
            # DeviceType=10 for 1024x768, and screen bg_color without explicit screen_id
            from itpeasy.qt.datastream import parse_property_stream

            with codec.open_working_db(out_proj, write=False) as con:
                meta_blob = con.execute(
                    'SELECT Data FROM "ScreenList" WHERE Id = -1'
                ).fetchone()[0]
                meta_props = {p.key: p.value for p in parse_property_stream(meta_blob)}
                self.assertEqual(meta_props["ScreenSize"], (1024, 768))
                self.assertEqual(meta_props["DeviceType"], 10)
                qss_rows = con.execute('SELECT Style FROM "qss" WHERE Style IS NOT NULL').fetchall()
                self.assertTrue(qss_rows)
                for (raw,) in qss_rows:
                    n = struct.unpack(">I", raw[:4])[0]
                    txt = raw[4 : 4 + n].decode("utf-16-be")
                    self.assertIn("background: #1e293b;", txt)
                    self.assertIn("color: #fde047;", txt)
                i18n_cnt = con.execute(
                    'SELECT COUNT(*) FROM "i18n" WHERE ClassName = "AlarmClasses" AND propName = "DisplayName"'
                ).fetchone()[0]
                self.assertEqual(i18n_cnt, 3)

            # Export engineering data back from encrypted project and validate round-trip
            eng = export_engineering_data(out_proj, codec=codec)
            self.assertEqual(eng.warnings, ())
            self.assertEqual(len(eng.alarm_classes), 3)
            err_cls = next(c for c in eng.alarm_classes if c["name"] == "Errors")
            self.assertEqual(err_cls["display_name"], "关键故障")
            self.assertEqual(err_cls["c_color"], "#ef4444")
            self.assertEqual(err_cls["a_text"], "已签")

            self.assertEqual(len(eng.alarms), 2)
            dyn = next(a for a in eng.alarms if a["kind"] == "analog")
            self.assertEqual(dyn["limit_tag"], "TempSP")
            disc = next(a for a in eng.alarms if a["kind"] == "discrete")
            self.assertEqual(disc["hmi_ack_tag"], "HmiAckWord")
            self.assertEqual(disc["hmi_ack_bit"], 0)
            self.assertEqual(disc["plc_ack_tag"], "FaultWord")
            self.assertEqual(disc["plc_ack_bit"], 8)


if __name__ == "__main__":
    unittest.main()
