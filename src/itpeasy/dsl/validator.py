"""Pre-flight validator for Canonical HMI Screen DSL (bounds, overlaps, touch size, QSS)."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import json
import math
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from itpeasy import DSL_SCHEMA_VERSION

from .plc_addresses import (
    PlcAddressError,
    max_batch_count_for_driver,
    validate_and_normalize_plc_address,
)
from .actions import get_action_codec

if TYPE_CHECKING:
    from itpeasy.profiles.base import ProfileManifest
from .kinds import EMPTY_SCREEN_KINDS, VALID_SCREEN_KINDS
from .models import (
    ALARM_CLASS_NAMES,
    ALARM_LIMIT_MODES,
    ETHERNET_CONNECTION_DRIVERS,
    NUMERIC_TAG_DATA_TYPES,
    SERIAL_CONNECTION_DRIVERS,
    SUPPORTED_CONNECTION_DRIVERS,
    TAG_DATA_TYPES,
    normalize_alarm_kind,
    normalize_connection_driver,
    normalize_tag_data_type,
    ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    DECREASE_VALUE_ACTION_TYPE,
    DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    LOAD_DATA_RECORD_ACTION_TYPE,
    INCREASE_VALUE_ACTION_TYPE,
    INVERT_BIT_IN_TAG_ACTION_TYPE,
    LOG_TAG_GROUP_ACTION_TYPE,
    LOGOFF_ACTION_TYPE,
    LOGON_ACTION_TYPE,
    NO_PARAM_ACTION_TYPES,
    OPEN_CONTROL_PANEL_ACTION_TYPE,
    PUBLISH_TAG_ACTION_TYPE,
    RANDOM_ACTION_TYPE,
    RECIPE_ACTION_ITEM_SHAPES,
    RESET_BIT_ACTION_TYPE,
    RUN_SCRIPT_ACTION_TYPE,
    SAVE_DATA_RECORD_ACTION_TYPE,
    SEMANTIC_ACTION_SLOTS,
    SEMANTIC_ACTION_TYPES,
    SEMANTIC_WIDGET_REF_ACTION_TYPES,
    SET_BIT_ACTION_TYPE,
    SET_BIT_IN_TAG_ACTION_TYPE,
    SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
    SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
    SET_LANGUAGE_ACTION_TYPE,
    SET_RECIPE_TAGS_ACTION_TYPE,
    SET_VALUE_ACTION_TYPE,
    ActionSpec,
    ProjectSpec,
    ScreenSpec,
    WidgetSpec,
)

_DEFAULT_UNSAFE_CLASSES_PATH = (
    Path(__file__).resolve().parent.parent
    / "profiles"
    / "V1R7C03SPC2"
    / "widgets"
    / "unsafe_classes.json"
)
_UNSAFE_CLASSES_CACHE: dict[
    Path, tuple[tuple[int, int] | None, dict[str, dict[str, Any]]]
] = {}

INTERACTIVE_TYPES = {
    "button",
    "bit_button",
    "word_button",
    "number_field",
    "string_field",
}

CONTAINER_TYPES = {"card", "rect", "ellipse", "line"}
UNSUPPORTED_QSS_TOKENS = ("display: flex", "display: grid", "grid-template", "box-shadow")
VALID_EVENT_TRIGGERS = {"press", "release", "click"}
ACTION_ALIASES = {
    "previous_screen": "navigate_back",
    "activate_previous_screen": "navigate_back",
    "show_popup": "open_popup",
    "hide_popup": "close_popup",
    "hide_all_popups": "close_all_popups",
}
SUPPORTED_ACTION_TYPES = {
    "navigate",
    "navigate_back",
    "open_popup",
    "close_popup",
    "close_all_popups",
    "native",
} | set(SEMANTIC_ACTION_TYPES)
NATIVE_ACTION_TYPE = "native"
VALID_NAV_MODES = {None, "auto", "event", "bit_button"}
VALID_BORDER_STYLES = {"none", "solid", "dashed", "dotted", "dash_dot", "dash_dot_dot"}
VALID_ORIENTATIONS = {"horizontal", "vertical"}

# Properties the serializer always writes ahead of a widget's own property list.
# They come from the generic "widget preamble" rather than from a Q_PROPERTY, so
# they legitimately do not appear in the recovered class schema.
ENVELOPE_PROPERTY_KEYS = frozenset(
    {"className", "section", "id", "objectName", "geometry", "pos", "rect", "line"}
)

_INTEGER_TYPES = {"int", "uint", "qlonglong", "qulonglong"}
_NUMBER_TYPES = {"double", "qreal"}
_STRING_TYPES = {"QString", "QChar"}

_TREND_X_MODE_STRINGS = frozenset({"time", "points", "constant"})
_TREND_BOOL_SHORTHANDS = frozenset(
    {
        "dark_mode",
        "transparent_bg",
        "transparent",
        "show_ruler",
        "show_table",
        "show_table_grid",
        "show_x_axis",
        "show_left_y_axis",
        "show_right_y_axis",
        "show_mark_labels",
        "show_x_mark_lines",
        "show_left_y_mark_lines",
        "show_right_y_mark_lines",
        "from_left",
        "show_curve_data",
    }
)
_TREND_FLOAT_SHORTHANDS = frozenset(
    {"x_min", "x_max", "left_y_min", "left_y_max", "right_y_min", "right_y_max"}
)
_TREND_COLOR_SHORTHANDS = frozenset(
    {
        "axis_color",
        "y1_axis_color",
        "y2_axis_color",
        "y3_axis_color",
        "y4_axis_color",
        "ruler_color",
        "scale_color",
    }
)
_ALARM_BAR_DIR_STRINGS = frozenset(
    {"right_to_left", "righttoleft", "left", "rtl", "left_to_right", "lefttoright", "right", "ltr"}
)
_ALARM_BAR_MODE_STRINGS = frozenset(
    {
        "only_message",
        "onlymessage",
        "message",
        "only_date",
        "onlydate",
        "only_time",
        "onlytime",
        "message_and_date",
        "messageanddate",
        "message_and_time",
        "messageandtime",
        "date_and_time",
        "dateandtime",
        "show_all",
        "showall",
        "all",
    }
)
_ALARM_BAR_BOOL_SHORTHANDS = frozenset(
    {"auto_hide", "time_sequence", "is_topping", "is_msec_time", "is_system_style"}
)


def _validate_widget_extra_shorthand(
    w: WidgetSpec,
    label: str,
    extra_key: str,
    extra_value: Any,
    errors: list[ValidationIssue],
) -> bool:
    """Validate known high-level DSL ``extra`` shorthands.

    Returns ``True`` when ``extra_key`` was handled (so the generic raw-Qt
    property checker skips it instead of raising ``UNKNOWN_PROPERTY`` or
    ``PROPERTY_TYPE_MISMATCH``).
    """
    wtype = w.type
    # Whitebox high-level DSL shorthands consumed by the compiler (never raw Qt props).
    if (
        (wtype in ("alarm_view", "operation_record_view") and extra_key == "column_widths")
        or (wtype in ("bit_indicator", "word_indicator", "bit_button", "word_button") and extra_key == "states")
        or (wtype in ("rect", "card") and extra_key in ("state_colors", "state_tag"))
        or (wtype == "pie_chart" and extra_key == "pie_channels")
        or (wtype == "xy_curve" and extra_key == "xy_channels")
        or (wtype == "dyn_curve" and extra_key in ("dyn_curve", "dyn_segments"))
        or (wtype == "tag_monitor_view" and extra_key == "monitor_items")
    ):
        return True
    if wtype == "number_field" and extra_key in ("number_format", "numberFormat"):
        if not isinstance(extra_value, str) or extra_value.strip().lower() not in (
            "dec",
            "decimal",
            "hex",
        ):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="PROPERTY_TYPE_MISMATCH",
                    widget=label,
                    message=(
                        f"Property {extra_key!r} on {label!r} must be 'dec' or 'hex' "
                        f"(got {extra_value!r})."
                    ),
                )
            )
        return True

    if wtype == "timer":
        if extra_key in ("interval_ms", "intervalMs", "interval"):
            if isinstance(extra_value, bool) or not isinstance(extra_value, int) or extra_value <= 0:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} requires a positive integer "
                            f"in milliseconds (got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key == "single_shot":
            if not isinstance(extra_value, bool):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a boolean "
                            f"(got {type(extra_value).__name__})."
                        ),
                    )
                )
            return True

    if wtype == "alarm_bar":
        if extra_key in ("move_speed", "moveSpeed"):
            if isinstance(extra_value, bool) or not isinstance(extra_value, int) or extra_value <= 0:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} requires a positive integer "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in ("move_direction", "moveDirection"):
            valid = (
                (isinstance(extra_value, str) and extra_value.strip().lower() in _ALARM_BAR_DIR_STRINGS)
                or (isinstance(extra_value, int) and not isinstance(extra_value, bool) and extra_value in (1, 2))
            )
            if not valid:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_ENUM_VALUE",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects 'right_to_left'/'left_to_right' "
                            f"or 1/2 (got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in ("text_mode", "textMode"):
            valid = (
                (isinstance(extra_value, str) and extra_value.strip().lower() in _ALARM_BAR_MODE_STRINGS)
                or (isinstance(extra_value, int) and not isinstance(extra_value, bool) and 0 <= extra_value <= 6)
            )
            if not valid:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_ENUM_VALUE",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects one of "
                            "'only_message'/'only_date'/'only_time'/'message_and_date'/"
                            "'message_and_time'/'date_and_time'/'show_all' or 0..6 "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in _ALARM_BAR_BOOL_SHORTHANDS:
            if not isinstance(extra_value, bool):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a boolean "
                            f"(got {type(extra_value).__name__})."
                        ),
                    )
                )
            return True

    if wtype == "trend_view":
        if extra_key in ("x_mode", "xMode"):
            valid = (
                (isinstance(extra_value, str) and extra_value.strip().lower() in _TREND_X_MODE_STRINGS)
                or (isinstance(extra_value, int) and not isinstance(extra_value, bool) and extra_value in (0, 1, 2))
            )
            if not valid:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_ENUM_VALUE",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects 'time'/'points'/'constant' "
                            f"or 0/1/2 (got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in ("point_amount", "pointAmount"):
            if isinstance(extra_value, bool) or not isinstance(extra_value, int) or not (1 <= extra_value <= 65535):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects an integer in 1..65535 "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in ("time_interval", "table_row_count"):
            if isinstance(extra_value, bool) or not isinstance(extra_value, int) or extra_value <= 0:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a positive integer "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            return True
        if extra_key in _TREND_BOOL_SHORTHANDS:
            if not isinstance(extra_value, bool):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a boolean "
                            f"(got {type(extra_value).__name__})."
                        ),
                    )
                )
            return True
        if extra_key in _TREND_FLOAT_SHORTHANDS or extra_key == "xMin":
            if (
                isinstance(extra_value, bool)
                or not isinstance(extra_value, (int, float))
                or not math.isfinite(float(extra_value))
            ):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a finite number "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            elif extra_key in ("x_min", "xMin"):
                raw_xm = w.extra.get("x_mode", w.extra.get("xMode"))
                if raw_xm is not None:
                    is_const = (
                        (isinstance(raw_xm, str) and raw_xm.strip().lower() == "constant")
                        or (isinstance(raw_xm, int) and not isinstance(raw_xm, bool) and raw_xm == 2)
                    )
                    if not is_const:
                        errors.append(
                            ValidationIssue(
                                severity="error",
                                code="INVALID_TREND_X_MIN",
                                widget=label,
                                message=(
                                    f"Property {extra_key!r} on {label!r} is only valid when "
                                    "x_mode='constant' (or 2)."
                                ),
                            )
                        )
            return True
        if extra_key in _TREND_COLOR_SHORTHANDS:
            if not isinstance(extra_value, str) or not re.match(r"^#[0-9A-Fa-f]{6}$", extra_value.strip()):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="PROPERTY_TYPE_MISMATCH",
                        widget=label,
                        message=(
                            f"Property {extra_key!r} on {label!r} expects a '#RRGGBB' hex color "
                            f"(got {extra_value!r})."
                        ),
                    )
                )
            return True

    return False


def _property_type_mismatch(expected: str | None, value: Any) -> str | None:
    """Return a human description of the expected JSON value, or ``None`` when it fits."""
    if not expected:
        return None
    if expected in _INTEGER_TYPES:
        if isinstance(value, bool) or not isinstance(value, int):
            return "an integer"
    elif expected in _NUMBER_TYPES:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return "a number"
    elif expected == "bool":
        if not isinstance(value, bool):
            return "a boolean"
    elif expected in _STRING_TYPES:
        if not isinstance(value, str):
            return "a string"
    return None


def normalize_action_type(raw_type: str) -> str:
    t = (raw_type or "").strip().lower()
    return ACTION_ALIASES.get(t, t)


def iter_widget_actions(w: WidgetSpec) -> list[tuple[str, ActionSpec]]:
    """Return normalized `(trigger, ActionSpec)` pairs across shorthand and explicit `events`."""
    items: list[tuple[str, ActionSpec]] = []
    if w.navigate_to is not None or w.target_screen_id is not None:
        items.append(
            (
                "press",
                ActionSpec(
                    type="navigate",
                    target_screen=w.navigate_to,
                    screen_id=w.target_screen_id,
                    screen_name=w.target_screen_name,
                ),
            )
        )
    if w.navigate_back:
        items.append(("press", ActionSpec(type="navigate_back")))
    if w.open_popup is not None:
        items.append(
            (
                "press",
                ActionSpec(
                    type="open_popup",
                    target_screen=w.open_popup,
                    params={"x": int(w.popup_x), "y": int(w.popup_y)},
                ),
            )
        )
    if w.close_popup is not None:
        items.append(
            (
                "press",
                ActionSpec(
                    type="close_popup",
                    target_screen=w.close_popup,
                ),
            )
        )
    if w.close_all_popups:
        items.append(("press", ActionSpec(type="close_all_popups")))
    for ev in w.events:
        for act in ev.actions:
            items.append(
                (
                    ev.trigger,
                    ActionSpec(
                        type=normalize_action_type(act.type),
                        target_screen=act.target_screen,
                        screen_id=act.screen_id,
                        screen_name=act.screen_name,
                        params=dict(act.params),
                        slot=act.slot,
                        args=act.args,
                        signal=act.signal,
                    ),
                )
            )
    return items


def _is_integer_value(value: Any) -> bool:
    """True for an integer or a plain integer literal (no decimal/placeholder)."""

    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and re.fullmatch(r"-?\d+", value) is not None


#: Record/recipe commands whose single ``Args`` text is an ordered ref/literal
#: list modelled by ``params.items``.  P29-g added the two data-record actions;
#: P29-h adds the remaining recipe-family slots.
_DATA_RECORD_ACTION_TYPES = frozenset(
    {
        LOAD_DATA_RECORD_ACTION_TYPE,
        GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
        SAVE_DATA_RECORD_ACTION_TYPE,
        SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
        DELETE_DATA_RECORD_ACTION_TYPE,
        GET_DATA_RECORD_NAME_ACTION_TYPE,
        GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
        SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
        SET_RECIPE_TAGS_ACTION_TYPE,
    }
)


def _validate_semantic_action(
    act: ActionSpec,
    action_type: str,
    label: str,
    errors: list[ValidationIssue],
    *,
    known_tags: set[str] | None = None,
) -> None:
    """Validate the verified ``params`` payload of a semantic action."""

    def _error(code: str, message: str) -> None:
        errors.append(
            ValidationIssue(severity="error", code=code, widget=label, message=message)
        )

    slot = act.slot
    if slot is not None and (not isinstance(slot, str) or not slot.strip()):
        _error(
            "SEMANTIC_ACTION_INVALID_SLOT",
            f"Semantic action {action_type!r} on {label!r} requires 'slot' text or null.",
        )
    if act.args is not None and not isinstance(act.args, str):
        _error(
            "SEMANTIC_ACTION_INVALID_ARGS",
            f"Semantic action {action_type!r} on {label!r} requires 'args' text or null "
            f"(got {type(act.args).__name__}).",
        )
    if act.signal is not None and not isinstance(act.signal, str):
        _error(
            "SEMANTIC_ACTION_INVALID_SIGNAL",
            f"Semantic action {action_type!r} on {label!r} requires 'signal' text or null "
            f"(got {type(act.signal).__name__}).",
        )

    params = act.params if isinstance(act.params, dict) else {}
    if not params and action_type not in NO_PARAM_ACTION_TYPES:
        _error(
            "SEMANTIC_ACTION_MISSING_PAYLOAD",
            f"Semantic action {action_type!r} on {label!r} requires structured "
            "'params'.",
        )

    codec = get_action_codec(action_type)
    if codec is None:
        return
    if codec.slot is not None and isinstance(slot, str) and slot and slot != codec.slot:
        _error(
            "SEMANTIC_ACTION_SLOT_MISMATCH",
            f"Semantic action {action_type!r} on {label!r} carries slot "
            f"{slot!r}; expected {codec.slot!r}.",
        )
    effective_params = params
    if (
        known_tags
        and isinstance(params, dict)
        and params.get("tag_id") is None
        and isinstance(params.get("tag"), str)
        and params["tag"].strip() in known_tags
    ):
        # ProjectSpec declares this tag by name; offline rebuild resolves tag_id.
        effective_params = {**params, "tag_id": 0}
    for issue in codec.validate_params(effective_params, label, slot=slot):
        _error(issue.code, issue.message)


def _validate_event_spec(
    event: EventSpec,
    label: str,
    errors: list[ValidationIssue],
    *,
    known_tags: set[str] | None = None,
) -> None:
    """Validate one event, accepting raw native and semantic actions.

    A trigger outside ``press``/``release``/``click`` is legal only when the
    event carries raw signal information: either an explicit ``signal`` or
    actions whose own ``signal`` keeps the exact native text (``native`` and
    the semantic script/variable actions both carry it).  ``native`` actions
    must carry a slot and either Args text or JSON null (SQL NULL), so the
    rebuild can write a valid ``function`` row.  Semantic actions must carry
    the verified ``params`` payload; their raw slot/args/signal text is
    optional fidelity information.
    """

    normalized = [normalize_action_type(act.type) for act in event.actions]
    raw_capable = bool(event.actions) and all(
        action_type == NATIVE_ACTION_TYPE
        or (isinstance(act.signal, str) and bool(act.signal.strip()))
        for act, action_type in zip(event.actions, normalized)
    )
    if event.trigger not in VALID_EVENT_TRIGGERS and not (
        event.signal or raw_capable
    ):
        errors.append(
            ValidationIssue(
                severity="error",
                code="INVALID_EVENT_TRIGGER",
                widget=label,
                message=(
                    f"Unsupported event trigger {event.trigger!r} on {label!r} "
                    f"(expected one of {sorted(VALID_EVENT_TRIGGERS)}, or a raw "
                    "signal on an action list that keeps native signal text)."
                ),
            )
        )
    for act, action_type in zip(event.actions, normalized):
        if action_type not in SUPPORTED_ACTION_TYPES:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="UNSUPPORTED_ACTION_TYPE",
                    widget=label,
                    message=(
                        f"Unsupported action type {act.type!r} on {label!r} "
                        f"(supported: {sorted(SUPPORTED_ACTION_TYPES)})."
                    ),
                )
            )
            continue
        if action_type in SEMANTIC_ACTION_TYPES:
            _validate_semantic_action(
                act, action_type, label, errors, known_tags=known_tags
            )
            continue
        if action_type != NATIVE_ACTION_TYPE:
            continue
        if not isinstance(act.slot, str) or not act.slot.strip():
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="NATIVE_ACTION_MISSING_SLOT",
                    widget=label,
                    message=f"Native action on {label!r} requires a non-empty 'slot'.",
                )
            )
        if act.args is not None and not isinstance(act.args, str):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="NATIVE_ACTION_INVALID_ARGS",
                    widget=label,
                    message=(
                        f"Native action on {label!r} requires 'args' text or null "
                        f"(got {type(act.args).__name__})."
                    ),
                )
            )
        if act.signal is not None and not isinstance(act.signal, str):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="NATIVE_ACTION_INVALID_SIGNAL",
                    widget=label,
                    message=(
                        f"Native action on {label!r} requires 'signal' text "
                        f"(got {type(act.signal).__name__})."
                    ),
                )
            )


@dataclass(slots=True)
class ValidationIssue:
    severity: str  # "error" | "warning"
    code: str
    widget: str | None
    message: str


@dataclass(slots=True)
class ValidationResult:
    valid: bool
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": [asdict(e) for e in self.errors],
            "warnings": [asdict(w) for w in self.warnings],
        }


def _load_unsafe_classes_file(path: Path) -> dict[str, dict[str, Any]]:
    """Load and normalize ``unsafe_classes.json`` with an mtime-aware cache."""
    resolved = Path(path)
    if not resolved.is_file():
        _UNSAFE_CLASSES_CACHE[resolved] = (None, {})
        return {}
    stat = resolved.stat()
    sig = (stat.st_mtime_ns, stat.st_size)
    cached = _UNSAFE_CLASSES_CACHE.get(resolved)
    if cached is not None and cached[0] == sig:
        return cached[1]

    payload = json.loads(resolved.read_text(encoding="utf-8"))
    version_id = payload.get("version_id")
    source = payload.get("source")
    date = payload.get("date")
    protocol = payload.get("protocol")
    context_dependent = bool(payload.get("context_dependent", True))
    note = str(payload.get("note") or "")
    evidence_map = (
        payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {}
    )
    raw_classes = payload.get("classes") or []
    result: dict[str, dict[str, Any]] = {}
    if isinstance(raw_classes, dict):
        for cls_name, entry in raw_classes.items():
            name = str(cls_name).strip()
            if not name:
                continue
            entry_dict = entry if isinstance(entry, dict) else {}
            cls_evidence = entry_dict.get("evidence") or evidence_map.get(name)
            entry_note = str(entry_dict.get("note") or entry_dict.get("reason") or note)
            result[name] = {
                "class_name": name,
                "status": str(entry_dict.get("status") or "context_dependent_crash"),
                "context_dependent": bool(
                    entry_dict.get("context_dependent", context_dependent)
                ),
                "reason": str(entry_dict.get("reason") or entry_note),
                "note": entry_note,
                "source": entry_dict.get("source", source),
                "date": entry_dict.get("date", date),
                "protocol": entry_dict.get("protocol", protocol),
                "version_id": entry_dict.get("version_id", version_id),
                "evidence": dict(cls_evidence) if isinstance(cls_evidence, dict) else {},
            }
    else:
        for cls_name in raw_classes:
            name = str(cls_name).strip()
            if not name:
                continue
            cls_evidence = evidence_map.get(name)
            result[name] = {
                "class_name": name,
                "status": "context_dependent_crash",
                "context_dependent": context_dependent,
                "reason": note,
                "note": note,
                "source": source,
                "date": date,
                "protocol": protocol,
                "version_id": version_id,
                "evidence": dict(cls_evidence) if isinstance(cls_evidence, dict) else {},
            }
    _UNSAFE_CLASSES_CACHE[resolved] = (sig, result)
    return result


def _resolve_unsafe_widget_info(
    widget_meta: dict[str, Any],
    manifest: ProfileManifest | None,
) -> tuple[str, dict[str, Any]] | None:
    """Resolve context-dependent crash metadata for a catalog widget entry."""
    if "unsafe_context" in widget_meta:
        if bool(widget_meta["unsafe_context"]):
            return (
                str(widget_meta.get("class_name") or ""),
                dict(widget_meta.get("unsafe_info") or {}),
            )
        return None
    class_name = widget_meta.get("class_name")
    if isinstance(class_name, str) and class_name:
        unsafe_path = (
            manifest.profile_dir / "widgets" / "unsafe_classes.json"
            if manifest is not None
            else _DEFAULT_UNSAFE_CLASSES_PATH
        )
        fallback = _load_unsafe_classes_file(unsafe_path)
        if class_name in fallback:
            return (class_name, fallback[class_name])
    return None


def _widget_bbox(w: WidgetSpec, catalog: dict[str, Any]) -> tuple[float, float, float, float]:
    meta = catalog.get(w.type, {})
    def_w, def_h = meta.get("default_size", [100, 40])
    if w.type == "line":
        x1, y1 = w.x, w.y
        x2 = w.x2 if w.x2 is not None else x1 + (w.width if w.width is not None else def_w)
        y2 = w.y2 if w.y2 is not None else y1 + (w.height if w.height is not None else 0.0)
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    width = w.width if w.width is not None else float(def_w)
    height = w.height if w.height is not None else float(def_h)
    return (w.x, w.y, w.x + width, w.y + height)


def _boxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _validate_group_specs(
    spec: ScreenSpec,
    errors: list[ValidationIssue],
    warnings: list[ValidationIssue],
) -> None:
    """Validate screen-level ``groups`` (Phase 26).

    ITP keeps a Group as an ordinary ``Screen`` row, so the DSL membership is
    carried by widget *name*.  A group must therefore resolve to exactly one
    named widget on the same screen.  The Phase 22 vendor corpus (215 Group
    rows / 758 child references across 12 projects) contains no nested Group
    and no widget shared by two Groups; both are rejected here instead of
    guessed, until a real sample proves a different behaviour.

    ``GroupSpec.extra`` keys are preserved by the model for future evidence
    but the ``--no-source`` rebuild writes only the minimal stream, so their
    presence is reported as a warning rather than an error.
    """

    widget_name_counts: dict[str, int] = {}
    for widget in spec.widgets:
        if widget.name:
            widget_name_counts[widget.name] = widget_name_counts.get(widget.name, 0) + 1

    group_names = [group.name for group in spec.groups]
    group_name_set = set(group_names)
    claimed: dict[str, str] = {}

    for index, group in enumerate(spec.groups):
        label = group.name or f"groups[{index}]"
        if not group.name.strip():
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="GROUP_NAME_REQUIRED",
                    widget=label,
                    message=f"Group at groups[{index}] requires a non-empty 'name'.",
                )
            )
        first_index = group_names.index(group.name)
        if first_index != index:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="DUPLICATE_GROUP_NAME",
                    widget=label,
                    message=(
                        f"Duplicate Group name {group.name!r} on screen "
                        f"{spec.resolved_key!r}; ITP stores every Group in the "
                        "same Screen table, so names must be unique."
                    ),
                )
            )
        if not group.children:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="GROUP_CHILDREN_REQUIRED",
                    widget=label,
                    message=f"Group {label!r} must list at least one child widget name.",
                )
            )

        seen_children: set[str] = set()
        for child in group.children:
            if not child:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_NAME_REQUIRED",
                        widget=label,
                        message=f"Group {label!r} has an empty child widget name.",
                    )
                )
                continue
            if child in seen_children:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_DUPLICATE",
                        widget=label,
                        message=f"Group {label!r} lists child {child!r} more than once.",
                    )
                )
                continue
            seen_children.add(child)
            if child in group_name_set:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_IS_GROUP",
                        widget=label,
                        message=(
                            f"Group {label!r} lists Group {child!r} as a child; "
                            "nested Groups are not supported (Phase 22 corpus: 0 cases)."
                        ),
                    )
                )
                continue
            count = widget_name_counts.get(child, 0)
            if count == 0:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_UNKNOWN",
                        widget=label,
                        message=(
                            f"Group {label!r} child {child!r} does not match any "
                            "named widget on the same screen."
                        ),
                    )
                )
                continue
            if count > 1:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_AMBIGUOUS",
                        widget=label,
                        message=(
                            f"Group {label!r} child {child!r} matches {count} "
                            "widgets; widget names must be unique to be grouped."
                        ),
                    )
                )
                continue
            if child in claimed:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="GROUP_CHILD_OVERLAP",
                        widget=label,
                        message=(
                            f"Widget {child!r} is already a child of Group "
                            f"{claimed[child]!r}; a widget cannot belong to two "
                            "Groups (Phase 22 corpus: 0 cases)."
                        ),
                    )
                )
                continue
            claimed[child] = label

        raw_z_value = group.z_value
        if raw_z_value is not None and (
            isinstance(raw_z_value, bool)
            or not isinstance(raw_z_value, (int, float))
            or not math.isfinite(float(raw_z_value))
        ):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_GROUP_Z_VALUE",
                    widget=label,
                    message=(
                        f"Group {label!r} z_value must be a finite double or null "
                        f"(got {raw_z_value!r})."
                    ),
                )
            )
        if group.extra:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="GROUP_EXTRA_UNSUPPORTED",
                    widget=label,
                    message=(
                        f"Group {label!r} carries extra key(s) "
                        f"{sorted(group.extra)}; --no-source rebuild writes only "
                        "the minimal Group stream and ignores them (opaque "
                        "struct*/vi*/mov* semantics are not verified)."
                    ),
                )
            )


def validate_screen(
    spec: ScreenSpec,
    *,
    manifest: ProfileManifest | None = None,
    catalog: dict[str, Any] | None = None,
    known_screens: set[str] | dict[str, Any] | None = None,
    known_popups: set[str] | dict[str, Any] | None = None,
    known_templates: set[str] | dict[str, Any] | None = None,
    known_tags: set[str] | None = None,
) -> ValidationResult:
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    catalog = catalog or {}

    if spec.dsl_version not in (DSL_SCHEMA_VERSION, "1.1"):
        errors.append(
            ValidationIssue(
                severity="error",
                code="UNSUPPORTED_DSL_VERSION",
                widget=None,
                message=f"Unsupported dsl_version={spec.dsl_version!r} (expected {DSL_SCHEMA_VERSION!r}).",
            )
        )

    if spec.screen_kind not in VALID_SCREEN_KINDS:
        errors.append(
            ValidationIssue(
                severity="error",
                code="INVALID_SCREEN_KIND",
                widget=None,
                message=f"Unsupported screen_kind={spec.screen_kind!r} (expected 'normal', 'template', 'popup', 'screen_in_screen', or 'keyboard').",
            )
        )

    if spec.show_template is not None and not isinstance(spec.show_template, bool):
        errors.append(
            ValidationIssue(
                severity="error",
                code="INVALID_SHOW_TEMPLATE_TYPE",
                widget=None,
                message=(
                    "show_template must be a boolean or null "
                    f"(got {type(spec.show_template).__name__})."
                ),
            )
        )

    if spec.title is not None and not isinstance(spec.title, str):
        errors.append(
            ValidationIssue(
                severity="error",
                code="INVALID_TITLE_TYPE",
                widget=None,
                message=(
                    "title must be a string or null "
                    f"(got {type(spec.title).__name__})."
                ),
            )
        )

    if spec.templates and spec.screen_kind != "normal":
        errors.append(
            ValidationIssue(
                severity="error",
                code="TEMPLATE_BIND_NOT_ALLOWED",
                widget=None,
                message=f"Only normal screens can bind templates (got screen_kind={spec.screen_kind!r}).",
            )
        )
    elif known_templates is not None:
        for tpl_ref in spec.templates:
            if tpl_ref not in known_templates:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="BROKEN_TEMPLATE_REF",
                        widget=None,
                        message=f"Bound template {tpl_ref!r} on screen {spec.resolved_key!r} does not exist.",
                    )
                )

    if (
        not spec.widgets
        and not spec.screen_events
        and spec.screen_kind not in EMPTY_SCREEN_KINDS
    ):
        errors.append(
            ValidationIssue(
                severity="error",
                code="EMPTY_SCREEN",
                widget=None,
                message="ScreenSpec must contain at least one widget or screen-level event.",
            )
        )

    for index, event in enumerate(spec.screen_events):
        _validate_event_spec(event, f"screen_events[{index}]", errors, known_tags=known_tags)

    if spec.canvas.width <= 0 or spec.canvas.height <= 0:
        errors.append(
            ValidationIssue(
                severity="error",
                code="INVALID_CANVAS",
                widget=None,
                message=f"Invalid canvas size: {spec.canvas.width}x{spec.canvas.height}",
            )
        )

    # A profile's live catalog is authoritative: it is `catalog.json` plus the
    # native templates recovered from captures, so it can be a superset of the
    # static `supported_widgets` list in the manifest.
    if catalog:
        supported = set(catalog.keys())
    elif manifest:
        supported = set(manifest.supported_widgets)
    else:
        supported = set()
    seen_names: set[str] = set()
    interactive_boxes: list[tuple[str, tuple[float, float, float, float]]] = []

    for idx, w in enumerate(spec.widgets):
        label = w.name or f"{w.type}_{idx + 1}"
        if w.name:
            if w.name in seen_names:
                warnings.append(
                    ValidationIssue(
                        severity="warning",
                        code="DUPLICATE_NAME",
                        widget=label,
                        message=f"Duplicate widget objectName {w.name!r}; ITP may auto-rename on paste.",
                    )
                )
            seen_names.add(w.name)

        if supported and w.type not in supported:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="UNSUPPORTED_WIDGET_TYPE",
                    widget=label,
                    message=f"Widget type {w.type!r} is not supported by target profile (supported: {sorted(supported)}).",
                )
            )
            continue

        widget_meta = catalog.get(w.type) or {}
        unsafe_match = _resolve_unsafe_widget_info(widget_meta, manifest)
        if unsafe_match is not None:
            unsafe_class, unsafe_info = unsafe_match
            display_class = unsafe_class or w.type
            note = str(unsafe_info.get("reason") or unsafe_info.get("note") or "").strip()
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="CONTEXT_DEPENDENT_CRASH_WIDGET",
                    widget=label,
                    message=(
                        f"Widget {label!r} (kind {w.type!r}, class {display_class!r}) is a "
                        "context-dependent crash widget in empty/minimal screen pastes "
                        "(depends on alarm/recipe/subscreen/DB/runtime configuration); "
                        "pass --reject-unsafe-widgets or allow_unsafe_widgets=False to block rebuilds."
                        + (f" {note}" if note else "")
                    ),
                )
            )
        # Native-template widgets compile navigation/popup actions through the
        # shared header event table (compiler._compile_widget_actions), so there
        # is no NATIVE_WIDGET_EVENTS_IGNORED warning anymore.

        x1, y1, x2, y2 = _widget_bbox(w, catalog)
        bw, bh = x2 - x1, y2 - y1

        if w.type != "line" and (bw <= 0 or bh <= 0):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="NON_POSITIVE_SIZE",
                    widget=label,
                    message=f"Widget {label!r} must have positive width and height (got {bw}x{bh}).",
                )
            )

        if any(p is not None and p < 0 for p in (w.padding_x, w.padding_left, w.padding_right)):
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_PADDING",
                    widget=label,
                    message=f"Horizontal padding on {label!r} must be non-negative.",
                )
            )
        else:
            pad_l = w.padding_left if w.padding_left is not None else (w.padding_x or 0)
            pad_r = w.padding_right if w.padding_right is not None else (w.padding_x or 0)
            if w.type != "line" and (pad_l > 0 or pad_r > 0) and (pad_l + pad_r) >= bw:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="INVALID_PADDING",
                        widget=label,
                        message=(
                            f"Horizontal padding ({pad_l}+{pad_r}) on {label!r} must be smaller "
                            f"than widget width ({bw:g})."
                        ),
                    )
                )

        if w.border_style is not None and w.border_style.strip().lower() not in VALID_BORDER_STYLES:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_BORDER_STYLE",
                    widget=label,
                    message=(
                        f"Unsupported border_style={w.border_style!r} on {label!r} "
                        f"(expected one of {sorted(VALID_BORDER_STYLES)})."
                    ),
                )
            )

        if w.type == "datetime":
            if w.show_date is False and w.show_time is False and w.show_weekday is not True:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="INVALID_DATETIME_DISPLAY",
                        widget=label,
                        message=(
                            f"DateTime widget {label!r} cannot disable date, time, and weekday simultaneously."
                        ),
                    )
                )
        if w.date_format is not None and not w.date_format.strip():
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_DATETIME_FORMAT",
                    widget=label,
                    message=f"date_format on {label!r} cannot be blank.",
                )
            )
        if w.time_format is not None and not w.time_format.strip():
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_DATETIME_FORMAT",
                    widget=label,
                    message=f"time_format on {label!r} cannot be blank.",
                )
            )

        if w.orientation is not None and w.orientation.strip().lower() not in VALID_ORIENTATIONS:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_ORIENTATION",
                    widget=label,
                    message=(
                        f"Unsupported orientation={w.orientation!r} on {label!r} "
                        f"(expected one of {sorted(VALID_ORIENTATIONS)})."
                    ),
                )
            )
        if w.min_value is not None and w.max_value is not None and w.min_value >= w.max_value:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_RANGE",
                    widget=label,
                    message=(
                        f"Range on {label!r} requires min_value < max_value "
                        f"(got {w.min_value} >= {w.max_value})."
                    ),
                )
            )
        if w.value is not None and (
            w.min_value is not None or w.max_value is not None or w.type == "progress_bar"
        ):
            lo = (
                w.min_value
                if w.min_value is not None
                else (0.0 if w.type == "progress_bar" and w.max_value is None else None)
            )
            hi = (
                w.max_value
                if w.max_value is not None
                else (100.0 if w.type == "progress_bar" and w.min_value is None else None)
            )
            if (lo is not None and w.value < lo) or (hi is not None and w.value > hi):
                warnings.append(
                    ValidationIssue(
                        severity="warning",
                        code="VALUE_OUT_OF_RANGE",
                        widget=label,
                        message=(
                            f"Value {w.value} on {label!r} falls outside range "
                            f"[{lo if lo is not None else '-inf'}, {hi if hi is not None else '+inf'}]."
                        ),
                    )
                )

        # Bounds check
        if x2 <= 0 or y2 <= 0 or x1 >= spec.canvas.width or y1 >= spec.canvas.height:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="OUT_OF_CANVAS",
                    widget=label,
                    message=(
                        f"Widget {label!r} ({x1},{y1},{x2},{y2}) is completely outside canvas "
                        f"{spec.canvas.width}x{spec.canvas.height}."
                    ),
                )
            )
        elif x1 < 0 or y1 < 0 or x2 > spec.canvas.width or y2 > spec.canvas.height:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="PARTIALLY_OUT_OF_CANVAS",
                    widget=label,
                    message=(
                        f"Widget {label!r} ({x1},{y1},{x2},{y2}) extends past canvas "
                        f"{spec.canvas.width}x{spec.canvas.height}."
                    ),
                )
            )

        # Industrial touch-target ergonomics check
        if w.type in ("button", "bit_button", "word_button") and (bw < 40 or bh < 36):
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="SMALL_TOUCH_TARGET",
                    widget=label,
                    message=(
                        f"Interactive button {label!r} is {bw:.0f}x{bh:.0f}px; "
                        "recommend at least 44x40px for industrial HMI touchscreens."
                    ),
                )
            )

        # QSS sanity check
        if w.qss:
            if w.qss.count("{") != w.qss.count("}"):
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="INVALID_QSS_BRACES",
                        widget=label,
                        message=f"Unbalanced braces in custom QSS for {label!r}.",
                    )
                )
            lower_qss = w.qss.lower()
            for bad in UNSUPPORTED_QSS_TOKENS:
                if bad in lower_qss:
                    warnings.append(
                        ValidationIssue(
                            severity="warning",
                            code="UNSUPPORTED_QSS_PROPERTY",
                            widget=label,
                            message=f"Qt QSS does not support CSS property {bad!r} (in {label!r}).",
                        )
                    )

        # High-level DSL extra shorthands always validate (independent of profile catalog).
        handled_shorthands: set[str] = set()
        for extra_key, extra_value in w.extra.items():
            if _validate_widget_extra_shorthand(w, label, extra_key, extra_value, errors):
                handled_shorthands.add(extra_key)

        # Declared-property checks for the raw `extra` channel. The schema comes from
        # the moc metadata recovered out of the ITP binaries, so it knows properties
        # that no captured clipboard sample has ever contained.
        widget_meta = catalog.get(w.type, {})
        declared_props: dict[str, Any] = widget_meta.get("properties") or {}
        enum_tables: dict[str, dict[str, int]] = widget_meta.get("enums") or {}
        if declared_props:
            for extra_key, extra_value in w.extra.items():
                if extra_key in handled_shorthands:
                    continue
                prop_spec = declared_props.get(extra_key)
                if prop_spec is None:
                    if extra_key not in ENVELOPE_PROPERTY_KEYS:
                        warnings.append(
                            ValidationIssue(
                                severity="warning",
                                code="UNKNOWN_PROPERTY",
                                widget=label,
                                message=(
                                    f"Property {extra_key!r} is not declared by "
                                    f"{widget_meta.get('class_name')!r} ({label!r}); "
                                    "ITP will not serialize it."
                                ),
                            )
                        )
                    continue
                enum_name = prop_spec.get("enum")
                if enum_name:
                    enum_values = enum_tables.get(enum_name)
                    if isinstance(extra_value, str):
                        if enum_values and extra_value not in enum_values:
                            errors.append(
                                ValidationIssue(
                                    severity="error",
                                    code="UNKNOWN_ENUM_VALUE",
                                    widget=label,
                                    message=(
                                        f"Property {extra_key!r} on {label!r} expects one of "
                                        f"{sorted(enum_values)} (got {extra_value!r})."
                                    ),
                                )
                            )
                    elif (
                        isinstance(extra_value, int)
                        and not isinstance(extra_value, bool)
                        and enum_values
                        and extra_value not in enum_values.values()
                    ):
                        warnings.append(
                            ValidationIssue(
                                severity="warning",
                                code="ENUM_VALUE_OUT_OF_RANGE",
                                widget=label,
                                message=(
                                    f"Property {extra_key!r} on {label!r} got {extra_value}, "
                                    f"which is not a declared {enum_name} value "
                                    f"{sorted(enum_values.values())}."
                                ),
                            )
                        )
                    continue
                expected_value = _property_type_mismatch(prop_spec.get("type"), extra_value)
                if expected_value:
                    errors.append(
                        ValidationIssue(
                            severity="error",
                            code="PROPERTY_TYPE_MISMATCH",
                            widget=label,
                            message=(
                                f"Property {extra_key!r} on {label!r} is declared as "
                                f"{prop_spec.get('type')!r} and expects {expected_value} "
                                f"(got {type(extra_value).__name__})."
                            ),
                        )
                    )

        if w.nav_mode not in VALID_NAV_MODES:
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_NAV_MODE",
                    widget=label,
                    message=f"Unsupported nav_mode={w.nav_mode!r} (expected 'auto', 'event', or 'bit_button').",
                )
            )
        elif w.nav_mode == "bit_button" and w.type != "bit_button":
            errors.append(
                ValidationIssue(
                    severity="error",
                    code="NAV_MODE_INCOMPATIBLE",
                    widget=label,
                    message=f"nav_mode='bit_button' requires widget type='bit_button' (got {w.type!r}).",
                )
            )

        has_nav_or_events = bool(iter_widget_actions(w)) or bool(w.events)
        if has_nav_or_events and w.type in CONTAINER_TYPES:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="NAV_ON_NON_INTERACTIVE",
                    widget=label,
                    message=f"Navigation/events configured on non-interactive container {label!r} ({w.type}).",
                )
            )

        for ev in w.events:
            _validate_event_spec(ev, label, errors, known_tags=known_tags)

        for _trig, act in iter_widget_actions(w):
            if act.type == "navigate":
                if act.target_screen is None and act.screen_id is None:
                    errors.append(
                        ValidationIssue(
                            severity="error",
                            code="NAV_MISSING_TARGET",
                            widget=label,
                            message=f"Navigate action on {label!r} requires 'target_screen' or 'screen_id'.",
                        )
                    )
                    continue
                if known_screens is not None:
                    candidates = _target_candidates(act.target_screen, act.screen_id)
                    if not any(c in known_screens for c in candidates):
                        errors.append(
                            ValidationIssue(
                                severity="error",
                                code="BROKEN_NAV_TARGET",
                                widget=label,
                                message=(
                                    f"Navigation target {act.target_screen or act.screen_id!r} on {label!r} "
                                    "does not match any screen in project or known screens."
                                ),
                            )
                        )
            elif act.type in ("open_popup", "close_popup"):
                if act.target_screen is None and act.screen_id is None:
                    errors.append(
                        ValidationIssue(
                            severity="error",
                            code="POPUP_MISSING_TARGET",
                            widget=label,
                            message=f"Popup action {act.type!r} on {label!r} requires 'target_screen' or 'screen_id'.",
                        )
                    )
                    continue
                if act.type == "close_popup" and act.target_screen == "self" and spec.screen_kind == "popup":
                    continue
                if known_popups is not None:
                    candidates = _target_candidates(act.target_screen, act.screen_id)
                    if not any(c in known_popups for c in candidates):
                        errors.append(
                            ValidationIssue(
                                severity="error",
                                code="BROKEN_POPUP_TARGET",
                                widget=label,
                                message=(
                                    f"Popup target {act.target_screen or act.screen_id!r} on {label!r} "
                                    "does not match any popup screen in project or known popups."
                                ),
                            )
                        )

        if w.type in INTERACTIVE_TYPES and w.type not in CONTAINER_TYPES:
            box = (x1, y1, x2, y2)
            for prev_label, prev_box in interactive_boxes:
                if _boxes_overlap(box, prev_box):
                    warnings.append(
                        ValidationIssue(
                            severity="warning",
                            code="INTERACTIVE_OVERLAP",
                            widget=label,
                            message=f"Interactive widget {label!r} overlaps with {prev_label!r}.",
                        )
                    )
            interactive_boxes.append((label, box))

    _validate_group_specs(spec, errors, warnings)

    return ValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)


def _target_candidates(target_screen: str | None, screen_id: int | None) -> list[str]:
    candidates: list[str] = []
    if target_screen is not None:
        candidates.append(target_screen)
        if target_screen.isdigit():
            candidates.append(str(int(target_screen)))
            candidates.append(f"{int(target_screen):05d}")
    if screen_id is not None:
        candidates.append(str(int(screen_id)))
        candidates.append(f"{int(screen_id):05d}")
    return candidates


def _navigation_target_key(
    act: ActionSpec, alias_to_key: dict[str, str]
) -> str | None:
    """Resolve a navigate action to the canonical screen key, or ``None``."""

    if normalize_action_type(act.type) != "navigate":
        return None
    if act.target_screen and act.target_screen in alias_to_key:
        return alias_to_key[act.target_screen]
    if act.screen_id is not None:
        return alias_to_key.get(str(int(act.screen_id))) or alias_to_key.get(
            f"{int(act.screen_id):05d}"
        )
    return None


# ---------------------------------------------------------------------------
# M1 engineering-data validation (connections / tags / alarms / widget tags)
# ---------------------------------------------------------------------------

_IPV4_PATTERN = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")
_VALID_SERIAL_INTERFACES = frozenset({"COM1", "COM2", "COM3"})
_CONNECTION_PARAM_RANGES: dict[str, tuple[int, int]] = {
    "readCount": (1, 120),
    "writeCount": (1, 120),
    "interval": (0, 512),
    "unitId": (1, 255),
    "responseDelay": (0, 1000),
    "resendCounts": (0, 10),
    "commDelay": (0, 1000),
}

#: Serial-port settings carried in ``ConnectionSpec.params`` and written into
#: the vendor ``PhysicalDevices.Properties`` blob for COM1/COM2/COM3.
_SERIAL_PARITY_VALUES = frozenset({"None", "Even", "Odd"})
_SERIAL_MODE_VALUES = frozenset({"RS232", "RS485", "RS422"})
_SERIAL_PARAM_KEYS = frozenset(
    {"baudRate", "dataBits", "stopBits", "parity", "mode", "modes", "maxCapacity"}
)

#: Widget kinds whose primary variable must be numeric (a String binding is a
#: type error).  Native class spellings are accepted alongside DSL kinds.
_NUMERIC_TAG_WIDGETS = frozenset(
    {
        "number_field",
        "numberiofield",
        "gauge",
        "meter",
        "bar",
        "progress_bar",
        "progressbaritem",
        "slider",
        "round_progress_bar",
        "roundprogressbaritem",
        "ino_meter",
        "inometer",
        "knob",
    }
)

#: ``StringIOField`` can only display/edit a String variable.
_STRING_TAG_WIDGETS = frozenset({"string_field", "stringiofield"})


def _is_valid_ipv4(value: str) -> bool:
    match = _IPV4_PATTERN.fullmatch(value or "")
    if match is None:
        return False
    return all(int(group) <= 255 for group in match.groups())


def _engineering_issue(
    errors: list[ValidationIssue], code: str, message: str, *, widget: str | None = None
) -> None:
    errors.append(
        ValidationIssue(severity="error", code=code, widget=widget, message=message)
    )


def _validate_engineering_data(
    project: ProjectSpec, errors: list[ValidationIssue]
) -> None:
    """Validate connections, tags, alarms, and widget tag bindings (M1)."""

    connections = list(getattr(project, "connections", ()) or ())
    tags = list(getattr(project, "tags", ()) or ())
    alarm_classes = list(getattr(project, "alarm_classes", ()) or ())
    alarms = list(getattr(project, "alarms", ()) or ())

    connection_names: dict[str, int] = {}
    connection_drivers: dict[str, str] = {}
    raw_connections: set[str] = set()
    for index, conn in enumerate(connections):
        name = getattr(conn, "name", "")
        label = f"connections[{index}]"
        if not isinstance(name, str) or not name.strip():
            _engineering_issue(
                errors, "INVALID_CONNECTION_NAME",
                f"Connection at {label} requires a non-empty 'name'.",
                widget=label,
            )
            continue
        name = name.strip()
        if name in connection_names:
            _engineering_issue(
                errors, "DUPLICATE_CONNECTION_NAME",
                f"Duplicate connection name {name!r} (also at "
                f"connections[{connection_names[name]}]).",
                widget=name,
            )
            continue
        connection_names[name] = index
        driver_mode = getattr(conn, "driver_mode", "vendor")
        raw_mode = isinstance(driver_mode, str) and driver_mode.strip().lower() == "raw"
        raw_driver = getattr(conn, "driver", None)
        if raw_mode:
            # Explicit passthrough opt-in: keep the vendor driver string as-is
            # and skip the 18-driver whitelist / address-family checks.
            if not isinstance(raw_driver, str) or not raw_driver.strip():
                _engineering_issue(
                    errors, "INVALID_CONNECTION_DRIVER",
                    f"Raw connection {name!r} requires a non-empty 'driver'.",
                    widget=name,
                )
                continue
            driver = raw_driver.strip()
            raw_connections.add(name)
        else:
            driver = normalize_connection_driver(raw_driver)
            if driver is None:
                supported = ", ".join(sorted(SUPPORTED_CONNECTION_DRIVERS))
                _engineering_issue(
                    errors, "UNSUPPORTED_CONNECTION_DRIVER",
                    f"Connection {name!r} has unsupported driver "
                    f"{raw_driver!r} (supported: {supported}; pass "
                    "driver_mode='raw' for a passthrough driver).",
                    widget=name,
                )
                continue
        connection_drivers[name] = driver
        interface = getattr(conn, "interface", None)
        if not raw_mode and driver in ETHERNET_CONNECTION_DRIVERS:
            ip = getattr(conn, "ip", None)
            if not isinstance(ip, str) or not _is_valid_ipv4(ip):
                _engineering_issue(
                    errors, "INVALID_CONNECTION_IP",
                    f"Ethernet connection {name!r} requires an IPv4 'ip' "
                    f"(got {ip!r}).",
                    widget=name,
                )
            if interface is not None and (
                not isinstance(interface, str)
                or interface.strip().lower() != "ethernet"
            ):
                _engineering_issue(
                    errors, "INVALID_CONNECTION_INTERFACE",
                    f"Ethernet connection {name!r} requires interface "
                    f"'Ethernet' (got {interface!r}).",
                    widget=name,
                )
            port = getattr(conn, "port", None)
            if port is not None and (
                isinstance(port, bool) or not isinstance(port, int)
                or not 1 <= port <= 65535
            ):
                _engineering_issue(
                    errors, "INVALID_CONNECTION_PORT",
                    f"Connection {name!r} port must be in 1..65535 (got {port!r}).",
                    widget=name,
                )
        elif not raw_mode and driver in SERIAL_CONNECTION_DRIVERS:
            resolved_interface = (
                interface.strip().upper()
                if isinstance(interface, str) and interface.strip()
                else "COM1"
            )
            if resolved_interface not in _VALID_SERIAL_INTERFACES:
                _engineering_issue(
                    errors, "INVALID_CONNECTION_INTERFACE",
                    f"Serial connection {name!r} requires one of "
                    f"{sorted(_VALID_SERIAL_INTERFACES)} (got {interface!r}).",
                    widget=name,
                )
            ip = getattr(conn, "ip", None)
            if ip:
                _engineering_issue(
                    errors, "INVALID_CONNECTION_IP",
                    f"Serial connection {name!r} cannot carry an 'ip' "
                    f"(got {ip!r}).",
                    widget=name,
                )
        station = getattr(conn, "station", None)
        if station is not None and (
            isinstance(station, bool) or not isinstance(station, int)
            or not 1 <= station <= 255
        ):
            _engineering_issue(
                errors, "INVALID_CONNECTION_STATION",
                f"Connection {name!r} station must be in 1..255 (got {station!r}).",
                widget=name,
            )
        timeout_ms = getattr(conn, "timeout_ms", None)
        if timeout_ms is not None and (
            isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int)
            or not 1 <= timeout_ms <= 60_000
        ):
            _engineering_issue(
                errors, "INVALID_CONNECTION_TIMEOUT",
                f"Connection {name!r} timeout_ms must be in 1..60000 "
                f"(got {timeout_ms!r}).",
                widget=name,
            )
        params = getattr(conn, "params", None) or {}
        if not isinstance(params, dict):
            _engineering_issue(
                errors, "INVALID_CONNECTION_PARAMS",
                f"Connection {name!r} 'params' must be an object.",
                widget=name,
            )
        else:
            for key, value in params.items():
                if key in _CONNECTION_PARAM_RANGES:
                    low, high = _CONNECTION_PARAM_RANGES[key]
                    if key in ("readCount", "writeCount"):
                        high = max(high, max_batch_count_for_driver(driver))
                    if (
                        isinstance(value, bool)
                        or not isinstance(value, int)
                        or not low <= value <= high
                    ):
                        _engineering_issue(
                            errors, "INVALID_CONNECTION_PARAM",
                            f"Connection {name!r} parameter {key!r} must be an "
                            f"integer in {low}..{high} (got {value!r}).",
                            widget=name,
                        )
                    continue
                if key not in _SERIAL_PARAM_KEYS:
                    _engineering_issue(
                        errors, "UNKNOWN_CONNECTION_PARAM",
                        f"Connection {name!r} has unknown parameter {key!r} "
                        f"(supported: "
                        f"{sorted(set(_CONNECTION_PARAM_RANGES) | _SERIAL_PARAM_KEYS)}"
                        ").",
                        widget=name,
                    )
                    continue
                if driver not in SERIAL_CONNECTION_DRIVERS:
                    _engineering_issue(
                        errors, "INAPPLICABLE_CONNECTION_PARAM",
                        f"Connection {name!r} parameter {key!r} only applies to "
                        "serial drivers.",
                        widget=name,
                    )
                    continue
                if key == "baudRate":
                    valid = (
                        not isinstance(value, bool)
                        and isinstance(value, int)
                        and 100 <= value <= 921_600
                    )
                elif key == "dataBits":
                    valid = value in (5, 6, 7, 8) or value in ("5", "6", "7", "8")
                elif key == "stopBits":
                    valid = value in (1, 2) or value in ("1", "1.5", "2")
                elif key == "maxCapacity":
                    valid = (
                        not isinstance(value, bool)
                        and isinstance(value, int)
                        and 1 <= value <= 32
                    )
                elif key == "parity":
                    valid = isinstance(value, str) and value in _SERIAL_PARITY_VALUES
                elif key == "mode":
                    valid = isinstance(value, str) and value in _SERIAL_MODE_VALUES
                else:  # modes
                    valid = (
                        isinstance(value, (list, tuple))
                        and bool(value)
                        and all(
                            isinstance(item, str) and item in _SERIAL_MODE_VALUES
                            for item in value
                        )
                    )
                if not valid:
                    _engineering_issue(
                        errors, "INVALID_CONNECTION_PARAM",
                        f"Connection {name!r} serial parameter {key!r} has an "
                        f"invalid value {value!r} (parity: "
                        f"{sorted(_SERIAL_PARITY_VALUES)}, modes: "
                        f"{sorted(_SERIAL_MODE_VALUES)}, dataBits 5..8, "
                        "stopBits 1/1.5/2, maxCapacity 1..32, "
                        "baudRate 100..921600).",
                        widget=name,
                    )

    tag_types: dict[str, str] = {}
    tag_is_external: dict[str, bool] = {}
    input_only_tags: set[str] = set()
    for index, tag in enumerate(tags):
        name = getattr(tag, "name", "")
        label = f"tags[{index}]"
        if not isinstance(name, str) or not name.strip():
            _engineering_issue(
                errors, "INVALID_TAG_NAME",
                f"Tag at {label} requires a non-empty 'name'.",
                widget=label,
            )
            continue
        name = name.strip()
        if name in tag_types:
            _engineering_issue(
                errors, "DUPLICATE_TAG_NAME",
                f"Duplicate tag name {name!r} at {label}.",
                widget=name,
            )
            continue
        data_type = normalize_tag_data_type(getattr(tag, "data_type", ""))
        if data_type is None:
            _engineering_issue(
                errors, "UNSUPPORTED_TAG_DATA_TYPE",
                f"Tag {name!r} has unsupported data_type "
                f"{getattr(tag, 'data_type', None)!r} "
                f"(supported: {', '.join(sorted(TAG_DATA_TYPES))}).",
                widget=name,
            )
            continue
        tag_types[name] = data_type
        connection = getattr(tag, "connection", None)
        tag_is_external[name] = bool(isinstance(connection, str) and connection.strip())
        address = getattr(tag, "address", None)
        if connection:
            if connection not in connection_names:
                _engineering_issue(
                    errors, "UNKNOWN_TAG_CONNECTION",
                    f"Tag {name!r} references undeclared connection "
                    f"{connection!r}.",
                    widget=name,
                )
            if not isinstance(address, str) or not address.strip():
                _engineering_issue(
                    errors, "TAG_ADDRESS_REQUIRED",
                    f"External tag {name!r} requires a non-empty 'address'.",
                    widget=name,
                )
            elif connection in connection_drivers and connection not in raw_connections:
                driver = connection_drivers[connection]
                addr_base = getattr(tag, "address_base", 10)
                try:
                    normalized = validate_and_normalize_plc_address(
                        driver,
                        data_type,
                        address,
                        address_base=addr_base if isinstance(addr_base, int) else 10,
                    )
                    if normalized.is_input_only:
                        input_only_tags.add(name)
                except PlcAddressError as exc:
                    _engineering_issue(
                        errors, "INVALID_TAG_ADDRESS",
                        f"Tag {name!r} ({connection} / {driver}): {exc}",
                        widget=name,
                    )
        length = getattr(tag, "length", None)
        if data_type == "String" and length is not None and (
            isinstance(length, bool) or not isinstance(length, int)
            or not 1 <= length <= 256
        ):
            _engineering_issue(
                errors, "INVALID_TAG_LENGTH",
                f"String tag {name!r} length must be in 1..256 (got {length!r}).",
                widget=name,
            )
        min_value = getattr(tag, "min_value", None)
        max_value = getattr(tag, "max_value", None)
        if min_value is not None and max_value is not None and min_value >= max_value:
            _engineering_issue(
                errors, "INVALID_TAG_RANGE",
                f"Tag {name!r} requires min_value < max_value "
                f"(got {min_value} >= {max_value}).",
                widget=name,
            )
        cycle = getattr(tag, "cycle", None)
        if isinstance(cycle, bool):
            _engineering_issue(
                errors, "INVALID_TAG_CYCLE",
                f"Tag {name!r} cycle must be an integer id or a cycle name.",
                widget=name,
            )
        elif isinstance(cycle, int) and cycle <= 0:
            _engineering_issue(
                errors, "INVALID_TAG_CYCLE",
                f"Tag {name!r} cycle id must be positive (got {cycle}).",
                widget=name,
            )
        elif isinstance(cycle, str) and not cycle.strip():
            _engineering_issue(
                errors, "INVALID_TAG_CYCLE",
                f"Tag {name!r} cycle name cannot be blank.",
                widget=name,
            )

    seen_alarm_classes: set[str] = set()
    builtin_class_lower = {name.lower() for name in ALARM_CLASS_NAMES}
    for index, cls_spec in enumerate(alarm_classes):
        label = f"alarm_classes[{index}]"
        cls_name = getattr(cls_spec, "name", "")
        if not isinstance(cls_name, str) or cls_name.strip().lower() not in builtin_class_lower:
            _engineering_issue(
                errors, "INVALID_ALARM_CLASS",
                f"Alarm class at {label} must be one of {list(ALARM_CLASS_NAMES)} "
                f"(got {cls_name!r}); user-defined alarm classes are not shown by ITP.",
                widget=label,
            )
            continue
        cls_key = cls_name.strip().lower()
        if cls_key in seen_alarm_classes:
            _engineering_issue(
                errors, "DUPLICATE_ALARM_CLASS",
                f"Duplicate alarm class {cls_name!r} at {label}.",
                widget=label,
            )
            continue
        seen_alarm_classes.add(cls_key)
        disp_val = getattr(cls_spec, "display_name", None)
        if disp_val is not None and (
            not isinstance(disp_val, str) or not disp_val.strip() or len(disp_val) > 32
        ):
            _engineering_issue(
                errors, "INVALID_ALARM_CLASS_TEXT",
                f"Alarm class {cls_name!r} display_name must be 1..32 characters (got {disp_val!r}).",
                widget=label,
            )
        ack_val = getattr(cls_spec, "acknowledgment", None)
        for color_attr in ("c_color", "cd_color", "ca_color", "cda_color"):
            cval = getattr(cls_spec, color_attr, None)
            if cval is not None and (
                not isinstance(cval, str) or not re.match(r"^#[0-9A-Fa-f]{6}$", cval.strip())
            ):
                _engineering_issue(
                    errors, "INVALID_ALARM_CLASS_COLOR",
                    f"Alarm class {cls_name!r} {color_attr} must be '#RRGGBB' (got {cval!r}).",
                    widget=label,
                )
        for text_attr in ("c_text", "d_text", "a_text"):
            tval = getattr(cls_spec, text_attr, None)
            if tval is not None and (
                not isinstance(tval, str) or not tval.strip() or len(tval) > 16
            ):
                _engineering_issue(
                    errors, "INVALID_ALARM_CLASS_TEXT",
                    f"Alarm class {cls_name!r} {text_attr} must be 1..16 characters (got {tval!r}).",
                    widget=label,
                )
        if ack_val is False and any(
            getattr(cls_spec, attr, None) is not None
            for attr in ("ca_color", "cda_color", "a_text")
        ):
            _engineering_issue(
                errors, "INVALID_ALARM_CLASS_ACK",
                f"Alarm class {cls_name!r}: ca_color/cda_color/a_text require acknowledgment=true.",
                widget=label,
            )

    _ACK_TAG_16BIT_TYPES = frozenset({"Word", "Int16", "UInt16"})

    for index, alarm in enumerate(alarms):
        kind = normalize_alarm_kind(getattr(alarm, "kind", ""))
        text = getattr(alarm, "text", "")
        label = f"alarms[{index}]"
        if kind is None:
            _engineering_issue(
                errors, "INVALID_ALARM_KIND",
                f"Alarm at {label} requires kind \"analog\" or \"discrete\" "
                f"(got {getattr(alarm, 'kind', None)!r}).",
                widget=label,
            )
            continue
        if not isinstance(text, str) or not text.strip():
            _engineering_issue(
                errors, "INVALID_ALARM_TEXT",
                f"Alarm at {label} requires a non-empty 'text'.",
                widget=label,
            )
        tag_name = getattr(alarm, "tag", "")
        if not isinstance(tag_name, str) or tag_name.strip() not in tag_types:
            _engineering_issue(
                errors, "UNKNOWN_ALARM_TAG",
                f"Alarm at {label} references undeclared tag {tag_name!r}.",
                widget=label,
            )
            continue
        tag_name = tag_name.strip()
        tag_type = tag_types[tag_name]
        limit_val = getattr(alarm, "limit", None)
        limit_tag = getattr(alarm, "limit_tag", None)
        hmi_ack_tag = getattr(alarm, "hmi_ack_tag", None)
        hmi_ack_bit = getattr(alarm, "hmi_ack_bit", None)
        plc_ack_tag = getattr(alarm, "plc_ack_tag", None)
        plc_ack_bit = getattr(alarm, "plc_ack_bit", None)

        if kind == "analog":
            if limit_val is not None and limit_tag is not None:
                _engineering_issue(
                    errors, "ALARM_LIMIT_CONFLICT",
                    f"Analog alarm at {label} cannot specify both 'limit' and 'limit_tag'.",
                    widget=label,
                )
            elif limit_tag is not None:
                if not isinstance(limit_tag, str) or limit_tag.strip() not in tag_types:
                    _engineering_issue(
                        errors, "UNKNOWN_ALARM_LIMIT_TAG",
                        f"Analog alarm at {label} references undeclared limit_tag {limit_tag!r}.",
                        widget=label,
                    )
                elif tag_types[limit_tag.strip()] not in NUMERIC_TAG_DATA_TYPES:
                    _engineering_issue(
                        errors, "ALARM_TAG_TYPE_MISMATCH",
                        f"Analog alarm at {label} limit_tag must be numeric; "
                        f"{limit_tag!r} is {tag_types[limit_tag.strip()]}.",
                        widget=label,
                    )
            elif limit_val is None:
                _engineering_issue(
                    errors, "ALARM_LIMIT_REQUIRED",
                    f"Analog alarm at {label} requires a numeric 'limit' or variable 'limit_tag'.",
                    widget=label,
                )
            if any(x is not None for x in (hmi_ack_tag, hmi_ack_bit, plc_ack_tag, plc_ack_bit)):
                _engineering_issue(
                    errors, "INVALID_ALARM_ACK_BINDING",
                    f"Analog alarm at {label} does not support hmi_ack_tag/plc_ack_tag.",
                    widget=label,
                )
            if tag_type not in NUMERIC_TAG_DATA_TYPES:
                _engineering_issue(
                    errors, "ALARM_TAG_TYPE_MISMATCH",
                    f"Analog alarm at {label} must bind a numeric tag; "
                    f"{tag_name!r} is {tag_type}.",
                    widget=label,
                )
            limit_mode = getattr(alarm, "limit_mode", "high")
            if limit_mode not in ALARM_LIMIT_MODES:
                _engineering_issue(
                    errors, "INVALID_ALARM_LIMIT_MODE",
                    f"Analog alarm at {label} limit_mode must be 'high' or "
                    f"'low' (got {limit_mode!r}).",
                    widget=label,
                )
        else:
            if limit_tag is not None:
                _engineering_issue(
                    errors, "INVALID_ALARM_LIMIT_TAG",
                    f"Discrete alarm at {label} does not support 'limit_tag'.",
                    widget=label,
                )
            if tag_type == "String":
                _engineering_issue(
                    errors, "ALARM_TAG_TYPE_MISMATCH",
                    f"Discrete alarm at {label} cannot bind String tag "
                    f"{tag_name!r}.",
                    widget=label,
                )
            trigger_bit = getattr(alarm, "trigger_bit", 0)
            if (
                isinstance(trigger_bit, bool)
                or not isinstance(trigger_bit, int)
                or not 0 <= trigger_bit <= 15
            ):
                _engineering_issue(
                    errors, "INVALID_ALARM_TRIGGER_BIT",
                    f"Discrete alarm at {label} trigger_bit must be in 0..15 "
                    f"(got {trigger_bit!r}).",
                    widget=label,
                )
            elif tag_type == "Bit" and trigger_bit != 0:
                _engineering_issue(
                    errors, "INVALID_ALARM_TRIGGER_BIT",
                    f"Discrete alarm at {label} binds Bit tag {tag_name!r} "
                    f"and must use trigger_bit 0 (got {trigger_bit}).",
                    widget=label,
                )
            for pair_name, ack_t, ack_b in (
                ("hmi_ack", hmi_ack_tag, hmi_ack_bit),
                ("plc_ack", plc_ack_tag, plc_ack_bit),
            ):
                if (ack_t is None) != (ack_b is None):
                    _engineering_issue(
                        errors, "INVALID_ALARM_ACK_BINDING",
                        f"Discrete alarm at {label}: {pair_name}_tag and {pair_name}_bit must be specified together.",
                        widget=label,
                    )
                elif ack_t is not None:
                    if isinstance(ack_b, bool) or not isinstance(ack_b, int) or not 0 <= ack_b <= 15:
                        _engineering_issue(
                            errors, "INVALID_ALARM_ACK_BIT",
                            f"Discrete alarm at {label} {pair_name}_bit must be in 0..15 (got {ack_b!r}).",
                            widget=label,
                        )
                    if not isinstance(ack_t, str) or ack_t.strip() not in tag_types:
                        _engineering_issue(
                            errors, "UNKNOWN_ALARM_ACK_TAG",
                            f"Discrete alarm at {label} references undeclared {pair_name}_tag {ack_t!r}.",
                            widget=label,
                        )
                    elif tag_types[ack_t.strip()] not in _ACK_TAG_16BIT_TYPES:
                        _engineering_issue(
                            errors, "ALARM_TAG_TYPE_MISMATCH",
                            f"Discrete alarm at {label} {pair_name}_tag must be a 16-bit integer tag "
                            f"(Word/Int16/UInt16); {ack_t!r} is {tag_types[ack_t.strip()]}.",
                            widget=label,
                        )
                    if pair_name == "plc_ack":
                        if isinstance(ack_t, str) and ack_t.strip() != tag_name:
                            _engineering_issue(
                                errors, "INVALID_ALARM_ACK_BINDING",
                                f"Discrete alarm at {label}: plc_ack_tag must match trigger tag {tag_name!r} (vendor rule).",
                                widget=label,
                            )
                        if ack_b == trigger_bit:
                            _engineering_issue(
                                errors, "INVALID_ALARM_ACK_BIT",
                                f"Discrete alarm at {label}: plc_ack_bit must differ from trigger_bit ({trigger_bit}).",
                                widget=label,
                            )
                    if not tag_is_external.get(tag_name, False):
                        _engineering_issue(
                            errors, "INVALID_ALARM_ACK_BINDING",
                            f"Discrete alarm at {label}: hmi_ack_tag/plc_ack_tag require an external PLC trigger tag (with 'connection').",
                            widget=label,
                        )
        alarm_class = getattr(alarm, "alarm_class", "Errors")
        if (
            not isinstance(alarm_class, str)
            or alarm_class.strip().lower()
            not in {name.lower() for name in ALARM_CLASS_NAMES}
        ):
            _engineering_issue(
                errors, "INVALID_ALARM_CLASS",
                f"Alarm at {label} class must be one of "
                f"{list(ALARM_CLASS_NAMES)} (got {alarm_class!r}).",
                widget=label,
            )
        number = getattr(alarm, "number", None)
        if number is not None and (
            isinstance(number, bool) or not isinstance(number, int) or number <= 0
        ):
            _engineering_issue(
                errors, "INVALID_ALARM_NUMBER",
                f"Alarm at {label} number must be a positive integer "
                f"(got {number!r}).",
                widget=label,
            )
        delay = getattr(alarm, "delay", 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            _engineering_issue(
                errors, "INVALID_ALARM_DELAY",
                f"Alarm at {label} delay must be a non-negative integer "
                f"(got {delay!r}).",
                widget=label,
            )

    _WRITE_ACTION_TYPES = frozenset(
        {
            SET_BIT_ACTION_TYPE,
            RESET_BIT_ACTION_TYPE,
            "invert_bit",
            SET_VALUE_ACTION_TYPE,
            INCREASE_VALUE_ACTION_TYPE,
            DECREASE_VALUE_ACTION_TYPE,
            SET_BIT_IN_TAG_ACTION_TYPE,
            INVERT_BIT_IN_TAG_ACTION_TYPE,
        }
    )

    for screen in _iter_project_screens(project):
        screen_label = str(
            getattr(screen, "resolved_key", None)
            or getattr(screen, "screen_name", "<screen>")
        )
        for widget_index, widget in enumerate(getattr(screen, "widgets", ()) or ()):
            widget_label = (
                f"{screen_label}.{getattr(widget, 'name', None) or f'widgets[{widget_index}]'}"
            )
            widget_kind = str(getattr(widget, "type", "")).strip().lower()

            # Dynamic visibility validation (WidgetItemAnimation / ShapeItemAnimation).
            vis = getattr(widget, "visibility", None)
            if vis is not None:
                if not isinstance(vis, dict):
                    _engineering_issue(
                        errors, "INVALID_VISIBILITY_SPEC",
                        f"Widget {widget_label!r} 'visibility' must be an object.",
                        widget=widget_label,
                    )
                else:
                    v_tag = vis.get("tag")
                    v_tag_id = vis.get("tag_id")
                    if v_tag is not None:
                        if not isinstance(v_tag, str) or not v_tag.strip():
                            _engineering_issue(
                                errors, "INVALID_VISIBILITY_SPEC",
                                f"Widget {widget_label!r} visibility.tag must be a non-empty string.",
                                widget=widget_label,
                            )
                        elif v_tag.strip() not in tag_types:
                            _engineering_issue(
                                errors, "UNKNOWN_VISIBILITY_TAG",
                                f"Widget {widget_label!r} visibility binds undeclared tag {v_tag!r}.",
                                widget=widget_label,
                            )
                    elif v_tag_id is None or isinstance(v_tag_id, bool) or not isinstance(v_tag_id, int):
                        _engineering_issue(
                            errors, "INVALID_VISIBILITY_SPEC",
                            f"Widget {widget_label!r} visibility requires 'tag' (name) or integer 'tag_id'.",
                            widget=widget_label,
                        )
                    v_min = vis.get("min", 1)
                    v_max = vis.get("max", 1)
                    if (
                        isinstance(v_min, bool)
                        or not isinstance(v_min, int)
                        or isinstance(v_max, bool)
                        or not isinstance(v_max, int)
                    ):
                        _engineering_issue(
                            errors, "INVALID_VISIBILITY_SPEC",
                            f"Widget {widget_label!r} visibility 'min' and 'max' must be integers.",
                            widget=widget_label,
                        )
                    elif v_min > v_max:
                        _engineering_issue(
                            errors, "INVALID_VISIBILITY_SPEC",
                            f"Widget {widget_label!r} visibility requires min <= max (got {v_min} > {v_max}).",
                            widget=widget_label,
                        )
                    v_inv = vis.get("inverted", False)
                    if not isinstance(v_inv, bool):
                        _engineering_issue(
                            errors, "INVALID_VISIBILITY_SPEC",
                            f"Widget {widget_label!r} visibility 'inverted' must be a boolean.",
                            widget=widget_label,
                        )

            # Check write actions targeting read-only PLC input tags.
            if input_only_tags:
                for _trig, act in iter_widget_actions(widget):
                    if act.type in _WRITE_ACTION_TYPES and isinstance(act.params, dict):
                        target_tag = act.params.get("tag")
                        if isinstance(target_tag, str) and target_tag in input_only_tags:
                            _engineering_issue(
                                errors, "READONLY_PLC_INPUT_WRITE",
                                f"Widget {widget_label!r} action {act.type!r} cannot write to "
                                f"read-only PLC input tag {target_tag!r}.",
                                widget=widget_label,
                            )

            # PieChart empirically rejects signed integer/Bit/String tags in InoTouchPad compiler.
            if widget_kind == "pie_chart":
                extra_map = getattr(widget, "extra", None) or {}
                pie_chs = extra_map.get("pie_channels") if isinstance(extra_map, dict) else None
                if isinstance(pie_chs, list):
                    _PIE_ALLOWED_TYPES = frozenset({"UInt8", "UInt16", "UInt32", "Float", "Double"})
                    for ch_idx, ch in enumerate(pie_chs):
                        if not isinstance(ch, dict):
                            continue
                        ptag = ch.get("tag")
                        if isinstance(ptag, str) and ptag.strip():
                            ptag_clean = ptag.strip()
                            if ptag_clean not in tag_types:
                                _engineering_issue(
                                    errors, "UNKNOWN_WIDGET_TAG",
                                    f"PieChart {widget_label!r} pie_channels[{ch_idx}] references "
                                    f"undeclared tag {ptag_clean!r}.",
                                    widget=widget_label,
                                )
                            elif tag_types[ptag_clean] not in _PIE_ALLOWED_TYPES:
                                _engineering_issue(
                                    errors, "PIECHART_TAG_TYPE_MISMATCH",
                                    f"PieChart {widget_label!r} pie_channels[{ch_idx}] binds {tag_types[ptag_clean]} "
                                    f"tag {ptag_clean!r}; InoTouchPad PieChart requires unsigned/float numeric tags "
                                    f"({', '.join(sorted(_PIE_ALLOWED_TYPES))}).",
                                    widget=widget_label,
                                )

            tag_name = getattr(widget, "tag", None)
            if not tag_name:
                continue
            if tag_name not in tag_types:
                _engineering_issue(
                    errors, "UNKNOWN_WIDGET_TAG",
                    f"Widget {widget_label!r} binds undeclared tag {tag_name!r}.",
                    widget=widget_label,
                )
                continue
            if tag_name in input_only_tags and widget_kind in ("bit_button", "word_button"):
                _engineering_issue(
                    errors, "READONLY_PLC_INPUT_WRITE",
                    f"Widget {widget_label!r} ({widget_kind}) cannot write to read-only PLC input tag {tag_name!r}.",
                    widget=widget_label,
                )
            tag_type = tag_types[tag_name]
            if widget_kind in _NUMERIC_TAG_WIDGETS and tag_type == "String":
                _engineering_issue(
                    errors, "WIDGET_TAG_TYPE_MISMATCH",
                    f"Widget {widget_label!r} ({widget_kind}) cannot bind String "
                    f"tag {tag_name!r}.",
                    widget=widget_label,
                )
            elif widget_kind in _STRING_TAG_WIDGETS and tag_type != "String":
                _engineering_issue(
                    errors, "WIDGET_TAG_TYPE_MISMATCH",
                    f"StringIOField widget {widget_label!r} requires a String "
                    f"tag ({tag_name!r} is {tag_type}).",
                    widget=widget_label,
                )

    # Validate optional project-level custom image assets.
    images = getattr(project, "images", ()) or ()
    seen_image_names: set[str] = set()
    for idx, asset in enumerate(images):
        label = f"images[{idx}]"
        if not isinstance(asset, dict):
            _engineering_issue(
                errors, "INVALID_IMAGE_ASSET",
                f"Image asset at {label} must be an object.",
                widget=label,
            )
            continue
        raw_name = asset.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            _engineering_issue(
                errors, "INVALID_IMAGE_ASSET",
                f"Image asset at {label} requires a non-empty 'name'.",
                widget=label,
            )
            continue
        clean_name = raw_name.strip()
        if "/" in clean_name or "\\" in clean_name or ".." in clean_name:
            _engineering_issue(
                errors, "INVALID_IMAGE_ASSET",
                f"Image asset {clean_name!r} must be a plain filename without directory separators.",
                widget=label,
            )
            continue
        if clean_name.lower() in seen_image_names:
            _engineering_issue(
                errors, "DUPLICATE_IMAGE_ASSET",
                f"Duplicate image asset name {clean_name!r} at {label}.",
                widget=label,
            )
            continue
        seen_image_names.add(clean_name.lower())
        has_path = isinstance(asset.get("path"), str) and bool(asset["path"].strip())
        has_b64 = isinstance(asset.get("base64"), str) and bool(asset["base64"].strip())
        if not has_path and not has_b64:
            _engineering_issue(
                errors, "INVALID_IMAGE_ASSET",
                f"Image asset {clean_name!r} requires either 'path' or 'base64'.",
                widget=label,
            )


def _iter_project_screens(project: ProjectSpec):
    for collection in (
        "templates",
        "popups",
        "screen_in_screens",
        "keyboards",
        "screens",
    ):
        for screen in getattr(project, collection, ()) or ():
            yield screen


def validate_project(
    project: ProjectSpec,
    *,
    manifest: ProfileManifest | None = None,
    catalog: dict[str, Any] | None = None,
    existing_screens: dict[str, Any] | None = None,
    existing_popups: dict[str, Any] | None = None,
    existing_templates: dict[str, Any] | None = None,
    existing_screen_in_screens: dict[str, Any] | None = None,
    existing_keyboards: dict[str, Any] | None = None,
) -> ValidationResult:
    """Validate a multi-screen ProjectSpec (all five screen kinds, links, reachability)."""
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    # M1 engineering data is project-level; validate it even when the project
    # has no screens so a hand-written spec still reports broken references.
    _validate_engineering_data(project, errors)

    if not project.screens:
        errors.append(
            ValidationIssue(
                severity="error",
                code="EMPTY_PROJECT",
                widget=None,
                message="ProjectSpec must contain at least one screen.",
            )
        )
        return ValidationResult(valid=False, errors=errors, warnings=warnings)

    def _collect_group(
        group: list[ScreenSpec],
        existing: dict[str, Any] | None,
        group_label: str,
    ) -> tuple[set[str], dict[str, str]]:
        seen_keys: set[str] = set()
        seen_ids: set[int] = set()
        known: set[str] = set(existing.keys()) if existing else set()
        alias_map: dict[str, str] = {}
        for scr in group:
            key = scr.resolved_key
            if key in seen_keys:
                errors.append(
                    ValidationIssue(
                        severity="error",
                        code="DUPLICATE_SCREEN_KEY",
                        widget=key,
                        message=f"Duplicate {group_label} key/name {key!r} in ProjectSpec.",
                    )
                )
            seen_keys.add(key)
            known.add(key)
            known.add(scr.screen_name)
            alias_map[key] = key
            alias_map.setdefault(scr.screen_name, key)
            if scr.screen_id is not None:
                sid = int(scr.screen_id)
                if sid in seen_ids:
                    errors.append(
                        ValidationIssue(
                            severity="error",
                            code="DUPLICATE_SCREEN_KEY",
                            widget=key,
                            message=f"Duplicate explicit {group_label} screen_id={sid} in ProjectSpec.",
                        )
                    )
                seen_ids.add(sid)
                for alias in (str(sid), f"{sid:05d}"):
                    known.add(alias)
                    alias_map.setdefault(alias, key)
        return known, alias_map

    known_templates, tpl_alias = _collect_group(project.templates, existing_templates, "template")
    known_popups, _popup_alias = _collect_group(project.popups, existing_popups, "popup")
    known_screens, alias_to_key = _collect_group(project.screens, existing_screens, "screen")
    known_sis, _sis_alias = _collect_group(
        project.screen_in_screens, existing_screen_in_screens, "screen_in_screen"
    )
    known_keyboards, _keyboard_alias = _collect_group(
        project.keyboards, existing_keyboards, "keyboard"
    )
    # Screen-in-screen and keyboard rows are valid navigation targets in the
    # sense that their keys/ids must be recognized, but they never contribute
    # to normal-screen reachability.

    if project.start_screen is not None and project.start_screen not in known_screens:
        errors.append(
            ValidationIssue(
                severity="error",
                code="UNKNOWN_START_SCREEN",
                widget=None,
                message=f"start_screen {project.start_screen!r} does not match any screen in ProjectSpec.",
            )
        )

    project_known_tags: set[str] = {
        str(getattr(t, "name", "")).strip()
        for t in (getattr(project, "tags", ()) or ())
        if isinstance(getattr(t, "name", None), str) and str(getattr(t, "name", "")).strip()
    }

    def _validate_member(scr: ScreenSpec) -> None:
        key = scr.resolved_key
        s_val = validate_screen(
            scr,
            manifest=manifest,
            catalog=catalog,
            known_screens=known_screens,
            known_popups=known_popups,
            known_templates=known_templates,
            known_tags=project_known_tags or None,
        )
        for err in s_val.errors:
            errors.append(
                ValidationIssue(
                    severity=err.severity,
                    code=err.code,
                    widget=f"{key}.{err.widget}" if err.widget else key,
                    message=err.message,
                )
            )
        for warn in s_val.warnings:
            warnings.append(
                ValidationIssue(
                    severity=warn.severity,
                    code=warn.code,
                    widget=f"{key}.{warn.widget}" if warn.widget else key,
                    message=warn.message,
                )
            )

    template_nav_edges: dict[str, set[str]] = {}
    for tpl in project.templates:
        _validate_member(tpl)
        edges: set[str] = set()
        actions = [
            act for w in tpl.widgets for _trig, act in iter_widget_actions(w)
        ] + [act for event in tpl.screen_events for act in event.actions]
        for act in actions:
            dst = _navigation_target_key(act, alias_to_key)
            if dst:
                edges.add(dst)
        template_nav_edges[tpl.resolved_key] = edges

    for pop in project.popups:
        _validate_member(pop)

    for sis in project.screen_in_screens:
        _validate_member(sis)

    for keyboard in project.keyboards:
        _validate_member(keyboard)

    adj: dict[str, set[str]] = {s.resolved_key: set() for s in project.screens}
    for scr in project.screens:
        key = scr.resolved_key
        _validate_member(scr)
        for template_name in scr.templates:
            tpl_key = tpl_alias.get(template_name)
            if tpl_key and tpl_key in template_nav_edges:
                adj[key].update(template_nav_edges[tpl_key])
        actions = [
            act for w in scr.widgets for _trig, act in iter_widget_actions(w)
        ] + [act for event in scr.screen_events for act in event.actions]
        for act in actions:
            dst = _navigation_target_key(act, alias_to_key)
            if dst:
                adj[key].add(dst)

    start_key = (
        alias_to_key.get(project.start_screen, project.screens[0].resolved_key)
        if project.start_screen is not None
        else project.screens[0].resolved_key
    )
    visited: set[str] = set()
    queue: deque[str] = deque([start_key])
    while queue:
        cur = queue.popleft()
        if cur in visited:
            continue
        visited.add(cur)
        for nxt in adj.get(cur, ()):
            if nxt not in visited:
                queue.append(nxt)

    for scr in project.screens:
        if scr.resolved_key not in visited:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="UNREACHABLE_SCREEN",
                    widget=scr.resolved_key,
                    message=(
                        f"Screen {scr.resolved_key!r} is unreachable from start screen {start_key!r}."
                    ),
                )
            )

    return ValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)
