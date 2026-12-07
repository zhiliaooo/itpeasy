"""Phase 24 screen fidelity: z bounds, opt-in zValue alignment, project canvas.

These tests use the plain-SQLite codec double from ``test_hmiproj_rebuild`` so
they run without the vendor 32-bit DLL.  They cover:

* export carriers for ``zMaxValue``/``zMinValue``, popup ``isModal``,
  ``ScreenAnimation`` and the raw ``i18nFonts`` byte array;
* source-mode rebuild write-back and the pre-Phase-24 behaviour when a spec
  lacks the new keys;
* the explicit ``align_z_value`` opt-in (default off, custom stacking kept);
* ``--no-source`` project-canvas (``ScreenSize``) write-back and its
  degradation warnings;
* ``compare_specs`` diagnostics for the new fields.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.hmiproj import rebuild_from_spec  # noqa: E402
from itpeasy.hmiproj.export import HmiprojExporter  # noqa: E402
from itpeasy.hmiproj.rebuild import (  # noqa: E402
    PROJECT_SCREEN_SIZE_KEY,
    SCREEN_ANIMATION_KEY,
    SCREEN_I18N_FONTS_KEY,
    SCREEN_IS_MODAL_KEY,
    SCREEN_Z_MAX_KEY,
    SCREEN_Z_MIN_KEY,
    compare_specs,
)
from itpeasy.hmiproj.project import (  # noqa: E402
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_INT,
    QT_TYPE_QBYTEARRAY,
    QT_TYPE_QSTRING,
    QT_TYPE_QSIZE,
)
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)


class _PlainSqliteCodec:
    """Test double running the generated SQL through the stdlib SQLite module.

    Standalone copy of the double used by ``test_hmiproj_rebuild`` so this
    module imports without relying on another test module's package context.
    The vendor bridge returns every value as text; this stub does the same.
    """

    def __init__(self) -> None:
        self._connections: dict[str, sqlite3.Connection] = {}
        self.write_calls: list[list[str]] = []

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
        self.write_calls.append(list(statements))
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


def _export_with_sidecar(
    exporter: HmiprojExporter, project: Path, spec_path: Path
) -> Path:
    """Write an ``export-spec`` JSON plus its provenance side-car."""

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

I18N_FONTS_BLOB = bytes.fromhex("000000010000000c006900310038006e005f003200")
OTHER_I18N_FONTS_BLOB = bytes.fromhex("000000010000000c006900310038006e005f003300")
SOURCE_Z_MAX = 19.0
SOURCE_Z_MIN = 0.0
SOURCE_ANIMATION = 6
SOURCE_MODAL = True
SOURCE_TITLE = "源弹窗标题"


def _widget_blob(z_value: float, x: float) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("section", 10, 0, "AbstractItem"),
            WidgetProperty(
                "transform", 81, 0, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
            ),
            WidgetProperty("zValue", 6, 0, float(z_value)),
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, 50.0, 20.0)),
            WidgetProperty("pos", 26, 0, (float(x), 10.0)),
            WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
        ],
        qt_major=4,
    )


NORMAL_DATA = encode_property_stream(
    [
        WidgetProperty(SCREEN_Z_MAX_KEY, QT_TYPE_DOUBLE, 0, SOURCE_Z_MAX),
        WidgetProperty(SCREEN_Z_MIN_KEY, QT_TYPE_DOUBLE, 0, SOURCE_Z_MIN),
        WidgetProperty("templateIds", 11, 0, []),
        WidgetProperty("showTemplate", QT_TYPE_BOOL, 0, True),
        WidgetProperty(SCREEN_ANIMATION_KEY, QT_TYPE_INT, 0, SOURCE_ANIMATION),
        WidgetProperty(SCREEN_I18N_FONTS_KEY, QT_TYPE_QBYTEARRAY, 0, I18N_FONTS_BLOB),
    ],
    qt_major=4,
)

POPUP_DATA = encode_property_stream(
    [
        WidgetProperty(SCREEN_Z_MAX_KEY, QT_TYPE_DOUBLE, 0, 7.0),
        WidgetProperty(SCREEN_Z_MIN_KEY, QT_TYPE_DOUBLE, 0, 0.0),
        WidgetProperty("sceneRect", 20, 0, (0.0, 0.0, 480.0, 300.0)),
        WidgetProperty(SCREEN_IS_MODAL_KEY, QT_TYPE_BOOL, 0, SOURCE_MODAL),
        WidgetProperty("title", QT_TYPE_QSTRING, 0, SOURCE_TITLE),
    ],
    qt_major=4,
)


def _metadata_data(include_screen_size: bool = True) -> bytes:
    props = [
        WidgetProperty("Name", QT_TYPE_QSTRING, 0, "fidelity"),
        WidgetProperty("StartScreen", QT_TYPE_INT, 0, 1),
        WidgetProperty("ScreenAnimation", QT_TYPE_INT, 0, 0),
    ]
    if include_screen_size:
        props.insert(1, WidgetProperty("ScreenSize", QT_TYPE_QSIZE, 0, (1024, 768)))
    return encode_property_stream(props, qt_major=4)


def _seed_fidelity_project(
    path: Path, *, include_screen_size: bool = True, include_metadata: bool = True
) -> None:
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
        screen_rows = [
            (1, "画面_源", NORMAL_DATA, -1),
            (2, "弹窗_源", POPUP_DATA, 1),
        ]
        if include_metadata:
            screen_rows.insert(0, (-1, "meta", _metadata_data(include_screen_size), -1))
        connection.executemany(
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
            "VALUES (?, ?, ?, ?, NULL)",
            screen_rows,
        )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1, "button_a", "Button", _widget_blob(1.0, 10.0)),
                (2, 1, "button_b", "Button", _widget_blob(2.0, 20.0)),
                # Custom stacking: zValue does not follow the Screen.Id.
                (3, 1, "button_custom", "Button", _widget_blob(99.0, 30.0)),
            ],
        )
        connection.commit()
    finally:
        connection.close()


def _hex_of(path: Path, sql: str) -> str | None:
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(sql).fetchone()
        return None if row is None else row[0]
    finally:
        connection.close()


def _props(blob: bytes) -> dict[str, WidgetProperty]:
    return {
        prop.key: prop for prop in parse_property_stream(blob, qt_major=4)
    }


class TestScreenSpecCarriers(unittest.TestCase):
    """Model-level carrier shape and old-JSON compatibility."""

    def _base(self) -> dict:
        return {
            "widgets": [],
            "screen_name": "画面",
            "screen_kind": "normal",
        }

    def test_absent_keys_parse_to_none_and_serialize(self) -> None:
        spec = ScreenSpec.from_dict(self._base())
        self.assertIsNone(spec.z_max_value)
        self.assertIsNone(spec.z_min_value)
        self.assertIsNone(spec.is_modal)
        self.assertIsNone(spec.screen_animation)
        self.assertIsNone(spec.i18n_fonts_hex)
        payload = spec.to_dict()
        for key in (
            "z_max_value",
            "z_min_value",
            "is_modal",
            "screen_animation",
            "i18n_fonts_hex",
        ):
            self.assertIn(key, payload)
            self.assertIsNone(payload[key])

    def test_values_roundtrip_through_dict(self) -> None:
        payload = {
            **self._base(),
            "z_max_value": 19,
            "z_min_value": 0.5,
            "is_modal": False,
            "screen_animation": 6,
            "i18n_fonts_hex": "00ff",
        }
        spec = ScreenSpec.from_dict(payload)
        self.assertEqual(spec.z_max_value, 19.0)
        self.assertEqual(spec.z_min_value, 0.5)
        self.assertIs(spec.is_modal, False)
        self.assertEqual(spec.screen_animation, 6)
        self.assertEqual(spec.i18n_fonts_hex, "00ff")
        self.assertEqual(ScreenSpec.from_dict(spec.to_dict()), spec)

    def test_invalid_types_raise(self) -> None:
        cases = {
            "z_max_value": "19",
            "z_min_value": True,
            "is_modal": "false",
            "screen_animation": 6.0,
            "i18n_fonts_hex": 12,
        }
        for key, value in cases.items():
            with self.assertRaises(ValueError, msg=key):
                ScreenSpec.from_dict({**self._base(), key: value})


class TestScreenFidelityRoundtrip(unittest.TestCase):
    """Export -> rebuild -> re-export for the Phase 24 screen properties."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)
        self.source = self.work / "fidelity_base" / "plain.hmiproj"
        self.source.parent.mkdir(parents=True)
        _seed_fidelity_project(self.source)
        self.exporter = HmiprojExporter(codec=self.codec)
        self.spec_path = _export_with_sidecar(
            self.exporter, self.source, self.work / "fidelity_spec.json"
        )
        self.spec = json.loads(self.spec_path.read_text(encoding="utf-8"))

    def _entry(self, spec: dict, screen_id: int) -> dict:
        for collection in ("screens", "templates", "popups"):
            for entry in spec.get(collection) or []:
                if int(entry.get("screen_id", -999)) == screen_id:
                    return entry
        raise AssertionError(f"screen {screen_id} not exported")

    def _rebuild(self, label: str, **kwargs):
        return rebuild_from_spec(
            self.spec_path,
            self.source,
            self.work / label / "plain",
            codec=self.codec,
            **kwargs,
        )

    def _screen_data(self, project: Path, screen_list_id: int) -> bytes:
        rows = self.codec.query(
            project,
            f'SELECT hex(Data) FROM "ScreenList" WHERE Id = {int(screen_list_id)}',
        )
        return bytes.fromhex(rows[0][0] or "")

    def _write_spec(self, name: str, spec: dict) -> Path:
        path = self.work / name
        path.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    def test_export_carries_new_screen_properties(self) -> None:
        normal = self._entry(self.spec, 1)
        self.assertEqual(normal["z_max_value"], SOURCE_Z_MAX)
        self.assertEqual(normal["z_min_value"], SOURCE_Z_MIN)
        self.assertEqual(normal["screen_animation"], SOURCE_ANIMATION)
        self.assertEqual(normal["i18n_fonts_hex"], I18N_FONTS_BLOB.hex())
        self.assertEqual(
            self.spec["canvas"], {"width": 1024.0, "height": 768.0}
        )

        popup = self._entry(self.spec, 2)
        self.assertIs(popup["is_modal"], SOURCE_MODAL)
        self.assertEqual(popup["z_max_value"], 7.0)
        self.assertEqual(popup["z_min_value"], 0.0)
        self.assertEqual(popup["title"], SOURCE_TITLE)
        dropped = self.exporter.export_project(self.source).dropped_screen_properties
        self.assertNotIn(SCREEN_IS_MODAL_KEY, dropped)

    def test_source_rebuild_writes_modified_values_and_reexports(self) -> None:
        normal = self._entry(self.spec, 1)
        normal["z_max_value"] = 20.5
        normal["z_min_value"] = -1.5
        normal["screen_animation"] = 3
        normal["i18n_fonts_hex"] = OTHER_I18N_FONTS_BLOB.hex()
        popup = self._entry(self.spec, 2)
        popup["is_modal"] = False
        popup["z_max_value"] = 9.0
        popup["screen_animation"] = 1
        self._write_spec("fidelity_modified_spec.json", self.spec)
        modified_path = self.work / "fidelity_modified_spec.json"
        Path(str(modified_path) + ".provenance.json").write_text(
            Path(str(self.spec_path) + ".provenance.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )

        result = rebuild_from_spec(
            modified_path,
            self.source,
            self.work / "modified_out" / "plain",
            codec=self.codec,
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.z_values_aligned, 0)
        report = result.screen_properties
        self.assertEqual(report[SCREEN_Z_MAX_KEY]["written"], 2)
        self.assertEqual(report[SCREEN_Z_MIN_KEY]["written"], 2)
        self.assertEqual(report[SCREEN_ANIMATION_KEY]["written"], 2)
        self.assertEqual(report[SCREEN_I18N_FONTS_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_IS_MODAL_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_Z_MAX_KEY]["failed"], 0)
        self.assertEqual(
            [w for w in result.warnings if "was not written" in w], []
        )

        new_normal_id = result.screen_id_map[1]
        normal_props = _props(self._screen_data(result.out_project, new_normal_id))
        self.assertEqual(normal_props[SCREEN_Z_MAX_KEY].value, 20.5)
        self.assertEqual(normal_props[SCREEN_Z_MAX_KEY].qtype, QT_TYPE_DOUBLE)
        self.assertEqual(normal_props[SCREEN_Z_MIN_KEY].value, -1.5)
        self.assertEqual(normal_props[SCREEN_ANIMATION_KEY].value, 3)
        self.assertEqual(normal_props[SCREEN_ANIMATION_KEY].qtype, QT_TYPE_INT)
        self.assertEqual(
            normal_props[SCREEN_I18N_FONTS_KEY].value, OTHER_I18N_FONTS_BLOB
        )
        self.assertEqual(
            normal_props[SCREEN_I18N_FONTS_KEY].qtype, QT_TYPE_QBYTEARRAY
        )
        # Pre-existing keys keep their source semantics/bytes.
        self.assertEqual(normal_props["templateIds"].value, [])
        self.assertIs(normal_props["showTemplate"].value, True)

        new_popup_id = result.screen_id_map[2]
        popup_props = _props(self._screen_data(result.out_project, new_popup_id))
        self.assertIs(popup_props[SCREEN_IS_MODAL_KEY].value, False)
        self.assertEqual(popup_props[SCREEN_IS_MODAL_KEY].qtype, QT_TYPE_BOOL)
        self.assertEqual(popup_props[SCREEN_Z_MAX_KEY].value, 9.0)
        self.assertEqual(popup_props[SCREEN_ANIMATION_KEY].value, 1)

        reexport = self.exporter.export_project(result.out_project).spec
        comparison = compare_specs(self.spec, reexport)
        self.assertTrue(comparison["equivalent"], comparison["differences"])

    def test_old_spec_without_new_keys_keeps_pre_phase24_bytes(self) -> None:
        for collection in ("screens", "templates", "popups"):
            for entry in self.spec.get(collection) or []:
                for key in (
                    "z_max_value",
                    "z_min_value",
                    "is_modal",
                    "screen_animation",
                    "i18n_fonts_hex",
                ):
                    entry.pop(key, None)
        old_spec_path = self._write_spec("fidelity_old_spec.json", self.spec)
        Path(str(old_spec_path) + ".provenance.json").write_text(
            Path(str(self.spec_path) + ".provenance.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )

        result = rebuild_from_spec(
            old_spec_path,
            self.source,
            self.work / "old_out" / "plain",
            codec=self.codec,
        )
        report = result.screen_properties
        for key in (
            SCREEN_Z_MAX_KEY,
            SCREEN_Z_MIN_KEY,
            SCREEN_ANIMATION_KEY,
            SCREEN_I18N_FONTS_KEY,
            SCREEN_IS_MODAL_KEY,
        ):
            self.assertEqual(report[key]["written"], 0, key)

        new_normal_id = result.screen_id_map[1]
        normal_blob = self._screen_data(result.out_project, new_normal_id)
        # Old behaviour: the source 19.0/6/fonts were not written; the
        # minimal normal stream is exactly what pre-P24 produced.
        from itpeasy.hmiproj.project import build_minimal_screen_data

        self.assertEqual(
            normal_blob, build_minimal_screen_data("normal", "画面_源", qt_major=4)
        )
        normal_props = _props(normal_blob)
        self.assertEqual(normal_props[SCREEN_Z_MAX_KEY].value, 1.0)
        self.assertNotIn(SCREEN_ANIMATION_KEY, normal_props)
        self.assertNotIn(SCREEN_I18N_FONTS_KEY, normal_props)

        # Popup: the P22 title carrier still works, but the source isModal=True
        # was not guessed back (the minimal popup keeps False).
        new_popup_id = result.screen_id_map[2]
        popup_props = _props(self._screen_data(result.out_project, new_popup_id))
        self.assertIs(popup_props[SCREEN_IS_MODAL_KEY].value, False)
        self.assertEqual(popup_props["title"].value, SOURCE_TITLE)

    def test_align_z_value_default_off_preserves_source_bytes(self) -> None:
        result = self._rebuild("align_default")
        rows = {
            int(row[0]): bytes.fromhex(row[1] or "")
            for row in self.codec.query(
                result.out_project,
                'SELECT Id, hex(Data) FROM "Screen" ORDER BY Id',
            )
        }
        source_rows = {
            int(row[0]): bytes.fromhex(row[1] or "")
            for row in self.codec.query(
                self.source, 'SELECT Id, hex(Data) FROM "Screen" ORDER BY Id'
            )
        }
        self.assertEqual(result.z_values_aligned, 0)
        self.assertEqual(result.z_values_skipped, 0)
        for old_id, z_value in ((1, 1.0), (2, 2.0), (3, 99.0)):
            new_id = result.widget_id_map[old_id]
            self.assertEqual(rows[new_id], source_rows[old_id], old_id)
            self.assertEqual(_props(rows[new_id])["zValue"].value, z_value)

    def test_align_z_value_opt_in_restores_vendor_invariant(self) -> None:
        result = self._rebuild("align_on", align_z_value=True)
        self.assertEqual(result.z_values_aligned, 2)
        self.assertEqual(result.z_values_skipped, 1)
        self.assertTrue(
            any("custom stacking" in w for w in result.warnings), result.warnings
        )
        for old_id in (1, 2):
            new_id = result.widget_id_map[old_id]
            blob = self._screen_data_for_widget(result.out_project, new_id)
            self.assertEqual(_props(blob)["zValue"].value, float(new_id))
        custom_new_id = result.widget_id_map[3]
        custom_blob = self._screen_data_for_widget(
            result.out_project, custom_new_id
        )
        self.assertEqual(_props(custom_blob)["zValue"].value, 99.0)

    def _screen_data_for_widget(self, project: Path, widget_id: int) -> bytes:
        rows = self.codec.query(
            project, f'SELECT hex(Data) FROM "Screen" WHERE Id = {int(widget_id)}'
        )
        return bytes.fromhex(rows[0][0] or "")

    def test_align_z_value_in_no_source_is_ignored_with_warning(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        nosrc_spec = self._write_spec("fidelity_nosrc_spec.json", spec)
        result = rebuild_from_spec(
            nosrc_spec,
            None,
            self.work / "align_nosrc_out" / "plain",
            base_project=self.source,
            codec=self.codec,
            align_z_value=True,
        )
        self.assertEqual(result.z_values_aligned, 0)
        self.assertTrue(
            any("source-mode option" in w for w in result.warnings),
            result.warnings,
        )
        first_new = int(
            self.codec.query(
                result.out_project, 'SELECT Id FROM "Screen" ORDER BY Id LIMIT 1'
            )[0][0]
        )
        blob = self._screen_data_for_widget(result.out_project, first_new)
        self.assertEqual(_props(blob)["zValue"].value, float(first_new))

    def test_no_source_project_canvas_writeback(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.0, "height": 600.0}
        nosrc_spec = self._write_spec("fidelity_canvas_spec.json", spec)
        result = rebuild_from_spec(
            nosrc_spec,
            None,
            self.work / "canvas_out" / "plain",
            base_project=self.source,
            codec=self.codec,
        )
        self.assertEqual(
            result.screen_properties[PROJECT_SCREEN_SIZE_KEY]["written"], 1
        )
        metadata = _props(self._screen_data(result.out_project, -1))
        self.assertEqual(metadata[PROJECT_SCREEN_SIZE_KEY].value, (800, 600))
        self.assertEqual(
            metadata[PROJECT_SCREEN_SIZE_KEY].qtype, QT_TYPE_QSIZE
        )
        self.assertEqual(
            _props(self._screen_data(self.source, -1))[PROJECT_SCREEN_SIZE_KEY].value,
            (1024, 768),
            "source project must stay untouched",
        )
        self.assertEqual(result.transactions, "single")
        self.assertEqual(len(self.codec.write_calls), 1)
        self.assertEqual(self.codec.write_calls[0][0], "BEGIN")
        self.assertEqual(self.codec.write_calls[0][-1], "COMMIT")

    def test_source_mode_keeps_metadata_canvas(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.0, "height": 600.0}
        source_spec = self._write_spec("fidelity_source_canvas_spec.json", spec)
        Path(str(source_spec) + ".provenance.json").write_text(
            Path(str(self.spec_path) + ".provenance.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            source_spec,
            self.source,
            self.work / "source_canvas_out" / "plain",
            codec=self.codec,
        )
        self.assertNotIn(PROJECT_SCREEN_SIZE_KEY, result.screen_properties)
        self.assertEqual(
            _props(self._screen_data(result.out_project, -1))[
                PROJECT_SCREEN_SIZE_KEY
            ].value,
            (1024, 768),
        )

    def test_project_canvas_writeback_per_operation_mode(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.0, "height": 600.0}
        nosrc_spec = self._write_spec("fidelity_canvas_legacy_spec.json", spec)
        result = rebuild_from_spec(
            nosrc_spec,
            None,
            self.work / "canvas_legacy_out" / "plain",
            base_project=self.source,
            codec=self.codec,
            transaction_mode="per-operation",
        )
        self.assertEqual(result.transactions, "per-operation")
        self.assertEqual(
            result.screen_properties[PROJECT_SCREEN_SIZE_KEY]["written"], 1
        )
        metadata = _props(self._screen_data(result.out_project, -1))
        self.assertEqual(metadata[PROJECT_SCREEN_SIZE_KEY].value, (800, 600))
        self.assertGreater(len(self.codec.write_calls), 1)

    def test_missing_screen_size_warns_without_appending(self) -> None:
        base = self.work / "fidelity_no_size" / "plain.hmiproj"
        base.parent.mkdir(parents=True)
        _seed_fidelity_project(base, include_screen_size=False)
        metadata_before = _hex_of(
            base, 'SELECT hex(Data) FROM "ScreenList" WHERE Id = -1'
        )
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.0, "height": 600.0}
        nosrc_spec = self._write_spec("fidelity_no_size_spec.json", spec)
        result = rebuild_from_spec(
            nosrc_spec,
            None,
            self.work / "no_size_out" / "plain",
            base_project=base,
            codec=self.codec,
        )
        report = result.screen_properties[PROJECT_SCREEN_SIZE_KEY]
        self.assertEqual(report["written"], 0)
        self.assertEqual(report["failed"], 1)
        self.assertTrue(
            any("no ScreenSize property" in w for w in result.warnings),
            result.warnings,
        )
        # Only StartScreen is retargeted (the rebuild moves it to the new id);
        # the property set must not gain a guessed ScreenSize.
        before_keys = list(_props(bytes.fromhex(metadata_before or "")))
        after_keys = list(_props(self._screen_data(result.out_project, -1)))
        self.assertEqual(
            before_keys,
            after_keys,
            "a missing ScreenSize must not be appended by guess",
        )
        self.assertNotIn(
            PROJECT_SCREEN_SIZE_KEY, after_keys
        )

    def test_wrong_screen_size_qtype_warns_without_writing(self) -> None:
        base = self.work / "fidelity_bad_size" / "plain.hmiproj"
        base.parent.mkdir(parents=True)
        _seed_fidelity_project(base)
        # Replace the metadata ScreenSize with the wrong qtype (QRectF).
        connection = sqlite3.connect(base)
        try:
            metadata = encode_property_stream(
                [
                    WidgetProperty("Name", QT_TYPE_QSTRING, 0, "fidelity"),
                    WidgetProperty("ScreenSize", 20, 0, (0.0, 0.0, 1024.0, 768.0)),
                    WidgetProperty("StartScreen", QT_TYPE_INT, 0, 1),
                ],
                qt_major=4,
            )
            connection.execute(
                'UPDATE "ScreenList" SET "Data" = ? WHERE "Id" = -1',
                (metadata,),
            )
            connection.commit()
        finally:
            connection.close()
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.0, "height": 600.0}
        spec_path = self._write_spec("fidelity_bad_size_spec.json", spec)
        result = rebuild_from_spec(
            spec_path,
            None,
            self.work / "bad_size_out" / "plain",
            base_project=base,
            codec=self.codec,
        )
        report = result.screen_properties[PROJECT_SCREEN_SIZE_KEY]
        self.assertEqual(report["written"], 0)
        self.assertEqual(report["failed"], 1)
        self.assertTrue(
            any(
                "expected 21" in w and PROJECT_SCREEN_SIZE_KEY in w
                for w in result.warnings
            ),
            result.warnings,
        )
        props = _props(self._screen_data(result.out_project, -1))
        self.assertEqual(props[PROJECT_SCREEN_SIZE_KEY].qtype, 20)
        self.assertEqual(
            props[PROJECT_SCREEN_SIZE_KEY].value, (0.0, 0.0, 1024.0, 768.0)
        )

    def test_non_integral_canvas_is_skipped(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec["canvas"] = {"width": 800.5, "height": 600.0}
        nosrc_spec = self._write_spec("fidelity_frac_canvas_spec.json", spec)
        result = rebuild_from_spec(
            nosrc_spec,
            None,
            self.work / "frac_canvas_out" / "plain",
            base_project=self.source,
            codec=self.codec,
        )
        report = result.screen_properties[PROJECT_SCREEN_SIZE_KEY]
        self.assertEqual(report["written"], 0)
        self.assertEqual(report["skipped"], 1)
        self.assertTrue(
            any("not integral" in reason for reason in report["skip_reasons"])
        )
        self.assertEqual(
            _props(self._screen_data(result.out_project, -1))[
                PROJECT_SCREEN_SIZE_KEY
            ].value,
            (1024, 768),
        )

    def test_no_source_warns_about_row_order_not_z_order(self) -> None:
        result = rebuild_from_spec(
            self.spec_path,
            None,
            self.work / "order_warning_out" / "plain",
            base_project=self.source,
            codec=self.codec,
        )
        order_warnings = [
            w for w in result.warnings if "row order" in w and "Z order" in w
        ]
        self.assertEqual(len(order_warnings), 1, result.warnings)

    def test_non_finite_and_overflow_values_are_skipped(self) -> None:
        normal = self._entry(self.spec, 1)
        normal["z_max_value"] = float("inf")
        normal["screen_animation"] = 2**31
        spec_path = self._write_spec("fidelity_bad_values_spec.json", self.spec)
        Path(str(spec_path) + ".provenance.json").write_text(
            Path(str(self.spec_path) + ".provenance.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            spec_path,
            self.source,
            self.work / "bad_values_out" / "plain",
            codec=self.codec,
        )
        self.assertEqual(
            result.screen_properties[SCREEN_Z_MAX_KEY]["skipped"], 1
        )
        self.assertTrue(
            any(
                "not finite" in reason
                for reason in result.screen_properties[SCREEN_Z_MAX_KEY][
                    "skip_reasons"
                ]
            )
        )
        self.assertEqual(
            result.screen_properties[SCREEN_ANIMATION_KEY]["skipped"], 1
        )
        self.assertTrue(
            any(
                "int32" in reason
                for reason in result.screen_properties[
                    SCREEN_ANIMATION_KEY
                ]["skip_reasons"]
            )
        )
        # The refused values never reach the row; the minimal defaults stay.
        normal_props = _props(
            self._screen_data(result.out_project, result.screen_id_map[1])
        )
        self.assertEqual(normal_props[SCREEN_Z_MAX_KEY].value, 1.0)
        self.assertNotIn(SCREEN_ANIMATION_KEY, normal_props)

    def test_single_widget_popup_separates_screen_and_widget_fonts(self) -> None:
        project_path = self.work / "single_widget_popup" / "plain.hmiproj"
        project_path.parent.mkdir(parents=True)
        _seed_fidelity_project(project_path)
        screen_fonts = bytes.fromhex("00000001aabb")
        widget_fonts = bytes.fromhex("00000002ccdd")

        popup_props = parse_property_stream(POPUP_DATA, qt_major=4)
        popup_props.append(
            WidgetProperty(
                SCREEN_I18N_FONTS_KEY, QT_TYPE_QBYTEARRAY, 0, screen_fonts
            )
        )
        popup_blob = encode_property_stream(popup_props, qt_major=4)
        widget_props = parse_property_stream(
            _widget_blob(1.0, 10.0), qt_major=4
        )
        widget_props.append(
            WidgetProperty(
                SCREEN_I18N_FONTS_KEY, QT_TYPE_QBYTEARRAY, 0, widget_fonts
            )
        )
        widget_blob = encode_property_stream(widget_props, qt_major=4)
        connection = sqlite3.connect(project_path)
        try:
            connection.execute(
                'UPDATE "ScreenList" SET "Data" = ? WHERE "Id" = 2',
                (popup_blob,),
            )
            connection.execute(
                'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
                "VALUES (10, 2, 'popup_widget', 'Button', ?)",
                (widget_blob,),
            )
            connection.commit()
        finally:
            connection.close()

        result = self.exporter.export_project(project_path)
        popup_entry = next(
            entry for entry in result.spec["popups"] if entry["screen_id"] == 2
        )
        # The screen-level carrier comes from ScreenList.Data, never from the
        # single widget row (the P20/P22 merge would otherwise take the last
        # i18nFonts value, i.e. the widget's).
        self.assertEqual(popup_entry["i18n_fonts_hex"], screen_fonts.hex())
        widget_entry = popup_entry["widgets"][0]
        self.assertEqual(
            widget_entry["extra"][SCREEN_I18N_FONTS_KEY],
            {"encoding": "hex", "hex": widget_fonts.hex()},
        )

    def test_compare_specs_accepts_missing_values_as_baseline_defaults(self) -> None:
        old = {
            "screens": [
                {"screen_name": "a", "screen_kind": "normal", "widgets": []}
            ],
            "templates": [],
            "popups": [
                {"screen_name": "p", "screen_kind": "popup", "widgets": []}
            ],
        }
        new = json.loads(json.dumps(old))
        new["screens"][0]["z_max_value"] = 1.0
        new["screens"][0]["z_min_value"] = 0.0
        new["popups"][0]["is_modal"] = False
        report = compare_specs(old, new)
        self.assertTrue(report["equivalent"], report["differences"])

    def test_compare_specs_reports_new_field_differences(self) -> None:
        base = json.loads(self.spec_path.read_text(encoding="utf-8"))
        changed = json.loads(json.dumps(base))
        changed["screens"][0]["z_max_value"] = 99.0
        changed["screens"][0]["is_modal"] = True
        changed["screens"][0]["screen_animation"] = 1
        changed["screens"][0]["i18n_fonts_hex"] = "00ff"
        changed["canvas"] = {"width": 800.0, "height": 600.0}
        report = compare_specs(base, changed)
        self.assertFalse(report["equivalent"])
        joined = "\n".join(report["differences"])
        for token in (
            "z_max_value",
            "is_modal",
            "screen_animation",
            "i18n_fonts_hex",
            "canvas: width",
            "canvas: height",
        ):
            self.assertIn(token, joined)


class TestProjectCanvasMetadataRow(unittest.TestCase):
    """Metadata-row deletion degrades with a warning, never a crash."""

    def test_missing_metadata_row_warns(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        codec = _PlainSqliteCodec()
        self.addCleanup(codec.close)
        source = work / "no_meta" / "plain.hmiproj"
        source.parent.mkdir(parents=True)
        _seed_fidelity_project(source, include_metadata=False)
        spec_path = work / "no_meta_spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "screens": [
                        {
                            "screen_name": "空画面",
                            "screen_kind": "normal",
                            "widgets": [],
                        }
                    ],
                    "templates": [],
                    "popups": [],
                    "canvas": {"width": 800.0, "height": 600.0},
                    "start_screen": None,
                }
            ),
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            spec_path,
            None,
            work / "no_meta_out" / "plain",
            base_project=source,
            codec=codec,
        )
        report = result.screen_properties[PROJECT_SCREEN_SIZE_KEY]
        self.assertEqual(report["written"], 0)
        self.assertEqual(report["failed"], 1)
        self.assertTrue(
            any("does not exist" in w for w in result.warnings), result.warnings
        )


if __name__ == "__main__":
    unittest.main()