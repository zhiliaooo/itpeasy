"""Widget-creation stage shared by source-copy and --no-source (P31-G)."""

from __future__ import annotations

from typing import Any
import xml.etree.ElementTree as ET

from itpeasy.qt.datastream import parse_property_stream

from ..project import HmiprojProjectError, ZValueAlignmentError
from ..serialize import SerializeBridgeError, widget_class_and_row_data

from .constants import PRESERVED_SCREEN_KINDS
from .io import (
    _load_source_widget_rows,
    _screen_entries,
    _source_z_value_matches_row,
)
from .navigation import (
    _builtin_target_of,
    _event_action,
    _rewrite_builtin_target,
    builtin_action_position,
    compiler_builtin_action_position,
    matching_builtin_action_position,
    remap_builtin_target,
)
from .state import RebuildState
from .widgets import (
    _copy_widget_from_source,
    compile_widget_dict,
    shifted_pos,
)


_SKIP_I18N_TEXT_CLASSES = frozenset({"NumberIOField", "StringIOField"})
_DIRECT_I18N_PROPS = ("text", "onText", "label", "unitLabel", "numUnit")
_STATUS_I18N_CLASSES = frozenset({"BitButton", "WordButton", "BitIndicator", "WordIndicator"})


def _extract_widget_i18n_entries(
    class_name: str,
    blob: bytes,
    widget: dict[str, Any],
    *,
    qt_major: int,
) -> list[tuple[str, str]]:
    """Extract vendor ``i18n`` (``ClassName='ScreenScene'``) text entries for a compiled widget.

    InoTouchPad compiles runtime ``zh_CN.qm`` strings directly from the ``i18n``
    table. Without ``ScreenScene`` rows, only the start screen opened by the
    editor gets auto-synced while every other screen renders blank text in
    ``HMISimulator``.
    """

    entries: dict[str, str] = {}
    try:
        props = parse_property_stream(blob, qt_major=qt_major)
    except Exception:  # noqa: BLE001
        props = []

    prop_map: dict[str, Any] = {}
    for prop in props:
        if prop.key not in prop_map:
            prop_map[prop.key] = prop.value

    for key in _DIRECT_I18N_PROPS:
        if key == "text" and class_name in _SKIP_I18N_TEXT_CLASSES:
            continue
        val = prop_map.get(key)
        if isinstance(val, str) and val != "":
            entries[key] = val

    if class_name in _STATUS_I18N_CLASSES:
        status_xml = prop_map.get("statusData")
        if isinstance(status_xml, str) and status_xml.strip():
            try:
                root = ET.fromstring(status_xml)
                for idx, elem in enumerate(root.iter()):
                    if elem.tag.lower() in {"status", "item", "state"}:
                        txt = elem.attrib.get("text") or elem.attrib.get("Text")
                        if isinstance(txt, str) and txt != "":
                            status_idx = elem.attrib.get("index") or elem.attrib.get("id") or str(idx)
                            entries.setdefault(f"status_{status_idx}", txt)
            except ET.ParseError:
                pass
        extra = widget.get("extra") if isinstance(widget, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("states"), list):
            for idx, st in enumerate(extra["states"]):
                if isinstance(st, dict):
                    txt = st.get("text")
                    if isinstance(txt, str) and txt != "":
                        entries.setdefault(f"status_{idx}", txt)

    if class_name == "PieChart":
        extra = widget.get("extra") if isinstance(widget, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("pie_channels"), list):
            for idx, ch in enumerate(extra["pie_channels"]):
                if isinstance(ch, dict):
                    txt = ch.get("name") or ch.get("text") or ch.get("label")
                    if isinstance(txt, str) and txt != "":
                        entries.setdefault(f"colText{idx}", txt)

    return list(entries.items())


def _sync_widget_i18n(
    writer: Any,
    widget_id: int,
    class_name: str,
    blob: bytes,
    widget: dict[str, Any],
    *,
    qt_major: int,
) -> None:
    if not (hasattr(writer, "has_i18n_table") and writer.has_i18n_table()):
        return
    if not hasattr(writer, "set_widget_i18n"):
        return
    for prop_name, text in _extract_widget_i18n_entries(
        class_name, blob, widget, qt_major=qt_major
    ):
        writer.set_widget_i18n(int(widget_id), prop_name, text)


def load_source_rows(state: RebuildState) -> None:
    """Bulk-load the provenance source rows for a source-mode rebuild."""

    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    codec = state.codec

    source_rows: dict[int, dict[str, Any]] = {}
    if source_project is not None:
        needed_row_ids = {
            int(item["source_screen_row_id"])
            for prov in provenance_by_row.values()
            for item in (prov.get("widgets") or [])
            if item.get("source_screen_row_id") is not None
        }
        needed_row_ids.update(
            int(group["source_screen_row_id"])
            for prov in provenance_by_row.values()
            for group in (prov.get("groups") or [])
            if group.get("source_screen_row_id") is not None
        )
        source_rows = _load_source_widget_rows(
            codec, source_project, needed_row_ids
        )

    state.source_rows = source_rows


def create_widgets(state: RebuildState) -> None:
    """Create every spec widget (copy from source or compile from spec)."""

    spec = state.spec
    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    writer = state.writer
    warnings = state.warnings
    qt_major = state.qt_major
    pos_tolerance = state.pos_tolerance
    align_z_value = state.align_z_value
    screen_targets = state.screen_targets
    popup_targets = state.popup_targets
    screen_id_map = state.screen_id_map
    name_to_new_id = state.name_to_new_id
    new_screen_id_by_entry = state.new_screen_id_by_entry
    source_rows = state.source_rows
    widget_id_map = state.widget_id_map
    widget_id_by_entry_index = state.widget_id_by_entry_index
    widget_ids_by_entry_name = state.widget_ids_by_entry_name
    builtin_skip_positions = state.builtin_skip_positions
    builtin_shorthand_nav_widgets = state.builtin_shorthand_nav_widgets
    widgets_created = state.widgets_created
    builtin_nav_remapped = state.builtin_nav_remapped
    z_values_aligned = state.z_values_aligned
    z_values_skipped = state.z_values_skipped

    for entry in _screen_entries(spec):
        if source_project is not None and entry.get("screen_kind") in PRESERVED_SCREEN_KINDS:
            continue
        entry_key = (entry["_collection"], entry["_collection_index"])
        new_screen_id = new_screen_id_by_entry.get(entry_key)
        if new_screen_id is None:
            new_screen_id = screen_id_map.get(entry.get("screen_id"))
        if new_screen_id is None:
            continue  # already warned during screen creation
        spec_widgets = entry.get("widgets") or []
        if source_project is None:
            for index, widget in enumerate(spec_widgets):
                try:
                    compile_kind = str(entry.get("screen_kind") or "normal")
                    compiled_rows = widget_class_and_row_data(
                        [compile_widget_dict(widget)],
                        screen_targets=screen_targets or None,
                        popup_targets=popup_targets or None,
                        screen_name=str(entry.get("screen_name") or "bridge"),
                        screen_kind=compile_kind,
                        screen_id=int(new_screen_id),
                        expand_styled_text=True,
                    )
                    backing_rows = compiled_rows[:-1]
                    class_name, blob = compiled_rows[-1]
                except SerializeBridgeError as exc:
                    warnings.append(
                        f"widget compile failed on screen "
                        f"{entry.get('screen_name')!r} widget[{index}] "
                        f"({widget.get('type')!r}): {exc}"
                    )
                    continue
                screen_label = entry.get("screen_name") or ""
                widget_label = widget.get("name") or f"widget[{index}]"
                context = f"[{screen_label}/{widget_label}]"
                # The compiler mirrors a BitButton navigate into the built-in
                # switch; remap its embedded target and skip the duplicate
                # function row so the row keeps exactly one carrier.
                builtin_old = _builtin_target_of(blob, qt_major=qt_major)
                if builtin_old is not None:
                    position = compiler_builtin_action_position(widget)
                    action = _event_action(widget, position)
                    shorthand_navigate = (
                        widget.get("navigate_to") is not None
                        or widget.get("target_screen_id") is not None
                    )
                    if shorthand_navigate:
                        # ``iter_widget_actions`` puts the shorthand navigate
                        # first, so the built-in switch owns it.
                        builtin_shorthand_nav_widgets.add((*entry_key, index))
                    targets_active = bool(screen_targets) or bool(popup_targets)
                    if not (
                        targets_active and (shorthand_navigate or position is not None)
                    ):
                        # Compiled without the target maps (or the row carries
                        # a raw ``extra`` switch with no navigate action): remap
                        # the old id in place.
                        new_target, warning = remap_builtin_target(
                            builtin_old, action, screen_id_map, name_to_new_id
                        )
                        if warning is not None:
                            warnings.append(f"{context} {warning}")
                        if new_target != builtin_old:
                            previous = blob
                            blob = _rewrite_builtin_target(
                                blob,
                                old_target=builtin_old,
                                new_target=new_target,
                                qt_major=qt_major,
                                warnings=warnings,
                                context=context,
                            )
                            if blob != previous:
                                builtin_nav_remapped += 1
                            else:
                                # The byte guard refused the rewrite: keep the
                                # function row so the navigation still reaches
                                # the remapped target.
                                position = None
                    # With the target maps the compiler already resolved the
                    # named/id-mapped target to the rebuilt id, so
                    # ``activeScreenId`` must not be rewritten again (a new id
                    # may even collide with another old id).
                    if position is not None:
                        builtin_skip_positions[(*entry_key, index)] = position
                    marked = builtin_action_position(widget)
                    if marked is not None and marked != position:
                        warnings.append(
                            f"{context} spec marks a built-in navigate action "
                            "that is not the compiled carrier; its function row "
                            "is kept"
                        )
                elif builtin_action_position(widget) is not None:
                    warnings.append(
                        f"{context} spec marks a built-in navigate action but "
                        "the compiled row carries no built-in switch "
                        "(nav_mode='event'?); the function row keeps the "
                        "navigation"
                    )
                try:
                    base_wname = widget.get("name")
                    for b_idx, (back_cls, back_blob) in enumerate(backing_rows):
                        back_name = (
                            f"{base_wname}_Frame"
                            if (isinstance(base_wname, str) and base_wname and b_idx == 0)
                            else None
                        )
                        writer.add_widget_data(
                            new_screen_id,
                            back_cls,
                            back_blob,
                            name=back_name,
                        )
                    new_widget_id = writer.add_widget_data(
                        new_screen_id,
                        class_name,
                        blob,
                        name=base_wname,
                    )
                except HmiprojProjectError as exc:
                    warnings.append(
                        f"widget insert failed on screen "
                        f"{entry.get('screen_name')!r} widget[{index}]: {exc}"
                    )
                    continue
                widget_id_by_entry_index[(*entry_key, index)] = new_widget_id
                _sync_widget_i18n(
                    writer,
                    new_widget_id,
                    class_name,
                    blob,
                    widget,
                    qt_major=qt_major,
                )
                widget_name = widget.get("name")
                if isinstance(widget_name, str) and widget_name:
                    widget_ids_by_entry_name.setdefault(entry_key, {}).setdefault(
                        widget_name, []
                    ).append(new_widget_id)
                widgets_created += 1
            continue
        prov = provenance_by_row.get(entry.get("screen_id"))
        if prov is None:
            continue
        prov_widgets = prov.get("widgets") or []
        if len(spec_widgets) != len(prov_widgets):
            warnings.append(
                f"screen {entry.get('screen_name')!r}: spec has "
                f"{len(spec_widgets)} widgets but provenance lists "
                f"{len(prov_widgets)}; aligning by index over the shorter list"
            )
        for index, widget in enumerate(spec_widgets):
            if index >= len(prov_widgets):
                break
            row_id = prov_widgets[index].get("source_screen_row_id")
            if row_id is None:
                continue
            source_row = source_rows.get(int(row_id))
            if source_row is None:
                warnings.append(
                    f"widget copy failed on screen {entry.get('screen_name')!r} "
                    f"(source row {row_id}): Screen.Id={int(row_id)} does not "
                    f"exist in {source_project}"
                )
                continue
            x = widget.get("x")
            y = widget.get("y")
            new_pos: tuple[float, float] | None = None
            source_blob = source_row["data"]
            if x is not None and y is not None and source_blob:
                try:
                    source_props = parse_property_stream(source_blob, qt_major=qt_major)
                except Exception:  # noqa: BLE001 - unparsable rows copy verbatim
                    source_props = None
                if source_props is not None:
                    new_pos = shifted_pos(
                        source_props,
                        float(x),
                        float(y),
                        tolerance=pos_tolerance,
                    )
            screen_label = entry.get("screen_name") or ""
            widget_label = widget.get("name") or f"widget[{index}]"
            context = f"[{screen_label}/{widget_label}]"
            # Copied rows keep their built-in BitButton switch verbatim apart
            # from ``activeScreenId`` (remapped to the rebuilt target); the
            # matching DSL action is not written as a second function row.
            builtin_old = _builtin_target_of(source_blob, qt_major=qt_major)
            if builtin_old is not None:
                skip_position = builtin_action_position(widget)
                action = _event_action(widget, skip_position)
                if action is not None:
                    try:
                        action_target = int(action.get("screen_id"))
                    except (TypeError, ValueError):
                        action_target = None
                    if action_target is not None and action_target != builtin_old:
                        warnings.append(
                            f"{context} exported built-in target "
                            f"ScreenList.Id={action_target} does not match the "
                            f"source row's activeScreenId={builtin_old}; using "
                            "the row value"
                        )
                        skip_position = None
                        action = None
                if skip_position is None:
                    # Legacy spec without the marker: match the plain press
                    # navigate to the copied built-in target.
                    skip_position = matching_builtin_action_position(
                        widget, builtin_old
                    )
                    action = _event_action(widget, skip_position)
                new_target, warning = remap_builtin_target(
                    builtin_old, action, screen_id_map, name_to_new_id
                )
                if warning is not None:
                    warnings.append(f"{context} {warning}")
                if new_target != builtin_old:
                    previous = source_blob
                    source_blob = _rewrite_builtin_target(
                        source_blob,
                        old_target=builtin_old,
                        new_target=new_target,
                        qt_major=qt_major,
                        warnings=warnings,
                        context=context,
                    )
                    if source_blob != previous:
                        builtin_nav_remapped += 1
                    else:
                        # The byte guard refused the rewrite: keep the function
                        # row so the navigation still reaches the new target.
                        skip_position = None
                if skip_position is not None:
                    builtin_skip_positions[(*entry_key, index)] = skip_position
            elif builtin_action_position(widget) is not None:
                warnings.append(
                    f"{context} spec marks a built-in navigate action but the "
                    "source row has no built-in switch; the function row keeps "
                    "the navigation"
                )
            wants_align = False
            if align_z_value:
                wants_align, align_reason = _source_z_value_matches_row(
                    source_blob, int(row_id), qt_major=qt_major
                )
                if not wants_align:
                    z_values_skipped += 1
                    warnings.append(
                        f"{context} zValue alignment skipped: {align_reason}"
                    )
            try:
                new_widget_id = _copy_widget_from_source(
                    writer,
                    new_screen_id,
                    source_project=source_project,
                    source_row=source_row,
                    source_screen_row_id=int(row_id),
                    source_blob=source_blob,
                    new_pos=new_pos,
                    align_z_value=wants_align,
                )
            except ZValueAlignmentError as exc:
                # Alignment is best-effort: retry the same copy verbatim so a
                # refused rewrite never drops the widget.
                z_values_skipped += 1
                warnings.append(
                    f"{context} zValue alignment failed; the source zValue is "
                    f"kept: {exc}"
                )
                try:
                    new_widget_id = _copy_widget_from_source(
                        writer,
                        new_screen_id,
                        source_project=source_project,
                        source_row=source_row,
                        source_screen_row_id=int(row_id),
                        source_blob=source_blob,
                        new_pos=new_pos,
                        align_z_value=False,
                    )
                except HmiprojProjectError as retry_exc:
                    warnings.append(
                        f"widget copy failed on screen "
                        f"{entry.get('screen_name')!r} (source row {row_id}): "
                        f"{retry_exc}"
                    )
                    continue
            except HmiprojProjectError as exc:
                warnings.append(
                    f"widget copy failed on screen {entry.get('screen_name')!r} "
                    f"(source row {row_id}): {exc}"
                )
                continue
            else:
                if wants_align:
                    z_values_aligned += 1
            widget_id_map[int(row_id)] = new_widget_id
            widget_id_by_entry_index[(*entry_key, index)] = new_widget_id
            widgets_created += 1

    state.widgets_created = widgets_created
    state.builtin_nav_remapped = builtin_nav_remapped
    state.z_values_aligned = z_values_aligned
    state.z_values_skipped = z_values_skipped
