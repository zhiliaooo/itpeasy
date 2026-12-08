"""Resolve DSL tag names to native ``Tags.Id`` values before compilation.

The rebuild orchestration writes ``Connections`` -> ``Tags`` -> ``Alarms``
first, then calls :func:`apply_spec_tag_bindings` so widget properties, dynamic
visibility animations, white-box chart channels and semantic actions all carry
the numeric ids the vendor compiler expects.
"""

from __future__ import annotations

from typing import Any, Iterable

from itpeasy.dsl.models import (
    DECREASE_VALUE_ACTION_TYPE,
    INCREASE_VALUE_ACTION_TYPE,
    INVERT_BIT_ACTION_TYPE,
    INVERT_BIT_IN_TAG_ACTION_TYPE,
    RESET_BIT_ACTION_TYPE,
    SET_BIT_ACTION_TYPE,
    SET_BIT_IN_TAG_ACTION_TYPE,
    SET_VALUE_ACTION_TYPE,
)
from itpeasy.dsl.validator import normalize_action_type

from ..tags import rewrite_tag_refs_in_text

#: Semantic actions that address a tag by name; the name -> id map created by
#: the engineering-data pre-pass backfills ``params.tag_id`` when absent.
_ENGINEERING_TAG_ACTION_TYPES: frozenset[str] = frozenset(
    {
        SET_BIT_ACTION_TYPE,
        RESET_BIT_ACTION_TYPE,
        INVERT_BIT_ACTION_TYPE,
        SET_VALUE_ACTION_TYPE,
        INCREASE_VALUE_ACTION_TYPE,
        DECREASE_VALUE_ACTION_TYPE,
        SET_BIT_IN_TAG_ACTION_TYPE,
        INVERT_BIT_IN_TAG_ACTION_TYPE,
    }
)

_SPEC_SCREEN_COLLECTIONS: tuple[str, ...] = (
    "templates",
    "screen_in_screens",
    "popups",
    "keyboards",
    "screens",
)


def _iter_spec_screen_dicts(spec: dict[str, Any]) -> Iterable[dict[str, Any]]:
    for collection in _SPEC_SCREEN_COLLECTIONS:
        for screen in spec.get(collection) or []:
            if isinstance(screen, dict):
                yield screen


def apply_spec_tag_bindings(
    spec: dict[str, Any],
    tag_ids: dict[str, int],
    warnings: list[str],
) -> int:
    """Resolve DSL variable names to native ids before widgets/events compile.

    * ``WidgetSpec.tag`` -> numeric ``tag_id`` (the compiler writes the native
      ``tagId`` property for the classes it marks ``supports_tag_id``).
    * ``visibility.tag`` and high-level white-box channel names get numeric ids
      so ``WidgetItemAnimation`` and chart/curve blobs reference real tags.
    * Semantic tag actions (``set_bit``/``reset_bit``/``invert_bit``/
      ``set_value``/``increase_value``/``decrease_value``/``set_bit_in_tag``/
      ``invert_bit_in_tag``) get ``params.tag_id`` when missing.
    * Raw ``Args`` text keeps exported bytes except ``(name#id%1)`` references
      whose name is declared: those are re-pointed at the written ``Tags.Id``.

    Mutates the spec dict in place (screen dicts and widget dicts are shared by
    ``_screen_entries``) and returns the number of applied bindings.
    """

    applied = 0
    resolved_actions: list[dict[str, Any]] = []

    for screen in _iter_spec_screen_dicts(spec):
        for widget in screen.get("widgets") or []:
            if not isinstance(widget, dict):
                continue
            tag_name = widget.get("tag")
            if isinstance(tag_name, str) and tag_name.strip():
                tag_id = tag_ids.get(tag_name)
                if tag_id is None:
                    warnings.append(
                        f"widget {widget.get('name') or widget.get('type')!r} binds "
                        f"tag {tag_name!r}, which is not declared in spec.tags; "
                        "tag_id is left unchanged"
                    )
                else:
                    widget["tag_id"] = int(tag_id)
                    applied += 1
            # Resolve dynamic visibility tag name -> tag_id.
            vis = widget.get("visibility")
            if isinstance(vis, dict):
                vtag = vis.get("tag")
                if isinstance(vtag, str) and vtag.strip():
                    vtid = tag_ids.get(vtag.strip())
                    if vtid is None:
                        warnings.append(
                            f"widget {widget.get('name') or widget.get('type')!r} visibility binds "
                            f"tag {vtag!r}, which is not declared in spec.tags"
                        )
                    else:
                        vis["tag_id"] = int(vtid)
                        applied += 1
            # Resolve tag names inside high-level whitebox extra structures.
            extra = widget.get("extra")
            if isinstance(extra, dict):
                state_tag = extra.get("state_tag")
                if isinstance(state_tag, str) and state_tag.strip() and state_tag.strip() in tag_ids:
                    extra["state_tag"] = int(tag_ids[state_tag.strip()])
                    applied += 1
                pie_channels = extra.get("pie_channels")
                if isinstance(pie_channels, list):
                    for ch in pie_channels:
                        if isinstance(ch, dict):
                            ptag = ch.get("tag")
                            if isinstance(ptag, str) and ptag.strip() in tag_ids:
                                ch["tag_id"] = int(tag_ids[ptag.strip()])
                                applied += 1
                xy_channels = extra.get("xy_channels")
                if isinstance(xy_channels, list):
                    _xy_tag_fields = (
                        ("x_tag", "x_tag_id"),
                        ("y_tag", "y_tag_id"),
                        ("control_tag", "control_tag_id"),
                        ("point_count_tag", "point_count_tag_id"),
                        ("x_min_tag", "x_min_tag_id"),
                        ("x_max_tag", "x_max_tag_id"),
                        ("y_min_tag", "y_min_tag_id"),
                        ("y_max_tag", "y_max_tag_id"),
                    )
                    for ch in xy_channels:
                        if not isinstance(ch, dict):
                            continue
                        for name_key, id_key in _xy_tag_fields:
                            tref = ch.get(name_key)
                            if isinstance(tref, str) and tref.strip() in tag_ids:
                                ch[id_key] = int(tag_ids[tref.strip()])
                                applied += 1
            for event in widget.get("events") or []:
                if isinstance(event, dict):
                    resolved_actions.extend(event.get("actions") or [])
        for event in screen.get("screen_events") or []:
            if isinstance(event, dict):
                resolved_actions.extend(event.get("actions") or [])

    for action in resolved_actions:
        if not isinstance(action, dict):
            continue
        action_type = normalize_action_type(str(action.get("type") or ""))
        is_tag_action = action_type in _ENGINEERING_TAG_ACTION_TYPES
        params = action.get("params")
        if is_tag_action and isinstance(params, dict):
            tag_name = params.get("tag")
            if isinstance(tag_name, str) and tag_name.strip():
                tag_id = tag_ids.get(tag_name)
                current = params.get("tag_id")
                if tag_id is not None and (
                    isinstance(current, bool) or not isinstance(current, int)
                ):
                    params["tag_id"] = int(tag_id)
                    applied += 1
        if is_tag_action:
            raw_args = action.get("args")
            if isinstance(raw_args, str) and tag_ids:
                rewritten = rewrite_tag_refs_in_text(raw_args, tag_ids)
                if rewritten != raw_args:
                    action["args"] = rewritten
                    applied += 1

    return applied