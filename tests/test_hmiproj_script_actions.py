"""Phase 27 + Phase 29 tests: semantic script/variable actions in the event path."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.models import (  # noqa: E402
    ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    DECREASE_VALUE_ACTION_TYPE,
    DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    GET_USER_NAME_ACTION_TYPE,
    GET_PASSWORD_ACTION_TYPE,
    INVERT_BIT_ACTION_TYPE,
    ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    LOAD_DATA_RECORD_ACTION_TYPE,
    INCREASE_VALUE_ACTION_TYPE,
    INVERT_BIT_IN_TAG_ACTION_TYPE,
    LOG_TAG_GROUP_ACTION_TYPE,
    LOGOFF_ACTION_TYPE,
    LOGON_ACTION_TYPE,
    OPEN_CONTROL_PANEL_ACTION_TYPE,
    PUBLISH_TAG_ACTION_TYPE,
    RANDOM_ACTION_TYPE,
    RESET_BIT_ACTION_TYPE,
    RUN_SCRIPT_ACTION_TYPE,
    SAVE_DATA_RECORD_ACTION_TYPE,
    SEMANTIC_ACTION_TYPES,
    SET_BIT_ACTION_TYPE,
    SET_BIT_IN_TAG_ACTION_TYPE,
    SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
    SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
    SET_LANGUAGE_ACTION_TYPE,
    SET_RECIPE_TAGS_ACTION_TYPE,
    SET_VALUE_ACTION_TYPE,
    ScreenSpec,
)
from itpeasy.dsl.validator import validate_screen  # noqa: E402
from itpeasy.hmiproj.export import (  # noqa: E402
    NATIVE_ACTION_TYPE,
    TagRefArgs,
    is_empty_args,
    map_function_row,
    parse_bare_literal_args,
    parse_data_record_args,
    parse_logon_args,
    parse_publish_ref_args,
    parse_tag_delta_flag_args,
    parse_tag_literal_args,
    parse_tag_list_ref_args,
    parse_tag_ref_args,
)
from itpeasy.hmiproj.rebuild import build_event_rows, compare_specs  # noqa: E402

VENDOR_DLL = Path("D:/Application/InoTouchPad/sqlite3.dll")
DEMO_PROJECT = Path(
    os.environ.get(
        "ITP_HMIPROJ_DEMO",
        "D:/Application/InoTouchPad/examples/demo/demo.hmiproj",
    )
)
from itpeasy.backend.file.codec import has_sqlite_key  # noqa: E402

INTEGRATION_READY = (
    sys.platform == "win32" and VENDOR_DLL.is_file() and DEMO_PROJECT.is_file() and has_sqlite_key()
)


def _row(slot: str, args: str | None, signal: str = "clicked()") -> dict:
    return {
        "id": 1,
        "table_id": 1,
        "sender": 2,
        "signal": signal,
        "slot": slot,
        "args": args,
    }


class TestTagArgParsing(unittest.TestCase):
    """Only exact evidence-backed ``%1`` shapes are upgraded."""

    def test_single_reference(self) -> None:
        parsed = parse_tag_ref_args("(D 5#6%1)")
        assert parsed is not None
        self.assertEqual(parsed, TagRefArgs(name="D 5", tag_id=6, literal=None))

    def test_single_reference_allows_negative_id(self) -> None:
        parsed = parse_tag_ref_args("(变量#-2%1)")
        assert parsed is not None
        self.assertEqual(parsed.tag_id, -2)

    def test_literal_int_and_float(self) -> None:
        for args, expected in (
            ("(变量_1#1%1,150)", ("变量_1", 1, "150")),
            ("(变量#5%1,72.3)", ("变量", 5, "72.3")),
            ("(v#-2%1,-3)", ("v", -2, "-3")),
            ("(D 0#1%1,0)", ("D 0", 1, "0")),
            ("(v#1%1,007)", ("v", 1, "007")),
        ):
            parsed = parse_tag_literal_args(args)
            assert parsed is not None, args
            self.assertEqual(
                (parsed.name, parsed.tag_id, parsed.literal), expected, msg=args
            )

    def test_literal_parser_rejects_single_reference(self) -> None:
        self.assertIsNone(parse_tag_literal_args("(D 5#6%1)"))

    def test_rejects_other_namespaces_and_multi_target(self) -> None:
        for args in (
            "(画面_2#2%2)",
            "(配方_1#1%3)",
            "(报警视图_1#100001%6)",
            "(变量组_2#2%7)",
            "(Publisher_0#1%10,1)",
            "(画面_1#1%2, 按钮_7#2%6, 变量#5%1)",
            "(变量_5#2%1,变量_6#3%1)",
            "(WordIndicator#3%1,100,0)",
        ):
            self.assertIsNone(parse_tag_literal_args(args), msg=args)
            self.assertIsNone(parse_tag_ref_args(args), msg=args)

    def test_rejects_placeholders_and_spacing(self) -> None:
        for args in (
            "(<No value>,1,0)",
            "(<No value>)",
            "(v#1%1,<No value>)",
            "( v#1%1)",
            "(v#1%1 )",
            "(v#1%1, 150)",
            "(v#1%1,150 )",
            "(v#1%1,)",
            "(v#1)",
            "(v%1)",
            "(v,#1%1)",
            "(v#1%1,1,2)",
            "(v#1%1.0)",
        ):
            self.assertIsNone(parse_tag_literal_args(args), msg=args)
            self.assertIsNone(parse_tag_ref_args(args), msg=args)

    def test_rejects_non_strings(self) -> None:
        for bad in (None, 123):
            self.assertIsNone(parse_tag_ref_args(bad))  # type: ignore[arg-type]
            self.assertIsNone(parse_tag_literal_args(bad))  # type: ignore[arg-type]

    def test_percent_ten_is_not_percent_one(self) -> None:
        # The namespace suffix is matched as a whole token: %10 must not be
        # truncated into %1 by a naive prefix match.
        self.assertIsNone(parse_tag_ref_args("(Publisher_0#1%10)"))
        self.assertIsNone(parse_tag_literal_args("(Publisher_0#1%10,1)"))


class TestScriptAndVariableExportMapping(unittest.TestCase):
    """``map_function_row`` upgrades verified actions and keeps the raw text."""

    def test_script_name_membership_becomes_run_script(self) -> None:
        mapped = map_function_row(
            _row("load_1", "()", "loaded()"),
            names_by_id={},
            exported_ids=None,
            script_names={"load_1"},
        )
        self.assertEqual(mapped.trigger, "loaded()")
        self.assertEqual(mapped.signal, "loaded()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, RUN_SCRIPT_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "load_1")
        self.assertEqual(mapped.action.args, "()")
        self.assertEqual(mapped.action.signal, "loaded()")
        self.assertEqual(mapped.action.params, {"script": "load_1"})

    def test_script_null_args_stay_sql_null(self) -> None:
        mapped = map_function_row(
            _row("imagesScan", None, "loaded()"),
            names_by_id={},
            exported_ids=None,
            script_names={"imagesScan"},
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, RUN_SCRIPT_ACTION_TYPE)
        self.assertIsNone(mapped.action.args)

    def test_script_membership_requires_exact_name(self) -> None:
        # Not in ScriptList -> no script semantic; load_1 is no builtin either,
        # so the row falls back to native passthrough.
        mapped = map_function_row(
            _row("load_1", "()", "loaded()"),
            names_by_id={},
            exported_ids=None,
            script_names={"load_2"},
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)

    def test_script_membership_wins_over_builtin_slot(self) -> None:
        # phase-21 §3.1: Slot origin is decided by ScriptList.Name membership,
        # not by the text's shape.  A user script shadowing a command name
        # stays a script call.
        mapped = map_function_row(
            _row("SetValue", "(v#1%1,1)"),
            names_by_id={},
            exported_ids=None,
            script_names={"SetValue"},
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, RUN_SCRIPT_ACTION_TYPE)
        self.assertEqual(mapped.action.params, {"script": "SetValue"})

    def test_set_value_keeps_raw_text_and_params(self) -> None:
        mapped = map_function_row(
            _row("SetValue", "(变量_1#1%1,150)"),
            names_by_id={},
            exported_ids=None,
        )
        self.assertEqual(mapped.trigger, "click")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, SET_VALUE_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "SetValue")
        self.assertEqual(mapped.action.args, "(变量_1#1%1,150)")
        self.assertEqual(mapped.action.signal, "clicked()")
        self.assertEqual(
            mapped.action.params,
            {"tag": "变量_1", "tag_id": 1, "namespace": 1, "value": "150"},
        )

    def test_set_value_decimal_literal(self) -> None:
        mapped = map_function_row(
            _row("SetValue", "(变量#5%1,72.3)"),
            names_by_id={},
            exported_ids=None,
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.params["value"], "72.3")

    def test_set_bit_in_tag_parses_bit(self) -> None:
        cases = (
            ("(D 0#1%1,0)", {"tag": "D 0", "tag_id": 1, "namespace": 1, "bit": 0}),
            ("(D 0#1%1,1)", {"tag": "D 0", "tag_id": 1, "namespace": 1, "bit": 1}),
            (
                "(变量_7#7%1,15)",
                {"tag": "变量_7", "tag_id": 7, "namespace": 1, "bit": 15},
            ),
        )
        for args, expected in cases:
            mapped = map_function_row(
                _row("SetBitInTag", args), names_by_id={}, exported_ids=None
            )
            assert mapped.action is not None, args
            self.assertEqual(mapped.action.type, SET_BIT_IN_TAG_ACTION_TYPE, msg=args)
            self.assertEqual(mapped.action.params, expected, msg=args)

    def test_random_single_reference(self) -> None:
        mapped = map_function_row(
            _row("Random", "(D 5#6%1)", "timeout()"),
            names_by_id={},
            exported_ids=None,
        )
        self.assertEqual(mapped.trigger, "timeout()")
        self.assertEqual(mapped.signal, "timeout()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, RANDOM_ACTION_TYPE)
        self.assertEqual(
            mapped.action.params, {"tag": "D 5", "tag_id": 6, "namespace": 1}
        )

    def test_unverified_shapes_fall_back_to_native(self) -> None:
        cases = (
            ("SetValue", "(画面_1#1%2, 按钮_7#2%6, 变量#5%1)"),
            ("SetValue", "(配方_1#1%3,1)"),
            ("SetValue", "(<No value>,1,0)"),
            ("SetValue", "()"),
            ("SetBitInTag", "(D 0#1%1,-1)"),
            ("SetBitInTag", "(D 0#1%1,1.5)"),
            ("Random", "(D 5#6%1,10)"),
            ("SetValue ", "(v#1%1,1)"),
            ("set_value", "(v#1%1,1)"),
            ("SetValue", None),
        )
        for slot, args in cases:
            mapped = map_function_row(
                _row(slot, args), names_by_id={}, exported_ids=None
            )
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=(slot, args))
            self.assertEqual(mapped.action.slot, slot)
            self.assertEqual(mapped.action.args, args)

    def test_unknown_signal_keeps_raw_trigger_for_semantic_actions(self) -> None:
        mapped = map_function_row(
            _row("SetValue", "(v#1%1,1)", "valueChanged()"),
            names_by_id={},
            exported_ids=None,
        )
        self.assertEqual(mapped.trigger, "valueChanged()")
        self.assertEqual(mapped.signal, "valueChanged()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, SET_VALUE_ACTION_TYPE)
        self.assertEqual(mapped.action.signal, "valueChanged()")

    def test_unknown_signal_navigation_still_stays_native(self) -> None:
        # P27 does not change the five-entry navigation projection.
        mapped = map_function_row(
            _row("ActivateScreen", "(画面_2#2%2)", "loaded()"),
            names_by_id={2: "画面_2"},
            exported_ids={2},
        )
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)


class TestSemanticRebuildRows(unittest.TestCase):
    """Export -> rebuild keeps the raw row bytes; authored actions build Args."""

    def _rows(self, event: dict) -> tuple[list, list[str]]:
        warnings: list[str] = []
        rows = build_event_rows(event, {}, {}, warnings, screen_name="s")
        return rows, warnings

    def test_exported_actions_round_trip_verbatim(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "slot": "SetValue",
                    "args": "(变量_1#1%1,150)",
                    "signal": "clicked()",
                    "params": {
                        "tag": "变量_1",
                        "tag_id": 1,
                        "namespace": 1,
                        "value": "150",
                    },
                },
                {
                    "type": SET_BIT_IN_TAG_ACTION_TYPE,
                    "slot": "SetBitInTag",
                    "args": "(D 0#1%1,1)",
                    "signal": "clicked()",
                    "params": {
                        "tag": "D 0",
                        "tag_id": 1,
                        "namespace": 1,
                        "bit": 1,
                    },
                },
                {
                    "type": RANDOM_ACTION_TYPE,
                    "slot": "Random",
                    "args": "(D 5#6%1)",
                    "signal": "clicked()",
                    "params": {"tag": "D 5", "tag_id": 6, "namespace": 1},
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("SetValue", "(变量_1#1%1,150)", "clicked()"),
                ("SetBitInTag", "(D 0#1%1,1)", "clicked()"),
                ("Random", "(D 5#6%1)", "clicked()"),
            ],
        )
        self.assertEqual(warnings, [])

    def test_script_null_and_empty_args_are_distinct(self) -> None:
        event = {
            "trigger": "loaded()",
            "signal": "loaded()",
            "actions": [
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "imagesScan",
                    "args": None,
                    "signal": "loaded()",
                    "params": {"script": "imagesScan"},
                },
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "load_1",
                    "args": "()",
                    "signal": "loaded()",
                    "params": {"script": "load_1"},
                },
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "empty",
                    "args": "",
                    "signal": "loaded()",
                    "params": {"script": "empty"},
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("imagesScan", None, "loaded()"),
                ("load_1", "()", "loaded()"),
                ("empty", "", "loaded()"),
            ],
        )
        self.assertEqual(warnings, [])

    def test_authored_actions_without_raw_args_build_text(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "params": {"tag": "变量_1", "tag_id": 1, "value": 150},
                },
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "params": {
                        "tag": "变量_2",
                        "tag_id": 2,
                        "value": "72.3",
                    },
                },
                {
                    "type": SET_BIT_IN_TAG_ACTION_TYPE,
                    "params": {"tag": "D 0", "tag_id": 3, "bit": 15},
                },
                {
                    "type": RANDOM_ACTION_TYPE,
                    "params": {"tag": "D 5", "tag_id": 6},
                },
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "params": {"script": "load_1"},
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("SetValue", "(变量_1#1%1,150)", "clicked()"),
                ("SetValue", "(变量_2#2%1,72.3)", "clicked()"),
                ("SetBitInTag", "(D 0#3%1,15)", "clicked()"),
                ("Random", "(D 5#6%1)", "clicked()"),
                # No raw args, no explicit script arguments: SQL NULL.
                ("load_1", None, "clicked()"),
            ],
        )
        self.assertEqual(warnings, [])

    def test_raw_slot_and_script_mismatch_use_params_with_warning(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "slot": "Random",
                    "args": "(v#1%1,1)",
                    "params": {"tag": "v", "tag_id": 1, "value": "1"},
                },
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "raw_name",
                    "args": "()",
                    "params": {"script": "params_name"},
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("SetValue", "(v#1%1,1)", "clicked()"),
                ("params_name", "()", "clicked()"),
            ],
        )
        self.assertEqual(len(warnings), 2)
        self.assertIn("slot 'Random' != 'SetValue'", warnings[0])
        self.assertIn("differs from params.script", warnings[1])

    def test_unusable_authored_payload_is_skipped_with_warning(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {"type": SET_VALUE_ACTION_TYPE, "params": {"tag": "v", "tag_id": 1}},
                {
                    "type": SET_BIT_IN_TAG_ACTION_TYPE,
                    "params": {"tag": "v", "tag_id": 1, "bit": -1},
                },
                {"type": RANDOM_ACTION_TYPE, "params": {"tag": "v", "tag_id": "1"}},
                {"type": RUN_SCRIPT_ACTION_TYPE, "params": {}},
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 4)

    def test_semantic_action_without_signal_is_skipped(self) -> None:
        event = {
            "trigger": "loaded()",
            "actions": [{"type": SET_VALUE_ACTION_TYPE, "params": {}}],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [])
        self.assertIn("has no signal", warnings[0])

    def test_raw_semantic_args_still_remap_only_percent_two_and_six(self) -> None:
        warnings: list[str] = []
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "load_1",
                    "args": "(画面_2#2%2, 控件#5%6, 变量#7%1, 配方#1%3, 发布#9%10)",
                    "params": {"script": "load_1"},
                }
            ],
        }
        rows = build_event_rows(
            event,
            {2: 9},
            {},
            warnings,
            screen_name="s",
            widget_id_map={5: 55},
        )
        self.assertEqual(
            rows,
            [
                (
                    "load_1",
                    "(画面_2#9%2, 控件#55%6, 变量#7%1, 配方#1%3, 发布#9%10)",
                    "clicked()",
                )
            ],
        )
        # %1 is verified (tag ids are preserved); %3/%10 are preserved but
        # reported because the rebuild does not model their namespaces.
        self.assertEqual(len(warnings), 2)
        self.assertIn("%3", warnings[0])
        self.assertIn("%10", warnings[1])
        self.assertTrue(all("preserved verbatim" in warning for warning in warnings))

    def test_unknown_native_reference_is_kept_with_warning(self) -> None:
        warnings: list[str] = []
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": RANDOM_ACTION_TYPE,
                    "slot": "Random",
                    "args": "(画面#77%2, 控件#88%6)",
                    "params": {"tag": "x", "tag_id": 1},
                }
            ],
        }
        rows = build_event_rows(event, {}, {}, warnings, screen_name="s")
        self.assertEqual(rows, [("Random", "(画面#77%2, 控件#88%6)", "clicked()")])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("kept as-is" in warning for warning in warnings))


class TestSemanticValidator(unittest.TestCase):
    """Authored semantic actions are verified before compilation/rebuild."""

    def _validate(self, actions: list[dict], trigger: str = "click", signal=None) -> set[str]:
        event: dict = {"trigger": trigger, "actions": actions}
        if signal is not None:
            event["signal"] = signal
        spec = ScreenSpec.from_dict({"widgets": [], "screen_events": [event]})
        result = validate_screen(spec)
        return {issue.code for issue in result.errors}

    def test_valid_semantic_actions(self) -> None:
        codes = self._validate(
            [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "params": {"tag": "变量_1", "tag_id": 1, "value": 150},
                },
                {
                    "type": SET_BIT_IN_TAG_ACTION_TYPE,
                    "params": {"tag": "D 0", "tag_id": 1, "bit": 1},
                },
                {
                    "type": RANDOM_ACTION_TYPE,
                    "params": {"tag": "D 5", "tag_id": 6, "namespace": 1},
                },
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "params": {"script": "load_1"},
                },
            ]
        )
        self.assertEqual(codes, set())

    def test_semantic_actions_valid_on_raw_trigger_when_signal_kept(self) -> None:
        codes = self._validate(
            [
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "load_1",
                    "args": "()",
                    "signal": "loaded()",
                    "params": {"script": "load_1"},
                }
            ],
            trigger="loaded()",
        )
        self.assertEqual(codes, set())

    def test_raw_trigger_without_signal_is_rejected(self) -> None:
        codes = self._validate(
            [
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "params": {"script": "load_1"},
                }
            ],
            trigger="loaded()",
        )
        self.assertIn("INVALID_EVENT_TRIGGER", codes)

    def test_missing_params_and_payload_codes(self) -> None:
        for action in (
            {"type": SET_VALUE_ACTION_TYPE},
            {"type": SET_BIT_IN_TAG_ACTION_TYPE},
            {"type": RANDOM_ACTION_TYPE},
            {"type": RUN_SCRIPT_ACTION_TYPE},
        ):
            codes = self._validate([action])
            self.assertTrue(codes, msg=action)
            self.assertIn("SEMANTIC_ACTION_MISSING_PAYLOAD", codes, msg=action)

    def test_tag_payload_errors(self) -> None:
        codes = self._validate(
            [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "params": {"tag": "", "tag_id": "1", "namespace": 2, "value": "x"},
                }
            ]
        )
        self.assertIn("SEMANTIC_TAG_MISSING_NAME", codes)
        self.assertIn("SEMANTIC_TAG_INVALID_ID", codes)
        self.assertIn("SEMANTIC_TAG_NAMESPACE_UNSUPPORTED", codes)
        self.assertIn("SET_VALUE_INVALID_VALUE", codes)

    def test_set_value_rejects_placeholders(self) -> None:
        for value in ("<No value>", "", "1,2", "1.0.0", "--1", "- 1", "1e5", True, None):
            codes = self._validate(
                [
                    {
                        "type": SET_VALUE_ACTION_TYPE,
                        "params": {"tag": "v", "tag_id": 1, "value": value},
                    }
                ]
            )
            self.assertIn("SET_VALUE_INVALID_VALUE", codes, msg=value)

    def test_set_value_accepts_large_int_without_float_overflow(self) -> None:
        codes = self._validate(
            [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "params": {"tag": "v", "tag_id": 1, "value": 10**400},
                }
            ]
        )
        self.assertEqual(codes, set())

    def test_set_bit_in_tag_rejects_negative_and_non_int(self) -> None:
        for bit in (-1, "1", 1.5, True):
            codes = self._validate(
                [
                    {
                        "type": SET_BIT_IN_TAG_ACTION_TYPE,
                        "params": {"tag": "v", "tag_id": 1, "bit": bit},
                    }
                ]
            )
            self.assertIn("SET_BIT_IN_TAG_INVALID_BIT", codes, msg=bit)

    def test_slot_mismatch_errors(self) -> None:
        codes = self._validate(
            [
                {
                    "type": SET_VALUE_ACTION_TYPE,
                    "slot": "Random",
                    "args": "(v#1%1,1)",
                    "params": {"tag": "v", "tag_id": 1, "value": "1"},
                }
            ]
        )
        self.assertIn("SEMANTIC_ACTION_SLOT_MISMATCH", codes)

        codes = self._validate(
            [
                {
                    "type": RUN_SCRIPT_ACTION_TYPE,
                    "slot": "load_1",
                    "params": {"script": "load_2"},
                }
            ]
        )
        self.assertIn("RUN_SCRIPT_SLOT_MISMATCH", codes)

    def test_script_without_name_errors(self) -> None:
        codes = self._validate([{"type": RUN_SCRIPT_ACTION_TYPE, "params": {}}])
        self.assertIn("RUN_SCRIPT_MISSING_SCRIPT", codes)


class TestCompareSpecsSemanticActions(unittest.TestCase):
    """Round-trip equivalence catches semantic payload and raw-text drift."""

    @staticmethod
    def _spec() -> dict:
        return {
            "dsl_version": "1.0",
            "screens": [
                {
                    "screen_name": "画面_1",
                    "widgets": [],
                    "screen_events": [
                        {
                            "trigger": "loaded()",
                            "signal": "loaded()",
                            "actions": [
                                {
                                    "type": SET_VALUE_ACTION_TYPE,
                                    "slot": "SetValue",
                                    "args": "(变量_1#1%1,150)",
                                    "signal": "loaded()",
                                    "params": {
                                        "tag": "变量_1",
                                        "tag_id": 1,
                                        "namespace": 1,
                                        "value": "150",
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
            "templates": [],
            "popups": [],
        }

    def test_identical_semantic_actions_are_equivalent(self) -> None:
        report = compare_specs(self._spec(), copy.deepcopy(self._spec()))
        self.assertTrue(report["equivalent"], report["differences"])

    def test_params_drift_is_reported(self) -> None:
        new = copy.deepcopy(self._spec())
        new["screens"][0]["screen_events"][0]["actions"][0]["params"]["value"] = "151"
        report = compare_specs(self._spec(), new)
        self.assertFalse(report["equivalent"])

    def test_raw_text_drift_is_reported(self) -> None:
        new = copy.deepcopy(self._spec())
        new["screens"][0]["screen_events"][0]["actions"][0]["args"] = "(变量_1#1%1, 150)"
        report = compare_specs(self._spec(), new)
        self.assertFalse(report["equivalent"])


class TestScriptListReading(unittest.TestCase):
    """``ScriptList`` lookup degrades safely when the table is absent."""

    class _Codec:
        def __init__(self, rows=None, error: Exception | None = None) -> None:
            self.rows = rows or []
            self.error = error

        def query(self, path: Path, sql: str) -> list[list[str | None]]:
            assert "ScriptList" in sql
            if self.error is not None:
                raise self.error
            return self.rows

    def _names(self, codec) -> set[str]:
        from itpeasy.hmiproj.export import HmiprojExporter

        exporter = HmiprojExporter(codec=codec, catalog={})
        return exporter._read_script_names(Path("unused.hmiproj"))

    def test_collects_names_and_skips_nulls_and_blanks(self) -> None:
        codec = self._Codec(rows=[["load_1"], [None], [""], ["Script_1"]])
        self.assertEqual(self._names(codec), {"load_1", "Script_1"})

    def test_missing_table_degrades_to_empty(self) -> None:
        import sqlite3

        codec = self._Codec(error=sqlite3.OperationalError("no such table: ScriptList"))
        self.assertEqual(self._names(codec), set())

    def test_bridge_error_degrades_to_empty(self) -> None:
        from itpeasy.hmiproj.codec import HmiprojCodecError

        codec = self._Codec(error=HmiprojCodecError("no such table: ScriptList"))
        self.assertEqual(self._names(codec), set())


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and the demo project"
)
class TestDemoScriptActionIntegration(unittest.TestCase):
    """The vendor demo exports semantic rows and rebuilds the same bytes."""

    def test_demo_semantic_actions_export_and_rebuild_verbatim(self) -> None:
        from itpeasy.hmiproj.codec import NativeSqliteCodec
        from itpeasy.hmiproj.export import HmiprojExporter

        exporter = HmiprojExporter(codec=NativeSqliteCodec())
        result = exporter.export_project(DEMO_PROJECT)
        spec = result.spec
        by_slot: dict[str, tuple[dict, dict]] = {}
        for collection in ("screens", "templates", "popups"):
            for screen in spec.get(collection) or []:
                for widget in screen.get("widgets") or []:
                    for event in widget.get("events") or []:
                        for action in event.get("actions") or []:
                            if action["type"] in SEMANTIC_ACTION_TYPES:
                                by_slot[action["slot"]] = (event, action)
        self.assertEqual(set(by_slot), {"load_1", "Random"})
        event, action = by_slot["load_1"]
        self.assertEqual(action["type"], RUN_SCRIPT_ACTION_TYPE)
        self.assertEqual(action["args"], "()")
        self.assertEqual(action["params"], {"script": "load_1"})
        self.assertEqual(result.report()["events"]["native"], 0)
        self.assertEqual(result.report()["events"]["unmapped"], 0)

        warnings: list[str] = []
        rows = build_event_rows(event, {}, {}, warnings, screen_name="画面_7")
        self.assertIn(("load_1", "()", "loaded()"), rows)
        self.assertEqual(warnings, [])

        event, action = by_slot["Random"]
        self.assertEqual(action["type"], RANDOM_ACTION_TYPE)
        self.assertEqual(action["args"], "(D 5#6%1)")
        self.assertEqual(
            action["params"], {"tag": "D 5", "tag_id": 6, "namespace": 1}
        )
        warnings = []
        rows = build_event_rows(event, {}, {}, warnings, screen_name="画面_9")
        self.assertIn(("Random", "(D 5#6%1)", "timeout()"), rows)
        self.assertEqual(warnings, [])


class TestPhase29ArgParsing(unittest.TestCase):
    """P29-b: the remaining evidence-backed ``Slot``/``Args`` shapes parse exactly."""

    def test_increase_decrease_delta_flag(self) -> None:
        cases = (
            ("(WordIndicator#3%1,100,0)", ("WordIndicator", 3, "100", "0")),
            ("(Word_Tag#18%1,1,0)", ("Word_Tag", 18, "1", "0")),
            ("(变量_9#9%1,10,1)", ("变量_9", 9, "10", "1")),
            ("(v#-2%1,-3,1)", ("v", -2, "-3", "1")),
        )
        for args, expected in cases:
            parsed = parse_tag_delta_flag_args(args)
            assert parsed is not None, args
            self.assertEqual(
                (parsed.name, parsed.tag_id, parsed.delta, parsed.flag),
                expected,
                msg=args,
            )

    def test_delta_flag_rejects_bad_shapes(self) -> None:
        for args in (
            "(<No value>,1,0)",
            "(WordIndicator#3%1,100)",
            "(WordIndicator#3%1,100,0,1)",
            "(WordIndicator#3%1,1.5,0)",
            "(v#1%1, 1,0)",
            "(v#1%1,1, 0)",
            "( v#1%1,1,0)",
            "(v#1%1,1,0 )",
            "(画面#1%2,1,0)",
            "(v#1%1,1)",
            None,
            123,
        ):
            self.assertIsNone(parse_tag_delta_flag_args(args), msg=args)  # type: ignore[arg-type]

    def test_publish_ref_literal_percent_ten(self) -> None:
        cases = (
            ("(Publisher_0#1%10,1)", ("Publisher_0", 1, "1")),
            ("(Publisher_1#2%10,1)", ("Publisher_1", 2, "1")),
        )
        for args, expected in cases:
            parsed = parse_publish_ref_args(args)
            assert parsed is not None, args
            self.assertEqual(
                (parsed.name, parsed.tag_id, parsed.literal), expected, msg=args
            )

    def test_publish_ref_rejects_other_shapes(self) -> None:
        for args in (
            "(Publisher_0#1%1,1)",  # wrong namespace
            "(Publisher_0#1%10)",  # missing literal
            "(Publisher_0#1%10,1,2)",
            "(Publisher_0#1%10, 1)",
            "( Publisher_0#1%10,1)",
            "(Publisher_0#1%10,1 )",
            None,
        ):
            self.assertIsNone(parse_publish_ref_args(args), msg=args)  # type: ignore[arg-type]

    def test_logon_two_percent_one_refs(self) -> None:
        cases = (
            (
                "(UserName#30%1,UserPassword#35%1)",
                ("UserName", 30, "UserPassword", 35),
            ),
            ("(变量_5#2%1,变量_6#3%1)", ("变量_5", 2, "变量_6", 3)),
        )
        for args, expected in cases:
            parsed = parse_logon_args(args)
            assert parsed is not None, args
            self.assertEqual(
                (parsed.user, parsed.user_id, parsed.password, parsed.password_id),
                expected,
                msg=args,
            )

    def test_logon_rejects_bad_shapes(self) -> None:
        for args in (
            "(UserName#30%1)",  # single ref
            "(UserName#30%1,Password#35%1,Extra#1%1)",  # three refs
            "(UserName#30%1, UserPassword#35%1)",  # padded second name
            "(UserName#30%2,UserPassword#35%1)",  # wrong namespace
            "(UserName#30%1,UserPassword#35%10)",
            "(<No value>,UserPassword#35%1)",
            None,
        ):
            self.assertIsNone(parse_logon_args(args), msg=args)  # type: ignore[arg-type]

    def test_set_language_bare_literal(self) -> None:
        for args, expected in (
            ("(Toggle)", "Toggle"),
            ("(en_US)", "en_US"),
            ("(zh_CN)", "zh_CN"),
        ):
            self.assertEqual(parse_bare_literal_args(args), expected, msg=args)

    def test_set_language_rejects_tag_ref_and_bad(self) -> None:
        for args in (
            "(language#26%1)",  # tag reference variant: not a bare literal
            "(Toggle,extra)",
            "( Toggle)",
            "(Toggle )",
            "()",
            "(a,b)",
            None,
            5,
        ):
            self.assertIsNone(parse_bare_literal_args(args), msg=args)  # type: ignore[arg-type]

    def test_set_language_tag_ref(self) -> None:
        parsed = parse_tag_ref_args("(language#26%1)")
        assert parsed is not None
        self.assertEqual(
            (parsed.name, parsed.tag_id, parsed.literal), ("language", 26, None)
        )
        for args in ("(Toggle)", "(language#26%2)", "(language#%1)", None):
            self.assertIsNone(parse_tag_ref_args(args), msg=args)  # type: ignore[arg-type]

    def test_log_tag_group_ref(self) -> None:
        parsed = parse_tag_list_ref_args("(变量组_2#2%7)")
        assert parsed is not None
        self.assertEqual((parsed.name, parsed.tag_id), ("变量组_2", 2))
        for args in (
            "(变量组_2#2%1)",  # Tags.Id, not TagList.Id
            "(变量组_2#2%10)",
            "(变量组_2#2)",
            "(变量组_2#2%7,extra)",
            "( 变量组_2#2%7)",
            None,
        ):
            self.assertIsNone(parse_tag_list_ref_args(args), msg=args)  # type: ignore[arg-type]

    def test_empty_args(self) -> None:
        for args in (None, "()"):
            self.assertTrue(is_empty_args(args), msg=args)
        for args in ("", "( )", "(Toggle)", "(\n)"):
            self.assertFalse(is_empty_args(args), msg=args)


class TestPhase29ExportMapping(unittest.TestCase):
    """P29-b: ``map_function_row`` upgrades the new slots and keeps the raw text."""

    def _map(self, slot: str, args, signal: str = "clicked()"):
        return map_function_row(
            _row(slot, args, signal), names_by_id={}, exported_ids=None
        )

    def test_increase_value(self) -> None:
        mapped = self._map("IncreaseValue", "(WordIndicator#3%1,100,0)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, INCREASE_VALUE_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "IncreaseValue")
        self.assertEqual(mapped.action.args, "(WordIndicator#3%1,100,0)")
        self.assertEqual(
            mapped.action.params,
            {
                "tag": "WordIndicator",
                "tag_id": 3,
                "namespace": 1,
                "delta": "100",
                "flag": "0",
            },
        )

    def test_decrease_value(self) -> None:
        mapped = self._map("DecreaseValue", "(Word_Tag#18%1,1,0)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, DECREASE_VALUE_ACTION_TYPE)
        self.assertEqual(mapped.action.params["delta"], "1")

    def test_decrease_value_no_value_is_semantic(self) -> None:
        mapped = self._map("DecreaseValue", "(<No value>,1,0)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, DECREASE_VALUE_ACTION_TYPE)
        self.assertEqual(mapped.action.args, "(<No value>,1,0)")
        self.assertEqual(
            mapped.action.params,
            {"placeholder": True, "delta": 1, "flag": 0},
        )

    def test_alarm_view_widget_refs(self) -> None:
        for slot, expected_type in (
            ("AlarmViewAcknowledgeAlarm", ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE),
            ("AlarmViewShowOperatorNotes", ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE),
        ):
            mapped = self._map(slot, "(报警视图_1#100001%6)")
            assert mapped.action is not None, slot
            self.assertEqual(mapped.action.type, expected_type, msg=slot)
            self.assertEqual(mapped.action.slot, slot, msg=slot)
            self.assertEqual(mapped.action.args, "(报警视图_1#100001%6)", msg=slot)
            self.assertEqual(
                mapped.action.params,
                {"widget": "报警视图_1", "widget_id": 100001},
                msg=slot,
            )

    def test_set_bit_and_reset_bit_single_reference(self) -> None:
        for slot, expected in (
            ("SetBit", SET_BIT_ACTION_TYPE),
            ("ResetBit", RESET_BIT_ACTION_TYPE),
        ):
            mapped = self._map(slot, "(BitIndicator#2%1)")
            assert mapped.action is not None, slot
            self.assertEqual(mapped.action.type, expected, msg=slot)
            self.assertEqual(
                mapped.action.params,
                {"tag": "BitIndicator", "tag_id": 2, "namespace": 1},
                msg=slot,
            )

    def test_invert_bit_in_tag(self) -> None:
        mapped = self._map("InvertBitInTag", "(变量_1#1%1,2)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, INVERT_BIT_IN_TAG_ACTION_TYPE)
        self.assertEqual(
            mapped.action.params,
            {"tag": "变量_1", "tag_id": 1, "namespace": 1, "bit": 2},
        )

    def test_publish_tag_keeps_percent_ten(self) -> None:
        mapped = self._map("PublishTag", "(Publisher_0#1%10,1)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, PUBLISH_TAG_ACTION_TYPE)
        self.assertEqual(mapped.action.args, "(Publisher_0#1%10,1)")
        self.assertEqual(
            mapped.action.params,
            {"tag": "Publisher_0", "tag_id": 1, "namespace": 10, "value": "1"},
        )

    def test_logon_two_tags(self) -> None:
        mapped = self._map("Logon", "(UserName#30%1,UserPassword#35%1)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, LOGON_ACTION_TYPE)
        self.assertEqual(
            mapped.action.params,
            {
                "user": "UserName",
                "user_id": 30,
                "password": "UserPassword",
                "password_id": 35,
            },
        )

    def test_set_language_literal(self) -> None:
        mapped = self._map("SetLanguage", "(Toggle)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, SET_LANGUAGE_ACTION_TYPE)
        self.assertEqual(mapped.action.params, {"language": "Toggle"})

    def test_set_language_tag_ref(self) -> None:
        mapped = self._map("SetLanguage", "(language#26%1)", "change()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, SET_LANGUAGE_ACTION_TYPE)
        self.assertEqual(mapped.action.args, "(language#26%1)")
        self.assertEqual(
            mapped.action.params,
            {"tag": "language", "tag_id": 26, "namespace": 1},
        )

    def test_log_tag_group(self) -> None:
        mapped = self._map("LogTagGroup", "(变量组_2#2%7)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, LOG_TAG_GROUP_ACTION_TYPE)
        self.assertEqual(mapped.action.args, "(变量组_2#2%7)")
        self.assertEqual(
            mapped.action.params,
            {"group": "变量组_2", "group_id": 2, "namespace": 7},
        )

    def test_logoff_and_open_control_panel_no_args(self) -> None:
        for slot, args, expected_type in (
            ("Logoff", "()", LOGOFF_ACTION_TYPE),
            ("Logoff", None, LOGOFF_ACTION_TYPE),
            ("OpenControlPanel", "()", OPEN_CONTROL_PANEL_ACTION_TYPE),
        ):
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, expected_type, msg=(slot, args))
            # Raw Args stay byte-exact: ``()`` or SQL NULL.
            self.assertEqual(mapped.action.args, args, msg=(slot, args))
            self.assertEqual(mapped.action.params, {}, msg=(slot, args))

    def test_logoff_and_open_control_panel_reject_other_args(self) -> None:
        for slot in ("Logoff", "OpenControlPanel"):
            mapped = self._map(slot, "(1)")
            assert mapped.action is not None, slot
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=slot)

    def test_get_user_name(self) -> None:
        mapped = self._map("GetUserName", "(用户名#2%1)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, GET_USER_NAME_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "GetUserName")
        self.assertEqual(mapped.action.args, "(用户名#2%1)")
        self.assertEqual(
            mapped.action.params,
            {"tag": "用户名", "tag_id": 2, "namespace": 1},
        )

    def test_get_password_and_invert_bit(self) -> None:
        cases = (
            (
                "GetPassword",
                "(变量_6#3%1)",
                GET_PASSWORD_ACTION_TYPE,
                {"tag": "变量_6", "tag_id": 3, "namespace": 1},
            ),
            (
                "InvertBit",
                "(BitIndicator#2%1)",
                INVERT_BIT_ACTION_TYPE,
                {"tag": "BitIndicator", "tag_id": 2, "namespace": 1},
            ),
        )
        for slot, args, expected_type, expected_params in cases:
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, expected_type, msg=(slot, args))
            self.assertEqual(mapped.action.slot, slot, msg=(slot, args))
            self.assertEqual(mapped.action.args, args, msg=(slot, args))
            self.assertEqual(mapped.action.params, expected_params, msg=(slot, args))

    def test_activate_screen_by_number(self) -> None:
        mapped = self._map("ActivateScreenByNumber", "(参数窗口变量#22%1)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "ActivateScreenByNumber")
        self.assertEqual(mapped.action.args, "(参数窗口变量#22%1)")
        self.assertEqual(
            mapped.action.params,
            {"tag": "参数窗口变量", "tag_id": 22, "namespace": 1},
        )

    def test_load_data_record(self) -> None:
        for args, expected_items in (
            (
                "(配方_1#1%3,recipe_data_num#27%1,recipe_status#20%1)",
                [
                    {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                    {"kind": "ref", "name": "recipe_data_num", "id": 27, "namespace": 1},
                    {"kind": "ref", "name": "recipe_status", "id": 20, "namespace": 1},
                ],
            ),
            (
                "(变量_6#6%1,变量_7#7%1,变量_8#8%1)",
                [
                    {"kind": "ref", "name": "变量_6", "id": 6, "namespace": 1},
                    {"kind": "ref", "name": "变量_7", "id": 7, "namespace": 1},
                    {"kind": "ref", "name": "变量_8", "id": 8, "namespace": 1},
                ],
            ),
        ):
            mapped = self._map("LoadDataRecord", args)
            assert mapped.action is not None, args
            self.assertEqual(mapped.action.type, LOAD_DATA_RECORD_ACTION_TYPE)
            self.assertEqual(mapped.action.slot, "LoadDataRecord")
            self.assertEqual(mapped.action.args, args)
            self.assertEqual(mapped.action.params, {"items": expected_items})

    def test_get_data_record_from_plc(self) -> None:
        args = "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)"
        mapped = self._map("GetDataRecordFromPLC", args)
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, GET_DATA_RECORD_FROM_PLC_ACTION_TYPE)
        self.assertEqual(mapped.action.slot, "GetDataRecordFromPLC")
        self.assertEqual(mapped.action.args, args)
        self.assertEqual(
            mapped.action.params,
            {
                "items": [
                    {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                    {"kind": "ref", "name": "recipe_data_num", "id": 27, "namespace": 1},
                    {"kind": "literal", "value": "1"},
                    {"kind": "literal", "value": "1"},
                    {"kind": "ref", "name": "recipe_status", "id": 20, "namespace": 1},
                ]
            },
        )

    def test_data_record_placeholder_stays_native(self) -> None:
        for slot in ("LoadDataRecord", "GetDataRecordFromPLC"):
            args = "(配方_1#1%3,<No value>)"
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=slot)
            self.assertEqual(mapped.action.args, args)

    def test_data_record_invalid_items_stay_native(self) -> None:
        for slot in ("LoadDataRecord", "GetDataRecordFromPLC"):
            args = "(配方_1#1%2)"
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=slot)
            self.assertEqual(mapped.action.args, args)


class TestPhase29hRecipeActions(unittest.TestCase):
    """P29-h: recipe-family slots reuse the ordered ``params.items`` grammar."""

    #: Exact vendor Args for every P29-h slot (see the P29-h evidence doc).
    VENDOR_ARGS = (
        (
            "SaveDataRecord",
            SAVE_DATA_RECORD_ACTION_TYPE,
            "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)",
        ),
        (
            "SetDataRecordToPLC",
            SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
            "(配方_1#1%3,recipe_data_num#27%1,1,recipe_status#20%1)",
        ),
        (
            "DeleteDataRecord",
            DELETE_DATA_RECORD_ACTION_TYPE,
            "(变量_6#6%1,变量_7#7%1,1,1,变量_8#8%1)",
        ),
        (
            "GetDataRecordName",
            GET_DATA_RECORD_NAME_ACTION_TYPE,
            "(变量_6#6%1,变量_7#7%1,变量_13#9%1,变量_14#10%1,变量_8#8%1)",
        ),
        (
            "GetDataRecordTagsFromPLC",
            GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
            "(变量_6#6%1,变量_8#8%1)",
        ),
        (
            "SetDataRecordTagsToPLC",
            SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
            "(变量_6#6%1,变量_8#8%1)",
        ),
        (
            "SetRecipeTags",
            SET_RECIPE_TAGS_ACTION_TYPE,
            "(变量_6#6%1,1,1,变量_8#8%1)",
        ),
    )

    @staticmethod
    def _map(slot: str, args, signal: str = "clicked()"):
        return map_function_row(
            _row(slot, args, signal), names_by_id={}, exported_ids=None
        )

    @staticmethod
    def _rows(event: dict):
        warnings: list[str] = []
        rows = build_event_rows(event, {}, {}, warnings, screen_name="s")
        return rows, warnings

    @staticmethod
    def _validate(actions: list[dict]) -> set[str]:
        spec = ScreenSpec.from_dict(
            {"widgets": [], "screen_events": [{"trigger": "click", "actions": actions}]}
        )
        result = validate_screen(spec)
        return {issue.code for issue in result.errors}

    def test_vendor_shapes_classify_with_items(self) -> None:
        for slot, expected_type, args in self.VENDOR_ARGS:
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, expected_type, msg=slot)
            self.assertEqual(mapped.action.slot, slot, msg=slot)
            self.assertEqual(mapped.action.args, args, msg=slot)
            items = mapped.action.params["items"]
            self.assertTrue(
                all(item["kind"] in {"ref", "literal"} for item in items), msg=slot
            )

    def test_recipe_items_round_trip_byte_identical(self) -> None:
        for slot, expected_type, args in self.VENDOR_ARGS:
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, expected_type, msg=slot)
            event = {
                "trigger": mapped.trigger,
                "signal": mapped.signal,
                "actions": [
                    {
                        "type": mapped.action.type,
                        "slot": mapped.action.slot,
                        "args": mapped.action.args,
                        "signal": mapped.action.signal,
                        "params": mapped.action.params,
                    }
                ],
            }
            rows, _warnings = self._rows(event)
            self.assertEqual(rows, [(slot, args, "clicked()")], msg=slot)

    def test_authored_recipe_items_rebuild_vendor_args(self) -> None:
        # Drop the raw Args and let the formatter rebuild them from items.
        actions = []
        expected = []
        for slot, expected_type, args in self.VENDOR_ARGS:
            items = parse_data_record_args(args)
            assert items is not None, (slot, args)
            actions.append({"type": expected_type, "params": {"items": items}})
            expected.append((slot, args, "clicked()"))
        rows, _warnings = self._rows({"trigger": "click", "actions": actions})
        self.assertEqual(rows, expected)

    def test_pinned_recipe_arity_mismatch_stays_native(self) -> None:
        cases = (
            (
                "SaveDataRecord",
                "(配方_1#1%3,recipe_data_num#27%1,1,recipe_status#20%1)",
            ),
            (
                "SaveDataRecord",
                "(配方_1#1%3,recipe_data_num#27%1,1,1,1,recipe_status#20%1)",
            ),
            (
                "SetDataRecordToPLC",
                "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)",
            ),
        )
        for slot, args in cases:
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=(slot, args))
            self.assertEqual(mapped.action.args, args, msg=(slot, args))

    def test_recipe_placeholders_stay_native(self) -> None:
        for slot, _expected_type, _args in self.VENDOR_ARGS:
            args = "(配方_1#1%3,<No value>)"
            mapped = self._map(slot, args)
            assert mapped.action is not None, (slot, args)
            self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE, msg=slot)
            self.assertEqual(mapped.action.args, args, msg=slot)

    def test_single_sample_slots_accept_other_counts(self) -> None:
        # Only the two multi-project slots pin their arity; a single vendor row
        # cannot prove that the project configured every field.
        args = "(变量_6#6%1,变量_7#7%1,变量_13#9%1)"
        mapped = self._map("GetDataRecordTagsFromPLC", args)
        assert mapped.action is not None
        self.assertEqual(
            mapped.action.type, GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE
        )
        self.assertEqual(
            mapped.action.params["items"],
            [
                {"kind": "ref", "name": "变量_6", "id": 6, "namespace": 1},
                {"kind": "ref", "name": "变量_7", "id": 7, "namespace": 1},
                {"kind": "ref", "name": "变量_13", "id": 9, "namespace": 1},
            ],
        )

    def test_print_bitmap_placeholders_stay_native(self) -> None:
        args = (
            "(<No value>,<No value>,<No value>,<No value>,<No value>,<No value>,"
            "<No value>)"
        )
        mapped = self._map("PrintBitMap", args, "pressed()")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, NATIVE_ACTION_TYPE)
        self.assertEqual(mapped.action.args, args)

    def test_decrease_value_placeholder_is_semantic(self) -> None:
        mapped = self._map("DecreaseValue", "(<No value>,1,0)")
        assert mapped.action is not None
        self.assertEqual(mapped.action.type, DECREASE_VALUE_ACTION_TYPE)
        self.assertEqual(
            mapped.action.params,
            {"placeholder": True, "delta": 1, "flag": 0},
        )

    def test_authored_recipe_actions_build_args(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": SAVE_DATA_RECORD_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "ref", "name": "recipe_data_num", "id": 27},
                            {"kind": "literal", "value": 1},
                            {"kind": "literal", "value": "1"},
                            {"kind": "ref", "name": "recipe_status", "id": 20},
                        ]
                    },
                },
                {
                    "type": SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "ref", "name": "recipe_data_num", "id": 27},
                            {"kind": "literal", "value": 1},
                            {"kind": "ref", "name": "recipe_status", "id": 20},
                        ]
                    },
                },
                {
                    "type": SET_RECIPE_TAGS_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "变量_6", "id": 6},
                            {"kind": "literal", "value": 1},
                            {"kind": "literal", "value": 1},
                            {"kind": "ref", "name": "变量_8", "id": 8},
                        ]
                    },
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                (
                    "SaveDataRecord",
                    "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)",
                    "clicked()",
                ),
                (
                    "SetDataRecordToPLC",
                    "(配方_1#1%3,recipe_data_num#27%1,1,recipe_status#20%1)",
                    "clicked()",
                ),
                ("SetRecipeTags", "(变量_6#6%1,1,1,变量_8#8%1)", "clicked()"),
            ],
        )
        # The authored path builds Args; it does not warn for %3 since the
        # rebuild preserves the raw recipe namespace verbatim.
        self.assertEqual(warnings, [])

    def test_authored_pinned_arity_mismatch_is_skipped_with_warning(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": SAVE_DATA_RECORD_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "literal", "value": 1},
                        ]
                    },
                }
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("no usable params", warnings[0])

    def test_recipe_validation_accepts_vendor_shapes(self) -> None:
        actions = []
        for slot, expected_type, args in self.VENDOR_ARGS:
            mapped = self._map(slot, args)
            assert mapped.action is not None, slot
            actions.append(
                {
                    "type": expected_type,
                    "slot": slot,
                    "args": args,
                    "signal": "clicked()",
                    "params": mapped.action.params,
                }
            )
        self.assertEqual(self._validate(actions), set())

    def test_recipe_validation_pins_two_slot_counts(self) -> None:
        for expected_type, slot in (
            (SAVE_DATA_RECORD_ACTION_TYPE, "SaveDataRecord"),
            (SET_DATA_RECORD_TO_PLC_ACTION_TYPE, "SetDataRecordToPLC"),
        ):
            short = {
                "type": expected_type,
                "params": {
                    "items": [
                        {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                        {"kind": "literal", "value": 1},
                    ]
                },
            }
            codes = self._validate([short])
            self.assertIn("RECIPE_ACTION_ITEM_SHAPE_MISMATCH", codes, msg=slot)
        good = {
            "type": SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
            "params": {
                "items": [
                    {"kind": "ref", "name": "a", "id": 1},
                    {"kind": "ref", "name": "b", "id": 2},
                    {"kind": "literal", "value": 1},
                    {"kind": "ref", "name": "c", "id": 3},
                ]
            },
        }
        self.assertEqual(self._validate([good]), set())

    def test_recipe_validation_generic_item_errors(self) -> None:
        cases = (
            ({"items": []}, "DATA_RECORD_INVALID_ITEMS"),
            ({"items": [{"kind": "literal", "value": 1}]}, "DATA_RECORD_MISSING_REF"),
            (
                {
                    "items": [
                        {"kind": "ref", "name": "a", "id": 1, "namespace": 2},
                        {"kind": "ref", "name": "b", "id": 2},
                    ]
                },
                "DATA_RECORD_REF_NAMESPACE_UNSUPPORTED",
            ),
            (
                {
                    "items": [
                        {"kind": "ref", "name": "a", "id": 1},
                        {"kind": "ref", "name": "b", "id": 2},
                        {"kind": "literal", "value": 1.5},
                        {"kind": "literal", "value": 1},
                    ]
                },
                "DATA_RECORD_LITERAL_INVALID",
            ),
        )
        for params, code in cases:
            codes = self._validate(
                [{"type": DELETE_DATA_RECORD_ACTION_TYPE, "params": params}]
            )
            self.assertIn(code, codes, msg=params)

    def test_compare_specs_catches_recipe_item_drift(self) -> None:
        spec = {
            "dsl_version": "1.0",
            "screens": [
                {
                    "screen_name": "画面_1",
                    "widgets": [],
                    "screen_events": [
                        {
                            "trigger": "click",
                            "actions": [
                                {
                                    "type": SET_RECIPE_TAGS_ACTION_TYPE,
                                    "slot": "SetRecipeTags",
                                    "args": "(变量_6#6%1,1,1,变量_8#8%1)",
                                    "signal": "clicked()",
                                    "params": {
                                        "items": [
                                            {"kind": "ref", "name": "变量_6", "id": 6},
                                            {"kind": "literal", "value": "1"},
                                            {"kind": "literal", "value": "1"},
                                            {"kind": "ref", "name": "变量_8", "id": 8},
                                        ]
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
            "templates": [],
            "popups": [],
        }
        new = copy.deepcopy(spec)
        new["screens"][0]["screen_events"][0]["actions"][0]["params"]["items"][1][
            "value"
        ] = "2"
        report = compare_specs(spec, new)
        self.assertFalse(report["equivalent"])


class TestPhase29RebuildRows(unittest.TestCase):
    """P29-b: export -> rebuild keeps the row bytes; authored actions build Args."""

    def _rows(self, event: dict, **kw):
        warnings: list[str] = []
        rows = build_event_rows(
            event,
            kw.pop("screen_id_map", {}),
            {},
            warnings,
            screen_name="s",
            widget_id_map=kw.pop("widget_id_map", {}),
            **kw,
        )
        return rows, warnings

    def test_exported_rows_round_trip_verbatim(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": INCREASE_VALUE_ACTION_TYPE,
                    "slot": "IncreaseValue",
                    "args": "(WordIndicator#3%1,100,0)",
                    "signal": "clicked()",
                    "params": {
                        "tag": "WordIndicator",
                        "tag_id": 3,
                        "namespace": 1,
                        "delta": "100",
                        "flag": "0",
                    },
                },
                {
                    "type": SET_BIT_ACTION_TYPE,
                    "slot": "SetBit",
                    "args": "(BitIndicator#2%1)",
                    "signal": "clicked()",
                    "params": {"tag": "BitIndicator", "tag_id": 2, "namespace": 1},
                },
                {
                    "type": INVERT_BIT_IN_TAG_ACTION_TYPE,
                    "slot": "InvertBitInTag",
                    "args": "(变量_1#1%1,2)",
                    "signal": "clicked()",
                    "params": {
                        "tag": "变量_1",
                        "tag_id": 1,
                        "namespace": 1,
                        "bit": 2,
                    },
                },
                {
                    "type": LOGON_ACTION_TYPE,
                    "slot": "Logon",
                    "args": "(UserName#30%1,UserPassword#35%1)",
                    "signal": "clicked()",
                    "params": {
                        "user": "UserName",
                        "user_id": 30,
                        "password": "UserPassword",
                        "password_id": 35,
                    },
                },
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "slot": "SetLanguage",
                    "args": "(Toggle)",
                    "signal": "clicked()",
                    "params": {"language": "Toggle"},
                },
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "slot": "SetLanguage",
                    "args": "(language#26%1)",
                    "signal": "change()",
                    "params": {"tag": "language", "tag_id": 26, "namespace": 1},
                },
                {
                    "type": LOGOFF_ACTION_TYPE,
                    "slot": "Logoff",
                    "args": "()",
                    "signal": "clicked()",
                    "params": {},
                },
                {
                    "type": LOGOFF_ACTION_TYPE,
                    "slot": "Logoff",
                    "args": None,
                    "signal": "clicked()",
                    "params": {},
                },
                {
                    "type": OPEN_CONTROL_PANEL_ACTION_TYPE,
                    "slot": "OpenControlPanel",
                    "args": "()",
                    "signal": "clicked()",
                    "params": {},
                },
                {
                    "type": GET_USER_NAME_ACTION_TYPE,
                    "slot": "GetUserName",
                    "args": "(用户名#2%1)",
                    "signal": "clicked()",
                    "params": {"tag": "用户名", "tag_id": 2, "namespace": 1},
                },
                {
                    "type": LOAD_DATA_RECORD_ACTION_TYPE,
                    "slot": "LoadDataRecord",
                    "args": "(配方_1#1%3,recipe_data_num#27%1,recipe_status#20%1)",
                    "signal": "clicked()",
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "ref", "name": "recipe_data_num", "id": 27, "namespace": 1},
                            {"kind": "ref", "name": "recipe_status", "id": 20, "namespace": 1},
                        ]
                    },
                },
                {
                    "type": GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
                    "slot": "GetDataRecordFromPLC",
                    "args": "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)",
                    "signal": "clicked()",
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "ref", "name": "recipe_data_num", "id": 27, "namespace": 1},
                            {"kind": "literal", "value": "1"},
                            {"kind": "literal", "value": "1"},
                            {"kind": "ref", "name": "recipe_status", "id": 20, "namespace": 1},
                        ]
                    },
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("IncreaseValue", "(WordIndicator#3%1,100,0)", "clicked()"),
                ("SetBit", "(BitIndicator#2%1)", "clicked()"),
                ("InvertBitInTag", "(变量_1#1%1,2)", "clicked()"),
                ("Logon", "(UserName#30%1,UserPassword#35%1)", "clicked()"),
                ("SetLanguage", "(Toggle)", "clicked()"),
                ("SetLanguage", "(language#26%1)", "change()"),
                ("Logoff", "()", "clicked()"),
                ("Logoff", None, "clicked()"),
                ("OpenControlPanel", "()", "clicked()"),
                ("GetUserName", "(用户名#2%1)", "clicked()"),
                (
                    "LoadDataRecord",
                    "(配方_1#1%3,recipe_data_num#27%1,recipe_status#20%1)",
                    "clicked()",
                ),
                (
                    "GetDataRecordFromPLC",
                    "(配方_1#1%3,recipe_data_num#27%1,1,1,recipe_status#20%1)",
                    "clicked()",
                ),
            ],
        )
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("uses %3" in warning for warning in warnings), warnings)

    def test_publish_tag_percent_ten_preserved_with_warning(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": PUBLISH_TAG_ACTION_TYPE,
                    "slot": "PublishTag",
                    "args": "(Publisher_0#1%10,1)",
                    "signal": "clicked()",
                    "params": {
                        "tag": "Publisher_0",
                        "tag_id": 1,
                        "namespace": 10,
                        "value": "1",
                    },
                }
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [("PublishTag", "(Publisher_0#1%10,1)", "clicked()")])
        self.assertEqual(len(warnings), 1)
        self.assertIn("%10", warnings[0])
        self.assertIn("preserved verbatim", warnings[0])

    def test_log_tag_group_percent_seven_preserved_with_warning(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": LOG_TAG_GROUP_ACTION_TYPE,
                    "slot": "LogTagGroup",
                    "args": "(变量组_2#2%7)",
                    "signal": "clicked()",
                    "params": {"group": "变量组_2", "group_id": 2, "namespace": 7},
                }
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [("LogTagGroup", "(变量组_2#2%7)", "clicked()")])
        self.assertEqual(len(warnings), 1)
        self.assertIn("%7", warnings[0])
        self.assertIn("preserved verbatim", warnings[0])

    def test_authored_log_tag_group_builds_args(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": LOG_TAG_GROUP_ACTION_TYPE,
                    "params": {"group": "变量组_2", "group_id": 2, "namespace": 7},
                }
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [("LogTagGroup", "(变量组_2#2%7)", "clicked()")])
        self.assertEqual(len(warnings), 0)

    def test_authored_data_record_builds_args(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": LOAD_DATA_RECORD_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "ref", "name": "status", "id": 20, "namespace": 1},
                        ]
                    },
                },
                {
                    "type": GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "literal", "value": 1},
                            {"kind": "ref", "name": "status", "id": 20, "namespace": 1},
                        ]
                    },
                },
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("LoadDataRecord", "(配方_1#1%3,status#20%1)", "clicked()"),
                ("GetDataRecordFromPLC", "(配方_1#1%3,1,status#20%1)", "clicked()"),
            ],
        )
        self.assertEqual(warnings, [])

    def test_authored_no_arg_actions_build_vendor_forms(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {"type": LOGOFF_ACTION_TYPE, "params": {}},
                {"type": OPEN_CONTROL_PANEL_ACTION_TYPE, "params": {}},
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [("Logoff", None, "clicked()"), ("OpenControlPanel", "()", "clicked()")])
        self.assertEqual(warnings, [])

    def test_authored_widget_and_placeholder_actions_build_args(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
                    "params": {"widget": "报警视图_1", "widget_id": 100001},
                },
                {
                    "type": DECREASE_VALUE_ACTION_TYPE,
                    "params": {"placeholder": True, "delta": 1, "flag": 0},
                },
            ],
        }
        rows, warnings = self._rows(event, widget_id_map={100001: 150001})
        self.assertEqual(
            rows,
            [
                ("AlarmViewAcknowledgeAlarm", "(报警视图_1#150001%6)", "clicked()"),
                ("DecreaseValue", "(<No value>,1,0)", "clicked()"),
            ],
        )
        self.assertEqual(warnings, [])

    def test_authored_set_language_tag_ref_builds_args(self) -> None:
        event = {
            "trigger": "change",
            "signal": "change()",
            "actions": [
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "params": {"tag": "language", "tag_id": 26, "namespace": 1},
                }
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [("SetLanguage", "(language#26%1)", "change()")])
        self.assertEqual(warnings, [])

    def test_authored_actions_build_args(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {
                    "type": INCREASE_VALUE_ACTION_TYPE,
                    "params": {
                        "tag": "Word_Tag",
                        "tag_id": 18,
                        "delta": 1,
                        "flag": 0,
                    },
                },
                {
                    "type": DECREASE_VALUE_ACTION_TYPE,
                    "params": {
                        "tag": "Word_Tag",
                        "tag_id": 18,
                        "delta": "1",
                        "flag": "0",
                    },
                },
                {"type": SET_BIT_ACTION_TYPE, "params": {"tag": "BitIndicator", "tag_id": 2}},
                {"type": RESET_BIT_ACTION_TYPE, "params": {"tag": "BitIndicator", "tag_id": 2}},
                {
                    "type": INVERT_BIT_IN_TAG_ACTION_TYPE,
                    "params": {"tag": "变量_1", "tag_id": 1, "bit": 2},
                },
                {
                    "type": PUBLISH_TAG_ACTION_TYPE,
                    "params": {"tag": "Publisher_0", "tag_id": 1, "namespace": 10, "value": 1},
                },
                {
                    "type": LOGON_ACTION_TYPE,
                    "params": {
                        "user": "UserName",
                        "user_id": 30,
                        "password": "UserPassword",
                        "password_id": 35,
                    },
                },
                {"type": SET_LANGUAGE_ACTION_TYPE, "params": {"language": "en_US"}},
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(
            rows,
            [
                ("IncreaseValue", "(Word_Tag#18%1,1,0)", "clicked()"),
                ("DecreaseValue", "(Word_Tag#18%1,1,0)", "clicked()"),
                ("SetBit", "(BitIndicator#2%1)", "clicked()"),
                ("ResetBit", "(BitIndicator#2%1)", "clicked()"),
                ("InvertBitInTag", "(变量_1#1%1,2)", "clicked()"),
                ("PublishTag", "(Publisher_0#1%10,1)", "clicked()"),
                ("Logon", "(UserName#30%1,UserPassword#35%1)", "clicked()"),
                ("SetLanguage", "(en_US)", "clicked()"),
            ],
        )
        # Authored publish_tag chooses %10 explicitly: no verbatim warning.
        self.assertEqual(warnings, [])

    def test_unusable_authored_payload_is_skipped(self) -> None:
        event = {
            "trigger": "click",
            "actions": [
                {"type": INCREASE_VALUE_ACTION_TYPE, "params": {"tag": "v", "tag_id": 1, "delta": "x", "flag": 0}},
                {"type": SET_BIT_ACTION_TYPE, "params": {"tag": "v", "tag_id": "1"}},
                {"type": PUBLISH_TAG_ACTION_TYPE, "params": {"tag": "p", "tag_id": 1, "namespace": 1, "value": 1}},
                {"type": LOGON_ACTION_TYPE, "params": {"user": "u", "user_id": 1}},
                {"type": SET_LANGUAGE_ACTION_TYPE, "params": {"language": "(bad)token"}},
            ],
        }
        rows, warnings = self._rows(event)
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 5)


class TestPhase29Validator(unittest.TestCase):
    """P29-b: authored new-type actions are verified before rebuild."""

    def _validate(self, actions: list[dict], trigger: str = "click", signal=None) -> set[str]:
        event: dict = {"trigger": trigger, "actions": actions}
        if signal is not None:
            event["signal"] = signal
        spec = ScreenSpec.from_dict({"widgets": [], "screen_events": [event]})
        result = validate_screen(spec)
        return {issue.code for issue in result.errors}

    def test_valid_new_actions(self) -> None:
        codes = self._validate(
            [
                {"type": INCREASE_VALUE_ACTION_TYPE, "params": {"tag": "v", "tag_id": 1, "delta": 100, "flag": 0}},
                {"type": DECREASE_VALUE_ACTION_TYPE, "params": {"tag": "v", "tag_id": 1, "delta": "1", "flag": "0"}},
                {"type": SET_BIT_ACTION_TYPE, "params": {"tag": "b", "tag_id": 2}},
                {"type": RESET_BIT_ACTION_TYPE, "params": {"tag": "b", "tag_id": 2}},
                {"type": INVERT_BIT_IN_TAG_ACTION_TYPE, "params": {"tag": "v", "tag_id": 1, "bit": 2}},
                {"type": PUBLISH_TAG_ACTION_TYPE, "params": {"tag": "p", "tag_id": 1, "namespace": 10, "value": 1}},
                {"type": LOGON_ACTION_TYPE, "params": {"user": "u", "user_id": 1, "password": "p", "password_id": 2}},
                {"type": SET_LANGUAGE_ACTION_TYPE, "params": {"language": "Toggle"}},
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "params": {"tag": "language", "tag_id": 26, "namespace": 1},
                },
                {
                    "type": LOG_TAG_GROUP_ACTION_TYPE,
                    "params": {"group": "变量组_2", "group_id": 2, "namespace": 7},
                },
                {"type": LOGOFF_ACTION_TYPE, "params": {}},
                {"type": OPEN_CONTROL_PANEL_ACTION_TYPE, "params": {}},
                {"type": GET_USER_NAME_ACTION_TYPE, "params": {"tag": "用户名", "tag_id": 2}},
                {
                    "type": LOAD_DATA_RECORD_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                            {"kind": "literal", "value": "1"},
                        ]
                    },
                },
                {
                    "type": GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
                    "params": {
                        "items": [
                            {"kind": "literal", "value": "1"},
                            {"kind": "ref", "name": "配方_1", "id": 1, "namespace": 3},
                        ]
                    },
                },
            ]
        )
        self.assertEqual(codes, set())

    def test_widget_ref_actions_validate(self) -> None:
        for action_type in (
            ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
            ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
        ):
            codes = self._validate(
                [
                    {
                        "type": action_type,
                        "params": {"widget": "报警视图_1", "widget_id": 100001},
                    }
                ]
            )
            self.assertEqual(codes, set(), msg=action_type)

    def test_widget_ref_rejects_bad_payload(self) -> None:
        cases = (
            ({"widget": "", "widget_id": 1}, "SEMANTIC_WIDGET_MISSING_NAME"),
            ({"widget": "w", "widget_id": "1"}, "SEMANTIC_WIDGET_INVALID_ID"),
            (
                {"widget": "w", "widget_id": 1, "namespace": 2},
                "SEMANTIC_WIDGET_NAMESPACE_UNSUPPORTED",
            ),
        )
        for params, expected in cases:
            codes = self._validate(
                [{"type": ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE, "params": params}]
            )
            self.assertIn(expected, codes, msg=params)

    def test_decrease_placeholder_validation(self) -> None:
        codes = self._validate(
            [
                {
                    "type": DECREASE_VALUE_ACTION_TYPE,
                    "params": {"placeholder": True, "delta": 1, "flag": 0},
                }
            ]
        )
        self.assertEqual(codes, set())
        codes = self._validate(
            [
                {
                    "type": DECREASE_VALUE_ACTION_TYPE,
                    "params": {
                        "placeholder": True,
                        "delta": 1,
                        "flag": 0,
                        "tag": "v",
                        "tag_id": 1,
                    },
                }
            ]
        )
        self.assertIn("DECREASE_VALUE_AMBIGUOUS_PAYLOAD", codes)

    def test_increase_decrease_invalid_delta_flag(self) -> None:
        for bad in (
            {"tag": "v", "tag_id": 1, "delta": "x", "flag": 0},
            {"tag": "v", "tag_id": 1, "delta": 1.5, "flag": 0},
            {"tag": "v", "tag_id": 1, "delta": 1, "flag": "y"},
            {"tag": "v", "tag_id": 1, "delta": True, "flag": 0},
        ):
            codes = self._validate([{"type": INCREASE_VALUE_ACTION_TYPE, "params": bad}])
            self.assertTrue(
                {"INCREASE_VALUE_INVALID_DELTA", "INCREASE_VALUE_INVALID_FLAG"} & codes,
                msg=bad,
            )

    def test_publish_tag_namespace_and_value(self) -> None:
        # namespace must be 10, not 1
        codes = self._validate(
            [{"type": PUBLISH_TAG_ACTION_TYPE, "params": {"tag": "p", "tag_id": 1, "namespace": 1, "value": 1}}]
        )
        self.assertIn("SEMANTIC_TAG_NAMESPACE_UNSUPPORTED", codes)
        # value must be integer
        codes = self._validate(
            [{"type": PUBLISH_TAG_ACTION_TYPE, "params": {"tag": "p", "tag_id": 1, "namespace": 10, "value": "x"}}]
        )
        self.assertIn("PUBLISH_TAG_INVALID_VALUE", codes)

    def test_data_record_invalid_items(self) -> None:
        cases = (
            {"items": []},
            {"items": [{"kind": "literal", "value": 1}]},
            {"items": [{"kind": "ref", "name": "x", "id": True}]},
            {"items": [{"kind": "ref", "name": "x", "id": 1, "namespace": 2}]},
            {"items": [{"kind": "ref", "name": "x,y", "id": 1}]},
        )
        for params in cases:
            codes = self._validate(
                [{"type": LOAD_DATA_RECORD_ACTION_TYPE, "params": params}]
            )
            self.assertTrue(
                codes
                & {
                    "DATA_RECORD_INVALID_ITEMS",
                    "DATA_RECORD_MISSING_REF",
                    "DATA_RECORD_REF_INVALID_ID",
                    "DATA_RECORD_REF_NAMESPACE_UNSUPPORTED",
                    "DATA_RECORD_REF_INVALID_NAME",
                },
                msg=params,
            )

    def test_logon_payload_errors(self) -> None:
        codes = self._validate(
            [{"type": LOGON_ACTION_TYPE, "params": {"user": "", "user_id": "1"}}]
        )
        self.assertIn("LOGON_MISSING_USER", codes)
        self.assertIn("LOGON_MISSING_PASSWORD", codes)
        self.assertIn("LOGON_INVALID_USER_ID", codes)

    def test_set_language_invalid(self) -> None:
        for bad in ("", " Toggle", "Toggle ", "a,b", "a#1%1"):
            codes = self._validate(
                [{"type": SET_LANGUAGE_ACTION_TYPE, "params": {"language": bad}}]
            )
            self.assertIn("SET_LANGUAGE_INVALID_LANGUAGE", codes, msg=bad)

    def test_set_language_tag_ref_errors(self) -> None:
        # Missing name / bad id / wrong namespace.
        codes = self._validate(
            [{"type": SET_LANGUAGE_ACTION_TYPE, "params": {"tag": "", "tag_id": "26"}}]
        )
        self.assertIn("SEMANTIC_TAG_MISSING_NAME", codes)
        self.assertIn("SEMANTIC_TAG_INVALID_ID", codes)
        codes = self._validate(
            [
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "params": {"tag": "language", "tag_id": 26, "namespace": 2},
                }
            ]
        )
        self.assertIn("SEMANTIC_TAG_NAMESPACE_UNSUPPORTED", codes)
        # Both payload forms at once is ambiguous.
        codes = self._validate(
            [
                {
                    "type": SET_LANGUAGE_ACTION_TYPE,
                    "params": {"language": "Toggle", "tag": "language", "tag_id": 26},
                }
            ]
        )
        self.assertIn("SET_LANGUAGE_AMBIGUOUS_PAYLOAD", codes)

    def test_log_tag_group_errors(self) -> None:
        codes = self._validate(
            [{"type": LOG_TAG_GROUP_ACTION_TYPE, "params": {"group": "", "group_id": "2"}}]
        )
        self.assertIn("LOG_TAG_GROUP_MISSING_GROUP", codes)
        self.assertIn("LOG_TAG_GROUP_INVALID_ID", codes)
        codes = self._validate(
            [
                {
                    "type": LOG_TAG_GROUP_ACTION_TYPE,
                    "params": {"group": "变量组_2", "group_id": 2, "namespace": 1},
                }
            ]
        )
        self.assertIn("LOG_TAG_GROUP_NAMESPACE_UNSUPPORTED", codes)

    def test_no_param_actions_accept_empty_payload(self) -> None:
        for action_type in (LOGOFF_ACTION_TYPE, OPEN_CONTROL_PANEL_ACTION_TYPE):
            codes = self._validate([{"type": action_type, "params": {}}])
            self.assertNotIn("SEMANTIC_ACTION_MISSING_PAYLOAD", codes, msg=action_type)

    def test_slot_mismatch(self) -> None:
        codes = self._validate(
            [
                {
                    "type": INCREASE_VALUE_ACTION_TYPE,
                    "slot": "DecreaseValue",
                    "params": {"tag": "v", "tag_id": 1, "delta": 1, "flag": 0},
                }
            ]
        )
        self.assertIn("SEMANTIC_ACTION_SLOT_MISMATCH", codes)


class TestPhase29CompareSpecs(unittest.TestCase):
    """P29-b: round-trip equivalence catches new-action payload drift."""

    @staticmethod
    def _spec() -> dict:
        return {
            "dsl_version": "1.0",
            "screens": [
                {
                    "screen_name": "画面_1",
                    "widgets": [],
                    "screen_events": [
                        {
                            "trigger": "click",
                            "actions": [
                                {
                                    "type": PUBLISH_TAG_ACTION_TYPE,
                                    "slot": "PublishTag",
                                    "args": "(Publisher_0#1%10,1)",
                                    "signal": "clicked()",
                                    "params": {
                                        "tag": "Publisher_0",
                                        "tag_id": 1,
                                        "namespace": 10,
                                        "value": "1",
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
            "templates": [],
            "popups": [],
        }

    def test_identical_is_equivalent(self) -> None:
        report = compare_specs(self._spec(), copy.deepcopy(self._spec()))
        self.assertTrue(report["equivalent"], report["differences"])

    def test_params_drift_reported(self) -> None:
        new = copy.deepcopy(self._spec())
        new["screens"][0]["screen_events"][0]["actions"][0]["params"]["value"] = "2"
        report = compare_specs(self._spec(), new)
        self.assertFalse(report["equivalent"])


@unittest.skipUnless(
    INTEGRATION_READY, "needs Windows, vendor sqlite3.dll, and the vendor projects"
)
class TestVendorRemainingVariableActions(unittest.TestCase):
    """Real vendor rows for the P29-b slots classify semantic and rebuild verbatim."""

    VENDOR_ROOT = Path("D:/Application/InoTouchPad")
    _CACHE: list = []

    def _vendor_rows(self):
        if not self._CACHE:
            from itpeasy.hmiproj.codec import NativeSqliteCodec

            codec = NativeSqliteCodec()
            for sub in ("examples", "template"):
                base = self.VENDOR_ROOT / sub
                if not base.exists():
                    continue
                for p in base.rglob("*.hmiproj"):
                    try:
                        rows = codec.query(
                            p,
                            'SELECT Id,TableId,Sender,Signal,Slot,Args FROM "function" '
                            'ORDER BY Id',
                        )
                        scripts = {
                            r[0] for r in codec.query(p, 'SELECT Name FROM "ScriptList"')
                        }
                    except Exception:
                        continue
                    for r in rows:
                        self._CACHE.append(
                            (
                                p.parent.name,
                                {
                                    "id": r[0],
                                    "table_id": r[1],
                                    "sender": r[2],
                                    "signal": r[3],
                                    "slot": r[4],
                                    "args": r[5],
                                },
                                scripts,
                            )
                        )
        return self._CACHE

    def _check(self, slot: str, expected_type: str) -> None:
        checked = 0
        for _project, row, scripts in self._vendor_rows():
            if row["slot"] != slot:
                continue
            mapped = map_function_row(
                row, names_by_id={}, exported_ids=None, script_names=scripts
            )
            assert mapped.action is not None
            if mapped.action.type != expected_type:
                continue
            checked += 1
            event = {
                "trigger": mapped.trigger,
                "signal": mapped.signal,
                "actions": [
                    {
                        "type": mapped.action.type,
                        "slot": mapped.action.slot,
                        "args": mapped.action.args,
                        "signal": mapped.action.signal,
                        "params": mapped.action.params,
                    }
                ],
            }
            warnings: list[str] = []
            rows = build_event_rows(event, {}, {}, warnings, screen_name="s")
            # Byte-for-byte: the rebuilt row equals the source function row.
            self.assertEqual(
                rows, [(slot, row["args"], row["signal"])], msg=(slot, row["args"])
            )
        self.assertGreater(checked, 0, msg=slot)

    def test_publish_tag(self) -> None:
        self._check("PublishTag", PUBLISH_TAG_ACTION_TYPE)

    def test_logon(self) -> None:
        self._check("Logon", LOGON_ACTION_TYPE)

    def test_increase_value(self) -> None:
        self._check("IncreaseValue", INCREASE_VALUE_ACTION_TYPE)

    def test_decrease_value(self) -> None:
        self._check("DecreaseValue", DECREASE_VALUE_ACTION_TYPE)

    def test_set_bit_and_reset_bit(self) -> None:
        self._check("SetBit", SET_BIT_ACTION_TYPE)
        self._check("ResetBit", RESET_BIT_ACTION_TYPE)

    def test_invert_bit_in_tag(self) -> None:
        self._check("InvertBitInTag", INVERT_BIT_IN_TAG_ACTION_TYPE)

    def test_set_language(self) -> None:
        self._check("SetLanguage", SET_LANGUAGE_ACTION_TYPE)

    def test_log_tag_group(self) -> None:
        self._check("LogTagGroup", LOG_TAG_GROUP_ACTION_TYPE)

    def test_logoff(self) -> None:
        # Both raw forms (``()`` and SQL NULL) must rebuild byte-for-byte.
        self._check("Logoff", LOGOFF_ACTION_TYPE)

    def test_open_control_panel(self) -> None:
        self._check("OpenControlPanel", OPEN_CONTROL_PANEL_ACTION_TYPE)

    def test_get_user_name(self) -> None:
        self._check("GetUserName", GET_USER_NAME_ACTION_TYPE)

    def test_get_password(self) -> None:
        self._check("GetPassword", GET_PASSWORD_ACTION_TYPE)

    def test_invert_bit(self) -> None:
        self._check("InvertBit", INVERT_BIT_ACTION_TYPE)

    def test_activate_screen_by_number(self) -> None:
        self._check("ActivateScreenByNumber", ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE)

    def test_load_data_record(self) -> None:
        self._check("LoadDataRecord", LOAD_DATA_RECORD_ACTION_TYPE)

    def test_get_data_record_from_plc(self) -> None:
        self._check("GetDataRecordFromPLC", GET_DATA_RECORD_FROM_PLC_ACTION_TYPE)

    def test_save_data_record(self) -> None:
        self._check("SaveDataRecord", SAVE_DATA_RECORD_ACTION_TYPE)

    def test_set_data_record_to_plc(self) -> None:
        self._check("SetDataRecordToPLC", SET_DATA_RECORD_TO_PLC_ACTION_TYPE)

    def test_delete_data_record(self) -> None:
        self._check("DeleteDataRecord", DELETE_DATA_RECORD_ACTION_TYPE)

    def test_get_data_record_name(self) -> None:
        self._check("GetDataRecordName", GET_DATA_RECORD_NAME_ACTION_TYPE)

    def test_get_data_record_tags_from_plc(self) -> None:
        self._check(
            "GetDataRecordTagsFromPLC", GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE
        )

    def test_set_data_record_tags_to_plc(self) -> None:
        self._check(
            "SetDataRecordTagsToPLC", SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE
        )

    def test_set_recipe_tags(self) -> None:
        self._check("SetRecipeTags", SET_RECIPE_TAGS_ACTION_TYPE)

    def test_alarm_view_widget_refs(self) -> None:
        slots = {
            "AlarmViewAcknowledgeAlarm": ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
            "AlarmViewShowOperatorNotes": ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
        }
        seen = {slot: 0 for slot in slots}
        for _project, row, scripts in self._vendor_rows():
            expected = slots.get(row["slot"])
            if expected is None:
                continue
            mapped = map_function_row(
                row, names_by_id={}, exported_ids=None, script_names=scripts
            )
            assert mapped.action is not None, row["slot"]
            self.assertEqual(mapped.action.type, expected, msg=row["slot"])
            self.assertEqual(mapped.action.slot, row["slot"], msg=row["slot"])
            self.assertEqual(mapped.action.args, row["args"], msg=row["slot"])
            self.assertEqual(mapped.action.params["widget_id"], 100001, msg=row["slot"])
            seen[row["slot"]] += 1
        for slot, count in seen.items():
            self.assertGreater(count, 0, msg=slot)

    def test_print_bit_map_placeholders_stay_native(self) -> None:
        slots = {"PrintBitMap": NATIVE_ACTION_TYPE}
        seen = {slot: 0 for slot in slots}
        for _project, row, scripts in self._vendor_rows():
            expected = slots.get(row["slot"])
            if expected is None:
                continue
            mapped = map_function_row(
                row, names_by_id={}, exported_ids=None, script_names=scripts
            )
            assert mapped.action is not None, row["slot"]
            self.assertEqual(mapped.action.type, expected, msg=row["slot"])
            self.assertEqual(mapped.action.args, row["args"], msg=row["slot"])
            seen[row["slot"]] += 1
        for slot, count in seen.items():
            self.assertGreater(count, 0, msg=slot)

    def test_decrease_value_placeholder_in_vendor_rows(self) -> None:
        seen = 0
        for _project, row, scripts in self._vendor_rows():
            if row["slot"] != "DecreaseValue" or row["args"] != "(<No value>,1,0)":
                continue
            mapped = map_function_row(
                row, names_by_id={}, exported_ids=None, script_names=scripts
            )
            assert mapped.action is not None
            self.assertEqual(mapped.action.type, DECREASE_VALUE_ACTION_TYPE)
            self.assertEqual(
                mapped.action.params,
                {"placeholder": True, "delta": 1, "flag": 0},
            )
            seen += 1
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()