"""Structural spec comparison for rebuild round-trip checks (P31-G)."""

from __future__ import annotations

import json
from typing import Any

from itpeasy.dsl.models import SEMANTIC_ACTION_TYPES
from itpeasy.dsl.validator import normalize_action_type

from ..export import NATIVE_ACTION_TYPE
from ..models import ScreenKind
from ..project import DEFAULT_MINIMAL_Z_BOUNDS, MINIMAL_Z_BOUNDS


def compare_specs(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Structural equivalence report between two exported specs.

    Compares the screen collections (per-kind counts + name sets), every
    screen's widget count/type order/geometry (tolerance ±1 px), the
    per-widget event trigger sets and action types, the screen-level
    ``bg_color``/``title_enabled``/``show_template``/``title`` values, and
    (Phase 24) ``z_max_value``/``z_min_value``/``is_modal``/
    ``screen_animation``/``i18n_fonts_hex`` plus the project ``canvas``.
    Absent z bounds / popup ``is_modal`` compare as the minimal-stream
    defaults so specs exported before Phase 24 stay equivalent.
    ``screen_id`` values are deliberately not compared — ids drift across a
    rebuild by design.  ``screen_in_screen`` / ``keyboard`` screens are absent
    from *both* exported specs (the exporter skips them), so preserved rows are
    never reported here as missing or cleared; they are tracked separately in
    :attr:`RebuildResult.preserved_screen_ids`.  Returns a payload whose
    ``differences`` list is empty when the specs are equivalent.
    """

    differences: list[str] = []
    old_screens = _index_screens(old)
    new_screens = _index_screens(new)
    # Phase 24 project canvas (metadata ``ScreenSize``) is shared by every
    # non-popup screen, so compare it once at the project level.
    old_canvas = old.get("canvas") or {}
    new_canvas = new.get("canvas") or {}
    for axis in ("width", "height"):
        old_size = _maybe_float(old_canvas.get(axis))
        new_size = _maybe_float(new_canvas.get(axis))
        if old_size != new_size:
            differences.append(
                f"canvas: {axis} {old_canvas.get(axis)!r} != "
                f"{new_canvas.get(axis)!r}"
            )
    # ``screen_in_screen``/``keyboard`` are exported, but source rebuild keeps
    # their rows byte-for-byte without remapping function-ref ids.  Re-export
    # can therefore legitimately drop an event whose target normal screen got
    # a new id, so equivalence stays scoped to the three rebuildable kinds.
    for kind in ("screens", "templates", "popups"):
        old_names = set(old_screens[kind])
        new_names = set(new_screens[kind])
        if old_names != new_names:
            differences.append(
                f"{kind}: name set differs; only-old="
                f"{sorted(old_names - new_names)} only-new="
                f"{sorted(new_names - old_names)}"
            )
    for kind in ("screens", "templates", "popups"):
        for name in sorted(set(old_screens[kind]) & set(new_screens[kind])):
            _compare_screen(
                kind,
                name,
                old_screens[kind][name],
                new_screens[kind][name],
                differences,
            )
    return {
        "screens": {
            kind: {
                "old": len(old_screens[kind]),
                "new": len(new_screens[kind]),
            }
            for kind in ("screens", "templates", "popups")
        },
        "differences": differences,
        "equivalent": not differences,
    }


def _index_screens(spec: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    indexed: dict[str, dict[str, dict[str, Any]]] = {}
    for kind in ("screens", "templates", "popups"):
        indexed[kind] = {
            entry.get("screen_name") or "": entry
            for entry in (spec.get(kind) or [])
        }
    return indexed


def _normalized_spec_color(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip().upper()


def _maybe_float(value: Any) -> float | None:
    """Numeric spec value as float, or ``None`` when absent/unparsable."""

    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalized_hex(value: Any) -> str | None:
    """Hex payload normalized for comparison (case-insensitive, no spaces)."""

    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    return value.strip().lower()


def _event_signature(events: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Comparable event shape; raw and semantic actions keep their payload."""

    signature: list[tuple[Any, ...]] = []
    for event in events:
        actions: list[tuple[Any, ...]] = []
        for action in event.get("actions") or []:
            action_type = normalize_action_type(str(action.get("type") or ""))
            if action_type == NATIVE_ACTION_TYPE:
                actions.append(
                    (
                        NATIVE_ACTION_TYPE,
                        action.get("slot"),
                        action.get("args"),
                        action.get("signal"),
                    )
                )
            elif action_type in SEMANTIC_ACTION_TYPES:
                # Compare the structured payload AND the raw text: a rebuild
                # that loses the slot/args/signal bytes must show up here.
                actions.append(
                    (
                        action_type,
                        action.get("slot"),
                        action.get("args"),
                        action.get("signal"),
                        json.dumps(
                            action.get("params") or {},
                            ensure_ascii=False,
                            sort_keys=True,
                            default=str,
                        ),
                    )
                )
            else:
                actions.append((action.get("type"),))
        signature.append(
            (event.get("trigger"), event.get("signal"), tuple(actions))
        )
    return signature


def _compare_screen(
    kind: str,
    name: str,
    old: dict[str, Any],
    new: dict[str, Any],
    differences: list[str],
) -> None:
    old_bg = old.get("bg_color")
    new_bg = new.get("bg_color")
    if _normalized_spec_color(old_bg) != _normalized_spec_color(new_bg):
        differences.append(f"{kind}/{name}: bg_color {old_bg!r} != {new_bg!r}")
    old_title = bool(old.get("title_enabled", True))
    new_title = bool(new.get("title_enabled", True))
    if old_title != new_title:
        differences.append(f"{kind}/{name}: title_enabled {old_title} != {new_title}")
    # Both are optional: a missing key means "not written" (None), so an old
    # spec exported before the carrier existed still compares equal to itself.
    old_show_template = old.get("show_template")
    new_show_template = new.get("show_template")
    if old_show_template != new_show_template:
        differences.append(
            f"{kind}/{name}: show_template {old_show_template!r} != "
            f"{new_show_template!r}"
        )
    old_popup_title = old.get("title")
    new_popup_title = new.get("title")
    if old_popup_title != new_popup_title:
        differences.append(
            f"{kind}/{name}: title {old_popup_title!r} != {new_popup_title!r}"
        )
    for key in ("z_max_value", "z_min_value"):
        old_bound = _maybe_float(old.get(key))
        new_bound = _maybe_float(new.get(key))
        # A missing key means "carrier absent": pre-P24 specs and screens
        # without native z bounds.  Rebuild's minimal stream supplies the
        # documented default, so compare against that default instead of
        # reporting a false difference for old specs.
        minimal_kind = str(
            {
                "screens": ScreenKind.NORMAL,
                "templates": ScreenKind.TEMPLATE,
                "popups": ScreenKind.POPUP,
                "screen_in_screens": ScreenKind.SCREEN_IN_SCREEN,
                "keyboards": ScreenKind.KEYBOARD,
            }.get(kind, ScreenKind.NORMAL)
        )
        default_max, default_min = MINIMAL_Z_BOUNDS.get(
            minimal_kind, DEFAULT_MINIMAL_Z_BOUNDS
        )
        default_bound = default_max if key == "z_max_value" else default_min
        if old_bound is None:
            old_bound = float(default_bound)
        if new_bound is None:
            new_bound = float(default_bound)
        if old_bound != new_bound:
            differences.append(
                f"{kind}/{name}: {key} {old_bound!r} != {new_bound!r}"
            )
    old_modal = old.get("is_modal")
    new_modal = new.get("is_modal")
    # Minimal popup data always carries isModal=False; an absent key in an old
    # spec means the same default, not a lost value.
    if kind == "popups":
        old_modal = False if old_modal is None else old_modal
        new_modal = False if new_modal is None else new_modal
    if old_modal != new_modal:
        differences.append(
            f"{kind}/{name}: is_modal {old_modal!r} != {new_modal!r}"
        )
    old_animation = old.get("screen_animation")
    new_animation = new.get("screen_animation")
    if old_animation != new_animation:
        differences.append(
            f"{kind}/{name}: screen_animation {old_animation!r} != "
            f"{new_animation!r}"
        )
    old_fonts = _normalized_hex(old.get("i18n_fonts_hex"))
    new_fonts = _normalized_hex(new.get("i18n_fonts_hex"))
    if old_fonts != new_fonts:
        differences.append(
            f"{kind}/{name}: i18n_fonts_hex {old_fonts!r} != {new_fonts!r}"
        )
    old_widgets = old.get("widgets") or []
    new_widgets = new.get("widgets") or []
    old_screen_events = _event_signature(old.get("screen_events") or [])
    new_screen_events = _event_signature(new.get("screen_events") or [])
    if old_screen_events != new_screen_events:
        differences.append(
            f"{kind}/{name}: screen_events {old_screen_events} != {new_screen_events}"
        )
    if len(old_widgets) != len(new_widgets):
        differences.append(
            f"{kind}/{name}: widget count {len(old_widgets)} != {len(new_widgets)}"
        )
    for index, (left, right) in enumerate(zip(old_widgets, new_widgets)):
        where = f"{kind}/{name}/widget[{index}]"
        if left.get("type") != right.get("type"):
            differences.append(
                f"{where}: type {left.get('type')!r} != {right.get('type')!r}"
            )
        for key in ("x", "y", "width", "height", "x2", "y2"):
            if abs(float(left.get(key) or 0.0) - float(right.get(key) or 0.0)) > 1.0:
                differences.append(
                    f"{where}: {key} {left.get(key)} != {right.get(key)}"
                )
        old_events = _event_signature(left.get("events") or [])
        new_events = _event_signature(right.get("events") or [])
        if old_events != new_events:
            differences.append(f"{where}: events {old_events} != {new_events}")
