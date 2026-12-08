"""Project-tree target aliases, screen-id planning, and payload completeness guards."""

from __future__ import annotations

import inspect
from pathlib import Path
import re
from typing import Any, Callable

from itpeasy.dsl.models import ScreenSpec

# Whole-screen payload key (widgets-scope payloads use manifest["screen_copy"]).
SCREEN_CONTENTS_COPY = "InoTouchPad/ScreenContents/copy"


def _extract_project_name_from_title(title: str) -> str | None:
    """Extract `<project>` from a window title like `.../project.hmiproj-IT7150E(1024x768)`."""
    m = re.search(r"([^/\\:*?\"<>|\s]+)\.hmiproj", title or "", re.IGNORECASE)
    return m.group(1) if m else None


def _extract_project_path_from_title(title: str) -> Path | None:
    """Extract the on-disk ``.hmiproj`` path from an ITP window title."""
    m = re.search(r"([A-Za-z]:[/\\][^*?\"<>|]+\.hmiproj)", title or "", re.IGNORECASE)
    return Path(m.group(1)) if m else None


def _project_screen_ids_from_window(title: str) -> set[int] | None:
    """Read all positive ``ScreenList.Id`` values from the project on disk.

    Project-tree paste assigns the lowest free id across *all* screen kinds,
    including hidden ``screen_in_screen``/``keyboard`` rows that the tree OCR
    does not expose.  The disk read is the only reliable source for that gap
    list.  Returns ``None`` when the path/decryption is unavailable.
    """
    path = _extract_project_path_from_title(title)
    if path is None:
        return None
    try:
        from itpeasy.hmiproj.codec import NativeSqliteCodec
        from itpeasy.hmiproj.project import HmiprojProject

        project = HmiprojProject(codec=NativeSqliteCodec(), path=path)
        return {
            int(record.screen_list_id)
            for record in project.list_screens()
            if int(record.screen_list_id) > 0
        }
    except Exception:
        return None


def _first_free_screen_id(reserved: set[int] | None) -> int | None:
    if reserved is None:
        return None
    candidate = 1
    while candidate in reserved:
        candidate += 1
    return candidate


def _group_payload_is_complete(
    adapter: Any, items: list[tuple[str, bytes]], groups: list[Any]
) -> bool:
    """Return ``True`` when a whole-screen payload carries every Group row.

    ``_build_group_blocks`` silently skips a Group when any child is missing
    from the compiled payload.  This guard turns that silent skip into a
    fallback to the widget-by-widget route instead of a partial paste.
    """
    try:
        screen_copy = dict(items)[SCREEN_CONTENTS_COPY]
        parsed = adapter.parse_screen_copy(screen_copy)
        payload_groups = [w for w in parsed.widgets if w.class_name == "Group"]
        if len(payload_groups) != len(groups):
            return False
        widget_ids = {
            int(w.item_id)
            for w in parsed.widgets
            if w.class_name != "Group" and w.item_id is not None
        }
        for block, group in zip(payload_groups, groups):
            if block.object_name != group.name:
                return False
            raw_child_ids = block.prop_map().get("childIds")
            if isinstance(raw_child_ids, bytes):
                raw_child_ids = raw_child_ids.decode("utf-8", "replace")
            if not isinstance(raw_child_ids, str):
                return False
            child_ids = [int(part) for part in raw_child_ids.split(",") if part]
            if len(child_ids) != len(group.children):
                return False
            if any(child_id not in widget_ids for child_id in child_ids):
                return False
        return True
    except Exception:
        return False


def _group_payload_warning(
    grouped_specs: list[ScreenSpec],
    handled_keys: set[str],
    fallback_reasons: dict[str, str],
    *,
    mode: str,
) -> str | None:
    """Build the existing Group warning, narrowed to screens still unhandled."""
    missing = [scr for scr in grouped_specs if scr.resolved_key not in handled_keys]
    if not missing:
        return None
    details = "; ".join(
        f"{scr.screen_name} ({fallback_reasons.get(scr.resolved_key, 'whole-screen payload not used')})"
        for scr in missing
    )
    return (
        "Group rows are carried only by whole-screen clipboard payloads "
        "(compile_screen/apply_screen paste_scope='whole_screen'); "
        f"apply_project {mode} did not create Group rows for: {details}"
    )


def _call_tree_paster(
    paster: Any,
    hwnd: int,
    screen_kind: str,
    *,
    on_kind_dropped: Callable[[str], None] | None = None,
) -> Any:
    if screen_kind == "normal":
        return paster(hwnd)
    try:
        params = inspect.signature(paster).parameters
        if "screen_kind" in params:
            return paster(hwnd, screen_kind=screen_kind)
    except (TypeError, ValueError):
        pass
    if on_kind_dropped is not None:
        on_kind_dropped(screen_kind)
    return paster(hwnd)


def _call_screen_opener(opener: Any, hwnd: int, target: int | str, screen_kind: str) -> Any:
    if screen_kind == "normal":
        return opener(hwnd, target)
    try:
        params = inspect.signature(opener).parameters
        if "screen_kind" in params:
            return opener(hwnd, target, screen_kind=screen_kind)
    except (TypeError, ValueError):
        pass
    return opener(hwnd, target)


def _normalize_screen_targets(raw: dict[str, Any] | None) -> dict[str, tuple[int, str]] | None:
    if not raw:
        return None
    out: dict[str, tuple[int, str]] = {}
    for k, v in raw.items():
        if isinstance(v, (tuple, list)) and len(v) >= 2:
            out[str(k)] = (int(v[0]), str(v[1]))
        elif isinstance(v, dict) and "screen_id" in v:
            out[str(k)] = (int(v["screen_id"]), str(v.get("name") or f"画面_{v['screen_id']}"))
    return out or None
