"""Navigation-target maps, remapping and native args rewriting (P31-G)."""

from __future__ import annotations

import re
from typing import Any, Iterable

from itpeasy.dsl.validator import normalize_action_type
from itpeasy.qt.datastream import parse_property_stream

from ..models import ScreenKind
from ..project import SYSTEM_SCREEN_ID_START, classify_folder
from ..serialize import (
    BUILTIN_NAV_PARAM,
    SerializeBridgeError,
    bit_button_nav_target,
    rewrite_widget_screen_ref,
)

from .constants import METADATA_SCREEN_LIST_ID
from .io import _screen_entries


def _register_navigation_target(
    mapping: dict[str, tuple[int, str]],
    name: str | None,
    new_screen_id: int,
    *,
    aliases: Iterable[Any] = (),
    screen_key: str | None = None,
    overwrite_name: bool,
) -> None:
    """Add one screen to a compiler target map (name/key first, then id aliases)."""

    label = str(name or "")
    if label and (overwrite_name or label not in mapping):
        mapping[label] = (int(new_screen_id), label)
    if isinstance(screen_key, str) and screen_key.strip():
        key_str = screen_key.strip()
        if overwrite_name or key_str not in mapping:
            mapping[key_str] = (int(new_screen_id), label or key_str)
    for alias in aliases:
        if alias is None:
            continue
        try:
            alias_id = int(alias)
        except (TypeError, ValueError):
            continue
        for key in (str(alias_id), f"{alias_id:05d}"):
            mapping.setdefault(key, (int(new_screen_id), label))


def _build_no_source_navigation_targets(
    spec: dict[str, Any],
    screen_id_map: dict[int, int],
    preserved_rows: Iterable[dict[str, Any]],
    surviving_rows: Iterable[Iterable[Any]],
    cleared_ids: Iterable[int],
    *,
    new_screen_id_by_entry: dict[tuple[str, int], int] | None = None,
) -> tuple[dict[str, tuple[int, str]], dict[str, tuple[int, str]]]:
    """Build ``screen_targets``/``popup_targets`` for the ``--no-source`` compile.

    The maps follow the compiler's resolution contract: keys are screen names
    (plus the old ``ScreenList.Id`` and its zero-padded form, the aliases
    :func:`itpeasy.dsl.compiler.resolve_screen_target` also accepts), values are
    ``(new_screen_id, name)``.  Normal, template and preserved
    ``screen_in_screen``/``keyboard`` rows go to ``screen_targets``; popups go
    to ``popup_targets``.

    Rows that survive the clear pass keep their ids, so they are registered by
    identity (this covers system alarm popups and the unobserved id gap).
    Spec-created screens are registered last and overwrite a preserved/surviving
    name collision, mirroring ``name_to_new_id``.
    """

    screen_targets: dict[str, tuple[int, str]] = {}
    popup_targets: dict[str, tuple[int, str]] = {}

    def register(
        kind: Any,
        name: str | None,
        new_id: int,
        old_id: Any,
        *,
        screen_key: str | None = None,
        overwrite_name: bool,
    ) -> None:
        mapping = (
            popup_targets
            if str(kind) == str(ScreenKind.POPUP)
            else screen_targets
        )
        aliases = () if old_id is None else (old_id,)
        _register_navigation_target(
            mapping,
            name,
            new_id,
            aliases=aliases,
            screen_key=screen_key,
            overwrite_name=overwrite_name,
        )

    spec_ids: set[int] = set()
    for entry in _screen_entries(spec):
        try:
            if entry.get("screen_id") is not None:
                spec_ids.add(int(entry["screen_id"]))
        except (TypeError, ValueError):
            continue

    # -- rows preserved by the clear pass (identity ids) --------------------
    for item in preserved_rows:
        preserved_id = int(item["screen_list_id"])
        register(
            item.get("kind"),
            item.get("name"),
            preserved_id,
            preserved_id,
            overwrite_name=False,
        )

    # -- rows the clear pass leaves untouched (system popups / id gap) ------
    cleared = {int(value) for value in cleared_ids}
    for row in surviving_rows:
        values = list(row)
        if not values or values[0] is None:
            continue
        try:
            screen_id = int(values[0])
        except (TypeError, ValueError):
            continue
        if screen_id in cleared or screen_id in spec_ids:
            continue
        if screen_id == METADATA_SCREEN_LIST_ID:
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
        # Tombstones and the metadata row are not navigation targets; template
        # rows (negative ids) are, like spec templates below.
        if not name or (screen_id < 0 and kind != str(ScreenKind.TEMPLATE)):
            continue
        register(kind, name, screen_id, screen_id, overwrite_name=False)

    # -- spec screens: old id -> rebuilt id ---------------------------------
    # Hand-written ``--no-source`` specs may omit ``screen_id``; the entry
    # map (populated by the screen-creation pass) still resolves their name
    # targets.  Exported specs produce the same id either way.
    for entry in _screen_entries(spec):
        entry_key = (entry["_collection"], entry["_collection_index"])
        old_id = entry.get("screen_id")
        try:
            old_id_int = int(old_id) if old_id is not None else None
        except (TypeError, ValueError):
            old_id_int = None
        new_id = (
            new_screen_id_by_entry.get(entry_key)
            if new_screen_id_by_entry is not None
            else None
        )
        if new_id is None:
            new_id = screen_id_map.get(old_id_int)
        if new_id is None:
            continue
        # Mirror screen creation: an entry without ``screen_kind`` is created as
        # a normal screen, whatever collection it came from.
        kind = entry.get("screen_kind") or "normal"
        register(
            kind,
            entry.get("screen_name"),
            int(new_id),
            old_id,
            screen_key=entry.get("screen_key"),
            overwrite_name=True,
        )
    return screen_targets, popup_targets


def _remap_event_target(
    action: dict[str, Any],
    screen_id_map: dict[int, int],
    name_to_new_id: dict[str, int],
) -> tuple[int | None, str | None]:
    """Resolve the rebuilt target id for one event action.

    The spec ``screen_id`` is the old ``ScreenList.Id``; the mapping wins, the
    target screen name is the fallback.  ``(old_id, warning)`` is returned when
    the target was cleared but not rebuilt — the Args keep the old id so the
    defect stays visible.
    """

    old_id = action.get("screen_id")
    try:
        old_id_int = int(old_id) if old_id is not None else None
    except (TypeError, ValueError):
        old_id_int = None
    if old_id_int is not None and old_id_int in screen_id_map:
        return screen_id_map[old_id_int], None
    name = action.get("target_screen") or action.get("screen_name")
    if name and name in name_to_new_id:
        return name_to_new_id[name], None
    return old_id_int, (
        f"event target {name!r} (ScreenList.Id={old_id}) is not part of the "
        "rebuild set; Args keeps the old id"
    )


def _normalized_action_type(value: Any) -> str:
    return normalize_action_type(str(value or ""))


def _event_action(
    widget: dict[str, Any], position: tuple[int, int] | None
) -> dict[str, Any] | None:
    """Return the action dict at ``(event_index, action_index)``, or ``None``."""

    if position is None:
        return None
    try:
        event = (widget.get("events") or [])[position[0]]
        action = (event.get("actions") or [])[position[1]]
    except (IndexError, AttributeError, TypeError):
        return None
    return action if isinstance(action, dict) else None


def builtin_action_position(widget: dict[str, Any]) -> tuple[int, int] | None:
    """Position of the navigate action exported as the BitButton built-in.

    The exporter tags the action mirrored from ``writeTagMode=5`` /
    ``activeScreenId`` with :data:`BUILTIN_NAV_PARAM`; rebuild keeps that action
    in ``Screen.Data`` instead of writing a duplicate ``function`` row.
    """

    for event_index, event in enumerate(widget.get("events") or []):
        if not isinstance(event, dict):
            continue
        for action_index, action in enumerate(event.get("actions") or []):
            if not isinstance(action, dict):
                continue
            params = action.get("params")
            if (
                isinstance(params, dict)
                and bool(params.get(BUILTIN_NAV_PARAM))
                and _normalized_action_type(action.get("type")) == "navigate"
            ):
                return (event_index, action_index)
    return None


def compiler_builtin_action_position(
    widget: dict[str, Any],
) -> tuple[int, int] | None:
    """Position of the event navigate action the compiler turns into the built-in.

    The compiler mirrors ``iter_widget_actions`` order: the shorthand
    ``navigate_to``/``target_screen_id`` fields come before ``events``, so a
    shorthand navigate owns the built-in and this returns ``None`` (rebuild
    writes no function row for shorthand actions anyway).  With no shorthand
    navigate, the first event navigate action is consumed.
    """

    if (
        widget.get("navigate_to") is not None
        or widget.get("target_screen_id") is not None
    ):
        return None
    for event_index, event in enumerate(widget.get("events") or []):
        if not isinstance(event, dict):
            continue
        for action_index, action in enumerate(event.get("actions") or []):
            if not isinstance(action, dict):
                continue
            if _normalized_action_type(action.get("type")) == "navigate":
                return (event_index, action_index)
    return None


def matching_builtin_action_position(
    widget: dict[str, Any], target_id: int
) -> tuple[int, int] | None:
    """Legacy fallback: match a ``press`` navigate to the copied built-in target.

    Specs exported before the :data:`BUILTIN_NAV_PARAM` marker existed still
    project the built-in as a plain ``press`` navigate; matching it against the
    source row's ``activeScreenId`` keeps those specs single-carrier too.
    """

    for event_index, event in enumerate(widget.get("events") or []):
        if not isinstance(event, dict):
            continue
        trigger = str(event.get("trigger") or "").strip().lower()
        if trigger != "press":
            continue
        for action_index, action in enumerate(event.get("actions") or []):
            if not isinstance(action, dict):
                continue
            if _normalized_action_type(action.get("type")) != "navigate":
                continue
            try:
                action_id = int(action.get("screen_id"))
            except (TypeError, ValueError):
                continue
            if action_id == int(target_id):
                return (event_index, action_index)
    return None


def remap_builtin_target(
    old_target: int,
    action: dict[str, Any] | None,
    screen_id_map: dict[int, int],
    name_to_new_id: dict[str, int],
) -> tuple[int, str | None]:
    """Resolve the rebuilt ``activeScreenId`` for a built-in BitButton switch.

    The old->new map wins, then the projected action's target name (when it
    describes the same old id), then the old id is kept.  System alarm popups
    (``Id >= 40000``) survive the clear pass untouched, so a reference to one
    is already valid and produces no warning.
    """

    old_value = int(old_target)
    mapped = screen_id_map.get(old_value)
    if mapped is not None:
        return int(mapped), None
    if action is not None:
        try:
            action_id = int(action.get("screen_id"))
        except (TypeError, ValueError):
            action_id = None
        if action_id is None or action_id == old_value:
            new_id, warning = _remap_event_target(
                action, screen_id_map, name_to_new_id
            )
            if new_id is not None and int(new_id) > 0:
                if int(new_id) == old_value and warning is not None:
                    # ``_remap_event_target`` words the warning for Args; the
                    # built-in switch keeps the same old id in a different
                    # property.
                    warning = (
                        f"built-in navigation target ScreenList.Id={old_value} "
                        "is not part of the rebuild set; activeScreenId keeps "
                        "the old id"
                    )
                return int(new_id), warning
    if old_value >= SYSTEM_SCREEN_ID_START:
        return old_value, None
    return old_value, (
        f"built-in navigation target ScreenList.Id={old_value} is not part of "
        "the rebuild set; activeScreenId keeps the old id"
    )


def _widget_has_navigate(widget: dict[str, Any]) -> bool:
    """True when ``widget`` carries a navigate action in compiler order."""

    if (
        widget.get("navigate_to") is not None
        or widget.get("target_screen_id") is not None
    ):
        return True
    for event in widget.get("events") or []:
        if not isinstance(event, dict):
            continue
        for action in event.get("actions") or []:
            if isinstance(action, dict) and _normalized_action_type(
                action.get("type")
            ) == "navigate":
                return True
    return False


def _shorthand_action_dicts(widget: dict[str, Any]) -> list[dict[str, Any]]:
    """Project a widget's shorthand navigation fields as action dicts.

    Mirrors :func:`itpeasy.dsl.validator.iter_widget_actions` order and shape
    (``navigate`` -> ``navigate_back`` -> ``open_popup`` -> ``close_popup`` ->
    ``close_all_popups``) so the rebuild event pass can write the ``function``
    rows the compiler only keeps in its clipboard header.
    """

    actions: list[dict[str, Any]] = []
    if (
        widget.get("navigate_to") is not None
        or widget.get("target_screen_id") is not None
    ):
        actions.append(
            {
                "type": "navigate",
                "target_screen": widget.get("navigate_to"),
                "screen_id": widget.get("target_screen_id"),
                "screen_name": widget.get("target_screen_name"),
            }
        )
    if widget.get("navigate_back"):
        actions.append({"type": "navigate_back"})
    if widget.get("open_popup") is not None:
        actions.append(
            {
                "type": "open_popup",
                "target_screen": widget.get("open_popup"),
                "params": {
                    "x": widget.get("popup_x", -1),
                    "y": widget.get("popup_y", -1),
                },
            }
        )
    if widget.get("close_popup") is not None:
        actions.append(
            {"type": "close_popup", "target_screen": widget.get("close_popup")}
        )
    if widget.get("close_all_popups"):
        actions.append({"type": "close_all_popups"})
    return actions


def _builtin_target_of(
    blob: bytes | None, *, qt_major: int
) -> int | None:
    """Parse a widget row and return its built-in BitButton target, if any."""

    if not blob:
        return None
    try:
        props = parse_property_stream(blob, qt_major=qt_major)
    except Exception:  # noqa: BLE001 - unparsable rows are copied verbatim
        return None
    return bit_button_nav_target(props)


def _rewrite_builtin_target(
    blob: bytes,
    *,
    old_target: int,
    new_target: int,
    qt_major: int,
    warnings: list[str],
    context: str,
) -> bytes:
    """Rewrite only ``activeScreenId``, warning instead of failing the rebuild."""

    if int(new_target) == int(old_target):
        return blob
    try:
        return rewrite_widget_screen_ref(
            blob,
            int(new_target),
            old_screen_id=int(old_target),
            qt_major=qt_major,
        )
    except SerializeBridgeError as exc:
        warnings.append(
            f"{context}: activeScreenId {old_target} -> {new_target} not "
            f"written: {exc}"
        )
        return blob


#: Native ``Args`` reference whose Id may be rewritten on rebuild:
#: ``%2`` = ``ScreenList.Id``, ``%6`` = ``Screen.Id`` (widget object).  The
#: id sits between ``#`` and the namespace marker (``name#id%N``); the
#: lookahead keeps ``%2``/``%6`` from matching ``%20``/``%60`` namespaces.
NATIVE_REF_PATTERN = re.compile(r"#(-?\d+)%([26])(?![0-9])")

#: Any ``#...%2/%6`` token; non-numeric Ids are reported and left untouched.
_NATIVE_REF_TOKEN_PATTERN = re.compile(r"#([^#%,()]*?)%([26])(?![0-9])")

#: Numeric ``#<id>%<namespace>`` tokens in semantic raw Args.  ``%1`` is the
#: verified Tags namespace and ``%2``/``%6`` are remapped above; every other
#: namespace is preserved verbatim and reported instead of guessed.
_ANY_REF_NAMESPACE_PATTERN = re.compile(r"#(-?\d+)%([0-9]+)(?![0-9])")


def remap_native_args(
    args: str | None,
    screen_id_map: dict[int, int],
    widget_id_map: dict[int, int],
    warnings: list[str],
    *,
    screen_name: str | None = None,
    slot: str | None = None,
) -> str | None:
    """Remap only the ``%2``/``%6`` Id digits inside raw native Args.

    The reference form is ``name#<id>%<namespace>``: names, spaces, literal
    arguments, ``%1``/``%3``/``%7``/``%10`` references and every other byte
    stay untouched.  ``%2`` follows ``screen_id_map`` and ``%6`` follows
    ``widget_id_map``.  An unknown Id (or a malformed ``#...%2/%6`` token) is
    kept verbatim and reported through ``warnings``.  ``None`` (SQL NULL) is
    returned unchanged and is never turned into ``""`` or ``"()"``.
    """

    if args is None:
        return None

    def _replace(match: re.Match[str]) -> str:
        old_id = int(match.group(1))
        namespace = match.group(2)
        mapping = screen_id_map if namespace == "2" else widget_id_map
        new_id = mapping.get(old_id)
        if new_id is None:
            warnings.append(
                f"native args reference #{old_id}%{namespace} "
                f"(slot {slot!r}) has no rebuilt id on screen {screen_name!r}; "
                "kept as-is"
            )
            return match.group(0)
        return f"#{int(new_id)}%{namespace}"

    remapped = NATIVE_REF_PATTERN.sub(_replace, args)
    for match in _NATIVE_REF_TOKEN_PATTERN.finditer(remapped):
        token = match.group(1)
        if re.fullmatch(r"-?\d+", token):
            continue
        warnings.append(
            f"native args reference {match.group(0)!r} (slot {slot!r}) has an "
            f"unparsable id on screen {screen_name!r}; kept as-is"
        )
    return remapped
