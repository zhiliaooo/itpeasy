"""Widget copying/compiling and Group-row helpers (P31-G)."""

from __future__ import annotations

import math
from typing import Any

from itpeasy.qt.datastream import QBrushValue, QColorValue, WidgetProperty

from ..export import extract_widget_geometry
from ..project import (
    HmiprojProject,
    HmiprojProjectError,
    HmiprojWriteBatch,
    build_group_data,
)
from ..serialize import BIT_BUTTON_NAV_MODE

from .navigation import _widget_has_navigate


def shifted_pos(
    source_props: list[WidgetProperty],
    spec_x: float,
    spec_y: float,
    *,
    tolerance: float = 1.0,
) -> tuple[float, float] | None:
    """Return the rewritten ``pos`` for a widget, or ``None`` to keep the row.

    The spec stores the top-left corner while native streams store the absolute
    ``pos`` of the widget origin.  Both describe the same rectangle when the
    difference is within ``tolerance`` (same-source round-trips; export rounds
    to integer canvas coordinates), in which case the source row is copied
    verbatim.  Otherwise ``pos`` shifts by ``spec - source`` so the widget
    lands where the spec asks — correct for every ``geometry_mode`` because a
    translation leaves the origin offset untouched.
    """

    geometry, _reason = extract_widget_geometry(source_props)
    if geometry is None:
        return None
    pos = next((prop.value for prop in source_props if prop.key == "pos"), None)
    if not (isinstance(pos, (tuple, list)) and len(pos) == 2):
        return None
    delta_x = float(spec_x) - geometry.x
    delta_y = float(spec_y) - geometry.y
    if abs(delta_x) <= tolerance and abs(delta_y) <= tolerance:
        return None
    return (float(pos[0]) + delta_x, float(pos[1]) + delta_y)


def screen_background_brush(
    hex_color: str, *, template: QBrushValue | None = None
) -> QBrushValue:
    """Build the ``backgroundBrush`` value for a ``ScreenSpec.bg_color``.

    The spec only carries the colour, so a missing ``template`` (no source
    project, or a source screen without a brush) yields the default solid
    brush (``style=1``, identity transform) — the same shape the clipboard
    compiler writes.  With a source brush, its style and transform are kept
    and only the colour comes from the spec, so non-default brushes are never
    silently promoted to solid ones.
    """

    color = QColorValue.from_hex(hex_color)
    if template is None:
        return QBrushValue(style=1, color=color)
    return QBrushValue(
        style=template.style, color=color, transform=template.transform
    )


def compile_widget_dict(widget: dict[str, Any]) -> dict[str, Any]:
    """Drop raw built-in carrier duplicates before compiling a BitButton.

    Export keeps every observed non-envelope property in ``extra``, so a
    BitButton row that carries ``writeTagMode=5``/``activeScreenId`` also
    carries those keys in ``extra``.  The compiler regenerates the built-in
    switch when it turns a navigate action into it (or must not see it at all
    when ``nav_mode='event'``); re-applying the raw ints would leave duplicate
    properties whose precedence is unknown and an unremapped old id.  The
    source property values are still preserved by the copy path; this only
    affects the compiler-DB path (``--no-source``), which already documents
    key-set differences.  Widgets without a navigate action keep their raw
    carrier untouched so a dangling switch is not dropped silently.
    """

    if str(widget.get("type") or "").strip().lower() != "bit_button":
        return widget
    nav_mode = str(widget.get("nav_mode") or "").strip().lower() or None
    if nav_mode == "event":
        # In event mode the compiler writes no built-in cluster, so the raw
        # switch target must not sneak in through ``extra``.  ``writeTagMode``
        # is a normal bit-write mode on BitButton (e.g. 2) and only the
        # built-in value 5 belongs to the switch.
        drop = ["activeScreenId"]
        extra = widget.get("extra")
        if isinstance(extra, dict):
            try:
                if int(extra.get("writeTagMode")) == BIT_BUTTON_NAV_MODE:
                    drop.append("writeTagMode")
            except (TypeError, ValueError):
                pass
    elif nav_mode in (None, "auto", "bit_button") and _widget_has_navigate(widget):
        drop = ["autoRepeat", "animated", "writeTagMode", "activeScreenId"]
    else:
        return widget
    extra = widget.get("extra")
    if not isinstance(extra, dict) or not any(key in extra for key in drop):
        return widget
    cleaned = dict(widget)
    cleaned["extra"] = {
        key: value for key, value in extra.items() if key not in drop
    }
    return cleaned


def _copy_widget_from_source(
    writer: HmiprojProject | HmiprojWriteBatch,
    screen_list_id: int,
    *,
    source_project: Path,
    source_row: dict[str, Any],
    source_screen_row_id: int,
    source_blob: bytes,
    new_pos: tuple[float, float] | None,
    align_z_value: bool,
) -> int:
    """Insert one copied widget row through the active writer."""

    x = None if new_pos is None else new_pos[0]
    y = None if new_pos is None else new_pos[1]
    if isinstance(writer, HmiprojWriteBatch):
        return writer.add_widget_copy(
            screen_list_id,
            class_name=source_row["class_name"],
            data=source_blob,
            source_name=source_row["name"],
            x=x,
            y=y,
            align_z_value=align_z_value,
        )
    return writer.add_widget(
        screen_list_id,
        source_project=source_project,
        source_screen_row_id=int(source_screen_row_id),
        x=x,
        y=y,
        align_z_value=align_z_value,
    )


def _rebuild_spec_groups(
    writer: HmiprojProject | HmiprojWriteBatch,
    entry: dict[str, Any],
    new_screen_id: int,
    *,
    widget_ids_by_name: dict[str, list[int]],
    qt_major: int,
    warnings: list[str],
) -> tuple[int, int]:
    """Create screen-level DSL ``groups`` on a ``--no-source`` rebuild.

    Child names resolve through the ids the compiler just allocated.  The
    whole group is skipped (with a warning) when any child name is missing,
    ambiguous (duplicate widget names), duplicated inside ``children``, or
    names another Group; a widget may belong to at most one Group.  Groups are
    created in spec order, ``childIds`` preserves the DSL child order with the
    vendor trailing comma, and ``zValue`` is the new Group row id unless the
    spec gives an explicit finite ``z_value``.  Returns ``(rebuilt, skipped)``.
    """

    screen_label = entry.get("screen_name") or ""
    raw_groups = entry.get("groups")
    if not isinstance(raw_groups, list):
        warnings.append(f"screen {screen_label!r}: 'groups' must be a list; skipped")
        return 0, 1

    group_names: set[str] = set()
    for group in raw_groups:
        if isinstance(group, dict) and isinstance(group.get("name"), str):
            group_names.add(group["name"])

    rebuilt = 0
    skipped = 0
    seen_group_names: set[str] = set()
    claimed: dict[str, str] = {}

    for index, group in enumerate(raw_groups):
        label = f"groups[{index}]"
        if not isinstance(group, dict):
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} {label}: Group entry must be an "
                "object; group skipped"
            )
            continue
        name = group.get("name")
        if not isinstance(name, str) or not name.strip():
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} {label}: Group name must be a "
                "non-empty string; group skipped"
            )
            continue
        if name in seen_group_names:
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} group {name!r}: duplicate Group "
                "name; group skipped"
            )
            continue
        seen_group_names.add(name)
        children = group.get("children")
        if not isinstance(children, list) or not children:
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} group {name!r}: 'children' must be "
                "a non-empty widget-name list; group skipped"
            )
            continue

        bad_child: Any = None
        missing: list[str] = []
        ambiguous: list[str] = []
        nested: list[str] = []
        duplicate_children: list[str] = []
        seen_children: set[str] = set()
        child_ids: list[int] = []
        resolved_names: list[str] = []
        for child in children:
            if not isinstance(child, str) or not child:
                bad_child = child
                break
            if child in seen_children:
                duplicate_children.append(child)
                continue
            seen_children.add(child)
            if child in group_names:
                nested.append(child)
                continue
            ids = widget_ids_by_name.get(child) or []
            if not ids:
                missing.append(child)
            elif len(ids) > 1:
                ambiguous.append(child)
            else:
                child_ids.append(int(ids[0]))
                resolved_names.append(child)
        if (
            bad_child is not None
            or duplicate_children
            or nested
            or missing
            or ambiguous
        ):
            skipped += 1
            reasons: list[str] = []
            if bad_child is not None:
                reasons.append(f"invalid child name {bad_child!r}")
            if duplicate_children:
                reasons.append(
                    f"duplicate child name(s) {sorted(set(duplicate_children))}"
                )
            if nested:
                reasons.append(
                    f"child name(s) {sorted(nested)} are Group names "
                    "(nested Groups are not supported)"
                )
            if missing:
                reasons.append(
                    f"child name(s) {sorted(missing)} do not match any "
                    "rebuilt widget on the screen"
                )
            if ambiguous:
                reasons.append(
                    f"child name(s) {sorted(ambiguous)} match multiple "
                    "rebuilt widgets"
                )
            warnings.append(
                f"screen {screen_label!r} group {name!r}: "
                + "; ".join(reasons)
                + "; group skipped"
            )
            continue

        overlap = [child for child in resolved_names if child in claimed]
        if overlap:
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} group {name!r}: child name(s) "
                f"{sorted(overlap)} already belong to Group "
                f"{claimed[overlap[0]]!r}; group skipped"
            )
            continue

        raw_z = group.get("z_value")
        explicit_z: float | None
        if raw_z is None:
            explicit_z = None
        elif (
            isinstance(raw_z, bool)
            or not isinstance(raw_z, (int, float))
            or not math.isfinite(float(raw_z))
        ):
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} group {name!r}: z_value must be a "
                f"finite double or null (got {raw_z!r}); group skipped"
            )
            continue
        else:
            explicit_z = float(raw_z)

        extra = group.get("extra")
        if isinstance(extra, dict) and extra:
            warnings.append(
                f"screen {screen_label!r} group {name!r}: extra key(s) "
                f"{sorted(extra)} are not supported by --no-source Group "
                "creation; ignored"
            )
        elif extra is not None and not isinstance(extra, dict):
            warnings.append(
                f"screen {screen_label!r} group {name!r}: 'extra' must be an "
                "object; ignored"
            )

        try:
            blob = build_group_data(child_ids, qt_major=qt_major)
            writer.add_group_row(
                new_screen_id,
                blob,
                name=name,
                z_value=explicit_z,
                align_z_value=explicit_z is None,
            )
        except HmiprojProjectError as exc:
            skipped += 1
            warnings.append(
                f"screen {screen_label!r} group {name!r} insert failed: "
                f"{exc}; group skipped"
            )
            continue
        rebuilt += 1
        claimed.update({child: name for child in resolved_names})

    return rebuilt, skipped
