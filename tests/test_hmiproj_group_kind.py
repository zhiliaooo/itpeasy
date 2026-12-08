"""Phase 26: DSL ``groups`` (native Group containers) for ``--no-source`` rebuilds."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.models import GroupSpec, ProjectSpec, ScreenSpec, WidgetSpec  # noqa: E402
from itpeasy.dsl.validator import validate_screen  # noqa: E402
from itpeasy.hmiproj.export import HmiprojExporter  # noqa: E402
from itpeasy.hmiproj.project import (  # noqa: E402
    QT_TYPE_DOUBLE,
    QT_TYPE_QSTRING,
    HmiprojProject,
    HmiprojProjectError,
    build_group_data,
    build_minimal_screen_data,
    rewrite_group_zvalue,
)
from itpeasy.hmiproj.rebuild import (  # noqa: E402
    _rebuild_spec_groups,
    rebuild_from_spec,
)
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

_QT_POINT = 26
_QT_RECTF = 20

BUTTON_BLOB = encode_property_stream(
    [
        WidgetProperty("section", QT_TYPE_QSTRING, 0, "AbstractItem"),
        WidgetProperty("zValue", QT_TYPE_DOUBLE, 0, 0.0),
        WidgetProperty("pos", _QT_POINT, 0, (10.0, 20.0)),
        WidgetProperty("geometry", _QT_RECTF, 0, (0.0, 0.0, 50.0, 20.0)),
        WidgetProperty("section", QT_TYPE_QSTRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)
NORMAL_DATA = build_minimal_screen_data("normal", "seed", qt_major=4)


class _PlainSqliteCodec:
    """Stdlib SQLite double matching the vendor bridge text responses."""

    def __init__(self) -> None:
        self._connections: dict[str, sqlite3.Connection] = {}
        self.write_calls: list[list[str]] = []

    def _connection(self, path: Path) -> sqlite3.Connection:
        key = str(Path(path).resolve())
        connection = self._connections.get(key)
        if connection is None:
            connection = sqlite3.connect(key)
            connection.isolation_level = None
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


def _group_blob(child_ids: str) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("section", QT_TYPE_QSTRING, 0, "AbstractItem"),
            WidgetProperty("childIds", QT_TYPE_QSTRING, 0, child_ids),
            WidgetProperty("zValue", QT_TYPE_DOUBLE, 0, 0.0),
            WidgetProperty("section", QT_TYPE_QSTRING, 0, "WidgetItemAnimation"),
        ],
        qt_major=4,
    )


def _seed_project(path: Path, *, groups: dict[int, str] | None = None) -> Path:
    """One normal screen with two named Button rows and optional Group rows."""

    path.parent.mkdir(parents=True, exist_ok=True)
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
        connection.execute(
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
            "VALUES (1, 'seed_screen', ?, -1, NULL)",
            (NORMAL_DATA,),
        )
        rows = [
            (1, 1, "child_a", "Button", BUTTON_BLOB),
            (2, 1, "child_b", "Button", BUTTON_BLOB),
        ]
        for group_id, child_ids in (groups or {}).items():
            rows.append(
                (group_id, 1, f"seed_group_{group_id}", "Group", _group_blob(child_ids))
            )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()
    return path


def _write_spec(path: Path, spec: dict) -> Path:
    path.write_text(
        json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def _no_source_spec(
    widgets: list[dict],
    groups: list[dict] | None = None,
    *,
    screen_name: str = "AI_Screen",
) -> dict:
    return {
        "screens": [
            {
                "screen_name": screen_name,
                "screen_kind": "normal",
                "widgets": widgets,
                "groups": groups or [],
            }
        ]
    }


def _button(name: str, x: float = 10.0) -> dict:
    return {
        "type": "button",
        "name": name,
        "x": x,
        "y": 10.0,
        "width": 80.0,
        "height": 30.0,
        "text": name,
    }


def _screen_rows(project: Path, class_name: str) -> list[dict]:
    connection = sqlite3.connect(project)
    try:
        rows = connection.execute(
            'SELECT Id, ScreenId, Name, ClassName, hex(Data) FROM "Screen" '
            "WHERE ClassName = ? ORDER BY Id",
            (class_name,),
        ).fetchall()
    finally:
        connection.close()
    parsed: list[dict] = []
    for row_id, screen_id, name, class_name_value, hex_data in rows:
        properties = parse_property_stream(
            bytes.fromhex(hex_data or ""), qt_major=4
        )
        by_key = {prop.key: prop for prop in properties}
        parsed.append(
            {
                "id": int(row_id),
                "screen_id": int(screen_id),
                "name": name,
                "class_name": class_name_value,
                "keys": [prop.key for prop in properties],
                "child_ids": by_key["childIds"].value,
                "z_value": by_key["zValue"].value,
                "blob": bytes.fromhex(hex_data or ""),
            }
        )
    return parsed


def _screen_id_by_widget_name(project: Path) -> dict[str, int]:
    connection = sqlite3.connect(project)
    try:
        rows = connection.execute(
            'SELECT Name, Id FROM "Screen" WHERE ClassName = \'Button\''
        ).fetchall()
    finally:
        connection.close()
    return {str(name): int(row_id) for name, row_id in rows}


class TestGroupSpecModel(unittest.TestCase):
    """DSL groups parse, serialize, and stay optional for older JSON."""

    def test_groups_round_trip(self) -> None:
        raw = {
            "widgets": [],
            "groups": [
                {"name": "G1", "children": ["A", "B"], "z_value": 12.5},
                {"name": "G2", "children": ["C"], "extra": {"sceneBoundingRect": [0, 0, 1, 1]}},
            ],
        }
        spec = ScreenSpec.from_dict(raw)
        self.assertEqual(len(spec.groups), 2)
        self.assertEqual(spec.groups[0].name, "G1")
        self.assertEqual(spec.groups[0].children, ["A", "B"])
        self.assertEqual(spec.groups[0].z_value, 12.5)
        self.assertIsNone(spec.groups[1].z_value)
        self.assertEqual(
            spec.groups[1].extra, {"sceneBoundingRect": [0, 0, 1, 1]}
        )
        payload = spec.to_dict()
        self.assertEqual(payload["groups"][0]["name"], "G1")
        again = ScreenSpec.from_dict(payload)
        self.assertEqual(again.groups, spec.groups)

    def test_old_spec_without_groups_is_unchanged(self) -> None:
        spec = ScreenSpec.from_dict({"widgets": []})
        self.assertEqual(spec.groups, [])
        self.assertEqual(spec.to_dict()["groups"], [])
        self.assertEqual(
            ProjectSpec.from_dict(
                {"screens": [{"screen_name": "S", "widgets": []}]}
            ).screens[0].groups,
            [],
        )

    def test_project_round_trip_keeps_groups(self) -> None:
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_name": "S",
                        "widgets": [],
                        "groups": [{"name": "G", "children": ["A"]}],
                    }
                ]
            }
        )
        payload = project.to_dict()
        self.assertEqual(payload["screens"][0]["groups"][0]["name"], "G")
        self.assertEqual(
            ProjectSpec.from_dict(payload).screens[0].groups[0].children, ["A"]
        )

    def test_type_errors_are_parse_errors(self) -> None:
        for bad_groups in ("not-a-list", {"name": "G"}, "", {}):
            with self.assertRaises(ValueError):
                ScreenSpec.from_dict({"widgets": [], "groups": bad_groups})
        for bad_group in (
            {"children": []},
            {"name": 1, "children": []},
            {"name": "G"},
            {"name": "G", "children": "A"},
            {"name": "G", "children": [1]},
            {"name": "G", "children": [], "z_value": "1.0"},
            {"name": "G", "children": [], "z_value": True},
            {"name": "G", "children": [], "z_value": float("nan")},
            {"name": "G", "children": [], "extra": []},
            "not-an-object",
        ):
            with self.assertRaises(ValueError):
                ScreenSpec.from_dict({"widgets": [], "groups": [bad_group]})

    def test_group_spec_defaults(self) -> None:
        group = GroupSpec.from_dict({"name": "G", "children": ["A"]})
        self.assertIsNone(group.z_value)
        self.assertEqual(group.extra, {})


def _validation_screen(groups: list[dict]) -> ScreenSpec:
    return ScreenSpec.from_dict(
        {
            "screen_name": "S",
            "widgets": [
                {"type": "button", "name": "A", "x": 10, "y": 10},
                {"type": "button", "name": "B", "x": 120, "y": 10},
                {"type": "button", "name": "C", "x": 230, "y": 10},
            ],
            "groups": groups,
        }
    )


_CATALOG = {"button": {"class_name": "Button", "default_size": [80, 30]}}


def _codes(result) -> list[str]:
    return [issue.code for issue in result.errors]


def _warning_codes(result) -> list[str]:
    return [issue.code for issue in result.warnings]


class TestGroupValidation(unittest.TestCase):
    """Phase 26 Group membership rules (names, nesting, overlap, extras)."""

    def test_valid_group_passes(self) -> None:
        spec = _validation_screen(
            [{"name": "G1", "children": ["B", "A"]}]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertTrue(result.valid, result.errors)
        self.assertNotIn("GROUP_CHILD_UNKNOWN", _codes(result))

    def test_unknown_child_rejected(self) -> None:
        spec = _validation_screen(
            [{"name": "G1", "children": ["A", "Missing"]}]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILD_UNKNOWN", _codes(result))

    def test_duplicate_child_rejected(self) -> None:
        spec = _validation_screen(
            [{"name": "G1", "children": ["A", "A"]}]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILD_DUPLICATE", _codes(result))

    def test_duplicate_group_name_rejected(self) -> None:
        spec = _validation_screen(
            [
                {"name": "G1", "children": ["A"]},
                {"name": "G1", "children": ["B"]},
            ]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertEqual(_codes(result).count("DUPLICATE_GROUP_NAME"), 1)

    def test_empty_children_rejected(self) -> None:
        spec = _validation_screen([{"name": "G1", "children": []}])
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILDREN_REQUIRED", _codes(result))

    def test_empty_group_name_rejected(self) -> None:
        spec = _validation_screen([{"name": "  ", "children": ["A"]}])
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_NAME_REQUIRED", _codes(result))

    def test_nested_group_rejected(self) -> None:
        spec = _validation_screen(
            [
                {"name": "Inner", "children": ["A"]},
                {"name": "Outer", "children": ["Inner"]},
            ]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILD_IS_GROUP", _codes(result))

    def test_overlapping_child_rejected(self) -> None:
        spec = _validation_screen(
            [
                {"name": "G1", "children": ["A", "B"]},
                {"name": "G2", "children": ["B", "C"]},
            ]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILD_OVERLAP", _codes(result))

    def test_duplicate_widget_name_is_ambiguous(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "button", "name": "A", "x": 10, "y": 10},
                    {"type": "button", "name": "A", "x": 110, "y": 10},
                ],
                "groups": [{"name": "G1", "children": ["A"]}],
            }
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("GROUP_CHILD_AMBIGUOUS", _codes(result))

    def test_extra_keys_warn_but_do_not_fail(self) -> None:
        spec = _validation_screen(
            [
                {
                    "name": "G1",
                    "children": ["A"],
                    "extra": {"sceneBoundingRect": [0, 0, 10, 10]},
                }
            ]
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertTrue(result.valid, result.errors)
        self.assertIn("GROUP_EXTRA_UNSUPPORTED", _warning_codes(result))

    def test_non_finite_z_value_rejected(self) -> None:
        spec = ScreenSpec(
            widgets=[WidgetSpec(type="button", x=10, y=10, width=80, height=30)],
            groups=[GroupSpec(name="G", children=["button_1"], z_value=float("inf"))],
        )
        result = validate_screen(spec, catalog=_CATALOG)
        self.assertIn("INVALID_GROUP_Z_VALUE", _codes(result))

        # A manually built GroupSpec bypasses from_dict; validation must still
        # refuse a non-number instead of crashing on math.isfinite.
        bad_type = ScreenSpec(
            widgets=[WidgetSpec(type="button", x=10, y=10, width=80, height=30)],
            groups=[
                GroupSpec(
                    name="G",
                    children=["button_1"],
                    z_value="1.0",  # type: ignore[arg-type]
                )
            ],
        )
        self.assertIn(
            "INVALID_GROUP_Z_VALUE",
            _codes(validate_screen(bad_type, catalog=_CATALOG)),
        )


class TestGroupDataBuilder(unittest.TestCase):
    """The minimal Group stream matches the 182 B vendor shape."""

    def test_minimal_shape_and_round_trip(self) -> None:
        blob = build_group_data([2, 1], qt_major=4)
        # Phase 22 minimal vendor sample: section + childIds '2,1,' + zValue +
        # section is exactly 182 B.
        self.assertEqual(len(blob), 182)
        properties = parse_property_stream(blob, qt_major=4)
        self.assertEqual(
            [prop.key for prop in properties],
            ["section", "childIds", "zValue", "section"],
        )
        self.assertEqual(properties[0].value, "AbstractItem")
        self.assertEqual(properties[1].value, "2,1,")
        self.assertEqual(properties[1].qtype, QT_TYPE_QSTRING)
        self.assertEqual(properties[2].qtype, QT_TYPE_DOUBLE)
        self.assertEqual(float(properties[2].value), 0.0)
        self.assertEqual(properties[3].value, "WidgetItemAnimation")
        self.assertEqual(
            encode_property_stream(properties, qt_major=4), blob
        )

    def test_order_is_not_sorted(self) -> None:
        blob = build_group_data([9, 2, 7], qt_major=4)
        child = next(
            prop
            for prop in parse_property_stream(blob, qt_major=4)
            if prop.key == "childIds"
        )
        self.assertEqual(child.value, "9,2,7,")

    def test_invalid_children_refused(self) -> None:
        with self.assertRaises(HmiprojProjectError):
            build_group_data([], qt_major=4)
        with self.assertRaises(HmiprojProjectError):
            build_group_data([1, -2], qt_major=4)
        with self.assertRaises(HmiprojProjectError):
            build_group_data([3, 3], qt_major=4)

    def test_rewrite_z_value_modes(self) -> None:
        blob = build_group_data([1, 2], qt_major=4)

        def z_value(candidate: bytes) -> float:
            return float(
                next(
                    prop.value
                    for prop in parse_property_stream(candidate, qt_major=4)
                    if prop.key == "zValue"
                )
            )

        self.assertIs(rewrite_group_zvalue(blob, new_group_id=9), blob)
        self.assertEqual(
            z_value(rewrite_group_zvalue(blob, new_group_id=9, align_z_value=True)),
            9.0,
        )
        self.assertEqual(
            z_value(rewrite_group_zvalue(blob, new_group_id=9, z_value=12.5)),
            12.5,
        )
        with self.assertRaises(HmiprojProjectError):
            rewrite_group_zvalue(
                blob, new_group_id=9, z_value=1.0, align_z_value=True
            )
        with self.assertRaises(HmiprojProjectError):
            rewrite_group_zvalue(
                blob, new_group_id=9, z_value=float("nan")
            )


class TestAddGroupRowZValue(unittest.TestCase):
    """``add_group_row`` keeps the source default and adds the P26 options."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)

    def _project(self) -> tuple[HmiprojProject, Path]:
        path = _seed_project(self.work / "add_group.hmiproj")
        return HmiprojProject(codec=self.codec, path=path), path

    def _groups(self, project: Path) -> list[dict]:
        return _screen_rows(project, "Group")

    def test_default_keeps_placeholder(self) -> None:
        project, path = self._project()
        group_id = project.add_group_row(1, build_group_data([1, 2]), name="G")
        groups = self._groups(path)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["id"], group_id)
        self.assertEqual(float(groups[0]["z_value"]), 0.0)

    def test_align_z_value_uses_new_row_id(self) -> None:
        project, path = self._project()
        group_id = project.add_group_row(
            1, build_group_data([1, 2]), name="G", align_z_value=True
        )
        groups = self._groups(path)
        self.assertEqual(float(groups[0]["z_value"]), float(group_id))

    def test_explicit_z_value(self) -> None:
        project, path = self._project()
        project.add_group_row(
            1, build_group_data([1, 2]), name="G", z_value=-12.5
        )
        groups = self._groups(path)
        self.assertEqual(float(groups[0]["z_value"]), -12.5)

    def test_mutually_exclusive_options(self) -> None:
        project, path = self._project()
        with self.assertRaises(HmiprojProjectError):
            project.add_group_row(
                1,
                build_group_data([1, 2]),
                z_value=1.0,
                align_z_value=True,
            )
        self.assertEqual(self._groups(path), [])

    def test_batch_mirrors_the_single_write_path(self) -> None:
        project, path = self._project()
        batch = project.begin_batch()
        aligned = batch.add_group_row(
            1, build_group_data([1, 2]), name="G1", align_z_value=True
        )
        explicit = batch.add_group_row(
            1, build_group_data([2]), name="G2", z_value=7.5
        )
        batch.commit()
        groups = {group["name"]: group for group in self._groups(path)}
        self.assertEqual(float(groups["G1"]["z_value"]), float(aligned))
        self.assertEqual(float(groups["G2"]["z_value"]), 7.5)
        self.assertGreater(explicit, aligned)

    def test_missing_z_value_is_refused_and_batch_id_released(self) -> None:
        project, path = self._project()
        no_z_blob = encode_property_stream(
            [
                WidgetProperty("section", QT_TYPE_QSTRING, 0, "AbstractItem"),
                WidgetProperty("childIds", QT_TYPE_QSTRING, 0, "1,2,"),
                WidgetProperty(
                    "section", QT_TYPE_QSTRING, 0, "WidgetItemAnimation"
                ),
            ],
            qt_major=4,
        )
        batch = project.begin_batch()
        with self.assertRaises(HmiprojProjectError):
            batch.add_group_row(1, no_z_blob, align_z_value=True)
        # The failed rewrite must not consume the id: the seed project owns
        # Screen.Id 1/2, so the next row is 3.
        group_id = batch.add_group_row(
            1, build_group_data([1, 2]), name="G", align_z_value=True
        )
        self.assertEqual(group_id, 3)
        batch.commit()
        groups = self._groups(path)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["id"], 3)
        self.assertEqual(float(groups[0]["z_value"]), 3.0)


class TestRebuildSpecGroups(unittest.TestCase):
    """The pure Group pass: resolution, order, skip rules, warning text."""

    class _Writer:
        def __init__(self) -> None:
            self.rows: list[dict] = []

        def add_group_row(
            self,
            screen_id: int,
            data: bytes,
            *,
            name: str | None = None,
            z_value: float | None = None,
            align_z_value: bool = False,
        ) -> int:
            self.rows.append(
                {
                    "screen_id": screen_id,
                    "data": data,
                    "name": name,
                    "z_value": z_value,
                    "align_z_value": align_z_value,
                }
            )
            return 100 + len(self.rows)

    def _run(
        self,
        groups: list[dict],
        *,
        names: dict[str, list[int]] | None = None,
    ) -> tuple[int, int, list[str], "TestRebuildSpecGroups._Writer"]:
        writer = self._Writer()
        warnings: list[str] = []
        rebuilt, skipped = _rebuild_spec_groups(
            writer,  # type: ignore[arg-type]
            {"screen_name": "S", "groups": groups},
            7,
            widget_ids_by_name=names or {"A": [11], "B": [12], "C": [13]},
            qt_major=4,
            warnings=warnings,
        )
        return rebuilt, skipped, warnings, writer

    def test_creates_groups_in_order_with_child_order(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [
                {"name": "G1", "children": ["B", "A"]},
                {"name": "G2", "children": ["C"], "z_value": 4.0},
            ]
        )
        self.assertEqual((rebuilt, skipped, warnings), (2, 0, []))
        first, second = writer.rows
        self.assertEqual(first["screen_id"], 7)
        self.assertEqual(first["name"], "G1")
        self.assertTrue(first["align_z_value"])
        self.assertIsNone(first["z_value"])
        self.assertEqual(second["name"], "G2")
        self.assertFalse(second["align_z_value"])
        self.assertEqual(second["z_value"], 4.0)
        child = next(
            prop
            for prop in parse_property_stream(first["data"], qt_major=4)
            if prop.key == "childIds"
        )
        self.assertEqual(child.value, "12,11,")

    def test_missing_child_skips_whole_group(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [{"name": "G1", "children": ["A", "Nope"]}]
        )
        self.assertEqual((rebuilt, skipped), (0, 1))
        self.assertEqual(writer.rows, [])
        self.assertTrue(
            any("Nope" in warning and "group skipped" in warning for warning in warnings)
        )

    def test_ambiguous_duplicate_widget_name_skips(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [{"name": "G1", "children": ["A"]}],
            names={"A": [11, 14]},
        )
        self.assertEqual((rebuilt, skipped), (0, 1))
        self.assertEqual(writer.rows, [])
        self.assertTrue(any("match multiple" in warning for warning in warnings))

    def test_duplicate_child_skips(self) -> None:
        rebuilt, skipped, warnings, _writer = self._run(
            [{"name": "G1", "children": ["A", "A"]}]
        )
        self.assertEqual((rebuilt, skipped), (0, 1))
        self.assertTrue(any("duplicate child" in w for w in warnings))

    def test_nested_and_overlap_are_refused(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [
                {"name": "Inner", "children": ["A"]},
                {"name": "Outer", "children": ["Inner"]},
                {"name": "G2", "children": ["A", "B"]},
            ]
        )
        self.assertEqual((rebuilt, skipped), (1, 2))
        self.assertEqual([row["name"] for row in writer.rows], ["Inner"])
        self.assertTrue(any("nested" in warning for warning in warnings))
        self.assertTrue(any("already belong" in warning for warning in warnings))

    def test_invalid_z_and_extra_warning(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [
                {
                    "name": "G1",
                    "children": ["A"],
                    "extra": {"viEnabled": True},
                },
                {"name": "G2", "children": ["B"], "z_value": True},
            ]
        )
        self.assertEqual((rebuilt, skipped), (1, 1))
        self.assertTrue(writer.rows[0]["align_z_value"])
        self.assertTrue(any("extra key" in warning for warning in warnings))
        self.assertTrue(any("z_value" in warning for warning in warnings))

    def test_duplicate_group_name_skips_second(self) -> None:
        rebuilt, skipped, warnings, writer = self._run(
            [
                {"name": "G", "children": ["A"]},
                {"name": "G", "children": ["B"]},
            ]
        )
        self.assertEqual((rebuilt, skipped), (1, 1))
        self.assertEqual(len(writer.rows), 1)
        self.assertTrue(any("duplicate Group name" in w for w in warnings))


class TestNoSourceGroupRebuild(unittest.TestCase):
    """End-to-end ``--no-source`` rebuild from a hand-written spec."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)
        self.base = _seed_project(self.work / "base" / "seed.hmiproj")

    def _rebuild(
        self,
        spec: dict,
        label: str,
        *,
        force: bool = False,
        transaction_mode: str = "single",
    ) -> tuple[object, Path]:
        spec_path = _write_spec(self.work / f"{label}.json", spec)
        out_dir = self.work / f"{label}_out"
        result = rebuild_from_spec(
            spec_path,
            None,
            out_dir,
            base_project=self.base,
            codec=self.codec,
            force=force,
            transaction_mode=transaction_mode,
        )
        return result, result.out_project

    def test_one_group_three_children(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A"), _button("B", 110), _button("C", 210)],
                [{"name": "G1", "children": ["C", "A", "B"]}],
            ),
            "one_group",
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.groups_rebuilt, 1)
        self.assertEqual(result.groups_skipped, 0)
        ids = _screen_id_by_widget_name(out)
        groups = _screen_rows(out, "Group")
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group["name"], "G1")
        self.assertEqual(
            group["child_ids"],
            f"{ids['C']},{ids['A']},{ids['B']},",
        )
        self.assertEqual(group["keys"], ["section", "childIds", "zValue", "section"])
        self.assertEqual(float(group["z_value"]), float(group["id"]))
        self.assertEqual(
            encode_property_stream(
                parse_property_stream(group["blob"], qt_major=4), qt_major=4
            ),
            group["blob"],
        )

    def test_multiple_groups_keep_their_own_children(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A"), _button("B", 110), _button("C", 210)],
                [
                    {"name": "G1", "children": ["B", "A"]},
                    {"name": "G2", "children": ["C"]},
                ],
            ),
            "multi_group",
        )
        self.assertEqual(result.groups_rebuilt, 2)
        self.assertEqual(result.groups_skipped, 0)
        ids = _screen_id_by_widget_name(out)
        groups = {group["name"]: group for group in _screen_rows(out, "Group")}
        self.assertEqual(
            groups["G1"]["child_ids"], f"{ids['B']},{ids['A']},"
        )
        self.assertEqual(groups["G2"]["child_ids"], f"{ids['C']},")
        self.assertGreater(groups["G2"]["id"], groups["G1"]["id"])
        self.assertEqual(float(groups["G1"]["z_value"]), float(groups["G1"]["id"]))
        self.assertEqual(float(groups["G2"]["z_value"]), float(groups["G2"]["id"]))

    def test_hand_written_navigation_without_screen_ids_keeps_group(self) -> None:
        # The optional screen_id is absent, so navigation names must resolve
        # through the entry map; otherwise the widget compile fails and the
        # Group has no child to attach to.
        spec = {
            "screens": [
                {
                    "screen_name": "First",
                    "screen_kind": "normal",
                    "widgets": [dict(_button("A"), navigate_to="Second")],
                    "groups": [{"name": "G", "children": ["A"]}],
                },
                {
                    "screen_name": "Second",
                    "screen_kind": "normal",
                    "widgets": [_button("B")],
                },
            ]
        }
        result, out = self._rebuild(spec, "hand_written_nav")
        self.assertEqual(result.groups_rebuilt, 1)
        self.assertEqual(result.groups_skipped, 0)
        ids = _screen_id_by_widget_name(out)
        self.assertIn("A", ids)
        group = _screen_rows(out, "Group")[0]
        self.assertEqual(group["child_ids"], f"{ids['A']},")

    def test_per_operation_rebuild_creates_the_same_group(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A"), _button("B", 110)],
                [{"name": "G", "children": ["B", "A"]}],
            ),
            "per_operation",
            transaction_mode="per-operation",
        )
        self.assertEqual(result.transactions, "per-operation")
        self.assertEqual(result.groups_rebuilt, 1)
        ids = _screen_id_by_widget_name(out)
        group = _screen_rows(out, "Group")[0]
        self.assertEqual(group["child_ids"], f"{ids['B']},{ids['A']},")
        self.assertEqual(float(group["z_value"]), float(group["id"]))

    def test_explicit_z_value_is_written(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A"), _button("B", 110)],
                [{"name": "G", "children": ["A"], "z_value": 12.5}],
            ),
            "explicit_z",
        )
        self.assertEqual(result.groups_rebuilt, 1)
        group = _screen_rows(out, "Group")[0]
        self.assertEqual(float(group["z_value"]), 12.5)

    def test_missing_child_skips_group_with_warning(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A")],
                [{"name": "G", "children": ["A", "Ghost"]}],
            ),
            "missing_child",
        )
        self.assertEqual(result.groups_rebuilt, 0)
        self.assertEqual(result.groups_skipped, 1)
        self.assertEqual(_screen_rows(out, "Group"), [])
        self.assertTrue(
            any("Ghost" in warning and "group skipped" in warning for warning in result.warnings)
        )
        self.assertEqual(len(_screen_id_by_widget_name(out)), 1)

    def test_extra_is_ignored_with_warning(self) -> None:
        result, out = self._rebuild(
            _no_source_spec(
                [_button("A")],
                [
                    {
                        "name": "G",
                        "children": ["A"],
                        "extra": {"polygon": [1, 2]},
                    }
                ],
            ),
            "extra",
        )
        self.assertEqual(result.groups_rebuilt, 1)
        self.assertTrue(
            any("extra key" in warning for warning in result.warnings)
        )
        group = _screen_rows(out, "Group")[0]
        self.assertEqual(group["keys"], ["section", "childIds", "zValue", "section"])

    def test_rebuilding_twice_does_not_duplicate_groups(self) -> None:
        spec = _no_source_spec(
            [_button("A"), _button("B", 110)],
            [{"name": "G", "children": ["B", "A"]}],
        )
        first, out = self._rebuild(spec, "twice")
        self.assertEqual(first.groups_rebuilt, 1)
        second = rebuild_from_spec(
            self.work / "twice.json",
            None,
            self.work / "twice_out",
            base_project=self.base,
            codec=self.codec,
            force=True,
        )
        self.assertEqual(second.groups_rebuilt, 1)
        self.assertEqual(len(_screen_rows(out, "Group")), 1)

    def test_source_mode_ignores_spec_groups(self) -> None:
        source = _seed_project(
            self.work / "source" / "source.hmiproj", groups={3: "1,2,"}
        )
        exporter = HmiprojExporter(codec=self.codec)
        exported = exporter.export_project(source)
        for screen in exported.spec["screens"]:
            screen["groups"] = [{"name": "DSL_GROUP", "children": ["child_a"]}]
        spec_path = _write_spec(self.work / "source_spec.json", exported.spec)
        Path(str(spec_path) + ".provenance.json").write_text(
            json.dumps(exported.provenance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            spec_path, source, self.work / "source_out", codec=self.codec
        )
        self.assertEqual(result.groups_rebuilt, 1)
        self.assertEqual(result.groups_skipped, 0)
        self.assertTrue(
            any("ignored in source mode" in warning for warning in result.warnings)
        )
        groups = _screen_rows(result.out_project, "Group")
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "seed_group_3")
        new_ids = result.widget_id_map
        self.assertEqual(
            groups[0]["child_ids"], f"{new_ids[1]},{new_ids[2]},"
        )

    def test_no_source_still_skips_provenance_groups(self) -> None:
        source = _seed_project(
            self.work / "prov_source" / "prov.hmiproj", groups={3: "1,2,"}
        )
        exporter = HmiprojExporter(codec=self.codec)
        exported = exporter.export_project(source)
        spec_path = _write_spec(self.work / "prov_spec.json", exported.spec)
        Path(str(spec_path) + ".provenance.json").write_text(
            json.dumps(exported.provenance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            spec_path,
            None,
            self.work / "prov_out",
            base_project=source,
            codec=self.codec,
        )
        self.assertEqual(result.groups_rebuilt, 0)
        self.assertEqual(result.groups_skipped, 1)
        self.assertEqual(_screen_rows(result.out_project, "Group"), [])
        self.assertTrue(
            any("only restored in source mode" in warning for warning in result.warnings)
        )


if __name__ == "__main__":
    unittest.main()