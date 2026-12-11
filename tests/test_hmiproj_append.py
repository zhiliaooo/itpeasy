"""Tests for incremental append into an existing ``.hmiproj`` (D2 / v0.7.5 wave 2).

The suite drives the append engine through a stdlib-SQLite codec double, so it
runs without the vendor 32-bit ``sqlite3.dll`` while still exercising the real
row builders, compiler bridge, i18n writers and audit.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.file.append import (  # noqa: E402
    HmiprojAppendError,
    SCREEN_NAME_I18N_PROP,
    _table_snapshot,
    append_to_hmiproj,
)
from itpeasy.backend.file.project import build_minimal_screen_data  # noqa: E402
from itpeasy.mcp_server.server import (  # noqa: E402
    LOCAL_ONLY_TOOLS,
    MCPDispatcher,
    TOOL_DEFINITIONS,
    _tool_needs_desktop_bridge,
)
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)
from itpeasy.runtime.controller import BridgeController  # noqa: E402

QT_STRING = 10
QT_DOUBLE = 6
QT_POINT = 26

#: Minimal parseable ``Screen.Data`` row for a pre-existing widget.
OLD_WIDGET_BLOB = encode_property_stream(
    [
        WidgetProperty("section", QT_STRING, 0, "AbstractItem"),
        WidgetProperty("pos", QT_POINT, 0, (12.0, 20.0)),
        WidgetProperty("zValue", QT_DOUBLE, 0, 10.0),
        WidgetProperty("section", QT_STRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)


class _PlainSqliteCodec:
    """Codec double that runs the generated SQL through stdlib ``sqlite3``.

    Connections are opened per call so the staging directory can be renamed
    (Windows refuses to move a directory that still has an open database
    handle).  Values come back as text, mirroring the native bridge.
    """

    def __init__(self) -> None:
        self.write_calls: list[list[str]] = []
        self.query_calls = 0
        self.query_many_calls = 0
        self.query_batches: list[list[str]] = []

    def _query_rows(self, path: Path, sql: str) -> list[list[str | None]]:
        connection = sqlite3.connect(str(Path(path)))
        try:
            rows = connection.execute(sql).fetchall()
        finally:
            connection.close()
        return [[None if value is None else str(value) for value in row] for row in rows]

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        self.query_calls += 1
        return self._query_rows(path, sql)

    def query_many(
        self, path: Path, statements: list[str]
    ) -> list[list[list[str | None]]]:
        self.query_many_calls += 1
        batch = [str(statement) for statement in statements]
        self.query_batches.append(batch)
        return [self._query_rows(path, statement) for statement in batch]

    def _execute(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict:
        self.write_calls.append(list(statements))
        connection = sqlite3.connect(str(Path(db_path)))
        connection.isolation_level = None
        try:
            for statement in statements:
                connection.execute(statement)
        except sqlite3.Error as exc:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return {"ok": False, "error": str(exc), "results": []}
        finally:
            connection.close()
        return {"ok": True, "results": []}


def _fake_controller() -> BridgeController:
    return BridgeController(
        clipboard_writer=lambda items: None,
        window_finder=lambda: [],
        canvas_clicker=lambda hwnd: None,
    )


def _seed_project(root: Path, name: str = "base") -> Path:
    """Create a 2-screen / 1-connection / 2-tag synthetic project directory."""

    project_dir = root / name
    project_dir.mkdir(parents=True)
    (project_dir / "runtime.ini").write_text(
        "currentLanguage=zh_CN\n", encoding="utf-8"
    )
    images = project_dir / "images"
    images.mkdir()
    (images / "old.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"old")

    project_path = project_dir / f"{name}.hmiproj"
    connection = sqlite3.connect(str(project_path))
    try:
        connection.executescript(
            'CREATE TABLE "ScreenFolder" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);'
            'CREATE TABLE "ScreenList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"Data" BLOB, "FolderId" INTEGER, "Password" BLOB);'
            'CREATE TABLE "Screen" ("Id" INTEGER PRIMARY KEY, "ScreenId" INTEGER, '
            '"Name" TEXT, "ClassName" TEXT, "Data" BLOB);'
            'CREATE TABLE "function" ("Id" INTEGER PRIMARY KEY, "TableId" INTEGER, '
            '"Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT);'
            'CREATE TABLE "Connections" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"Driver" TEXT);'
            'CREATE TABLE "Tags" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);'
            'CREATE TABLE "i18n" ("Id" INTEGER PRIMARY KEY AUTOINCREMENT, '
            '"ClassName" TEXT, "RefId" TEXT, "propName" TEXT, '
            '"i18n_1" TEXT, "i18n_2" TEXT);'
        )
        connection.executemany(
            'INSERT INTO "ScreenFolder" ("Id", "Name") VALUES (?, ?)',
            [
                (-1, "<Undefined>"),
                (0, "Screen in Screens"),
                (1, "Popup Screens"),
                (2, "Templates"),
                (3, "Keyboard Screens"),
            ],
        )
        connection.executemany(
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
            "VALUES (?, ?, ?, ?, NULL)",
            [
                (-1, "<Undefined>", build_minimal_screen_data("normal", "meta"), -1),
                (1, "Main", build_minimal_screen_data("normal", "Main"), -1),
                (2, "Settings", build_minimal_screen_data("normal", "Settings"), -1),
                (40000, "SystemPopup", build_minimal_screen_data("popup", "SystemPopup"), 1),
            ],
        )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            [
                (10, 1, "btn_old", "Button", OLD_WIDGET_BLOB),
                (20, 2, "lbl_old", "TextField", OLD_WIDGET_BLOB),
            ],
        )
        connection.execute(
            'INSERT INTO "function" ("Id", "TableId", "Sender", "Signal", "Slot", "Args") '
            "VALUES (1, 1, 10, 'clicked()', 'ActivateScreen', '(Settings#2%2)')"
        )
        connection.execute(
            'INSERT INTO "Connections" ("Id", "Name", "Driver") '
            "VALUES (1, 'PLC_A', 'Siemens S7-1200(ETHERNET)')"
        )
        connection.executemany(
            'INSERT INTO "Tags" ("Id", "Name") VALUES (?, ?)',
            [(1, "Speed"), (2, "Running")],
        )
        connection.execute(
            'INSERT INTO "i18n" ("ClassName", "RefId", "propName", "i18n_2") '
            "VALUES ('ScreenScene', '10', 'text', 'Old')"
        )
        connection.commit()
    finally:
        connection.close()
    return project_path


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _screen_rows(codec: _PlainSqliteCodec, path: Path) -> dict[int, tuple[str, str, bytes]]:
    rows = codec.query(
        path,
        'SELECT Id, ClassName, Data IS NULL, hex(Data), Name FROM "Screen" ORDER BY Id',
    )
    return {
        int(row[0]): (
            row[4] or "",
            row[1] or "",
            b"" if row[2] in ("1", 1) else bytes.fromhex(row[3] or ""),
        )
        for row in rows
    }


def _screen_list_rows(codec: _PlainSqliteCodec, path: Path) -> dict[int, tuple[str, bytes]]:
    rows = codec.query(
        path,
        'SELECT Id, Name, Data IS NULL, hex(Data) FROM "ScreenList" ORDER BY Id',
    )
    return {
        int(row[0]): (
            row[1] or "",
            b"" if row[2] in ("1", 1) else bytes.fromhex(row[3] or ""),
        )
        for row in rows
    }


def _i18n_rows(codec: _PlainSqliteCodec, path: Path) -> list[tuple[int, str, str, str, str | None]]:
    rows = codec.query(
        path,
        'SELECT Id, ClassName, RefId, propName, i18n_2 FROM "i18n" ORDER BY Id',
    )
    return [
        (int(row[0]), row[1] or "", row[2] or "", row[3] or "", row[4])
        for row in rows
    ]


def _props(blob: bytes) -> dict[str, WidgetProperty]:
    return {prop.key: prop for prop in parse_property_stream(blob, qt_major=4)}


class _QueryOnlyCodec:
    """Legacy codec double without ``query_many`` (single-statement fallback)."""

    def __init__(self) -> None:
        self.inner = _PlainSqliteCodec()
        self.query_calls = 0

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        self.query_calls += 1
        return self.inner.query(path, sql)


class TestBatchedTableSnapshot(unittest.TestCase):
    def test_snapshot_uses_three_requests_and_matches_per_query_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_append_batch_") as tmp:
            project = _seed_project(Path(tmp))

            batched_codec = _PlainSqliteCodec()
            batched = _table_snapshot(batched_codec, project)
            self.assertEqual(batched_codec.query_calls, 1)  # table list
            self.assertEqual(batched_codec.query_many_calls, 2)  # PRAGMA + SELECT
            self.assertEqual(len(batched_codec.query_batches[0]), len(batched))
            self.assertEqual(
                len(batched_codec.query_batches[1]), len(batched)
            )

            reference_codec = _QueryOnlyCodec()
            reference = _table_snapshot(reference_codec, project)
            self.assertEqual(batched, reference)
            self.assertEqual(reference_codec.query_calls, 1 + 2 * len(batched))

    def test_snapshot_keeps_without_rowid_tables_deterministic(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_append_rowid_") as tmp:
            project = _seed_project(Path(tmp))
            connection = sqlite3.connect(str(project))
            try:
                connection.execute(
                    'CREATE TABLE "NoRowid" ("Key" TEXT PRIMARY KEY, "Value" TEXT) '
                    "WITHOUT ROWID"
                )
                connection.executemany(
                    'INSERT INTO "NoRowid" ("Key", "Value") VALUES (?, ?)',
                    [("b", "2"), ("a", "1")],
                )
                connection.commit()
            finally:
                connection.close()

            batched_codec = _PlainSqliteCodec()
            batched = _table_snapshot(batched_codec, project)
            self.assertIn("NoRowid", batched)
            self.assertEqual(batched["NoRowid"]["row_count"], 2)
            self.assertFalse(
                any(
                    '"NoRowid"' in statement and "ORDER BY rowid" in statement
                    for statement in batched_codec.query_batches[1]
                )
            )
            reference = _table_snapshot(_QueryOnlyCodec(), project)
            self.assertEqual(batched, reference)


class TestAppendScreen(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_append_test_")
        self.root = Path(self._tmp.name)
        self.base = _seed_project(self.root)
        self.codec = _PlainSqliteCodec()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _screen_spec(self) -> dict:
        return {
            "screen_name": "NewScreen",
            "screen_kind": "normal",
            "widgets": [
                {
                    "type": "text",
                    "name": "title_text",
                    "x": 20,
                    "y": 20,
                    "width": 240,
                    "height": 36,
                    "text": "Hello Append",
                },
                {
                    "type": "bit_button",
                    "name": "nav_btn",
                    "x": 20,
                    "y": 80,
                    "width": 120,
                    "height": 42,
                    "navigate_to": "Settings",
                },
            ],
        }

    def test_append_screen_preserves_existing_rows_and_navigation(self) -> None:
        before_hash = _sha256(self.base)
        before_screens = _screen_list_rows(self.codec, self.base)
        before_widgets = _screen_rows(self.codec, self.base)
        before_i18n = _i18n_rows(self.codec, self.base)

        payload = append_to_hmiproj(
            self.base,
            self.root / "out_new_screen",
            action="screen",
            screen=self._screen_spec(),
            tag_bindings=[{"widget": "nav_btn", "tag": "Running"}],
            codec=self.codec,
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["screen_list_id"], 3)
        self.assertEqual(payload["screen_name"], "NewScreen")
        self.assertEqual(len(payload["widget_ids"]), 2)
        self.assertTrue(all(widget_id > 20 for widget_id in payload["widget_ids"]))
        self.assertTrue(payload["audit"]["passed"])
        self.assertEqual(_sha256(self.base), before_hash, "source project was modified")

        out_project = Path(payload["out_project"])
        self.assertTrue(out_project.is_file())
        self.assertEqual(out_project.parent, (self.root / "out_new_screen").resolve())
        self.assertTrue(payload["audit"]["still_encrypted"] is False)  # plain test db

        after_screens = _screen_list_rows(self.codec, out_project)
        for screen_id, value in before_screens.items():
            self.assertEqual(after_screens[screen_id], value)
        self.assertIn(3, after_screens)
        self.assertEqual(after_screens[3][0], "NewScreen")

        after_widgets = _screen_rows(self.codec, out_project)
        for widget_id, value in before_widgets.items():
            self.assertEqual(after_widgets[widget_id], value)
        self.assertEqual(len(after_widgets), len(before_widgets) + 2)
        new_rows = [
            (row_id, value)
            for row_id, value in after_widgets.items()
            if row_id not in before_widgets
        ]
        self.assertEqual({value[0] for _, value in new_rows}, {"title_text", "nav_btn"})
        classes = {value[1] for _, value in new_rows}
        self.assertIn("BitButton", classes)

        nav_blob = next(value[2] for _, value in new_rows if value[0] == "nav_btn")
        nav_props = _props(nav_blob)
        self.assertEqual(int(nav_props["activeScreenId"].value), 2)
        self.assertEqual(int(nav_props["tagId"].value), 2)

        text_blob = next(value[2] for _, value in new_rows if value[0] == "title_text")
        self.assertEqual(_props(text_blob)["text"].value, "Hello Append")

        after_i18n = _i18n_rows(self.codec, out_project)
        for entry in before_i18n:
            self.assertIn(entry, after_i18n, "pre-existing i18n row changed")
        self.assertIn(
            ("ScreenScene", str(payload["widget_ids"][0]), "text", "Hello Append"),
            {(class_name, ref_id, prop, text) for _, class_name, ref_id, prop, text in after_i18n},
        )
        self.assertIn(
            ("ScreenList", "3", SCREEN_NAME_I18N_PROP, "NewScreen"),
            {(class_name, ref_id, prop, text) for _, class_name, ref_id, prop, text in after_i18n},
        )

    def test_append_screen_duplicate_name_rejected(self) -> None:
        with self.assertRaises(HmiprojAppendError):
            append_to_hmiproj(
                self.base,
                self.root / "out_dup",
                action="screen",
                screen={"screen_name": "Main", "widgets": []},
                codec=self.codec,
            )
        self.assertFalse((self.root / "out_dup").exists())

    def test_unsupported_screen_kind_rejected(self) -> None:
        with self.assertRaises(HmiprojAppendError) as ctx:
            append_to_hmiproj(
                self.base,
                self.root / "out_popup",
                action="screen",
                screen={
                    "screen_name": "Popup",
                    "screen_kind": "popup",
                    "widgets": [],
                },
                codec=self.codec,
            )
        self.assertIn("unsupported screen_kind", str(ctx.exception))
        self.assertFalse((self.root / "out_popup").exists())

    def test_invalid_widget_failure_leaves_no_output(self) -> None:
        with self.assertRaises(HmiprojAppendError):
            append_to_hmiproj(
                self.base,
                self.root / "out_bad",
                action="screen",
                screen={
                    "screen_name": "Broken",
                    "widgets": [{"type": "not_a_real_widget", "name": "x"}],
                },
                codec=self.codec,
            )
        self.assertFalse((self.root / "out_bad").exists())


class TestAppendWidgets(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="itpeasy_append_test_")
        self.root = Path(self._tmp.name)
        self.base = _seed_project(self.root)
        self.codec = _PlainSqliteCodec()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_append_widgets_only_touches_target_screen(self) -> None:
        before_widgets = _screen_rows(self.codec, self.base)
        before_hash = _sha256(self.base)

        payload = append_to_hmiproj(
            self.base,
            self.root / "out_widgets",
            action="widgets",
            target="Main",
            widgets=[
                {
                    "type": "text",
                    "name": "status_text",
                    "x": 40,
                    "y": 140,
                    "width": 220,
                    "height": 32,
                    "text": "Appended",
                }
            ],
            bindings=[{"widget": "status_text", "tag": "Speed"}],
            codec=self.codec,
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["screen_list_id"], 1)
        self.assertEqual(payload["screen_name"], "Main")
        self.assertEqual(len(payload["widget_ids"]), 1)
        self.assertGreater(payload["widget_ids"][0], 20)
        self.assertEqual(_sha256(self.base), before_hash)

        after_widgets = _screen_rows(self.codec, Path(payload["out_project"]))
        for row_id, value in before_widgets.items():
            self.assertEqual(after_widgets[row_id], value)
        new_id = payload["widget_ids"][0]
        self.assertEqual(after_widgets[new_id][1], "TextField")
        self.assertEqual(_props(after_widgets[new_id][2])["tagId"].value, 1)

        screen_list = _screen_list_rows(self.codec, Path(payload["out_project"]))
        self.assertEqual(len(screen_list), 4)
        self.assertEqual(screen_list[2][0], "Settings")

    def test_widget_pixmap_path_is_staged_and_rewritten(self) -> None:
        source_image = self.root / "logo.png"
        source_image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"logo")
        payload = append_to_hmiproj(
            self.base,
            self.root / "out_images",
            action="widgets",
            target=2,
            widgets=[
                {
                    "type": "graphics_view",
                    "name": "logo_view",
                    "x": 10,
                    "y": 10,
                    "width": 64,
                    "height": 64,
                    "extra": {"pixmapName": str(source_image)},
                }
            ],
            codec=self.codec,
        )
        out_dir = Path(payload["out_project"]).parent
        self.assertTrue((out_dir / "images" / "logo.png").is_file())
        self.assertIn("logo.png", payload["images_staged"])
        self.assertIn("logo.png", payload["audit"]["images"]["added"])
        row = _screen_rows(self.codec, Path(payload["out_project"]))[
            payload["widget_ids"][0]
        ]
        self.assertEqual(_props(row[2])["pixmapName"].value, "logo.png")

    def test_unknown_tag_rejected_without_output(self) -> None:
        with self.assertRaises(HmiprojAppendError) as ctx:
            append_to_hmiproj(
                self.base,
                self.root / "out_unknown_tag",
                action="widgets",
                target="Main",
                widgets=[
                    {"type": "text", "name": "t", "x": 1, "y": 1, "width": 10, "height": 10, "text": "x"}
                ],
                bindings=[{"widget": "t", "tag": "MissingTag"}],
                codec=self.codec,
            )
        self.assertIn("does not exist", str(ctx.exception))
        self.assertFalse((self.root / "out_unknown_tag").exists())

    def test_missing_target_rejected_without_output(self) -> None:
        with self.assertRaises(HmiprojAppendError):
            append_to_hmiproj(
                self.base,
                self.root / "out_missing_target",
                action="widgets",
                target="NoSuchScreen",
                widgets=[
                    {"type": "text", "name": "t", "x": 1, "y": 1, "width": 10, "height": 10, "text": "x"}
                ],
                codec=self.codec,
            )
        self.assertFalse((self.root / "out_missing_target").exists())

    def test_empty_widget_list_rejected(self) -> None:
        with self.assertRaises(HmiprojAppendError):
            append_to_hmiproj(
                self.base,
                self.root / "out_empty",
                action="widgets",
                target="Main",
                widgets=[],
                codec=self.codec,
            )
        self.assertFalse((self.root / "out_empty").exists())

    def test_project_name_renames_output_file_and_copies_resources(self) -> None:
        payload = append_to_hmiproj(
            self.base,
            self.root / "out_renamed",
            action="widgets",
            target=2,
            widgets=[
                {"type": "text", "name": "t", "x": 4, "y": 4, "width": 60, "height": 20, "text": "ok"}
            ],
            project_name="RenamedProject",
            codec=self.codec,
        )
        out_project = Path(payload["out_project"])
        self.assertEqual(out_project.name, "RenamedProject.hmiproj")
        self.assertTrue(out_project.is_file())
        self.assertEqual(payload["project_name"], "RenamedProject")
        self.assertTrue((out_project.parent / "runtime.ini").is_file())
        self.assertTrue((out_project.parent / "images" / "old.png").is_file())

    def test_repeated_append_gets_new_ids_without_overwriting(self) -> None:
        first = append_to_hmiproj(
            self.base,
            self.root / "chain_1",
            action="screen",
            screen={
                "screen_name": "ChainScreen",
                "widgets": [
                    {"type": "text", "name": "t1", "x": 4, "y": 4, "width": 80, "height": 20, "text": "one"}
                ],
            },
            codec=self.codec,
        )
        first_project = Path(first["out_project"])
        first_widgets = _screen_rows(self.codec, first_project)

        second = append_to_hmiproj(
            first_project,
            self.root / "chain_2",
            action="widgets",
            target="ChainScreen",
            widgets=[
                {"type": "text", "name": "t2", "x": 4, "y": 30, "width": 80, "height": 20, "text": "two"}
            ],
            codec=self.codec,
        )

        self.assertTrue(second["ok"])
        self.assertGreater(second["widget_ids"][0], first["widget_ids"][0])
        second_widgets = _screen_rows(self.codec, Path(second["out_project"]))
        for row_id, value in first_widgets.items():
            self.assertEqual(second_widgets[row_id], value)
        self.assertEqual(len(second_widgets), len(first_widgets) + 1)


class TestMcpAppendWiring(unittest.TestCase):
    def test_tool_schema_and_local_only(self) -> None:
        tool = next(
            item for item in TOOL_DEFINITIONS if item["name"] == "itp_hmiproj_append"
        )
        self.assertIn("itp_hmiproj_append", LOCAL_ONLY_TOOLS)
        self.assertFalse(_tool_needs_desktop_bridge("itp_hmiproj_append", {}))
        schema = tool["inputSchema"]
        self.assertEqual(schema["required"], ["action", "base_project", "out_dir"])
        self.assertEqual(schema["properties"]["action"]["enum"], ["screen", "widgets"])
        self.assertIn("screen", schema["properties"])
        self.assertIn("widgets", schema["properties"])
        self.assertIn("target", schema["properties"])
        self.assertIn("tag_bindings", schema["properties"])
        self.assertIn("bindings", schema["properties"])

    def test_unknown_action_is_an_mcp_error(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        response = dispatcher.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "itp_hmiproj_append",
                    "arguments": {
                        "action": "bogus",
                        "base_project": "missing.hmiproj",
                        "out_dir": "out",
                    },
                },
            }
        )
        assert response is not None
        self.assertTrue(response["result"]["isError"])
        message = json.loads(response["result"]["content"][0]["text"])["error"]
        self.assertIn("unsupported action", message)

    def test_dispatch_forwards_arguments(self) -> None:
        dispatcher = MCPDispatcher(controller=_fake_controller())
        with mock.patch(
            "itpeasy.mcp_server.server.append_hmiproj_spec",
            return_value={"ok": True},
        ) as forwarded:
            response = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_hmiproj_append",
                        "arguments": {
                            "action": "screen",
                            "base_project": "base.hmiproj",
                            "out_dir": "out",
                            "screen": {"screen_name": "S", "widgets": []},
                            "tag_bindings": [{"widget": "w", "tag": "t"}],
                            "project_name": "renamed",
                            "force": True,
                        },
                    },
                }
            )
        assert response is not None
        self.assertFalse(response["result"]["isError"])
        forwarded.assert_called_once()
        args, kwargs = forwarded.call_args
        self.assertEqual(args, ("base.hmiproj", "out"))
        self.assertEqual(kwargs["action"], "screen")
        self.assertEqual(kwargs["project_name"], "renamed")
        self.assertTrue(kwargs["force"])


if __name__ == "__main__":
    unittest.main()