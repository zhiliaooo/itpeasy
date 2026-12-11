"""Rebuild an encrypted ``.hmiproj`` copy from an exported DSL spec (Phase 15).

Closes the ``DB -> DSL -> DB`` loop of Phase 14: an exported ``ProjectSpec``
JSON plus its ``<spec>.provenance.json`` side-car drive a from-scratch rebuild
of every visible screen:

* The base project directory is copied wholesale into ``out_dir`` and its
  visible screens are cleared (``ScreenList`` rows with ``Id > 0 and
  Id <= 32767`` plus every ``FolderId = 2`` template row, together with their
  ``Screen`` widget rows and ``function`` event rows).  The ``Id = -1``
  engineering-metadata row and the ``Id >= 40000`` system alarm popups are
  kept.  ``screen_in_screen`` / ``keyboard`` rows the DSL cannot express are
  preserved verbatim (rows, widgets, events) unless the spec names their old
  id, are identity-mapped in ``screen_id_map``/``name_to_new_id`` so event
  references stay valid, and are reported through
  ``RebuildResult.preserved_screen_ids``.
* Every spec screen is re-created with :meth:`HmiprojProject.create_screen`
  (templates first, then popups, then normal screens) and the old -> new
  ``ScreenList.Id`` mapping is recorded.
* Every spec widget copies its ``ClassName``/``Data`` row verbatim from the
  source project via :meth:`HmiprojProject.add_widget` (identified by the
  provenance ``source_screen_row_id``) when a source project is given.
  ``pos`` is only rewritten when the spec geometry moved the widget beyond a
  1 px tolerance, so same-source round-trips keep the original stream
  byte-for-byte.
* With ``source_project=None`` (Phase 16 compiler-DB bridge) every widget row
  is compiled from the spec itself via
  :func:`itpeasy.hmiproj.serialize.widget_class_and_row_data` +
  :meth:`HmiprojProject.add_widget_data`; the provenance side-car is optional
  then, and ``base_project`` must be given explicitly.
* Every spec event becomes one :meth:`HmiprojProject.add_event` row with the
target ``ScreenList.Id`` remapped through the new screen ids.  Event actions
  of type ``native`` keep their raw slot/args/signal text except the Id digits
  of ``%2``/``%6`` references, which follow ``screen_id_map``/``widget_id_map``;
  ``args=None`` stays SQL NULL.  Semantic ``run_script``/``set_value``/
  ``set_bit_in_tag``/``random`` actions use the same raw-text path; authored
  actions without raw Args build the evidence-backed ``%1`` text from
  ``params``.  ``screen_events`` are written with ``Sender = -1`` after the
  widget events of the same screen.

* A ``navigate`` action already carried by a BitButton's built-in switch
  (``writeTagMode=5`` + ``activeScreenId``) is the single carrier: its
  ``activeScreenId`` is remapped in place and no duplicate ``function`` row is
  written (Phase 21).  Specs exported before the ``params.builtin`` marker
  existed are matched by the plain ``press`` navigate targeting the copied
  switch.
* Screen-level ``bg_color``/``title_enabled`` are written back into
  ``ScreenList.Data`` as ``backgroundBrush``/``isTitleEnabled`` after every
  screen exists (Phase 20).  ``bg_color`` applies to normal/template/popup;
  ``title_enabled`` is popup-only and other kinds are skipped explicitly in
  ``RebuildResult.screen_properties``.  ``show_template=False`` is written as
  ``showTemplate`` (True/None are left untouched: ITP already displays
  templates then), and a popup ``title`` is rewritten only when it differs
  from the screen name.  Untouched properties keep their exact bytes
  (:func:`itpeasy.hmiproj.project.rewrite_screen_property`).

Copy-mode caveat: widget ``Data`` blobs come from the source project rows —
only ``source_project=None`` compiles them from the DSL spec.  Writes are
accumulated in :class:`~itpeasy.hmiproj.project.HmiprojWriteBatch` and sent as
**one transaction** for the whole rebuild (clear pass included), so a failure
leaves the copy untouched; ``transaction_mode="per-operation"`` keeps the
legacy one-transaction-per-write flow for equivalence checks.  The
``TableTrigger`` rows written by the ``trigger_Screenlist_*`` triggers are
expected behaviour either way.
"""

from __future__ import annotations

import binascii
import hashlib
import json
import math
import re
import shutil
import struct
from pathlib import Path
from typing import Any

from itpeasy.dsl.models import (
    ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    LOAD_DATA_RECORD_ACTION_TYPE,
    LOG_TAG_GROUP_ACTION_TYPE,
    LOGOFF_ACTION_TYPE,
    LOGON_ACTION_TYPE,
    OPEN_CONTROL_PANEL_ACTION_TYPE,
    PUBLISH_TAG_ACTION_TYPE,
    RANDOM_ACTION_TYPE,
    RECIPE_ACTION_ITEM_SHAPES,
    RUN_SCRIPT_ACTION_TYPE,
    SAVE_DATA_RECORD_ACTION_TYPE,
    SEMANTIC_ACTION_SLOTS,
    SEMANTIC_ACTION_TYPES,
    SEMANTIC_WIDGET_REF_ACTION_TYPES,
    SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
    SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
    SET_LANGUAGE_ACTION_TYPE,
    SET_RECIPE_TAGS_ACTION_TYPE,
)
from itpeasy.dsl.actions import ActionParamsError, get_action_codec
from .alarms import (
    write_alarm_classes as _write_alarm_class_rows,
    write_alarms as _write_alarm_rows,
)
from .assets import HmiprojAssetError, stage_project_images
from .codec import NativeSqliteCodec, ensure_write_target_allowed
from .connections import (
    EngineeringDataError,
    write_connections as _write_connection_rows,
)
from .tags import (
    rewrite_widget_tag_id,
    write_tags as _write_tag_rows,
)
from .export import (
    HmiprojExporter,
    NATIVE_ACTION_TYPE,
    WidgetGeometry,
    default_widget_catalog,
    extract_widget_geometry,
)
from .models import RebuildResult, ScreenKind
from .project import (
    DEFAULT_MINIMAL_Z_BOUNDS,
    KIND_TO_FOLDER_ID,
    MINIMAL_Z_BOUNDS,
    QT_TYPE_BOOL,
    QT_TYPE_DOUBLE,
    QT_TYPE_INT,
    QT_TYPE_QBRUSH,
    QT_TYPE_QBYTEARRAY,
    QT_TYPE_QSTRING,
    QT_TYPE_QSIZE,
    SYSTEM_SCREEN_ID_START,
    HmiprojProject,
    HmiprojProjectError,
    HmiprojWriteBatch,
    ZValueAlignmentError,
    build_group_data,
    build_minimal_screen_data,
    classify_folder,
    rewrite_group_child_ids,
)
from .serialize import (
    BIT_BUTTON_NAV_MODE,
    BUILTIN_NAV_PARAM,
    SerializeBridgeError,
    bit_button_nav_target,
    rewrite_widget_screen_ref,
    rewrite_widget_zvalue,
    widget_class_and_row_data,
)
from .header import is_encrypted
from itpeasy.qt.datastream import (
    QBrushValue,
    QColorValue,
    WidgetProperty,
    parse_property_stream,
)

from .rebuild_parts.compare import (
    _compare_screen,
    _event_signature,
    _index_screens,
    _maybe_float,
    _normalized_hex,
    _normalized_spec_color,
    compare_specs,
)
from .rebuild_parts.constants import (
    ACTION_TO_SLOT,
    CLEAR_ID_UPPER_BOUND,
    METADATA_SCREEN_LIST_ID,
    MODAL_SCREEN_KINDS,
    PRESERVED_SCREEN_KINDS,
    PROJECT_SCREEN_SIZE_KEY,
    SCREEN_ANIMATION_KEY,
    SCREEN_BACKGROUND_KEY,
    SCREEN_I18N_FONTS_KEY,
    SCREEN_IS_MODAL_KEY,
    SCREEN_POPUP_TITLE_KEY,
    SCREEN_SHOW_TEMPLATE_KEY,
    SCREEN_TITLE_I18N_KEY,
    SCREEN_TITLE_KEY,
    SCREEN_Z_MAX_KEY,
    SCREEN_Z_MIN_KEY,
    TEMPLATE_FOLDER_ID,
    TITLE_ENABLED_SCREEN_KINDS,
    TITLE_SCREEN_KINDS,
    TRIGGER_TO_SIGNAL,
)
from .rebuild_parts.errors import (
    HmiprojRebuildError,
    UnsafeWidgetError,
    _find_unsafe_widgets,
    build_clear_screen_statements,
    split_clear_screen_ids,
)
from .rebuild_parts.event_pass import build_native_widget_id_map, create_events
from .rebuild_parts.events import (
    _INVALID_SEMANTIC_ARGS,
    _SEMANTIC_KNOWN_NAMESPACES,
    _build_event_args,
    _build_semantic_args,
    _build_semantic_row,
    _semantic_integer_text,
    _semantic_slot,
    _semantic_tag_ref,
    _warn_unmapped_semantic_namespaces,
    _write_event_rows,
    build_event_rows,
    format_screen_ref_args,
    format_tag_ref_args,
)
from .rebuild_parts.group_pass import restore_groups
from .rebuild_parts.io import (
    SOURCE_ROW_CHUNK,
    _load_source_widget_rows,
    _load_spec_and_provenance,
    _prepare_out_dir,
    _screen_entries,
    _sha256,
    _source_z_value_matches_row,
)
from .rebuild_parts.navigation import (
    _ANY_REF_NAMESPACE_PATTERN,
    _NATIVE_REF_TOKEN_PATTERN,
    NATIVE_REF_PATTERN,
    _build_no_source_navigation_targets,
    _builtin_target_of,
    _event_action,
    _normalized_action_type,
    _register_navigation_target,
    _remap_event_target,
    _rewrite_builtin_target,
    _shorthand_action_dicts,
    _widget_has_navigate,
    builtin_action_position,
    compiler_builtin_action_position,
    matching_builtin_action_position,
    remap_builtin_target,
    remap_native_args,
)
from .rebuild_parts.device import apply_project_metadata
from .rebuild_parts.properties import (
    _apply_screen_level_properties,
    _read_screen_props,
    _read_widget_props,
    _record_screen_property_skip,
    _screen_property_section,
    _write_optional_screen_property,
)
from .rebuild_parts.qss_sync import (
    find_alarm_bar_theme as _find_alarm_bar_theme,
    sync_alarm_bar_qss as _sync_alarm_bar_qss,
)
from .rebuild_parts.screen_pass import create_screens, warn_preserved_rows
from .rebuild_parts.state import RebuildState
from .rebuild_parts.tag_bindings import apply_spec_tag_bindings
from .rebuild_parts.widget_pass import create_widgets, load_source_rows
from .rebuild_parts.widgets import (
    _copy_widget_from_source,
    _rebuild_spec_groups,
    compile_widget_dict,
    screen_background_brush,
    shifted_pos,
)


def _spec_has_engineering_data(spec: dict[str, Any]) -> bool:
    return bool(
        spec.get("connections")
        or spec.get("tags")
        or spec.get("alarm_classes")
        or spec.get("alarms")
        or _find_alarm_bar_theme(spec) is not None
    )


def _write_spec_engineering_data(
    codec: NativeSqliteCodec,
    base_project: Path,
    out_project: Path,
    spec: dict[str, Any],
) -> dict[str, int]:
    """Write ``Connections`` -> ``Tags`` -> ``Alarms`` through the M0 lane.

    The plaintext working-copy bridge decrypts ``base_project``, writes the
    three engineering tables in one transaction, re-encrypts, and atomically
    replaces ``out_project`` (verified header + ``PRAGMA integrity_check``).
    Returns the resulting ``tag_name -> Tags.Id`` map (empty when the spec
    declares no engineering data).
    """

    if not _spec_has_engineering_data(spec):
        return {}
    try:
        with codec.open_working_db(
            base_project, out=out_project, force=True, write=True
        ) as con:
            connection_ids = _write_connection_rows(
                con, spec.get("connections") or []
            )
            tag_ids = _write_tag_rows(
                con, spec.get("tags") or [], connection_ids
            )
            if spec.get("alarm_classes"):
                _write_alarm_class_rows(con, spec.get("alarm_classes") or [])
            if spec.get("alarms"):
                _write_alarm_rows(con, spec.get("alarms") or [], tag_ids)
            _sync_alarm_bar_qss(con, spec)
            return tag_ids
    except EngineeringDataError as exc:
        raise HmiprojRebuildError(
            f"engineering data write failed: {exc}"
        ) from exc


def _rewrite_widget_tag_ids(
    codec: NativeSqliteCodec,
    out_project: Path,
    spec: dict[str, Any],
    widget_id_by_entry_index: dict[tuple[str, int, int], int],
    tag_ids: dict[str, int],
    warnings: list[str],
) -> int:
    """Force the written ``Screen.Data`` rows to carry the resolved ``tagId``.

    The compiler-DB bridge writes ``tagId`` only for catalog entries marked
    ``supports_tag_id``; BitButton/WordButton/BitIndicator/WordIndicator (which
    inherit ``tagId`` from ``AbstractItem``) and source-copied rows need this
    byte-exact post-pass.  Runs after the rebuild batch commit, so the rows are
    visible to a normal encrypted read.
    """

    if not tag_ids:
        return 0
    desired: dict[int, tuple[str, int]] = {}
    for entry in _screen_entries(spec):
        collection = entry["_collection"]
        collection_index = entry["_collection_index"]
        for index, widget in enumerate(entry.get("widgets") or []):
            if not isinstance(widget, dict):
                continue
            tag_name = widget.get("tag")
            if not isinstance(tag_name, str) or not tag_name:
                continue
            tag_id = tag_ids.get(tag_name)
            row_id = widget_id_by_entry_index.get(
                (collection, collection_index, index)
            )
            if tag_id is None or row_id is None:
                continue
            desired[int(row_id)] = (tag_name, int(tag_id))
    if not desired:
        return 0

    id_list = ", ".join(str(row_id) for row_id in sorted(desired))
    rows = codec.query(
        out_project,
        f'SELECT Id, Data IS NULL, hex(Data) FROM "Screen" WHERE Id IN ({id_list})',
    )
    updates: list[str] = []
    rewritten = 0
    for row in rows:
        row_id = int(row[0])
        is_null = row[1] in ("1", 1)
        if is_null or row_id not in desired:
            continue
        tag_name, tag_id = desired[row_id]
        blob = binascii.unhexlify(row[2] or "")
        try:
            new_blob = rewrite_widget_tag_id(blob, tag_id, qt_major=4)
        except EngineeringDataError as exc:
            warnings.append(
                f"widget row {row_id} (tag {tag_name!r}) tagId rewrite failed: {exc}"
            )
            continue
        if new_blob == blob:
            continue
        updates.append(
            f'UPDATE "Screen" SET Data = x\'{new_blob.hex()}\' WHERE Id = {row_id}'
        )
        rewritten += 1

    if not updates:
        return 0
    response = codec._execute(
        db_path=out_project,
        read_only=False,
        statements=updates,
        continue_on_error=True,
    )
    if not response.get("ok"):
        warnings.append(
            "widget tagId post-pass failed: "
            f"{response.get('error') or 'native sqlite bridge error'}"
        )
        return 0
    for index, result in enumerate(response.get("results") or []):
        error = (result or {}).get("error") if isinstance(result, dict) else None
        if error:
            warnings.append(
                f"widget tagId post-pass statement {index} failed: {error}"
            )
            rewritten -= 1
    return rewritten


_SCREEN_LIST_ROWS_SQL = (
    'SELECT sl.Id, sl.FolderId, sf.Name, sl.Name FROM "ScreenList" sl '
    'LEFT JOIN "ScreenFolder" sf ON sf.Id = sl.FolderId ORDER BY sl.Id'
)


def _guard_partial_clear(
    rows: list[list[Any]],
    spec_screen_ids: set[int],
    allow_partial: bool,
) -> tuple[list[int], list[dict[str, Any]]]:
    """Reject a source rebuild that would clear screens the spec never lists."""
    cleared, preserved = split_clear_screen_ids(rows, spec_screen_ids=spec_screen_ids)
    missing = [value for value in cleared if value not in spec_screen_ids]
    if missing and not allow_partial:
        total = len(cleared) + len(preserved)
        ids = ", ".join(map(str, missing))
        raise HmiprojRebuildError(
            f"Rebuild spec covers {total - len(missing)}/{total} base screen(s); "
            f"continuing would clear {len(missing)} screen(s) not listed in the "
            f"spec (ScreenList.Id: {ids}). Provide a complete ProjectSpec, or "
            "pass allow_partial=True to clear them intentionally."
        )
    return cleared, preserved


def rebuild_from_spec(
    spec_path: Path,
    source_project: Path | None = None,
    out_dir: Path | None = None,
    *,
    base_project: Path | None = None,
    codec: NativeSqliteCodec | None = None,
    qt_major: int = 4,
    force: bool = False,
    pos_tolerance: float = 1.0,
    allow_unsafe_widgets: bool = True,
    allow_partial: bool = False,
    transaction_mode: str = "single",
    align_z_value: bool = False,
    output_name: str | None = None,
) -> RebuildResult:
    """Rebuild a project copy from an exported spec (+ provenance side-car).

    With a ``source_project``, widget ``Data`` rows are copied verbatim from it
    (read-only) and the provenance side-car identifies the source rows;
    ``source_project`` is also the default ``base_project``.  With
    ``source_project=None`` (Phase 16), every widget row is compiled from the
    spec through the compiler-DB bridge
    (:func:`itpeasy.hmiproj.serialize.widget_row_data` +
    :meth:`HmiprojProject.add_widget_data`) and the side-car is not required —
    ``base_project`` must then be given explicitly.  Every visible screen of
    the copy is cleared first, then the spec screens/widgets/events are
    re-created with real ids.  Returns a :class:`RebuildResult` with the id
    maps and integrity checks.

    ``transaction_mode="single"`` (default) accumulates the clear pass and
    every write into one :class:`HmiprojWriteBatch` committed once, so the copy
    is all-or-nothing; ``"per-operation"`` keeps the legacy one-transaction
    per write flow (slower, used for equivalence checks).

    ``align_z_value`` is an explicit source-mode opt-in (default off): copied
    widget rows whose source ``zValue`` equals their source ``Screen.Id`` (the
    vendor convention) get ``zValue`` rewritten to the rebuilt row id, which
    preserves the source stacking order because rows are re-inserted in
    ``Screen.Id`` order.  A custom ``zValue``, a missing/non-double property,
    or a byte-guard failure keeps the source bytes and only adds a warning.
    ``--no-source`` ignores the flag: the compiler already writes
    ``zValue == new Screen.Id`` in spec order, which is not necessarily the
    source project's true Z order.

    In source mode, ``allow_partial=False`` refuses to clear base screens the
    spec does not list; ``allow_partial=True`` keeps the legacy behaviour.
    """

    if transaction_mode not in ("single", "per-operation"):
        raise HmiprojRebuildError(
            f"unknown transaction_mode {transaction_mode!r}; "
            "expected 'single' or 'per-operation'"
        )

    require_provenance = source_project is not None
    spec, provenance = _load_spec_and_provenance(
        Path(spec_path), require_provenance=require_provenance
    )
    if source_project is not None:
        source_project = Path(source_project)
        if not source_project.is_file():
            raise HmiprojRebuildError(f"source project not found: {source_project}")
    base = Path(base_project) if base_project is not None else source_project
    if base is None:
        raise HmiprojRebuildError(
            "base_project is required when source_project is None "
            "(there is no source project to default it from)"
        )
    if out_dir is None:
        raise HmiprojRebuildError("out_dir is required")

    unsafe_findings, unsafe_warnings = _find_unsafe_widgets(spec)
    if unsafe_findings and not allow_unsafe_widgets:
        summary = "; ".join(
            f"{item['screen']}.widget[{item['widget_index']}]"
            + (f" ({item['widget_name']})" if item.get("widget_name") else "")
            + f": {item['kind']} [{item['class_name']}]"
            for item in unsafe_findings
        )
        raise UnsafeWidgetError(
            f"Refusing to rebuild spec with {len(unsafe_findings)} context-dependent "
            f"crash widget(s): {summary}. "
            "Pass allow_unsafe_widgets=True (or omit --reject-unsafe-widgets) to proceed with warnings.",
            findings=unsafe_findings,
        )

    codec = codec if codec is not None else NativeSqliteCodec()

    provenance_by_row: dict[int, dict[str, Any]] = {}
    if provenance is not None:
        for entry in provenance.get("screens") or []:
            provenance_by_row[int(entry["source_screen_list_id"])] = entry

    # -- 0. partial-spec guard (source mode only) ----------------------------
    # Runs before ``_prepare_out_dir``, so a refusal creates no output copy.
    spec_screen_ids: set[int] = set()
    for entry in _screen_entries(spec):
        if not (
            source_project is not None
            and entry.get("screen_kind") in PRESERVED_SCREEN_KINDS
        ):
            try:
                spec_screen_ids.add(int(entry.get("screen_id")))
            except (TypeError, ValueError):
                pass
    base_rows: list[list[Any]] | None = None
    cleared_ids: list[int] = []
    preserved_rows: list[dict[str, Any]] = []
    if source_project is not None:
        base_rows = codec.query(base, _SCREEN_LIST_ROWS_SQL)
        cleared_ids, preserved_rows = _guard_partial_clear(
            base_rows, spec_screen_ids, allow_partial
        )
    out_project = _prepare_out_dir(base, Path(out_dir), force=force, output_name=output_name)
    project = HmiprojProject(codec=codec, path=out_project, qt_major=qt_major)

    warnings: list[str] = list(unsafe_warnings)

    # -- 0a. custom image assets -> <out_dir>/images/ ------------------------
    try:
        stage_project_images(
            spec,
            out_project.parent,
            spec_dir=Path(spec_path).resolve().parent,
            warnings=warnings,
        )
    except HmiprojAssetError as exc:
        raise HmiprojRebuildError(f"image asset staging failed: {exc}") from exc

    # -- 0. engineering data (Connections -> Tags -> Alarms) -----------------
    # The M0 plaintext lane writes the three tables before any screen work.
    # Widgets/events then resolve variable names to the real native tag ids;
    # source-copied widget rows get a byte-exact ``tagId`` post-pass later.
    tag_ids = _write_spec_engineering_data(codec, base, out_project, spec)
    if tag_ids:
        apply_spec_tag_bindings(spec, tag_ids, warnings)
    if source_project is None:
        # Only a side-car exported from a real project can claim the spec
        # describes a source Z order; a hand-written spec has no source Z.
        if provenance is not None and any(
            entry.get("widgets") for entry in _screen_entries(spec)
        ):
            warnings.append(
                "--no-source: widget rows are compiled in spec order and each "
                "receives zValue == its new Screen.Id; spec order is not "
                "necessarily the source project's true Z order (row order != "
                "true Z order)"
            )
        if align_z_value:
            warnings.append(
                "align_z_value is a source-mode option; --no-source already "
                "writes zValue == new Screen.Id (ignored)"
            )

    # -- 1. clear every visible screen of the copy ---------------------------
    # Candidate selection also reads the folder name so ``screen_in_screen`` /
    # ``keyboard`` rows (which the DSL cannot rebuild) survive the clear pass
    # unless the spec explicitly names their old id.  Source mode classified
    # the base rows for the partial guard above (the copy holds the same
    # inventory); the compiled path reads the freshly created copy.
    rows = (
        base_rows
        if base_rows is not None
        else codec.query(out_project, _SCREEN_LIST_ROWS_SQL)
    )
    if base_rows is None:
        cleared_ids, preserved_rows = split_clear_screen_ids(
            rows, spec_screen_ids=spec_screen_ids
        )
    warn_preserved_rows(preserved_rows, warnings)
    function_exists = project._function_table_exists()
    i18n_exists = False
    if source_project is None:
        i18n_rows = codec.query(
            out_project,
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'i18n'",
        )
        i18n_exists = bool(i18n_rows)

    batch: HmiprojWriteBatch | None = None
    writer: HmiprojProject | HmiprojWriteBatch = project
    if transaction_mode == "single":
        # The batch treats the cleared rows as already gone, so data
        # resolution and existence checks answer from the post-clear state.
        batch = project.begin_batch(excluded_screen_list_ids=cleared_ids)
        writer = batch
    if cleared_ids:
        clear_statements = build_clear_screen_statements(
            cleared_ids,
            function_table_exists=function_exists,
            i18n_table_exists=i18n_exists,
        )
        if batch is not None:
            batch.append_statements(clear_statements)
        else:
            project.apply_statement_batch(clear_statements)

    screen_id_map: dict[int, int] = {}
    name_to_new_id: dict[str, int] = {}
    #: ``(collection, collection_index)`` -> new ``ScreenList.Id``.  Used by
    #: the widget/Group passes when a hand-written ``--no-source`` spec omits
    #: the optional ``screen_id`` (the exported path keeps using
    #: ``screen_id_map`` for provenance lookup).
    new_screen_id_by_entry: dict[tuple[str, int], int] = {}

    state = RebuildState(
        spec=spec,
        provenance_by_row=provenance_by_row,
        source_project=source_project,
        codec=codec,
        project=project,
        writer=writer,
        qt_major=qt_major,
        pos_tolerance=pos_tolerance,
        align_z_value=align_z_value,
        warnings=warnings,
        rows=rows,
        cleared_ids=cleared_ids,
        preserved_rows=preserved_rows,
        screen_id_map=screen_id_map,
        name_to_new_id=name_to_new_id,
        new_screen_id_by_entry=new_screen_id_by_entry,
    )

    # -- 2. re-create screens (templates -> popups -> normal) ----------------
    create_screens(state)

    # -- 3. screen-level properties (bg_color / title_enabled) ---------------
    # Applied as a separate pass after every screen exists: writing one
    # screen's Data must not leak into a later same-kind create_screen copy.
    screen_property_report = _apply_screen_level_properties(
        writer,
        spec,
        screen_id_map,
        new_screen_id_by_entry=new_screen_id_by_entry,
        codec=codec,
        source_project=source_project,
        qt_major=qt_major,
        warnings=warnings,
    )
    if source_project is None:
        # Source mode keeps the base metadata row byte-for-byte; only the
        # compiled path can drift from the spec's project canvas/model.
        screen_property_report.update(
            apply_project_metadata(
                writer,
                spec,
                codec=codec,
                out_project=out_project,
                qt_major=qt_major,
                warnings=warnings,
            )
        )

    # -- 3a. compiler navigation targets (--no-source only) ------------------
    # Widget compilation resolves ``navigate``/``open_popup``/``close_popup``
    # actions by target name against these maps; the rebuilt ids are real ids,
    # so a name-only DSL no longer needs an explicit ``screen_id``.
    screen_targets: dict[str, tuple[int, str]] = {}
    popup_targets: dict[str, tuple[int, str]] = {}
    if source_project is None:
        screen_targets, popup_targets = _build_no_source_navigation_targets(
            spec,
            screen_id_map,
            preserved_rows,
            rows,
            cleared_ids,
            new_screen_id_by_entry=new_screen_id_by_entry,
        )
    state.screen_targets = screen_targets
    state.popup_targets = popup_targets

    # -- 4. create widgets (copy from source, or compile from the spec) ------
    load_source_rows(state)
    create_widgets(state)

    # -- 4a. Group rows ------------------------------------------------------
    # Source mode restores each provenance Group row by copying the source
    # Data and rewriting childIds in the original order (Phase 23).  The
    # --no-source path also honours screen-level DSL ``groups`` (Phase 26):
    # child names resolve to the ids the compiler just allocated and the
    # minimal Group stream is built from scratch.
    restore_groups(state)

    # -- 4b. native %6 map: source Screen.Id -> rebuilt Screen.Id ------------
    # source mode has the copy map directly.  --no-source compiles widgets
    # from the spec and has no runtime source id, but the export side-car
    # still records it, so provenance can bridge old row ids to the compiled
    # widget ids.  Without a side-car the map stays empty and %6 references
    # are kept as-is with a warning.
    native_widget_id_map = build_native_widget_id_map(state)

    # -- 5. re-create events with remapped targets ---------------------------
    create_events(state, native_widget_id_map)

    # -- 6. retarget the project start screen ---------------------------------
    start_name = spec.get("start_screen")
    if start_name:
        new_start = name_to_new_id.get(start_name)
        if new_start is not None:
            try:
                writer.set_screen_property(
                    METADATA_SCREEN_LIST_ID, "StartScreen", int(new_start)
                )
            except HmiprojProjectError as exc:
                warnings.append(f"StartScreen not retargeted: {exc}")
        else:
            warnings.append(
                f"start_screen {start_name!r} was not rebuilt; metadata row untouched"
            )

    # -- 6. one commit for the whole rebuild ---------------------------------
    if batch is not None:
        batch.commit()

    # -- 6a. byte-exact widget tagId post-pass --------------------------------
    # Compiled rows for classes the catalog does not mark ``supports_tag_id``
    # and source-copied rows keep their original tagId until this point.
    if tag_ids:
        _rewrite_widget_tag_ids(
            codec,
            out_project,
            spec,
            state.widget_id_by_entry_index,
            tag_ids,
            warnings,
        )

    integrity_rows = codec.query(out_project, "PRAGMA integrity_check")
    integrity_ok = bool(integrity_rows) and integrity_rows[0][0] == "ok"
    still_encrypted = is_encrypted(out_project.read_bytes()[:16])
    return RebuildResult(
        out_project=out_project,
        spec_path=Path(spec_path),
        source_project=source_project,
        base_project=base,
        screens_created=state.screens_created,
        widgets_created=state.widgets_created,
        events_created=state.events_created,
        screen_id_map=screen_id_map,
        widget_id_map=state.widget_id_map,
        cleared_screen_ids=tuple(cleared_ids),
        preserved_screen_ids=tuple(
            int(item["screen_list_id"]) for item in preserved_rows
        ),
        groups_rebuilt=state.groups_rebuilt,
        groups_skipped=state.groups_skipped,
        warnings=tuple(warnings),
        transactions=transaction_mode,
        integrity_ok=integrity_ok,
        still_encrypted=still_encrypted,
        source_sha256=None if source_project is None else _sha256(source_project),
        out_sha256=_sha256(out_project),
        screen_properties=screen_property_report,
        builtin_nav_remapped=state.builtin_nav_remapped,
        z_values_aligned=state.z_values_aligned,
        z_values_skipped=state.z_values_skipped,
    )
