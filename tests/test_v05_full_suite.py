"""Comprehensive v0.5.0 test suite: 18 PLC drivers, register validation, CSV/JSON point table,
dynamic visibility, custom image assets, post-compile UserScripts.js audit, and whitebox chart wiring.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from itpeasy.app.file_ops import import_plc_point_table
from itpeasy.backend.clipboard.compiler import compile_screen
from itpeasy.backend.clipboard.whitebox_charts import (
    decode_dyn_curve_data,
    decode_int_list,
    decode_pie_data,
    decode_tag_monitor_data,
    decode_xy_channel_data,
)
from itpeasy.backend.file.assets import HmiprojAssetError, stage_project_images
from itpeasy.backend.file.connections import (
    DRIVER_PROFILES,
    connection_data_blob,
    decode_connection_data,
    write_connections,
)
from itpeasy.backend.file.tags import write_tags
from itpeasy.dsl.models import (
    SUPPORTED_CONNECTION_DRIVERS,
    ConnectionSpec,
    ProjectSpec,
    ScreenSpec,
    TagSpec,
    normalize_connection_driver,
)
from itpeasy.dsl.plc_addresses import (
    ALL_PLC_DRIVERS,
    PlcAddressError,
    validate_and_normalize_plc_address,
)
from itpeasy.dsl.point_table import (
    PointTableError,
    merge_point_table_into_spec,
    parse_point_table,
)
from itpeasy.dsl.schema import WIDGET_SPEC_FIELDS
from itpeasy.dsl.validator import validate_project
from itpeasy.mcp_server.server import (
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    _tool_needs_desktop_bridge,
)
from itpeasy.runtime.simulator import (
    audit_compiled_user_scripts,
    compile_project_hidden,
    encode_rgb_png,
)

from tests._runtime_artifacts import build_qres


def _sample_png_bytes() -> bytes:
    return encode_rgb_png(4, 4, bytes([40, 120, 220] * 16))


def _seed_eng_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute(
        """
        CREATE TABLE Connections (
            Id INTEGER PRIMARY KEY, Name TEXT, Driver TEXT, Online INTEGER,
            Data BLOB, Comment TEXT, oldDriver TEXT, Interface TEXT,
            PLCAddress TEXT, Other INTEGER, SortId REAL, TagsTree BLOB, Enabled INTEGER
        )
        """
    )
    con.execute(
        """
        CREATE TABLE PhysicalDevices (Id INTEGER PRIMARY KEY, Name TEXT, Properties BLOB)
        """
    )
    con.execute(
        """
        CREATE TABLE Cycles (Id INTEGER PRIMARY KEY, CycleTime INTEGER, CycleUnit INTEGER,
                             Name TEXT, Comment TEXT, SortId REAL)
        """
    )
    con.execute("INSERT INTO Cycles VALUES (3, 1, 1, '1s', '', 3.0)")
    con.execute("INSERT INTO Cycles VALUES (1, 100, 0, '100ms', '', 1.0)")
    con.execute(
        """
        CREATE TABLE Tags (
            Id INTEGER PRIMARY KEY, Name TEXT, ConnectionId INTEGER, DataType INTEGER,
            Length INTEGER, ArrayCount INTEGER, Address TEXT, AcquisitionCycleId INTEGER,
            AcquisitionMode INTEGER, DataLogId INTEGER, LoggingCycleId INTEGER,
            LoggingAcquisitionMode INTEGER, UpperLimit TEXT, UpperLimitAlarm TEXT,
            LowerLimit TEXT, LowerLimitAlarm TEXT, LinearScaling INTEGER,
            UpperPLCScalingValue REAL, LowerPLCScalingValue REAL,
            UpperHMIScalingValue REAL, LowerHMIScalingValue REAL,
            StartValue TEXT, Retain INTEGER, Driver TEXT, GroupId INTEGER,
            Comment TEXT, SortId REAL, IndexTagId INTEGER,
            IsSwapHLByte INTEGER, StructId INTEGER, EnableOperationRecord INTEGER
        )
        """
    )
    return con


class TestAll18PlcDriversAndAddresses(unittest.TestCase):
    def test_exactly_18_verified_drivers_and_blobs(self) -> None:
        self.assertEqual(len(ALL_PLC_DRIVERS), 18)
        self.assertEqual(SUPPORTED_CONNECTION_DRIVERS, ALL_PLC_DRIVERS)
        self.assertEqual(set(DRIVER_PROFILES.keys()), ALL_PLC_DRIVERS)

        for driver in sorted(ALL_PLC_DRIVERS):
            is_serial = DRIVER_PROFILES[driver].interface.startswith("COM")
            spec = ConnectionSpec(
                name="PLC_Test",
                driver=driver,
                interface="COM1" if is_serial else "Ethernet",
                ip=None if is_serial else "192.168.1.50",
            )
            blob = connection_data_blob(spec)
            decoded = decode_connection_data(blob)
            self.assertGreater(len(decoded), 0)
            if not is_serial:
                self.assertEqual(decoded["IP_Address"], "192.168.1.50")

    def test_aliases_for_all_new_drivers(self) -> None:
        cases = {
            "h2u": "Inovance H2u",
            "h3u": "Inovance H3uModbusTcp",
            "h5u qlink": "Inovance H5uQlink",
            "h5u_qlink_tcp": "Inovance H5uQlinkTcp",
            "s7_200_smart": "Siemens S7-200 SMART(ETHERNET)",
            "omron_fins": "Omron FINS TCP",
            "fx3u": "Mitsubishi FX3U",
            "fx5u": "Mitsubishi FX5U-ETHERNET(Binary)",
            "fx5u_ascii": "Mitsubishi FX5U-ETHERNET(ASCII)",
            "melsec_q": r"Mitsubishi MelSec-Q\L(Binary)",
            "melsec_q_ascii": r"Mitsubishi MelSec-Q\L(ASCII)",
        }
        for alias, expected in cases.items():
            self.assertEqual(normalize_connection_driver(alias), expected)

    def test_register_address_validation_and_normalization(self) -> None:
        # Modbus rejects 40001 with hint, accepts 4x 1 / 0x 1 / 3x 1.0
        with self.assertRaises(PlcAddressError) as ctx:
            validate_and_normalize_plc_address("MODBUS TCP/IP", "Word", "40001")
        self.assertIn("4x 1", str(ctx.exception))

        mb = validate_and_normalize_plc_address("MODBUS TCP/IP", "Float", "4x10")
        self.assertEqual(mb.saved_address, "4x 10")
        self.assertFalse(mb.is_input_only)

        mb_in = validate_and_normalize_plc_address("MODBUS TCP/IP", "Bit", "1x 5")
        self.assertTrue(mb_in.is_input_only)

        # H5U octal X/Y conversion
        h5u_oct = validate_and_normalize_plc_address("Inovance H5uTcp", "Bit", "X 10", address_base=8)
        self.assertEqual(h5u_oct.saved_address, "X 8")
        self.assertTrue(h5u_oct.is_input_only)

        # Siemens S7-1200 DB syntax normalization + IsSwapHLByte
        s7_w = validate_and_normalize_plc_address("Siemens S7-1200(ETHERNET)", "Int16", "DB1.DBW20")
        self.assertEqual(s7_w.saved_address, "DBW1 20")
        self.assertEqual(s7_w.is_swap_hl_byte, -1)

        s7_b = validate_and_normalize_plc_address("Siemens S7-1200(ETHERNET)", "Bit", "DB2.DBX4.7")
        self.assertEqual(s7_b.saved_address, "DB2 4.7")
        with self.assertRaises(PlcAddressError):
            validate_and_normalize_plc_address("Siemens S7-1200(ETHERNET)", "Bit", "DB2.DBX4.8")

        # Omron FINS & Mitsubishi FX3U CV2 UInt32
        fins = validate_and_normalize_plc_address("Omron FINS TCP", "Bit", "CIO 10.15")
        self.assertEqual(fins.saved_address, "CIO 10.15")
        fx3u = validate_and_normalize_plc_address("Mitsubishi FX3U", "UInt32", "CV2 200")
        self.assertEqual(fx3u.saved_address, "CV2 200")

    def test_validator_rejects_bad_address_and_readonly_input_writes(self) -> None:
        proj = ProjectSpec.from_dict(
            {
                "connections": [
                    {"name": "PLC_MB", "driver": "modbus_tcp", "ip": "192.168.1.10"},
                    {"name": "PLC_FINS", "driver": "omron_fins", "ip": "192.168.1.11", "params": {"readCount": 246}},
                ],
                "tags": [
                    {"name": "BadAddr", "data_type": "Word", "connection": "PLC_MB", "address": "40001"},
                    {"name": "InputBit", "data_type": "Bit", "connection": "PLC_MB", "address": "1x 1"},
                    {"name": "FinsVal", "data_type": "Float", "connection": "PLC_FINS", "address": "D 100"},
                ],
                "screens": [
                    {
                        "screen_name": "Main",
                        "widgets": [
                            {
                                "type": "bit_button",
                                "name": "btn_bad_write",
                                "x": 20,
                                "y": 20,
                                "width": 100,
                                "height": 48,
                                "tag": "InputBit",
                            },
                            {
                                "type": "button",
                                "name": "btn_bad_act",
                                "x": 140,
                                "y": 20,
                                "width": 100,
                                "height": 48,
                                "text": "Write",
                                "events": [
                                    {
                                        "trigger": "press",
                                        "actions": [{"type": "set_bit", "params": {"tag": "InputBit"}}],
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        )
        res = validate_project(proj)
        codes = {e.code for e in res.errors}
        self.assertIn("INVALID_TAG_ADDRESS", codes)
        self.assertIn("READONLY_PLC_INPUT_WRITE", codes)
        # FINS readCount=246 must NOT trigger INVALID_CONNECTION_PARAM
        self.assertNotIn("INVALID_CONNECTION_PARAM", codes)

    def test_write_tags_stores_normalized_vendor_address_and_swap(self) -> None:
        con = _seed_eng_db()
        self.addCleanup(con.close)
        conn_ids = write_connections(
            con,
            [
                ConnectionSpec(name="S7", driver="s7_1200", ip="192.168.1.30"),
                ConnectionSpec(name="H5U", driver="h5u", ip="192.168.1.31"),
            ],
        )
        write_tags(
            con,
            [
                TagSpec(name="S7_Word", data_type="Int16", connection="S7", address="DB1.DBW12"),
                TagSpec(name="H5U_X", data_type="Bit", connection="H5U", address="X 10", address_base=8),
            ],
            conn_ids,
        )
        rows = {
            name: (addr, swap)
            for name, addr, swap in con.execute('SELECT Name, Address, IsSwapHLByte FROM "Tags"')
        }
        self.assertEqual(rows["S7_Word"], ("DBW1 12", -1))
        self.assertEqual(rows["H5U_X"], ("X 8", 0))


class TestPointTableImport(unittest.TestCase):
    def test_csv_chinese_headers_parse_and_merge_into_spec(self) -> None:
        csv_text = (
            "变量名,连接,驱动,IP,数据类型,地址,角色,下限,上限,备注,画面,控件\n"
            "LineSpeed,PLC1,modbus_tcp,192.168.1.10,Float,4x 10,设定值,0,300,线速度,Main,num_speed\n"
            "StartCmd,PLC1,modbus_tcp,192.168.1.10,Bit,0x 1,命令,,,启动命令,Main,btn_start\n"
            "RunState,PLC1,modbus_tcp,192.168.1.10,Bit,1x 1,反馈,,,运行反馈,Main,ind_run\n"
        )
        parsed = parse_point_table(csv_text)
        self.assertEqual(len(parsed.connections), 1)
        self.assertEqual(parsed.connections[0]["driver"], "MODBUS TCP/IP")
        self.assertEqual(len(parsed.tags), 3)
        self.assertEqual(len(parsed.bindings), 3)

        base_spec = {
            "project_name": "PT_Demo",
            "screens": [
                {
                    "screen_name": "Main",
                    "widgets": [
                        {"type": "number_field", "name": "num_speed", "x": 20, "y": 20, "width": 120, "height": 40},
                        {"type": "bit_button", "name": "btn_start", "x": 20, "y": 80, "width": 120, "height": 48},
                        {"type": "bit_indicator", "name": "ind_run", "x": 20, "y": 150, "width": 100, "height": 40},
                    ],
                }
            ],
        }
        res = import_plc_point_table(csv_text, mode="merge_spec", project_spec=base_spec)
        self.assertTrue(res["ok"], msg=res.get("validation"))
        widgets = {w["name"]: w for w in res["spec"]["screens"][0]["widgets"]}
        self.assertEqual(widgets["num_speed"]["tag"], "LineSpeed")
        self.assertEqual(widgets["btn_start"]["tag"], "StartCmd")
        self.assertEqual(widgets["ind_run"]["tag"], "RunState")

    def test_point_table_rejects_readonly_command_and_duplicate_address(self) -> None:
        bad_role = (
            "name,connection,driver,ip,type,address,role\n"
            "BadCmd,PLC1,modbus_tcp,192.168.1.10,Bit,1x 1,command\n"
        )
        with self.assertRaises(PointTableError):
            parse_point_table(bad_role)

        dup_addr = (
            "name,connection,driver,ip,type,address,role\n"
            "TagA,PLC1,h5u,192.168.1.10,Word,D100,setpoint\n"
            "TagB,PLC1,h5u,192.168.1.10,Word,D 100,setpoint\n"
        )
        with self.assertRaises(PointTableError):
            parse_point_table(dup_addr)


class TestVisibilityAndWhiteboxChartCompilation(unittest.TestCase):
    def test_visibility_compiles_for_core_and_native_widgets(self) -> None:
        self.assertIn("visibility", WIDGET_SPEC_FIELDS)
        screen = ScreenSpec.from_dict(
            {
                "screen_name": "VisTest",
                "widgets": [
                    {
                        "type": "button",
                        "name": "btn_vis",
                        "x": 20,
                        "y": 20,
                        "width": 120,
                        "height": 48,
                        "text": "Admin",
                        "visibility": {"tag_id": 7, "min": 1, "max": 2, "inverted": False},
                    },
                    {
                        "type": "simple_graphics_view",
                        "name": "img_vis",
                        "x": 20,
                        "y": 100,
                        "width": 100,
                        "height": 100,
                        "visibility": {"tag_id": 8, "min": 0, "max": 0, "inverted": True},
                        "extra": {"pixmapName": "logo.png"},
                    },
                ],
            }
        )
        compiled = compile_screen(screen)
        self.assertEqual(len(compiled.widgets), 2)

        for idx, (exp_tid, exp_status, exp_min, exp_max) in enumerate(
            [(7, True, 1, 2), (8, False, 0, 0)]
        ):
            props = compiled.widgets[idx].props
            anim_idx = next(
                i for i, p in enumerate(props) if p.key == "section" and p.value == "WidgetItemAnimation"
            )
            after_anim = {p.key: p.value for p in props[anim_idx + 1 :]}
            self.assertIs(after_anim["viEnabled"], True)
            self.assertIs(after_anim["viStatus"], exp_status)
            self.assertEqual(after_anim["viBottom"], exp_min)
            self.assertEqual(after_anim["viTop"], exp_max)
            self.assertEqual(after_anim["viTagId"], exp_tid)

    def test_whitebox_charts_compile_into_native_streams(self) -> None:
        screen = ScreenSpec.from_dict(
            {
                "screen_name": "ChartsTest",
                "widgets": [
                    {
                        "type": "pie_chart",
                        "name": "pie_1",
                        "x": 10,
                        "y": 10,
                        "width": 260,
                        "height": 220,
                        "extra": {
                            "pie_channels": [
                                {"name": "OK", "tag_id": 11, "color": "#22C55E"},
                                {"name": "NG", "tag_id": 12, "color": "#EF4444"},
                            ]
                        },
                    },
                    {
                        "type": "xy_curve",
                        "name": "xy_1",
                        "x": 290,
                        "y": 10,
                        "width": 320,
                        "height": 220,
                        "extra": {
                            "xy_channels": [
                                {
                                    "x_tag_id": 21,
                                    "y_tag_id": 22,
                                    "control_tag_id": 23,
                                    "sample_points": 30,
                                    "x_min": 0.0,
                                    "x_max": 200.0,
                                    "color": "#3B82F6",
                                }
                            ]
                        },
                    },
                    {
                        "type": "dyn_curve",
                        "name": "dyn_1",
                        "x": 10,
                        "y": 250,
                        "width": 260,
                        "height": 180,
                        "extra": {"dyn_segments": [[1, 2, 3, 4, 5]]},
                    },
                    {
                        "type": "tag_monitor_view",
                        "name": "mon_1",
                        "x": 290,
                        "y": 250,
                        "width": 320,
                        "height": 180,
                        "extra": {
                            "monitor_items": [
                                {
                                    "tag": "RunFlag",
                                    "description": "运行",
                                    "off_label": "停",
                                    "on_label": "启",
                                }
                            ]
                        },
                    },
                    {
                        "type": "alarm_view",
                        "name": "alm_1",
                        "x": 10,
                        "y": 450,
                        "width": 600,
                        "height": 200,
                        "extra": {"column_widths": [80, 140, 260, 120]},
                    },
                ],
            }
        )
        compiled = compile_screen(screen)
        blocks = {
            next(p.value for p in b.props if p.key == "objectName"): b.props
            for b in compiled.widgets
        }

        # PieChart: channelCount MUST precede pieData, and both BEFORE WidgetItemAnimation
        pie_props = blocks["pie_1"]
        cc_idx = next(i for i, p in enumerate(pie_props) if p.key == "channelCount")
        pie_idx = next(i for i, p in enumerate(pie_props) if p.key == "pieData")
        pie_anim_idx = next(
            i for i, p in enumerate(pie_props) if p.key == "section" and p.value == "WidgetItemAnimation"
        )
        self.assertEqual(pie_props[cc_idx].value, 2)
        self.assertLess(cc_idx, pie_idx)
        self.assertLess(pie_idx, pie_anim_idx)
        self.assertNotIn("pie_channels", {p.key for p in pie_props})
        decoded_pie = decode_pie_data(pie_props[pie_idx].value)
        self.assertEqual([(c["name"], c["tagId"]) for c in decoded_pie], [("OK", 11), ("NG", 12)])

        # XYCurve
        xy_map = {p.key: p.value for p in blocks["xy_1"]}
        self.assertEqual(xy_map["channelNumber"], 1)
        decoded_xy = decode_xy_channel_data(xy_map["xyChannelData"])
        self.assertEqual(decoded_xy["channels"][0]["xSourceTagId"], 21)
        self.assertEqual(decoded_xy["channels"][0]["ySourceTagId"], 22)
        self.assertEqual(decoded_xy["channels"][0]["samplePoints"], 30)

        # DynCurve
        dyn_map = {p.key: p.value for p in blocks["dyn_1"]}
        decoded_dyn = decode_dyn_curve_data(dyn_map["dynCurveData"])
        self.assertEqual(decoded_dyn["segments"], [{"fields": [1, 2, 3, 4, 5]}])

        # TagMonitorView
        mon_map = {p.key: p.value for p in blocks["mon_1"]}
        decoded_mon = decode_tag_monitor_data(mon_map["tagMonitorData"])
        self.assertEqual(decoded_mon["items"][0]["tag"], "RunFlag")
        self.assertEqual(decoded_mon["items"][0]["states"][1]["label"], "启")

        # AlarmView columnWidths
        alm_map = {p.key: p.value for p in blocks["alm_1"]}
        self.assertEqual(decode_int_list(alm_map["columnWidths"]), [80, 140, 260, 120])


class TestImageAssetsAndUserScriptsAudit(unittest.TestCase):
    def test_stage_project_images_base64_and_local_path_rewrite(self) -> None:
        png = _sample_png_bytes()
        with tempfile.TemporaryDirectory(prefix="itpeasy_v05_img_") as tmp:
            root = Path(tmp)
            src_icon = root / "src_icon.png"
            src_icon.write_bytes(png)
            out_dir = root / "out_project"
            out_dir.mkdir()

            spec = {
                "images": [
                    {"name": "logo.png", "base64": base64.b64encode(png).decode("ascii")},
                ],
                "screens": [
                    {
                        "screen_name": "Main",
                        "widgets": [
                            {
                                "type": "simple_graphics_view",
                                "name": "bg_logo",
                                "x": 10,
                                "y": 10,
                                "extra": {"pixmapName": "logo.png"},
                            },
                            {
                                "type": "button",
                                "name": "btn_icon",
                                "x": 10,
                                "y": 120,
                                "extra": {"iconName": str(src_icon)},
                            },
                        ],
                    }
                ],
            }
            warnings: list[str] = []
            staged = stage_project_images(spec, out_dir, warnings=warnings)
            self.assertEqual(staged, ["logo.png", "src_icon.png"])
            self.assertEqual(warnings, [])
            self.assertTrue((out_dir / "images" / "logo.png").is_file())
            self.assertTrue((out_dir / "images" / "src_icon.png").is_file())
            # Local path rewritten to basename for InoTouchPad
            self.assertEqual(spec["screens"][0]["widgets"][1]["extra"]["iconName"], "src_icon.png")

            # Reject path traversal and corrupt PNG magic bytes
            with self.assertRaises(HmiprojAssetError):
                stage_project_images(
                    {"images": [{"name": "../bad.png", "base64": base64.b64encode(png).decode()}]},
                    out_dir,
                )
            with self.assertRaises(HmiprojAssetError):
                stage_project_images(
                    {"images": [{"name": "corrupt.png", "base64": base64.b64encode(b"not-a-png").decode()}]},
                    out_dir,
                )

    def test_audit_compiled_user_scripts_clean_and_defective(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_v05_js_") as tmp:
            root = Path(tmp)
            us = root / "obj" / "images" / "UserScripts.js"
            us.parent.mkdir(parents=True)

            # Clean script (comment & string containing SmartTags must be ignored)
            us.write_text(
                'function ok_fn() {\n'
                '  // SmartTags("IgnoredComment") = 1;\n'
                '  var s = "SmartTags(\'IgnoredString\')";\n'
                '  if (HmiRuntime.JS_SmartTags(1) == 1) { HmiRuntime.JS_SetValue(2, 10); }\n'
                '}\n',
                encoding="utf-8",
            )
            clean = audit_compiled_user_scripts(root)
            self.assertTrue(clean.present)
            self.assertTrue(clean.ok)

            # Defective script: unrewritten SmartTags + bad LHS assignment
            us.write_text(
                'function broken_fn() {\n'
                '  HmiRuntime.JS_SmartTags(5) = 99;\n'
                '  var n = SmartTags("RecipeName").length;\n'
                '}\n',
                encoding="utf-8",
            )
            bad = audit_compiled_user_scripts(root)
            self.assertFalse(bad.ok)
            self.assertEqual(len(bad.bad_lhs), 1)
            self.assertEqual(len(bad.raw_smarttags), 1)
            self.assertEqual(bad.raw_smarttag_functions, ("broken_fn",))

    def test_compile_project_hidden_rejects_defective_user_scripts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_v05_comp_") as tmp:
            base_tmp = Path(tmp)
            root = base_tmp / "proj_dir"
            root.mkdir()
            proj = root / "demo.hmiproj"
            proj.write_bytes(b"fake")
            vendor_dir = base_tmp / "vendor_bin"
            vendor_dir.mkdir()
            fake_exe = vendor_dir / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            class _FakeDesk:
                hdesk = 1
                qualified_name = "WinSta0\\fake"
                def __enter__(self):
                    return self
                def __exit__(self, *_a):
                    return False

            class _FakeProc:
                pid = 4242
                def poll(self):
                    return None
                def terminate(self):
                    return None
                def wait(self, timeout=None):
                    return 0

            def _launcher(_exe, _args, _desk):
                # Simulate vendor compile producing runtime.bin PLUS defective UserScripts.js
                (root / "obj" / "images").mkdir(parents=True, exist_ok=True)
                (root / "obj" / "1.sr").write_bytes(b"sr")
                (root / "obj" / "runtime.db").write_bytes(b"db")
                (root / "runtime.ini").write_bytes(b"ini")
                (root / "runtime.db").write_bytes(b"db")
                (root / "runtime.bin").write_bytes(build_qres(("1.sr",)))
                (root / "obj" / "images" / "UserScripts.js").write_text(
                    'function bad_fn() { var x = SmartTags("BrokenTag"); }\n',
                    encoding="utf-8",
                )
                return _FakeProc()

            result = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=False,
                stable_seconds=0.0,
                poll_interval_s=0.05,
                desktop_factory=_FakeDesk,
                process_launcher=_launcher,
                window_enumerator=lambda _d, _p: [(100, "InoTouchPad - demo.hmiproj", True, (0, 0, 800, 600))],
                key_sender=lambda _h, _k: True,
                click_sender=lambda _h, _x, _y: True,
                sleep_fn=lambda _s: None,
                project_window_finder=lambda _project: [],
            )
            self.assertEqual(result.status, "failed")
            self.assertIsNotNone(result.script_audit)
            self.assertFalse(result.script_audit["ok"])
            self.assertIn("UserScripts.js", result.error or "")


class TestMcpPointTableToolWiring(unittest.TestCase):
    def test_mcp_exposes_and_executes_import_point_table(self) -> None:
        dispatcher = MCPDispatcher()
        self.assertIn("itp_import_point_table", LOCAL_ONLY_TOOLS)
        self.assertFalse(_tool_needs_desktop_bridge("itp_import_point_table", {}))

        list_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert list_resp is not None
        names = {t["name"] for t in list_resp["result"]["tools"]}
        self.assertIn("itp_import_point_table", names)

        call_resp = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "itp_import_point_table",
                    "arguments": {
                        "mode": "parse",
                        "source": (
                            "name,connection,driver,ip,data_type,address,role\n"
                            "TargetTemp,PLC_S7,s7_1200,192.168.1.20,Float,DB1.DBD0,setpoint\n"
                        ),
                    },
                },
            }
        )
        assert call_resp is not None
        payload = json.loads(call_resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["connections"][0]["driver"], "Siemens S7-1200(ETHERNET)")
        self.assertEqual(payload["tags"][0]["address"], "DBD1 0")

    def test_v05_live_regression_guards(self) -> None:
        from itpeasy.backend.file.serialize import widget_class_and_row_data
        from itpeasy.runtime.simulator import detect_viewport_offset_rgb

        # 1. Rounded/colored text with visibility serializes as ONE DB row (not dropped).
        rows = widget_class_and_row_data(
            [
                {
                    "type": "text",
                    "name": "dyn_banner",
                    "x": 40,
                    "y": 290,
                    "width": 320,
                    "height": 54,
                    "text": "Visible",
                    "bg_color": "#16A34A",
                    "border_radius": 8,
                    "visibility": {"tag_id": 4, "min": 1, "max": 1, "inverted": False},
                }
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "TextField")

        # 2. PieChart validator rejects signed Int16 tag and accepts UInt16.
        bad_pie = ProjectSpec.from_dict(
            {
                "tags": [{"name": "SignedVal", "data_type": "Int16"}],
                "screens": [
                    {
                        "screen_name": "Main",
                        "widgets": [
                            {
                                "type": "pie_chart",
                                "name": "pie1",
                                "x": 10,
                                "y": 10,
                                "extra": {"pie_channels": [{"name": "A", "tag": "SignedVal"}]},
                            }
                        ],
                    }
                ],
            }
        )
        val = validate_project(bad_pie)
        self.assertIn("PIECHART_TAG_TYPE_MISMATCH", {e.code for e in val.errors})

        # 3. Asymmetric bezel viewport detector finds exact (122, 118) for 800x480 in 1044x788.
        w, h, ox, oy, sw, sh = 1044, 788, 122, 118, 800, 480
        rgb = bytearray([30, 30, 30] * (w * h))
        for y in range(oy, oy + sh):
            base = (y * w + ox) * 3
            rgb[base : base + sw * 3] = bytes([240, 240, 240] * sw)
        detected = detect_viewport_offset_rgb(w, h, bytes(rgb), (sw, sh))
        self.assertEqual(detected, (ox, oy))


if __name__ == "__main__":
    unittest.main()
