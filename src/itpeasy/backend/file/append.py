"""Incremental append into an existing encrypted ``.hmiproj`` project.

Unlike :func:`itpeasy.backend.file.rebuild.rebuild_from_spec` (which clears and
re-creates every visible screen), this module adds a single normal screen or a
list of widgets to a copy of an existing project while keeping every
pre-existing row byte-for-byte unchanged:

* the base project directory is copied into a private staging directory, all
  writes happen there, and only a successful audited result is published to
  ``out_dir`` (a failure leaves ``out_dir`` untouched);
* new ``ScreenList.Id`` values follow the editor allocation helper
  (``MAX(Id < 40000) + 1``); new ``Screen.Id`` values stay globally unique
  (``MAX(global, target-screen) + 1``) so a per-screen append can never
  collide with a widget row owned by another screen;
* widget ``Data`` rows are compiled from Canonical DSL dicts through the
  compiler-DB bridge, receive ``zValue == Screen.Id``, and reuse the rebuild
  ``ScreenScene`` i18n rules; a screen's name is also written as a
  ``ClassName='ScreenList'`` / ``propName='name'`` i18n row;
* ``navigate_to`` / ``open_popup`` targets resolve by existing screen name (or
  id alias); non-built-in navigation is written as a ``function`` row exactly
  like the ``--no-source`` rebuild path, while a BitButton built-in switch
  stays the single carrier;
* bindings resolve names against the project's ``Tags.Name`` rows and, when a
  binding targets an untracked symbolic tag present in ``DevXml/*.xml`` for a
  ``*TagsAccess`` connection, that symbol is imported into ``Tags`` first
  (mirroring InoTouchPad's bind-to-import behaviour).

The resulting project is validated with a row-level SHA-256 audit: for every
table the base row multiset must be a subset of the output (only additions
allowed), every base ``(Screen.Id, SHA-256(Screen.Data))`` pair must survive,
and every new ``Screen.Data`` stream must parse with
:func:`itpeasy.qt.datastream.parse_property_stream`.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Iterable

from itpeasy.qt.datastream import parse_property_stream

from .assets import HmiprojAssetError, stage_project_images
from .codec import NativeSqliteCodec, ensure_write_target_allowed
from .devxml import (
    DevXmlConnection,
    DevXmlError,
    connection_metadata_from_project,
    project_tag_groups_from_project,
    resolve_devxml_tag_spec,
    resolve_tags_access_connection,
    tags_mapping_state_from_project,
    validate_symbol_xml,
)
from .header import is_encrypted
from .project import (
    HmiprojProject,
    HmiprojProjectError,
    I18N_DEFAULT_LOCALE_COLUMN,
    I18N_SCREEN_LIST_CLASS,
    ScreenKind,
    WIDGET_ID_LIMIT,
)
from .rebuild_parts.constants import PROJECT_SCREEN_SIZE_KEY
from .rebuild_parts.events import _write_event_rows
from .rebuild_parts.navigation import (
    _register_navigation_target,
    _shorthand_action_dicts,
)
from .rebuild_parts.widget_pass import _sync_widget_i18n
from .rebuild_parts.widgets import compile_widget_dict, screen_background_brush
from .serialize import (
    DEFAULT_BRIDGE_CANVAS,
    bit_button_nav_target,
    widget_class_and_row_data,
)
from .tags import (
    DEFAULT_ACQUISITION_CYCLE_ID,
    build_tag_row_values,
    match_tag_names,
    rewrite_widget_tag_id,
)

#: Property name under which InoTouchPad keeps a screen's translated name.
SCREEN_NAME_I18N_PROP = "name"

#: Default ROW-value canonicalizer: ``quote()`` keeps NULL distinct from the
#: text ``'NULL'`` and renders BLOBs as ``X'..'`` so binary columns survive the
#: text-only native bridge.
_TABLE_LIST_SQL = (
    "SELECT name, sql FROM sqlite_master WHERE type = 'table' "
    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
)

#: Upper bound on statements sent in one bridge request.  The whole audit is
#: normally two batches; the cap only guards pathological (very wide) projects
#: from building an oversized JSON payload.
_SNAPSHOT_BATCH_STATEMENTS = 200


class HmiprojAppendError(ValueError):
    """Raised when an incremental append cannot be validated or applied."""


def _quote_identifier(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _row_hash(values: Iterable[str | None]) -> str:
    """Hash one row with length-prefixed values so boundaries are unambiguous."""

    digest = hashlib.sha256()
    for value in values:
        if value is None:
            digest.update(b"\x00")
            continue
        data = str(value).encode("utf-8")
        digest.update(b"\x01")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _query_many(
    codec: Any, path: Path, statements: list[str]
) -> list[list[list[str | None]]]:
    """Run statements in one bridge request when the codec supports batching.

    Third-party codec doubles that only implement :meth:`query` keep working
    through the per-statement fallback, which receives the same prepared SQL.
    """

    if not statements:
        return []
    batch = getattr(codec, "query_many", None)
    if callable(batch):
        return batch(path, statements)
    return [codec.query(path, statement) for statement in statements]


def _snapshot_batches(
    codec: Any, path: Path, statements: list[str]
) -> list[list[list[str | None]]]:
    results: list[list[list[str | None]]] = []
    for start in range(0, len(statements), _SNAPSHOT_BATCH_STATEMENTS):
        results.extend(
            _query_many(
                codec, path, statements[start : start + _SNAPSHOT_BATCH_STATEMENTS]
            )
        )
    return results


def _table_snapshot(
    codec: Any, path: Path
) -> dict[str, dict[str, Any]]:
    """Return per-table ordered row hashes for the subset/equality audit.

    The audit used to issue one ``PRAGMA table_info`` plus one ``SELECT`` per
    table on both the base and output copies (roughly 350 bridge round trips for
    a 89-table project).  Both phases are now batched into a single request per
    copy, without changing which rows are hashed.
    """

    tables = [
        (str(row[0]), str(row[1] or ""))
        for row in codec.query(path, _TABLE_LIST_SQL)
        if row and row[0]
    ]
    if not tables:
        return {}

    pragma_results = _snapshot_batches(
        codec,
        path,
        [
            f"PRAGMA table_info({_quote_identifier(table_name)})"
            for table_name, _create_sql in tables
        ],
    )
    if len(pragma_results) != len(tables):
        raise HmiprojAppendError(
            "table snapshot PRAGMA batch returned "
            f"{len(pragma_results)} of {len(tables)} results"
        )

    snapshot: dict[str, dict[str, Any]] = {}
    select_statements: list[str] = []
    select_tables: list[str] = []
    for (table_name, create_sql), pragma_rows in zip(tables, pragma_results):
        columns = [row[1] for row in pragma_rows if row[1]]
        if not columns:
            snapshot[table_name] = {
                "row_count": 0,
                "row_hashes": (),
                "sha256": hashlib.sha256(b"").hexdigest(),
            }
            continue
        select = "SELECT " + ", ".join(
            f"quote({_quote_identifier(column)})" for column in columns
        )
        statement = f"{select} FROM {_quote_identifier(table_name)}"
        # WITHOUT ROWID tables have no rowid; detect them from the schema instead
        # of paying a failed bridge request for the fallback.
        if "WITHOUT ROWID" not in create_sql.upper():
            statement += " ORDER BY rowid"
        select_statements.append(statement)
        select_tables.append(table_name)

    row_results = _snapshot_batches(codec, path, select_statements)
    if len(row_results) != len(select_tables):
        raise HmiprojAppendError(
            "table snapshot SELECT batch returned "
            f"{len(row_results)} of {len(select_tables)} results"
        )
    for table_name, rows in zip(select_tables, row_results):
        ordered_hashes = [_row_hash(row) for row in rows]
        snapshot[table_name] = {
            "row_count": len(ordered_hashes),
            "row_hashes": tuple(sorted(ordered_hashes)),
            "sha256": hashlib.sha256(
                b"".join(bytes.fromhex(value) for value in ordered_hashes)
            ).hexdigest(),
        }
    return snapshot


def _image_snapshot(project_path: Path) -> dict[str, str]:
    """Return ``relative name -> SHA-256`` for every file under ``images/``."""

    images_dir = Path(project_path).parent / "images"
    if not images_dir.is_dir():
        return {}
    snapshot: dict[str, str] = {}
    for path in sorted(images_dir.rglob("*")):
        if not path.is_file():
            continue
        snapshot[path.relative_to(images_dir).as_posix()] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    return snapshot


def _screen_data_snapshot(
    codec: Any, path: Path
) -> dict[int, str | None]:
    """Return ``Screen.Id -> SHA-256(Screen.Data)`` (``None`` for NULL blobs)."""

    rows = codec.query(
        path,
        'SELECT Id, Data IS NULL, hex(Data) FROM "Screen" ORDER BY Id',
    )
    snapshot: dict[int, str | None] = {}
    for row in rows:
        row_id = int(row[0])
        is_null = row[1] in ("1", 1)
        snapshot[row_id] = (
            None
            if is_null
            else hashlib.sha256(bytes.fromhex(row[2] or "")).hexdigest()
        )
    return snapshot


def _compare_tables(
    base_tables: dict[str, dict[str, Any]],
    out_tables: dict[str, dict[str, Any]],
) -> tuple[list[str], dict[str, int]]:
    """Return audit problems and per-table added-row counts."""

    problems: list[str] = []
    added: dict[str, int] = {}
    for table in sorted(out_tables):
        if table not in base_tables:
            added[table] = int(out_tables[table]["row_count"])
    for table in sorted(base_tables):
        base_rows = Counter(base_tables[table]["row_hashes"])
        out = out_tables.get(table)
        if out is None:
            problems.append(f"table {table!r} disappeared from the output")
            continue
        out_rows = Counter(out["row_hashes"])
        missing = base_rows - out_rows
        if missing:
            problems.append(
                f"table {table!r}: {sum(missing.values())} base row(s) were "
                "modified or deleted"
            )
        added[table] = int(out["row_count"]) - int(base_tables[table]["row_count"])
    return problems, added


def _audit_append(
    codec: Any,
    base_project: Path,
    out_project: Path,
    *,
    qt_major: int = 4,
) -> dict[str, Any]:
    """Verify only additions happened and every new widget row parses."""

    base_tables = _table_snapshot(codec, base_project)
    out_tables = _table_snapshot(codec, out_project)
    problems, added = _compare_tables(base_tables, out_tables)

    base_screens = _screen_data_snapshot(codec, base_project)
    out_screens = _screen_data_snapshot(codec, out_project)
    for row_id, digest in base_screens.items():
        if out_screens.get(row_id) != digest:
            problems.append(
                f"Screen.Id={row_id} changed (Data SHA-256 "
                f"{digest or 'NULL'} -> {out_screens.get(row_id) or 'NULL'})"
            )
    new_ids = sorted(set(out_screens) - set(base_screens))
    parsed = 0
    for row_id in new_ids:
        rows = codec.query(
            out_project,
            f'SELECT Data IS NULL, hex(Data) FROM "Screen" WHERE Id = {int(row_id)}',
        )
        if not rows or rows[0][0] in ("1", 1):
            problems.append(f"new Screen.Id={row_id} has no Data blob")
            continue
        try:
            parse_property_stream(
                bytes.fromhex(rows[0][1] or ""), qt_major=int(qt_major)
            )
        except Exception as exc:  # noqa: BLE001 - the audit reports the defect
            problems.append(
                f"new Screen.Id={row_id} Data does not parse: {exc}"
            )
            continue
        parsed += 1

    integrity_rows = codec.query(out_project, "PRAGMA integrity_check")
    integrity_ok = bool(integrity_rows) and integrity_rows[0][0] == "ok"

    base_images = _image_snapshot(base_project)
    out_images = _image_snapshot(out_project)
    missing_images = sorted(set(base_images) - set(out_images))
    changed_images = sorted(
        name for name, digest in base_images.items() if out_images.get(name) not in (None, digest)
    )
    if missing_images:
        problems.append(f"image file(s) disappeared: {missing_images}")
    if changed_images:
        problems.append(f"image file(s) changed: {changed_images}")

    base_encrypted = is_encrypted(Path(base_project).read_bytes()[:16])
    out_encrypted = is_encrypted(Path(out_project).read_bytes()[:16])
    if base_encrypted and not out_encrypted:
        problems.append("output project is no longer encrypted")

    return {
        "passed": not problems,
        "problems": problems,
        "added_rows": added,
        "new_screen_row_ids": new_ids,
        "new_screen_rows_parsed": parsed,
        "base_tables": {
            name: {"rows": item["row_count"], "sha256": item["sha256"]}
            for name, item in sorted(base_tables.items())
        },
        "out_tables": {
            name: {"rows": item["row_count"], "sha256": item["sha256"]}
            for name, item in sorted(out_tables.items())
        },
        "integrity_ok": integrity_ok,
        "still_encrypted": out_encrypted,
        "source_encrypted": base_encrypted,
        "images": {
            "base_files": len(base_images),
            "out_files": len(out_images),
            "added": sorted(set(out_images) - set(base_images)),
        },
        "base_screen_data": {
            str(row_id): digest for row_id, digest in sorted(base_screens.items())
        },
        "out_screen_data": {
            str(row_id): digest for row_id, digest in sorted(out_screens.items())
        },
    }


def _stage_project(
    base_project: Path, out_dir: Path, *, force: bool, output_name: str
) -> tuple[Path, Path]:
    """Copy ``base_project``'s directory into a private staging directory."""

    base_project = Path(base_project)
    out_dir = Path(out_dir)
    if not base_project.is_file():
        raise HmiprojAppendError(f"base project .hmiproj not found: {base_project}")
    base_dir = base_project.parent
    if out_dir.exists():
        if not out_dir.is_dir():
            raise HmiprojAppendError(f"out_dir exists and is not a directory: {out_dir}")
        if out_dir.resolve() == base_dir.resolve():
            raise HmiprojAppendError(
                "out_dir must differ from the base project directory; "
                "the source project is never modified in place"
            )
        if any(out_dir.iterdir()) and not force:
            raise HmiprojAppendError(
                f"out_dir is not empty: {out_dir} (pass force=True to overwrite)"
            )
    else:
        out_dir.parent.mkdir(parents=True, exist_ok=True)

    staging = Path(
        tempfile.mkdtemp(prefix=".itpeasy-append-", dir=str(out_dir.parent))
    )
    try:
        shutil.copytree(base_dir, staging, dirs_exist_ok=True)
        out_project = staging / output_name
        if not out_project.is_file():
            # ``project_name`` renamed the output file: move the copied
            # database instead of leaving two .hmiproj files in the staging.
            if output_name != base_project.name:
                shutil.move(str(staging / base_project.name), str(out_project))
            else:  # pragma: no cover - defensive, copytree always copies it
                shutil.copy2(base_project, out_project)
        ensure_write_target_allowed(
            src=base_project, out=out_project, force=True
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return staging, out_project


def _replace_with_retry(src: Path, dst: Path, *, attempts: int = 4) -> None:
    """Retry ``os.replace`` briefly on transient Windows file-lock errors."""

    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.15 * (attempt + 1))


def _publish_project(staging: Path, out_dir: Path, output_name: str) -> Path:
    """Deliver the staged project directory to ``out_dir`` (project file atomically)."""

    out_dir = Path(out_dir)
    staged_project = staging / output_name
    if not out_dir.exists():
        try:
            _replace_with_retry(staging, out_dir)
            return out_dir / output_name
        except PermissionError:
            # On Windows, antivirus or a persistent helper process can hold a
            # brief directory handle that blocks renaming ``staging`` directly.
            # Fall back to creating ``out_dir`` and atomically replacing the
            # database file inside it.
            out_dir.mkdir(parents=True, exist_ok=True)

    # Existing (or fallback-created) directory: copy the auxiliary resources
    # first and only then replace the database file atomically, so a crash can
    # never leave a truncated .hmiproj behind.
    for child in staging.iterdir():
        if child.name == output_name:
            continue
        destination = out_dir / child.name
        if child.is_dir():
            shutil.copytree(child, destination, dirs_exist_ok=True)
        else:
            shutil.copy2(child, destination)

    target = out_dir / output_name
    temporary = out_dir / f".{output_name}.append-tmp"
    shutil.copy2(staged_project, temporary)
    _replace_with_retry(temporary, target)
    shutil.rmtree(staging, ignore_errors=True)
    return target


def _parse_canvas(raw: Any) -> tuple[float, float] | None:
    if not isinstance(raw, dict):
        return None
    try:
        width = float(raw.get("width"))
        height = float(raw.get("height"))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def _project_canvas(project: HmiprojProject) -> tuple[float, float]:
    """Read the project ``ScreenSize`` metadata canvas (default 1024x768)."""

    rows = project._query(
        'SELECT Data IS NULL, hex(Data) FROM "ScreenList" WHERE Id = -1'
    )
    if not rows or rows[0][0] in ("1", 1):
        return DEFAULT_BRIDGE_CANVAS
    try:
        properties = parse_property_stream(
            bytes.fromhex(rows[0][1] or ""), qt_major=project.qt_major
        )
    except Exception:  # noqa: BLE001 - unreadable metadata falls back to the default
        return DEFAULT_BRIDGE_CANVAS
    size = next(
        (prop.value for prop in properties if prop.key == PROJECT_SCREEN_SIZE_KEY),
        None,
    )
    if (
        isinstance(size, (tuple, list))
        and len(size) == 2
        and float(size[0]) > 0
        and float(size[1]) > 0
    ):
        return float(size[0]), float(size[1])
    return DEFAULT_BRIDGE_CANVAS


def _widget_name(widget: dict[str, Any]) -> str | None:
    value = widget.get("name")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _validate_widget_dicts(widgets: Any, *, expected: str) -> list[dict[str, Any]]:
    if widgets is None:
        return []
    if not isinstance(widgets, list):
        raise HmiprojAppendError(f"{expected} must be a list of widget objects")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, widget in enumerate(widgets):
        if not isinstance(widget, dict):
            raise HmiprojAppendError(f"{expected}[{index}] must be an object")
        name = _widget_name(widget)
        if name is not None:
            if name in seen:
                raise HmiprojAppendError(
                    f"{expected}[{index}] reuses widget name {name!r}; "
                    "names must be unique for bindings and events"
                )
            seen.add(name)
        result.append(dict(widget))
    return result


def _parse_bindings(
    raw: Any,
    *,
    widget_names: set[str],
    tag_ids: dict[str, int],
    field: str,
    pending_tag_names: Iterable[str] = (),
) -> dict[str, str]:
    """Validate ``[{"widget": name, "tag": name}]`` against the project tags."""

    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise HmiprojAppendError(f"{field} must be a list of {{widget, tag}} objects")
    pending_names = list(pending_tag_names)
    bindings: dict[str, str] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise HmiprojAppendError(f"{field}[{index}] must be an object")
        widget_name = item.get("widget")
        tag_name = item.get("tag")
        if not isinstance(widget_name, str) or not widget_name.strip():
            raise HmiprojAppendError(
                f"{field}[{index}] requires a non-empty 'widget' name"
            )
        if not isinstance(tag_name, str) or not tag_name.strip():
            raise HmiprojAppendError(
                f"{field}[{index}] requires a non-empty 'tag' name"
            )
        widget_name = widget_name.strip()
        tag_name = tag_name.strip()
        if widget_name not in widget_names:
            raise HmiprojAppendError(
                f"{field}[{index}] references widget {widget_name!r}, which is "
                "not part of the appended widget list"
            )
        if tag_name not in tag_ids:
            matches = match_tag_names(tag_ids, tag_name)
            if len(matches) == 1:
                tag_name = matches[0]
            elif len(matches) > 1:
                preview = ", ".join(repr(match) for match in matches[:8])
                raise HmiprojAppendError(
                    f"{field}[{index}] tag {tag_name!r} is ambiguous; match the "
                    f"full name: {preview}"
                )
            else:
                pending_matches = match_tag_names(pending_names, tag_name)
                if len(pending_matches) == 1:
                    tag_name = pending_matches[0]
                elif len(pending_matches) > 1:
                    preview = ", ".join(repr(match) for match in pending_matches[:8])
                    raise HmiprojAppendError(
                        f"{field}[{index}] DevXml symbol {tag_name!r} is ambiguous; "
                        f"match the full name: {preview}"
                    )
                else:
                    raise HmiprojAppendError(
                        f"{field}[{index}] references tag {tag_name!r}, which does "
                        "not exist in the project's Tags table or DevXml symbol "
                        "library. Short names also match the full "
                        "'Application.HMI.<name>' form."
                    )
        previous = bindings.get(widget_name)
        if previous is not None and previous != tag_name:
            raise HmiprojAppendError(
                f"{field} binds widget {widget_name!r} to both {previous!r} "
                f"and {tag_name!r}"
            )
        bindings[widget_name] = tag_name
    return bindings


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(int(value))
    if isinstance(value, float):
        return repr(float(value))
    if isinstance(value, str):
        return f"CAST(x'{value.encode('utf-8').hex()}' AS TEXT)"
    raise HmiprojAppendError(f"cannot render SQL value {value!r}")


def _resolve_pending_devxml_bindings(
    project: HmiprojProject,
    project_dir: Path,
    raw_bindings: Any,
    tag_ids: dict[str, int],
    *,
    xml_overrides: dict[int, Path] | None = None,
) -> tuple[dict[str, Any], tuple[list[DevXmlConnection], dict[int, str]] | None]:
    if not isinstance(raw_bindings, list):
        return {}, None
    if not (Path(project_dir) / "DevXml").is_dir() and not xml_overrides:
        return {}, None
    queries: list[str] = []
    for item in raw_bindings:
        if not isinstance(item, dict):
            continue
        raw_tag = item.get("tag")
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            continue
        query = raw_tag.strip()
        if query in tag_ids or match_tag_names(tag_ids, query):
            continue
        if query not in queries:
            queries.append(query)
    if not queries:
        return {}, None
    try:
        connections = connection_metadata_from_project(project)
        tag_groups = project_tag_groups_from_project(project)
    except Exception as exc:  # noqa: BLE001 - failure is surfaced clearly
        raise HmiprojAppendError(f"cannot read project connections for DevXml: {exc}") from exc
    pending: dict[str, Any] = {}
    for query in queries:
        try:
            spec = resolve_devxml_tag_spec(
                connections,
                tag_groups,
                Path(project_dir),
                query,
                xml_overrides=xml_overrides,
            )
        except DevXmlError as exc:
            raise HmiprojAppendError(f"tag binding: {exc}") from exc
        if spec is not None:
            pending[spec.name] = spec
    if not pending:
        return {}, (connections, tag_groups)
    return pending, (connections, tag_groups)


def _write_pending_devxml_tags(
    project: HmiprojProject,
    pending: dict[str, Any],
    *,
    metadata: tuple[list[DevXmlConnection], dict[int, str]],
) -> dict[str, int]:
    if not pending:
        return {}
    connections, tag_groups = metadata
    by_name = {connection.name: connection for connection in connections}
    columns = {
        str(row[1])
        for row in project._query('PRAGMA table_info("Tags")')
        if len(row) > 1 and row[1]
    }
    if not columns:
        raise HmiprojAppendError("project has no 'Tags' table to import DevXml symbols")
    max_rows = project._query(
        'SELECT COALESCE(MAX("Id"), 0) FROM "Tags" WHERE "Id" > 0'
    )
    max_id = 0
    if max_rows and max_rows[0] and max_rows[0][0] not in (None, ""):
        try:
            max_id = int(str(max_rows[0][0]))
        except ValueError:
            max_id = 0
    next_id = max(max_id + 1, 1)
    mapping_state = tags_mapping_state_from_project(project)
    mapping_cols = mapping_state[0] if mapping_state is not None else None
    next_mapping_tag_id = (mapping_state[1] + 1) if mapping_state is not None else 0
    statements: list[str] = []
    imported_ids: dict[str, int] = {}
    default_group = (
        2
        if 2 in tag_groups
        else (min((gid for gid in tag_groups if gid > 0), default=2))
    )
    for spec in pending.values():
        connection = by_name.get(str(spec.connection or ""))
        if connection is None:
            raise HmiprojAppendError(
                f"DevXml symbol {spec.name!r} references unknown connection "
                f"{spec.connection!r}"
            )
        group_id = (
            int(spec.group)
            if isinstance(spec.group, int) and not isinstance(spec.group, bool)
            and int(spec.group) > 0
            else default_group
        )
        try:
            values = build_tag_row_values(
                spec,
                tag_id=next_id,
                connection_id=connection.id,
                driver=connection.driver,
                group_id=group_id,
                cycle_id=DEFAULT_ACQUISITION_CYCLE_ID,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced as append failure
            raise HmiprojAppendError(
                f"cannot build Tags row for DevXml symbol {spec.name!r}: {exc}"
            ) from exc
        usable = {key: value for key, value in values.items() if key in columns}
        names_sql = ", ".join(_quote_identifier(key) for key in usable)
        values_sql = ", ".join(_sql_literal(value) for value in usable.values())
        statements.append(
            f'INSERT INTO "Tags" ({names_sql}) VALUES ({values_sql})'
        )
        if mapping_cols is not None:
            map_values = {
                "Id": next_id,
                "TagId": next_mapping_tag_id,
                "Name": spec.name,
                "GroupId": group_id,
            }
            usable_map = {
                key: value
                for key, value in map_values.items()
                if key in mapping_cols
            }
            map_names_sql = ", ".join(
                _quote_identifier(key) for key in usable_map
            )
            map_values_sql = ", ".join(
                _sql_literal(value) for value in usable_map.values()
            )
            statements.append(
                f'INSERT INTO "TagsMapping" ({map_names_sql}) VALUES ({map_values_sql})'
            )
            next_mapping_tag_id += 1
        imported_ids[spec.name] = next_id
        next_id += 1
    project._execute_write(["BEGIN", *statements, "COMMIT"])
    return imported_ids


def _resolve_target_screen(
    records: list[Any], target: Any
) -> tuple[int, str, str]:
    """Resolve ``target`` (screen name or ``ScreenList.Id``) to one screen."""

    if isinstance(target, bool) or target is None:
        raise HmiprojAppendError("target must be a screen name or ScreenList.Id")
    if isinstance(target, int) or (
        isinstance(target, str) and target.strip().isdigit()
    ):
        target_id = int(target)
        matches = [item for item in records if item.screen_list_id == target_id]
        if not matches:
            raise HmiprojAppendError(f"ScreenList.Id={target_id} does not exist")
        record = matches[0]
        return record.screen_list_id, record.name, str(record.kind)

    if not isinstance(target, str) or not target.strip():
        raise HmiprojAppendError("target must be a screen name or ScreenList.Id")
    name = target.strip()
    matches = [item for item in records if item.name == name]
    if not matches:
        raise HmiprojAppendError(f"screen {name!r} does not exist")
    if len(matches) > 1:
        ids = ", ".join(str(item.screen_list_id) for item in matches)
        raise HmiprojAppendError(
            f"screen name {name!r} is ambiguous (ScreenList.Id: {ids}); "
            "pass the numeric ScreenList.Id instead"
        )
    record = matches[0]
    return record.screen_list_id, record.name, str(record.kind)


def _navigation_maps(
    records: list[Any],
) -> tuple[dict[str, tuple[int, str]], dict[str, tuple[int, str]], dict[int, int], dict[str, int]]:
    """Build compiler target maps and identity id/name maps from existing screens."""

    screen_targets: dict[str, tuple[int, str]] = {}
    popup_targets: dict[str, tuple[int, str]] = {}
    screen_id_map: dict[int, int] = {}
    name_to_id: dict[str, int] = {}
    for record in records:
        screen_id = int(record.screen_list_id)
        if screen_id <= 0:
            continue
        name = str(record.name or "")
        kind = str(record.kind)
        mapping = (
            popup_targets if kind == str(ScreenKind.POPUP) else screen_targets
        )
        _register_navigation_target(
            mapping,
            name,
            screen_id,
            aliases=(screen_id,),
            overwrite_name=False,
        )
        screen_id_map[screen_id] = screen_id
        if name:
            name_to_id.setdefault(name, screen_id)
    return screen_targets, popup_targets, screen_id_map, name_to_id


def _write_screen_name_i18n(
    project: HmiprojProject, screen_list_id: int, name: str
) -> bool:
    """Insert/update the ``ScreenList.name`` i18n row for a new screen."""

    if not project.has_i18n_table():
        return False
    class_literal = project._text_literal(I18N_SCREEN_LIST_CLASS)
    ref_literal = project._text_literal(str(int(screen_list_id)))
    prop_literal = project._text_literal(SCREEN_NAME_I18N_PROP)
    text_literal = project._text_literal(name)
    locale_column = I18N_DEFAULT_LOCALE_COLUMN
    rows = project._query(
        f'SELECT Id FROM "i18n" WHERE ClassName = {class_literal} '
        f"AND RefId = {ref_literal} AND propName = {prop_literal} "
        "ORDER BY Id LIMIT 1"
    )
    if rows:
        statement = (
            f'UPDATE "i18n" SET "{locale_column}" = {text_literal} '
            f"WHERE Id = {int(rows[0][0])}"
        )
    else:
        statement = (
            f'INSERT INTO "i18n" ("ClassName", "RefId", "propName", "{locale_column}") '
            f"VALUES ({class_literal}, {ref_literal}, {prop_literal}, {text_literal})"
        )
    project._execute_write([statement])
    return True


def _compile_widget_rows(
    project: HmiprojProject,
    widget_dicts: list[dict[str, Any]],
    *,
    screen_list_id: int,
    screen_name: str,
    screen_kind: str,
    screen_targets: dict[str, tuple[int, str]],
    popup_targets: dict[str, tuple[int, str]],
    canvas: tuple[float, float],
    bindings: dict[str, str],
    tag_ids: dict[str, int],
) -> list[tuple[dict[str, Any], str, bytes]]:
    """Compile every widget dict and attach its resolved ``tagId`` bytes."""

    prepared: list[dict[str, Any]] = []
    for widget in widget_dicts:
        item = dict(widget)
        name = _widget_name(item)
        tag_name = bindings.get(name) if name else None
        if tag_name is not None:
            item["tag_id"] = int(tag_ids[tag_name])
        prepared.append(dict(compile_widget_dict(item)))

    try:
        rows = widget_class_and_row_data(
            prepared,
            canvas=canvas,
            qt_major=project.qt_major,
            screen_targets=screen_targets or None,
            popup_targets=popup_targets or None,
            screen_name=screen_name,
            screen_kind=screen_kind,
            screen_id=screen_list_id,
        )
    except Exception as exc:  # noqa: BLE001 - compile errors are user-facing
        raise HmiprojAppendError(
            f"widget compilation failed on screen {screen_name!r}: {exc}"
        ) from exc
    if len(rows) != len(prepared):  # pragma: no cover - bridge invariant
        raise HmiprojAppendError(
            f"compiler produced {len(rows)} rows for {len(prepared)} widgets"
        )

    result: list[tuple[dict[str, Any], str, bytes]] = []
    for item, (class_name, blob) in zip(prepared, rows):
        name = _widget_name(item)
        tag_name = bindings.get(name) if name else None
        if tag_name is not None:
            try:
                blob = rewrite_widget_tag_id(
                    blob, int(tag_ids[tag_name]), qt_major=project.qt_major
                )
            except Exception as exc:  # noqa: BLE001 - reported as an append failure
                raise HmiprojAppendError(
                    f"widget {name or class_name!r} cannot carry tagId for "
                    f"tag {tag_name!r}: {exc}"
                ) from exc
        result.append((item, class_name, blob))
    return result


def _insert_widget_rows(
    project: HmiprojProject,
    screen_list_id: int,
    screen_name: str,
    rows: list[tuple[dict[str, Any], str, bytes]],
    *,
    screen_id_map: dict[int, int],
    name_to_id: dict[str, int],
    warnings: list[str],
) -> tuple[list[int], int]:
    """Insert compiled rows and their i18n/event companions; return ids/events."""

    widget_ids: list[int] = []
    events_created = 0
    next_widget_id = project.next_widget_id_for_screen(screen_list_id)
    for item, class_name, blob in rows:
        if next_widget_id >= WIDGET_ID_LIMIT:
            raise HmiprojAppendError(
                f"no free Screen.Id below the system range {WIDGET_ID_LIMIT}"
            )
        name = _widget_name(item)
        try:
            widget_id = project.add_widget_data(
                screen_list_id,
                class_name,
                blob,
                name=name,
                update_group=False,
                widget_id=next_widget_id,
            )
        except HmiprojProjectError as exc:
            raise HmiprojAppendError(
                f"widget {name or class_name!r} insert failed: {exc}"
            ) from exc
        next_widget_id += 1
        widget_ids.append(widget_id)
        _sync_widget_i18n(
            project,
            widget_id,
            class_name,
            blob,
            item,
            qt_major=project.qt_major,
        )

        try:
            builtin_target = bit_button_nav_target(
                parse_property_stream(blob, qt_major=project.qt_major)
            )
        except Exception:  # noqa: BLE001 - copied verbatim rows stay untouched
            builtin_target = None
        shorthand = _shorthand_action_dicts(item)
        if builtin_target is not None:
            shorthand = [
                action
                for action in shorthand
                if str(action.get("type") or "") != "navigate"
            ]
        if shorthand:
            events_created += _write_event_rows(
                project,
                screen_list_id,
                widget_id,
                [{"trigger": "press", "actions": shorthand}],
                screen_id_map,
                name_to_id,
                warnings,
                screen_name=screen_name,
            )
        events_created += _write_event_rows(
            project,
            screen_list_id,
            widget_id,
            item.get("events") if isinstance(item.get("events"), list) else [],
            screen_id_map,
            name_to_id,
            warnings,
            screen_name=screen_name,
        )
    return widget_ids, events_created


def _stage_images(
    project_dict: dict[str, Any],
    out_project: Path,
    *,
    asset_dir: Path,
    warnings: list[str],
) -> list[str]:
    try:
        return stage_project_images(
            project_dict,
            out_project.parent,
            spec_dir=asset_dir,
            warnings=warnings,
        )
    except HmiprojAssetError as exc:
        raise HmiprojAppendError(f"image asset staging failed: {exc}") from exc


def _append_screen(
    project: HmiprojProject,
    *,
    screen: dict[str, Any],
    tag_bindings: Any,
    tag_ids: dict[str, int],
    records: list[Any],
    screen_targets: dict[str, tuple[int, str]],
    popup_targets: dict[str, tuple[int, str]],
    screen_id_map: dict[int, int],
    name_to_id: dict[str, int],
    warnings: list[str],
) -> dict[str, Any]:
    if not isinstance(screen, dict):
        raise HmiprojAppendError("'screen' must be a ScreenSpec object")
    raw_name = screen.get("screen_name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise HmiprojAppendError("'screen.screen_name' must be a non-empty string")
    name = raw_name.strip()
    kind = str(screen.get("screen_kind") or "normal").strip().lower()
    if kind != str(ScreenKind.NORMAL):
        raise HmiprojAppendError(
            f"unsupported screen_kind {kind!r}; itp_hmiproj_append only creates "
            "normal screens (popups/templates/screen-in-screens/keyboards are "
            "not supported)"
        )
    duplicates = [item for item in records if item.name == name]
    if duplicates:
        ids = ", ".join(str(item.screen_list_id) for item in duplicates)
        raise HmiprojAppendError(
            f"screen {name!r} already exists (ScreenList.Id: {ids}); "
            "append requires a unique screen name"
        )
    widget_dicts = _validate_widget_dicts(screen.get("widgets"), expected="screen.widgets")
    widget_names = {
        value for value in (_widget_name(widget) for widget in widget_dicts) if value
    }
    bindings = _parse_bindings(
        tag_bindings,
        widget_names=widget_names,
        tag_ids=tag_ids,
        field="tag_bindings",
    )

    new_screen_id = project.create_screen(str(ScreenKind.NORMAL), name)
    screen_id_map[int(new_screen_id)] = int(new_screen_id)
    name_to_id[name] = int(new_screen_id)
    _register_navigation_target(
        screen_targets,
        name,
        int(new_screen_id),
        aliases=(new_screen_id,),
        overwrite_name=True,
    )

    warnings_local: list[str] = []
    bg_color = screen.get("bg_color")
    if isinstance(bg_color, str) and bg_color.strip():
        try:
            project.set_screen_property(
                new_screen_id,
                "backgroundBrush",
                screen_background_brush(bg_color.strip()),
            )
        except HmiprojProjectError as exc:
            warnings_local.append(
                f"screen {name!r}: bg_color {bg_color!r} not written: {exc}"
            )
    if screen.get("groups"):
        warnings_local.append(
            f"screen {name!r}: 'groups' are not supported by incremental append; ignored"
        )
    if screen.get("templates"):
        warnings_local.append(
            f"screen {name!r}: 'templates' are not supported by incremental append; ignored"
        )
    if not widget_dicts:
        warnings_local.append(f"screen {name!r} was created without widgets")

    _write_screen_name_i18n(project, new_screen_id, name)

    canvas = _parse_canvas(screen.get("canvas")) or _project_canvas(project)
    rows = _compile_widget_rows(
        project,
        widget_dicts,
        screen_list_id=int(new_screen_id),
        screen_name=name,
        screen_kind=str(ScreenKind.NORMAL),
        screen_targets=screen_targets,
        popup_targets=popup_targets,
        canvas=canvas,
        bindings=bindings,
        tag_ids=tag_ids,
    )
    widget_ids, events_created = _insert_widget_rows(
        project,
        int(new_screen_id),
        name,
        rows,
        screen_id_map=screen_id_map,
        name_to_id=name_to_id,
        warnings=warnings,
    )
    screen_events = screen.get("screen_events")
    if isinstance(screen_events, list) and screen_events:
        events_created += _write_event_rows(
            project,
            int(new_screen_id),
            -1,
            screen_events,
            screen_id_map,
            name_to_id,
            warnings,
            screen_name=name,
        )
    warnings.extend(warnings_local)
    return {
        "screen_list_id": int(new_screen_id),
        "screen_name": name,
        "widget_ids": widget_ids,
        "events_created": events_created,
        "tag_bindings": bindings,
    }


def _append_widgets(
    project: HmiprojProject,
    *,
    target: Any,
    widgets: Any,
    bindings_raw: Any,
    tag_ids: dict[str, int],
    records: list[Any],
    screen_targets: dict[str, tuple[int, str]],
    popup_targets: dict[str, tuple[int, str]],
    screen_id_map: dict[int, int],
    name_to_id: dict[str, int],
    warnings: list[str],
) -> dict[str, Any]:
    target_id, screen_name, screen_kind = _resolve_target_screen(records, target)
    widget_dicts = _validate_widget_dicts(widgets, expected="widgets")
    if not widget_dicts:
        raise HmiprojAppendError("'widgets' must be a non-empty list")
    widget_names = {
        value for value in (_widget_name(widget) for widget in widget_dicts) if value
    }
    bindings = _parse_bindings(
        bindings_raw,
        widget_names=widget_names,
        tag_ids=tag_ids,
        field="bindings",
    )

    canvas = _project_canvas(project)
    rows = _compile_widget_rows(
        project,
        widget_dicts,
        screen_list_id=int(target_id),
        screen_name=screen_name,
        screen_kind=screen_kind,
        screen_targets=screen_targets,
        popup_targets=popup_targets,
        canvas=canvas,
        bindings=bindings,
        tag_ids=tag_ids,
    )
    new_rows = _insert_widget_rows(
        project,
        int(target_id),
        screen_name,
        rows,
        screen_id_map=screen_id_map,
        name_to_id=name_to_id,
        warnings=warnings,
    )
    return {
        "screen_list_id": int(target_id),
        "screen_name": screen_name,
        "screen_kind": screen_kind,
        "widget_ids": new_rows[0],
        "events_created": new_rows[1],
        "tag_bindings": bindings,
    }


def append_to_hmiproj(
    base_project: str | Path,
    out_dir: str | Path,
    *,
    action: str,
    screen: dict[str, Any] | None = None,
    widgets: list[dict[str, Any]] | None = None,
    target: str | int | None = None,
    tag_bindings: list[dict[str, Any]] | None = None,
    bindings: list[dict[str, Any]] | None = None,
    devxml_path: str | Path | None = None,
    devxml_connection: str | int | None = None,
    project_name: str | None = None,
    force: bool = False,
    codec: Any = None,
) -> dict[str, Any]:
    """Append a normal screen or widgets to a copy of an existing ``.hmiproj``.

    ``action="screen"`` creates one new normal screen (plus its widgets and
    i18n rows); ``action="widgets"`` appends widgets to an existing screen.
    The source project is never modified, and nothing is published to
    ``out_dir`` unless the row-level audit passes.

    ``project_name`` overrides the output ``.hmiproj`` file name (defaults to
    the base project's name).  ``codec`` is injectable for tests; production
    callers use :class:`~itpeasy.backend.file.codec.NativeSqliteCodec`.
    """

    mode = str(action or "").strip().lower()
    if mode not in ("screen", "widgets"):
        raise HmiprojAppendError(
            f"unsupported action {action!r} (expected 'screen' or 'widgets')"
        )
    base = Path(base_project)
    destination = Path(out_dir)
    active_codec = codec if codec is not None else NativeSqliteCodec()

    output_name = base.name
    if project_name is not None:
        candidate = str(project_name).strip()
        if not candidate:
            raise HmiprojAppendError("project_name must not be empty")
        if (
            "/" in candidate
            or "\\" in candidate
            or ".." in candidate
            or Path(candidate).name != candidate
        ):
            raise HmiprojAppendError(
                f"project_name {project_name!r} must be a plain file name"
            )
        output_name = candidate if candidate.lower().endswith(".hmiproj") else f"{candidate}.hmiproj"

    # -- read-only preflight -------------------------------------------------
    if not base.is_file():
        raise HmiprojAppendError(f"base project .hmiproj not found: {base}")
    ensure_write_target_allowed(
        src=base, out=destination / output_name, force=True
    )
    source = HmiprojProject(codec=active_codec, path=base, qt_major=4)
    records = source.list_screens()
    tag_ids = source.tag_ids_by_name()
    screen_targets, popup_targets, screen_id_map, name_to_id = _navigation_maps(records)

    warnings: list[str] = []
    xml_overrides: dict[int, Path] | None = None
    devxml_synced_info: dict[str, Any] | None = None
    if devxml_path is not None and str(devxml_path).strip():
        try:
            resolved_xml, parsed_index = validate_symbol_xml(str(devxml_path).strip())
            connections = connection_metadata_from_project(source)
            target_conn = resolve_tags_access_connection(
                connections, devxml_connection
            )
        except DevXmlError as exc:
            raise HmiprojAppendError(f"devxml_path: {exc}") from exc
        xml_overrides = {target_conn.id: resolved_xml}
        devxml_synced_info = {
            "connection_id": target_conn.id,
            "connection_name": target_conn.name,
            "driver": target_conn.driver,
            "target_xml_relpath": f"DevXml/{target_conn.id}.xml",
            "source_xml_path": str(resolved_xml),
            "symbol_count": len(parsed_index.symbols),
        }

    pending_tags: dict[str, Any] = {}
    devxml_metadata: tuple[list[DevXmlConnection], dict[int, str]] | None = None
    if mode == "screen":
        if screen is None:
            raise HmiprojAppendError("action='screen' requires 'screen'")
        if widgets is not None:
            raise HmiprojAppendError("action='screen' ignores 'widgets'; put widgets inside 'screen'")
        if bindings is not None and tag_bindings is None:
            tag_bindings = bindings
        # Structural validation runs before any staging copy is made.
        screen_widgets = _validate_widget_dicts(
            (screen or {}).get("widgets"), expected="screen.widgets"
        )
        pending_tags, devxml_metadata = _resolve_pending_devxml_bindings(
            source,
            base.parent,
            tag_bindings,
            tag_ids,
            xml_overrides=xml_overrides,
        )
        _parse_bindings(
            tag_bindings,
            widget_names={
                value
                for value in (_widget_name(item) for item in screen_widgets)
                if value
            },
            tag_ids=tag_ids,
            field="tag_bindings",
            pending_tag_names=pending_tags,
        )
    else:
        if screen is not None:
            raise HmiprojAppendError("action='widgets' does not accept 'screen'")
        _resolve_target_screen(records, target)
        widget_dicts = _validate_widget_dicts(widgets, expected="widgets")
        if not widget_dicts:
            raise HmiprojAppendError("'widgets' must be a non-empty list")
        if tag_bindings is not None and bindings is None:
            bindings = tag_bindings
        pending_tags, devxml_metadata = _resolve_pending_devxml_bindings(
            source,
            base.parent,
            bindings,
            tag_ids,
            xml_overrides=xml_overrides,
        )
        _parse_bindings(
            bindings,
            widget_names={
                value
                for value in (_widget_name(item) for item in widget_dicts)
                if value
            },
            tag_ids=tag_ids,
            field="bindings",
            pending_tag_names=pending_tags,
        )

    staging, out_project = _stage_project(
        base, destination, force=bool(force), output_name=output_name
    )
    try:
        if xml_overrides:
            staged_devxml = staging / "DevXml"
            staged_devxml.mkdir(parents=True, exist_ok=True)
            for conn_id, xml_src in xml_overrides.items():
                shutil.copy2(xml_src, staged_devxml / f"{int(conn_id)}.xml")
        project = HmiprojProject(codec=active_codec, path=out_project, qt_major=4)
        imported_tag_ids: dict[str, int] = {}
        if pending_tags and devxml_metadata is not None:
            imported_tag_ids = _write_pending_devxml_tags(
                project, pending_tags, metadata=devxml_metadata
            )
            tag_ids.update(imported_tag_ids)
            warnings.append(
                f"auto-imported {len(imported_tag_ids)} tag(s) from DevXml: "
                + ", ".join(sorted(imported_tag_ids))
            )
        if mode == "screen":
            assert screen is not None
            asset_spec = {"screens": [screen]}
            staged_images = _stage_images(
                asset_spec,
                out_project,
                asset_dir=base.parent,
                warnings=warnings,
            )
            details = _append_screen(
                project,
                screen=screen,
                tag_bindings=tag_bindings,
                tag_ids=tag_ids,
                records=records,
                screen_targets=screen_targets,
                popup_targets=popup_targets,
                screen_id_map=screen_id_map,
                name_to_id=name_to_id,
                warnings=warnings,
            )
        else:
            assert widgets is not None
            asset_spec = {"screens": [{"screen_kind": "normal", "widgets": widgets}]}
            staged_images = _stage_images(
                asset_spec,
                out_project,
                asset_dir=base.parent,
                warnings=warnings,
            )
            details = _append_widgets(
                project,
                target=target,
                widgets=widgets,
                bindings_raw=bindings,
                tag_ids=tag_ids,
                records=records,
                screen_targets=screen_targets,
                popup_targets=popup_targets,
                screen_id_map=screen_id_map,
                name_to_id=name_to_id,
                warnings=warnings,
            )

        audit = _audit_append(
            active_codec, base, out_project, qt_major=project.qt_major
        )
        if not audit["passed"]:
            raise HmiprojAppendError(
                "append audit failed: " + "; ".join(audit["problems"])
            )
        published = _publish_project(staging, destination, output_name)
        staging = None
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)

    payload: dict[str, Any] = {
        "ok": True,
        "action": mode,
        "base_project": str(base),
        "out_dir": str(destination),
        "out_project": str(published),
        "project_name": Path(output_name).stem,
        **details,
        "images_staged": staged_images,
        "tags_imported": sorted(imported_tag_ids),
        **(
            {"devxml_synced": devxml_synced_info}
            if devxml_synced_info is not None
            else {}
        ),
        "warnings": warnings,
        "audit": audit,
    }
    return payload


__all__ = [
    "HmiprojAppendError",
    "SCREEN_NAME_I18N_PROP",
    "append_to_hmiproj",
]