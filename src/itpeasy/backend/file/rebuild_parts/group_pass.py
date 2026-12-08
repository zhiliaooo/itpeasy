"""Group-row restoration/creation stage (P31-G)."""

from __future__ import annotations

from typing import Any

from ..project import HmiprojProjectError, rewrite_group_child_ids

from .constants import PRESERVED_SCREEN_KINDS
from .io import _screen_entries
from .state import RebuildState
from .widgets import _rebuild_spec_groups


def restore_groups(state: RebuildState) -> None:
    """Restore provenance Groups (source) or build DSL groups (no-source)."""

    spec = state.spec
    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    writer = state.writer
    warnings = state.warnings
    qt_major = state.qt_major
    screen_id_map = state.screen_id_map
    new_screen_id_by_entry = state.new_screen_id_by_entry
    source_rows = state.source_rows
    widget_id_map = state.widget_id_map
    widget_ids_by_entry_name = state.widget_ids_by_entry_name
    groups_rebuilt = state.groups_rebuilt
    groups_skipped = state.groups_skipped

    # -- 4a. Group rows ------------------------------------------------------
    # Source mode restores each provenance Group row by copying the source
    # Data and rewriting childIds in the original order (Phase 23).  The
    # --no-source path also honours screen-level DSL ``groups`` (Phase 26):
    # child names resolve to the ids the compiler just allocated and the
    # minimal Group stream is built from scratch.
    groups_rebuilt = 0
    groups_skipped = 0
    group_source_row_ids = {
        int(group["source_screen_row_id"])
        for prov in provenance_by_row.values()
        for group in (prov.get("groups") or [])
        if group.get("source_screen_row_id") is not None
    }
    for entry in _screen_entries(spec):
        if source_project is not None and entry.get("screen_kind") in PRESERVED_SCREEN_KINDS:
            continue
        entry_key = (entry["_collection"], entry["_collection_index"])
        new_screen_id = new_screen_id_by_entry.get(entry_key)
        if new_screen_id is None:
            new_screen_id = screen_id_map.get(entry.get("screen_id"))
        if new_screen_id is None:
            continue
        prov = provenance_by_row.get(entry.get("screen_id"))
        groups = (prov or {}).get("groups") or []
        spec_groups = entry.get("groups") or []
        if source_project is None:
            if groups:
                groups_skipped += len(groups)
                warnings.append(
                    f"screen {entry.get('screen_name')!r}: {len(groups)} "
                    "Group row(s) from provenance are only restored in source "
                    "mode; skipped in --no-source"
                )
            if spec_groups:
                rebuilt, skipped = _rebuild_spec_groups(
                    writer,
                    entry,
                    new_screen_id,
                    widget_ids_by_name=widget_ids_by_entry_name.get(
                        entry_key, {}
                    ),
                    qt_major=qt_major,
                    warnings=warnings,
                )
                groups_rebuilt += rebuilt
                groups_skipped += skipped
            continue
        if spec_groups:
            warnings.append(
                f"screen {entry.get('screen_name')!r}: DSL 'groups' are "
                "ignored in source mode; provenance Group rows are restored "
                "instead (avoids creating every Group twice)"
            )
        if not groups:
            continue
        for group in groups:
            row_id = group.get("source_screen_row_id")
            source_row = (
                source_rows.get(int(row_id)) if row_id is not None else None
            )
            if source_row is None:
                groups_skipped += 1
                warnings.append(
                    f"Group Screen.Id={row_id} was not found in the source "
                    "project; group skipped"
                )
                continue
            if source_row.get("class_name") != "Group":
                groups_skipped += 1
                warnings.append(
                    f"provenance Group row {row_id} has source class "
                    f"{source_row.get('class_name')!r}; group skipped"
                )
                continue
            if group.get("parse_error"):
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id}: childIds were unparsable during export "
                    f"({group.get('parse_error')}); group skipped"
                )
                continue
            try:
                child_ids = [int(value) for value in (group.get("child_ids") or [])]
            except (TypeError, ValueError):
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id}: provenance child_ids are not integers; "
                    "group skipped"
                )
                continue
            if any(child_id in group_source_row_ids for child_id in child_ids):
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id}: nested Group children are not supported; "
                    "group skipped"
                )
                continue
            missing = [
                child_id for child_id in child_ids if child_id not in widget_id_map
            ]
            if missing:
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id}: child id(s) {sorted(set(missing))} "
                    "were not rebuilt; group skipped"
                )
                continue
            source_blob = source_row.get("data")
            if not source_blob:
                groups_skipped += 1
                warnings.append(
                    f"Group Screen.Id={row_id} has no Data blob; group skipped"
                )
                continue
            id_map = {
                child_id: widget_id_map[child_id] for child_id in child_ids
            }
            try:
                new_blob = rewrite_group_child_ids(
                    source_blob, id_map, qt_major=qt_major
                )
            except HmiprojProjectError as exc:
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id}: childIds rewrite failed: {exc}; "
                    "group skipped"
                )
                continue
            try:
                writer.add_group_row(
                    new_screen_id,
                    new_blob,
                    name=source_row.get("name")
                    or group.get("source_name")
                    or None,
                )
            except HmiprojProjectError as exc:
                groups_skipped += 1
                warnings.append(
                    f"Group row {row_id} insert failed on screen "
                    f"{entry.get('screen_name')!r}: {exc}"
                )
                continue
            groups_rebuilt += 1

    state.groups_rebuilt = groups_rebuilt
    state.groups_skipped = groups_skipped
