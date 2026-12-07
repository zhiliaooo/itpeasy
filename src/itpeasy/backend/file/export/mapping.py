"""Pure mapping helpers from native rows to DSL event actions."""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.actions import get_action_codec_by_slot
from itpeasy.dsl.models import RUN_SCRIPT_ACTION_TYPE, ActionSpec, EventSpec

from .models import NATIVE_ACTION_TYPE, MappedEventRow, ScreenRefArgs


#: Canonical kind when one native class backs several DSL kinds.  ``RectItem``
#: is the storage class of both ``card`` (theme card) and ``rect`` (plain
#: rectangle); the plain shape wins so exported widgets compile back 1:1.
CANONICAL_CLASS_KIND: dict[str, str] = {
    "RectItem": "rect",
}

#: Native widget ``Signal`` -> DSL event trigger.
SIGNAL_TO_TRIGGER: dict[str, str] = {
    "pressed()": "press",
    "released()": "release",
    "clicked()": "click",
}

#: Native ``function.Slot`` -> DSL action type.
SLOT_TO_ACTION: dict[str, str] = {
    "ActivateScreen": "navigate",
    "ActivatePreviousScreen": "navigate_back",
    "ShowPopup": "open_popup",
    "HidePopup": "close_popup",
    "HideAllPopups": "close_all_popups",
}

#: ``BitButton`` built-in screen-switch value of ``writeTagMode`` is defined
#: next to the bridge helpers (:data:`itpeasy.hmiproj.serialize.BIT_BUTTON_NAV_MODE`).


def build_class_kind_map(catalog: dict[str, Any]) -> dict[str, str]:
    """Reverse-map ``native_class -> DSL kind`` from the merged widget catalog.

    When one class backs several kinds the :data:`CANONICAL_CLASS_KIND`
    override wins; otherwise the first kind in catalog order is kept.
    """

    mapping: dict[str, str] = {}
    for kind, meta in catalog.items():
        class_name = (meta or {}).get("class_name")
        if not class_name:
            continue
        mapping.setdefault(class_name, kind)
    for class_name, kind in CANONICAL_CLASS_KIND.items():
        if class_name in mapping:
            mapping[class_name] = kind
    return mapping


def parse_screen_ref_args(args: str | None) -> ScreenRefArgs | None:
    """Parse a native event argument expression, or return ``None``.

    Accepted shapes: ``(name#id%2)`` and ``(name#id%2,x,y)``.  The ``%2``
    suffix is the ``ScreenList.Id`` target namespace (``%1`` tags, ``%3``
    recipes and friends belong to other event families and stay unmapped).
    """

    text = (args or "").strip()
    if not (text.startswith("(") and text.endswith(")")):
        return None
    parts = text[1:-1].split(",")
    head = parts[0]
    if "#" not in head or "%" not in head:
        return None
    name, _, tail = head.partition("#")
    id_text, _, suffix = tail.partition("%")
    id_text = id_text.strip()
    if not id_text.lstrip("-").isdigit() or suffix != "2":
        return None
    coords = parts[1:]
    if not coords:
        x = y = -1
    elif len(coords) == 2 and all(c.strip().lstrip("-").isdigit() for c in coords):
        x, y = int(coords[0]), int(coords[1])
    else:
        return None
    return ScreenRefArgs(name=name, screen_id=int(id_text), x=x, y=y)


def _native_action(row: dict[str, Any]) -> ActionSpec:
    """Build the raw passthrough action for one native ``function`` row.

    ``Args`` keeps its SQL NULL representation (``None``); the vendor samples
    use NULL — never an empty string — for "no arguments".
    """

    args = row.get("args")
    return ActionSpec(
        type=NATIVE_ACTION_TYPE,
        slot=str(row.get("slot") or ""),
        args=None if args is None else str(args),
        signal=str(row.get("signal") or ""),
    )


def _semantic_action(
    row: dict[str, Any], *, action_type: str, params: dict[str, Any]
) -> ActionSpec:
    """Build a semantic action while keeping the original function text.

    ``slot``/``args``/``signal`` stay on the action so export -> rebuild writes
    the same row bytes; ``params`` carries the verified structure.  ``args=None``
    is SQL NULL and is never turned into ``""``.
    """

    args = row.get("args")
    return ActionSpec(
        type=action_type,
        slot=str(row.get("slot") or ""),
        args=None if args is None else str(args),
        signal=str(row.get("signal") or ""),
        params=params,
    )


def _variable_action(row: dict[str, Any]) -> ActionSpec | None:
    """Project an evidence-backed variable action, or return ``None``."""
    slot = str(row.get("slot") or "")
    codec = get_action_codec_by_slot(slot)
    if codec is None:
        return None
    params = codec.parse_args(row.get("args"))
    if params is None:
        return None
    return _semantic_action(row, action_type=codec.action_type, params=params)


def map_function_row(
    row: dict[str, Any],
    *,
    names_by_id: dict[int, str],
    exported_ids: set[int] | None,
    script_names: set[str] | None = None,
) -> MappedEventRow:
    """Map one native ``function`` row to a DSL event row.

    ``script_names`` is the project's ``ScriptList.Name`` set.  The vendor
    stores the script name verbatim in ``Slot``, so membership — not a
    ``Script_`` prefix — identifies a script call.  Script and variable rows
    become semantic actions (``run_script``/``set_value``/``set_bit_in_tag``/
    ``random``) only for the evidence-backed Args shapes; everything else
    (unknown slot, unparsable Args, ``<No value>``) becomes a ``native`` action
    carrying the exact row text.  Navigation keeps its previous semantics: the
    five-entry :data:`SLOT_TO_ACTION` projection wins when the signal is known
    and Args parse as a ``%2`` target; an unknown signal keeps the row raw.  A
    mapped navigation whose target was not exported keeps the existing
    report-and-drop behaviour through ``code``.
    """

    signal = str(row.get("signal") or "")
    trigger = SIGNAL_TO_TRIGGER.get(signal)
    event_trigger = trigger if trigger is not None else (signal or NATIVE_ACTION_TYPE)
    raw_signal = None if trigger is not None else (signal or None)
    slot = str(row.get("slot") or "")
    # Script membership wins: ``ScriptList.Name`` is the authoritative source
    # (phase-21 §3.1), and a user script may in principle shadow a command name.
    if script_names and slot in script_names:
        return MappedEventRow(
            trigger=event_trigger,
            signal=raw_signal,
            action=_semantic_action(
                row,
                action_type=RUN_SCRIPT_ACTION_TYPE,
                params={"script": slot},
            ),
        )

    action_type = SLOT_TO_ACTION.get(slot)
    if action_type is not None:
        if trigger is None:
            # Unknown signal: keep the raw nav row instead of guessing.
            return MappedEventRow(
                trigger=event_trigger, signal=raw_signal, action=_native_action(row)
            )
        if action_type in ("navigate_back", "close_all_popups"):
            return MappedEventRow(
                trigger=trigger, signal=None, action=ActionSpec(type=action_type)
            )
        parsed = parse_screen_ref_args(row.get("args"))
        if parsed is None:
            # Known slot but an Args namespace the projection cannot parse (%1
            # tags, %6 widget objects, ...): keep the text instead of dropping it.
            return MappedEventRow(
                trigger=trigger, signal=None, action=_native_action(row)
            )
        if exported_ids is not None and parsed.screen_id not in exported_ids:
            return MappedEventRow(
                trigger=trigger,
                signal=None,
                code="NAV_TARGET_MISSING",
                target_name=parsed.name,
                target_id=parsed.screen_id,
            )
        screen_name = names_by_id.get(parsed.screen_id) or parsed.name
        if action_type == "navigate":
            action = ActionSpec(
                type="navigate",
                target_screen=parsed.name,
                screen_id=parsed.screen_id,
                screen_name=screen_name,
            )
        elif action_type == "open_popup":
            action = ActionSpec(
                type="open_popup",
                target_screen=parsed.name,
                screen_id=parsed.screen_id,
                screen_name=screen_name,
                params={"x": parsed.x, "y": parsed.y},
            )
        else:  # close_popup
            action = ActionSpec(
                type="close_popup",
                target_screen=parsed.name,
                screen_id=parsed.screen_id,
                screen_name=screen_name,
            )
        return MappedEventRow(trigger=trigger, signal=None, action=action)

    variable = _variable_action(row)
    if variable is not None:
        return MappedEventRow(trigger=event_trigger, signal=raw_signal, action=variable)

    return MappedEventRow(
        trigger=event_trigger, signal=raw_signal, action=_native_action(row)
    )


def _group_event_rows(rows: list[MappedEventRow]) -> list[EventSpec]:
    """Group mapped rows by trigger, preserving first-seen trigger order."""

    events: list[EventSpec] = []
    by_trigger: dict[str, EventSpec] = {}
    for row in rows:
        if row.action is None:
            continue
        event = by_trigger.get(row.trigger)
        if event is None:
            event = EventSpec(trigger=row.trigger, signal=row.signal)
            by_trigger[row.trigger] = event
            events.append(event)
        event.actions.append(row.action)
    return events
