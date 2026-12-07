"""Rebuild error types and pure clear-pass helpers (P31-G)."""

from __future__ import annotations

from typing import Any, Iterable

from ..export import default_widget_catalog
from ..project import SYSTEM_SCREEN_ID_START, classify_folder

from .constants import (
    CLEAR_ID_UPPER_BOUND,
    PRESERVED_SCREEN_KINDS,
    TEMPLATE_FOLDER_ID,
)


class HmiprojRebuildError(RuntimeError):
    """Raised when a rebuild cannot start (missing spec/side-car, bad out_dir)."""


class UnsafeWidgetError(ValueError):
    """Raised when ``rebuild_from_spec`` rejects context-dependent crash widgets."""

    def __init__(
        self,
        message: str,
        *,
        findings: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.findings: list[dict[str, Any]] = list(findings or [])


def _find_unsafe_widgets(
    spec: dict[str, Any],
    *,
    catalog: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Inspect a ProjectSpec dict for context-dependent crash widgets."""

    active_catalog = catalog if catalog is not None else default_widget_catalog()
    unsafe_by_class: dict[str, dict[str, Any]] = {}
    for meta in active_catalog.values():
        if isinstance(meta, dict) and bool(meta.get("unsafe_context")):
            cls_name = str(meta.get("class_name") or "")
            if cls_name:
                unsafe_by_class[cls_name] = dict(meta.get("unsafe_info") or {})

    findings: list[dict[str, Any]] = []
    warnings: list[str] = []
    for collection in ("templates", "popups", "screens"):
        for coll_idx, entry in enumerate(spec.get(collection) or []):
            if not isinstance(entry, dict):
                continue
            screen_name = (
                entry.get("screen_name")
                or entry.get("screen_key")
                or f"{collection}[{coll_idx}]"
            )
            for index, widget in enumerate(entry.get("widgets") or []):
                if not isinstance(widget, dict):
                    continue
                kind = str(widget.get("type") or "")
                meta = active_catalog.get(kind)
                meta_dict = meta if isinstance(meta, dict) else {}
                if "unsafe_context" in meta_dict:
                    is_unsafe = bool(meta_dict["unsafe_context"])
                    class_name = str(
                        meta_dict.get("class_name") or widget.get("class_name") or kind
                    )
                    unsafe_info = dict(meta_dict.get("unsafe_info") or {})
                else:
                    class_name = str(
                        meta_dict.get("class_name") or widget.get("class_name") or ""
                    )
                    is_unsafe = bool(class_name and class_name in unsafe_by_class)
                    unsafe_info = dict(unsafe_by_class.get(class_name, {}))
                if not is_unsafe:
                    continue
                reason = str(
                    unsafe_info.get("reason")
                    or unsafe_info.get("note")
                    or "context-dependent crash widget in minimal/empty screens"
                ).strip()
                widget_id = widget.get("name") or widget.get("id")
                widget_ref = (
                    f"widget[{index}] ({widget_id!r})"
                    if widget_id
                    else f"widget[{index}]"
                )
                findings.append(
                    {
                        "screen": screen_name,
                        "collection": collection,
                        "widget_index": index,
                        "widget_name": widget.get("name"),
                        "widget_id": widget_id,
                        "kind": kind,
                        "class_name": class_name,
                        "reason": reason,
                    }
                )
                warnings.append(
                    f"unsafe widget on screen {screen_name!r} {widget_ref}: "
                    f"kind={kind!r} class={class_name!r} — {reason}"
                )
    return findings, warnings


def build_clear_screen_statements(
    screen_list_ids: list[int],
    *,
    function_table_exists: bool = True,
    i18n_table_exists: bool = False,
) -> list[str]:
    """Pure helper: DELETE statements clearing the given ``ScreenList`` rows.

    Order matters: ``i18n`` (``ScreenScene`` widget text rows for cleared
    ``Screen.Id``s), ``Screen`` (``ScreenId``) and ``function`` (``TableId``)
    children go first, ``ScreenList`` last.  An empty id list returns no
    statements (``IN ()`` would be a syntax error).
    """

    if not screen_list_ids:
        return []
    id_list = ", ".join(str(int(value)) for value in screen_list_ids)
    statements: list[str] = []
    if i18n_table_exists:
        statements.append(
            'DELETE FROM "i18n" WHERE "ClassName" = \'ScreenScene\' '
            f'AND CAST("RefId" AS INTEGER) IN (SELECT "Id" FROM "Screen" WHERE "ScreenId" IN ({id_list}))'
        )
    statements.append(f'DELETE FROM "Screen" WHERE "ScreenId" IN ({id_list})')
    if function_table_exists:
        statements.append(f'DELETE FROM "function" WHERE "TableId" IN ({id_list})')
    statements.append(f'DELETE FROM "ScreenList" WHERE "Id" IN ({id_list})')
    return statements


def split_clear_screen_ids(
    rows: Iterable[Iterable[Any]],
    *,
    spec_screen_ids: Iterable[int] = (),
) -> tuple[list[int], list[dict[str, Any]]]:
    """Split ``ScreenList`` rows into cleared ids and preserved sis/keyboard rows.

    ``rows`` are ``(Id, FolderId, FolderName[, Name])`` tuples (the name column
    is optional; it is only used for warning labels).  The clear candidate rule
    stays exactly the pre-P22 rule — ``0 < Id <= CLEAR_ID_UPPER_BOUND`` or
    ``FolderId = 2`` — so tombstones, the metadata row, and system alarm popups
    (``Id >= 40000``) keep their existing behaviour.  Rows in the unobserved
    ``32768..39999`` gap are still *not* cleared; if such a row is a
    ``screen_in_screen`` / ``keyboard`` screen it is preserved and therefore
    also gets the identity mapping.

    ``screen_in_screen`` / ``keyboard`` rows the DSL cannot express are
    *preserved* instead of cleared, unless their old ``ScreenList.Id`` appears
    in ``spec_screen_ids`` (the spec explicitly rebuilds that row, so the clear
    pass must remove it to avoid a duplicate).

    Returns ``(cleared_ids, preserved_rows)``: the cleared ids sorted ascending
    and one ``dict`` per preserved row with ``screen_list_id``/``name``/``kind``
    ``/folder_id``, also sorted by id.
    """

    spec_ids: set[int] = set()
    for value in spec_screen_ids:
        try:
            spec_ids.add(int(value))
        except (TypeError, ValueError):
            continue
    cleared: list[int] = []
    preserved: list[dict[str, Any]] = []
    for row in rows:
        values = list(row)
        if not values or values[0] is None:
            continue
        try:
            screen_id = int(values[0])
        except (TypeError, ValueError):
            continue
        raw_folder_id = values[1] if len(values) > 1 else None
        try:
            folder_id = -1 if raw_folder_id is None else int(raw_folder_id)
        except (TypeError, ValueError):
            folder_id = -1
        folder_name = (
            str(values[2]) if len(values) > 2 and values[2] is not None else None
        )
        name = str(values[3]) if len(values) > 3 and values[3] is not None else ""
        kind = classify_folder(folder_id, folder_name)
        in_clear_range = 0 < screen_id <= CLEAR_ID_UPPER_BOUND
        is_template = folder_id == TEMPLATE_FOLDER_ID
        in_unobserved_gap = (
            CLEAR_ID_UPPER_BOUND < screen_id < SYSTEM_SCREEN_ID_START
        )
        is_preserved_kind = (
            kind in PRESERVED_SCREEN_KINDS and screen_id not in spec_ids
        )
        if in_unobserved_gap and screen_id in spec_ids:
            # A previous rebuild may have allocated a normal screen above the
            # legacy 32767 bound (e.g. because a preserved keyboard row sat in
            # the gap).  The spec explicitly names that row, so clear it here or
            # a second rebuild would duplicate it.
            cleared.append(screen_id)
            continue
        if is_preserved_kind and (
            in_clear_range or is_template or in_unobserved_gap
        ):
            preserved.append(
                {
                    "screen_list_id": screen_id,
                    "name": name,
                    "kind": kind,
                    "folder_id": folder_id,
                }
            )
            continue
        if not (in_clear_range or is_template):
            continue
        cleared.append(screen_id)
    cleared.sort()
    preserved.sort(key=lambda item: item["screen_list_id"])
    return cleared, preserved
