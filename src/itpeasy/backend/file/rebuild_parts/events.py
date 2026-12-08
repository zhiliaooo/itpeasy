"""Event-row building and semantic action helpers (P31-G)."""

from __future__ import annotations

import re
from typing import Any

from itpeasy.dsl.actions import ActionParamsError, get_action_codec
from itpeasy.dsl.models import SEMANTIC_ACTION_TYPES
from itpeasy.dsl.validator import normalize_action_type

from ..export import NATIVE_ACTION_TYPE
from ..project import HmiprojProject, HmiprojProjectError, HmiprojWriteBatch

from .constants import ACTION_TO_SLOT, TRIGGER_TO_SIGNAL
from .navigation import (
    _ANY_REF_NAMESPACE_PATTERN,
    _remap_event_target,
    remap_native_args,
)


def format_screen_ref_args(
    name: str,
    screen_list_id: int,
    *,
    mode: int = 2,
    coords: tuple[int, int] | None = None,
) -> str:
    """Format a vendored ``(name#ScreenList.Id%mode[,x,y])`` Args expression.

    ``mode=2`` is the ``ScreenList.Id`` target namespace; ``coords`` carries the
    ``ShowPopup`` position (including the ``-1,-1`` centre sentinel).
    """

    head = f"({name}#{int(screen_list_id)}%{int(mode)}"
    if coords is None:
        return head + ")"
    return f"{head},{int(coords[0])},{int(coords[1])})"


def format_tag_ref_args(
    name: str,
    tag_id: int,
    *,
    literal: str | int | None = None,
    namespace: int = 1,
) -> str:
    """Format a vendored ``(name#<ns>.Id%namespace[,<number>])`` expression.

    ``namespace=1`` is the ``Tags.Id`` reference; a rebuild preserves the Tags
    table, so tag ids are never remapped.  ``namespace=10`` (``PublishList.Id``)
    is used by ``PublishTag`` and is preserved verbatim.  The text is assembled
    only for authored semantic actions that carry no raw ``args``.
    """

    head = f"({name}#{int(tag_id)}%{int(namespace)}"
    if literal is None:
        return head + ")"
    return f"{head},{literal})"


def _build_event_args(
    action: dict[str, Any],
    slot: str,
    screen_id_map: dict[int, int],
    name_to_new_id: dict[str, int],
    warnings: list[str],
    *,
    screen_name: str | None,
    self_screen: tuple[int, str] | None = None,
) -> str:
    """Build the native ``Args`` text for one action with the target remapped.

    ``close_popup`` with ``target_screen == "self"`` resolves to
    ``self_screen`` (the hosting popup) when the caller provides it; without
    it the action keeps the old sentinel behaviour (warning + id 0).
    """

    if slot in ("ActivatePreviousScreen", "HideAllPopups"):
        return "()"
    if (
        slot == "HidePopup"
        and action.get("target_screen") == "self"
        and self_screen is not None
    ):
        self_id, self_name = self_screen
        return format_screen_ref_args(
            str(self_name or f"画面_{int(self_id)}"), int(self_id)
        )
    new_id, warning = _remap_event_target(
        action, screen_id_map, name_to_new_id
    )
    if warning is not None:
        warnings.append(f"[{screen_name}] {warning}")
    name = action.get("target_screen") or action.get("screen_name") or ""
    if slot == "ShowPopup":
        params = action.get("params") or {}
        try:
            coords = (int(params.get("x", -1)), int(params.get("y", -1)))
        except (TypeError, ValueError):
            coords = (-1, -1)
        return format_screen_ref_args(name, int(new_id or 0), coords=coords)
    return format_screen_ref_args(name, int(new_id or 0))


#: Sentinel for a semantic action whose structured params cannot build Args.
_INVALID_SEMANTIC_ARGS = object()


def _semantic_tag_ref(params: Any, *, namespace: int = 1) -> tuple[str, int] | None:
    """Return ``(tag, tag_id)`` for the given namespace, or ``None``.

    ``namespace=1`` is the ``Tags.Id`` reference; ``namespace=10`` is
    ``PublishList.Id`` (``PublishTag``).  The rebuild preserves both tables, so
    tag ids are never remapped.  ``LogTagGroup`` uses the separate
    ``group``/``group_id`` payload with ``%7`` (``TagList.Id``).
    """

    if not isinstance(params, dict):
        return None
    tag = params.get("tag")
    tag_id = params.get("tag_id")
    raw_namespace = params.get("namespace", 1)
    if not isinstance(tag, str) or not tag.strip():
        return None
    if isinstance(tag_id, bool) or not isinstance(tag_id, int):
        return None
    if raw_namespace != namespace:
        return None
    return tag, tag_id


def _semantic_integer_text(value: Any) -> str | None:
    """Return the integer literal text for a delta/flag/value, or ``None``."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        return value
    return None


def _build_semantic_args(
    action_type: str,
    params: Any,
    *,
    widget_id_map: dict[int, int] | None = None,
) -> Any:
    """Build Args from structured params; ``_INVALID_SEMANTIC_ARGS`` otherwise."""

    codec = get_action_codec(action_type)
    if codec is None:
        return _INVALID_SEMANTIC_ARGS
    try:
        return codec.render_args(params, widget_id_map=widget_id_map)
    except ActionParamsError:
        return _INVALID_SEMANTIC_ARGS


def _semantic_slot(
    action: dict[str, Any],
    action_type: str,
    warnings: list[str],
    *,
    screen_name: str | None,
) -> str | None:
    """Resolve the native ``Slot`` for a semantic action (raw text wins)."""

    params = action.get("params")
    params = params if isinstance(params, dict) else {}
    raw_slot = action.get("slot")
    codec = get_action_codec(action_type)
    if codec is None:
        return None
    if codec.slot is not None:
        expected = codec.slot
        if isinstance(raw_slot, str) and raw_slot.strip() and raw_slot != expected:
            warnings.append(
                f"semantic action {action_type!r} slot {raw_slot!r} != {expected!r} "
                f"on screen {screen_name!r}; using {expected!r}"
            )
        return expected
    script = params.get("script")
    if script is None:
        script = raw_slot
    if not isinstance(script, str) or not script.strip():
        warnings.append(
            "run_script action without a script name skipped on screen "
            f"{screen_name!r}"
        )
        return None
    if isinstance(raw_slot, str) and raw_slot.strip() and raw_slot != script:
        warnings.append(
            f"run_script action slot {raw_slot!r} differs from params.script "
            f"{script!r} on screen {screen_name!r}; using params.script"
        )
    return script


#: Namespaces a semantic action understands: ``%1`` is modeled by the action
#: itself (tag id preserved; the Tags table is not rebuilt), ``%2``/``%6`` are
#: remapped by :func:`remap_native_args`.
_SEMANTIC_KNOWN_NAMESPACES = frozenset({1, 2, 6})


def _warn_unmapped_semantic_namespaces(
    args: str,
    warnings: list[str],
    *,
    slot: str,
    screen_name: str | None,
) -> None:
    """Report ``%3/%7/%10``-style references kept verbatim in semantic Args."""

    for match in _ANY_REF_NAMESPACE_PATTERN.finditer(args):
        namespace = int(match.group(2))
        if namespace in _SEMANTIC_KNOWN_NAMESPACES:
            continue
        warnings.append(
            f"semantic args reference {match.group(0)!r} (slot {slot!r}) uses "
            f"%{namespace}, which the rebuild does not remap; preserved verbatim "
            f"on screen {screen_name!r}"
        )


def _build_semantic_row(
    action: dict[str, Any],
    action_type: str,
    event_signal: Any,
    screen_id_map: dict[int, int],
    widget_id_map: dict[int, int],
    warnings: list[str],
    *,
    screen_name: str | None,
) -> tuple[str, str | None, str] | None:
    """Resolve one semantic action into ``(slot, args, signal)``.

    Raw ``slot``/``args``/``signal`` text from export wins so the row stays
    byte-for-byte identical; ``%2``/``%6`` ids inside raw Args follow the
    rebuilt ids exactly like native passthrough.  Authored actions without raw
    Args build the evidence-backed text from ``params``.
    """

    slot = _semantic_slot(action, action_type, warnings, screen_name=screen_name)
    if slot is None:
        return None
    signal = action.get("signal") or event_signal
    if not signal:
        warnings.append(
            f"semantic action {slot!r} has no signal; skipped on screen "
            f"{screen_name!r}"
        )
        return None
    raw_args = action.get("args")
    if raw_args is None:
        args = _build_semantic_args(
            action_type, action.get("params"), widget_id_map=widget_id_map
        )
        if args is _INVALID_SEMANTIC_ARGS:
            warnings.append(
                f"semantic action {slot!r} has no usable params or raw args; "
                f"skipped on screen {screen_name!r}"
            )
            return None
    else:
        args = remap_native_args(
            raw_args if isinstance(raw_args, str) else str(raw_args),
            screen_id_map,
            widget_id_map,
            warnings,
            screen_name=screen_name,
            slot=slot,
        )
        if args is not None:
            _warn_unmapped_semantic_namespaces(
                args, warnings, slot=slot, screen_name=screen_name
            )
    return slot, args, str(signal)


def build_event_rows(
    event: dict[str, Any],
    screen_id_map: dict[int, int],
    name_to_new_id: dict[str, int],
    warnings: list[str],
    *,
    screen_name: str | None,
    widget_id_map: dict[int, int] | None = None,
    self_screen: tuple[int, str] | None = None,
) -> list[tuple[str, str | None, str]]:
    """Resolve one DSL event into native ``(slot, args, signal)`` write rows.

    Mapped actions rebuild their Args through :func:`_build_event_args`, so
    navigation targets follow the rebuilt ``ScreenList.Id``.  ``native``
    actions keep the raw ``slot``/``args``/``signal`` text verbatim except the
    Id digits of ``%2``/``%6`` references, which follow the rebuilt screen and
    widget ids; ``args=None`` stops any rewriting and stays SQL NULL.  Semantic
    ``run_script``/``set_value``/``set_bit_in_tag``/``random`` actions use the
    same raw-text path and only build Args from ``params`` for authored specs.
    ``self_screen`` resolves a popup's ``close_popup: self`` action.
    """

    trigger = event.get("trigger")
    event_signal = event.get("signal") or TRIGGER_TO_SIGNAL.get(trigger)
    rows: list[tuple[str, str | None, str]] = []
    for action in event.get("actions") or []:
        raw_action_type = action.get("type")
        action_type = normalize_action_type(str(raw_action_type or ""))
        if action_type == NATIVE_ACTION_TYPE:
            slot = action.get("slot")
            if not isinstance(slot, str) or not slot.strip():
                warnings.append(
                    f"native action without a slot skipped on screen {screen_name!r}"
                )
                continue
            signal = action.get("signal") or event_signal
            if not signal:
                warnings.append(
                    f"native action {slot!r} has no signal; skipped on screen "
                    f"{screen_name!r}"
                )
                continue
            args = action.get("args")
            if args is not None:
                args = remap_native_args(
                    args if isinstance(args, str) else str(args),
                    screen_id_map,
                    widget_id_map or {},
                    warnings,
                    screen_name=screen_name,
                    slot=slot,
                )
            rows.append((slot, args, str(signal)))
            continue
        if action_type in SEMANTIC_ACTION_TYPES:
            semantic = _build_semantic_row(
                action,
                action_type,
                event_signal,
                screen_id_map,
                widget_id_map or {},
                warnings,
                screen_name=screen_name,
            )
            if semantic is not None:
                rows.append(semantic)
            continue
        slot = ACTION_TO_SLOT.get(raw_action_type)
        if slot is None:
            warnings.append(
                f"action type {raw_action_type!r} has no native slot; "
                f"event skipped on screen {screen_name!r}"
            )
            continue
        if not event_signal:
            warnings.append(
                f"trigger {trigger!r} has no native signal; "
                f"events skipped on screen {screen_name!r}"
            )
            continue
        args = _build_event_args(
            action,
            slot,
            screen_id_map,
            name_to_new_id,
            warnings,
            screen_name=screen_name,
            self_screen=self_screen,
        )
        rows.append((slot, args, str(event_signal)))
    return rows


def _write_event_rows(
    writer: HmiprojProject | HmiprojWriteBatch,
    screen_list_id: int,
    sender_screen_id: int,
    events: list[dict[str, Any]],
    screen_id_map: dict[int, int],
    name_to_new_id: dict[str, int],
    warnings: list[str],
    *,
    screen_name: str | None,
    widget_id_map: dict[int, int] | None = None,
    skip_action: tuple[int, int] | None = None,
    self_screen: tuple[int, str] | None = None,
) -> int:
    """Write every action of ``events`` and return the created row count.

    ``skip_action`` is an ``(event_index, action_index)`` pair already carried
    by a single-carrier widget (BitButton built-in switch); that action is not
    written as a duplicate ``function`` row.  ``self_screen`` resolves
    ``close_popup: self`` on a popup screen to the rebuilt hosting id.
    """

    created = 0
    for event_index, event in enumerate(events):
        actions = list(event.get("actions") or [])
        if skip_action is not None and int(skip_action[0]) == event_index:
            skip_index = int(skip_action[1])
            actions = [a for i, a in enumerate(actions) if i != skip_index]
        if not actions:
            continue
        filtered_event = {**event, "actions": actions}
        for slot, args, signal in build_event_rows(
            filtered_event,
            screen_id_map,
            name_to_new_id,
            warnings,
            screen_name=screen_name,
            widget_id_map=widget_id_map,
            self_screen=self_screen,
        ):
            try:
                writer.add_event(
                    screen_list_id,
                    sender_screen_id=sender_screen_id,
                    slot=slot,
                    args=args,
                    signal=signal,
                )
            except HmiprojProjectError as exc:
                warnings.append(
                    f"event write failed on screen {screen_name!r}: {exc}"
                )
                continue
            created += 1
    return created
