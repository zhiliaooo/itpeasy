"""Compile widget and screen-level actions into ``Screen/copy`` header events.

Navigation, popup, native and semantic actions share one core so handwritten
and native-template widgets cannot drift apart.
"""

from __future__ import annotations

from itpeasy.dsl.actions import ActionParamsError, get_action_codec
from itpeasy.dsl.models import (
    ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    DECREASE_VALUE_ACTION_TYPE,
    DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    LOAD_DATA_RECORD_ACTION_TYPE,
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
    SET_RECIPE_TAGS_ACTION_TYPE,
    ActionSpec,
    EventSpec,
    WidgetSpec,
)
from itpeasy.dsl.validator import ValidationIssue, iter_widget_actions
from itpeasy.profiles.base import ScreenEvent
from itpeasy.qt.datastream import WidgetProperty

from .models import SIGNAL_MAP, resolve_screen_target


def _iter_widget_actions_with_signal(
    widget: WidgetSpec,
) -> list[tuple[str, ActionSpec, str | None]]:
    """Return ``(trigger, action, event_signal)`` pairs for one widget.

    ``iter_widget_actions`` flattens shorthand fields first and then every
    action of every explicit ``EventSpec``.  The trailing
    ``sum(len(ev.actions))`` items therefore map 1:1 to the explicit events,
    which lets the compiler recover the owning event's raw ``signal`` without
    duplicating the validator's normalization logic.  Shorthand actions have no
    owning event and keep ``None``.
    """
    items = iter_widget_actions(widget)
    if not items:
        return []
    event_action_count = sum(len(ev.actions) for ev in widget.events)
    shorthand_count = len(items) - event_action_count
    if shorthand_count < 0:
        raise RuntimeError(
            f"Action flattening is inconsistent for widget {widget.name!r}: "
            f"{len(items)} actions but {event_action_count} explicit event actions."
        )
    signals: list[str | None] = [None] * shorthand_count
    for event in widget.events:
        signals.extend([event.signal] * len(event.actions))
    if len(signals) != len(items):
        raise RuntimeError(
            f"Action flattening is inconsistent for widget {widget.name!r}: "
            f"{len(items)} actions but {len(signals)} signals."
        )
    return [(trigger, act, sig) for (trigger, act), sig in zip(items, signals)]


def _iter_screen_event_actions(
    events: list[EventSpec],
) -> list[tuple[str, ActionSpec, str | None]]:
    """Return ``(trigger, action, event_signal)`` pairs for screen-level events."""
    if not events:
        return []
    # Screen events have no shorthand fields; a proxy WidgetSpec reuses the
    # validator's exact action normalization so widget and screen events cannot
    # drift apart.
    proxy = WidgetSpec(type="text", x=0.0, y=0.0, events=events)
    items = iter_widget_actions(proxy)
    signals = [event.signal for event in events for _ in event.actions]
    if len(items) != len(signals):
        raise RuntimeError(
            f"Screen event flattening is inconsistent: {len(items)} actions "
            f"but {len(signals)} signals."
        )
    return [(trigger, act, sig) for (trigger, act), sig in zip(items, signals)]


def _resolve_action_signal(
    trigger: str, action: ActionSpec, event_signal: str | None
) -> str:
    """Resolve the raw event signal for one action without rewriting unknowns.

    Priority: action-level raw ``signal`` (exported function rows) > event-level
    raw ``signal`` (authored raw events) > the three-token trigger map.  An
    unknown trigger without any raw text is a hard error: silently falling back
    to ``pressed()`` would change the event semantics, and ``EventSpec.from_dict``
    lower-cases ``trigger`` so the trigger text cannot stand in for the exact
    native signal either.
    """
    if isinstance(action.signal, str) and action.signal.strip():
        return action.signal
    if isinstance(event_signal, str) and event_signal.strip():
        return event_signal
    mapped = SIGNAL_MAP.get(trigger)
    if mapped is not None:
        return mapped
    raise ValueError(
        f"Cannot compile event trigger {trigger!r}: no raw 'signal' text was "
        "provided on the event or its action. Unknown triggers are never "
        "rewritten to pressed(); add the exact native signal (for example "
        "'loaded()' or 'valueChanged()')."
    )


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


def _assemble_semantic_action(
    action: ActionSpec, action_type: str, label: str
) -> tuple[str, str | None, list[ValidationIssue]]:
    """Keep raw semantic ``slot``/``args`` text, assembling from params if absent."""

    params = action.params if isinstance(action.params, dict) else {}
    warnings_out: list[ValidationIssue] = []
    codec = get_action_codec(action_type)
    if isinstance(action.slot, str) and action.slot.strip():
        slot = action.slot
    elif action_type == RUN_SCRIPT_ACTION_TYPE:
        script = params.get("script")
        if not isinstance(script, str) or not script.strip():
            raise ValueError(
                f"run_script action on {label!r} has neither raw 'slot' text nor "
                "a non-empty params.script."
            )
        slot = script
        warnings_out.append(
            ValidationIssue(
                severity="warning",
                code="SEMANTIC_ACTION_SLOT_ASSEMBLED",
                widget=label,
                message=(
                    f"Semantic action {action_type!r} on {label!r} has no raw "
                    f"'slot'; using {slot!r} from params."
                ),
            )
        )
    elif codec is not None and codec.slot is not None:
        slot = codec.slot
        warnings_out.append(
            ValidationIssue(
                severity="warning",
                code="SEMANTIC_ACTION_SLOT_ASSEMBLED",
                widget=label,
                message=(
                    f"Semantic action {action_type!r} on {label!r} has no raw "
                    f"'slot'; using the canonical slot {slot!r}."
                ),
            )
        )
    else:
        raise ValueError(
            f"Unsupported semantic action type {action_type!r} on {label!r}."
        )
    if action_type == RUN_SCRIPT_ACTION_TYPE:
        return slot, action.args, warnings_out
    if action.args is not None:
        return slot, action.args, warnings_out
    if codec is None:
        raise ValueError(
            f"Unsupported semantic action type {action_type!r} on {label!r}."
        )
    try:
        args = codec.render_args(params)
    except ActionParamsError as exc:
        raise ValueError(
            f"Semantic action {action_type!r} on {label!r} has no raw 'args' "
            f"and cannot be assembled from params: {exc}."
        ) from exc
    warnings_out.append(
        ValidationIssue(
            severity="warning",
            code="SEMANTIC_ACTION_ARGS_ASSEMBLED",
            widget=label,
            message=(
                f"Semantic action {action_type!r} on {label!r} has no raw "
                f"'args'; assembled {args!r} from params."
            ),
        )
    )
    return slot, args, warnings_out


def _compile_actions_core(
    actions: list[tuple[str, ActionSpec, str | None]],
    *,
    sender_id: int,
    next_event_id: int,
    label: str,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    self_screen: tuple[int, str] | None = None,
    props: list[WidgetProperty] | None = None,
    builtin_bitbutton: bool = False,
) -> tuple[
    list[ScreenEvent],
    list[tuple[int, str, int]],
    int,
    bool,
    list[ValidationIssue],
]:
    """Compile normalized actions into `Screen/copy` header events for one sender.

    Navigation/popup actions keep their semantic ``ActivateScreen`` /
    ``ShowPopup`` / ``HidePopup`` / ``HideAllPopups`` /
    ``ActivatePreviousScreen`` function names. ``native`` and semantic
    script/variable actions write the original ``slot``/``args``/``signal`` text;
    SQL NULL Args stays ``None`` and is encoded as a null QString, never as
    ``"()"``. ``sender_id=-1`` marks screen-object events.
    """
    events_out: list[ScreenEvent] = []
    refs_out: list[tuple[int, str, int]] = []
    warnings_out: list[ValidationIssue] = []
    builtin_consumed = False
    props_out = props if props is not None else []

    for trigger, act, event_signal in actions:
        sig = _resolve_action_signal(trigger, act, event_signal)
        if act.type == "navigate":
            sid, sname = resolve_screen_target(
                act.target_screen,
                act.screen_id,
                act.screen_name,
                screen_targets=screen_targets,
            )
            refs_out.append((sid, sname, -1))
            if builtin_bitbutton and not builtin_consumed:
                props_out.append(WidgetProperty("autoRepeat", 1, 0, False))
                props_out.append(WidgetProperty("animated", 1, 0, False))
                props_out.append(WidgetProperty("writeTagMode", 2, 0, 5))
                props_out.append(WidgetProperty("activeScreenId", 2, 0, int(sid)))
                builtin_consumed = True
            else:
                events_out.append(
                    ScreenEvent(
                        event_id=str(next_event_id),
                        sender_id=sender_id,
                        signal=sig,
                        function_name="ActivateScreen",
                        args_expr=f"({sname}#{sid}%2)",
                    )
                )
                next_event_id += 1
        elif act.type == "navigate_back":
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name="ActivatePreviousScreen",
                    args_expr="()",
                )
            )
            next_event_id += 1
        elif act.type == "open_popup":
            pid_target, pname = resolve_screen_target(
                act.target_screen,
                act.screen_id,
                act.screen_name,
                screen_targets=popup_targets,
            )
            px = int(act.params.get("x", -1))
            py = int(act.params.get("y", -1))
            refs_out.append((pid_target, pname, 1))
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name="ShowPopup",
                    args_expr=f"({pname}#{pid_target}%2,{px},{py})",
                )
            )
            next_event_id += 1
        elif act.type == "close_popup":
            if act.target_screen == "self" and self_screen is not None:
                pid_target, pname = self_screen
            else:
                pid_target, pname = resolve_screen_target(
                    act.target_screen,
                    act.screen_id,
                    act.screen_name,
                    screen_targets=popup_targets,
                )
            refs_out.append((pid_target, pname, 1))
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name="HidePopup",
                    args_expr=f"({pname}#{pid_target}%2)",
                )
            )
            next_event_id += 1
        elif act.type == "close_all_popups":
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name="HideAllPopups",
                    args_expr="()",
                )
            )
            next_event_id += 1
        elif act.type == "native":
            if not isinstance(act.slot, str) or not act.slot.strip():
                raise ValueError(
                    f"Native action on {label!r} has no 'slot' text; the validator "
                    "should have rejected this spec."
                )
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name=act.slot,
                    args_expr=act.args,
                )
            )
            next_event_id += 1
        elif act.type in SEMANTIC_ACTION_TYPES:
            slot, args_expr, action_warnings = _assemble_semantic_action(
                act, act.type, label
            )
            events_out.append(
                ScreenEvent(
                    event_id=str(next_event_id),
                    sender_id=sender_id,
                    signal=sig,
                    function_name=slot,
                    args_expr=args_expr,
                )
            )
            next_event_id += 1
            warnings_out.extend(action_warnings)
        else:
            raise ValueError(
                f"Unsupported action type {act.type!r} on {label!r}; the validator "
                "should have rejected this spec."
            )

    return events_out, refs_out, next_event_id, builtin_consumed, warnings_out


def _compile_widget_actions(
    widget: WidgetSpec,
    *,
    item_id: int,
    next_event_id: int,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    self_screen: tuple[int, str] | None = None,
    props: list[WidgetProperty] | None = None,
) -> tuple[
    list[ScreenEvent],
    list[tuple[int, str, int]],
    int,
    list[ValidationIssue],
]:
    """Compile widget navigation/popup/native/semantic actions into header events.

    Shared by handwritten and native-template widgets: the event table lives in
    the Screen/copy header (not in the widget property stream), so recovered
    native classes bind actions without touching their captured templates.
    BitButton keeps its built-in screen-switch properties when it owns exactly
    one navigate action and `nav_mode` does not opt out.
    """
    actions = _iter_widget_actions_with_signal(widget)
    use_builtin_bitbutton = (
        widget.type == "bit_button"
        and widget.nav_mode in (None, "auto", "bit_button")
        and any(act.type == "navigate" for _, act, _ in actions)
    )
    events_out, refs_out, next_event_id, _builtin_consumed, warnings_out = (
        _compile_actions_core(
            actions,
            sender_id=item_id,
            next_event_id=next_event_id,
            label=widget.name or f"id={item_id}",
            screen_targets=screen_targets,
            popup_targets=popup_targets,
            self_screen=self_screen,
            props=props if props is not None else [],
            builtin_bitbutton=use_builtin_bitbutton,
        )
    )
    return events_out, refs_out, next_event_id, warnings_out


def _compile_screen_events(
    events: list[EventSpec],
    *,
    next_event_id: int,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    self_screen: tuple[int, str] | None = None,
) -> tuple[
    list[ScreenEvent],
    list[tuple[int, str, int]],
    int,
    list[ValidationIssue],
]:
    """Compile `ScreenSpec.screen_events` as ``Sender=-1`` header events.

    Event ids continue the same global sequence used by widget events, so the
    screen-object rows always follow the widget rows in the clipboard header.
    """
    actions = _iter_screen_event_actions(events)
    events_out, refs_out, next_event_id, _builtin_consumed, warnings_out = (
        _compile_actions_core(
            actions,
            sender_id=-1,
            next_event_id=next_event_id,
            label="screen_events",
            screen_targets=screen_targets,
            popup_targets=popup_targets,
            self_screen=self_screen,
        )
    )
    return events_out, refs_out, next_event_id, warnings_out
