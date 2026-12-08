"""Table-driven contracts for the P30-2 semantic action codecs."""

from __future__ import annotations

import math
import unittest

from itpeasy.dsl.actions import (
    ACTION_CODECS,
    CODEC_ACTION_TYPES,
    ActionParamsError,
    get_action_codec,
    get_action_codec_by_slot,
)
from itpeasy.dsl.compiler import _assemble_semantic_action
from itpeasy.dsl.models import (
    SEMANTIC_ACTION_SLOTS,
    SEMANTIC_ACTION_TYPES,
    ActionSpec,
)
from itpeasy.hmiproj.export import _variable_action
from itpeasy.hmiproj.rebuild import _INVALID_SEMANTIC_ARGS, _build_semantic_args


class TestActionCodecRegistry(unittest.TestCase):
    def test_codecs_are_folded_into_model_maps(self) -> None:
        self.assertLessEqual(CODEC_ACTION_TYPES, SEMANTIC_ACTION_TYPES)
        for codec in ACTION_CODECS:
            self.assertEqual(SEMANTIC_ACTION_SLOTS[codec.action_type], codec.slot)
            self.assertIs(get_action_codec(codec.action_type), codec)
            if codec.slot is not None:
                self.assertIs(get_action_codec_by_slot(codec.slot), codec)

    def test_registry_has_no_duplicate_types_or_slots(self) -> None:
        self.assertEqual(len({c.action_type for c in ACTION_CODECS}), len(ACTION_CODECS))
        slots = [c.slot for c in ACTION_CODECS if c.slot is not None]
        self.assertEqual(len(set(slots)), len(slots))


class TestTagRefCodec(unittest.TestCase):
    def test_parse_render_roundtrip(self) -> None:
        cases = [
            ("set_value", "(D 5#72%1,007)", "(D 5#72%1,007)"),
            ("set_value", "(T#-3%1,72.30)", "(T#-3%1,72.30)"),
            ("get_user_name", "(变量_5#2%1)", "(变量_5#2%1)"),
            ("get_password", "(变量_6#3%1)", "(变量_6#3%1)"),
            ("invert_bit", "(BitIndicator#2%1)", "(BitIndicator#2%1)"),
        ]
        for action_type, raw, expected in cases:
            codec = get_action_codec(action_type)
            assert codec is not None
            params = codec.parse_args(raw)
            self.assertIsNotNone(params, msg=raw)
            self.assertEqual(codec.render_args(params), expected)

    def test_other_namespaces_and_shapes_stay_raw(self) -> None:
        for raw in (
            "(recipe#1%3)",
            "(widget#100001%6)",
            "(group#4%7)",
            "(value%10)",
            "(Bogus#1%1,1,0)",
            "( padded#1%1)",
            "(T#1%1) trailing",
        ):
            self.assertIsNone(get_action_codec_by_slot("GetPassword").parse_args(raw), msg=raw)

    def test_render_rejects_invalid_params(self) -> None:
        codec = get_action_codec("invert_bit")
        assert codec is not None
        for params in (
            {},
            {"tag": "", "tag_id": 1},
            {"tag": "T", "tag_id": True},
            {"tag": "T", "tag_id": 1, "namespace": 10},
        ):
            with self.assertRaises(ActionParamsError, msg=repr(params)):
                codec.render_args(params)

        set_value = get_action_codec("set_value")
        assert set_value is not None
        for value in (True, math.nan, "abc", None):
            with self.assertRaises(ActionParamsError, msg=repr(value)):
                set_value.render_args({"tag": "T", "tag_id": 1, "value": value})


class TestActionParamValidation(unittest.TestCase):
    def test_valid_params_produce_no_issues(self) -> None:
        codec = get_action_codec("set_value")
        assert codec is not None
        self.assertEqual(
            codec.validate_params({"tag": "T", "tag_id": 1, "value": "1.5"}, "L"),
            [],
        )

    def test_tag_and_namespace_errors_match_existing_codes(self) -> None:
        codec = get_action_codec("invert_bit")
        assert codec is not None
        codes = {
            issue.code
            for issue in codec.validate_params(
                {"tag": "", "tag_id": True, "namespace": 10}, "L"
            )
        }
        self.assertEqual(
            codes,
            {
                "SEMANTIC_TAG_MISSING_NAME",
                "SEMANTIC_TAG_INVALID_ID",
                "SEMANTIC_TAG_NAMESPACE_UNSUPPORTED",
            },
        )

    def test_set_value_value_error(self) -> None:
        codec = get_action_codec("set_value")
        assert codec is not None
        issues = codec.validate_params({"tag": "T", "tag_id": 1, "value": "x"}, "L")
        self.assertEqual([i.code for i in issues], ["SET_VALUE_INVALID_VALUE"])


class TestCallSitesUseCodecs(unittest.TestCase):
    def test_export_dispatches_before_legacy_branches(self) -> None:
        for slot, raw, action_type in (
            ("SetValue", "(D 5#72%1,007)", "set_value"),
            ("GetUserName", "(变量_5#2%1)", "get_user_name"),
            ("GetPassword", "(变量_6#3%1)", "get_password"),
            ("InvertBit", "(BitIndicator#2%1)", "invert_bit"),
        ):
            action = _variable_action(
                {"slot": slot, "args": raw, "signal": "clicked()"}
            )
            self.assertIsNotNone(action, msg=slot)
            assert action is not None
            self.assertEqual(action.type, action_type)
            self.assertEqual(action.slot, slot)
            self.assertEqual(action.args, raw)
            self.assertEqual(action.params["tag"], raw.split("#", 1)[0][1:])

    def test_rebuild_uses_codec_for_authored_params(self) -> None:
        self.assertEqual(
            _build_semantic_args(
                "set_value",
                {"tag": "T", "tag_id": 7, "namespace": 1, "value": "007"},
            ),
            "(T#7%1,007)",
        )
        self.assertEqual(
            _build_semantic_args(
                "get_password", {"tag": "变量_6", "tag_id": 3, "namespace": 1}
            ),
            "(变量_6#3%1)",
        )
        self.assertIs(
            _build_semantic_args("get_password", {"tag": "", "tag_id": 3}),
            _INVALID_SEMANTIC_ARGS,
        )

    def test_compiler_assembles_authored_args_and_warns(self) -> None:
        action = ActionSpec(
            type="get_password",
            params={"tag": "变量_6", "tag_id": 3, "namespace": 1},
            slot=None,
            args=None,
        )
        slot, args, warnings = _assemble_semantic_action(
            action, "get_password", "L"
        )
        self.assertEqual(slot, "GetPassword")
        self.assertEqual(args, "(变量_6#3%1)")
        self.assertEqual(
            [warning.code for warning in warnings],
            ["SEMANTIC_ACTION_SLOT_ASSEMBLED", "SEMANTIC_ACTION_ARGS_ASSEMBLED"],
        )

    def test_raw_args_win_over_codec(self) -> None:
        action = ActionSpec(
            type="set_value",
            params={"tag": "T", "tag_id": 1, "value": "1"},
            slot="SetValue",
            args="(D 5#72%1,007)",
        )
        slot, args, warnings = _assemble_semantic_action(action, "set_value", "L")
        self.assertEqual((slot, args), ("SetValue", "(D 5#72%1,007)"))
        self.assertEqual(warnings, [])


def _seed_params(codec):
    action_type = codec.action_type
    if action_type == "set_value":
        return {"tag": "T", "tag_id": 1, "namespace": 1, "value": 1}
    if action_type in {"get_user_name", "get_password", "invert_bit", "random", "activate_screen_by_number"}:
        return {"tag": "T", "tag_id": 1, "namespace": 1}
    if action_type in {"set_bit", "reset_bit", "set_bit_in_tag", "invert_bit_in_tag"}:
        return {"tag": "T", "tag_id": 1, "namespace": 1, "bit": 1}
    if action_type in {"increase_value", "decrease_value"}:
        return {"tag": "T", "tag_id": 1, "namespace": 1, "delta": 1, "flag": 0}
    if action_type == "publish_tag":
        return {"tag": "T", "tag_id": 1, "namespace": 10, "value": 1}
    if action_type == "logon":
        return {"user": "u", "user_id": 1, "password": "p", "password_id": 1}
    if action_type == "set_language":
        return {"language": "en"}
    if action_type == "log_tag_group":
        return {"group": "g", "group_id": 1, "namespace": 7}
    if action_type in {"logoff", "open_control_panel"}:
        return {}
    if action_type in {"alarm_view_acknowledge_alarm", "alarm_view_show_operator_notes"}:
        return {"widget": "w", "widget_id": 1}
    if action_type == "save_data_record":
        items = [{"kind": "ref", "name": "x", "id": index} for index in (1, 2, 3)]
        items += [{"kind": "literal", "value": 1}, {"kind": "literal", "value": 2}]
        return {"items": items}
    if action_type == "set_data_record_to_plc":
        items = [{"kind": "ref", "name": "x", "id": index} for index in (1, 2, 3)]
        items += [{"kind": "literal", "value": 1}]
        return {"items": items}
    if action_type in {
        "load_data_record", "get_data_record_from_plc", "delete_data_record",
        "get_data_record_name", "get_data_record_tags_from_plc",
        "set_data_record_tags_to_plc", "set_recipe_tags",
    }:
        return {"items": [{"kind": "ref", "name": "x", "id": 1}]}
    return {"tag": "T", "tag_id": 1, "namespace": 1}


class TestActionCodecRoundtrip(unittest.TestCase):
    def test_every_registered_action_raw_params_raw(self) -> None:
        for codec in ACTION_CODECS:
            if codec.action_type == "run_script":
                self.assertIsNone(codec.parse_args(None))
                self.assertIsNone(codec.render_args({}))
                continue
            seed = _seed_params(codec)
            raw = codec.render_args(seed)
            if raw is None:
                self.assertIsNotNone(codec.parse_args(None))
                continue
            params = codec.parse_args(raw)
            self.assertIsNotNone(params, msg=(codec.action_type, raw))
            self.assertEqual(codec.render_args(params), raw, msg=codec.action_type)

    def test_every_registered_action_raw_args_win_over_params(self) -> None:
        for codec in ACTION_CODECS:
            if codec.action_type == "run_script":
                continue
            seed = _seed_params(codec)
            raw = codec.render_args(seed)
            action = ActionSpec(
                type=codec.action_type,
                params=seed,
                slot=codec.slot,
                args=raw,
            )
            slot, args, warnings = _assemble_semantic_action(
                action, codec.action_type, "L"
            )
            self.assertEqual(args, raw, msg=codec.action_type)


if __name__ == "__main__":
    unittest.main()