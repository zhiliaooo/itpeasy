"""Event-creation stage and native widget-id map (P31-G)."""

from __future__ import annotations

from typing import Any

from ..models import ScreenKind

from .constants import PRESERVED_SCREEN_KINDS
from .events import _write_event_rows
from .io import _screen_entries
from .navigation import _normalized_action_type, _shorthand_action_dicts
from .state import RebuildState


def build_native_widget_id_map(state: RebuildState) -> dict[int, int]:
    """Map source ``Screen.Id`` rows to rebuilt widget ids for %6 refs."""

    spec = state.spec
    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    widget_id_map = state.widget_id_map
    widget_id_by_entry_index = state.widget_id_by_entry_index

    # -- 4b. native %6 map: source Screen.Id -> rebuilt Screen.Id ------------
    # source mode has the copy map directly.  --no-source compiles widgets
    # from the spec and has no runtime source id, but the export side-car
    # still records it, so provenance can bridge old row ids to the compiled
    # widget ids.  Without a side-car the map stays empty and %6 references
    # are kept as-is with a warning.
    native_widget_id_map: dict[int, int] = {}
    if source_project is not None:
        native_widget_id_map.update(widget_id_map)
    else:
        for entry in _screen_entries(spec):
            prov = provenance_by_row.get(entry.get("screen_id"))
            if prov is None:
                continue
            entry_key = (entry["_collection"], entry["_collection_index"])
            for index, prov_widget in enumerate(prov.get("widgets") or []):
                old_row_id = prov_widget.get("source_screen_row_id")
                new_widget_id = widget_id_by_entry_index.get((*entry_key, index))
                if old_row_id is not None and new_widget_id is not None:
                    native_widget_id_map[int(old_row_id)] = new_widget_id

    return native_widget_id_map


def create_events(
    state: RebuildState, native_widget_id_map: dict[int, int]
) -> None:
    """Write every widget and screen-object ``function`` row."""

    spec = state.spec
    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    writer = state.writer
    warnings = state.warnings
    screen_id_map = state.screen_id_map
    new_screen_id_by_entry = state.new_screen_id_by_entry
    name_to_new_id = state.name_to_new_id
    widget_id_map = state.widget_id_map
    widget_id_by_entry_index = state.widget_id_by_entry_index
    builtin_skip_positions = state.builtin_skip_positions
    builtin_shorthand_nav_widgets = state.builtin_shorthand_nav_widgets
    events_created = state.events_created

    # -- 5. re-create events with remapped targets ---------------------------
    events_created = 0
    for entry in _screen_entries(spec):
        if source_project is not None and entry.get("screen_kind") in PRESERVED_SCREEN_KINDS:
            continue
        entry_key = (entry["_collection"], entry["_collection_index"])
        new_screen_id = screen_id_map.get(entry.get("screen_id"))
        if new_screen_id is None:
            new_screen_id = new_screen_id_by_entry.get(entry_key)
        if new_screen_id is None:
            continue
        spec_widgets = entry.get("widgets") or []
        entry_self_screen = (
            (int(new_screen_id), str(entry.get("screen_name") or ""))
            if str(entry.get("screen_kind")) == str(ScreenKind.POPUP)
            else None
        )
        prov = provenance_by_row.get(entry.get("screen_id"))
        prov_widgets = (prov or {}).get("widgets") or []
        for index, widget in enumerate(spec_widgets):
            if source_project is not None:
                if index >= len(prov_widgets):
                    break
                sender = widget_id_map.get(
                    int(prov_widgets[index].get("source_screen_row_id") or 0)
                )
            else:
                sender = widget_id_by_entry_index.get((*entry_key, index))
            if sender is None:
                continue  # widget creation failed; already warned
            skip_position = builtin_skip_positions.get((*entry_key, index))
            if source_project is None:
                # Shorthand navigation fields live outside ``widget.events``;
                # the compiler only keeps them in its clipboard header, so the
                # DB rebuild must write their ``function`` rows explicitly.
                shorthand_actions = _shorthand_action_dicts(widget)
                if (*entry_key, index) in builtin_shorthand_nav_widgets:
                    # The BitButton built-in switch is the single carrier of
                    # the shorthand navigate; do not duplicate it as a row.
                    shorthand_actions = [
                        action
                        for action in shorthand_actions
                        if _normalized_action_type(action.get("type")) != "navigate"
                    ]
                if shorthand_actions:
                    events_created += _write_event_rows(
                        writer,
                        new_screen_id,
                        int(sender),
                        [{"trigger": "press", "actions": shorthand_actions}],
                        screen_id_map,
                        name_to_new_id,
                        warnings,
                        screen_name=entry.get("screen_name"),
                        widget_id_map=native_widget_id_map,
                        self_screen=entry_self_screen,
                    )
            events_created += _write_event_rows(
                writer,
                new_screen_id,
                int(sender),
                widget.get("events") or [],
                screen_id_map,
                name_to_new_id,
                warnings,
                screen_name=entry.get("screen_name"),
                widget_id_map=native_widget_id_map,
                skip_action=skip_position,
                self_screen=entry_self_screen,
            )
        # Screen-object events (native ``function.Sender = -1`` rows) are
        # appended after the widget events, mirroring the export carrier.
        events_created += _write_event_rows(
            writer,
            new_screen_id,
            -1,
            entry.get("screen_events") or [],
            screen_id_map,
            name_to_new_id,
            warnings,
            screen_name=entry.get("screen_name"),
            widget_id_map=native_widget_id_map,
            self_screen=entry_self_screen,
        )

    state.events_created = events_created
