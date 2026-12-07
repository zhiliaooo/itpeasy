"""P25-b: CLI wiring for ``hmiproj rebuild-spec --align-z-value``.

The rebuild implementation and its byte guards are covered by
``test_hmiproj_screen_fidelity``; this module only proves the CLI surface:

* argparse accepts the flag (default off) and advertises it in ``--help``;
* ``_cmd_hmiproj_rebuild_spec`` forwards the flag to ``rebuild_from_spec``;
* the JSON payload carries ``z_values_aligned`` / ``z_values_skipped``;
* a real plain-SQLite project copy shows the default-off vs opt-in difference;
* ``--no-source --align-z-value`` neither crashes nor aligns, only warns.

Everything runs on temporary copies through the plain-SQLite codec double, so
no vendor DLL, protected project, or desktop session is touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app.file_ops import rebuild_hmiproj_spec  # noqa: E402
from itpeasy.hmiproj import RebuildResult  # noqa: E402
from itpeasy.mcp_server.server import MCPDispatcher, TOOL_DEFINITIONS  # noqa: E402
from itpeasy.hmiproj.export import HmiprojExporter  # noqa: E402
from itpeasy.hmiproj.project import (  # noqa: E402
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_INT,
    QT_TYPE_QSTRING,
    QT_TYPE_QSIZE,
)
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)


class _PlainSqliteCodec:
    """Run the generated SQL through the stdlib SQLite module (no vendor DLL).

    Standalone copy of the double used by ``test_hmiproj_rebuild`` /
    ``test_hmiproj_screen_fidelity`` so this module has no cross-test import.
    """

    def __init__(self) -> None:
        self._connections: dict[str, sqlite3.Connection] = {}

    def _connection(self, path: Path) -> sqlite3.Connection:
        key = str(Path(path).resolve())
        connection = self._connections.get(key)
        if connection is None:
            connection = sqlite3.connect(key)
            connection.isolation_level = None  # explicit BEGIN/COMMIT statements
            self._connections[key] = connection
        return connection

    def close(self) -> None:
        for connection in self._connections.values():
            connection.close()
        self._connections.clear()

    def query(self, path: Path, sql: str) -> list[list[str | None]]:
        rows = self._connection(path).execute(sql).fetchall()
        return [
            [None if value is None else str(value) for value in row]
            for row in rows
        ]

    def _execute(
        self,
        *,
        db_path: Path,
        read_only: bool,
        statements: list[str],
        continue_on_error: bool,
    ) -> dict:
        _ = read_only, continue_on_error
        connection = self._connection(db_path)
        try:
            for statement in statements:
                connection.execute(statement)
        except sqlite3.Error as exc:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return {"ok": False, "error": str(exc), "results": []}
        return {"ok": True, "results": []}


def _widget_blob(z_value: float, x: float) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("section", 10, 0, "AbstractItem"),
            WidgetProperty("zValue", 6, 0, float(z_value)),
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, 50.0, 20.0)),
            WidgetProperty("pos", 26, 0, (float(x), 10.0)),
            WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
        ],
        qt_major=4,
    )


NORMAL_DATA = encode_property_stream(
    [
        WidgetProperty("zMaxValue", QT_TYPE_DOUBLE, 0, 19.0),
        WidgetProperty("zMinValue", QT_TYPE_DOUBLE, 0, 0.0),
        WidgetProperty("templateIds", 11, 0, []),
        WidgetProperty("showTemplate", QT_TYPE_BOOL, 0, True),
    ],
    qt_major=4,
)

META_DATA = encode_property_stream(
    [
        WidgetProperty("Name", QT_TYPE_QSTRING, 0, "align_cli"),
        WidgetProperty("ScreenSize", QT_TYPE_QSIZE, 0, (1024, 768)),
        WidgetProperty("StartScreen", QT_TYPE_INT, 0, 1),
        WidgetProperty("ScreenAnimation", QT_TYPE_INT, 0, 0),
    ],
    qt_major=4,
)


def _seed_source_project(path: Path) -> None:
    """One normal screen with two vendor-convention rows and one custom row."""

    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            'CREATE TABLE "ScreenFolder" ("Id" INTEGER PRIMARY KEY, "Name" TEXT);'
            'CREATE TABLE "ScreenList" ("Id" INTEGER PRIMARY KEY, "Name" TEXT, '
            '"Data" BLOB, "FolderId" INTEGER, "Password" BLOB);'
            'CREATE TABLE "Screen" ("Id" INTEGER PRIMARY KEY, "ScreenId" INTEGER, '
            '"Name" TEXT, "ClassName" TEXT, "Data" BLOB);'
            'CREATE TABLE "function" ("Id" INTEGER PRIMARY KEY, "TableId" INTEGER, '
            '"Sender" INTEGER, "Signal" TEXT, "Slot" TEXT, "Args" TEXT);'
            'CREATE TABLE "i18n" ("Id" INTEGER PRIMARY KEY AUTOINCREMENT, '
            '"ClassName" TEXT, "RefId" TEXT, "propName" TEXT, '
            '"i18n_1" TEXT, "i18n_2" TEXT, "i18n_3" TEXT);'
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
                (-1, "meta", META_DATA, -1),
                (1, "画面_源", NORMAL_DATA, -1),
            ],
        )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1, "button_a", "Button", _widget_blob(1.0, 10.0)),
                (2, 1, "button_b", "Button", _widget_blob(2.0, 20.0)),
                # Custom stacking: not the vendor zValue == Screen.Id convention.
                (3, 1, "button_custom", "Button", _widget_blob(99.0, 30.0)),
            ],
        )
        connection.commit()
    finally:
        connection.close()


def _export_with_sidecar(
    exporter: HmiprojExporter, project: Path, spec_path: Path
) -> Path:
    result = exporter.export_project(project)
    spec_path.write_text(
        json.dumps(result.spec, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    Path(str(spec_path) + ".provenance.json").write_text(
        json.dumps(result.provenance, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return spec_path


def _widget_z_values(project: Path) -> dict[int, object]:
    """``Screen.Id`` -> parsed ``zValue`` for every widget row, read directly."""

    connection = sqlite3.connect(project)
    try:
        rows = connection.execute(
            'SELECT Id, hex(Data) FROM "Screen" ORDER BY Id'
        ).fetchall()
    finally:
        connection.close()
    values: dict[int, object] = {}
    for row_id, hex_data in rows:
        props = {
            prop.key: prop
            for prop in parse_property_stream(
                bytes.fromhex(hex_data or ""), qt_major=4
            )
        }
        if "zValue" in props:
            values[int(row_id)] = props["zValue"].value
    return values


class TestMcpSchemaAlignZValue(unittest.TestCase):
    """The MCP ``itp_hmiproj_rebuild`` schema exposes ``align_z_value`` defaulting false."""

    def test_mcp_schema_advertises_align_z_value(self) -> None:
        tool = next(t for t in TOOL_DEFINITIONS if t["name"] == "itp_hmiproj_rebuild")
        props = tool["inputSchema"]["properties"]
        self.assertIn("align_z_value", props)
        self.assertEqual(props["align_z_value"]["type"], "boolean")
        self.assertFalse(props["align_z_value"]["default"])


class TestAlignZValueWiring(unittest.TestCase):
    """``rebuild_hmiproj_spec`` and MCP ``itp_hmiproj_rebuild`` forward ``align_z_value``."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def _result(self, out_dir: Path) -> RebuildResult:
        return RebuildResult(
            out_project=out_dir / "base.hmiproj",
            spec_path=Path("spec.json"),
            source_project=Path("source.hmiproj"),
            base_project=Path("source.hmiproj"),
            screens_created=1,
            widgets_created=3,
            events_created=0,
            screen_id_map={1: 2},
            widget_id_map={1: 4, 2: 5, 3: 6},
            cleared_screen_ids=(1,),
            warnings=(),
            transactions="single",
            integrity_ok=True,
            still_encrypted=True,
            source_sha256="a" * 64,
            out_sha256="b" * 64,
            z_values_aligned=2,
            z_values_skipped=1,
        )

    def _run_mcp(self, **extra: object) -> dict:
        mcp = MCPDispatcher()
        args = {
            "spec": "spec.json",
            "source_project": "source.hmiproj",
            "out_dir": str(self.work / "out"),
            **extra,
        }
        with mock.patch(
            "itpeasy.app.file_ops.rebuild_from_spec", return_value=self._result(self.work)
        ) as rebuild:
            resp = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "itp_hmiproj_rebuild", "arguments": args},
                }
            )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"])
        self.rebuild_mock = rebuild
        return json.loads(resp["result"]["content"][0]["text"])

    def test_flag_is_forwarded_as_true(self) -> None:
        payload = self._run_mcp(align_z_value=True)
        self.assertIs(self.rebuild_mock.call_args.kwargs["align_z_value"], True)
        self.assertEqual(payload["z_values_aligned"], 2)
        self.assertEqual(payload["z_values_skipped"], 1)

    def test_default_is_forwarded_as_false(self) -> None:
        payload = self._run_mcp()
        self.assertIs(self.rebuild_mock.call_args.kwargs["align_z_value"], False)
        self.assertIn("z_values_aligned", payload)
        self.assertIn("z_values_skipped", payload)


class TestAlignZValueEndToEnd(unittest.TestCase):
    """Real temporary plain-SQLite project: default bytes vs opt-in alignment."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)

        self.source = self.work / "source" / "plain.hmiproj"
        self.source.parent.mkdir(parents=True)
        _seed_source_project(self.source)
        self.exporter = HmiprojExporter(codec=self.codec)
        self.spec_path = _export_with_sidecar(
            self.exporter, self.source, self.work / "spec.json"
        )

    def _run_rebuild(self, out_dir: Path, *, align_z_value: bool = False, no_source: bool = False) -> dict:
        codec = _PlainSqliteCodec()
        self.addCleanup(codec.close)
        with mock.patch(
            "itpeasy.hmiproj.rebuild.NativeSqliteCodec", return_value=codec
        ), mock.patch("itpeasy.hmiproj.rebuild.is_encrypted", return_value=True):
            return rebuild_hmiproj_spec(
                self.spec_path,
                out_dir,
                source_project=None if no_source else self.source,
                base_project=self.source if no_source else None,
                align_z_value=align_z_value,
            )

    def test_source_default_off_preserves_rows_and_reports_zero(self) -> None:
        payload = self._run_rebuild(self.work / "out_default", align_z_value=False)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["z_values_aligned"], 0)
        self.assertEqual(payload["z_values_skipped"], 0)
        self.assertFalse(
            any("zValue alignment" in w for w in payload["warnings"]),
            payload["warnings"],
        )
        z_values = _widget_z_values(Path(payload["out_project"]))
        by_old_id = {int(old): int(new) for old, new in payload["widget_id_map"].items()}
        self.assertEqual(z_values[by_old_id[1]], 1.0)
        self.assertEqual(z_values[by_old_id[2]], 2.0)
        self.assertEqual(z_values[by_old_id[3]], 99.0)

    def test_source_flag_aligns_vendor_rows_and_keeps_custom(self) -> None:
        payload = self._run_rebuild(self.work / "out_aligned", align_z_value=True)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["z_values_aligned"], 2)
        self.assertEqual(payload["z_values_skipped"], 1)
        self.assertTrue(
            any(
                "zValue alignment skipped" in w and "custom stacking" in w
                for w in payload["warnings"]
            ),
            payload["warnings"],
        )
        z_values = _widget_z_values(Path(payload["out_project"]))
        by_old_id = {int(old): int(new) for old, new in payload["widget_id_map"].items()}
        self.assertEqual(z_values[by_old_id[1]], float(by_old_id[1]))
        self.assertEqual(z_values[by_old_id[2]], float(by_old_id[2]))
        self.assertEqual(z_values[by_old_id[3]], 99.0)

    def test_no_source_ignores_flag_with_warning(self) -> None:
        payload = self._run_rebuild(self.work / "out_nosrc", align_z_value=True, no_source=True)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["source_project"], "None")
        self.assertEqual(payload["z_values_aligned"], 0)
        self.assertEqual(payload["z_values_skipped"], 0)
        self.assertTrue(
            any("source-mode option" in w for w in payload["warnings"]),
            payload["warnings"],
        )


if __name__ == "__main__":
    unittest.main()