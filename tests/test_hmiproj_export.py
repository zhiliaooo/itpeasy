"""Tests for Phase 14 .hmiproj -> DSL export (ScreenSpec/ProjectSpec)."""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.models import (  # noqa: E402
    RANDOM_ACTION_TYPE,
    RUN_SCRIPT_ACTION_TYPE,
    SEMANTIC_ACTION_TYPES,
    ProjectSpec,
    ScreenSpec,
    WidgetSpec,
)
from itpeasy.dsl.validator import validate_project  # noqa: E402
from itpeasy.hmiproj import (  # noqa: E402
    HmiprojProject,
    NativeSqliteCodec,
    ScreenKind,
    ScreenRecord,
)
from itpeasy.hmiproj.export import (  # noqa: E402
    CANONICAL_CLASS_KIND,
    HmiprojExportError,
    HmiprojExporter,
    NATIVE_ACTION_TYPE,
    SLOT_TO_ACTION,
    SIGNAL_TO_TRIGGER,
    SYSTEM_SCREEN_ID_START,
    _json_value,
    build_class_kind_map,
    extract_widget_geometry,
    map_function_row,
    parse_screen_ref_args,
)
from itpeasy.hmiproj.serialize import BUILTIN_NAV_PARAM  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    QColorValue,
    QFontValue,
    QVariantValue,
    WidgetProperty,
    encode_property_stream,
)

VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
DEMO_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_DEMO",
        "D:/Application/InoTouchPad/examples/demo/demo.hmiproj",
    )
)
V7_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_V7",
        "D:/workspace/hmieasy/_acceptance_20261129_v7/itpeasy_test1/itpeasy_test1.hmiproj",
    )
)
V5_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_V5",
        "D:/workspace/hmieasy/_acceptance_20261129_v5/itpeasy_test1/itpeasy_test1.hmiproj",
    )
)

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32"
    and VENDOR_DLL.is_file()
    and DEMO_PROJECT.is_file()
    and V7_PROJECT.is_file()
    and has_sqlite_key()
)
V5_READY = sys.platform == "win32" and VENDOR_DLL.is_file() and V5_PROJECT.is_file() and has_sqlite_key()

GEOMETRY_QTYPES = {"geometry": 20, "rect": 20, "pos": 26, "line": 24}


def _mini_catalog() -> dict[str, dict[str, str]]:
    """Handwritten catalog stub: enough classes to exercise the reverse map."""
    return {
        "button": {"class_name": "Button"},
        "card": {"class_name": "RectItem"},
        "rect": {"class_name": "RectItem"},
        "text": {"class_name": "TextField"},
        "bit_button": {"class_name": "BitButton"},
        "graphics_view": {"class_name": "GraphicsView"},
        "alarm_view": {"class_name": "AlarmView"},
    }


def _exporter() -> HmiprojExporter:
    return HmiprojExporter(codec=None, catalog=_mini_catalog())


def _geometry_props(**values: object) -> list[WidgetProperty]:
    return [
        WidgetProperty(key, GEOMETRY_QTYPES[key], 0, value)
        for key, value in values.items()
    ]


def _screen_record(
    screen_list_id: int, kind: str, visible: bool = True, name: str = "s"
) -> ScreenRecord:
    return ScreenRecord(
        screen_list_id=screen_list_id,
        name=name,
        class_name=None,
        has_screen_row=False,
        data_length=0,
        widget_count=0,
        folder_id=-1,
        kind=kind,
        visible=visible,
    )


class _FakeScreenProject:
    """The readers ``_export_screen_obj`` needs, faked from in-memory rows."""

    def __init__(
        self,
        properties: list[WidgetProperty],
        widgets: list[tuple[int, str | None, list[WidgetProperty]]] | None = None,
        row_names: dict[int, str] | None = None,
    ) -> None:
        self.properties = properties
        self.widgets = list(widgets or [])
        self.row_names = dict(row_names or {})

    def screen_properties(self, screen_list_id: int) -> list[WidgetProperty]:
        return list(self.properties)

    def widget_properties(self, screen_list_id: int) -> list:
        return list(self.widgets)

    def screen_row_name(self, screen_row_id: int) -> str:
        return self.row_names.get(screen_row_id, "")


class TestScreenLevelPropertyExport(unittest.TestCase):
    """``showTemplate`` / popup ``title`` carriers and dropped accounting."""

    def _export(
        self, record: ScreenRecord, props: list[WidgetProperty]
    ) -> tuple[ScreenSpec, Counter[str], list]:
        exporter = _exporter()
        dropped: Counter[str] = Counter()
        issues: list = []
        screen = exporter._export_screen_obj(
            _FakeScreenProject(props),
            record,
            project_meta={},
            names_by_id={},
            skipped_widgets=[],
            unmapped_events=[],
            dropped_props=dropped,
            issues=issues,
            widgets_by_row={},
        )
        return screen, dropped, issues

    def test_show_template_false_is_carried(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [WidgetProperty("showTemplate", 1, 0, False)],
        )
        self.assertIs(screen.show_template, False)
        self.assertIs(screen.to_dict()["show_template"], False)
        self.assertNotIn("showTemplate", dropped)
        self.assertEqual(issues, [])

    def test_show_template_true_and_missing_stay_none(self) -> None:
        for props in (
            [WidgetProperty("showTemplate", 1, 0, True)],
            [],
        ):
            screen, dropped, issues = self._export(
                _screen_record(1, "normal"), props
            )
            self.assertIsNone(screen.show_template)
            self.assertNotIn("showTemplate", dropped)
            self.assertEqual(issues, [])

    def test_show_template_non_bool_is_dropped_with_issue(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [WidgetProperty("showTemplate", 10, 0, "false")],
        )
        self.assertIsNone(screen.show_template)
        self.assertEqual(dropped["showTemplate"], 1)
        self.assertEqual(
            [issue.code for issue in issues], ["UNSUPPORTED_SHOW_TEMPLATE_VALUE"]
        )
        self.assertEqual(issues[0].screen_list_id, 1)

    def test_popup_title_different_from_name_is_carried(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="验收_弹出"),
            [WidgetProperty("title", 10, 0, "系统报警")],
        )
        self.assertEqual(screen.title, "系统报警")
        self.assertEqual(screen.to_dict()["title"], "系统报警")
        self.assertNotIn("title", dropped)
        self.assertEqual(issues, [])

    def test_popup_title_same_as_name_is_consumed(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"),
            [WidgetProperty("title", 10, 0, "弹窗_1")],
        )
        self.assertIsNone(screen.title)
        self.assertNotIn("title", dropped)
        self.assertEqual(issues, [])

    def test_popup_title_missing_is_none(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"), []
        )
        self.assertIsNone(screen.title)
        self.assertNotIn("title", dropped)
        self.assertEqual(issues, [])

    def test_non_popup_title_still_dropped(self) -> None:
        for kind in ("normal", "template"):
            screen, dropped, issues = self._export(
                _screen_record(1, kind),
                [WidgetProperty("title", 10, 0, "任意标题")],
            )
            self.assertIsNone(screen.title)
            self.assertEqual(dropped["title"], 1, msg=kind)
            self.assertEqual(issues, [], msg=kind)

    def test_popup_non_string_title_is_dropped_with_issue(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"),
            [WidgetProperty("title", 2, 0, 123)],
        )
        self.assertIsNone(screen.title)
        self.assertEqual(dropped["title"], 1)
        self.assertEqual(
            [issue.code for issue in issues], ["UNSUPPORTED_POPUP_TITLE_VALUE"]
        )

    def test_consumed_props_do_not_touch_other_screen_properties(self) -> None:
        props = [
            WidgetProperty("showTemplate", 1, 0, False),
            WidgetProperty("title", 10, 0, "自定义标题"),
            WidgetProperty("isTitleEnabled", 1, 0, False),
            WidgetProperty("isModal", 1, 0, False),
        ]
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"), props
        )
        self.assertIs(screen.show_template, False)
        self.assertEqual(screen.title, "自定义标题")
        self.assertIs(screen.title_enabled, False)
        self.assertIs(screen.is_modal, False)
        self.assertEqual(dict(dropped), {})
        self.assertEqual(issues, [])

    def test_z_bounds_are_carried_as_floats(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [
                WidgetProperty("zMaxValue", 6, 0, 19.0),
                WidgetProperty("zMinValue", 6, 0, 0.0),
            ],
        )
        self.assertEqual(screen.z_max_value, 19.0)
        self.assertEqual(screen.z_min_value, 0.0)
        self.assertEqual(
            screen.to_dict()["z_max_value"], 19.0, "JSON carrier must be float"
        )
        self.assertNotIn("zMaxValue", dropped)
        self.assertNotIn("zMinValue", dropped)
        self.assertEqual(issues, [])

    def test_non_numeric_z_bound_is_dropped_with_issue(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [WidgetProperty("zMaxValue", 10, 0, "19")],
        )
        self.assertIsNone(screen.z_max_value)
        self.assertEqual(dropped["zMaxValue"], 1)
        self.assertEqual(
            [issue.code for issue in issues], ["UNSUPPORTED_SCREEN_Z_BOUND_VALUE"]
        )
        self.assertIn("zMaxValue", issues[0].message)

    def test_popup_is_modal_carried_and_non_popup_dropped(self) -> None:
        popup, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"),
            [WidgetProperty("isModal", 1, 0, True)],
        )
        self.assertIs(popup.is_modal, True)
        self.assertNotIn("isModal", dropped)
        self.assertEqual(issues, [])

        normal, dropped, issues = self._export(
            _screen_record(1, "normal"), [WidgetProperty("isModal", 1, 0, True)]
        )
        self.assertIsNone(normal.is_modal)
        self.assertEqual(dropped["isModal"], 1)
        self.assertEqual(issues, [])

    def test_popup_non_bool_is_modal_dropped_with_issue(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(4, "popup", name="弹窗_1"),
            [WidgetProperty("isModal", 2, 0, 1)],
        )
        self.assertIsNone(screen.is_modal)
        self.assertEqual(dropped["isModal"], 1)
        self.assertEqual(
            [issue.code for issue in issues], ["UNSUPPORTED_IS_MODAL_VALUE"]
        )

    def test_screen_animation_and_i18n_fonts_are_carried(self) -> None:
        fonts = bytes.fromhex("00000000")
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [
                WidgetProperty("ScreenAnimation", 2, 0, 6),
                WidgetProperty("i18nFonts", 12, 0, fonts),
            ],
        )
        self.assertEqual(screen.screen_animation, 6)
        self.assertEqual(screen.i18n_fonts_hex, fonts.hex())
        self.assertNotIn("ScreenAnimation", dropped)
        self.assertNotIn("i18nFonts", dropped)
        self.assertEqual(issues, [])

    def test_invalid_screen_animation_and_i18n_fonts_are_dropped(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"),
            [
                WidgetProperty("ScreenAnimation", 10, 0, "six"),
                WidgetProperty("i18nFonts", 10, 0, "not-bytes"),
            ],
        )
        self.assertIsNone(screen.screen_animation)
        self.assertIsNone(screen.i18n_fonts_hex)
        self.assertEqual(dropped["ScreenAnimation"], 1)
        self.assertEqual(dropped["i18nFonts"], 1)
        self.assertEqual(
            [issue.code for issue in issues],
            [
                "UNSUPPORTED_SCREEN_ANIMATION_VALUE",
                "UNSUPPORTED_I18N_FONTS_VALUE",
            ],
        )

    def test_absent_new_screen_props_stay_none(self) -> None:
        screen, dropped, issues = self._export(
            _screen_record(1, "normal"), []
        )
        self.assertIsNone(screen.z_max_value)
        self.assertIsNone(screen.z_min_value)
        self.assertIsNone(screen.is_modal)
        self.assertIsNone(screen.screen_animation)
        self.assertIsNone(screen.i18n_fonts_hex)
        self.assertEqual(dict(dropped), {})
        self.assertEqual(issues, [])


class TestWidgetNameExport(unittest.TestCase):
    """Exported widget names must match the database ``Screen.Name``."""

    @staticmethod
    def _props(
        object_name: str | None = None, text: str | None = None
    ) -> list[WidgetProperty]:
        props = [
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, 10.0, 10.0)),
            WidgetProperty("pos", 26, 0, (0.0, 0.0)),
        ]
        if object_name is not None:
            props.insert(0, WidgetProperty("objectName", 10, 0, object_name))
        if text is not None:
            props.append(WidgetProperty("text", 10, 0, text))
        return props

    def _export(
        self,
        rows: list[tuple[int, str | None, list[WidgetProperty]]],
        row_names: dict[int, str],
        provenance_entry: dict | None = None,
    ) -> ScreenSpec:
        exporter = _exporter()
        return exporter._export_screen_obj(
            _FakeScreenProject([], widgets=rows, row_names=row_names),
            _screen_record(1, "normal"),
            project_meta={},
            names_by_id={},
            skipped_widgets=[],
            unmapped_events=[],
            dropped_props=Counter(),
            issues=[],
            widgets_by_row={},
            provenance_entry=provenance_entry,
        )

    def test_screen_name_wins_over_object_name(self) -> None:
        # Real case: objectName is a compiler artefact, Screen.Name is what
        # patch's bind_control_tag/set_control_text look up.
        screen = self._export(
            [(100, "Button", self._props("btn_object", "保存"))],
            {100: "输入_11"},
        )
        self.assertEqual([widget.name for widget in screen.widgets], ["输入_11"])

    def test_missing_object_name_uses_screen_name(self) -> None:
        screen = self._export(
            [(101, "TextField", self._props(None, "温度"))],
            {101: "显示_3"},
        )
        self.assertEqual([widget.name for widget in screen.widgets], ["显示_3"])

    def test_object_name_and_row_id_are_fallbacks(self) -> None:
        screen = self._export(
            [
                (102, "Button", self._props("btn_object", "甲")),
                (103, "Button", self._props(None, "乙")),
            ],
            {},
        )
        self.assertEqual(
            [widget.name for widget in screen.widgets], ["btn_object", "row_103"]
        )

    def test_duplicate_screen_names_are_deduplicated_in_row_order(self) -> None:
        screen = self._export(
            [
                (10, "Button", self._props(None, "一")),
                (11, "Button", self._props(None, "二")),
                (12, "Button", self._props(None, "三")),
                (13, "Button", self._props(None, "四")),
            ],
            {10: "输入_11", 11: "输入_11", 12: "输入_11", 13: "输入_11"},
        )
        # Dedup only renames; widget order and payload stay row-ordered.
        self.assertEqual(
            [widget.name for widget in screen.widgets],
            ["输入_11", "输入_11_2", "输入_11_3", "输入_11_4"],
        )
        self.assertEqual(
            [widget.text for widget in screen.widgets], ["一", "二", "三", "四"]
        )

    def test_dedup_skips_taken_suffix_without_reordering(self) -> None:
        screen = self._export(
            [
                (20, "Button", self._props(None, "一")),
                (21, "Button", self._props(None, "二")),
                (22, "Button", self._props(None, "三")),
            ],
            {20: "A", 21: "A_2", 22: "A"},
        )
        self.assertEqual(
            [widget.name for widget in screen.widgets], ["A", "A_2", "A_3"]
        )
        self.assertEqual(
            [widget.text for widget in screen.widgets], ["一", "二", "三"]
        )

    def test_provenance_keeps_source_rows_and_exported_names(self) -> None:
        provenance: dict = {"groups": [], "widgets": []}
        self._export(
            [
                (30, "Button", self._props(None, "一")),
                (31, "Button", self._props(None, "二")),
            ],
            {30: "输入_11", 31: "输入_11"},
            provenance_entry=provenance,
        )
        self.assertEqual(
            [entry["source_screen_row_id"] for entry in provenance["widgets"]],
            [30, 31],
        )
        self.assertEqual(
            [entry["widget_name"] for entry in provenance["widgets"]],
            ["输入_11", "输入_11_2"],
        )


class TestWidgetTagNameBackfill(unittest.TestCase):
    """Exported widgets must carry the ``Tags.Name`` for their native ``tagId``.

    The DSL binds variables by name (``WidgetSpec.tag``); the native database
    only stores the numeric ``Tags.Id``.  Projection therefore has to join the
    two so a downstream rebuild/agent can reference ``tag``/``tag_id`` without
    guessing.  These tests drive a real stdlib SQLite database through the
    plain-codec double, so they run without the vendor 32-bit DLL.
    """

    _SCHEMA = (
        'CREATE TABLE "ScreenFolder" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);'
        'CREATE TABLE "ScreenList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
        '"Data" BLOB, "FolderId" INTEGER, "Password" BLOB);'
        'CREATE TABLE "Screen" ("Id" INTEGER PRIMARY KEY, "ScreenId" INTEGER, '
        '"Name" TEXT, "ClassName" TEXT, "Data" BLOB);'
        'CREATE TABLE "function" ("Id" INTEGER PRIMARY KEY, "TableId" INTEGER, '
        '"Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT);'
        'CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
        '"ConnectionId" INTEGER, "DataType" INTEGER, "Address" TEXT);'
    )

    class _PlainSqliteCodec:
        """Minimal read-only codec double: runs the generated SQL as-is."""

        def query(self, path: Path, sql: str) -> list[list[str | None]]:
            connection = sqlite3.connect(str(path))
            try:
                rows = connection.execute(sql).fetchall()
            finally:
                connection.close()
            return [
                [None if value is None else str(value) for value in row]
                for row in rows
            ]

    @staticmethod
    def _widget_blob(tag_id: int) -> bytes:
        return encode_property_stream(
            [
                WidgetProperty("geometry", 20, 0, (0.0, 0.0, 100.0, 30.0)),
                WidgetProperty("pos", 26, 0, (0.0, 0.0)),
                WidgetProperty("tagId", 2, 0, tag_id),
            ],
            qt_major=4,
        )

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "tag_binding.hmiproj"
        connection = sqlite3.connect(self.db)
        try:
            connection.executescript(self._SCHEMA)
            connection.executemany(
                'INSERT INTO "ScreenFolder" ("Id", "Name") VALUES (?, ?)',
                [(-1, "<Undefined>"), (1, "Popup Screens")],
            )
            connection.executemany(
                'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
                "VALUES (?, ?, NULL, ?, NULL)",
                [(-1, "meta", -1), (1, "画面_1", -1)],
            )
            connection.executemany(
                'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
                "VALUES (?, ?, ?, ?, ?)",
                [
                    # Bound to an existing tag, bound to a missing tag, unbound.
                    (1, 1, "输入_11", "Button", self._widget_blob(6)),
                    (2, 1, "显示_12", "TextField", self._widget_blob(99)),
                    (3, 1, "指示_13", "Button", self._widget_blob(-1)),
                ],
            )
            connection.executemany(
                'INSERT INTO "Tags" ("Id", "Name", "ConnectionId", "DataType", "Address") '
                "VALUES (?, ?, 0, 3, NULL)",
                [(-1, "<Undefined>"), (6, "D 5"), (7, "   "), (8, "未导出")],
            )
            connection.commit()
        finally:
            connection.close()
        self.exporter = HmiprojExporter(
            codec=self._PlainSqliteCodec(), catalog=_mini_catalog()
        )

    def _tags_by_id(self) -> dict[int, str]:
        connection = sqlite3.connect(self.db)
        try:
            rows = connection.execute(
                'SELECT Id, Name FROM "Tags" WHERE Id > 0'
            ).fetchall()
        finally:
            connection.close()
        return {int(row_id): str(name) for row_id, name in rows}

    def _assert_binding(self, widgets: list[WidgetSpec]) -> None:
        by_name = {widget.name: widget for widget in widgets}
        tags = self._tags_by_id()

        bound = by_name["输入_11"]
        self.assertEqual(bound.tag, "D 5")
        self.assertEqual(bound.tag, tags[bound.tag_id])
        self.assertEqual(bound.tag_id, 6)

        unresolved = by_name["显示_12"]
        self.assertIsNone(unresolved.tag)
        self.assertEqual(unresolved.tag_id, 99)

        unbound = by_name["指示_13"]
        self.assertIsNone(unbound.tag)
        self.assertEqual(unbound.tag_id, -1)

    def test_project_export_binds_widget_tag_by_name(self) -> None:
        result = self.exporter.export_project(
            self.db, tag_names_by_id=self.exporter.read_tag_names(self.db)
        )
        screen = next(
            item for item in result.spec["screens"] if item["screen_id"] == 1
        )
        widgets = [WidgetSpec.from_dict(widget) for widget in screen["widgets"]]
        self._assert_binding(widgets)
        raw = next(
            widget for widget in screen["widgets"] if widget["name"] == "输入_11"
        )
        self.assertEqual(raw["tag"], "D 5")
        self.assertEqual(raw["tag_id"], 6)

        unresolved = [
            warning
            for warning in result.report()["warnings"]
            if warning["code"] == "TAG_ID_UNRESOLVED"
        ]
        self.assertEqual(len(unresolved), 1)
        self.assertIn("99", unresolved[0]["message"])

    def test_project_export_without_tag_map_keeps_tag_null(self) -> None:
        # A standalone ProjectSpec declares no ``tags[]``; filling ``tag``
        # would make validate_project report UNKNOWN_WIDGET_TAG, so the map
        # is opt-in and only supplied when engineering data is embedded.
        result = self.exporter.export_project(self.db)
        screen = next(
            item for item in result.spec["screens"] if item["screen_id"] == 1
        )
        by_name = {widget["name"]: widget for widget in screen["widgets"]}
        self.assertIsNone(by_name["输入_11"]["tag"])
        self.assertEqual(by_name["输入_11"]["tag_id"], 6)
        self.assertNotIn(
            "TAG_ID_UNRESOLVED",
            [warning["code"] for warning in result.report()["warnings"]],
        )

    def test_export_hmiproj_spec_joins_embedded_tags(self) -> None:
        from unittest import mock

        from itpeasy.app import file_ops
        from itpeasy.backend.file.eng_export import EngineeringExportResult

        eng = EngineeringExportResult(
            connections=(),
            tags=({"name": "D 5", "data_type": "Int16"},),
            alarms=(),
            unsupported_connections=(),
            warnings=(),
            stats={"tags": 1},
        )

        class _FileOpsCodec(self._PlainSqliteCodec):
            def open_working_db(self, *args, **kwargs):  # pragma: no cover
                raise AssertionError("file_ops must patch the engineering export")

        with mock.patch.object(
            file_ops, "export_engineering_data", return_value=eng
        ):
            payload = file_ops.export_hmiproj_spec(
                self.db, include_spec=True, codec=_FileOpsCodec()
            )

        screen = next(
            item for item in payload["spec"]["screens"] if item["screen_id"] == 1
        )
        by_name = {widget["name"]: widget for widget in screen["widgets"]}
        self.assertEqual(by_name["输入_11"]["tag"], "D 5")
        self.assertEqual(by_name["输入_11"]["tag_id"], 6)
        # The join only covers variables that are actually embedded.
        self.assertEqual([tag["name"] for tag in payload["spec"]["tags"]], ["D 5"])

    def test_export_hmiproj_spec_without_engineering_data_keeps_tag_null(self) -> None:
        from itpeasy.app import file_ops

        payload = file_ops.export_hmiproj_spec(
            self.db,
            include_spec=True,
            include_engineering_data=False,
            codec=self._PlainSqliteCodec(),
        )
        screen = next(
            item for item in payload["spec"]["screens"] if item["screen_id"] == 1
        )
        by_name = {widget["name"]: widget for widget in screen["widgets"]}
        self.assertIsNone(by_name["输入_11"]["tag"])
        self.assertEqual(by_name["输入_11"]["tag_id"], 6)
        self.assertNotIn("tags", payload["spec"])

    def test_screen_export_binds_widget_tag_by_name(self) -> None:
        result = self.exporter.export_screen(self.db, 1)
        widgets = [WidgetSpec.from_dict(widget) for widget in result.spec["widgets"]]
        self._assert_binding(widgets)
        raw = next(
            widget for widget in result.spec["widgets"] if widget["name"] == "输入_11"
        )
        self.assertEqual(raw["tag"], "D 5")
        self.assertEqual(
            [warning["code"] for warning in result.report()["warnings"]],
            ["TAG_ID_UNRESOLVED"],
        )

    def test_read_tag_names_skips_undefined_and_blank_rows(self) -> None:
        self.assertEqual(
            self.exporter._read_tag_names(self.db),
            {6: "D 5", 8: "未导出"},
        )


class TestBatchScreenRowNames(unittest.TestCase):
    """Preloaded ``Screen.Id -> Name`` maps must match per-row queries."""

    @staticmethod
    def _props(object_name: str | None = None, text: str | None = None) -> list[WidgetProperty]:
        props = [
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, 10.0, 10.0)),
            WidgetProperty("pos", 26, 0, (0.0, 0.0)),
        ]
        if object_name is not None:
            props.insert(0, WidgetProperty("objectName", 10, 0, object_name))
        if text is not None:
            props.append(WidgetProperty("text", 10, 0, text))
        return props

    @staticmethod
    def _kwargs(provenance_entry: dict | None = None) -> dict:
        return {
            "project_meta": {},
            "names_by_id": {},
            "skipped_widgets": [],
            "unmapped_events": [],
            "dropped_props": Counter(),
            "issues": [],
            "widgets_by_row": {},
            "provenance_entry": provenance_entry,
        }

    def test_screen_row_names_uses_one_query(self) -> None:
        class _Codec:
            def __init__(self) -> None:
                self.sql: list[str] = []

            def query(self, _path: Path, sql: str) -> list[list[str | None]]:
                self.sql.append(sql)
                return [["1", "输入_11"], ["2", None], ["3", "保存"]]

        codec = _Codec()
        project = HmiprojProject(codec=codec, path=Path("unused.hmiproj"))
        self.assertEqual(
            project.screen_row_names(), {1: "输入_11", 2: "", 3: "保存"}
        )
        self.assertEqual(len(codec.sql), 1)
        self.assertIn('FROM "Screen"', codec.sql[0])

    def test_preloaded_names_match_per_row_lookup(self) -> None:
        rows = [
            (100, "Button", self._props("btn_a", "一")),
            (101, "Button", self._props("btn_b", "二")),
            (102, "Button", self._props(None, "三")),
        ]
        row_names = {100: "输入_11", 101: "输入_12", 102: ""}
        exporter = _exporter()
        record = _screen_record(1, "normal")
        legacy = exporter._export_screen_obj(
            _FakeScreenProject([], widgets=rows, row_names=row_names),
            record,
            **self._kwargs(),
        )

        class _NoPerRowLookup(_FakeScreenProject):
            def screen_row_name(self, screen_row_id: int) -> str:
                raise AssertionError("batch export must not query per row")

        batch = exporter._export_screen_obj(
            _NoPerRowLookup([], widgets=rows),
            record,
            row_names=row_names,
            **self._kwargs(),
        )
        self.assertEqual(batch.to_dict(), legacy.to_dict())
        self.assertEqual(
            [widget.name for widget in batch.widgets],
            ["输入_11", "输入_12", "row_102"],
        )

    def test_preloaded_group_source_name_matches_per_row_lookup(self) -> None:
        rows = [
            (200, "Group", [WidgetProperty("childIds", 10, 0, "100,101,")]),
        ]
        row_names = {200: "组_1"}
        exporter = _exporter()
        record = _screen_record(1, "normal")
        legacy_entry: dict = {"groups": [], "widgets": []}
        exporter._export_screen_obj(
            _FakeScreenProject([], widgets=rows, row_names=row_names),
            record,
            **self._kwargs(legacy_entry),
        )

        class _NoPerRowLookup(_FakeScreenProject):
            def screen_row_name(self, screen_row_id: int) -> str:
                raise AssertionError("batch export must not query per row")

        batch_entry: dict = {"groups": [], "widgets": []}
        exporter._export_screen_obj(
            _NoPerRowLookup([], widgets=rows),
            record,
            row_names=row_names,
            **self._kwargs(batch_entry),
        )
        self.assertEqual(batch_entry["groups"], legacy_entry["groups"])
        self.assertEqual(batch_entry["groups"][0]["source_name"], "组_1")


class TestClassKindMap(unittest.TestCase):
    def test_reverse_map_basics(self) -> None:
        mapping = build_class_kind_map(_mini_catalog())
        self.assertEqual(mapping["Button"], "button")
        self.assertEqual(mapping["TextField"], "text")
        self.assertEqual(mapping["GraphicsView"], "graphics_view")
        self.assertEqual(mapping["AlarmView"], "alarm_view")

    def test_conflicting_class_prefers_canonical(self) -> None:
        # `card` appears before `rect` in catalog order; the canonical override
        # must still win for the shared RectItem storage class.
        self.assertEqual(CANONICAL_CLASS_KIND["RectItem"], "rect")
        mapping = build_class_kind_map(_mini_catalog())
        self.assertEqual(mapping["RectItem"], "rect")

    def test_unknown_class_absent(self) -> None:
        mapping = build_class_kind_map(_mini_catalog())
        self.assertNotIn("NoSuchClass", mapping)
        self.assertEqual(mapping.get("NoSuchClass"), None)


class TestParseScreenRefArgs(unittest.TestCase):
    def test_navigate_args(self) -> None:
        parsed = parse_screen_ref_args("(画面_2#2%2)")
        assert parsed is not None
        self.assertEqual(parsed.name, "画面_2")
        self.assertEqual(parsed.screen_id, 2)
        self.assertEqual((parsed.x, parsed.y), (-1, -1))

    def test_popup_args_with_center_sentinel(self) -> None:
        parsed = parse_screen_ref_args("(用户登录状态#8%2,-1,-1)")
        assert parsed is not None
        self.assertEqual(parsed.screen_id, 8)
        self.assertEqual((parsed.x, parsed.y), (-1, -1))

    def test_popup_args_with_coordinates(self) -> None:
        parsed = parse_screen_ref_args("(弹出_4#4%2,10,20)")
        assert parsed is not None
        self.assertEqual((parsed.x, parsed.y), (10, 20))

    def test_rejects_other_target_namespaces(self) -> None:
        # %1 tags, %6 widget objects: different event families, stay unmapped.
        self.assertIsNone(parse_screen_ref_args("(变量_3#3%1,100)"))
        self.assertIsNone(parse_screen_ref_args("(报警视图_1#100001%6)"))

    def test_rejects_malformed(self) -> None:
        for bad in ("()", "(no-hash)", "(a#b)", "(a#2%3)", "画面_2#2%2", ""):
            self.assertIsNone(parse_screen_ref_args(bad), msg=bad)
        self.assertIsNone(parse_screen_ref_args(None))


class TestFunctionRowMapping(unittest.TestCase):
    """Pure mapping of native ``function`` rows to DSL event rows."""

    @staticmethod
    def _row(slot: str, args: str | None, signal: str = "clicked()") -> dict:
        return {
            "id": 1,
            "table_id": 1,
            "sender": 2,
            "signal": signal,
            "slot": slot,
            "args": args,
        }

    def test_unmapped_slot_becomes_native(self) -> None:
        mapped = map_function_row(
            self._row("load_1", "()"), names_by_id={}, exported_ids=set()
        )
        self.assertEqual(mapped.trigger, "click")
        self.assertIsNone(mapped.signal)
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "load_1")
        self.assertEqual(mapped.action.args, "()")
        self.assertEqual(mapped.action.signal, "clicked()")

    def test_unknown_signal_becomes_native_with_raw_trigger(self) -> None:
        mapped = map_function_row(
            self._row("ActivateScreen", "(A#2%2)", "loaded()"),
            names_by_id={2: "A"},
            exported_ids={2},
        )
        self.assertEqual(mapped.trigger, "loaded()")
        self.assertEqual(mapped.signal, "loaded()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "ActivateScreen")

    def test_null_args_stay_none(self) -> None:
        # SQL NULL is the vendor "no arguments" form; it must not become "".
        mapped = map_function_row(
            self._row("imagesScan", None, "loaded()"),
            names_by_id={},
            exported_ids=set(),
        )
        self.assertEqual(mapped.signal, "loaded()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)
        self.assertIsNone(mapped.action.args)

    def test_unparsable_args_become_native(self) -> None:
        mapped = map_function_row(
            self._row("ShowPopup", "(变量_3#3%1,-1,-1)"),
            names_by_id={},
            exported_ids=set(),
        )
        self.assertEqual(mapped.trigger, "click")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)
        self.assertEqual(mapped.action.args, "(变量_3#3%1,-1,-1)")

    def test_mapped_navigate_keeps_semantic_target(self) -> None:
        mapped = map_function_row(
            self._row("ActivateScreen", "(画面_2#2%2)"),
            names_by_id={2: "画面_2"},
            exported_ids={2},
        )
        self.assertEqual(mapped.trigger, "click")
        self.assertIsNone(mapped.code)
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, "navigate")
        self.assertEqual(mapped.action.target_screen, "画面_2")
        self.assertEqual(mapped.action.screen_id, 2)
        self.assertEqual(mapped.action.screen_name, "画面_2")

    def test_popup_args_keep_coordinates(self) -> None:
        mapped = map_function_row(
            self._row("ShowPopup", "(弹出_1#3%2,10,20)"),
            names_by_id={3: "弹出_1"},
            exported_ids={3},
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, "open_popup")
        self.assertEqual(mapped.action.params, {"x": 10, "y": 20})

    def test_dangling_target_is_reported_not_exported(self) -> None:
        mapped = map_function_row(
            self._row("ActivateScreen", "(旧画面#9%2)"),
            names_by_id={9: "旧画面"},
            exported_ids={1, 2},
        )
        self.assertEqual(mapped.code, "NAV_TARGET_MISSING")
        self.assertIsNone(mapped.action)
        self.assertEqual(mapped.target_name, "旧画面")
        self.assertEqual(mapped.target_id, 9)


class TestExtractWidgetGeometry(unittest.TestCase):
    def test_top_left_geometry(self) -> None:
        geo, reason = extract_widget_geometry(
            _geometry_props(geometry=(0.0, 0.0, 100.0, 40.0), pos=(10.0, 20.0))
        )
        self.assertIsNone(reason)
        assert geo is not None
        self.assertEqual((geo.x, geo.y, geo.width, geo.height), (10.0, 20.0, 100.0, 40.0))

    def test_centered_geometry(self) -> None:
        # Button-style streams: geometry is centred on the widget origin.
        geo, reason = extract_widget_geometry(
            _geometry_props(geometry=(-50.0, -20.0, 100.0, 40.0), pos=(50.0, 30.0))
        )
        self.assertIsNone(reason)
        assert geo is not None
        self.assertEqual((geo.x, geo.y, geo.width, geo.height), (0.0, 10.0, 100.0, 40.0))

    def test_top_left_rect(self) -> None:
        geo, reason = extract_widget_geometry(
            _geometry_props(rect=(0.0, 0.0, 80.0, 30.0), pos=(5.0, 6.0))
        )
        self.assertIsNone(reason)
        assert geo is not None
        self.assertEqual((geo.x, geo.y, geo.width, geo.height), (5.0, 6.0, 80.0, 30.0))

    def test_asymmetric_geometry(self) -> None:
        # Meter-style: geometry origin is neither top-left nor centred.
        geo, _ = extract_widget_geometry(
            _geometry_props(geometry=(-27.0, 0.0, 277.0, 200.0), pos=(550.0, 10.0))
        )
        assert geo is not None
        self.assertEqual((geo.x, geo.y, geo.width, geo.height), (523.0, 10.0, 277.0, 200.0))

    def test_line_delta_becomes_x2_y2(self) -> None:
        geo, reason = extract_widget_geometry(
            _geometry_props(line=(0.0, 0.0, 100.0, 0.0), pos=(10.0, 10.0))
        )
        self.assertIsNone(reason)
        assert geo is not None
        self.assertEqual((geo.x, geo.y), (10.0, 10.0))
        self.assertEqual((geo.x2, geo.y2), (110.0, 10.0))
        self.assertIsNone(geo.width)
        self.assertIsNone(geo.height)

    def test_pos_only_has_no_size(self) -> None:
        geo, reason = extract_widget_geometry(_geometry_props(pos=(7.0, 8.0)))
        self.assertIsNone(reason)
        assert geo is not None
        self.assertEqual((geo.x, geo.y), (7.0, 8.0))
        self.assertIsNone(geo.width)
        self.assertIsNone(geo.height)

    def test_nothing_usable_reports_reason(self) -> None:
        geo, reason = extract_widget_geometry([])
        self.assertIsNone(geo)
        self.assertTrue(reason)


class TestJsonValue(unittest.TestCase):
    def test_qcolor_to_hex(self) -> None:
        self.assertEqual(_json_value(QColorValue.from_hex("#FF8000")), "#FF8000")
        self.assertEqual(_json_value(QColorValue.from_hex("#10203040")), "#10203040")

    def test_qfont_to_dict(self) -> None:
        value = _json_value(QFontValue.make(pixel_size=14))
        self.assertIsInstance(value, dict)
        assert isinstance(value, dict)
        self.assertEqual(value["family"], "Droid Sans Fallback")
        self.assertGreater(len(value["raw_tail_hex"]), 0)

    def test_bytes_to_hex_payload(self) -> None:
        self.assertEqual(_json_value(b"\x01\xff"), {"encoding": "hex", "hex": "01ff"})

    def test_qvariant_value_nests(self) -> None:
        nested = _json_value([QVariantValue(qtype=2, is_null=0, value=5)])
        self.assertEqual(nested, [{"qtype": 2, "value": 5}])

    def test_tuples_become_lists(self) -> None:
        self.assertEqual(_json_value((1.0, 2.0, 3.0)), [1.0, 2.0, 3.0])


class TestScreenSkipReason(unittest.TestCase):
    def setUp(self) -> None:
        self.exporter = _exporter()

    def test_tombstone_hidden_row(self) -> None:
        reason = self.exporter._screen_skip_reason(_screen_record(-7, "normal", visible=False))
        assert reason is not None
        self.assertEqual(reason[0], "TOMBSTONE")
        self.assertFalse(reason[1])  # no warning for tombstones

    def test_system_screen(self) -> None:
        reason = self.exporter._screen_skip_reason(_screen_record(40000, "popup"))
        assert reason is not None
        self.assertEqual(reason[0], "SYSTEM_SCREEN")
        self.assertTrue(reason[1])

    def test_all_five_kinds_are_exportable(self) -> None:
        for kind in (
            str(ScreenKind.NORMAL),
            str(ScreenKind.POPUP),
            str(ScreenKind.TEMPLATE),
            str(ScreenKind.SCREEN_IN_SCREEN),
            str(ScreenKind.KEYBOARD),
        ):
            self.assertIsNone(
                self.exporter._screen_skip_reason(_screen_record(3, kind)), msg=kind
            )


class TestBitButtonBuiltinNav(unittest.TestCase):
    def setUp(self) -> None:
        self.exporter = _exporter()

    def test_builtin_target(self) -> None:
        props = [
            WidgetProperty("writeTagMode", 2, 0, 5),
            WidgetProperty("activeScreenId", 2, 0, 3),
        ]
        self.assertEqual(self.exporter._bit_button_nav_target(props), 3)

    def test_disabled_sentinel(self) -> None:
        # -1 is the documented "no target" sentinel (phase-10b §3.2).
        props = [
            WidgetProperty("writeTagMode", 2, 0, 5),
            WidgetProperty("activeScreenId", 2, 0, -1),
        ]
        self.assertIsNone(self.exporter._bit_button_nav_target(props))

    def test_other_write_tag_mode(self) -> None:
        props = [
            WidgetProperty("writeTagMode", 2, 0, 2),
            WidgetProperty("activeScreenId", 2, 0, 3),
        ]
        self.assertIsNone(self.exporter._bit_button_nav_target(props))

    def test_missing_properties(self) -> None:
        self.assertIsNone(self.exporter._bit_button_nav_target([]))


class TestBitButtonExportCarrier(unittest.TestCase):
    """The built-in switch is exported once and marked as the single carrier."""

    @staticmethod
    def _row(row_id: int, signal: str, args: str = "(目标#2%2)") -> dict:
        return {
            "id": row_id,
            "table_id": 1,
            "sender": 10,
            "signal": signal,
            "slot": "ActivateScreen",
            "args": args,
        }

    def _attach(
        self,
        rows: list[dict],
        *,
        builtin_nav: int | None = 2,
        exported_ids: set[int] | None = {1, 2},
    ) -> tuple[WidgetSpec, list[dict], list]:
        exporter = _exporter()
        exporter._read_function_rows = lambda path: list(rows)  # type: ignore[assignment]
        widget = WidgetSpec(type="bit_button", x=0, y=0, name="位按钮")
        widgets_by_row = {
            10: {
                "widget": widget,
                "screen_list_id": 1,
                "class_name": "BitButton",
                "builtin_nav": builtin_nav,
            }
        }
        unmapped: list[dict] = []
        issues: list = []
        exporter._attach_events(
            Path("unused"),
            None,  # type: ignore[arg-type]
            exported_ids=exported_ids,
            names_by_id={1: "源", 2: "目标", 3: "别处"},
            widgets_by_row=widgets_by_row,
            unmapped_events=unmapped,
            issues=issues,
        )
        return widget, unmapped, issues

    def test_builtin_action_is_marked(self) -> None:
        widget, unmapped, issues = self._attach([])
        self.assertEqual(len(widget.events), 1)
        self.assertEqual(widget.events[0].trigger, "press")
        action = widget.events[0].actions[0]
        self.assertEqual(action.type, "navigate")
        self.assertEqual(action.screen_id, 2)
        self.assertIs(action.params.get(BUILTIN_NAV_PARAM), True)
        self.assertEqual(unmapped, [])
        self.assertEqual(issues, [])

    def test_duplicate_function_row_is_projected_once(self) -> None:
        widget, unmapped, issues = self._attach(
            [
                self._row(12, "pressed()"),
                self._row(13, "clicked()"),
            ]
        )
        self.assertEqual(
            [item["code"] for item in unmapped], ["DUPLICATE_BUILTIN_EVENT"]
        )
        self.assertEqual(unmapped[0]["function_id"], 12)
        self.assertEqual([issue.code for issue in issues], ["DUPLICATE_BUILTIN_EVENT"])
        by_trigger = {
            event.trigger: [action for action in event.actions]
            for event in widget.events
        }
        self.assertEqual(set(by_trigger), {"press", "click"})
        self.assertEqual(len(by_trigger["press"]), 1)
        self.assertIs(
            by_trigger["press"][0].params.get(BUILTIN_NAV_PARAM), True
        )
        self.assertEqual(len(by_trigger["click"]), 1)
        self.assertNotIn(BUILTIN_NAV_PARAM, by_trigger["click"][0].params)

    def test_function_row_with_other_target_is_kept(self) -> None:
        widget, unmapped, _issues = self._attach(
            [self._row(12, "pressed()", "(别处#3%2)")],
            exported_ids={1, 2, 3},
        )
        self.assertEqual(unmapped, [])
        press_actions = widget.events[0].actions
        self.assertEqual(len(press_actions), 2)
        self.assertEqual(press_actions[0].screen_id, 2)
        self.assertIs(press_actions[0].params.get(BUILTIN_NAV_PARAM), True)
        self.assertEqual(press_actions[1].screen_id, 3)
        self.assertNotIn(BUILTIN_NAV_PARAM, press_actions[1].params)

    def test_builtin_target_outside_export_is_not_marked(self) -> None:
        widget, unmapped, _issues = self._attach([], exported_ids={1})
        self.assertEqual(widget.events, [])
        self.assertEqual(
            [item["code"] for item in unmapped], ["NAV_TARGET_MISSING"]
        )


class TestSlotTriggerMaps(unittest.TestCase):
    def test_slot_map(self) -> None:
        self.assertEqual(
            SLOT_TO_ACTION,
            {
                "ActivateScreen": "navigate",
                "ActivatePreviousScreen": "navigate_back",
                "ShowPopup": "open_popup",
                "HidePopup": "close_popup",
                "HideAllPopups": "close_all_popups",
            },
        )

    def test_signal_map(self) -> None:
        self.assertEqual(
            SIGNAL_TO_TRIGGER,
            {"pressed()": "press", "released()": "release", "clicked()": "click"},
        )


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and sample projects"
)
class TestHmiprojExportIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.codec = NativeSqliteCodec()
        cls.exporter = HmiprojExporter(codec=cls.codec)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.codec = None  # noqa: F841 - codec closes on GC

    def test_export_demo_project(self) -> None:
        result = self.exporter.export_project(DEMO_PROJECT)
        report = result.report()

        spec = ProjectSpec.from_dict(result.spec)
        by_id = {screen.screen_id: screen for screen in spec.screens}
        # Phase 24: demo screen 1 carries the native z bounds and a switch
        # animation id; they are no longer dropped.
        self.assertEqual(by_id[1].z_max_value, 19.0)
        self.assertEqual(by_id[1].z_min_value, 0.0)
        self.assertEqual(by_id[1].screen_animation, 6)
        from itpeasy.version.registry import ProfileRegistry

        registry = ProfileRegistry()
        resolution = registry.resolve("x", force_profile=registry.list_versions()[0])
        assert resolution.adapter is not None
        catalog = resolution.adapter.load_widget_catalog()
        validation = validate_project(spec, catalog=catalog)
        self.assertTrue(
            validation.valid,
            msg="\n".join(f"{e.code}: {e.widget} {e.message}" for e in validation.errors),
        )

        # Screen count matches the DB for the exportable set (visible, non-system).
        records = [
            r
            for r in HmiprojProject(codec=self.codec, path=DEMO_PROJECT).list_screens()
            if r.visible and r.screen_list_id < SYSTEM_SCREEN_ID_START
        ]
        self.assertEqual(report["screens"]["exported"], len(records))

        # Widget count matches the DB rows owned by exported screens.  Group rows
        # are recorded in provenance and counted separately, not as skipped
        # widgets.
        db_widgets = sum(r.widget_count for r in records)
        self.assertEqual(
            report["widgets"]["exported"]
            + report["widgets"]["skipped"]
            + report["groups"]["exported"],
            db_widgets,
        )
        # The demo's Group shell is recorded for source-mode restore.
        self.assertEqual(report["groups"]["exported"], 1)

        # The template's navigation buttons export as navigate actions.
        templates = spec.templates
        self.assertEqual(len(templates), 1)
        nav_actions = [
            act
            for w in templates[0].widgets
            for ev in w.events
            for act in ev.actions
        ]
        self.assertTrue(nav_actions)
        self.assertTrue(all(act.type == "navigate" for act in nav_actions))
        self.assertTrue(
            all(act.screen_id in {s.screen_id for s in spec.screens} for act in nav_actions)
        )

        # Script/variable actions outside the five-entry map survive as
        # semantic actions (Phase 27): demo `ScriptList` owns load_1 and the
        # TimerItem row matches the evidence-backed Random shape.
        self.assertEqual(report["events"]["unmapped"], 0)
        self.assertEqual(report["events"]["native"], 0)
        all_actions = [
            act
            for collection in (
                spec.screens,
                spec.templates,
                spec.popups,
            )
            for screen in collection
            for w in screen.widgets
            for ev in w.events
            for act in ev.actions
        ]
        semantic = {
            act.slot: act
            for act in all_actions
            if act.type in SEMANTIC_ACTION_TYPES
        }
        self.assertEqual(set(semantic), {"load_1", "Random"})
        self.assertEqual(semantic["load_1"].type, RUN_SCRIPT_ACTION_TYPE)
        self.assertEqual(semantic["load_1"].args, "()")
        self.assertEqual(semantic["load_1"].signal, "loaded()")
        self.assertEqual(semantic["load_1"].params, {"script": "load_1"})
        self.assertEqual(semantic["Random"].type, RANDOM_ACTION_TYPE)
        self.assertEqual(semantic["Random"].args, "(D 5#6%1)")
        self.assertEqual(semantic["Random"].signal, "timeout()")
        self.assertEqual(
            semantic["Random"].params,
            {"tag": "D 5", "tag_id": 6, "namespace": 1},
        )

    def test_export_v7_single_screen(self) -> None:
        result = self.exporter.export_screen(V7_PROJECT, 1)
        spec = ScreenSpec.from_dict(result.spec)
        self.assertEqual(spec.screen_kind, "normal")
        self.assertEqual(spec.screen_id, 1)
        # Verified 2026-11-29: the v7 acceptance copy has no widget rows and no
        # function rows on 画面_1 (the Button/navigate pair has not been written
        # into this copy yet), so the export is legitimately empty.
        self.assertEqual(spec.widgets, [])
        self.assertEqual(result.report()["events"]["exported"], 0)

    def test_export_v7_project_kinds(self) -> None:
        result = self.exporter.export_project(V7_PROJECT)
        report = result.report()
        # normal 1/2, popup 4, template -40001, sis 3, keyboard 5.
        self.assertEqual(report["screens"]["exported"], 6)
        codes = {item["code"] for item in report["screens"]["skipped_detail"]}
        self.assertNotIn("UNSUPPORTED_SCREEN_KIND", codes)
        self.assertIn("SYSTEM_SCREEN", codes)  # 40000/40001
        self.assertIn("TOMBSTONE", codes)
        spec = result.spec
        self.assertEqual([s["screen_id"] for s in spec["screen_in_screens"]], [3])
        self.assertEqual([s["screen_id"] for s in spec["keyboards"]], [5])

    def test_export_v7_popup_title_carrier(self) -> None:
        result = self.exporter.export_screen(V7_PROJECT, 4)
        spec = ScreenSpec.from_dict(result.spec)
        self.assertEqual(spec.screen_kind, "popup")
        self.assertEqual(spec.screen_name, "验收_弹出")
        # Native title ("系统报警") differs from ScreenList.Name -> carried.
        self.assertEqual(spec.title, "系统报警")
        self.assertIsNone(spec.show_template)
        self.assertIs(spec.is_modal, False)
        self.assertEqual(spec.z_max_value, 1.0)
        self.assertEqual(spec.z_min_value, 0.0)
        self.assertNotIn("title", result.dropped_screen_properties)
        self.assertNotIn("showTemplate", result.dropped_screen_properties)
        self.assertNotIn("isModal", result.dropped_screen_properties)

    def test_export_json_is_utf8(self) -> None:
        from itpeasy.app.file_ops import export_hmiproj_spec

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "v7_screen.json"
            payload = export_hmiproj_spec(
                V7_PROJECT,
                out_spec_path=out_path,
                screen_id=1,
                codec=self.codec,
            )
            self.assertTrue(payload["ok"])
            text = out_path.read_text(encoding="utf-8")
            data = json.loads(text)
            self.assertEqual(data["screen_name"], "画面_1")
            # ensure_ascii=False: raw CJK must survive the round trip.
            self.assertIn("画面_1", text)

    def test_export_single_screen_kinds_and_rejects_system_missing(self) -> None:
        sis = ScreenSpec.from_dict(self.exporter.export_screen(V7_PROJECT, 3).spec)
        self.assertEqual(sis.screen_kind, "screen_in_screen")
        keyboard = ScreenSpec.from_dict(self.exporter.export_screen(V7_PROJECT, 5).spec)
        self.assertEqual(keyboard.screen_kind, "keyboard")
        with self.assertRaises(HmiprojExportError):
            self.exporter.export_screen(V7_PROJECT, 40000)  # system alarm popup
        with self.assertRaises(HmiprojExportError):
            self.exporter.export_screen(V7_PROJECT, 99999)  # missing row


@unittest.skipUnless(V5_READY, "vendor DLL / v5 acceptance copy not in place")
class TestScreenLevelEventExport(unittest.TestCase):
    """Screen-level ``Sender=-1`` rows survive export, even on zero-widget screens."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.source_dir = self.work / "v5_source" / V5_PROJECT.parent.name
        shutil.copytree(V5_PROJECT.parent, self.source_dir)
        self.source_project = self.source_dir / V5_PROJECT.name
        self.project = HmiprojProject(codec=self.codec, path=self.source_project)
        # v5 screen 2 ("画面_1-副本") has zero widget rows: the case whose
        # screen-level rows previously vanished from the export report.
        self.project.add_event(
            2, sender_screen_id=-1, slot="load_1", args="()", signal="loaded()"
        )
        self.project.add_event(
            2,
            sender_screen_id=-1,
            slot="ActivateScreen",
            args="(画面_1#1%2)",
            signal="clicked()",
        )

    def _zero_widget_screen(self, spec: dict) -> dict:
        return next(
            screen
            for screen in spec["screens"]
            if screen["screen_id"] == 2
        )

    def test_project_export_carries_screen_events(self) -> None:
        exporter = HmiprojExporter(codec=self.codec)
        result = exporter.export_project(self.source_project)
        screen = self._zero_widget_screen(result.spec)
        self.assertEqual(screen["widgets"], [])

        events = screen["screen_events"]
        self.assertEqual([event["trigger"] for event in events], ["loaded()", "click"])
        native = events[0]["actions"][0]
        self.assertEqual(native["type"], NATIVE_ACTION_TYPE)
        self.assertEqual(native["slot"], "load_1")
        self.assertEqual(native["args"], "()")
        self.assertEqual(native["signal"], "loaded()")
        self.assertEqual(events[0]["signal"], "loaded()")

        navigate = events[1]["actions"][0]
        self.assertEqual(navigate["type"], "navigate")
        self.assertEqual(navigate["screen_id"], 1)
        self.assertEqual(result.report()["events"]["native"], 1)
        self.assertEqual(result.report()["events"]["unmapped"], 0)

    def test_single_screen_export_carries_screen_events(self) -> None:
        exporter = HmiprojExporter(codec=self.codec)
        result = exporter.export_screen(self.source_project, 2)
        self.assertEqual(result.spec["widgets"], [])
        self.assertEqual(len(result.spec["screen_events"]), 2)
        self.assertEqual(result.report()["events"]["exported"], 2)


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and sample projects"
)
class TestShowTemplateExportIntegration(unittest.TestCase):
    """Export an explicit ``showTemplate=False`` from a real (temp-copied) DB."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.source_project = self.work / DEMO_PROJECT.name
        shutil.copy2(DEMO_PROJECT, self.source_project)

    def test_show_template_false_roundtrip(self) -> None:
        project = HmiprojProject(codec=self.codec, path=self.source_project)
        project.set_screen_property(1, "showTemplate", False)

        exporter = HmiprojExporter(codec=self.codec)
        result = exporter.export_project(self.source_project)
        spec = ProjectSpec.from_dict(result.spec)
        by_id = {screen.screen_id: screen for screen in spec.screens}
        self.assertIs(by_id[1].show_template, False)
        # Every other demo screen carries the default ``True``; those stay None.
        self.assertTrue(
            all(
                screen.show_template is None
                for screen in spec.screens
                if screen.screen_id != 1
            )
        )
        self.assertNotIn("showTemplate", result.dropped_screen_properties)
        self.assertFalse(
            [
                issue
                for issue in result.issues
                if issue.code == "UNSUPPORTED_SHOW_TEMPLATE_VALUE"
            ]
        )


if __name__ == "__main__":
    unittest.main()
