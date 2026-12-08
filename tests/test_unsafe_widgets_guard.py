"""Pure unit tests for Phase 19 Track 2 unsafe widget guard across adapter, validator, rebuild, and CLI."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import itpeasy.hmiproj as hmiproj_pkg  # noqa: E402
from itpeasy.app.file_ops import rebuild_hmiproj_spec  # noqa: E402
from itpeasy.mcp_server.server import MCPDispatcher, TOOL_DEFINITIONS  # noqa: E402
from itpeasy.dsl.models import ProjectSpec, ScreenSpec  # noqa: E402
from itpeasy.dsl.validator import validate_project, validate_screen  # noqa: E402
from itpeasy.hmiproj import UnsafeWidgetError, rebuild_from_spec  # noqa: E402
from itpeasy.hmiproj.header import MAGIC, SCHEME  # noqa: E402
from itpeasy.profiles.base import ProfileManifest  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
UNSAFE_CLASSES_JSON = (
    REPO_ROOT / "src" / "itpeasy" / "profiles" / "V1R7C03SPC2" / "widgets" / "unsafe_classes.json"
)
EXPECTED_UNSAFE_CLASSES = frozenset(
    {
        "AlarmQueryView",
        "ArrayTableView",
        "DataBaseView",
        "DataView",
        "EmbedScreenView",
        "FileBrowserView",
        "GroupDataView",
        "IoMonitorView",
        "OperationRecordView",
        "RecipeView",
        "SetIotWiFiIp",
        "TagMonitorView",
        "UserView",
    }
)
EXPECTED_UNSAFE_KINDS = frozenset(
    {
        "alarm_query_view",
        "array_table_view",
        "data_view",
        "database_view",
        "embed_screen_view",
        "file_browser_view",
        "group_data_view",
        "io_monitor_view",
        "operation_record_view",
        "recipe_view",
        "set_iot_wifi_ip",
        "tag_monitor_view",
        "user_view",
    }
)


class _SqliteFakeCodec:
    """In-memory SQLite stand-in for NativeSqliteCodec (no DLL, no PowerShell)."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.executescript(
            """
            CREATE TABLE "ScreenFolder" (
                "Id" INTEGER PRIMARY KEY,
                "Name" TEXT
            );
            INSERT INTO "ScreenFolder" ("Id", "Name") VALUES
                (-1, '<Undefined>'),
                (0, 'Screen in Screens'),
                (1, 'Popup Screens'),
                (2, 'Templates'),
                (3, 'Keyboard Screens');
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
            CREATE TABLE "function" (
                "Id" INTEGER PRIMARY KEY,
                "TableId" INTEGER,
                "Sender" INTEGER,
                "Signal" TEXT,
                "Slot" TEXT,
                "Args" TEXT
            );
            """
        )

    def query(self, db_path: Path, sql: str) -> list[list[str | None]]:
        _ = db_path
        rows = self.conn.execute(sql).fetchall()
        return [
            [None if cell is None else str(cell) for cell in row]
            for row in rows
        ]

    def _execute(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict[str, object]:
        _ = db_path, read_only, continue_on_error
        for stmt in statements:
            self.conn.execute(stmt)
        return {"ok": True}

    def close(self) -> None:
        self.conn.close()


def _make_dummy_base_project(root: Path, name: str = "dummy.hmiproj") -> Path:
    proj_dir = root / "base_proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    proj_file = proj_dir / name
    proj_file.write_bytes(MAGIC + b"\x00" * 8 + SCHEME + b"\x00" * 40)
    (proj_dir / "runtime.ini").write_text("[General]\n", encoding="utf-8")
    return proj_file


class TestAdapterUnsafeClasses(unittest.TestCase):
    def setUp(self) -> None:
        res = ProfileRegistry().resolve("V1R7C03SPC2")
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        assert res.manifest is not None
        self.adapter = res.adapter
        self.manifest = res.manifest

    def test_load_unsafe_classes_matches_json_exactly(self) -> None:
        raw = json.loads(UNSAFE_CLASSES_JSON.read_text(encoding="utf-8"))
        self.assertEqual(set(raw["classes"]), EXPECTED_UNSAFE_CLASSES)

        loaded = self.adapter.load_unsafe_classes()
        self.assertEqual(set(loaded.keys()), EXPECTED_UNSAFE_CLASSES)
        for cls_name, info in loaded.items():
            self.assertEqual(info["class_name"], cls_name)
            self.assertEqual(info["status"], "context_dependent_crash")
            self.assertTrue(info["context_dependent"])
            self.assertTrue(info["reason"])
            self.assertTrue(info["note"])
            self.assertEqual(info["source"], raw["source"])
            self.assertEqual(info["date"], raw["date"])
            self.assertIsInstance(info["evidence"], dict)
            self.assertTrue(info["evidence"], cls_name)

        # Returned mapping must be isolated from the internal cache.
        loaded["AlarmQueryView"]["reason"] = "mutated"
        self.assertNotEqual(self.adapter.load_unsafe_classes()["AlarmQueryView"]["reason"], "mutated")

    def test_load_unsafe_classes_returns_empty_when_file_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            synthetic_manifest = ProfileManifest(
                version_id="SYNTHETIC",
                family_patterns=["SYNTHETIC"],
                status="experimental",
                qt_major=4,
                clipboard_formats=dict(self.manifest.clipboard_formats),
                xml_meta=dict(self.manifest.xml_meta),
                framing=dict(self.manifest.framing),
                window_hints=dict(self.manifest.window_hints),
                supported_widgets=list(self.manifest.supported_widgets),
                profile_dir=Path(tmp),
            )
            adapter = V1R7C03SPC2Adapter(synthetic_manifest)
            self.assertEqual(adapter.load_unsafe_classes(), {})

    def test_load_widget_catalog_annotates_only_unsafe_classes(self) -> None:
        catalog = self.adapter.load_widget_catalog()
        self.assertEqual(len(catalog), 59)

        marked_kinds = {k for k, meta in catalog.items() if meta.get("unsafe_context")}
        self.assertEqual(marked_kinds, EXPECTED_UNSAFE_KINDS)
        for kind in EXPECTED_UNSAFE_KINDS:
            meta = catalog[kind]
            self.assertIs(meta["unsafe_context"], True)
            self.assertEqual(meta["unsafe_info"]["class_name"], meta["class_name"])
            self.assertIn(meta["class_name"], EXPECTED_UNSAFE_CLASSES)

        safe_kinds = set(catalog.keys()) - EXPECTED_UNSAFE_KINDS
        self.assertEqual(len(safe_kinds), 46)
        for kind in safe_kinds:
            self.assertNotIn("unsafe_context", catalog[kind], kind)
            self.assertNotIn("unsafe_info", catalog[kind], kind)
        for spot in ("button", "text", "gauge", "alarm_view", "alarm_bar"):
            self.assertIn(spot, safe_kinds)
            self.assertNotIn("unsafe_context", catalog[spot])


class TestValidatorUnsafeWidgetGuard(unittest.TestCase):
    def setUp(self) -> None:
        res = ProfileRegistry().resolve("V1R7C03SPC2")
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        assert res.manifest is not None
        self.adapter = res.adapter
        self.manifest = res.manifest
        self.catalog = self.adapter.load_widget_catalog()

    def test_all_13_unsafe_kinds_warn_and_remain_valid(self) -> None:
        for kind in sorted(EXPECTED_UNSAFE_KINDS):
            with self.subTest(kind=kind):
                cls_name = self.catalog[kind]["class_name"]
                spec = ScreenSpec.from_dict(
                    {
                        "screen_name": f"S_{kind}",
                        "widgets": [
                            {
                                "type": kind,
                                "name": f"W_{kind}",
                                "x": 20,
                                "y": 20,
                                "width": 200,
                                "height": 120,
                            }
                        ],
                    }
                )
                result = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
                self.assertTrue(result.valid, result.errors)
                self.assertEqual(result.errors, [])
                self.assertEqual(len(result.warnings), 1)
                warn = result.warnings[0]
                self.assertEqual(warn.severity, "warning")
                self.assertEqual(warn.code, "CONTEXT_DEPENDENT_CRASH_WIDGET")
                self.assertEqual(warn.widget, f"W_{kind}")
                self.assertIn(cls_name, warn.message)
                self.assertIn(kind, warn.message)

    def test_safe_widgets_produce_zero_warnings(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "screen_name": "SafeOnly",
                "widgets": [
                    {"type": "button", "name": "OkBtn", "x": 20, "y": 20, "width": 120, "height": 44, "text": "OK"},
                    {"type": "text", "name": "TitleTxt", "x": 20, "y": 80, "width": 160, "height": 36, "text": "Hi"},
                    {"type": "gauge", "name": "MainGauge", "x": 20, "y": 140, "width": 160, "height": 160},
                    {"type": "alarm_view", "name": "AlarmList", "x": 220, "y": 20, "width": 300, "height": 200},
                    {"type": "alarm_bar", "name": "AlarmTicker", "x": 220, "y": 240, "width": 300, "height": 40},
                ],
            }
        )
        result = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(result.valid, result.errors)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.warnings, [])

    def test_minimal_custom_catalog_fallback_and_explicit_overrides(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "recipe_view", "name": "Rec1", "x": 10, "y": 10, "width": 200, "height": 120}
                ]
            }
        )
        minimal_catalog = {"recipe_view": {"class_name": "RecipeView"}}
        for manifest_arg in (self.manifest, None):
            res = validate_screen(spec, manifest=manifest_arg, catalog=minimal_catalog)
            self.assertTrue(res.valid)
            self.assertEqual([w.code for w in res.warnings], ["CONTEXT_DEPENDENT_CRASH_WIDGET"])
            self.assertIn("RecipeView", res.warnings[0].message)

        opt_out_catalog = {"recipe_view": {"class_name": "RecipeView", "unsafe_context": False}}
        opt_out_res = validate_screen(spec, manifest=self.manifest, catalog=opt_out_catalog)
        self.assertTrue(opt_out_res.valid)
        self.assertEqual(opt_out_res.warnings, [])

        opt_in_spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "custom_boom", "name": "Boom1", "x": 10, "y": 10, "width": 100, "height": 50}
                ]
            }
        )
        opt_in_catalog = {
            "custom_boom": {
                "class_name": "CustomBoom",
                "unsafe_context": True,
                "unsafe_info": {"reason": "synthetic crash"},
            }
        }
        opt_in_res = validate_screen(opt_in_spec, manifest=self.manifest, catalog=opt_in_catalog)
        self.assertTrue(opt_in_res.valid)
        self.assertEqual(len(opt_in_res.warnings), 1)
        self.assertEqual(opt_in_res.warnings[0].code, "CONTEXT_DEPENDENT_CRASH_WIDGET")
        self.assertIn("CustomBoom", opt_in_res.warnings[0].message)
        self.assertIn("synthetic crash", opt_in_res.warnings[0].message)

    def test_validate_project_surfaces_unsafe_warnings_across_screen_kinds(self) -> None:
        project = ProjectSpec.from_dict(
            {
                "start_screen": "main",
                "templates": [
                    {
                        "screen_key": "tpl_chrome",
                        "screen_kind": "template",
                        "widgets": [
                            {"type": "user_view", "name": "TplUsers", "x": 10, "y": 10, "width": 200, "height": 100}
                        ],
                    }
                ],
                "popups": [
                    {
                        "screen_key": "pop_diag",
                        "screen_kind": "popup",
                        "widgets": [
                            {"type": "io_monitor_view", "name": "PopIo", "x": 10, "y": 10, "width": 200, "height": 100}
                        ],
                    }
                ],
                "screens": [
                    {
                        "screen_key": "main",
                        "templates": ["tpl_chrome"],
                        "widgets": [
                            {"type": "button", "name": "SafeBtn", "x": 10, "y": 10, "width": 120, "height": 44, "text": "Go"},
                            {"type": "recipe_view", "name": "MainRecipe", "x": 160, "y": 10, "width": 240, "height": 160},
                        ],
                    }
                ],
            }
        )
        res = validate_project(project, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(res.valid, res.errors)
        self.assertEqual(res.errors, [])
        self.assertEqual(len(res.warnings), 3)
        self.assertTrue(all(w.code == "CONTEXT_DEPENDENT_CRASH_WIDGET" for w in res.warnings))
        self.assertEqual(
            {w.widget for w in res.warnings},
            {"tpl_chrome.TplUsers", "pop_diag.PopIo", "main.MainRecipe"},
        )


class TestRebuildUnsafeWidgetGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.base_proj = _make_dummy_base_project(self.work)

    def _new_fake_codec(self) -> _SqliteFakeCodec:
        codec = _SqliteFakeCodec()
        self.addCleanup(codec.close)
        return codec

    def _write_spec(self, payload: dict[str, object], name: str = "spec.json") -> Path:
        path = self.work / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def test_unsafe_widget_error_exported_from_hmiproj(self) -> None:
        self.assertIn("UnsafeWidgetError", hmiproj_pkg.__all__)
        self.assertTrue(issubclass(UnsafeWidgetError, ValueError))

    def test_reject_unsafe_widgets_raises_before_creating_out_dir(self) -> None:
        spec_path = self._write_spec(
            {
                "screens": [
                    {
                        "screen_id": 1,
                        "screen_name": "主画面",
                        "screen_kind": "normal",
                        "widgets": [
                            {"type": "recipe_view", "name": "RecA", "x": 10, "y": 10, "width": 200, "height": 120},
                            {"type": "alarm_query_view", "name": "AlmQ", "x": 230, "y": 10, "width": 200, "height": 120},
                        ],
                    }
                ],
                "templates": [],
                "popups": [],
            }
        )
        out_missing = self.work / "should_not_exist"
        with self.assertRaises(UnsafeWidgetError) as ctx:
            rebuild_from_spec(
                spec_path,
                None,
                out_missing,
                base_project=self.base_proj,
                codec=self._new_fake_codec(),
                allow_unsafe_widgets=False,
            )
        msg = str(ctx.exception)
        self.assertIn("RecipeView", msg)
        self.assertIn("AlarmQueryView", msg)
        self.assertEqual(len(ctx.exception.findings), 2)
        self.assertFalse(out_missing.exists())

        out_empty = self.work / "precreated_empty"
        out_empty.mkdir()
        with self.assertRaises(UnsafeWidgetError):
            rebuild_from_spec(
                spec_path,
                None,
                out_empty,
                base_project=self.base_proj,
                codec=self._new_fake_codec(),
                allow_unsafe_widgets=False,
            )
        self.assertEqual(list(out_empty.iterdir()), [])

    def test_reject_unsafe_widgets_in_copy_mode_before_touching_out_dir(self) -> None:
        spec_path = self._write_spec(
            {
                "screens": [
                    {
                        "screen_id": 1,
                        "screen_name": "CopyScreen",
                        "screen_kind": "normal",
                        "widgets": [
                            {"type": "user_view", "name": "Users1", "x": 10, "y": 10, "width": 200, "height": 120}
                        ],
                    }
                ],
                "templates": [],
                "popups": [],
            },
            name="copy_spec.json",
        )
        Path(str(spec_path) + ".provenance.json").write_text(
            json.dumps({"version": 1, "screens": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        out_dir = self.work / "copy_out_should_not_exist"
        with self.assertRaises(UnsafeWidgetError) as ctx:
            rebuild_from_spec(
                spec_path,
                self.base_proj,
                out_dir,
                codec=self._new_fake_codec(),
                allow_unsafe_widgets=False,
            )
        self.assertIn("UserView", str(ctx.exception))
        self.assertFalse(out_dir.exists())

    def test_default_allows_unsafe_widgets_and_populates_warnings(self) -> None:
        spec_path = self._write_spec(
            {
                "screens": [
                    {
                        "screen_id": 1,
                        "screen_name": "混合画面",
                        "screen_kind": "normal",
                        "widgets": [
                            {"type": "button", "name": "SafeBtn", "x": 10, "y": 10, "width": 120, "height": 44, "text": "OK"},
                            {"type": "recipe_view", "name": "RecView", "x": 150, "y": 10, "width": 220, "height": 140},
                        ],
                    }
                ],
                "templates": [],
                "popups": [],
            }
        )
        out_dir = self.work / "allowed_out"
        result = rebuild_from_spec(
            spec_path,
            None,
            out_dir,
            base_project=self.base_proj,
            codec=self._new_fake_codec(),
        )
        self.assertEqual(result.screens_created, 1)
        self.assertEqual(result.widgets_created, 2)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(len(result.warnings), 1)
        warn = result.warnings[0]
        self.assertIn("混合画面", warn)
        self.assertIn("widget[1]", warn)
        self.assertIn("RecView", warn)
        self.assertIn("recipe_view", warn)
        self.assertIn("RecipeView", warn)
        self.assertEqual(result.to_dict()["warnings"], list(result.warnings))

    def test_safe_only_spec_passes_with_allow_unsafe_widgets_false(self) -> None:
        spec_path = self._write_spec(
            {
                "screens": [
                    {
                        "screen_id": 1,
                        "screen_name": "SafeScreen",
                        "screen_kind": "normal",
                        "widgets": [
                            {"type": "button", "name": "Btn1", "x": 10, "y": 10, "width": 120, "height": 44, "text": "OK"}
                        ],
                    }
                ],
                "templates": [],
                "popups": [],
            }
        )
        out_dir = self.work / "safe_out"
        result = rebuild_from_spec(
            spec_path,
            None,
            out_dir,
            base_project=self.base_proj,
            codec=self._new_fake_codec(),
            allow_unsafe_widgets=False,
        )
        self.assertEqual(result.screens_created, 1)
        self.assertEqual(result.widgets_created, 1)
        self.assertEqual(result.warnings, ())


class TestCliRebuildSpecUnsafeGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.base_proj = _make_dummy_base_project(self.work)
        self.spec_path = self.work / "cli_spec.json"
        self.spec_path.write_text(
            json.dumps(
                {
                    "screens": [
                        {
                            "screen_id": 1,
                            "screen_name": "CliScreen",
                            "screen_kind": "normal",
                            "widgets": [
                                {"type": "recipe_view", "name": "CliRec", "x": 10, "y": 10, "width": 200, "height": 120}
                            ],
                        }
                    ],
                    "templates": [],
                    "popups": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def test_mcp_schema_defaults_allow_unsafe_widgets_false(self) -> None:
        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "itp_hmiproj_rebuild")
        prop = tool["inputSchema"]["properties"]["allow_unsafe_widgets"]
        self.assertEqual(prop["type"], "boolean")
        self.assertFalse(prop["default"])

    def test_mcp_rebuild_rejects_unsafe_widgets_by_default(self) -> None:
        out_dir = self.work / "mcp_rejected"
        mcp = MCPDispatcher()
        resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "itp_hmiproj_rebuild",
                    "arguments": {
                        "spec": str(self.spec_path),
                        "out_dir": str(out_dir),
                        "base_project": str(self.base_proj),
                    },
                },
            }
        )
        assert resp is not None
        self.assertTrue(resp["result"]["isError"])
        err_text = resp["result"]["content"][0]["text"]
        self.assertIn("RecipeView", err_text)
        self.assertFalse(out_dir.exists())

    def test_app_rebuild_allow_unsafe_widgets_opt_in_emits_warning(self) -> None:
        out_dir = self.work / "mcp_allowed"
        codec = _SqliteFakeCodec()
        self.addCleanup(codec.close)
        with mock.patch("itpeasy.hmiproj.rebuild.NativeSqliteCodec", return_value=codec):
            payload = rebuild_hmiproj_spec(
                self.spec_path,
                out_dir,
                source_project=None,
                base_project=self.base_proj,
                allow_unsafe_widgets=True,
            )
        self.assertTrue(payload["success"])
        self.assertEqual(len(payload["warnings"]), 1)
        self.assertIn("RecipeView", payload["warnings"][0])


if __name__ == "__main__":
    unittest.main()
