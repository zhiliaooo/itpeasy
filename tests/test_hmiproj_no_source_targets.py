"""Phase 25-a: ``--no-source`` rebuilds resolve navigation targets by name.

The compiler-DB bridge compiles each widget on a synthetic screen.  Before
Phase 25 the caller never supplied ``screen_targets``/``popup_targets``, so a
``navigate_to``/``open_popup``/``close_popup`` that named its target (instead of
hard-coding an old ``screen_id``) failed to compile and the whole widget was
dropped.  These tests rebuild plain (unencrypted) temporary ``.hmiproj``
copies; no vendor DLL or ITP desktop session is involved.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    build_minimal_screen_data,
    rebuild_from_spec,
)
from itpeasy.hmiproj.models import RebuildResult  # noqa: E402
from itpeasy.hmiproj.project import QT_TYPE_QSIZE  # noqa: E402
from itpeasy.qt.datastream import (  # noqa: E402
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

_QT_STRING = 10
_QT_INT = 2

META_DATA = encode_property_stream(
    [
        WidgetProperty("Name", _QT_STRING, 0, "meta"),
        WidgetProperty("StartScreen", _QT_INT, 0, 1),
        WidgetProperty("ScreenSize", QT_TYPE_QSIZE, 0, (1024, 768)),
    ],
    qt_major=4,
)

NORMAL_DATA = build_minimal_screen_data("normal", "seed", qt_major=4)
TEMPLATE_DATA = build_minimal_screen_data("template", "seed_template", qt_major=4)
POPUP_DATA = build_minimal_screen_data("popup", "seed_popup", qt_major=4)
KEYBOARD_DATA = build_minimal_screen_data("keyboard", "seed_keyboard", qt_major=4)


class _PlainSqliteCodec:
    """Duck-typed codec running the generated SQL through stdlib SQLite."""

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


def _seed_plain_project(path: Path) -> None:
    """Seed a base copy with old screens, a template, system popup, keyboard."""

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
        connection.executemany(
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
            "VALUES (?, ?, ?, ?, NULL)",
            [
                (-1, "meta", META_DATA, -1),
                (1, "旧主画面", NORMAL_DATA, -1),
                (2, "旧目标画面", NORMAL_DATA, -1),
                (-40001, "旧模板", TEMPLATE_DATA, 2),
                (50, "键盘画面", KEYBOARD_DATA, 3),
                (40000, "系统弹窗", POPUP_DATA, 1),
            ],
        )
        connection.commit()
    finally:
        connection.close()


def _button(name: str, **extra: object) -> dict:
    return {
        "type": "button",
        "x": 10,
        "y": 10,
        "width": 120,
        "height": 40,
        "name": name,
        **extra,
    }


def _screen(name: str, old_id: int, widgets: list[dict], **extra: object) -> dict:
    return {
        "screen_name": name,
        "screen_kind": "normal",
        "screen_id": old_id,
        "canvas": {"width": 1024, "height": 768},
        "widgets": widgets,
        **extra,
    }


def _popup(name: str, old_id: int, widgets: list[dict]) -> dict:
    return {
        "screen_name": name,
        "screen_kind": "popup",
        "screen_id": old_id,
        "canvas": {"width": 512, "height": 384},
        "widgets": widgets,
    }


def _project(
    screens: list[dict],
    popups: list[dict] | None = None,
    templates: list[dict] | None = None,
) -> dict:
    return {
        "dsl_version": "1.0",
        "project_name": "p25-navigation",
        "canvas": {"width": 1024, "height": 768},
        "templates": templates or [],
        "popups": popups or [],
        "screens": screens,
        "start_screen": screens[0]["screen_name"] if screens else None,
    }


class TestNoSourceNameTargets(unittest.TestCase):
    """``--no-source`` rebuilds resolve named navigation targets to new ids."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    # -- helpers ------------------------------------------------------------

    def _base(self, label: str) -> Path:
        base = self.work / label / "plain.hmiproj"
        base.parent.mkdir(parents=True)
        _seed_plain_project(base)
        return base

    def _rebuild(self, label: str, spec: dict) -> tuple[RebuildResult, _PlainSqliteCodec]:
        base = self._base(label)
        spec_path = self.work / f"{label}.json"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        codec = _PlainSqliteCodec()
        self.addCleanup(codec.close)
        result = rebuild_from_spec(
            spec_path,
            None,
            self.work / f"{label}_out",
            base_project=base,
            codec=codec,
        )
        return result, codec

    @staticmethod
    def _functions(codec: _PlainSqliteCodec, project: Path) -> list[list[str | None]]:
        return codec.query(
            project,
            'SELECT TableId, Sender, Signal, Slot, Args FROM "function" '
            "ORDER BY Id",
        )

    @staticmethod
    def _bit_button(
        codec: _PlainSqliteCodec, project: Path, screen_id: int
    ) -> tuple[int, int]:
        rows = codec.query(
            project,
            'SELECT Id, hex(Data) FROM "Screen" '
            f"WHERE ScreenId = {int(screen_id)} AND ClassName = 'BitButton'",
        )
        assert len(rows) == 1, rows
        props = parse_property_stream(bytes.fromhex(rows[0][1] or ""), qt_major=4)
        by_key = {prop.key: prop.value for prop in props}
        return int(rows[0][0]), int(by_key["activeScreenId"])

    # -- cases --------------------------------------------------------------

    def test_named_navigation_open_popup_and_close_popup(self) -> None:
        spec = _project(
            screens=[
                _screen(
                    "主画面",
                    1,
                    [
                        _button("去目标", navigate_to="目标画面"),
                        _button("开弹窗", open_popup="弹窗画面"),
                        {
                            "type": "bit_button",
                            "x": 260,
                            "y": 10,
                            "width": 120,
                            "height": 40,
                            "name": "位按钮",
                            "navigate_to": "目标画面",
                        },
                    ],
                ),
                _screen("目标画面", 2, [_button("返回", navigate_back=True)]),
            ],
            popups=[
                _popup(
                    "弹窗画面",
                    90,
                    [
                        _button("关弹窗", close_popup="弹窗画面"),
                        _button("自关弹窗", close_popup="self"),
                    ],
                )
            ],
        )
        result, codec = self._rebuild("name_targets", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screens_created, 3)
        self.assertEqual(result.widgets_created, 6)
        # popup -> 51, main -> 52, target -> 53 (old ids drift by design)
        self.assertEqual(result.screen_id_map, {50: 50, 90: 51, 1: 52, 2: 53})
        self.assertFalse(
            [w for w in result.warnings if "widget compile failed" in w],
            result.warnings,
        )

        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual(len(rows), 5, rows)
        self.assertEqual(
            [row[2:5] for row in rows if row[3] == "HidePopup"],
            [
                ["pressed()", "HidePopup", "(弹窗画面#51%2)"],
                ["pressed()", "HidePopup", "(弹窗画面#51%2)"],
            ],
        )
        self.assertEqual(
            [row for row in rows if row[3] == "ActivateScreen"],
            [["52", "2", "pressed()", "ActivateScreen", "(目标画面#53%2)"]],
        )
        self.assertEqual(
            [row for row in rows if row[3] == "ShowPopup"],
            [["52", "3", "pressed()", "ShowPopup", "(弹窗画面#51%2,-1,-1)"]],
        )
        self.assertEqual(
            [row[3:5] for row in rows if row[3] == "ActivatePreviousScreen"],
            [["ActivatePreviousScreen", "()"]],
        )
        args_text = " ".join(str(row[4]) for row in rows)
        for stale in ("#1%2", "#2%2", "#90%2"):
            self.assertNotIn(stale, args_text)

        widget_id, target_id = self._bit_button(codec, Path(result.out_project), 52)
        self.assertEqual(target_id, 53)
        self.assertFalse([row for row in rows if int(row[1]) == widget_id])

    def test_explicit_screen_id_still_remaps(self) -> None:
        spec = _project(
            screens=[
                _screen(
                    "主画面",
                    1,
                    [
                        {
                            "type": "bit_button",
                            "x": 10,
                            "y": 10,
                            "width": 120,
                            "height": 40,
                            "name": "位按钮",
                            "target_screen_id": 2,
                        },
                        _button(
                            "事件钮",
                            events=[
                                {
                                    "trigger": "press",
                                    "actions": [
                                        {"type": "navigate", "screen_id": 2}
                                    ],
                                }
                            ],
                        ),
                    ],
                ),
                _screen("目标画面", 2, []),
            ],
            popups=[_popup("弹窗画面", 90, [])],
        )
        result, codec = self._rebuild("explicit_ids", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screen_id_map, {50: 50, 90: 51, 1: 52, 2: 53})
        self.assertEqual(result.widgets_created, 2)
        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0][3:5], ["ActivateScreen", "(#53%2)"])

        widget_id, target_id = self._bit_button(codec, Path(result.out_project), 52)
        self.assertEqual(target_id, 53)
        self.assertFalse([row for row in rows if int(row[1]) == widget_id])

    def test_unknown_names_warn_and_skip_widgets(self) -> None:
        spec = _project(
            screens=[
                _screen(
                    "主画面",
                    1,
                    [
                        _button("未知导航", navigate_to="不存在画面"),
                        _button("未知弹窗", open_popup="无此弹窗"),
                        _button("返回", navigate_back=True),
                    ],
                )
            ]
        )
        result, codec = self._rebuild("unknown_names", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screens_created, 1)
        self.assertEqual(result.widgets_created, 1)
        self.assertEqual(result.events_created, 1)
        warnings = " | ".join(result.warnings)
        self.assertIn("widget compile failed", warnings)
        self.assertIn("不存在画面", warnings)
        self.assertIn("无此弹窗", warnings)
        self.assertIn("BROKEN_NAV_TARGET", warnings)
        self.assertIn("BROKEN_POPUP_TARGET", warnings)
        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual([row[3:5] for row in rows], [["ActivatePreviousScreen", "()"]])

    def test_preserved_keyboard_target_keeps_unchanged_id(self) -> None:
        spec = _project(
            screens=[
                _screen("主画面", 1, [_button("去键盘", navigate_to="键盘画面")])
            ]
        )
        result, codec = self._rebuild("preserved_target", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.widgets_created, 1)
        self.assertIn(50, result.preserved_screen_ids)
        warnings = " | ".join(result.warnings)
        self.assertIn("keyboard screen '键盘画面'", warnings)
        self.assertIn("unchanged id", warnings)
        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual(
            [row[3:5] for row in rows], [["ActivateScreen", "(键盘画面#50%2)"]]
        )

    def test_surviving_system_popup_target_keeps_unchanged_id(self) -> None:
        spec = _project(
            screens=[
                _screen("主画面", 1, [_button("开系统弹窗", open_popup="系统弹窗")])
            ]
        )
        result, codec = self._rebuild("surviving_popup", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.widgets_created, 1)
        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual(
            [row[3:5] for row in rows],
            [["ShowPopup", "(系统弹窗#40000%2,-1,-1)"]],
        )
        self.assertFalse(
            [w for w in result.warnings if "is not part of the rebuild set" in w],
            result.warnings,
        )

    def test_template_name_target_resolves(self) -> None:
        spec = _project(
            screens=[
                _screen("主画面", 1, [_button("去模板", navigate_to="模板画面")])
            ],
            templates=[
                {
                    "screen_name": "模板画面",
                    "screen_kind": "template",
                    "screen_id": -40001,
                    "widgets": [],
                }
            ],
        )
        result, codec = self._rebuild("template_target", spec)

        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screen_id_map[-40001], -40001)
        self.assertEqual(result.widgets_created, 1)
        rows = self._functions(codec, Path(result.out_project))
        self.assertEqual(
            [row[3:5] for row in rows],
            [["ActivateScreen", "(模板画面#-40001%2)"]],
        )


if __name__ == "__main__":
    unittest.main()