"""Tests for Phase 15 round-trip rebuild (exported DSL -> rebuilt project copy)."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sqlite3
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.hmiproj import (  # noqa: E402
    HmiprojProject,
    HmiprojRebuildError,
    HmiprojWriteBatch,
    NativeSqliteCodec,
    build_minimal_screen_data,
    compare_specs,
    rebuild_from_spec,
)
from itpeasy.hmiproj.export import HmiprojExporter  # noqa: E402
from itpeasy.hmiproj.project import (  # noqa: E402
    QT_TYPE_BOOL,
    QT_TYPE_QBRUSH,
    QT_TYPE_QSTRING,
    HmiprojProjectError,
    build_minimal_screen_data,
    parse_group_child_ids,
    rewrite_group_child_ids,
    rewrite_screen_property,
)
from itpeasy.hmiproj.rebuild import (  # noqa: E402
    ACTION_TO_SLOT,
    CLEAR_ID_UPPER_BOUND,
    SCREEN_ANIMATION_KEY,
    SCREEN_BACKGROUND_KEY,
    SCREEN_I18N_FONTS_KEY,
    SCREEN_IS_MODAL_KEY,
    SCREEN_POPUP_TITLE_KEY,
    SCREEN_SHOW_TEMPLATE_KEY,
    SCREEN_TITLE_I18N_KEY,
    SCREEN_TITLE_KEY,
    SCREEN_Z_MAX_KEY,
    SCREEN_Z_MIN_KEY,
    TRIGGER_TO_SIGNAL,
    _apply_screen_level_properties,
    _remap_event_target,
    _screen_entries,
    _write_event_rows,
    build_clear_screen_statements,
    build_event_rows,
    builtin_action_position,
    compile_widget_dict,
    compiler_builtin_action_position,
    format_screen_ref_args,
    matching_builtin_action_position,
    remap_builtin_target,
    remap_native_args,
    screen_background_brush,
    shifted_pos,
    split_clear_screen_ids,
)
from itpeasy.hmiproj.serialize import (  # noqa: E402
    BUILTIN_NAV_PARAM,
    rewrite_widget_zvalue,
    widget_class_and_row_data,
    widget_row_data,
)
from itpeasy.qt.datastream import (  # noqa: E402
    QBrushValue,
    QColorValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
DEMO_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_DEMO",
        "D:/Application/InoTouchPad/examples/demo/demo.hmiproj",
    )
)
V5_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_V5",
        "D:/workspace/hmieasy/_acceptance_20261129_v5/itpeasy_test1/itpeasy_test1.hmiproj",
    )
)
C3_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_C3",
        "D:/workspace/hmieasy/_acceptance_20261202_p18_c3/itpeasy_test1/itpeasy_test1.hmiproj",
    )
)
V7_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_V7",
        "D:/workspace/hmieasy/_acceptance_20261129_v7/itpeasy_test1/itpeasy_test1.hmiproj",
    )
)

from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

VENDOR_READY = sys.platform == "win32" and VENDOR_DLL.is_file() and has_sqlite_key()
INTEGRATION_READY = (
    VENDOR_READY and DEMO_PROJECT.is_file() and V5_PROJECT.is_file()
)
C3_READY = VENDOR_READY and C3_PROJECT.is_file()
V7_READY = VENDOR_READY and V7_PROJECT.is_file()

GEOMETRY_QTYPES = {"geometry": 20, "pos": 26, "rect": 20, "line": 24}


def _geometry_props(**values: object) -> list[WidgetProperty]:
    return [
        WidgetProperty(key, GEOMETRY_QTYPES[key], 0, value)
        for key, value in values.items()
    ]


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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


class TestBuildClearStatements(unittest.TestCase):
    """Pure SQL-shape checks for the clear pass (no DLL involved)."""

    def test_statement_order_and_conditions(self) -> None:
        statements = build_clear_screen_statements([1, 2, -40001])
        self.assertEqual(
            statements,
            [
                'DELETE FROM "Screen" WHERE "ScreenId" IN (1, 2, -40001)',
                'DELETE FROM "function" WHERE "TableId" IN (1, 2, -40001)',
                'DELETE FROM "ScreenList" WHERE "Id" IN (1, 2, -40001)',
            ],
        )

    def test_children_deleted_before_screenlist(self) -> None:
        statements = build_clear_screen_statements([7])
        # list.index is exact-match; locate by prefix instead.
        screen_idx = next(
            i for i, s in enumerate(statements)
            if s.startswith('DELETE FROM "Screen" WHERE')
        )
        list_idx = next(
            i for i, s in enumerate(statements)
            if s.startswith('DELETE FROM "ScreenList" WHERE')
        )
        self.assertLess(screen_idx, list_idx)

    def test_empty_id_list_yields_nothing(self) -> None:
        self.assertEqual(build_clear_screen_statements([]), [])

    def test_function_table_may_be_absent(self) -> None:
        statements = build_clear_screen_statements(
            [3], function_table_exists=False
        )
        self.assertEqual(len(statements), 2)
        self.assertTrue(all("function" not in s for s in statements))

    def test_clear_range_keeps_metadata_and_system_rows(self) -> None:
        # The SQL shape mirrors the documented clear rule: positive ids up to
        # 32767 plus FolderId=2 templates; Id=-1 and Id>=40000 stay.
        self.assertLessEqual(CLEAR_ID_UPPER_BOUND, 32767)
        self.assertGreater(CLEAR_ID_UPPER_BOUND, 0)


class TestSplitClearScreenIds(unittest.TestCase):
    """Phase 22 clear selection: preserve sis/keyboard rows the DSL cannot build."""

    def test_classifies_by_kind_and_keeps_existing_clear_rules(self) -> None:
        rows = [
            (1, -1, "<Undefined>", "普通"),
            (2, 1, "Popup Screens", "弹窗"),
            (-40001, 2, "Templates", "模板"),
            (-40002, 2, "Templates", "模板2"),
            (3, 0, "Screen in Screens", "画中画"),
            (4, 3, "Keyboard Screens", "键盘"),
            (-5, 1, "Popup Screens", "弹窗墓碑"),
            (-6, -1, "<Undefined>", "普通墓碑"),
            (40000, 1, "Popup Screens", "系统弹窗"),
            (0, 0, "Screen in Screens", "零号"),
        ]
        cleared, preserved = split_clear_screen_ids(rows)
        self.assertEqual(cleared, [-40002, -40001, 1, 2])
        self.assertEqual(
            [(item["screen_list_id"], item["kind"]) for item in preserved],
            [(3, "screen_in_screen"), (4, "keyboard")],
        )
        self.assertEqual(preserved[0]["name"], "画中画")
        self.assertEqual(preserved[1]["folder_id"], 3)

    def test_folder_name_wins_over_folder_id(self) -> None:
        # ``classify_folder`` trusts the name first; an id/name mismatch must
        # still preserve the row rather than silently delete it.
        cleared, preserved = split_clear_screen_ids(
            [(7, 1, "Keyboard Screens", "名字优先")]
        )
        self.assertEqual(cleared, [])
        self.assertEqual(preserved[0]["kind"], "keyboard")

    def test_missing_folder_name_falls_back_to_folder_id(self) -> None:
        cleared, preserved = split_clear_screen_ids(
            [(8, 3, None, "无名字"),
             (9, 0, None, "无名字2"),
             (10, 2, None, "模板")]
        )
        self.assertEqual(cleared, [10])
        self.assertEqual(
            [(item["screen_list_id"], item["kind"]) for item in preserved],
            [(8, "keyboard"), (9, "screen_in_screen")],
        )

    def test_spec_named_sis_or_keyboard_is_cleared_not_preserved(self) -> None:
        rows = [
            (3, 0, "Screen in Screens", "画中画"),
            (4, 3, "Keyboard Screens", "键盘"),
            (5, 0, "Screen in Screens", "另一个画中画"),
        ]
        cleared, preserved = split_clear_screen_ids(
            rows, spec_screen_ids=[3, 4]
        )
        self.assertEqual(cleared, [3, 4])
        self.assertEqual([item["screen_list_id"] for item in preserved], [5])

    def test_non_candidates_are_never_reported(self) -> None:
        cleared, preserved = split_clear_screen_ids(
            [(-1, -1, "<Undefined>", "meta"), (40001, 3, "Keyboard Screens", "系统键盘")]
        )
        self.assertEqual((cleared, preserved), ([], []))

    def test_unobserved_gap_keyboard_is_preserved_for_identity_mapping(self) -> None:
        # 32768..39999 is outside the pre-P22 clear range, but a keyboard row
        # there still needs the preserved identity mapping.
        cleared, preserved = split_clear_screen_ids(
            [(33000, 3, "Keyboard Screens", "gap键盘")]
        )
        self.assertEqual(cleared, [])
        self.assertEqual(
            [(item["screen_list_id"], item["kind"]) for item in preserved],
            [(33000, "keyboard")],
        )

    def test_unobserved_gap_row_named_by_spec_is_cleared(self) -> None:
        # A previous rebuild can allocate normal screens above 32767 when a
        # preserved row sits in the gap; a second rebuild must clear the row
        # the spec names instead of duplicating it.
        cleared, preserved = split_clear_screen_ids(
            [(33001, -1, None, "重建后的普通画面")], spec_screen_ids=[33001]
        )
        self.assertEqual(cleared, [33001])
        self.assertEqual(preserved, [])


class TestFormatScreenRefArgs(unittest.TestCase):
    def test_plain_target(self) -> None:
        self.assertEqual(format_screen_ref_args("画面", 2), "(画面#2%2)")

    def test_popup_coords(self) -> None:
        self.assertEqual(
            format_screen_ref_args("p", 3, coords=(-1, -1)), "(p#3%2,-1,-1)"
        )

    def test_explicit_mode(self) -> None:
        self.assertEqual(format_screen_ref_args("s", 12, mode=7), "(s#12%7)")


class TestShiftedPos(unittest.TestCase):
    def test_same_source_geometry_keeps_row(self) -> None:
        # Exported top-left (447, 359) == pos(512,384) + geometry(-65,-25).
        props = _geometry_props(pos=(512.0, 384.0), geometry=(-65.0, -25.0, 130.0, 50.0))
        self.assertIsNone(shifted_pos(props, 447, 359))

    def test_within_tolerance_keeps_row(self) -> None:
        props = _geometry_props(pos=(100.0, 100.0), geometry=(0.0, 0.0, 10.0, 10.0))
        self.assertIsNone(shifted_pos(props, 100.5, 100.0))

    def test_explicit_move_returns_shifted_pos(self) -> None:
        props = _geometry_props(pos=(512.0, 384.0), geometry=(-65.0, -25.0, 130.0, 50.0))
        self.assertEqual(shifted_pos(props, 450, 360), (515.0, 385.0))

    def test_line_delta_translation(self) -> None:
        props = _geometry_props(pos=(10.0, 20.0), line=(0.0, 0.0, 90.0, 40.0))
        # line mode: exported x == pos.x, so delta = spec - pos
        self.assertIsNone(shifted_pos(props, 10, 20))
        self.assertEqual(shifted_pos(props, 30, 20), (30.0, 20.0))

    def test_no_pos_returns_none(self) -> None:
        props = _geometry_props(geometry=(0.0, 0.0, 5.0, 5.0))
        self.assertIsNone(shifted_pos(props, 999, 999))


class TestRemapEventTarget(unittest.TestCase):
    def test_id_map_wins(self) -> None:
        action = {"screen_id": 2, "target_screen": "副本"}
        new_id, warning = _remap_event_target(action, {2: 5}, {})
        self.assertEqual(new_id, 5)
        self.assertIsNone(warning)

    def test_name_fallback(self) -> None:
        action = {"screen_id": 9, "target_screen": "画面X"}
        new_id, warning = _remap_event_target(action, {}, {"画面X": 7})
        self.assertEqual(new_id, 7)
        self.assertIsNone(warning)

    def test_missing_target_keeps_old_id_with_warning(self) -> None:
        action = {"screen_id": 9, "target_screen": "被清空"}
        new_id, warning = _remap_event_target(action, {}, {})
        self.assertEqual(new_id, 9)
        self.assertIn("keeps the old id", warning)


class TestRemapNativeArgs(unittest.TestCase):
    """Conservative ``%2``/``%6`` Id rewriting inside raw native Args."""

    def test_percent2_old_to_new(self) -> None:
        self.assertEqual(
            remap_native_args("(画面_2#2%2)", {2: 9}, {}, []),
            "(画面_2#9%2)",
        )

    def test_percent6_old_to_new(self) -> None:
        self.assertEqual(
            remap_native_args("(报警视图_1#100001%6)", {}, {100001: 5}, []),
            "(报警视图_1#5%6)",
        )

    def test_only_ids_change_other_text_is_verbatim(self) -> None:
        args = "(画面_2#2%2, 按钮_7#2%6, 变量#5%1, 配方#1%3, <No value>,x y)"
        expected = "(画面_2#9%2, 按钮_7#7%6, 变量#5%1, 配方#1%3, <No value>,x y)"
        self.assertEqual(remap_native_args(args, {2: 9}, {2: 7}, []), expected)

    def test_unknown_id_kept_with_warning(self) -> None:
        warnings: list[str] = []
        self.assertEqual(
            remap_native_args("(画面_2#3%2)", {2: 9}, {}, warnings),
            "(画面_2#3%2)",
        )
        self.assertTrue(any("#3%2" in warning for warning in warnings))

    def test_malformed_reference_kept_with_warning(self) -> None:
        warnings: list[str] = []
        self.assertEqual(
            remap_native_args("(画面_2#xx%2)", {2: 9}, {}, warnings),
            "(画面_2#xx%2)",
        )
        self.assertTrue(any("unparsable" in warning for warning in warnings))

    def test_null_stays_null(self) -> None:
        warnings: list[str] = []
        self.assertIsNone(remap_native_args(None, {1: 2}, {1: 2}, warnings))
        self.assertEqual(warnings, [])

    def test_namespace_20_is_not_percent2(self) -> None:
        self.assertEqual(
            remap_native_args("(发布_0#2%20)", {2: 9}, {}, []),
            "(发布_0#2%20)",
        )

    def test_negative_ids_are_supported(self) -> None:
        self.assertEqual(
            remap_native_args("(模板#-2%2)", {-2: -40001}, {}, []),
            "(模板#-40001%2)",
        )


class TestBuildEventRows(unittest.TestCase):
    """Pure resolution of DSL events into native ``function`` write rows."""

    def test_native_action_remaps_percent2_id_only(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": "native",
                    "slot": "ActivateScreen",
                    "args": "(旧画面#2%2, 其它#3%1)",
                    "signal": "clicked()",
                }
            ],
        }
        rows = build_event_rows(
            event,
            {2: 99},
            {"旧画面": 99},
            [],
            screen_name="画面",
        )
        # Native keeps the text verbatim except the %2 Id digit; %1 stays.
        self.assertEqual(
            rows, [("ActivateScreen", "(旧画面#99%2, 其它#3%1)", "clicked()")]
        )

    def test_native_action_remaps_percent6_id_only(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": "native",
                    "slot": "SetValue",
                    "args": "(报警视图_1#100001%6)",
                    "signal": "clicked()",
                }
            ],
        }
        rows = build_event_rows(
            event,
            {},
            {},
            [],
            screen_name="画面",
            widget_id_map={100001: 5},
        )
        self.assertEqual(rows, [("SetValue", "(报警视图_1#5%6)", "clicked()")])

    def test_unknown_native_refs_kept_with_warnings(self) -> None:
        warnings: list[str] = []
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": "native",
                    "slot": "SetValue",
                    "args": "(未知画面#77%2, 未知控件#88%6, 变量#5%1)",
                    "signal": "clicked()",
                }
            ],
        }
        rows = build_event_rows(
            event,
            {2: 9},
            {},
            warnings,
            screen_name="画面",
            widget_id_map={100001: 5},
        )
        self.assertEqual(
            rows,
            [("SetValue", "(未知画面#77%2, 未知控件#88%6, 变量#5%1)", "clicked()")],
        )
        self.assertEqual(
            len([w for w in warnings if "kept as-is" in w]), 2, warnings
        )

    def test_native_null_args_stay_null(self) -> None:
        rows = build_event_rows(
            {
                "trigger": "loaded()",
                "signal": "loaded()",
                "actions": [
                    {
                        "type": "native",
                        "slot": "imagesScan",
                        "args": None,
                        "signal": "loaded()",
                    }
                ],
            },
            {},
            {},
            [],
            screen_name="画面",
        )
        self.assertEqual(rows, [("imagesScan", None, "loaded()")])

    def test_native_action_signal_defaults_to_event_signal(self) -> None:
        event = {
            "trigger": "loaded()",
            "signal": "loaded()",
            "actions": [{"type": "native", "slot": "load_1", "args": "()"}],
        }
        rows = build_event_rows(event, {}, {}, [], screen_name="画面")
        self.assertEqual(rows, [("load_1", "()", "loaded()")])

    def test_mapped_navigate_uses_rebuilt_ids(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {"type": "navigate", "target_screen": "目标", "screen_id": 2}
            ],
        }
        rows = build_event_rows(event, {2: 9}, {"目标": 91}, [], screen_name="画面")
        self.assertEqual(rows, [("ActivateScreen", "(目标#9%2)", "clicked()")])

    def test_mapped_popup_keeps_coordinates(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": "open_popup",
                    "target_screen": "弹窗",
                    "screen_id": 3,
                    "params": {"x": 10, "y": 20},
                }
            ],
        }
        rows = build_event_rows(event, {3: 4}, {}, [], screen_name="画面")
        self.assertEqual(rows, [("ShowPopup", "(弹窗#4%2,10,20)", "clicked()")])

    def test_unknown_trigger_without_signal_is_skipped_with_warning(self) -> None:
        warnings: list[str] = []
        rows = build_event_rows(
            {
                "trigger": "loaded()",
                "actions": [{"type": "navigate", "screen_id": 2}],
            },
            {2: 5},
            {},
            warnings,
            screen_name="画面",
        )
        self.assertEqual(rows, [])
        self.assertTrue(any("no native signal" in w for w in warnings))

    def test_native_action_without_slot_is_skipped_with_warning(self) -> None:
        warnings: list[str] = []
        rows = build_event_rows(
            {
                "trigger": "click",
                "actions": [{"type": "native", "slot": "", "args": "()"}],
            },
            {},
            {},
            warnings,
            screen_name="画面",
        )
        self.assertEqual(rows, [])
        self.assertTrue(any("without a slot" in w for w in warnings))


class _RecordingEventWriter:
    """Minimal stand-in recording ``add_event`` statements."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def add_event(
        self,
        screen_list_id: int,
        *,
        sender_screen_id: int,
        slot: str,
        args: str | None,
        signal: str = "clicked()",
    ) -> int:
        self.calls.append(
            {
                "screen_list_id": screen_list_id,
                "sender_screen_id": sender_screen_id,
                "slot": slot,
                "args": args,
                "signal": signal,
            }
        )
        return len(self.calls)


class TestWriteEventRows(unittest.TestCase):
    """The actual add_event statements for widget and screen-level events."""

    def test_screen_level_events_write_sender_minus_one(self) -> None:
        writer = _RecordingEventWriter()
        created = _write_event_rows(
            writer,  # type: ignore[arg-type]
            7,
            -1,
            [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {"type": "native", "slot": "load_1", "args": "()", "signal": "loaded()"}
                    ],
                },
                {
                    "trigger": "click",
                    "actions": [
                        {"type": "navigate", "target_screen": "目标", "screen_id": 2}
                    ],
                },
            ],
            {2: 9},
            {"目标": 9},
            [],
            screen_name="画面",
        )
        self.assertEqual(created, 2)
        self.assertEqual(
            writer.calls,
            [
                {
                    "screen_list_id": 7,
                    "sender_screen_id": -1,
                    "slot": "load_1",
                    "args": "()",
                    "signal": "loaded()",
                },
                {
                    "screen_list_id": 7,
                    "sender_screen_id": -1,
                    "slot": "ActivateScreen",
                    "args": "(目标#9%2)",
                    "signal": "clicked()",
                },
            ],
        )

    def test_null_native_args_are_written_as_none(self) -> None:
        writer = _RecordingEventWriter()
        created = _write_event_rows(
            writer,  # type: ignore[arg-type]
            7,
            -1,
            [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "imagesScan",
                            "args": None,
                            "signal": "loaded()",
                        }
                    ],
                }
            ],
            {},
            {},
            [],
            screen_name="画面",
        )
        self.assertEqual(created, 1)
        self.assertIsNone(writer.calls[0]["args"])
        self.assertEqual(writer.calls[0]["slot"], "imagesScan")


class TestBitButtonCarrierSelection(unittest.TestCase):
    """Pure helpers choosing the single BitButton carrier (Phase 21)."""

    @staticmethod
    def _widget(
        events: list[dict] | None = None, **fields: object
    ) -> dict:
        widget: dict[str, object] = {
            "type": "bit_button",
            "x": 0,
            "y": 0,
            "events": events or [],
        }
        widget.update(fields)
        return widget

    @staticmethod
    def _event(trigger: str, *actions: dict) -> dict:
        return {"trigger": trigger, "actions": list(actions)}

    def test_marked_builtin_position(self) -> None:
        marked = {
            "type": "navigate",
            "screen_id": 2,
            "params": {BUILTIN_NAV_PARAM: True},
        }
        plain = {"type": "navigate", "screen_id": 2}
        widget = self._widget(
            [self._event("press", plain, marked)]
        )
        self.assertEqual(builtin_action_position(widget), (0, 1))
        self.assertIsNone(
            builtin_action_position(self._widget([self._event("press", plain)]))
        )
        self.assertIsNone(
            builtin_action_position(
                self._widget(
                    [
                        self._event(
                            "press",
                            {"type": "navigate_back", "params": {BUILTIN_NAV_PARAM: True}},
                        )
                    ]
                )
            )
        )

    def test_compiler_position_mirrors_action_order(self) -> None:
        widget = self._widget(
            [
                self._event(
                    "click",
                    {"type": "navigate_back"},
                    {"type": "navigate", "screen_id": 3},
                    {"type": "navigate", "screen_id": 4},
                )
            ]
        )
        self.assertEqual(compiler_builtin_action_position(widget), (0, 1))
        # A shorthand navigate is compiled before events and owns the switch.
        self.assertIsNone(
            compiler_builtin_action_position(
                self._widget([self._event("press", {"type": "navigate"})], navigate_to="x")
            )
        )
        self.assertIsNone(
            compiler_builtin_action_position(
                self._widget([self._event("press", {"type": "open_popup"})])
            )
        )

    def test_legacy_match_requires_press_and_same_target(self) -> None:
        widget = self._widget(
            [
                self._event("click", {"type": "navigate", "screen_id": 2}),
                self._event("press", {"type": "navigate", "screen_id": 3}),
                self._event("press", {"type": "navigate", "screen_id": 2}),
            ]
        )
        self.assertIsNone(matching_builtin_action_position(widget, 9))
        self.assertEqual(matching_builtin_action_position(widget, 3), (1, 0))
        # The click navigate is not claimed even when it shares the target.
        click_only = self._widget(
            [self._event("click", {"type": "navigate", "screen_id": 2})]
        )
        self.assertIsNone(matching_builtin_action_position(click_only, 2))

    def test_remap_builtin_target(self) -> None:
        self.assertEqual(remap_builtin_target(2, None, {2: 5}, {}), (5, None))
        action = {"screen_id": 2, "target_screen": "副本"}
        self.assertEqual(
            remap_builtin_target(2, action, {}, {"副本": 7}), (7, None)
        )
        # The name fallback is only used when the action describes the same id.
        other = {"screen_id": 3, "target_screen": "副本"}
        self.assertEqual(remap_builtin_target(2, other, {}, {"副本": 7})[0], 2)
        old, warning = remap_builtin_target(
            9, {"screen_id": 9, "target_screen": "被清空"}, {}, {}
        )
        self.assertEqual(old, 9)
        self.assertIn("keeps the old id", warning)
        self.assertIn("activeScreenId", warning)
        # System alarm popups survive the clear pass: keeping their id is fine.
        self.assertEqual(remap_builtin_target(40000, None, {}, {}), (40000, None))

    def test_compile_widget_dict_strips_regenerated_carrier_keys(self) -> None:
        navigate = {"type": "navigate", "screen_id": 2}
        widget = self._widget(
            [self._event("press", navigate)],
            extra={
                "autoRepeat": False,
                "animated": False,
                "writeTagMode": 5,
                "activeScreenId": 2,
                "fillStyle": 1,
            },
        )
        cleaned = compile_widget_dict(widget)
        self.assertEqual(
            cleaned["extra"],
            {"fillStyle": 1},
        )
        self.assertIn("activeScreenId", widget["extra"])  # input not mutated
        self.assertIn("writeTagMode", widget["extra"])

    def test_compile_widget_dict_removes_duplicate_carrier_properties(self) -> None:
        # The exported ``extra`` re-adds the carrier keys.  Before P22 W4 a raw
        # compile emitted ``activeScreenId`` twice; the compiler now skips any
        # extra key it already generated, so both raw and cleaned streams carry
        # exactly one of each compiler-managed property.
        widget = self._widget(
            [
                self._event(
                    "press", {"type": "navigate", "screen_id": 2}
                )
            ],
            extra={
                "autoRepeat": False,
                "animated": False,
                "writeTagMode": 5,
                "activeScreenId": 2,
            },
        )
        raw_class, raw_blob = widget_class_and_row_data([widget])[0]
        cleaned_class, cleaned_blob = widget_class_and_row_data(
            [compile_widget_dict(widget)]
        )[0]
        self.assertEqual((raw_class, cleaned_class), ("BitButton", "BitButton"))
        raw_props = parse_property_stream(raw_blob, qt_major=4)
        cleaned_props = parse_property_stream(cleaned_blob, qt_major=4)
        self.assertEqual(
            sum(1 for prop in raw_props if prop.key == "activeScreenId"), 1
        )
        for key in ("activeScreenId", "writeTagMode", "autoRepeat", "animated"):
            self.assertEqual(
                sum(1 for prop in cleaned_props if prop.key == key), 1, key
            )
        by_key = {prop.key: prop.value for prop in cleaned_props}
        self.assertEqual(int(by_key["activeScreenId"]), 2)

    def test_compile_widget_dict_event_mode_drops_only_switch_keys(self) -> None:
        widget = self._widget(
            [self._event("press", {"type": "navigate", "screen_id": 2})],
            nav_mode="event",
            extra={
                "autoRepeat": True,
                "writeTagMode": 5,
                "activeScreenId": 2,
                "fillStyle": 1,
            },
        )
        cleaned = compile_widget_dict(widget)
        self.assertEqual(
            cleaned["extra"],
            {"autoRepeat": True, "fillStyle": 1},
        )

    def test_compile_widget_dict_event_mode_keeps_normal_write_tag_mode(self) -> None:
        # writeTagMode=2 is a normal bit-write mode, not the built-in switch.
        widget = self._widget(
            [self._event("press", {"type": "navigate", "screen_id": 2})],
            nav_mode="event",
            extra={"writeTagMode": 2, "activeScreenId": 2, "fillStyle": 1},
        )
        cleaned = compile_widget_dict(widget)
        self.assertEqual(
            cleaned["extra"], {"writeTagMode": 2, "fillStyle": 1}
        )

    def test_compile_widget_dict_keeps_dangling_raw_carrier(self) -> None:
        # No navigate action: the raw carrier is the only switch; do not drop.
        widget = self._widget(
            extra={"writeTagMode": 5, "activeScreenId": 2, "fillStyle": 1}
        )
        self.assertIs(compile_widget_dict(widget), widget)
        button = {"type": "button", "x": 0, "y": 0, "extra": {"writeTagMode": 5}}
        self.assertIs(compile_widget_dict(button), button)


class TestCompareSpecs(unittest.TestCase):
    @staticmethod
    def _screen(name: str, widgets: list[dict]) -> dict:
        return {
            "screen_name": name,
            "screen_kind": "normal",
            "widgets": widgets,
        }

    def test_equivalent_specs(self) -> None:
        widget = {
            "type": "button",
            "x": 447,
            "y": 359,
            "width": 130,
            "height": 50,
            "events": [
                {"trigger": "click", "actions": [{"type": "navigate"}]}
            ],
        }
        old = {"screens": [self._screen("a", [widget])], "templates": [], "popups": []}
        # +1px tolerance and different (drifted) ids must still compare equal.
        moved = dict(widget, x=448, y=360)
        new = {"screens": [self._screen("a", [moved])], "templates": [], "popups": []}
        report = compare_specs(old, new)
        self.assertTrue(report["equivalent"], report["differences"])

    def test_widget_count_difference(self) -> None:
        old = {
            "screens": [self._screen("a", [{"type": "button", "x": 0, "y": 0}])],
            "templates": [],
            "popups": [],
        }
        new = {"screens": [self._screen("a", [])], "templates": [], "popups": []}
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(
            any("widget count" in d for d in report["differences"])
        )

    def test_geometry_beyond_tolerance(self) -> None:
        old = {
            "screens": [self._screen("a", [{"type": "rect", "x": 10, "y": 10}])],
            "templates": [],
            "popups": [],
        }
        new = {
            "screens": [self._screen("a", [{"type": "rect", "x": 50, "y": 10}])],
            "templates": [],
            "popups": [],
        }
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("x 10 != 50" in d for d in report["differences"]))

    def test_event_difference(self) -> None:
        old = {
            "screens": [
                self._screen(
                    "a",
                    [
                        {
                            "type": "button",
                            "x": 0,
                            "y": 0,
                            "events": [{"trigger": "click", "actions": [{"type": "navigate"}]}],
                        }
                    ],
                )
            ],
            "templates": [],
            "popups": [],
        }
        new = {
            "screens": [
                self._screen(
                    "a",
                    [
                        {
                            "type": "button",
                            "x": 0,
                            "y": 0,
                            "events": [{"trigger": "click", "actions": [{"type": "open_popup"}]}],
                        }
                    ],
                )
            ],
            "templates": [],
            "popups": [],
        }
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("events" in d for d in report["differences"]))

    def test_screen_name_difference(self) -> None:
        old = {"screens": [self._screen("a", [])], "templates": [], "popups": []}
        new = {"screens": [self._screen("b", [])], "templates": [], "popups": []}
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("name set" in d for d in report["differences"]))

    def test_inverse_slot_and_signal_maps(self) -> None:
        self.assertEqual(ACTION_TO_SLOT["navigate"], "ActivateScreen")
        self.assertEqual(TRIGGER_TO_SIGNAL["click"], "clicked()")

    def test_screen_background_difference(self) -> None:
        old = {
            "screens": [
                self._screen("a", []),
            ],
            "templates": [],
            "popups": [],
        }
        old["screens"][0]["bg_color"] = "#F0F0F0"
        new = {
            "screens": [
                dict(self._screen("a", []), bg_color=None),
            ],
            "templates": [],
            "popups": [],
        }
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("bg_color" in d for d in report["differences"]))

    def test_title_enabled_difference(self) -> None:
        old = {
            "screens": [dict(self._screen("a", []), title_enabled=False)],
            "templates": [],
            "popups": [],
        }
        new = {
            "screens": [dict(self._screen("a", []), title_enabled=True)],
            "templates": [],
            "popups": [],
        }
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("title_enabled" in d for d in report["differences"]))

    def test_show_template_difference_and_missing_means_none(self) -> None:
        old = {"screens": [self._screen("a", [])], "templates": [], "popups": []}
        new = copy.deepcopy(old)
        old["screens"][0]["show_template"] = False
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("show_template" in d for d in report["differences"]))
        # ``None`` and a missing key are the same "not written" state.
        new["screens"][0]["show_template"] = None
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        old["screens"][0]["show_template"] = None
        self.assertTrue(compare_specs(old, new)["equivalent"])

    def test_popup_title_difference(self) -> None:
        old = {
            "screens": [],
            "templates": [],
            "popups": [dict(self._screen("弹窗", []), screen_kind="popup", title="旧标题")],
        }
        new = copy.deepcopy(old)
        new["popups"][0]["title"] = "新标题"
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(
            any("title" in d and "旧标题" in d for d in report["differences"])
        )
        # Same value on both sides (or absent on both) is equivalent.
        new["popups"][0]["title"] = "旧标题"
        self.assertTrue(compare_specs(old, new)["equivalent"])
        del old["popups"][0]["title"]
        del new["popups"][0]["title"]
        self.assertTrue(compare_specs(old, new)["equivalent"])

    def test_screen_events_compare_includes_native_payload(self) -> None:
        event = {
            "trigger": "loaded()",
            "signal": "loaded()",
            "actions": [
                {"type": "native", "slot": "load_1", "args": "()", "signal": "loaded()"}
            ],
        }
        old = {
            "screens": [dict(self._screen("a", []), screen_events=[event])],
            "templates": [],
            "popups": [],
        }
        same = {
            "screens": [dict(self._screen("a", []), screen_events=[event])],
            "templates": [],
            "popups": [],
        }
        self.assertTrue(compare_specs(old, same)["equivalent"])

        changed = dict(event, actions=[dict(event["actions"][0], args="(D 5#6%1)")])
        new = {
            "screens": [dict(self._screen("a", []), screen_events=[changed])],
            "templates": [],
            "popups": [],
        }
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("screen_events" in d for d in report["differences"]))

    def test_widget_native_payload_difference(self) -> None:
        old = {
            "screens": [
                self._screen(
                    "a",
                    [
                        {
                            "type": "button",
                            "x": 0,
                            "y": 0,
                            "events": [
                                {
                                    "trigger": "click",
                                    "actions": [
                                        {
                                            "type": "native",
                                            "slot": "load_1",
                                            "args": "()",
                                            "signal": "clicked()",
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                )
            ],
            "templates": [],
            "popups": [],
        }
        new = json.loads(json.dumps(old))
        new["screens"][0]["widgets"][0]["events"][0]["actions"][0]["args"] = "(x)"
        report = compare_specs(old, new)
        self.assertFalse(report["equivalent"])
        self.assertTrue(any("events" in d for d in report["differences"]))


class _RecordingProject:
    """Minimal stand-in recording ``set_screen_property`` calls."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def has_i18n_table(self) -> bool:
        # This stub has no real ScreenList/i18n schema; title i18n writeback
        # is covered by the real-codec TestShowTemplateAndPopupTitleWriteback.
        return False

    def set_screen_property(
        self,
        screen_list_id: int,
        key: str,
        value: object,
        *,
        append_missing: bool = False,
        qtype: int | None = None,
    ) -> None:
        self.calls.append(
            {
                "screen_id": screen_list_id,
                "key": key,
                "value": value,
                "append_missing": append_missing,
                "qtype": qtype,
            }
        )


class TestRewriteScreenProperty(unittest.TestCase):
    """Byte-exact ScreenList.Data property replacement/append (no DLL)."""

    def test_append_background_brush_keeps_original_prefix(self) -> None:
        blob = build_minimal_screen_data("normal", "画面_1", qt_major=4)
        brush = screen_background_brush("#F0F0F0")
        new_blob = rewrite_screen_property(
            blob,
            SCREEN_BACKGROUND_KEY,
            brush,
            append_missing=True,
            qtype=QT_TYPE_QBRUSH,
            qt_major=4,
        )
        self.assertTrue(new_blob.startswith(blob))
        properties = parse_property_stream(new_blob, qt_major=4)
        self.assertEqual([p.key for p in properties][-1], SCREEN_BACKGROUND_KEY)
        self.assertEqual(properties[-1].qtype, QT_TYPE_QBRUSH)
        self.assertIsInstance(properties[-1].value, QBrushValue)
        self.assertEqual(properties[-1].value.color.to_hex_rgba(), "#F0F0F0")
        untouched = b"".join(
            encode_property_stream([p], qt_major=4) for p in properties[:-1]
        )
        self.assertEqual(untouched, blob)

    def test_replace_title_enabled_preserves_other_bytes(self) -> None:
        blob = build_minimal_screen_data("popup", "弹窗", qt_major=4)
        with_true = rewrite_screen_property(
            blob,
            SCREEN_TITLE_KEY,
            True,
            append_missing=True,
            qtype=1,
            qt_major=4,
        )
        with_false = rewrite_screen_property(
            with_true,
            SCREEN_TITLE_KEY,
            False,
            append_missing=True,
            qtype=1,
            qt_major=4,
        )
        properties = parse_property_stream(with_false, qt_major=4)
        self.assertIs(properties[-1].value, False)
        untouched = b"".join(
            encode_property_stream([p], qt_major=4) for p in properties[:-1]
        )
        self.assertEqual(untouched, blob)

    def test_missing_property_requires_append_flag_and_qtype(self) -> None:
        blob = build_minimal_screen_data("template", "模板", qt_major=4)
        brush = screen_background_brush("#112233")
        with self.assertRaises(HmiprojProjectError):
            rewrite_screen_property(blob, SCREEN_BACKGROUND_KEY, brush, qt_major=4)
        with self.assertRaises(HmiprojProjectError):
            rewrite_screen_property(
                blob,
                SCREEN_BACKGROUND_KEY,
                brush,
                append_missing=True,
                qt_major=4,
            )

    def test_qtype_guard_on_existing_property(self) -> None:
        blob = build_minimal_screen_data("template", "模板", qt_major=4)
        with self.assertRaises(HmiprojProjectError):
            rewrite_screen_property(blob, "zMaxValue", 2.0, qtype=QT_TYPE_QBRUSH)

    def test_source_brush_style_and_transform_are_kept(self) -> None:
        template = QBrushValue(
            style=1,
            color=QColorValue.from_hex("#000000"),
            transform=(2.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 1.0),
        )
        brush = screen_background_brush("#112233", template=template)
        self.assertEqual(brush.style, template.style)
        self.assertEqual(brush.transform, template.transform)
        self.assertEqual(brush.color.to_hex_rgba(), "#112233")


class TestGroupChildIds(unittest.TestCase):
    """Phase 23: parse/rewrite Group childIds without reordering."""

    @staticmethod
    def _blob(child_ids: str) -> bytes:
        return encode_property_stream(
            [
                WidgetProperty("section", 10, 0, "AbstractItem"),
                WidgetProperty("childIds", 10, 0, child_ids),
                WidgetProperty("zValue", 6, 0, 0.0),
                WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
            ],
            qt_major=4,
        )

    def test_parse_group_child_ids(self) -> None:
        self.assertEqual(
            parse_group_child_ids("125,127,123,121,122,"),
            [125, 127, 123, 121, 122],
        )
        self.assertEqual(parse_group_child_ids(None), [])
        self.assertEqual(parse_group_child_ids(""), [])
        with self.assertRaises(HmiprojProjectError):
            parse_group_child_ids(123)
        with self.assertRaises(HmiprojProjectError):
            parse_group_child_ids("1,not-an-id,")

    def test_rewrite_preserves_order_and_trailing_comma(self) -> None:
        blob = self._blob("125,127,123,")
        rewritten = rewrite_group_child_ids(
            blob, {125: 201, 127: 202, 123: 203}, qt_major=4
        )
        original_props = parse_property_stream(blob, qt_major=4)
        new_props = parse_property_stream(rewritten, qt_major=4)
        child = next(prop for prop in new_props if prop.key == "childIds")
        self.assertEqual(child.value, "201,202,203,")
        self.assertEqual(child.qtype, 10)
        for before, after in zip(original_props, new_props):
            if before.key == "childIds":
                continue
            self.assertEqual(
                encode_property_stream([before], qt_major=4),
                encode_property_stream([after], qt_major=4),
            )

    def test_rewrite_missing_and_identity(self) -> None:
        blob = self._blob("125,127,")
        with self.assertRaises(HmiprojProjectError):
            rewrite_group_child_ids(blob, {125: 201}, qt_major=4)
        self.assertIs(
            rewrite_group_child_ids(blob, {125: 125, 127: 127}, qt_major=4),
            blob,
        )


class TestGroupShellRebuild(unittest.TestCase):
    """Phase 23: provenance Group rows restore the source-mode container shell."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)
        self.exporter = HmiprojExporter(codec=self.codec)

    def _source(self, groups: dict[int, str] | None = None) -> Path:
        source = self.work / "source" / "group.hmiproj"
        source.parent.mkdir(parents=True, exist_ok=True)
        _seed_group_project(source, groups)
        return source

    def _spec(self, source: Path, label: str) -> Path:
        return _export_with_sidecar(
            self.exporter, source, self.work / f"{label}_spec.json"
        )

    def _groups(self, project: Path) -> list[dict[str, object]]:
        connection = sqlite3.connect(project)
        try:
            rows = connection.execute(
                'SELECT Id, Name, hex(Data) FROM "Screen" '
                "WHERE ClassName='Group' ORDER BY Id"
            ).fetchall()
        finally:
            connection.close()
        result: list[dict[str, object]] = []
        for row_id, name, hex_data in rows:
            props = parse_property_stream(
                bytes.fromhex(hex_data or ""), qt_major=4
            )
            child_prop = next(prop for prop in props if prop.key == "childIds")
            z_prop = next((prop for prop in props if prop.key == "zValue"), None)
            result.append(
                {
                    "id": row_id,
                    "name": name,
                    "child_ids": child_prop.value,
                    "z": z_prop.value if z_prop is not None else None,
                }
            )
        return result

    def _child_count(self, project: Path) -> int:
        connection = sqlite3.connect(project)
        try:
            return int(
                connection.execute(
                    'SELECT COUNT(*) FROM "Screen" WHERE ClassName='
                    "'Button'"
                ).fetchone()[0]
            )
        finally:
            connection.close()

    def test_export_records_group_provenance_and_skips_group_widget(self) -> None:
        source = self._source()
        result = self.exporter.export_project(source)
        self.assertEqual(result.groups_exported, 1)
        self.assertEqual(result.report()["groups"]["exported"], 1)
        self.assertEqual(len(result.spec["screens"][0]["widgets"]), 2)
        self.assertFalse(
            any(item["row_id"] == 3 for item in result.skipped_widgets)
        )
        groups = result.provenance["screens"][0]["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["source_screen_row_id"], 3)
        self.assertEqual(groups[0]["child_ids"], [1, 2])
        self.assertEqual(groups[0]["source_name"], "group_3")
        self.assertEqual(groups[0]["property_keys"][0], "section")

    def test_export_screen_records_groups(self) -> None:
        source = self._source()
        result = self.exporter.export_screen(source, 1)
        self.assertEqual(result.groups_exported, 1)
        groups = result.provenance["screens"][0]["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["child_ids"], [1, 2])

    def test_source_rebuild_restores_group_shell(self) -> None:
        source = self._source()
        for mode, label in (("single", "group_single"), ("per-operation", "group_legacy")):
            spec = self._spec(source, label)
            result = rebuild_from_spec(
                spec,
                source,
                self.work / f"out_{label}",
                codec=self.codec,
                transaction_mode=mode,
            )
            self.assertEqual(result.groups_rebuilt, 1)
            self.assertEqual(result.groups_skipped, 0)
            new_child_a = result.widget_id_map[1]
            new_child_b = result.widget_id_map[2]
            groups = self._groups(result.out_project)
            self.assertEqual(len(groups), 1)
            group = groups[0]
            self.assertEqual(
                group["child_ids"], f"{new_child_a},{new_child_b},"
            )
            self.assertEqual(group["name"], "group_3")
            self.assertEqual(group["z"], 0.0)
            self.assertGreater(int(group["id"]), max(new_child_a, new_child_b))
            self.assertEqual(self._child_count(result.out_project), 2)

    def test_multiple_groups_keep_their_own_children(self) -> None:
        source = self._source({3: "1,2,", 4: "2,1,"})
        spec = self._spec(source, "group_multi")
        result = rebuild_from_spec(
            spec, source, self.work / "out_multi", codec=self.codec
        )
        self.assertEqual(result.groups_rebuilt, 2)
        self.assertEqual(result.groups_skipped, 0)
        new_child_a = result.widget_id_map[1]
        new_child_b = result.widget_id_map[2]
        by_name = {group["name"]: group for group in self._groups(result.out_project)}
        self.assertEqual(
            by_name["group_3"]["child_ids"], f"{new_child_a},{new_child_b},"
        )
        self.assertEqual(
            by_name["group_4"]["child_ids"], f"{new_child_b},{new_child_a},"
        )

    def test_missing_child_skips_group_with_warning(self) -> None:
        source = self._source({3: "1,999,"})
        spec = self._spec(source, "group_missing")
        result = rebuild_from_spec(
            spec, source, self.work / "out_missing", codec=self.codec
        )
        self.assertEqual(result.groups_rebuilt, 0)
        self.assertEqual(result.groups_skipped, 1)
        self.assertEqual(self._groups(result.out_project), [])
        self.assertTrue(
            any("999" in warning and "not rebuilt" in warning for warning in result.warnings)
        )
        self.assertEqual(self._child_count(result.out_project), 2)

    def test_nested_group_skips_outer_group(self) -> None:
        source = self._source({3: "1,4,", 4: "1,"})
        spec = self._spec(source, "group_nested")
        result = rebuild_from_spec(
            spec, source, self.work / "out_nested", codec=self.codec
        )
        self.assertEqual(result.groups_rebuilt, 1)
        self.assertEqual(result.groups_skipped, 1)
        groups = self._groups(result.out_project)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["name"], "group_4")
        self.assertTrue(any("nested" in warning for warning in result.warnings))

    def test_no_source_skips_groups_with_warning(self) -> None:
        source = self._source()
        spec = self._spec(source, "group_nosource")
        result = rebuild_from_spec(
            spec,
            None,
            self.work / "out_nosource",
            base_project=source,
            codec=self.codec,
        )
        self.assertEqual(result.groups_rebuilt, 0)
        self.assertEqual(result.groups_skipped, 1)
        self.assertEqual(self._groups(result.out_project), [])
        self.assertTrue(
            any("only restored in source mode" in warning for warning in result.warnings)
        )
        self.assertEqual(self._child_count(result.out_project), 2)


class TestApplyScreenLevelProperties(unittest.TestCase):
    """Per-kind legality: bg_color on every kind, title_enabled popup-only."""

    def _spec(self) -> dict:
        return {
            "templates": [
                {
                    "screen_id": -40001,
                    "screen_name": "模板",
                    "screen_kind": "template",
                    "bg_color": "#112233",
                    "title_enabled": False,
                    "widgets": [],
                }
            ],
            "popups": [
                {
                    "screen_id": 2,
                    "screen_name": "弹窗",
                    "screen_kind": "popup",
                    "bg_color": "#445566",
                    "title_enabled": False,
                    "widgets": [],
                }
            ],
            "screens": [
                {
                    "screen_id": 1,
                    "screen_name": "画面",
                    "screen_kind": "normal",
                    "bg_color": "#778899",
                    "title_enabled": True,
                    "widgets": [],
                }
            ],
        }

    def test_writes_and_skips_by_kind(self) -> None:
        project = _RecordingProject()
        warnings: list[str] = []
        report = _apply_screen_level_properties(
            project,  # type: ignore[arg-type]
            self._spec(),
            {-40001: -40001, 2: 3, 1: 4},
            codec=None,  # type: ignore[arg-type]
            source_project=None,
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["written"], 3)
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_TITLE_KEY]["skipped"], 2)
        self.assertEqual(
            sum(report[SCREEN_TITLE_KEY]["skip_reasons"].values()), 2
        )
        self.assertEqual(warnings, [])

        by_target = {
            (call["screen_id"], call["key"]): call for call in project.calls
        }
        self.assertEqual(len(project.calls), 4)
        self.assertEqual(
            by_target[(-40001, SCREEN_BACKGROUND_KEY)]["qtype"], QT_TYPE_QBRUSH
        )
        self.assertEqual(
            by_target[(3, SCREEN_TITLE_KEY)]["qtype"], 1
        )
        self.assertIs(by_target[(3, SCREEN_TITLE_KEY)]["value"], False)
        self.assertNotIn((4, SCREEN_TITLE_KEY), by_target)
        self.assertNotIn((-40001, SCREEN_TITLE_KEY), by_target)
        self.assertEqual(
            by_target[(4, SCREEN_BACKGROUND_KEY)]["value"].color.to_hex_rgba(),
            "#778899",
        )
        self.assertTrue(
            all(call["append_missing"] for call in project.calls),
            project.calls,
        )

    def test_show_template_and_popup_title_writeback(self) -> None:
        spec = self._spec()
        spec["templates"][0]["show_template"] = False
        spec["templates"][0]["title"] = "模板标题"
        spec["popups"][0]["show_template"] = True
        spec["popups"][0]["title"] = "自定义标题"
        spec["screens"][0]["show_template"] = None
        spec["screens"][0]["title"] = "画面"  # equals screen_name -> skip
        project = _RecordingProject()
        warnings: list[str] = []
        report = _apply_screen_level_properties(
            project,  # type: ignore[arg-type]
            spec,
            {-40001: -40001, 2: 3, 1: 4},
            codec=None,  # type: ignore[arg-type]
            source_project=None,
            qt_major=4,
            warnings=warnings,
        )
        self.assertEqual(warnings, [])
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["skipped"], 1)
        self.assertEqual(
            sum(report[SCREEN_SHOW_TEMPLATE_KEY]["skip_reasons"].values()), 1
        )
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["skipped"], 2)
        self.assertEqual(
            sum(report[SCREEN_POPUP_TITLE_KEY]["skip_reasons"].values()), 2
        )
        # Existing backgroundBrush/isTitleEnabled semantics are untouched.
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["written"], 3)
        self.assertEqual(report[SCREEN_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_TITLE_KEY]["skipped"], 2)

        by_target = {
            (call["screen_id"], call["key"]): call for call in project.calls
        }
        self.assertEqual(
            by_target[(-40001, SCREEN_SHOW_TEMPLATE_KEY)]["qtype"], QT_TYPE_BOOL
        )
        self.assertIs(
            by_target[(-40001, SCREEN_SHOW_TEMPLATE_KEY)]["value"], False
        )
        self.assertTrue(
            by_target[(-40001, SCREEN_SHOW_TEMPLATE_KEY)]["append_missing"]
        )
        self.assertNotIn((3, SCREEN_SHOW_TEMPLATE_KEY), by_target)
        self.assertNotIn((4, SCREEN_SHOW_TEMPLATE_KEY), by_target)
        self.assertEqual(
            by_target[(3, SCREEN_POPUP_TITLE_KEY)]["qtype"], QT_TYPE_QSTRING
        )
        self.assertEqual(
            by_target[(3, SCREEN_POPUP_TITLE_KEY)]["value"], "自定义标题"
        )
        self.assertNotIn((4, SCREEN_POPUP_TITLE_KEY), by_target)
        self.assertNotIn((-40001, SCREEN_POPUP_TITLE_KEY), by_target)

    def test_non_bool_show_template_is_skipped_not_guessed(self) -> None:
        spec = self._spec()
        spec["screens"][0]["show_template"] = 9
        project = _RecordingProject()
        report = _apply_screen_level_properties(
            project,  # type: ignore[arg-type]
            spec,
            {-40001: -40001, 2: 3, 1: 4},
            codec=None,  # type: ignore[arg-type]
            source_project=None,
            qt_major=4,
            warnings=[],
        )
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["written"], 0)
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["skipped"], 1)
        self.assertFalse(
            any(call["key"] == SCREEN_SHOW_TEMPLATE_KEY for call in project.calls)
        )

    def test_no_bg_color_writes_nothing(self) -> None:
        spec = self._spec()
        for collection in ("templates", "popups", "screens"):
            for entry in spec[collection]:
                entry["bg_color"] = None
        project = _RecordingProject()
        report = _apply_screen_level_properties(
            project,  # type: ignore[arg-type]
            spec,
            {-40001: -40001, 2: 3, 1: 4},
            codec=None,  # type: ignore[arg-type]
            source_project=None,
            qt_major=4,
            warnings=[],
        )
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["written"], 0)
        self.assertEqual(
            {call["key"] for call in project.calls}, {SCREEN_TITLE_KEY}
        )
        self.assertEqual(len(project.calls), 1)


class TestRebuildGuards(unittest.TestCase):
    """Environment guards that do not touch the DLL."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def test_missing_provenance_sidecar_refused(self) -> None:
        spec_path = self.work / "spec.json"
        spec_path.write_text(
            json.dumps({"screens": [], "templates": [], "popups": []}),
            encoding="utf-8",
        )
        with self.assertRaises(Exception) as ctx:
            rebuild_from_spec(spec_path, self.work / "whatever.hmiproj", self.work / "out")
        self.assertIn("provenance side-car", str(ctx.exception))

    def test_missing_source_project_refused(self) -> None:
        spec_path = self.work / "spec.json"
        spec_path.write_text("{}", encoding="utf-8")
        sidecar = Path(str(spec_path) + ".provenance.json")
        sidecar.write_text(
            json.dumps({"version": 1, "screens": []}), encoding="utf-8"
        )
        with self.assertRaises(Exception) as ctx:
            rebuild_from_spec(spec_path, self.work / "nope.hmiproj", self.work / "out")
        self.assertIn("source project not found", str(ctx.exception))


#: Minimal plain-SQLite fixture for the batch-equivalence tests.
_QT_STRING = 10
_QT_INT = 2
_QT_DOUBLE = 6
_QT_POINT = 26
_QT_RECTF = 20

META_DATA = encode_property_stream(
    [
        WidgetProperty("Name", _QT_STRING, 0, "meta"),
        WidgetProperty("StartScreen", _QT_INT, 0, 1),
    ],
    qt_major=4,
)
NORMAL_DATA = build_minimal_screen_data("normal", "seed", qt_major=4)
TEMPLATE_DATA = build_minimal_screen_data("template", "seed_template", qt_major=4)
POPUP_DATA = build_minimal_screen_data("popup", "seed_popup", qt_major=4)
COPY_WIDGET_BLOB = encode_property_stream(
    [
        WidgetProperty("section", _QT_STRING, 0, "AbstractItem"),
        WidgetProperty("pos", _QT_POINT, 0, (10.0, 20.0)),
        WidgetProperty("geometry", _QT_RECTF, 0, (0.0, 0.0, 50.0, 20.0)),
        WidgetProperty("section", _QT_STRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)
DATA_WIDGET_BLOB = encode_property_stream(
    [
        WidgetProperty("section", _QT_STRING, 0, "AbstractItem"),
        WidgetProperty("zValue", _QT_DOUBLE, 0, 0.0),
        WidgetProperty("pos", _QT_POINT, 0, (0.0, 0.0)),
        WidgetProperty("section", _QT_STRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)
GROUP_BLOB = encode_property_stream(
    [
        WidgetProperty("section", _QT_STRING, 0, "AbstractItem"),
        WidgetProperty("childIds", _QT_STRING, 0, ""),
        WidgetProperty("zValue", _QT_DOUBLE, 0, 0.0),
        WidgetProperty("section", _QT_STRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)
#: A widget stream without ``zValue``: ``add_widget_data`` must reject it.
NO_ZVALUE_BLOB = encode_property_stream(
    [
        WidgetProperty("section", _QT_STRING, 0, "AbstractItem"),
        WidgetProperty("section", _QT_STRING, 0, "WidgetItemAnimation"),
    ],
    qt_major=4,
)


class _PlainSqliteCodec:
    """Test double running the generated SQL through the stdlib SQLite module.

    The vendor bridge returns every value as text (``hex(blob)`` in queries),
    so the stub does the same.  Writes execute exactly the statement list the
    caller passes, including the ``BEGIN``/``COMMIT`` wrapper, which lets the
    tests compare one-transaction and per-operation flows without the DLL.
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


def _seed_plain_project(path: Path) -> None:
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
                (1, "old_screen", NORMAL_DATA, -1),
                (2, "old_screen_2", NORMAL_DATA, -1),
                (-40001, "old_template", TEMPLATE_DATA, 2),
                (40000, "system_popup", POPUP_DATA, 1),
            ],
        )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1, "old_button", "Button", COPY_WIDGET_BLOB),
                (2, 1, "old_group", "Group", GROUP_BLOB),
            ],
        )
        connection.commit()
    finally:
        connection.close()


def _group_blob(child_ids: str) -> bytes:
    return encode_property_stream(
        [
            WidgetProperty("section", 10, 0, "AbstractItem"),
            WidgetProperty("childIds", 10, 0, child_ids),
            WidgetProperty("zValue", 6, 0, 0.0),
            WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
        ],
        qt_major=4,
    )


def _seed_group_project(path: Path, groups: dict[int, str] | None = None) -> None:
    """Seed one normal screen with two child buttons and Group rows."""

    group_map = groups or {3: "1,2,"}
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
            "VALUES (1, 'group_screen', ?, -1, NULL)",
            (NORMAL_DATA,),
        )
        rows = [
            (1, 1, "child_a", "Button", COPY_WIDGET_BLOB),
            (2, 1, "child_b", "Button", COPY_WIDGET_BLOB),
        ]
        for group_id, child_ids in sorted(group_map.items()):
            rows.append(
                (group_id, 1, f"group_{group_id}", "Group", _group_blob(child_ids))
            )
        connection.executemany(
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
            "VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()


def _dump_plain_project(path: Path) -> dict[str, list[tuple]]:
    connection = sqlite3.connect(path)
    try:
        return {
            "ScreenList": connection.execute(
                'SELECT Id, Name, hex(Data), Data IS NULL, FolderId, hex(Password) '
                'FROM "ScreenList" ORDER BY Id'
            ).fetchall(),
            "Screen": connection.execute(
                'SELECT Id, ScreenId, Name, ClassName, hex(Data), Data IS NULL '
                'FROM "Screen" ORDER BY Id'
            ).fetchall(),
            "function": connection.execute(
                'SELECT Id, TableId, Sender, Signal, Slot, Args '
                'FROM "function" ORDER BY Id'
            ).fetchall(),
        }
    finally:
        connection.close()


def _snapshot_rows_for_screens(
    path: Path, screen_list_ids: list[int]
) -> dict[str, list[tuple]]:
    """Rows owned by the given ``ScreenList`` ids (preserved-screen byte check)."""

    id_list = ", ".join(str(int(value)) for value in screen_list_ids)
    connection = sqlite3.connect(path)
    try:
        return {
            "ScreenList": connection.execute(
                'SELECT Id, Name, hex(Data), Data IS NULL, FolderId, hex(Password) '
                f'FROM "ScreenList" WHERE Id IN ({id_list}) ORDER BY Id'
            ).fetchall(),
            "Screen": connection.execute(
                'SELECT Id, ScreenId, Name, ClassName, hex(Data), Data IS NULL '
                f'FROM "Screen" WHERE ScreenId IN ({id_list}) ORDER BY Id'
            ).fetchall(),
            "function": connection.execute(
                'SELECT Id, TableId, Sender, Signal, Slot, Args '
                f'FROM "function" WHERE TableId IN ({id_list}) ORDER BY Id'
            ).fetchall(),
        }
    finally:
        connection.close()


def _run_batch_script(writer) -> None:  # noqa: ANN001 - shared single/batch script
    """Identical write sequence run through either the batch or the project."""

    def copy_widget(screen_list_id: int, *, x=None, y=None) -> int:
        if isinstance(writer, HmiprojWriteBatch):
            return writer.add_widget_copy(
                screen_list_id,
                class_name="Button",
                data=COPY_WIDGET_BLOB,
                source_name="old_button",
                x=x,
                y=y,
            )
        return writer.add_widget(
            screen_list_id,
            source_project=writer.path,
            source_screen_row_id=1,
            x=x,
            y=y,
        )

    normal = writer.create_screen("normal", "新画面")
    popup = writer.create_screen("popup", "新弹窗")
    template = writer.create_screen("template", "新模板")
    writer.set_screen_property(popup, "sceneRect", (0.0, 0.0, 640.0, 480.0))
    writer.bind_template(normal, template)

    group_id = writer.add_widget_data(normal, "Group", GROUP_BLOB, name="新组")
    copied = copy_widget(normal, x=15.0, y=25.0)
    writer.add_widget_data(normal, "Button", DATA_WIDGET_BLOB, name="新按钮")
    copy_widget(1)
    writer.add_event(
        normal,
        sender_screen_id=copied,
        slot="ActivateScreen",
        args=f"(新弹窗#{popup}%2)",
    )
    writer.add_event(normal, sender_screen_id=-1, slot="HideAllPopups", args="()")
    writer.set_screen_property(-1, "StartScreen", normal)
    writer.add_event(
        normal, sender_screen_id=group_id, slot="HidePopup", args=f"(新弹窗#{popup}%2)"
    )


class TestWriteBatchEquivalence(unittest.TestCase):
    """One-transaction batches must produce the per-operation rows exactly."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def _make_project(self, label: str) -> tuple[HmiprojProject, _PlainSqliteCodec]:
        path = self.work / label / "plain.hmiproj"
        path.parent.mkdir(parents=True)
        _seed_plain_project(path)
        codec = _PlainSqliteCodec()
        self.addCleanup(codec.close)
        return HmiprojProject(codec=codec, path=path, qt_major=4), codec

    def test_batch_rows_match_per_operation(self) -> None:
        single_project, single_codec = self._make_project("single")
        _run_batch_script(single_project)

        batch_project, batch_codec = self._make_project("batch")
        batch = batch_project.begin_batch()
        self.assertIsInstance(batch, HmiprojWriteBatch)
        _run_batch_script(batch)
        batch.commit()

        self.assertEqual(
            _dump_plain_project(single_project.path),
            _dump_plain_project(batch_project.path),
        )
        # The whole batch is one bridge call; the single path is many.
        self.assertEqual(len(batch_codec.write_calls), 1)
        self.assertGreater(len(single_codec.write_calls), 1)
        self.assertEqual(batch_codec.write_calls[0][0], "BEGIN")
        self.assertEqual(batch_codec.write_calls[0][-1], "COMMIT")
        # The Group childIds must keep the vendor trailing-comma format.
        connection = sqlite3.connect(batch_project.path)
        try:
            group_hex = connection.execute(
                'SELECT hex(Data) FROM "Screen" WHERE Id = 3'
            ).fetchone()[0]
        finally:
            connection.close()
        group_props = parse_property_stream(bytes.fromhex(group_hex), qt_major=4)
        child_ids = next(prop.value for prop in group_props if prop.key == "childIds")
        self.assertEqual(child_ids, "4,5,")

    def test_apply_statement_batch_wraps_one_transaction(self) -> None:
        project, codec = self._make_project("wrapper")
        project.apply_statement_batch(["DELETE FROM \"Screen\" WHERE 0"])
        self.assertEqual(
            codec.write_calls,
            [["BEGIN", 'DELETE FROM "Screen" WHERE 0', "COMMIT"]],
        )
        codec.write_calls.clear()
        project.apply_statement_batch([])
        self.assertEqual(codec.write_calls, [])

    def test_ids_allocate_from_post_clear_state(self) -> None:
        project, _codec = self._make_project("clear_ids")
        connection = sqlite3.connect(project.path)
        try:
            connection.execute(
                'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") '
                "VALUES (50, 'survivor', NULL, -1, NULL)"
            )
            connection.execute(
                'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") '
                "VALUES (7, 50, 'survivor_widget', 'Button', NULL)"
            )
            connection.execute(
                'INSERT INTO "function" ("Id", "TableId", "Sender", "Signal", "Slot", "Args") '
                "VALUES (5, 1, 1, 'clicked()', 'HidePopup', '()')"
            )
            connection.execute(
                'INSERT INTO "function" ("Id", "TableId", "Sender", "Signal", "Slot", "Args") '
                "VALUES (9, 50, 7, 'clicked()', 'HidePopup', '()')"
            )
            connection.commit()
        finally:
            connection.close()
        excluded = [1, 2, -40001]
        batch = project.begin_batch(excluded_screen_list_ids=excluded)
        batch.append_statements(build_clear_screen_statements(excluded))
        first = batch.create_screen("normal", "一号")
        second = batch.create_screen("normal", "二号")
        template = batch.create_screen("template", "模板")
        widget = batch.add_widget_data(first, "Button", DATA_WIDGET_BLOB, name="w")
        event = batch.add_event(first, sender_screen_id=widget, slot="HidePopup", args="()")
        batch.commit()
        # Cleared rows 1/2/-40001 must not influence id allocation: the
        # surviving rows 50/7/9 give screens 51/52, widget 8 and event 10.
        self.assertEqual((first, second, template), (51, 52, -40001))
        self.assertEqual((widget, event), (8, 10))

    def test_failed_zvalue_rewrite_does_not_consume_widget_id(self) -> None:
        project, _codec = self._make_project("zvalue")
        project.create_screen("normal", "目标")
        batch = project.begin_batch()
        screen_id = batch.create_screen("normal", "批目标")
        with self.assertRaises(Exception):
            batch.add_widget_data(screen_id, "Button", NO_ZVALUE_BLOB)
        widget_id = batch.add_widget_data(
            screen_id, "Button", DATA_WIDGET_BLOB, name="正常钮"
        )
        batch.commit()
        # Seed MAX(Screen.Id) is 2, so the failed insert must not burn id 3.
        self.assertEqual(widget_id, 3)

    def test_batch_commit_refuses_double_commit(self) -> None:
        project, _codec = self._make_project("double")
        batch = project.begin_batch()
        batch.create_screen("normal", "一次性")
        batch.commit()
        with self.assertRaises(Exception):
            batch.commit()


@unittest.skipUnless(INTEGRATION_READY, "vendor DLL / demo / v5 sample not in place")
class TestPartialSpecGuard(unittest.TestCase):
    """v0.7.5 D1: a source-mode spec must not silently clear unlisted screens.

    The plain seed carries two normal screens (ids 1, 2) and one template
    (``-40001``); the full export lists all three.  Trimming the spec to one
    normal screen reproduces the "append a screen to a real project" attempt
    whose clear pass used to wipe the other rows.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)

        self.source = self.work / "guard_base" / "plain.hmiproj"
        self.source.parent.mkdir(parents=True)
        _seed_plain_project(self.source)
        # Widgets are irrelevant to the guard; dropping the Screen rows keeps
        # the exported spec minimal and the rebuild free of copy noise.
        connection = sqlite3.connect(self.source)
        try:
            connection.execute('DELETE FROM "Screen"')
            connection.commit()
        finally:
            connection.close()

        self.exporter = HmiprojExporter(codec=self.codec)
        self.full_spec_path = _export_with_sidecar(
            self.exporter, self.source, self.work / "full_spec.json"
        )
        self.full_spec = json.loads(
            self.full_spec_path.read_text(encoding="utf-8")
        )

    def _write_spec(self, spec: dict, label: str) -> Path:
        path = self.work / f"{label}.json"
        path.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        Path(str(path) + ".provenance.json").write_text(
            Path(str(self.full_spec_path) + ".provenance.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
        return path

    def _spec_with(self, keep_ids: set[int], label: str) -> Path:
        spec = copy.deepcopy(self.full_spec)
        for collection in (
            "templates",
            "screen_in_screens",
            "popups",
            "keyboards",
            "screens",
        ):
            spec[collection] = [
                entry
                for entry in spec.get(collection) or []
                if int(entry.get("screen_id", -99999)) in keep_ids
            ]
        kept = [
            entry["screen_name"]
            for collection in ("templates", "popups", "screens")
            for entry in spec.get(collection) or []
            if entry.get("screen_name")
        ]
        spec["start_screen"] = kept[0] if kept else None
        return self._write_spec(spec, label)

    def test_partial_source_spec_is_refused_with_counts(self) -> None:
        spec_path = self._spec_with({1}, "partial")
        out_dir = self.work / "refused_out"
        with self.assertRaises(HmiprojRebuildError) as ctx:
            rebuild_from_spec(spec_path, self.source, out_dir, codec=self.codec)
        message = str(ctx.exception)
        # 1 of 3 base screens listed; ids 2 (normal) and -40001 (template).
        self.assertIn("1/3", message)
        self.assertIn("2 screen(s)", message)
        self.assertIn("-40001", message)
        self.assertIn("allow_partial=True", message)
        # The refusal happens before the copy: no output project was produced.
        self.assertFalse(out_dir.exists())
        self.assertFalse((out_dir / self.source.name).exists())

    def test_allow_partial_keeps_legacy_clear_behaviour(self) -> None:
        spec_path = self._spec_with({1}, "partial_opt_in")
        result = rebuild_from_spec(
            spec_path,
            self.source,
            self.work / "opt_in_out",
            codec=self.codec,
            allow_partial=True,
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screens_created, 1)
        self.assertEqual(set(result.cleared_screen_ids), {1, 2, -40001})
        self.assertEqual(result.preserved_screen_ids, ())
        # Only the rebuilt normal screen survives in the positive segment; the
        # unlisted normal screen and the template were cleared as before.
        self.assertEqual(
            self.codec.query(
                result.out_project,
                'SELECT Id, Name FROM "ScreenList" '
                "WHERE FolderId = -1 AND Id > 0 ORDER BY Id",
            ),
            [["1", "old_screen"]],
        )
        self.assertEqual(
            self.codec.query(
                result.out_project,
                'SELECT Id FROM "ScreenList" WHERE Id IN (-40001, 2)',
            ),
            [],
        )

    def test_complete_spec_is_unaffected(self) -> None:
        result = rebuild_from_spec(
            self.full_spec_path,
            self.source,
            self.work / "full_out",
            codec=self.codec,
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screens_created, 3)
        self.assertEqual(set(result.cleared_screen_ids), {1, 2, -40001})

    def test_compiled_no_source_rebuild_is_not_gated(self) -> None:
        # ``--no-source`` intentionally builds a new project on a template
        # base, so omitting the base's template is not data loss.
        spec_path = self._spec_with({1, 2}, "no_source")
        result = rebuild_from_spec(
            spec_path,
            None,
            self.work / "no_source_out",
            base_project=self.source,
            codec=self.codec,
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(result.screens_created, 2)
        self.assertIn(-40001, result.cleared_screen_ids)


class TestPreservedScreenKinds(unittest.TestCase):
    """Phase 22: picture-in-picture / keyboard rows survive the clear pass."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)

        self.source = self.work / "preserve_base" / "plain.hmiproj"
        self.source.parent.mkdir(parents=True)
        _seed_plain_project(self.source)
        # The seed's widget rows belong to the normal screens; drop them so a
        # later ``--no-source`` rebuild does not depend on widget compilation.
        connection = sqlite3.connect(self.source)
        try:
            connection.execute('DELETE FROM "Screen"')
            connection.commit()
        finally:
            connection.close()

        project = HmiprojProject(codec=self.codec, path=self.source, qt_major=4)
        self.sis_id = project.create_screen("screen_in_screen", "画面中画面_1")
        self.keyboard_id = project.create_screen("keyboard", "键盘画面_1")
        sis_widget = project.add_widget_data(
            self.sis_id, "Button", DATA_WIDGET_BLOB, name="sis_button"
        )
        project.add_event(
            self.sis_id,
            sender_screen_id=sis_widget,
            slot="ActivateScreen",
            args="(old_screen#1%2)",
        )
        keyboard_widget = project.add_widget_data(
            self.keyboard_id, "Button", DATA_WIDGET_BLOB, name="kb_button"
        )
        project.add_event(
            self.keyboard_id,
            sender_screen_id=keyboard_widget,
            slot="HidePopup",
            args="()",
        )
        self.preserved_ids = [self.sis_id, self.keyboard_id]
        self.before = _snapshot_rows_for_screens(self.source, self.preserved_ids)

        self.exporter = HmiprojExporter(codec=self.codec)
        self.spec_path = _export_with_sidecar(
            self.exporter, self.source, self.work / "preserve_spec.json"
        )

    def test_export_carries_both_kinds_and_source_rebuild_preserves_them(self) -> None:
        export = self.exporter.export_project(self.source)
        self.assertEqual(
            [item["kind"] for item in export.skipped_screens if item["code"] == "UNSUPPORTED_SCREEN_KIND"],
            [],
        )
        self.assertEqual(len(export.spec["screen_in_screens"]), 1)
        self.assertEqual(len(export.spec["keyboards"]), 1)

        out_dir = self.work / "preserve_out" / "plain"
        result = rebuild_from_spec(
            self.spec_path, self.source, out_dir, codec=self.codec
        )
        self.assertTrue(result.integrity_ok)
        self.assertEqual(
            result.preserved_screen_ids, (self.sis_id, self.keyboard_id)
        )
        self.assertNotIn(self.sis_id, result.cleared_screen_ids)
        self.assertNotIn(self.keyboard_id, result.cleared_screen_ids)
        self.assertIn(1, result.cleared_screen_ids)
        self.assertIn(2, result.cleared_screen_ids)
        self.assertIn(-40001, result.cleared_screen_ids)

        # Preserved rows are identity-mapped so spec events can still target
        # them without the old id being reported as "not part of the rebuild".
        for preserved_id in self.preserved_ids:
            self.assertEqual(result.screen_id_map[preserved_id], preserved_id)
        rebuilt_positive = [
            new
            for old, new in result.screen_id_map.items()
            if old not in self.preserved_ids and new > 0
        ]
        self.assertTrue(rebuilt_positive)
        # New ids continue after the preserved positive ids; the preserved
        # rows are never reused for a rebuilt screen.
        self.assertGreater(min(rebuilt_positive), max(self.preserved_ids))

        # Preserved rows, widgets and events keep their exact bytes.
        self.assertEqual(
            _snapshot_rows_for_screens(result.out_project, self.preserved_ids),
            self.before,
        )

        # The normal screens are rebuilt under fresh ids; the old rows are gone.
        new_normal = result.screen_id_map[1]
        self.assertEqual(
            self.codec.query(
                result.out_project,
                f'SELECT Name FROM "ScreenList" WHERE Id = {int(new_normal)}',
            ),
            [["old_screen"]],
        )
        self.assertEqual(
            self.codec.query(
                result.out_project,
                'SELECT Id FROM "ScreenList" WHERE Id IN (1, 2)',
            ),
            [],
        )

        warnings = "\n".join(result.warnings)
        self.assertIn("screen_in_screen", warnings)
        self.assertIn("EmbedScreenView.screenId", warnings)
        self.assertIn("KeyboardScreenId", warnings)

        # Re-export skips the same unsupported kinds, so preservation is a
        # separate category rather than a missing/cleared screen difference.
        old_spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        new_spec = self.exporter.export_project(result.out_project).spec
        comparison = compare_specs(old_spec, new_spec)
        self.assertTrue(comparison["equivalent"], comparison["differences"])

    def test_preserved_identity_mapping_keeps_event_targets(self) -> None:
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        normal = next(entry for entry in spec["screens"] if entry["screen_id"] == 1)
        normal["screen_events"] = [
            {
                "trigger": "loaded()",
                "signal": "loaded()",
                "actions": [
                    {
                        "type": "navigate",
                        "screen_id": self.sis_id,
                        "target_screen": "画面中画面_1",
                    },
                    # No old id: the name fallback must hit the identity map.
                    {"type": "navigate", "target_screen": "画面中画面_1"},
                ],
            }
        ]
        identity_spec = self.work / "preserve_identity_spec.json"
        identity_spec.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        Path(str(identity_spec) + ".provenance.json").write_text(
            self.spec_path.with_name(self.spec_path.name + ".provenance.json")
            .read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        result = rebuild_from_spec(
            identity_spec,
            self.source,
            self.work / "preserve_identity_out" / "plain",
            codec=self.codec,
        )
        new_normal = result.screen_id_map[1]
        rows = self.codec.query(
            result.out_project,
            f'SELECT TableId, Sender, Slot, Args FROM "function" '
            f'WHERE TableId = {int(new_normal)} ORDER BY Id',
        )
        self.assertEqual(len(rows), 2)
        expected_args = f"(画面中画面_1#{self.sis_id}%2)"
        for table_id, sender, slot, args in rows:
            self.assertEqual(int(table_id), int(new_normal))
            self.assertEqual(int(sender), -1)
            self.assertEqual(slot, "ActivateScreen")
            self.assertEqual(args, expected_args)
        self.assertEqual(
            [w for w in result.warnings if "not part of the rebuild set" in w],
            [],
        )

    def test_repeat_rebuild_recreates_special_kinds_without_duplicates(self) -> None:
        first = rebuild_from_spec(
            self.spec_path,
            self.source,
            self.work / "preserve_first" / "plain",
            codec=self.codec,
        )
        # Rebuild the rebuilt project (--no-source) from the same spec.  The
        # spec now carries screen_in_screen/keyboard rows, so --no-source
        # clears the preserved base rows and recreates them from the DSL
        # instead of preserving them; each kind must still appear exactly once.
        second = rebuild_from_spec(
            self.spec_path,
            None,
            self.work / "preserve_second" / "plain",
            base_project=first.out_project,
            codec=self.codec,
        )
        self.assertEqual(second.preserved_screen_ids, ())
        self.assertIn(self.sis_id, second.cleared_screen_ids)
        self.assertIn(self.keyboard_id, second.cleared_screen_ids)

        new_sis = second.screen_id_map[self.sis_id]
        new_keyboard = second.screen_id_map[self.keyboard_id]
        rows = self.codec.query(
            second.out_project,
            'SELECT sl.Id, sl.FolderId, sl.Name FROM "ScreenList" sl '
            f'WHERE sl.Id IN ({new_sis}, {new_keyboard}) ORDER BY sl.FolderId',
        )
        self.assertEqual(
            [(int(row[1]), row[2]) for row in rows],
            [(0, "画面中画面_1"), (3, "键盘画面_1")],
        )
        for screen_id in (new_sis, new_keyboard):
            self.assertEqual(
                len(
                    self.codec.query(
                        second.out_project,
                        f'SELECT Id FROM "Screen" WHERE ScreenId = {screen_id}',
                    )
                ),
                1,
            )
            self.assertEqual(
                len(
                    self.codec.query(
                        second.out_project,
                        f'SELECT Id FROM "function" WHERE TableId = {screen_id}',
                    )
                ),
                1,
            )


class TestShowTemplateAndPopupTitleWriteback(unittest.TestCase):
    """Phase 22: ``show_template``/``title`` are written only when explicit."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = _PlainSqliteCodec()
        self.addCleanup(self.codec.close)

        self.source = self.work / "property_base" / "plain.hmiproj"
        self.source.parent.mkdir(parents=True)
        _seed_plain_project(self.source)
        # Popup titles are i18n-backed; the editor resolves the display text
        # through this table (the real V1R7 schema has i18n_1..i18n_16).
        connection = sqlite3.connect(self.source)
        try:
            connection.execute(
                'CREATE TABLE "i18n" ("Id" INTEGER PRIMARY KEY AUTOINCREMENT, '
                '"ClassName" TEXT, "RefId" TEXT, "propName" TEXT, '
                '"i18n_1" TEXT, "i18n_2" TEXT, "i18n_3" TEXT)'
            )
            connection.commit()
        finally:
            connection.close()
        project = HmiprojProject(codec=self.codec, path=self.source, qt_major=4)
        self.popup_custom = project.create_screen("popup", "弹窗_1")
        self.popup_same = project.create_screen("popup", "弹窗_2")

        exporter = HmiprojExporter(codec=self.codec)
        self.spec_path = _export_with_sidecar(
            exporter, self.source, self.work / "property_spec.json"
        )
        spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
        by_id = {
            int(entry["screen_id"]): entry
            for collection in ("screens", "templates", "popups")
            for entry in spec[collection]
        }
        by_id[1]["show_template"] = False
        by_id[2]["show_template"] = True
        by_id[-40001]["show_template"] = False
        by_id[self.popup_custom]["title"] = "自定义标题"
        by_id[self.popup_same]["title"] = "弹窗_2"
        # popup_same keeps ``title`` equal to its screen name: no write.
        self.spec_path.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        self.result = rebuild_from_spec(
            self.spec_path,
            self.source,
            self.work / "property_out" / "plain",
            codec=self.codec,
        )

    def _screen_data(self, screen_list_id: int) -> bytes:
        rows = self.codec.query(
            self.result.out_project,
            f'SELECT hex(Data) FROM "ScreenList" WHERE Id = {int(screen_list_id)}',
        )
        return bytes.fromhex(rows[0][0] or "")

    def _properties(self, screen_list_id: int) -> dict[str, object]:
        return {
            prop.key: prop
            for prop in parse_property_stream(
                self._screen_data(screen_list_id), qt_major=4
            )
        }

    def test_explicit_values_roundtrip_and_defaults_keep_bytes(self) -> None:
        self.assertTrue(self.result.integrity_ok)
        report = self.result.screen_properties
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["written"], 2)
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_SHOW_TEMPLATE_KEY]["skipped"], 1)
        self.assertEqual(
            sum(report[SCREEN_SHOW_TEMPLATE_KEY]["skip_reasons"].values()), 1
        )
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_POPUP_TITLE_KEY]["skipped"], 1)
        self.assertEqual(
            sum(report[SCREEN_POPUP_TITLE_KEY]["skip_reasons"].values()), 1
        )
        self.assertEqual(report[SCREEN_TITLE_I18N_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_TITLE_I18N_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_TITLE_I18N_KEY]["skipped"], 0)
        self.assertEqual(
            [w for w in self.result.warnings if "was not written" in w], []
        )

        new_normal_false = self.result.screen_id_map[1]
        expected = rewrite_screen_property(
            build_minimal_screen_data("normal", "old_screen", qt_major=4),
            SCREEN_SHOW_TEMPLATE_KEY,
            False,
            qtype=QT_TYPE_BOOL,
            qt_major=4,
        )
        self.assertEqual(self._screen_data(new_normal_false), expected)
        show = self._properties(new_normal_false)[SCREEN_SHOW_TEMPLATE_KEY]
        self.assertIs(show.value, False)
        self.assertEqual(show.qtype, QT_TYPE_BOOL)

        # True/None never touch the minimal normal stream (showTemplate=True).
        new_normal_true = self.result.screen_id_map[2]
        self.assertEqual(
            self._screen_data(new_normal_true),
            build_minimal_screen_data("normal", "old_screen_2", qt_major=4),
        )
        self.assertIs(
            self._properties(new_normal_true)[SCREEN_SHOW_TEMPLATE_KEY].value,
            True,
        )

        # Template minimal data has no showTemplate: the explicit False is
        # appended (qtype bool), leaving the original prefix untouched.
        new_template = self.result.screen_id_map[-40001]
        template_blob = build_minimal_screen_data(
            "template", "old_template", qt_major=4
        )
        expected_template = rewrite_screen_property(
            template_blob,
            SCREEN_SHOW_TEMPLATE_KEY,
            False,
            append_missing=True,
            qtype=QT_TYPE_BOOL,
            qt_major=4,
        )
        self.assertTrue(expected_template.startswith(template_blob))
        self.assertEqual(self._screen_data(new_template), expected_template)
        self.assertIs(
            self._properties(new_template)[SCREEN_SHOW_TEMPLATE_KEY].value,
            False,
        )

        # A popup title that differs from the screen name is written; the
        # equal one is skipped.  isTitleEnabled is appended by the pre-existing
        # popup-only write-back (title_enabled defaults to True on export).
        new_popup_custom = self.result.screen_id_map[self.popup_custom]
        popup_base = build_minimal_screen_data("popup", "弹窗_1", qt_major=4)
        with_title_enabled = rewrite_screen_property(
            popup_base,
            SCREEN_TITLE_KEY,
            True,
            append_missing=True,
            qtype=QT_TYPE_BOOL,
            qt_major=4,
        )
        expected_popup = rewrite_screen_property(
            with_title_enabled,
            SCREEN_POPUP_TITLE_KEY,
            "自定义标题",
            qtype=QT_TYPE_QSTRING,
            qt_major=4,
        )
        self.assertEqual(self._screen_data(new_popup_custom), expected_popup)
        popup_props = self._properties(new_popup_custom)
        self.assertEqual(
            popup_props[SCREEN_POPUP_TITLE_KEY].value, "自定义标题"
        )
        self.assertEqual(
            popup_props[SCREEN_POPUP_TITLE_KEY].qtype, QT_TYPE_QSTRING
        )
        self.assertNotIn(SCREEN_SHOW_TEMPLATE_KEY, popup_props)

        # The editor resolves the popup title through the i18n table; the
        # custom-title popup gets exactly one row, the equal-name popup none.
        i18n_rows = self.codec.query(
            self.result.out_project,
            'SELECT Id, ClassName, RefId, propName, i18n_2 FROM "i18n" '
            "WHERE ClassName='ScreenList' AND propName='title' ORDER BY Id",
        )
        self.assertEqual(len(i18n_rows), 1)
        i18n_row = i18n_rows[0]
        self.assertEqual(i18n_row[1], "ScreenList")
        self.assertEqual(int(i18n_row[2]), new_popup_custom)
        self.assertEqual(i18n_row[3], "title")
        self.assertEqual(i18n_row[4], "自定义标题")

        new_popup_same = self.result.screen_id_map[self.popup_same]
        popup_same_base = build_minimal_screen_data("popup", "弹窗_2", qt_major=4)
        expected_same = rewrite_screen_property(
            popup_same_base,
            SCREEN_TITLE_KEY,
            True,
            append_missing=True,
            qtype=QT_TYPE_BOOL,
            qt_major=4,
        )
        self.assertEqual(self._screen_data(new_popup_same), expected_same)
        self.assertEqual(
            self._properties(new_popup_same)[SCREEN_POPUP_TITLE_KEY].value,
            "弹窗_2",
        )
        self.assertNotIn(SCREEN_SHOW_TEMPLATE_KEY, self._properties(new_popup_same))

    def _i18n_rows(self, project: Path) -> list[list]:
        return self.codec.query(
            project,
            'SELECT Id, ClassName, RefId, propName, i18n_2 FROM "i18n" '
            "WHERE ClassName='ScreenList' AND propName='title' ORDER BY Id",
        )

    def test_i18n_row_in_per_operation_mode(self) -> None:
        result = rebuild_from_spec(
            self.spec_path,
            self.source,
            self.work / "property_out_legacy" / "plain",
            codec=self.codec,
            transaction_mode="per-operation",
        )
        new_popup = result.screen_id_map[self.popup_custom]
        rows = self._i18n_rows(result.out_project)
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0][2]), new_popup)
        self.assertEqual(rows[0][4], "自定义标题")

    def test_missing_i18n_table_skips_with_reason(self) -> None:
        connection = sqlite3.connect(self.source)
        try:
            connection.execute('DROP TABLE "i18n"')
            connection.commit()
        finally:
            connection.close()
        result = rebuild_from_spec(
            self.spec_path,
            self.source,
            self.work / "property_out_no_i18n" / "plain",
            codec=self.codec,
        )
        report = result.screen_properties[SCREEN_TITLE_I18N_KEY]
        self.assertEqual(report["written"], 0)
        self.assertEqual(report["skipped"], 1)
        self.assertTrue(
            any("no i18n table" in reason for reason in report["skip_reasons"])
        )
        # ScreenList.Data still carries the title; only the editor i18n row is
        # unavailable in this project shape.
        new_popup = result.screen_id_map[self.popup_custom]
        rows = self.codec.query(
            result.out_project,
            f'SELECT hex(Data) FROM "ScreenList" WHERE Id = {int(new_popup)}',
        )
        props = {
            prop.key: prop
            for prop in parse_property_stream(
                bytes.fromhex(rows[0][0] or ""), qt_major=4
            )
        }
        self.assertEqual(props[SCREEN_POPUP_TITLE_KEY].value, "自定义标题")


@unittest.skipUnless(INTEGRATION_READY, "vendor DLL / demo / v5 sample / sqlite key not in place")
class TestRebuildRoundtrip(unittest.TestCase):
    """Integration: export -> rebuild -> re-export -> structural equivalence."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.exporter = HmiprojExporter(codec=self.codec)

    def _export_spec(self, project: Path, label: str) -> Path:
        return _export_with_sidecar(
            self.exporter, project, self.work / f"{label}_spec.json"
        )

    def _read_function_rows(self, project: Path) -> list[list]:
        return self.codec.query(
            project,
            'SELECT TableId, Sender, Signal, Slot, Args FROM "function" ORDER BY Id',
        )

    def _logical_dump(self, project: Path) -> dict[str, list[list]]:
        """Every row the rebuild may touch, ordered by primary key."""

        dump = {
            "ScreenList": self.codec.query(
                project,
                'SELECT Id, Name, hex(Data), Data IS NULL, FolderId, '
                'Password IS NULL, hex(Password) FROM "ScreenList" ORDER BY Id',
            ),
            "Screen": self.codec.query(
                project,
                'SELECT Id, ScreenId, Name, ClassName, hex(Data), Data IS NULL '
                'FROM "Screen" ORDER BY Id',
            ),
            "function": self.codec.query(
                project,
                'SELECT Id, TableId, Sender, hex(Signal), hex(Slot), hex(Args) '
                'FROM "function" ORDER BY Id',
            ),
        }
        tables = {
            row[0]
            for row in self.codec.query(
                project, "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "TableTrigger" in tables:
            dump["TableTrigger"] = self.codec.query(
                project, 'SELECT * FROM "TableTrigger" ORDER BY rowid'
            )
        if "i18n" in tables:
            dump["i18n"] = self.codec.query(
                project, 'SELECT * FROM "i18n" ORDER BY Id'
            )
        return dump

    def test_single_transaction_matches_per_operation(self) -> None:
        """The one-transaction rebuild produces the per-operation rows byte-for-byte."""

        spec_path = self._export_spec(V5_PROJECT, "v5_equiv")
        single_dir = self.work / "equiv_single" / "itpeasy_test1"
        legacy_dir = self.work / "equiv_legacy" / "itpeasy_test1"
        single = rebuild_from_spec(spec_path, V5_PROJECT, single_dir)
        legacy = rebuild_from_spec(
            spec_path,
            V5_PROJECT,
            legacy_dir,
            transaction_mode="per-operation",
        )

        self.assertEqual(single.transactions, "single")
        self.assertEqual(legacy.transactions, "per-operation")
        self.assertEqual(single.screens_created, legacy.screens_created)
        self.assertEqual(single.widgets_created, legacy.widgets_created)
        self.assertEqual(single.events_created, legacy.events_created)
        self.assertEqual(single.screen_id_map, legacy.screen_id_map)
        self.assertEqual(single.widget_id_map, legacy.widget_id_map)
        self.assertEqual(tuple(single.warnings), tuple(legacy.warnings))
        self.assertEqual(
            self._logical_dump(single.out_project),
            self._logical_dump(legacy.out_project),
        )
        self.assertTrue(single.integrity_ok)
        self.assertTrue(legacy.integrity_ok)

    def test_rebuild_v5_roundtrip(self) -> None:
        source_sha256_before = _sha256(V5_PROJECT)
        spec_path = self._export_spec(V5_PROJECT, "v5")
        out_dir = self.work / "v5_rebuilt" / "itpeasy_test1"
        result = rebuild_from_spec(spec_path, V5_PROJECT, out_dir)

        self.assertEqual(result.screens_created, 2)
        self.assertEqual(result.widgets_created, 1)
        self.assertEqual(result.events_created, 1)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        # The source project must be untouched (read-only access).
        self.assertEqual(result.source_sha256, source_sha256_before)
        self.assertEqual(_sha256(V5_PROJECT), source_sha256_before)
        # v5 has exactly two visible screens (画面_1 / 画面_1-副本); system
        # popups 40000/40001 and the metadata row are kept by the clear rule.
        self.assertEqual(len(result.cleared_screen_ids), 2)

        # The rebuilt event must point at the *new* copy id, which exists.
        project = HmiprojProject(codec=self.codec, path=result.out_project)
        rows = self._read_function_rows(result.out_project)
        self.assertEqual(len(rows), 1)
        table_id, sender, signal, slot, args = rows[0]
        self.assertEqual(signal, "clicked()")
        self.assertEqual(slot, "ActivateScreen")
        self.assertIn("%2)", str(args))
        # codec.query returns text columns; normalise before map lookups.
        self.assertIn(int(table_id), result.screen_id_map.values())
        self.assertIn(int(sender), result.widget_id_map.values())

        # Structural equivalence between the two exports (ids drift by design).
        old_spec = self.exporter.export_project(V5_PROJECT).spec
        new_spec = self.exporter.export_project(result.out_project).spec
        report = compare_specs(old_spec, new_spec)
        self.assertTrue(report["equivalent"], report["differences"])
        self.assertEqual(report["screens"]["screens"]["old"], 2)
        self.assertEqual(report["screens"]["screens"]["new"], 2)

    def test_rebuild_demo_roundtrip(self) -> None:
        source_sha256_before = _sha256(DEMO_PROJECT)
        spec_path = self._export_spec(DEMO_PROJECT, "demo")
        out_dir = self.work / "demo_rebuilt" / "demo"
        result = rebuild_from_spec(spec_path, DEMO_PROJECT, out_dir)

        # The vendor demo exports 10 screens / 91 widgets / 11 events (Phase 27:
        # the two script/timer rows are semantic actions that keep their raw
        # function text across the rebuild).
        self.assertEqual(result.screens_created, 10)
        self.assertEqual(result.widgets_created, 91)
        self.assertEqual(result.events_created, 11)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.source_sha256, source_sha256_before)
        self.assertEqual(_sha256(DEMO_PROJECT), source_sha256_before)
        failed_copies = [
            w for w in result.warnings if "widget copy failed" in w or "event write failed" in w
        ]
        self.assertEqual(failed_copies, [], list(result.warnings)[:5])

        # Semantic script/variable actions keep the exact source text across the
        # rebuild (slot -> (signal, args)).
        semantic_rows = {
            row[3]: (row[2], row[4])
            for row in self._read_function_rows(result.out_project)
            if row[3] in ("load_1", "Random")
        }
        self.assertEqual(semantic_rows["load_1"], ("loaded()", "()"))
        self.assertEqual(semantic_rows["Random"], ("timeout()", "(D 5#6%1)"))

        old_spec = self.exporter.export_project(DEMO_PROJECT).spec
        new_spec = self.exporter.export_project(result.out_project).spec
        report = compare_specs(old_spec, new_spec)
        self.assertTrue(report["equivalent"], report["differences"][:5])
        # compare_specs counts per collection: 9 normal screens + 1 template.
        self.assertEqual(report["screens"]["screens"]["new"], 9)
        self.assertEqual(report["screens"]["templates"]["new"], 1)

    def _v5_copy_with_screen_events(self) -> Path:
        source_dir = self.work / "v5_screen_events_source" / V5_PROJECT.parent.name
        shutil.copytree(V5_PROJECT.parent, source_dir)
        source_project = source_dir / V5_PROJECT.name
        project = HmiprojProject(codec=self.codec, path=source_project)
        # v5 screen 2 ("画面_1-副本") has zero widget rows; both a native
        # script event and a mapped navigation are attached to the screen.
        project.add_event(
            2, sender_screen_id=-1, slot="load_1", args="()", signal="loaded()"
        )
        project.add_event(
            2,
            sender_screen_id=-1,
            slot="ActivateScreen",
            args="(画面_1#1%2)",
            signal="clicked()",
        )
        return source_project

    def test_rebuild_v5_screen_level_events(self) -> None:
        source_project = self._v5_copy_with_screen_events()
        source_sha = _sha256(source_project)
        spec_path = self._export_spec(source_project, "v5_screen_events")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        zero_widget = next(s for s in spec["screens"] if s["screen_id"] == 2)
        self.assertEqual(zero_widget["widgets"], [])
        self.assertEqual(
            [event["trigger"] for event in zero_widget["screen_events"]],
            ["loaded()", "click"],
        )

        out_dir = self.work / "v5_screen_events_out" / "itpeasy_test1"
        result = rebuild_from_spec(spec_path, source_project, out_dir)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.source_sha256, source_sha)
        self.assertEqual(_sha256(source_project), source_sha)
        # 1 widget navigation + 2 screen-level rows (native + mapped).
        self.assertEqual(result.events_created, 3)

        rows = self._read_function_rows(result.out_project)
        screen_rows = [
            row
            for row in rows
            if int(row[0]) == result.screen_id_map[2] and int(row[1]) == -1
        ]
        self.assertEqual(len(screen_rows), 2)
        by_slot = {row[3]: (row[2], row[4]) for row in screen_rows}
        self.assertEqual(by_slot["load_1"], ("loaded()", "()"))
        self.assertEqual(
            by_slot["ActivateScreen"],
            (
                "clicked()",
                format_screen_ref_args("画面_1", result.screen_id_map[1]),
            ),
        )

        new_spec = self.exporter.export_project(result.out_project).spec
        comparison = compare_specs(spec, new_spec)
        self.assertTrue(comparison["equivalent"], comparison["differences"])

    def test_rebuild_v5_screen_level_events_without_source(self) -> None:
        source_project = self._v5_copy_with_screen_events()
        spec_path = self._export_spec(source_project, "v5_screen_events_nosrc")
        out_dir = self.work / "v5_screen_events_nosrc_out" / "itpeasy_test1"
        result = rebuild_from_spec(
            spec_path, None, out_dir, base_project=source_project
        )
        self.assertIsNone(result.source_project)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.events_created, 3)

        rows = self._read_function_rows(result.out_project)
        screen_rows = [
            row
            for row in rows
            if int(row[0]) == result.screen_id_map[2] and int(row[1]) == -1
        ]
        by_slot = {row[3]: (row[2], row[4]) for row in screen_rows}
        self.assertEqual(by_slot["load_1"], ("loaded()", "()"))
        self.assertIn("ActivateScreen", by_slot)

    def _v5_copy_with_native_refs(self) -> Path:
        source_dir = self.work / "v5_native_refs_source" / V5_PROJECT.parent.name
        shutil.copytree(V5_PROJECT.parent, source_dir)
        source_project = source_dir / V5_PROJECT.name
        project = HmiprojProject(codec=self.codec, path=source_project)
        # v5: screen 1 owns the only widget (Screen.Id=2), screen 2 is empty.
        project.add_event(
            1,
            sender_screen_id=-1,
            slot="SetValue",
            args="(画面_1#1%2, 按钮_7#2%6, 变量#5%1)",
            signal="loaded()",
        )
        project.add_event(
            1,
            sender_screen_id=-1,
            slot="imagesScan",
            args=None,
            signal="loaded()",
        )
        project.add_event(
            1,
            sender_screen_id=2,
            slot="SetValue",
            args="(画面_2#2%2, 自身#2%6)",
            signal="change()",
        )
        return source_project

    def _export_reversed_spec(
        self, project: Path, label: str
    ) -> tuple[Path, dict]:
        """Export, then reverse the screen order to force old -> new id drift."""

        result = self.exporter.export_project(project)
        spec = result.spec
        spec["screens"] = list(reversed(spec["screens"]))
        spec_path = self.work / f"{label}_spec.json"
        spec_path.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        Path(str(spec_path) + ".provenance.json").write_text(
            json.dumps(result.provenance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return spec_path, spec

    def test_rebuild_native_args_remap_source(self) -> None:
        source_project = self._v5_copy_with_native_refs()
        spec_path, spec = self._export_reversed_spec(
            source_project, "v5_native_refs_src"
        )
        screen1 = next(s for s in spec["screens"] if s["screen_id"] == 1)
        exported_null = next(
            action
            for event in screen1["screen_events"]
            for action in event["actions"]
            if action["slot"] == "imagesScan"
        )
        self.assertIsNone(exported_null["args"])

        out_dir = self.work / "v5_native_refs_src_out" / "itpeasy_test1"
        result = rebuild_from_spec(spec_path, source_project, out_dir)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        # Reversed order forces 1 -> 2 / 2 -> 1, so identity maps cannot hide
        # a missing rewrite.
        self.assertEqual(result.screen_id_map, {2: 1, 1: 2})
        new_screen_id = result.screen_id_map[1]
        new_widget_id = result.widget_id_map[2]

        rows = self._read_function_rows(result.out_project)
        screen_rows = {
            row[3]: row
            for row in rows
            if int(row[0]) == new_screen_id and int(row[1]) == -1
        }
        self.assertEqual(
            screen_rows["SetValue"][4],
            f"(画面_1#{new_screen_id}%2, 按钮_7#{new_widget_id}%6, 变量#5%1)",
        )
        self.assertIsNone(screen_rows["imagesScan"][4])

        widget_rows = [
            row
            for row in rows
            if int(row[1]) == new_widget_id and row[2] == "change()"
        ]
        self.assertEqual(len(widget_rows), 1)
        self.assertEqual(
            widget_rows[0][4],
            f"(画面_2#{result.screen_id_map[2]}%2, 自身#{new_widget_id}%6)",
        )
        self.assertEqual([w for w in result.warnings if "kept as-is" in w], [])

    def test_rebuild_native_args_remap_without_source(self) -> None:
        source_project = self._v5_copy_with_native_refs()
        spec_path, _spec = self._export_reversed_spec(
            source_project, "v5_native_refs_nosrc"
        )
        out_dir = self.work / "v5_native_refs_nosrc_out" / "itpeasy_test1"
        result = rebuild_from_spec(
            spec_path, None, out_dir, base_project=source_project
        )
        self.assertIsNone(result.source_project)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.screen_id_map, {2: 1, 1: 2})
        new_screen_id = result.screen_id_map[1]
        # --no-source has no source Screen.Id map; the provenance side-car
        # must bridge the old widget row id to the compiled widget id.
        widget_id_rows = self.codec.query(
            result.out_project,
            f'SELECT Id FROM "Screen" WHERE ScreenId = {new_screen_id}',
        )
        self.assertEqual(len(widget_id_rows), 1)
        new_widget_id = int(widget_id_rows[0][0])

        rows = self._read_function_rows(result.out_project)
        screen_rows = {
            row[3]: row
            for row in rows
            if int(row[0]) == new_screen_id and int(row[1]) == -1
        }
        self.assertEqual(
            screen_rows["SetValue"][4],
            f"(画面_1#{new_screen_id}%2, 按钮_7#{new_widget_id}%6, 变量#5%1)",
        )
        self.assertIsNone(screen_rows["imagesScan"][4])

        widget_rows = [
            row
            for row in rows
            if int(row[1]) == new_widget_id and row[2] == "change()"
        ]
        self.assertEqual(len(widget_rows), 1)
        self.assertEqual(
            widget_rows[0][4],
            f"(画面_2#{result.screen_id_map[2]}%2, 自身#{new_widget_id}%6)",
        )
        self.assertEqual([w for w in result.warnings if "kept as-is" in w], [])

    def test_rebuild_refuses_nonempty_outdir(self) -> None:
        out_dir = self.work / "busy_dir"
        out_dir.mkdir()
        (out_dir / "something.txt").write_text("keep me", encoding="utf-8")
        spec_path = self._export_spec(V5_PROJECT, "v5b")
        with self.assertRaises(Exception) as ctx:
            rebuild_from_spec(spec_path, V5_PROJECT, out_dir)
        self.assertIn("not empty", str(ctx.exception))
        # Nothing was written into the directory.
        self.assertEqual([p.name for p in out_dir.iterdir()], ["something.txt"])


def _bit_button_widget(target_screen_id: int, target_name: str) -> dict:
    return {
        "type": "bit_button",
        "x": 700,
        "y": 100,
        "width": 100,
        "height": 40,
        "name": "P21位按钮",
        "events": [
            {
                "trigger": "press",
                "actions": [
                    {
                        "type": "navigate",
                        "target_screen": target_name,
                        "screen_id": target_screen_id,
                        "screen_name": target_name,
                    }
                ],
            }
        ],
    }


@unittest.skipUnless(INTEGRATION_READY, "vendor DLL / demo / v5 sample not in place")
class TestBitButtonSingleCarrier(unittest.TestCase):
    """v5/demo copies with a BitButton: one carrier, remapped target, byte guard.

    Neither vendor sample ships a ``BitButton`` with the built-in switch, so
    each case injects one through the compiler-DB bridge into a temporary copy
    (the source project stays untouched).  The exported spec's screen order is
    reversed around the target so the rebuilt screen ids deliberately drift:
    the built-in ``activeScreenId`` must follow the old->new map.
    """

    TARGET_SCREEN_ID = 2
    SCREEN_ID = 1

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.exporter = HmiprojExporter(codec=self.codec)

    # -- helpers ------------------------------------------------------------

    def _query(self, project: Path, sql: str) -> list[list]:
        return self.codec.query(project, sql)

    def _screen_name(self, project: Path, screen_list_id: int) -> str:
        rows = self._query(
            project,
            f'SELECT Name FROM "ScreenList" WHERE Id = {int(screen_list_id)}',
        )
        self.assertTrue(rows, screen_list_id)
        return str(rows[0][0])

    def _prepare_source(self, label: str, project: Path) -> tuple[Path, int]:
        """Copy the sample and inject one built-in BitButton on screen 1."""

        source_dir = self.work / f"{label}_source" / project.parent.name
        shutil.copytree(project.parent, source_dir)
        project_path = source_dir / project.name
        target_name = self._screen_name(project_path, self.TARGET_SCREEN_ID)
        target = HmiprojProject(codec=self.codec, path=project_path)
        widget_id = target.add_widget_data(
            self.SCREEN_ID,
            "BitButton",
            widget_row_data(
                _bit_button_widget(self.TARGET_SCREEN_ID, target_name)
            ),
            name="P21位按钮",
        )
        # The injected row uses the built-in carrier, not a function row.
        function_rows = self._query(
            project_path,
            f'SELECT COUNT(*) FROM "function" WHERE Sender = {int(widget_id)}',
        )
        self.assertEqual(int(function_rows[0][0]), 0)
        return project_path, widget_id

    def _export_reordered(self, label: str, project: Path) -> tuple[dict, Path]:
        export = self.exporter.export_project(project)
        spec = export.spec
        # Target screen first => rebuilt ids drift: 2 -> 1, 1 -> 2.
        spec["screens"].sort(
            key=lambda entry: entry.get("screen_id") != self.TARGET_SCREEN_ID
        )
        spec_path = self.work / f"{label}_spec.json"
        spec_path.write_text(
            json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        Path(str(spec_path) + ".provenance.json").write_text(
            json.dumps(export.provenance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return spec, spec_path

    @staticmethod
    def _bit_button_widgets(spec: dict) -> list[dict]:
        return [
            widget
            for collection in ("screens", "templates", "popups")
            for screen in spec.get(collection) or []
            for widget in screen.get("widgets") or []
            if widget.get("type") == "bit_button"
        ]

    @staticmethod
    def _navigate_actions(widget: dict) -> list[dict]:
        return [
            action
            for event in widget.get("events") or []
            for action in event.get("actions") or []
            if action.get("type") == "navigate"
        ]

    def _read_bit_button(self, project: Path, screen_list_id: int) -> tuple[int, bytes]:
        rows = self._query(
            project,
            'SELECT Id, Data IS NULL, hex(Data) FROM "Screen" '
            f'WHERE ScreenId = {int(screen_list_id)} '
            "AND ClassName = 'BitButton'",
        )
        self.assertEqual(len(rows), 1, rows)
        self.assertNotIn(rows[0][1], ("1", 1))
        return int(rows[0][0]), bytes.fromhex(rows[0][2] or "")

    def _function_rows(self, project: Path) -> list[list]:
        return self._query(
            project,
            'SELECT Id, TableId, Sender, Signal, Slot, Args FROM "function" '
            "ORDER BY Id",
        )

    def _assert_single_carrier(
        self,
        project: Path,
        *,
        new_screen_id: int,
        new_target_id: int,
        expected_events: int,
    ) -> tuple[int, bytes]:
        widget_id, blob = self._read_bit_button(project, new_screen_id)
        properties = parse_property_stream(blob, qt_major=4)
        by_key = {prop.key: prop.value for prop in properties}
        # Exactly one carrier: no duplicate carry properties in the row.
        self.assertEqual(
            sum(1 for prop in properties if prop.key == "activeScreenId"), 1
        )
        self.assertEqual(
            sum(1 for prop in properties if prop.key == "writeTagMode"), 1
        )
        self.assertEqual(by_key.get("writeTagMode"), 5)
        self.assertEqual(int(by_key.get("activeScreenId")), new_target_id)

        rows = self._function_rows(project)
        self.assertEqual(len(rows), expected_events, rows)
        bit_button_rows = [row for row in rows if int(row[2]) == widget_id]
        self.assertEqual(bit_button_rows, [])
        self.assertFalse(
            any(
                row[3] == "pressed()" and row[4] == "ActivateScreen"
                for row in rows
            )
        )
        return widget_id, blob

    def _assert_only_screen_ref_changed(
        self, source_blob: bytes, rebuilt_blob: bytes, *, old_target: int, new_target: int
    ) -> None:
        before = parse_property_stream(source_blob, qt_major=4)
        after = parse_property_stream(rebuilt_blob, qt_major=4)
        self.assertEqual([prop.key for prop in before], [prop.key for prop in after])
        for left, right in zip(before, after):
            if left.key == "activeScreenId":
                self.assertEqual(int(left.value), old_target)
                self.assertEqual(int(right.value), new_target)
                continue
            self.assertEqual(
                encode_property_stream([left], qt_major=4),
                encode_property_stream([right], qt_major=4),
                left.key,
            )

    def _expected_nosource_blob(
        self, spec_widget: dict, *, new_target: int, widget_id: int
    ) -> bytes:
        adjusted = copy.deepcopy(spec_widget)
        for action in self._navigate_actions(adjusted):
            action["screen_id"] = new_target
        class_name, blob = widget_class_and_row_data(
            [compile_widget_dict(adjusted)]
        )[0]
        self.assertEqual(class_name, "BitButton")
        return rewrite_widget_zvalue(blob, float(widget_id))

    # -- cases --------------------------------------------------------------

    def _run_case(self, label: str, sample: Path, expected_events: int) -> None:
        source_project, injected_id = self._prepare_source(label, sample)
        spec, spec_path = self._export_reordered(label, source_project)
        widgets = self._bit_button_widgets(spec)
        self.assertEqual(len(widgets), 1)
        exported_widget = widgets[0]
        actions = self._navigate_actions(exported_widget)
        self.assertEqual(len(actions), 1)
        self.assertIs(actions[0].get("params", {}).get(BUILTIN_NAV_PARAM), True)
        self.assertEqual(int(actions[0]["screen_id"]), self.TARGET_SCREEN_ID)
        source_blob = bytes.fromhex(
            self._query(
                source_project,
                f'SELECT hex(Data) FROM "Screen" WHERE Id = {int(injected_id)}',
            )[0][0]
            or ""
        )

        # -- source mode ----------------------------------------------------
        source_out = self.work / f"{label}_source_out" / sample.parent.name
        source_result = rebuild_from_spec(spec_path, source_project, source_out)
        self.assertGreaterEqual(source_result.builtin_nav_remapped, 1)
        new_screen_id = source_result.screen_id_map[self.SCREEN_ID]
        new_target_id = source_result.screen_id_map[self.TARGET_SCREEN_ID]
        self.assertNotEqual(new_screen_id, self.SCREEN_ID)  # drift is real
        self.assertNotEqual(new_target_id, self.TARGET_SCREEN_ID)
        _, rebuilt_blob = self._assert_single_carrier(
            source_result.out_project,
            new_screen_id=new_screen_id,
            new_target_id=new_target_id,
            expected_events=expected_events,
        )
        self._assert_only_screen_ref_changed(
            source_blob,
            rebuilt_blob,
            old_target=self.TARGET_SCREEN_ID,
            new_target=new_target_id,
        )

        # -- compiler-DB (--no-source) mode ---------------------------------
        nosource_out = self.work / f"{label}_nosource_out" / sample.parent.name
        nosource_result = rebuild_from_spec(
            spec_path,
            None,
            nosource_out,
            base_project=source_project,
        )
        # Phase 25: the exported action carries the target name, so the
        # compiler resolves ``activeScreenId`` to the rebuilt id while
        # compiling; no post-compile rewrite is needed.
        self.assertEqual(nosource_result.builtin_nav_remapped, 0)
        nosource_widget_id, nosource_blob = self._assert_single_carrier(
            nosource_result.out_project,
            new_screen_id=nosource_result.screen_id_map[self.SCREEN_ID],
            new_target_id=nosource_result.screen_id_map[self.TARGET_SCREEN_ID],
            expected_events=expected_events,
        )
        self.assertEqual(
            nosource_blob,
            self._expected_nosource_blob(
                exported_widget,
                new_target=nosource_result.screen_id_map[self.TARGET_SCREEN_ID],
                widget_id=nosource_widget_id,
            ),
        )

        # -- idempotency: export the rebuilt copy and rebuild it again ------
        again_export = self.exporter.export_project(source_result.out_project)
        again_actions = self._navigate_actions(
            self._bit_button_widgets(again_export.spec)[0]
        )
        self.assertEqual(len(again_actions), 1)
        self.assertIs(again_actions[0].get("params", {}).get(BUILTIN_NAV_PARAM), True)
        self.assertEqual(int(again_actions[0]["screen_id"]), new_target_id)
        again_spec_path = self.work / f"{label}_again_spec.json"
        again_spec_path.write_text(
            json.dumps(again_export.spec, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        Path(str(again_spec_path) + ".provenance.json").write_text(
            json.dumps(again_export.provenance, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        again_out = self.work / f"{label}_again_out" / sample.parent.name
        again_result = rebuild_from_spec(
            again_spec_path, source_result.out_project, again_out
        )
        self.assertEqual(again_result.builtin_nav_remapped, 0)
        again_screen_id = again_result.screen_id_map[new_screen_id]
        _, again_blob = self._assert_single_carrier(
            again_result.out_project,
            new_screen_id=again_screen_id,
            new_target_id=again_result.screen_id_map[new_target_id],
            expected_events=expected_events,
        )
        self.assertEqual(again_blob, rebuilt_blob)

    def test_v5_bit_button_single_carrier(self) -> None:
        self._run_case("v5_bitbutton", V5_PROJECT, expected_events=1)

    def test_demo_bit_button_single_carrier(self) -> None:
        # 9 mapped widget events + 2 native events (Phase 21 P0-a passthrough)
        self._run_case("demo_bitbutton", DEMO_PROJECT, expected_events=11)


def _screens_by_name(spec: dict) -> dict[str, dict]:
    return {
        entry["screen_name"]: entry
        for collection in ("screens", "templates", "popups")
        for entry in spec.get(collection) or []
    }


@unittest.skipUnless(C3_READY, "vendor DLL / c3 acceptance copy not in place")
class TestC3ScreenPropertyWriteback(unittest.TestCase):
    """Export -> rebuild -> re-export keeps c3 ``backgroundBrush``/``isTitleEnabled``."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.exporter = HmiprojExporter(codec=self.codec)

    def test_c3_roundtrip_writes_screen_properties(self) -> None:
        source_sha = _sha256(C3_PROJECT)
        spec_path = _export_with_sidecar(
            self.exporter, C3_PROJECT, self.work / "c3_spec.json"
        )
        old_spec = json.loads(spec_path.read_text(encoding="utf-8"))
        out_dir = self.work / "c3_rebuilt" / "itpeasy_test1"
        result = rebuild_from_spec(spec_path, C3_PROJECT, out_dir)

        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.source_sha256, source_sha)
        self.assertEqual(_sha256(C3_PROJECT), source_sha)
        self.assertEqual(result.screens_created, 2)
        self.assertEqual(result.widgets_created, 3)
        self.assertEqual(result.events_created, 2)
        report = result.screen_properties
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["written"], 2)
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_TITLE_KEY]["skipped"], 1)
        self.assertEqual(
            sum(report[SCREEN_TITLE_KEY]["skip_reasons"].values()), 1
        )
        self.assertEqual(
            [w for w in result.warnings if "was not written" in w], []
        )

        new_spec = self.exporter.export_project(result.out_project).spec
        old_by_name = _screens_by_name(old_spec)
        new_by_name = _screens_by_name(new_spec)
        self.assertEqual(set(old_by_name), set(new_by_name))
        for name, old in old_by_name.items():
            new = new_by_name[name]
            self.assertEqual(new.get("bg_color"), old.get("bg_color"), name)
            self.assertEqual(
                bool(new.get("title_enabled", True)),
                bool(old.get("title_enabled", True)),
                name,
            )
        comparison = compare_specs(old_spec, new_spec)
        self.assertTrue(comparison["equivalent"], comparison["differences"])

        # DB level: the two written properties carry the spec values and every
        # other property keeps the exact bytes of the freshly created stream.
        project = HmiprojProject(codec=self.codec, path=result.out_project)
        for entry in _screen_entries(old_spec):
            kind = entry["screen_kind"]
            name = entry["screen_name"]
            new_id = result.screen_id_map[int(entry["screen_id"])]
            properties = project.screen_properties(new_id)
            keys = [prop.key for prop in properties]
            self.assertIn(SCREEN_BACKGROUND_KEY, keys)
            brush = next(
                prop.value
                for prop in properties
                if prop.key == SCREEN_BACKGROUND_KEY
            )
            self.assertEqual(brush.color.to_hex_rgba(), entry["bg_color"])

            baseline = build_minimal_screen_data(kind, name, qt_major=4)
            if kind == "popup":
                canvas = entry["canvas"]
                baseline = rewrite_screen_property(
                    baseline,
                    "sceneRect",
                    (0.0, 0.0, float(canvas["width"]), float(canvas["height"])),
                    qt_major=4,
                )
            written_keys = {
                SCREEN_BACKGROUND_KEY,
                SCREEN_TITLE_KEY,
                SCREEN_SHOW_TEMPLATE_KEY,
                SCREEN_POPUP_TITLE_KEY,
                SCREEN_Z_MAX_KEY,
                SCREEN_Z_MIN_KEY,
                SCREEN_IS_MODAL_KEY,
                SCREEN_ANIMATION_KEY,
                SCREEN_I18N_FONTS_KEY,
            }
            untouched = [
                prop for prop in properties if prop.key not in written_keys
            ]
            # The untouched-property order/content must equal the freshly
            # created stream after removing the same carrier keys from both
            # (those keys already carry spec values and are asserted below).
            baseline_props = [
                prop
                for prop in parse_property_stream(baseline, qt_major=4)
                if prop.key not in written_keys
            ]
            self.assertEqual(
                encode_property_stream(untouched, qt_major=4),
                encode_property_stream(baseline_props, qt_major=4),
                name,
            )
            # Phase 24 carriers are present exactly when the spec exported a
            # value (scale/kind rules apply, e.g. isModal is popup-only).
            if entry.get("z_max_value") is not None:
                self.assertEqual(
                    next(
                        prop.value
                        for prop in properties
                        if prop.key == SCREEN_Z_MAX_KEY
                    ),
                    entry["z_max_value"],
                    name,
                )
            if entry.get("z_min_value") is not None:
                self.assertEqual(
                    next(
                        prop.value
                        for prop in properties
                        if prop.key == SCREEN_Z_MIN_KEY
                    ),
                    entry["z_min_value"],
                    name,
                )
            if entry.get("is_modal") is not None:
                self.assertIs(
                    next(
                        prop.value
                        for prop in properties
                        if prop.key == SCREEN_IS_MODAL_KEY
                    ),
                    entry["is_modal"],
                    name,
                )
            if entry.get("screen_animation") is not None:
                self.assertEqual(
                    next(
                        prop.value
                        for prop in properties
                        if prop.key == SCREEN_ANIMATION_KEY
                    ),
                    entry["screen_animation"],
                    name,
                )
            if entry.get("i18n_fonts_hex") is not None:
                self.assertEqual(
                    next(
                        prop.value
                        for prop in properties
                        if prop.key == SCREEN_I18N_FONTS_KEY
                    ),
                    bytes.fromhex(entry["i18n_fonts_hex"]),
                    name,
                )
            if kind == "popup":
                title = next(
                    prop.value
                    for prop in properties
                    if prop.key == SCREEN_TITLE_KEY
                )
                self.assertIs(title, entry["title_enabled"])
            else:
                self.assertNotIn(SCREEN_TITLE_KEY, keys)


@unittest.skipUnless(V7_READY, "vendor DLL / v7 acceptance copy not in place")
class TestScreenPropertyWritebackKinds(unittest.TestCase):
    """Template ``backgroundBrush`` and a non-default popup ``isTitleEnabled``."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.codec = NativeSqliteCodec()
        self.exporter = HmiprojExporter(codec=self.codec)

    def test_template_bg_and_title_false_roundtrip(self) -> None:
        # Work on a copy: the v7 acceptance project itself stays read-only.
        source_dir = self.work / "v7_source" / V7_PROJECT.parent.name
        shutil.copytree(V7_PROJECT.parent, source_dir)
        source_project = source_dir / V7_PROJECT.name
        project = HmiprojProject(codec=self.codec, path=source_project)
        project.set_screen_property(
            -40001,
            SCREEN_BACKGROUND_KEY,
            screen_background_brush("#123456"),
            append_missing=True,
            qtype=QT_TYPE_QBRUSH,
        )
        project.set_screen_property(4, SCREEN_TITLE_KEY, False)
        source_sha = _sha256(source_project)

        spec_path = _export_with_sidecar(
            self.exporter, source_project, self.work / "v7_wb_spec.json"
        )
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        template = next(
            entry for entry in spec["templates"] if entry["screen_id"] == -40001
        )
        self.assertEqual(template["bg_color"], "#123456")
        popup = next(
            entry for entry in spec["popups"] if entry["screen_id"] == 4
        )
        self.assertIs(popup["title_enabled"], False)

        out_dir = self.work / "v7_rebuilt" / "itpeasy_test1"
        result = rebuild_from_spec(spec_path, source_project, out_dir)
        self.assertTrue(result.integrity_ok)
        self.assertTrue(result.still_encrypted)
        self.assertEqual(result.source_sha256, source_sha)
        self.assertEqual(_sha256(source_project), source_sha)
        report = result.screen_properties
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["written"], 4)
        self.assertEqual(report[SCREEN_BACKGROUND_KEY]["failed"], 0)
        self.assertEqual(report[SCREEN_TITLE_KEY]["written"], 1)
        self.assertEqual(report[SCREEN_TITLE_KEY]["skipped"], 3)
        self.assertEqual(
            [w for w in result.warnings if "was not written" in w], []
        )

        new_spec = self.exporter.export_project(result.out_project).spec
        new_template = next(
            entry
            for entry in new_spec["templates"]
            if entry["screen_name"] == template["screen_name"]
        )
        self.assertEqual(new_template["bg_color"], "#123456")
        new_popup = next(
            entry
            for entry in new_spec["popups"]
            if entry["screen_name"] == popup["screen_name"]
        )
        self.assertIs(new_popup["title_enabled"], False)
        for entry in new_spec["screens"]:
            self.assertEqual(entry["bg_color"], "#F0F0F0")
        comparison = compare_specs(spec, new_spec)
        self.assertTrue(comparison["equivalent"], comparison["differences"])


if __name__ == "__main__":
    unittest.main()
