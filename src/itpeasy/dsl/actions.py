"""Evidence-backed codecs for semantic event actions (P31-A).

Each codec is the single place that knows how one semantic action maps to the
vendor ``function`` row: its DSL type, native ``Slot`` text, structured
``params`` shape, and the raw ``Args`` grammar.  Export, rebuild, compiler and
validator all consult this registry instead of carrying their own per-action
branches.

The module deliberately imports nothing from ``dsl.models`` so the model
constants can import the registry without a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any

# Action types are literals here; ``dsl.models`` imports these names and folds
# the registry into ``SEMANTIC_ACTION_TYPES``/``SEMANTIC_ACTION_SLOTS``.
RUN_SCRIPT = "run_script"
SET_VALUE = "set_value"
GET_USER_NAME = "get_user_name"
GET_PASSWORD = "get_password"
INVERT_BIT = "invert_bit"
SET_BIT_IN_TAG = "set_bit_in_tag"
RANDOM = "random"
INCREASE_VALUE = "increase_value"
DECREASE_VALUE = "decrease_value"
SET_BIT = "set_bit"
RESET_BIT = "reset_bit"
INVERT_BIT_IN_TAG = "invert_bit_in_tag"
PUBLISH_TAG = "publish_tag"
LOGON = "logon"
SET_LANGUAGE = "set_language"
LOG_TAG_GROUP = "log_tag_group"
LOGOFF = "logoff"
OPEN_CONTROL_PANEL = "open_control_panel"
ACTIVATE_SCREEN_BY_NUMBER = "activate_screen_by_number"
ALARM_VIEW_ACKNOWLEDGE_ALARM = "alarm_view_acknowledge_alarm"
ALARM_VIEW_SHOW_OPERATOR_NOTES = "alarm_view_show_operator_notes"
LOAD_DATA_RECORD = "load_data_record"
GET_DATA_RECORD_FROM_PLC = "get_data_record_from_plc"
SAVE_DATA_RECORD = "save_data_record"
SET_DATA_RECORD_TO_PLC = "set_data_record_to_plc"
DELETE_DATA_RECORD = "delete_data_record"
GET_DATA_RECORD_NAME = "get_data_record_name"
GET_DATA_RECORD_TAGS_FROM_PLC = "get_data_record_tags_from_plc"
SET_DATA_RECORD_TAGS_TO_PLC = "set_data_record_tags_to_plc"
SET_RECIPE_TAGS = "set_recipe_tags"

_TAG_REF_ONLY = re.compile(r"^\(([^#%,()]+)#(-?\d+)%1\)$")
#: ``SetValue``: the literal stays text so ``72.3``/``007`` rebuild verbatim.
_TAG_REF_VALUE = re.compile(r"^\(([^#%,()]+)#(-?\d+)%1,(-?\d+(?:\.\d+)?)\)$")
#: ``SetBitInTag``/``InvertBitInTag``: an integer bit index.
_TAG_REF_BIT = re.compile(r"^\(([^#%,()]+)#(-?\d+)%1,(-?\d+)\)$")
_TAG_REF_DELTA_FLAG = re.compile(r"^\(([^#%,()]+)#(-?\d+)%1,(-?\d+),(-?\d+)\)$")
_PLACEHOLDER_DELTA_FLAG = re.compile(r"^\(<No value>,(-?\d+),(-?\d+)\)$")
_PUBLISH_REF_VALUE = re.compile(r"^\(([^#%,()]+)#(-?\d+)%10,(-?\d+)\)$")
_TWO_TAG_REFS = re.compile(r"^\(([^#%,()]+)#(-?\d+)%1,([^#%,()]+)#(-?\d+)%1\)$")
_TAG_LIST_REF = re.compile(r"^\(([^#%,()]+)#(-?\d+)%7\)$")
_WIDGET_REF = re.compile(r"^\(([^#%,()]+)#(-?\d+)%6\)$")
_BARE_LITERAL = re.compile(r"^\(([^#%,()]+)\)$")
_DATA_RECORD_REF = re.compile(r"^([^#%,()]+)#(-?\d+)%([13])$")
_DATA_RECORD_LITERAL = re.compile(r"^-?\d+$")
_NUMERIC_TEXT = re.compile(r"-?\d+(?:\.\d+)?")
_INTEGER_TEXT = re.compile(r"-?\d+")
_NAME = re.compile(r"[^#%,()]+")


@dataclass(frozen=True, slots=True)
class ActionParamIssue:
    """One structured-params validation failure."""

    code: str
    message: str


class ActionParamsError(ValueError):
    """Raised when ``params`` cannot be rendered into a native ``Args`` text."""


# ---------------------------------------------------------------------------
# Shared parsing/rendering helpers (also used by the compatibility wrappers
# below, which existing tests import from ``hmiproj.export``).
# ---------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class TagRefArgs:
    """Parsed ``(name#Tags.Id%1[,<literal>])`` event argument expression."""

    name: str
    tag_id: int
    literal: str | None = None


@dataclass(slots=True, frozen=True)
class WidgetRefArgs:
    """Parsed ``(name#Screen.Id%6)`` widget-object reference."""

    name: str
    widget_id: int


@dataclass(slots=True, frozen=True)
class PlaceholderDeltaFlagArgs:
    """Parsed ``DecreaseValue`` ``(<No value>,<delta>,<flag>)`` row."""

    delta: int
    flag: int


@dataclass(slots=True, frozen=True)
class TagDeltaFlagArgs:
    """Parsed ``(name#Tags.Id%1,<delta>,<flag>)`` (``IncreaseValue`` family)."""

    name: str
    tag_id: int
    delta: str
    flag: str


@dataclass(slots=True, frozen=True)
class LogonArgs:
    """Parsed ``(user#Tags.Id%1,password#Tags.Id%1)`` (``Logon``)."""

    user: str
    user_id: int
    password: str
    password_id: int


def _clean_name(name: str) -> str | None:
    if not name or name != name.strip() or _NAME.fullmatch(name) is None:
        return None
    return name


def _tag_ref_from_match(
    match: re.Match[str] | None, *, has_literal: bool
) -> TagRefArgs | None:
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if name is None:
        return None
    return TagRefArgs(
        name=name,
        tag_id=int(match.group(2)),
        literal=match.group(3) if has_literal else None,
    )


def parse_tag_ref_args(args: str | None) -> TagRefArgs | None:
    """Parse the evidence-backed single ``%1`` reference, or return ``None``."""

    if not isinstance(args, str):
        return None
    return _tag_ref_from_match(_TAG_REF_ONLY.match(args), has_literal=False)


def parse_tag_literal_args(args: str | None) -> TagRefArgs | None:
    """Parse ``(name#Tags.Id%1,<number>)``, or return ``None``."""

    if not isinstance(args, str):
        return None
    return _tag_ref_from_match(_TAG_REF_VALUE.match(args), has_literal=True)


def parse_tag_delta_flag_args(args: str | None) -> TagDeltaFlagArgs | None:
    """Parse ``(name#Tags.Id%1,<delta>,<flag>)``, or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _TAG_REF_DELTA_FLAG.match(args)
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if name is None:
        return None
    return TagDeltaFlagArgs(
        name=name,
        tag_id=int(match.group(2)),
        delta=match.group(3),
        flag=match.group(4),
    )


def parse_placeholder_delta_flag_args(
    args: str | None,
) -> PlaceholderDeltaFlagArgs | None:
    """Parse the single observed ``(<No value>,<delta>,<flag>)`` shape."""

    if not isinstance(args, str):
        return None
    match = _PLACEHOLDER_DELTA_FLAG.match(args)
    if match is None:
        return None
    return PlaceholderDeltaFlagArgs(
        delta=int(match.group(1)),
        flag=int(match.group(2)),
    )


def parse_publish_ref_args(args: str | None) -> TagRefArgs | None:
    """Parse ``(name#PublishList.Id%10,<value>)``, or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _PUBLISH_REF_VALUE.match(args)
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if name is None:
        return None
    return TagRefArgs(name=name, tag_id=int(match.group(2)), literal=match.group(3))


def parse_logon_args(args: str | None) -> LogonArgs | None:
    """Parse ``(user#Tags.Id%1,password#Tags.Id%1)``, or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _TWO_TAG_REFS.match(args)
    if match is None:
        return None
    user = _clean_name(match.group(1))
    password = _clean_name(match.group(3))
    if user is None or password is None:
        return None
    return LogonArgs(
        user=user,
        user_id=int(match.group(2)),
        password=password,
        password_id=int(match.group(4)),
    )


def parse_bare_literal_args(args: str | None) -> str | None:
    """Parse ``(<language>)`` (a single bare literal), or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _BARE_LITERAL.match(args)
    if match is None:
        return None
    return _clean_name(match.group(1))


def parse_tag_list_ref_args(args: str | None) -> TagRefArgs | None:
    """Parse ``(name#TagList.Id%7)`` (``LogTagGroup``), or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _TAG_LIST_REF.match(args)
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if name is None:
        return None
    return TagRefArgs(name=name, tag_id=int(match.group(2)), literal=None)


def parse_widget_ref_args(args: str | None) -> WidgetRefArgs | None:
    """Parse the evidence-backed ``%6`` widget reference, or return ``None``."""

    if not isinstance(args, str):
        return None
    match = _WIDGET_REF.match(args)
    if match is None:
        return None
    name = _clean_name(match.group(1))
    if name is None:
        return None
    return WidgetRefArgs(name=name, widget_id=int(match.group(2)))


def is_empty_args(args: str | None) -> bool:
    """True for the vendor parameterless forms: SQL NULL or ``()``."""

    return args is None or args == "()"


def parse_data_record_args(args: str | None) -> list[dict[str, Any]] | None:
    """Parse an ordered ref/literal data-record/recipe Args list.

    The list order is the vendor argument order and is kept.  The caller that
    knows the slot pins its expected arity; this generic grammar does not guess
    which field is the recipe id or which literal is a count.
    """

    if not isinstance(args, str) or len(args) < 2 or args[0] != "(" or args[-1] != ")":
        return None
    body = args[1:-1]
    tokens = body.split(",")
    if not body or any(not token for token in tokens):
        return None
    items: list[dict[str, Any]] = []
    has_ref = False
    for token in tokens:
        ref = _DATA_RECORD_REF.match(token)
        if ref is not None:
            items.append(
                {
                    "kind": "ref",
                    "name": ref.group(1),
                    "id": int(ref.group(2)),
                    "namespace": int(ref.group(3)),
                }
            )
            has_ref = True
        elif _DATA_RECORD_LITERAL.match(token):
            items.append({"kind": "literal", "value": token})
        else:
            return None
    return items if has_ref else None


def _item_shape(items: list[dict[str, Any]]) -> tuple[int, int]:
    references = sum(1 for item in items if item.get("kind") == "ref")
    return references, len(items) - references


def _tag_ref(params: dict[str, Any], namespace: int) -> tuple[str, int]:
    tag = params.get("tag")
    tag_id = params.get("tag_id")
    if not isinstance(tag, str) or not tag.strip() or _NAME.fullmatch(tag) is None:
        raise ActionParamsError("need a non-empty tag without '#%,()'")
    if isinstance(tag_id, bool) or not isinstance(tag_id, int):
        raise ActionParamsError("need an integer tag_id")
    raw_namespace = params.get("namespace", namespace)
    if raw_namespace != namespace:
        raise ActionParamsError(f"only the %{namespace} namespace is modelled")
    return tag, tag_id


def _value_text(value: Any) -> str:
    if isinstance(value, bool):
        raise ActionParamsError("value must be numeric, not bool")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ActionParamsError("value must be finite")
        return str(value)
    if isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value):
        return value
    raise ActionParamsError("value must be a numeric literal")


def _integer_text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _INTEGER_TEXT.fullmatch(value):
        return value
    return None


def _is_integer_value(value: Any) -> bool:
    return _integer_text(value) is not None


def _validate_tag_params(
    action_type: str,
    params: Any,
    label: str,
    *,
    namespace: int = 1,
    field: str = "tag",
    id_field: str = "tag_id",
) -> list[ActionParamIssue]:
    if not isinstance(params, dict):
        params = {}
    issues: list[ActionParamIssue] = []
    tag = params.get(field)
    tag_id = params.get(id_field)
    raw_namespace = params.get("namespace", namespace)
    if not isinstance(tag, str) or not tag.strip():
        issues.append(
            ActionParamIssue(
                "SEMANTIC_TAG_MISSING_NAME",
                f"Semantic action {action_type!r} on {label!r} requires a "
                f"non-empty 'params.{field}'.",
            )
        )
    if isinstance(tag_id, bool) or not isinstance(tag_id, int):
        issues.append(
            ActionParamIssue(
                "SEMANTIC_TAG_INVALID_ID",
                f"Semantic action {action_type!r} on {label!r} requires an "
                f"integer 'params.{id_field}' (got {tag_id!r}).",
            )
        )
    if raw_namespace != namespace:
        issues.append(
            ActionParamIssue(
                "SEMANTIC_TAG_NAMESPACE_UNSUPPORTED",
                f"Semantic action {action_type!r} on {label!r} models the "
                f"%{namespace} namespace (got {raw_namespace!r}).",
            )
        )
    return issues


# ---------------------------------------------------------------------------
# Codecs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionCodec:
    """Encode/decode one semantic action's ``params`` <-> raw ``Args``."""

    action_type: str
    slot: str | None
    shape: str

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        return None

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str | None:
        raise ActionParamsError(
            f"action {self.action_type!r} has no evidence-backed Args grammar"
        )

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        return []

    def slot_from_params(self, params: Any) -> str | None:
        return self.slot


@dataclass(frozen=True, slots=True)
class TagRefCodec(ActionCodec):
    """``(name#Tags.Id%1)``: a single tag reference."""

    namespace: int = 1

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _TAG_REF_ONLY.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        return {
            "tag": name,
            "tag_id": int(match.group(2)),
            "namespace": self.namespace,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        tag, tag_id = _tag_ref(params, self.namespace)
        return f"({tag}#{int(tag_id)}%{int(self.namespace)})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        return _validate_tag_params(
            self.action_type, params, label, namespace=self.namespace
        )


@dataclass(frozen=True, slots=True)
class TagValueCodec(TagRefCodec):
    """``(name#Tags.Id%1,<number>)``: a tag reference with a numeric literal."""

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _TAG_REF_VALUE.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        return {
            "tag": name,
            "tag_id": int(match.group(2)),
            "namespace": self.namespace,
            "value": match.group(3),
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        tag, tag_id = _tag_ref(params, self.namespace)
        return (
            f"({tag}#{int(tag_id)}%{int(self.namespace)},"
            f"{_value_text(params.get('value'))})"
        )

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        issues = TagRefCodec.validate_params(self, params, label)
        value = params.get("value") if isinstance(params, dict) else None
        if isinstance(value, bool):
            numeric = False
        elif isinstance(value, int):
            numeric = True
        elif isinstance(value, float):
            numeric = math.isfinite(value)
        else:
            numeric = (
                isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value) is not None
            )
        if not numeric:
            issues.append(
                ActionParamIssue(
                    "SET_VALUE_INVALID_VALUE",
                    f"set_value action on {label!r} requires a numeric "
                    f"'params.value' (got {value!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class TagBitCodec(TagRefCodec):
    """``(name#Tags.Id%1,<bit>)``: a tag reference plus a bit index."""

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _TAG_REF_BIT.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        bit = int(match.group(3))
        if bit < 0:
            return None
        return {
            "tag": name,
            "tag_id": int(match.group(2)),
            "namespace": self.namespace,
            "bit": bit,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        tag, tag_id = _tag_ref(params, self.namespace)
        bit = params.get("bit")
        if isinstance(bit, bool) or not isinstance(bit, int) or bit < 0:
            raise ActionParamsError("need a non-negative integer bit")
        return f"({tag}#{int(tag_id)}%{int(self.namespace)},{int(bit)})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        issues = TagRefCodec.validate_params(self, params, label)
        bit = params.get("bit") if isinstance(params, dict) else None
        if isinstance(bit, bool) or not isinstance(bit, int) or bit < 0:
            issues.append(
                ActionParamIssue(
                    "SET_BIT_IN_TAG_INVALID_BIT",
                    f"{self.action_type} action on {label!r} requires a "
                    f"non-negative integer 'params.bit' (got {bit!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class TagDeltaFlagCodec(TagRefCodec):
    """``(name#Tags.Id%1,<delta>,<flag>)``; decrease may use a placeholder."""

    placeholder: bool = False

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        if self.placeholder:
            match = _PLACEHOLDER_DELTA_FLAG.match(args)
            if match is not None:
                return {
                    "placeholder": True,
                    "delta": int(match.group(1)),
                    "flag": int(match.group(2)),
                }
        parsed = parse_tag_delta_flag_args(args)
        if parsed is None:
            return None
        return {
            "tag": parsed.name,
            "tag_id": parsed.tag_id,
            "namespace": self.namespace,
            "delta": parsed.delta,
            "flag": parsed.flag,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        if self.placeholder and params.get("placeholder") is True:
            delta = _integer_text(params.get("delta"))
            flag = _integer_text(params.get("flag"))
            if delta is None or flag is None:
                raise ActionParamsError(
                    "placeholder payload needs integer delta and flag"
                )
            return f"(<No value>,{delta},{flag})"
        tag, tag_id = _tag_ref(params, self.namespace)
        delta = _integer_text(params.get("delta"))
        flag = _integer_text(params.get("flag"))
        if delta is None or flag is None:
            raise ActionParamsError("need integer delta and flag")
        return f"({tag}#{int(tag_id)}%{int(self.namespace)},{delta},{flag})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        if self.placeholder and params.get("placeholder") is True:
            issues: list[ActionParamIssue] = []
            if params.get("tag") is not None or params.get("tag_id") is not None:
                issues.append(
                    ActionParamIssue(
                        "DECREASE_VALUE_AMBIGUOUS_PAYLOAD",
                        f"decrease_value action on {label!r} carries both a "
                        "placeholder and a tag reference; use exactly one payload "
                        "form.",
                    )
                )
            if not _is_integer_value(params.get("delta")):
                issues.append(
                    ActionParamIssue(
                        "INCREASE_VALUE_INVALID_DELTA",
                        f"decrease_value placeholder action on {label!r} requires "
                        f"an integer 'params.delta' (got {params.get('delta')!r}).",
                    )
                )
            if not _is_integer_value(params.get("flag")):
                issues.append(
                    ActionParamIssue(
                        "INCREASE_VALUE_INVALID_FLAG",
                        f"decrease_value placeholder action on {label!r} requires "
                        f"an integer 'params.flag' (got {params.get('flag')!r}).",
                    )
                )
            return issues
        issues = TagRefCodec.validate_params(self, params, label)
        if not _is_integer_value(params.get("delta")):
            issues.append(
                ActionParamIssue(
                    "INCREASE_VALUE_INVALID_DELTA",
                    f"{self.action_type} action on {label!r} requires an integer "
                    f"'params.delta' (got {params.get('delta')!r}).",
                )
            )
        if not _is_integer_value(params.get("flag")):
            issues.append(
                ActionParamIssue(
                    "INCREASE_VALUE_INVALID_FLAG",
                    f"{self.action_type} action on {label!r} requires an integer "
                    f"'params.flag' (got {params.get('flag')!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class PublishTagCodec(TagRefCodec):
    """``(name#PublishList.Id%10,<value>)``: ``%10`` stays verbatim."""

    namespace: int = 10

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _PUBLISH_REF_VALUE.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        return {
            "tag": name,
            "tag_id": int(match.group(2)),
            "namespace": self.namespace,
            "value": match.group(3),
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        tag, tag_id = _tag_ref(params, self.namespace)
        value = _integer_text(params.get("value"))
        if value is None:
            raise ActionParamsError("need an integer value")
        return f"({tag}#{int(tag_id)}%{int(self.namespace)},{value})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        issues = TagRefCodec.validate_params(self, params, label)
        value = params.get("value") if isinstance(params, dict) else None
        if not _is_integer_value(value):
            issues.append(
                ActionParamIssue(
                    "PUBLISH_TAG_INVALID_VALUE",
                    f"publish_tag action on {label!r} requires an integer "
                    f"'params.value' (got {value!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class WidgetRefCodec(ActionCodec):
    """``(name#Screen.Id%6)``: a widget-object reference."""

    namespace: int = 6

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _WIDGET_REF.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        return {"widget": name, "widget_id": int(match.group(2))}

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        widget = params.get("widget")
        widget_id = params.get("widget_id")
        if (
            not isinstance(widget, str)
            or not widget.strip()
            or _NAME.fullmatch(widget) is None
            or isinstance(widget_id, bool)
            or not isinstance(widget_id, int)
        ):
            raise ActionParamsError("need a non-empty widget and an integer widget_id")
        raw_namespace = params.get("namespace", self.namespace)
        if raw_namespace != self.namespace:
            raise ActionParamsError(
                f"only the %{self.namespace} namespace is modelled"
            )
        mapped_id = (widget_id_map or {}).get(widget_id, widget_id)
        return f"({widget}#{int(mapped_id)}%{int(self.namespace)})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        issues: list[ActionParamIssue] = []
        widget = params.get("widget")
        widget_id = params.get("widget_id")
        raw_namespace = params.get("namespace", self.namespace)
        if not isinstance(widget, str) or not widget.strip():
            issues.append(
                ActionParamIssue(
                    "SEMANTIC_WIDGET_MISSING_NAME",
                    f"Semantic action {self.action_type!r} on {label!r} requires a "
                    "non-empty 'params.widget'.",
                )
            )
        if isinstance(widget_id, bool) or not isinstance(widget_id, int):
            issues.append(
                ActionParamIssue(
                    "SEMANTIC_WIDGET_INVALID_ID",
                    f"Semantic action {self.action_type!r} on {label!r} requires an "
                    f"integer 'params.widget_id' (got {widget_id!r}).",
                )
            )
        if raw_namespace != self.namespace:
            issues.append(
                ActionParamIssue(
                    "SEMANTIC_WIDGET_NAMESPACE_UNSUPPORTED",
                    f"Semantic action {self.action_type!r} on {label!r} models the "
                    f"%{self.namespace} namespace (got {raw_namespace!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class TagGroupRefCodec(ActionCodec):
    """``(name#TagList.Id%7)``: a log tag-group reference."""

    namespace: int = 7

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not isinstance(args, str):
            return None
        match = _TAG_LIST_REF.match(args)
        if match is None:
            return None
        name = _clean_name(match.group(1))
        if name is None:
            return None
        return {
            "group": name,
            "group_id": int(match.group(2)),
            "namespace": self.namespace,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        group = params.get("group")
        group_id = params.get("group_id")
        raw_namespace = params.get("namespace", self.namespace)
        if (
            not isinstance(group, str)
            or not group.strip()
            or _NAME.fullmatch(group) is None
            or isinstance(group_id, bool)
            or not isinstance(group_id, int)
            or raw_namespace != self.namespace
        ):
            raise ActionParamsError(
                f"need a non-empty group, integer group_id and %{self.namespace} "
                "namespace"
            )
        return f"({group}#{int(group_id)}%{int(self.namespace)})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        issues: list[ActionParamIssue] = []
        group = params.get("group")
        group_id = params.get("group_id")
        raw_namespace = params.get("namespace", self.namespace)
        if not isinstance(group, str) or not group.strip():
            issues.append(
                ActionParamIssue(
                    "LOG_TAG_GROUP_MISSING_GROUP",
                    f"log_tag_group action on {label!r} requires a non-empty "
                    "'params.group'.",
                )
            )
        if isinstance(group_id, bool) or not isinstance(group_id, int):
            issues.append(
                ActionParamIssue(
                    "LOG_TAG_GROUP_INVALID_ID",
                    f"log_tag_group action on {label!r} requires an integer "
                    f"'params.group_id' (got {group_id!r}).",
                )
            )
        if raw_namespace != self.namespace:
            issues.append(
                ActionParamIssue(
                    "LOG_TAG_GROUP_NAMESPACE_UNSUPPORTED",
                    f"log_tag_group action on {label!r} models the %7 namespace "
                    f"(got {raw_namespace!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class LogonCodec(ActionCodec):
    """``(user#Tags.Id%1,password#Tags.Id%1)``: the two-reference logon."""

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        parsed = parse_logon_args(args)
        if parsed is None:
            return None
        return {
            "user": parsed.user,
            "user_id": parsed.user_id,
            "password": parsed.password,
            "password_id": parsed.password_id,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        user = params.get("user")
        password = params.get("password")
        user_id = params.get("user_id")
        password_id = params.get("password_id")
        if (
            not isinstance(user, str)
            or not user.strip()
            or _NAME.fullmatch(user) is None
            or not isinstance(password, str)
            or not password.strip()
            or _NAME.fullmatch(password) is None
            or isinstance(user_id, bool)
            or not isinstance(user_id, int)
            or isinstance(password_id, bool)
            or not isinstance(password_id, int)
        ):
            raise ActionParamsError(
                "need non-empty user/password and integer user_id/password_id"
            )
        return f"({user}#{int(user_id)}%1,{password}#{int(password_id)}%1)"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        issues: list[ActionParamIssue] = []
        user = params.get("user")
        password = params.get("password")
        user_id = params.get("user_id")
        password_id = params.get("password_id")
        if not isinstance(user, str) or not user.strip():
            issues.append(
                ActionParamIssue(
                    "LOGON_MISSING_USER",
                    f"logon action on {label!r} requires a non-empty 'params.user'.",
                )
            )
        if not isinstance(password, str) or not password.strip():
            issues.append(
                ActionParamIssue(
                    "LOGON_MISSING_PASSWORD",
                    f"logon action on {label!r} requires a non-empty "
                    "'params.password'.",
                )
            )
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            issues.append(
                ActionParamIssue(
                    "LOGON_INVALID_USER_ID",
                    f"logon action on {label!r} requires an integer "
                    f"'params.user_id' (got {user_id!r}).",
                )
            )
        if isinstance(password_id, bool) or not isinstance(password_id, int):
            issues.append(
                ActionParamIssue(
                    "LOGON_INVALID_PASSWORD_ID",
                    f"logon action on {label!r} requires an integer "
                    f"'params.password_id' (got {password_id!r}).",
                )
            )
        return issues


@dataclass(frozen=True, slots=True)
class SetLanguageCodec(ActionCodec):
    """``(<language>)`` or ``(language#Tags.Id%1)``."""

    namespace: int = 1

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        language = parse_bare_literal_args(args)
        if language is not None:
            return {"language": language}
        parsed = parse_tag_ref_args(args)
        if parsed is None:
            return None
        return {
            "tag": parsed.name,
            "tag_id": parsed.tag_id,
            "namespace": self.namespace,
        }

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        if params.get("tag") is not None or params.get("tag_id") is not None:
            tag, tag_id = _tag_ref(params, self.namespace)
            return f"({tag}#{int(tag_id)}%{int(self.namespace)})"
        language = params.get("language")
        if (
            not isinstance(language, str)
            or not language
            or language != language.strip()
            or _NAME.fullmatch(language) is None
        ):
            raise ActionParamsError("need a single bare language token")
        return f"({language})"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        language = params.get("language")
        tag = params.get("tag")
        tag_id = params.get("tag_id")
        tag_form = tag is not None or tag_id is not None
        if tag_form:
            issues: list[ActionParamIssue] = []
            if language is not None:
                issues.append(
                    ActionParamIssue(
                        "SET_LANGUAGE_AMBIGUOUS_PAYLOAD",
                        f"set_language action on {label!r} carries both "
                        "'params.language' and a tag reference; use exactly one "
                        "payload form.",
                    )
                )
            namespace = params.get("namespace", self.namespace)
            if not isinstance(tag, str) or not tag.strip():
                issues.append(
                    ActionParamIssue(
                        "SEMANTIC_TAG_MISSING_NAME",
                        f"set_language action on {label!r} requires a non-empty "
                        "'params.tag' for the tag-reference form.",
                    )
                )
            if isinstance(tag_id, bool) or not isinstance(tag_id, int):
                issues.append(
                    ActionParamIssue(
                        "SEMANTIC_TAG_INVALID_ID",
                        f"set_language action on {label!r} requires an integer "
                        f"'params.tag_id' for the tag-reference form (got {tag_id!r}).",
                    )
                )
            if namespace != self.namespace:
                issues.append(
                    ActionParamIssue(
                        "SEMANTIC_TAG_NAMESPACE_UNSUPPORTED",
                        f"set_language action on {label!r} models the %1 namespace "
                        f"(got {namespace!r}).",
                    )
                )
            return issues
        if (
            not isinstance(language, str)
            or not language
            or language != language.strip()
            or _NAME.fullmatch(language) is None
        ):
            return [
                ActionParamIssue(
                    "SET_LANGUAGE_INVALID_LANGUAGE",
                    f"set_language action on {label!r} requires a single bare "
                    f"'params.language' token (got {language!r}).",
                )
            ]
        return []


@dataclass(frozen=True, slots=True)
class OrderedItemsCodec(ActionCodec):
    """An ordered ``params.items`` ref/literal list (data-record family)."""

    expected_shape: tuple[int, int] | None = None

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        items = parse_data_record_args(args)
        if items is None:
            return None
        if self.expected_shape is not None and _item_shape(items) != self.expected_shape:
            return None
        return {"items": items}

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str:
        if not isinstance(params, dict):
            raise ActionParamsError("params must be an object")
        items = params.get("items")
        if not isinstance(items, list) or not items:
            raise ActionParamsError("params.items must be a non-empty list")
        parts: list[str] = []
        references = 0
        for item in items:
            if not isinstance(item, dict):
                raise ActionParamsError("params.items entries must be objects")
            kind = item.get("kind")
            if kind == "ref":
                name = item.get("name")
                ref_id = item.get("id")
                namespace = item.get("namespace", 1)
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or _NAME.fullmatch(name) is None
                    or isinstance(ref_id, bool)
                    or not isinstance(ref_id, int)
                    or namespace not in (1, 3)
                ):
                    raise ActionParamsError("invalid ref item")
                parts.append(f"{name}#{int(ref_id)}%{int(namespace)}")
                references += 1
            elif kind == "literal":
                value = _integer_text(item.get("value"))
                if value is None:
                    raise ActionParamsError("invalid literal item")
                parts.append(value)
            else:
                raise ActionParamsError(f"invalid items kind {kind!r}")
        if references == 0:
            raise ActionParamsError("params.items needs at least one ref item")
        if (
            self.expected_shape is not None
            and (references, len(parts) - references) != self.expected_shape
        ):
            raise ActionParamsError(
                f"item shape {references} ref(s) + {len(parts) - references} "
                f"literal(s), expected {self.expected_shape}"
            )
        return "(" + ",".join(parts) + ")"

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        issues: list[ActionParamIssue] = []
        items = params.get("items")
        if not isinstance(items, list) or not items:
            issues.append(
                ActionParamIssue(
                    "DATA_RECORD_INVALID_ITEMS",
                    f"{self.action_type} action on {label!r} requires a non-empty "
                    "'params.items' list.",
                )
            )
            return issues
        has_ref = False
        reference_count = 0
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                issues.append(
                    ActionParamIssue(
                        "DATA_RECORD_ITEM_INVALID",
                        f"{self.action_type} action on {label!r} item {index} must "
                        "be an object.",
                    )
                )
                continue
            kind = item.get("kind")
            if kind == "ref":
                name = item.get("name")
                ref_id = item.get("id")
                namespace = item.get("namespace", 1)
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or _NAME.fullmatch(name) is None
                ):
                    issues.append(
                        ActionParamIssue(
                            "DATA_RECORD_REF_INVALID_NAME",
                            f"{self.action_type} action on {label!r} item {index} "
                            "requires a non-empty 'name'.",
                        )
                    )
                if isinstance(ref_id, bool) or not isinstance(ref_id, int):
                    issues.append(
                        ActionParamIssue(
                            "DATA_RECORD_REF_INVALID_ID",
                            f"{self.action_type} action on {label!r} item {index} "
                            f"requires an integer 'id' (got {ref_id!r}).",
                        )
                    )
                if namespace not in (1, 3):
                    issues.append(
                        ActionParamIssue(
                            "DATA_RECORD_REF_NAMESPACE_UNSUPPORTED",
                            f"{self.action_type} action on {label!r} item {index} "
                            f"models namespace %1/%3 (got {namespace!r}).",
                        )
                    )
                has_ref = True
                reference_count += 1
            elif kind == "literal":
                if not _is_integer_value(item.get("value")):
                    issues.append(
                        ActionParamIssue(
                            "DATA_RECORD_LITERAL_INVALID",
                            f"{self.action_type} action on {label!r} item {index} "
                            f"requires an integer 'value' (got {item.get('value')!r}).",
                        )
                    )
            else:
                issues.append(
                    ActionParamIssue(
                        "DATA_RECORD_ITEM_INVALID_KIND",
                        f"{self.action_type} action on {label!r} item {index} "
                        f"requires kind='ref' or 'literal' (got {kind!r}).",
                    )
                )
        if not has_ref:
            issues.append(
                ActionParamIssue(
                    "DATA_RECORD_MISSING_REF",
                    f"{self.action_type} action on {label!r} requires at least one "
                    "reference item.",
                )
            )
        if self.expected_shape is not None:
            expected_refs, expected_literals = self.expected_shape
            literal_count = len(items) - reference_count
            if (reference_count, literal_count) != self.expected_shape:
                issues.append(
                    ActionParamIssue(
                        "RECIPE_ACTION_ITEM_SHAPE_MISMATCH",
                        f"{self.action_type} action on {label!r} requires the vendor "
                        f"argument shape {expected_refs} reference(s) + "
                        f"{expected_literals} literal(s) (got {reference_count} "
                        f"reference(s) + {literal_count} literal(s)); leave the "
                        "action native instead of guessing a different arity.",
                    )
                )
        return issues


@dataclass(frozen=True, slots=True)
class NoParamCodec(ActionCodec):
    """A parameterless command; ``empty_args`` is its authored Args text."""

    empty_args: str | None = None

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        if not is_empty_args(args):
            return None
        return {}

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> str | None:
        return self.empty_args


@dataclass(frozen=True, slots=True)
class ScriptCodec(ActionCodec):
    """``run_script``: the Slot is the script name; Args are never assembled."""

    def parse_args(self, args: str | None) -> dict[str, Any] | None:
        return None

    def render_args(
        self, params: Any, *, widget_id_map: dict[int, int] | None = None
    ) -> None:
        return None

    def validate_params(
        self,
        params: Any,
        label: str,
        *,
        slot: str | None = None,
    ) -> list[ActionParamIssue]:
        if not isinstance(params, dict):
            params = {}
        script = params.get("script")
        if script is None:
            script = slot
        if not isinstance(script, str) or not script.strip():
            return [
                ActionParamIssue(
                    "RUN_SCRIPT_MISSING_SCRIPT",
                    f"run_script action on {label!r} requires a non-empty "
                    "'params.script' or raw 'slot'.",
                )
            ]
        if isinstance(slot, str) and slot and slot != script:
            return [
                ActionParamIssue(
                    "RUN_SCRIPT_SLOT_MISMATCH",
                    f"run_script action on {label!r} carries slot {slot!r} but "
                    f"params.script {script!r}.",
                )
            ]
        return []

    def slot_from_params(self, params: Any) -> str | None:
        if not isinstance(params, dict):
            return None
        script = params.get("script")
        if not isinstance(script, str) or not script.strip():
            return None
        return script


ACTION_CODECS: tuple[ActionCodec, ...] = (
    TagValueCodec(SET_VALUE, "SetValue", "tag_ref_value"),
    TagRefCodec(GET_USER_NAME, "GetUserName", "tag_ref"),
    TagRefCodec(GET_PASSWORD, "GetPassword", "tag_ref"),
    TagRefCodec(INVERT_BIT, "InvertBit", "tag_ref"),
    TagBitCodec(SET_BIT_IN_TAG, "SetBitInTag", "tag_ref_bit"),
    TagRefCodec(RANDOM, "Random", "tag_ref"),
    TagDeltaFlagCodec(INCREASE_VALUE, "IncreaseValue", "tag_ref_delta_flag"),
    TagDeltaFlagCodec(
        DECREASE_VALUE, "DecreaseValue", "tag_ref_delta_flag", placeholder=True
    ),
    TagRefCodec(SET_BIT, "SetBit", "tag_ref"),
    TagRefCodec(RESET_BIT, "ResetBit", "tag_ref"),
    TagBitCodec(INVERT_BIT_IN_TAG, "InvertBitInTag", "tag_ref_bit"),
    PublishTagCodec(PUBLISH_TAG, "PublishTag", "publish_ref_value"),
    LogonCodec(LOGON, "Logon", "logon"),
    SetLanguageCodec(SET_LANGUAGE, "SetLanguage", "set_language"),
    TagGroupRefCodec(LOG_TAG_GROUP, "LogTagGroup", "tag_group_ref"),
    NoParamCodec(LOGOFF, "Logoff", "no_param", empty_args=None),
    NoParamCodec(
        OPEN_CONTROL_PANEL, "OpenControlPanel", "no_param", empty_args="()"
    ),
    TagRefCodec(ACTIVATE_SCREEN_BY_NUMBER, "ActivateScreenByNumber", "tag_ref"),
    WidgetRefCodec(
        ALARM_VIEW_ACKNOWLEDGE_ALARM,
        "AlarmViewAcknowledgeAlarm",
        "widget_ref",
    ),
    WidgetRefCodec(
        ALARM_VIEW_SHOW_OPERATOR_NOTES,
        "AlarmViewShowOperatorNotes",
        "widget_ref",
    ),
    OrderedItemsCodec(LOAD_DATA_RECORD, "LoadDataRecord", "ordered_items"),
    OrderedItemsCodec(
        GET_DATA_RECORD_FROM_PLC, "GetDataRecordFromPLC", "ordered_items"
    ),
    OrderedItemsCodec(
        SAVE_DATA_RECORD,
        "SaveDataRecord",
        "ordered_items",
        expected_shape=(3, 2),
    ),
    OrderedItemsCodec(
        SET_DATA_RECORD_TO_PLC,
        "SetDataRecordToPLC",
        "ordered_items",
        expected_shape=(3, 1),
    ),
    OrderedItemsCodec(DELETE_DATA_RECORD, "DeleteDataRecord", "ordered_items"),
    OrderedItemsCodec(GET_DATA_RECORD_NAME, "GetDataRecordName", "ordered_items"),
    OrderedItemsCodec(
        GET_DATA_RECORD_TAGS_FROM_PLC,
        "GetDataRecordTagsFromPLC",
        "ordered_items",
    ),
    OrderedItemsCodec(
        SET_DATA_RECORD_TAGS_TO_PLC,
        "SetDataRecordTagsToPLC",
        "ordered_items",
    ),
    OrderedItemsCodec(SET_RECIPE_TAGS, "SetRecipeTags", "ordered_items"),
    ScriptCodec(RUN_SCRIPT, None, "script"),
)

ACTION_CODECS_BY_TYPE: dict[str, ActionCodec] = {
    codec.action_type: codec for codec in ACTION_CODECS
}
ACTION_CODECS_BY_SLOT: dict[str, ActionCodec] = {
    codec.slot: codec for codec in ACTION_CODECS if codec.slot is not None
}

CODEC_ACTION_TYPES: frozenset[str] = frozenset(ACTION_CODECS_BY_TYPE)
CODEC_ACTION_SLOTS: dict[str, str] = {
    codec.action_type: codec.slot
    for codec in ACTION_CODECS
    if codec.slot is not None
}
RECIPE_ACTION_ITEM_SHAPES: dict[str, tuple[int, int]] = {
    codec.action_type: codec.expected_shape
    for codec in ACTION_CODECS
    if isinstance(codec, OrderedItemsCodec) and codec.expected_shape is not None
}
SEMANTIC_WIDGET_REF_ACTION_TYPES: frozenset[str] = frozenset(
    codec.action_type
    for codec in ACTION_CODECS
    if isinstance(codec, WidgetRefCodec)
)
NO_PARAM_ACTION_TYPES: frozenset[str] = frozenset(
    codec.action_type for codec in ACTION_CODECS if isinstance(codec, NoParamCodec)
)


def get_action_codec(action_type: str) -> ActionCodec | None:
    return ACTION_CODECS_BY_TYPE.get(action_type)


def get_action_codec_by_slot(slot: str) -> ActionCodec | None:
    return ACTION_CODECS_BY_SLOT.get(slot)