"""Screen-creation stage and preserved-row warnings (P31-G)."""

from __future__ import annotations

from typing import Any, Iterable

from ..models import ScreenKind
from ..project import HmiprojProjectError, build_minimal_screen_data

from .constants import METADATA_SCREEN_LIST_ID, PRESERVED_SCREEN_KINDS
from .io import _screen_entries
from .state import RebuildState


def warn_preserved_rows(
    preserved_rows: Iterable[dict[str, Any]], warnings: list[str]
) -> None:
    """Append the preserved sis/keyboard warnings (pre-P31-G text)."""

    for item in preserved_rows:
        screen_id = int(item["screen_list_id"])
        name = item.get("name") or ""
        if item["kind"] == ScreenKind.SCREEN_IN_SCREEN:
            warnings.append(
                f"screen_in_screen {name!r} (ScreenList.Id={screen_id}) was "
                "preserved; its EmbedScreenView.screenId or event targets may "
                "point at normal screens the rebuild cleared and reassigned — "
                "verify the references manually. Navigation targets that name "
                "this screen resolve to its unchanged id"
            )
        else:
            warnings.append(
                f"keyboard screen {name!r} (ScreenList.Id={screen_id}) was "
                "preserved; the id is unchanged, so KeyboardScreenId references "
                "usually stay valid, but they were not verified. Navigation "
                "targets that name this screen resolve to its unchanged id"
            )


def create_screens(state: RebuildState) -> None:
    """Re-create the spec screens (templates -> popups -> normal)."""

    spec = state.spec
    source_project = state.source_project
    provenance_by_row = state.provenance_by_row
    writer = state.writer
    warnings = state.warnings
    qt_major = state.qt_major
    screen_id_map = state.screen_id_map
    name_to_new_id = state.name_to_new_id
    new_screen_id_by_entry = state.new_screen_id_by_entry
    preserved_rows = state.preserved_rows
    rows = state.rows
    cleared_ids = state.cleared_ids
    require_provenance = source_project is not None

    for item in preserved_rows:
        preserved_id = int(item["screen_list_id"])
        screen_id_map[preserved_id] = preserved_id
        preserved_name = str(item.get("name") or "")
        if preserved_name:
            name_to_new_id.setdefault(preserved_name, preserved_id)
    if source_project is None:
        # System alarm popups and the unobserved id gap survive the clear pass
        # untouched; named event targets must resolve to their unchanged ids
        # instead of falling back to id 0.  Spec screen names below overwrite
        # these entries, mirroring ``name_to_new_id`` precedence.
        cleared_set = {int(value) for value in cleared_ids}
        for row in rows:
            values = list(row)
            if not values or values[0] is None:
                continue
            try:
                surviving_id = int(values[0])
            except (TypeError, ValueError):
                continue
            if (
                surviving_id in cleared_set
                or surviving_id == METADATA_SCREEN_LIST_ID
                or surviving_id <= 0
            ):
                continue
            surviving_name = (
                str(values[3]) if len(values) > 3 and values[3] is not None else ""
            )
            if surviving_name:
                name_to_new_id.setdefault(surviving_name, surviving_id)
    created = 0
    for entry in _screen_entries(spec):
        old_id = entry.get("screen_id")
        old_id_int = int(old_id) if old_id is not None else None
        name = entry.get("screen_name") or f"screen_{created}"
        kind = entry.get("screen_kind") or "normal"
        if (
            source_project is not None
            and kind in PRESERVED_SCREEN_KINDS
            and old_id_int is not None
        ):
            # The clear pass kept this row; map every alias to the same id and
            # do not create a second copy.  Widget/event passes continue to
            # address it through provenance.
            screen_id_map[old_id_int] = old_id_int
            name_to_new_id[name] = old_id_int
            new_screen_id_by_entry[
                (entry["_collection"], entry["_collection_index"])
            ] = old_id_int
            continue
        if old_id_int in provenance_by_row:
            prov = provenance_by_row[old_id_int]
            if prov.get("screen_name") != name:
                warnings.append(
                    f"provenance screen {prov.get('screen_name')!r} does not match "
                    f"spec screen {name!r} (old Id={old_id_int}); using provenance rows"
                )
        else:
            prov = None
            if require_provenance:
                warnings.append(
                    f"screen {name!r} (old Id={old_id_int}) has no provenance entry; "
                    "its widgets cannot be copied from the source project"
                )
        if kind == "popup":
            blob = build_minimal_screen_data(kind, name, qt_major=qt_major)
            new_id = writer.create_screen(kind, name, data=blob)
            canvas = entry.get("canvas") or {}
            width = float(canvas.get("width") or 0.0)
            height = float(canvas.get("height") or 0.0)
            if width > 0 and height > 0:
                try:
                    writer.set_screen_property(
                        new_id, "sceneRect", (0.0, 0.0, width, height)
                    )
                except HmiprojProjectError as exc:
                    warnings.append(
                        f"popup {name!r} sceneRect not set to spec canvas: {exc}"
                    )
        else:
            new_id = writer.create_screen(kind, name)
        if old_id_int is not None:
            screen_id_map[old_id_int] = new_id
        name_to_new_id[name] = new_id
        screen_key = entry.get("screen_key")
        if isinstance(screen_key, str) and screen_key.strip():
            name_to_new_id.setdefault(screen_key.strip(), new_id)
        new_screen_id_by_entry[
            (entry["_collection"], entry["_collection_index"])
        ] = new_id
        created += 1

        for template_name in entry.get("templates") or []:
            template_id = name_to_new_id.get(template_name)
            if template_id is None:
                warnings.append(
                    f"screen {name!r} references template {template_name!r} which "
                    "was not rebuilt; binding skipped"
                )
                continue
            try:
                writer.bind_template(new_id, template_id)
            except HmiprojProjectError as exc:
                warnings.append(f"template binding for {name!r} failed: {exc}")

    state.screens_created = created
