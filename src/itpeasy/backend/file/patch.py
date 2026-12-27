"""Non-destructive surgical patch engine for ``.hmiproj`` projects (M2).

The engine edits an existing encrypted project copy in place, touching only the
rows/columns named by the requested operations.  Every other table row and
every other control's ``Screen.Data`` blob must stay byte-identical; both
invariants are verified before the output is published:

1. the source project is snapshotted (per-table ordered-row SHA-256 plus
   ``(Screen.Id, SHA-256(Screen.Data))``);
2. all operations run in one native-SQLite transaction on a decrypted working
   copy;
3. the re-encrypted output is re-opened and snapshotted again; the readback
   must equal the in-transaction state *and* may only differ from the source in
   the tables/controls the operations declared.

A failed audit deletes the staged output and raises :class:`HmiprojPatchError`;
the source project is never modified and a pre-existing ``out`` file survives a
failed patch (the output is published with an atomic replace only after the
audit passes).

Supported operations (canonical snake_case, with common camelCase aliases):

``set_control_text``, ``move_control``, ``delete_control``,
``rename_screen``, ``set_connection_ip``, ``set_tag_start_value``,
``update_tag_address``, ``rename_tag``, ``bind_control_tag``,
``bind_screen_navigation``, ``set_screen_bg_color``.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
from typing import Any, Sequence
from uuid import uuid4

from itpeasy.qt.datastream import (
    QBrushValue,
    QColorValue,
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
    read_qstring,
    read_qvariant,
    write_qstring,
)

from .codec import (
    HmiprojSafetyError,
    NativeSqliteCodec,
    ensure_write_target_allowed,
)
from .connections import EngineeringDataError
from .devxml import (
    DevXmlError,
    ensure_devxml_tag,
    sync_devxml_on_connection,
)
from .project.components import rewrite_screen_property, rewrite_widget_position
from .project.errors import HmiprojProjectError
from .serialize import (
    BIT_BUTTON_NAV_MODE,
    SerializeBridgeError,
    rewrite_widget_screen_ref,
)
from .tags import (
    QVARIANT_BOOL,
    QVARIANT_INT,
    insert_widget_properties,
    match_tag_names,
    rewrite_widget_int_property,
    rewrite_widget_tag_id,
)

# ---------------------------------------------------------------------------
# Protocol constants
# ---------------------------------------------------------------------------

#: QVariant metatype id of ``QString``.
QT_TYPE_QSTRING = 10
#: QVariant metatype id of ``QBrush``.
QT_TYPE_QBRUSH = 66
#: QVariant metatype id of ``QColor`` (ITP normalizes it to QBrush on save).
QT_TYPE_QCOLOR = 67

#: Tag ``DataType`` values observed in V1R7C03SPC2 projects.
TAG_TYPE_BIT = 9
TAG_TYPE_WORD = 3
TAG_TYPE_UINT16 = 4
TAG_TYPE_INT32 = 5
TAG_TYPE_FLOAT = 7
TAG_TYPE_DOUBLE = 8
TAG_TYPE_STRING = 10

_TAG_TYPE_NAMES: dict[int, str] = {
    TAG_TYPE_BIT: "Bit",
    TAG_TYPE_WORD: "Word/Int16",
    TAG_TYPE_UINT16: "UInt16",
    TAG_TYPE_INT32: "Int32",
    TAG_TYPE_FLOAT: "Float",
    TAG_TYPE_DOUBLE: "Double",
    TAG_TYPE_STRING: "String",
}

_NUMERIC_TAG_TYPES = frozenset(
    {TAG_TYPE_WORD, TAG_TYPE_UINT16, TAG_TYPE_INT32, TAG_TYPE_FLOAT, TAG_TYPE_DOUBLE}
)
_BIT_OR_WORD_TAG_TYPES = frozenset({TAG_TYPE_BIT, TAG_TYPE_WORD, TAG_TYPE_UINT16})
_BIT_INTEGRAL_TAG_TYPES = frozenset(
    {TAG_TYPE_BIT, TAG_TYPE_WORD, TAG_TYPE_UINT16, TAG_TYPE_INT32}
)
_WORD_INTEGRAL_TAG_TYPES = frozenset(
    {TAG_TYPE_WORD, TAG_TYPE_UINT16, TAG_TYPE_INT32}
)
_WORD_UNSIGNED_TAG_TYPES = frozenset({TAG_TYPE_WORD, TAG_TYPE_UINT16})
_BIT_TAG_TYPES = frozenset({TAG_TYPE_BIT})
_STRING_TAG_TYPES = frozenset({TAG_TYPE_STRING})

#: Native class -> scalar DataType set accepted by ``bind_control_tag``.
CONTROL_TAG_TYPES: dict[str, frozenset[int]] = {
    "NumberIOField": _NUMERIC_TAG_TYPES,
    "StringIOField": _STRING_TAG_TYPES,
    "ProgressBarItem": _NUMERIC_TAG_TYPES,
    "Bar": _NUMERIC_TAG_TYPES,
    "Slider": _NUMERIC_TAG_TYPES,
    "Knob": _NUMERIC_TAG_TYPES,
    "Gauge": _NUMERIC_TAG_TYPES,
    "Meter": _NUMERIC_TAG_TYPES,
    "LedLightItem": _NUMERIC_TAG_TYPES,
    "BitIndicator": _BIT_INTEGRAL_TAG_TYPES,
    "WordIndicator": _WORD_INTEGRAL_TAG_TYPES,
    "WordButton": _WORD_UNSIGNED_TAG_TYPES,
    # BitButton defaults to bit/integral; a momentary button (writeTagMode=3)
    # is narrowed to Bit below.
    "BitButton": _BIT_OR_WORD_TAG_TYPES,
}

LANG_ALIASES: dict[str, str] = {
    "en_us": "i18n_1",
    "en": "i18n_1",
    "zh_cn": "i18n_2",
    "zh": "i18n_2",
    "zh_tw": "i18n_3",
}

_IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$"
)
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LANG_COL_RE = re.compile(r"^i18n_(\d+)$")
_ARGS_RE = re.compile(r"^\(([^#%)]+)#(\d+)%(\d+)(.*)\)$")

_TOP_LEVEL_SIDECAR_FILES = (
    "projectInfo.xml",
    "version",
    "iot.ini",
    "alarmtable.db",
)
_TOP_LEVEL_SIDECAR_SKIP = frozenset(
    {"obj", ".git", ".svn", ".hg", "__pycache__", "backup", "backups", "_backup"}
)


# ---------------------------------------------------------------------------
# Public data structures
# ---------------------------------------------------------------------------


class HmiprojPatchError(ValueError):
    """Raised when a patch is invalid, target rows are missing, constraints
    conflict, or the pre/post audit detects an unexpected change.

    The engine is fail-closed: it never silently skips an operation or
    publishes a partially verified output.
    """


@dataclass(slots=True)
class PatchOpResult:
    """Outcome of one patch operation."""

    index: int
    op: str
    target: str
    summary: str
    touched_tables: tuple[str, ...]
    changed: bool
    details: dict[str, Any] | None = None


@dataclass(slots=True)
class PatchAuditSummary:
    """Result of the source-vs-output table/control audit."""

    tables_checked: int
    tables_changed: tuple[str, ...]
    unexpected_table_changes: tuple[str, ...]
    untouched_controls_verified: int
    passed: bool


@dataclass(slots=True)
class PatchResult:
    """Published patch result."""

    source_path: Path
    output_path: Path
    operations: tuple[PatchOpResult, ...]
    audit: PatchAuditSummary

    def to_dict(self) -> dict[str, Any]:
        """Return a UTF-8/JSON-safe representation."""

        return {
            "source_path": str(self.source_path),
            "output_path": str(self.output_path),
            "operations": [
                {
                    "index": item.index,
                    "op": item.op,
                    "target": item.target,
                    "summary": item.summary,
                    "touched_tables": list(item.touched_tables),
                    "changed": item.changed,
                    **(
                        {"details": item.details}
                        if item.details is not None
                        else {}
                    ),
                }
                for item in self.operations
            ],
            "audit": {
                "tables_checked": self.audit.tables_checked,
                "tables_changed": list(self.audit.tables_changed),
                "unexpected_table_changes": list(
                    self.audit.unexpected_table_changes
                ),
                "untouched_controls_verified": self.audit.untouched_controls_verified,
                "passed": self.audit.passed,
            },
        }


@dataclass(slots=True)
class _OpOutcome:
    """Internal outcome: public result plus the Screen rows the op was allowed
    to touch/remove (the byte-level audit uses this allow-list)."""

    result: PatchOpResult
    screen_ids: tuple[int, ...] = ()
    removed_screen_ids: tuple[int, ...] = ()


#: Project directory of the active :func:`apply_hmiproj_patch` call.  Bind
#: operations use it to resolve DevXml symbols when ``Tags`` does not carry the
#: variable yet; ``apply_patch_on_connection`` has no project directory.
_ACTIVE_PROJECT_DIR: ContextVar[Path | None] = ContextVar(
    "itpeasy_patch_project_dir", default=None
)

#: Per-call ``connection_id -> synced_xml_path`` map populated by
#: ``sync_devxml`` ops so subsequent ``bind_control_tag`` ops in the same
#: batch resolve brand-new symbols immediately and publication copies the XML
#: into ``<out_dir>/DevXml/<connection_id>.xml`` only after the audit passes.
_ACTIVE_DEVXML_OVERRIDES: ContextVar[dict[int, Path] | None] = ContextVar(
    "itpeasy_patch_devxml_overrides", default=None
)


@dataclass(slots=True)
class _DbSnapshot:
    """Value-level snapshot used for non-destructive auditing."""

    table_digests: dict[str, str]
    screen_hashes: dict[int, str]
    screen_classes: dict[int, str | None]


# ---------------------------------------------------------------------------
# Operation registry / normalisation
# ---------------------------------------------------------------------------

_OP_ALIASES: dict[str, str] = {
    "set_control_text": "set_control_text",
    "setControlText": "set_control_text",
    "move_control": "move_control",
    "moveControl": "move_control",
    "delete_control": "delete_control",
    "deleteControl": "delete_control",
    "rename_screen": "rename_screen",
    "renameScreen": "rename_screen",
    "set_connection_ip": "set_connection_ip",
    "setConnectionIp": "set_connection_ip",
    "setConnectionIP": "set_connection_ip",
    "set_tag_start_value": "set_tag_start_value",
    "setTagStartValue": "set_tag_start_value",
    "update_tag_address": "update_tag_address",
    "updateTagAddress": "update_tag_address",
    "updatePlcTag": "update_tag_address",
    "rename_tag": "rename_tag",
    "renameTag": "rename_tag",
    "bind_control_tag": "bind_control_tag",
    "bindControlTag": "bind_control_tag",
    "bind_screen_navigation": "bind_screen_navigation",
    "bindScreenNavigation": "bind_screen_navigation",
    "set_screen_bg_color": "set_screen_bg_color",
    "setScreenBgColor": "set_screen_bg_color",
    "sync_devxml": "sync_devxml",
    "syncDevXml": "sync_devxml",
    "import_symbol_xml": "sync_devxml",
    "importSymbolXml": "sync_devxml",
}

_OP_FIELDS: dict[str, frozenset[str]] = {
    "set_control_text": frozenset({"screen", "control", "text", "lang"}),
    "move_control": frozenset(
        {"screen", "control", "x", "y", "dx", "dy"}
    ),
    "delete_control": frozenset({"screen", "control"}),
    "rename_screen": frozenset({"screen", "new_name"}),
    "set_connection_ip": frozenset({"connection", "ip"}),
    "set_tag_start_value": frozenset({"tag", "start_value"}),
    "update_tag_address": frozenset(
        {"tag", "address", "cycle_id", "comment"}
    ),
    "rename_tag": frozenset({"tag", "new_name"}),
    "bind_control_tag": frozenset(
        {"screen", "control", "tag", "write_tag_mode"}
    ),
    "bind_screen_navigation": frozenset(
        {"screen", "control", "target_screen", "trigger"}
    ),
    "set_screen_bg_color": frozenset({"screen", "bg_color"}),
    "sync_devxml": frozenset(
        {"xml_path", "connection", "symbols", "fail_on_missing_tags"}
    ),
}

_COMMON_FIELD_ALIASES: dict[str, str] = {
    "screenName": "screen",
    "controlName": "control",
    "tagName": "tag",
    "connectionName": "connection",
    "targetScreenName": "target_screen",
}

_OP_FIELD_ALIASES: dict[str, dict[str, str]] = {
    "set_control_text": {"language": "lang"},
    "rename_screen": {"from": "screen", "to": "new_name", "newName": "new_name"},
    "set_connection_ip": {"connectionName": "connection"},
    "set_tag_start_value": {"startValue": "start_value", "value": "start_value"},
    "update_tag_address": {"cycleId": "cycle_id", "cycle": "cycle_id"},
    "rename_tag": {
        "from": "tag",
        "to": "new_name",
        "newName": "new_name",
        "tagName": "tag",
    },
    "bind_control_tag": {
        "tagName": "tag",
        "writeTagMode": "write_tag_mode",
        "mode": "write_tag_mode",
    },
    "bind_screen_navigation": {
        "destination": "target_screen",
        "targetScreen": "target_screen",
    },
    "set_screen_bg_color": {
        "bgColor": "bg_color",
        "backgroundColor": "bg_color",
        "color": "bg_color",
    },
    "sync_devxml": {
        "xmlPath": "xml_path",
        "path": "xml_path",
        "connectionId": "connection",
        "failOnMissingTags": "fail_on_missing_tags",
    },
}


def _normalize_ops(ops: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate op names/fields and normalise camelCase aliases to snake_case."""

    if isinstance(ops, (str, bytes)) or not isinstance(ops, Sequence):
        raise HmiprojPatchError("ops must be a list of patch operation objects")
    if not ops:
        raise HmiprojPatchError("ops must contain at least one patch operation")

    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(ops):
        if not isinstance(raw, dict):
            raise HmiprojPatchError(
                f"ops[{index}] must be an object, got {type(raw).__name__}"
            )
        raw_op = raw.get("op")
        op = _OP_ALIASES.get(raw_op) if isinstance(raw_op, str) else None
        if op is None:
            supported = ", ".join(sorted(set(_OP_ALIASES.values())))
            raise HmiprojPatchError(
                f"ops[{index}]: unknown op {raw_op!r} (supported: {supported})"
            )
        allowed = _OP_FIELDS[op]
        field_aliases = {
            **_COMMON_FIELD_ALIASES,
            **_OP_FIELD_ALIASES.get(op, {}),
        }
        fields: dict[str, Any] = {}
        for key, value in raw.items():
            if key == "op":
                continue
            canonical = field_aliases.get(key, key)
            if canonical not in allowed:
                expected = ", ".join(sorted(allowed))
                raise HmiprojPatchError(
                    f"ops[{index}] {op}: unknown field {key!r}; "
                    f"expected fields: {expected}"
                )
            if canonical in fields:
                raise HmiprojPatchError(
                    f"ops[{index}] {op}: field {canonical!r} was supplied twice "
                    f"(including an alias)"
                )
            fields[canonical] = value
        normalized.append({"op": op, **fields})
    return normalized


# ---------------------------------------------------------------------------
# Byte-level string property patching
# ---------------------------------------------------------------------------


def patch_string_prop(
    blob: bytes,
    key: str,
    value: str,
    *,
    count_prefixed: bool = False,
) -> bytes:
    """Replace one ``QString`` property payload, keeping every other byte.

    ``Screen.Data`` streams are a bare ``key + QVariant`` sequence while
    ``Connections.Data`` prepends a 4-byte property count.  Both layouts are
    supported.  The property payload is spliced in place (including its
    4-byte UTF-16BE byte length); nothing is re-encoded, so neighbouring
    properties and trailing bytes keep their exact bytes.
    """

    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise HmiprojPatchError("patch_string_prop: blob must be bytes")
    if not isinstance(key, str) or not key:
        raise HmiprojPatchError("patch_string_prop: key must be a non-empty string")
    if not isinstance(value, str):
        raise HmiprojPatchError("patch_string_prop: value must be a string")

    data = bytes(blob)
    pos = 0
    declared: int | None = None
    if count_prefixed:
        if len(data) < 4:
            raise HmiprojPatchError(
                "patch_string_prop: property blob shorter than its 4-byte count"
            )
        (declared,) = struct.unpack_from(">I", data, 0)
        pos = 4

    spans: list[tuple[str, int, int, int]] = []
    while pos < len(data):
        span_start = pos
        try:
            prop_key, pos = read_qstring(data, pos)
            variant_start = pos
            variant, pos = read_qvariant(data, pos, qt_major=4)
        except Exception as exc:
            raise HmiprojPatchError(
                f"patch_string_prop: cannot parse property stream at offset "
                f"0x{span_start:X}: {exc}"
            ) from exc
        spans.append((prop_key or "", variant.qtype, variant_start, pos))

    if declared is not None and declared != len(spans):
        raise HmiprojPatchError(
            f"patch_string_prop: declared {declared} properties but parsed "
            f"{len(spans)}"
        )

    for prop_key, qtype, variant_start, variant_end in spans:
        if prop_key != key:
            continue
        if qtype != QT_TYPE_QSTRING:
            raise HmiprojPatchError(
                f"patch_string_prop: property {key!r} has qtype {qtype}, "
                "not QString"
            )
        # qtype(4 B) + is_null(1 B) precede the QString payload.
        payload_start = variant_start + 5
        new_payload = write_qstring(value)
        return data[:payload_start] + new_payload + data[variant_end:]

    raise HmiprojPatchError(
        f"patch_string_prop: property {key!r} is not present in the blob"
    )


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def apply_patch_on_connection(
    con: sqlite3.Connection,
    ops: Sequence[dict[str, Any]],
) -> list[PatchOpResult]:
    """Apply ``ops`` on an already-open native SQLite connection.

    The caller owns the transaction: wrap the call in a transaction (or use
    :func:`apply_hmiproj_patch`) when all-or-nothing semantics are required.
    """

    if not isinstance(con, sqlite3.Connection):
        raise HmiprojPatchError("apply_patch_on_connection: con must be sqlite3.Connection")
    normalized = _normalize_ops(ops)
    return [outcome.result for outcome in _execute_ops(con, normalized)]


def apply_hmiproj_patch(
    src: Path,
    out: Path,
    ops: Sequence[dict[str, Any]],
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
    copy_project_dir: bool = True,
) -> PatchResult:
    """Apply a surgical patch from ``src`` to a new ``out`` project.

    ``src`` is never modified: one decrypted working copy is snapshotted before
    the operations run, the re-encrypted output is audited table-by-table and
    control-by-control against that snapshot and the in-transaction state, and
    only then is it atomically published.

    ``copy_project_dir`` (default ``True``) also copies ``projectInfo.xml``,
    ``logo.*`` and resource subdirectories from the source project directory
    into the output directory, so the result can be compiled directly by
    InoTouchPad; pass ``False`` to publish only the ``.hmiproj`` file.
    """

    src_path = Path(src)
    out_path = Path(out)
    if not isinstance(force, bool):
        raise HmiprojPatchError("force must be a boolean")
    if not isinstance(copy_project_dir, bool):
        raise HmiprojPatchError("copy_project_dir must be a boolean")
    if not src_path.is_file():
        raise HmiprojPatchError(f"source project not found: {src_path}")
    normalized = _normalize_ops(ops)

    try:
        ensure_write_target_allowed(src=src_path, out=out_path, force=force)
    except HmiprojSafetyError as exc:
        raise HmiprojPatchError(str(exc)) from exc

    if codec is None:
        codec = NativeSqliteCodec()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    staged = out_path.parent / f".{out_path.name}.{uuid4().hex}.staged.hmiproj"

    devxml_overrides: dict[int, Path] = {}
    try:
        with codec.open_working_db(src_path, out=staged, write=True) as con:
            # Snapshot the source before any operation runs on the same
            # decrypted working copy that will be re-encrypted.  The previous
            # flow opened (and decrypted) the source three times just to take
            # this "before" snapshot.
            before = _snapshot(con)
            context_token = _ACTIVE_PROJECT_DIR.set(src_path.parent)
            override_token = _ACTIVE_DEVXML_OVERRIDES.set(devxml_overrides)
            try:
                outcomes = _execute_ops(con, normalized)
            finally:
                _ACTIVE_DEVXML_OVERRIDES.reset(override_token)
                _ACTIVE_PROJECT_DIR.reset(context_token)
            expected = _snapshot(con)

        with codec.open_working_db(staged, write=False) as con:
            after = _snapshot(con)

        audit = _audit(before, after, expected, outcomes)
        if not audit.passed:
            raise HmiprojPatchError(_audit_failure_message(audit))

        if copy_project_dir:
            _copy_project_sidecars(src_path, out_path)

        if devxml_overrides:
            _publish_synced_devxml(out_path.parent, devxml_overrides)

        os.replace(staged, out_path)
    except BaseException:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return PatchResult(
        source_path=src_path,
        output_path=out_path,
        operations=tuple(outcome.result for outcome in outcomes),
        audit=audit,
    )


# ---------------------------------------------------------------------------
# Operation execution
# ---------------------------------------------------------------------------

_OP_HANDLERS: dict[str, Any] = {}


def _handler(name: str):
    def register(func):
        _OP_HANDLERS[name] = func
        return func

    return register


def _execute_ops(
    con: sqlite3.Connection,
    normalized: Sequence[dict[str, Any]],
) -> list[_OpOutcome]:
    return [
        _OP_HANDLERS[op["op"]](con, index, op)
        for index, op in enumerate(normalized)
    ]


def _outcome(
    *,
    index: int,
    op: str,
    target: str,
    summary: str,
    touched_tables: Sequence[str] = (),
    changed: bool = False,
    screen_ids: Sequence[int] = (),
    removed_screen_ids: Sequence[int] = (),
    details: dict[str, Any] | None = None,
) -> _OpOutcome:
    return _OpOutcome(
        result=PatchOpResult(
            index=index,
            op=op,
            target=target,
            summary=summary,
            touched_tables=tuple(sorted(set(touched_tables))) if changed else (),
            changed=changed,
            details=details,
        ),
        screen_ids=tuple(int(item) for item in screen_ids) if changed else (),
        removed_screen_ids=(
            tuple(int(item) for item in removed_screen_ids) if changed else ()
        ),
    )


@_handler("set_control_text")
def _op_set_control_text(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    control_name = _require_identifier(op, "control", index)
    text = _require_text(op, "text", index)
    lang = op.get("lang")

    screen = _screen_row(con, screen_name, index)
    control = _control_row(con, int(screen["Id"]), control_name, index)
    control_id = int(control["Id"])
    target = f"{screen_name}/{control_name}"

    i18n_columns = _i18n_columns(con)
    if i18n_columns:
        quoted = ", ".join(_quote_ident(column) for column in i18n_columns)
        rows = con.execute(
            f"SELECT Id, propName, {quoted} FROM i18n "
            "WHERE ClassName=? AND RefId=? AND propName IN ('text', 'onText') "
            "ORDER BY Id",
            ("ScreenScene", str(control_id)),
        ).fetchall()
        if rows:
            # Prefer the normal label (``text``); ``onText`` is the pressed
            # caption used by some button classes.
            row = next((item for item in rows if item[1] == "text"), rows[0])
            values = dict(zip(i18n_columns, row[2:]))
            if lang is not None:
                column = _resolve_lang_column(lang, i18n_columns, index, op)
            else:
                defined = [
                    column
                    for column in i18n_columns
                    if _is_non_empty_text(values.get(column))
                ]
                if len(defined) != 1:
                    raise HmiprojPatchError(
                        f"ops[{index}] set_control_text: control {target!r} has "
                        f"{len(defined)} non-empty language column(s) {defined}; "
                        "specify 'lang' (e.g. 'zh_CN', 'en_US', or i18n_1..i18n_32)"
                    )
                column = defined[0]
            old_value = values.get(column)
            if old_value == text:
                return _outcome(
                    index=index,
                    op=op["op"],
                    target=target,
                    summary=f"text unchanged in {column}",
                    changed=False,
                )
            con.execute(
                f"UPDATE i18n SET {_quote_ident(column)}=? WHERE Id=?",
                (text, int(row[0])),
            )
            return _outcome(
                index=index,
                op=op["op"],
                target=target,
                summary=f"text {old_value!r} -> {text!r} ({column})",
                touched_tables=("i18n",),
                changed=True,
            )

    # No localised text row: fall back to the control's own QString property.
    blob = control.get("Data")
    if blob is None:
        raise HmiprojPatchError(
            f"ops[{index}] set_control_text: control {target!r} has neither an "
            "i18n text row nor Screen.Data"
        )
    new_blob = patch_string_prop(bytes(blob), "text", text)
    changed = new_blob != bytes(blob)
    if changed:
        con.execute(
            "UPDATE Screen SET Data=? WHERE Id=?", (new_blob, control_id)
        )
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=f"Screen.Data.text -> {text!r}",
        touched_tables=("Screen",) if changed else (),
        changed=changed,
        screen_ids=(control_id,) if changed else (),
    )


@_handler("move_control")
def _op_move_control(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    control_name = _require_identifier(op, "control", index)

    has_absolute = "x" in op or "y" in op
    has_delta = "dx" in op or "dy" in op
    if has_absolute and has_delta:
        raise HmiprojPatchError(
            f"ops[{index}] move_control: use either absolute x/y or delta dx/dy, "
            "not both"
        )
    if not has_absolute and not has_delta:
        raise HmiprojPatchError(
            f"ops[{index}] move_control: requires x/y (absolute) or dx/dy (delta)"
        )
    if has_absolute and ("x" not in op or "y" not in op):
        raise HmiprojPatchError(
            f"ops[{index}] move_control: absolute moves require both 'x' and 'y'"
        )

    screen = _screen_row(con, screen_name, index)
    control = _control_row(con, int(screen["Id"]), control_name, index)
    control_id = int(control["Id"])
    target = f"{screen_name}/{control_name}"
    blob = control.get("Data")
    if blob is None:
        raise HmiprojPatchError(
            f"ops[{index}] move_control: control {target!r} has no Screen.Data"
        )
    blob = bytes(blob)
    properties = _parse_widget_blob(blob, target)
    pos = next((prop for prop in properties if prop.key == "pos"), None)
    if pos is None or not isinstance(pos.value, (tuple, list)) or len(pos.value) != 2:
        raise HmiprojPatchError(
            f"ops[{index}] move_control: control {target!r} has no QPointF 'pos'"
        )
    old_x, old_y = float(pos.value[0]), float(pos.value[1])
    if not _is_finite(old_x) or not _is_finite(old_y):
        raise HmiprojPatchError(
            f"ops[{index}] move_control: control {target!r} has a non-finite "
            f"'pos' ({old_x!r}, {old_y!r}); refusing to rewrite"
        )

    if has_delta:
        dx = _finite_number(op, "dx", index, default=0.0)
        dy = _finite_number(op, "dy", index, default=0.0)
        new_x, new_y = old_x + dx, old_y + dy
    else:
        new_x = _finite_number(op, "x", index)
        new_y = _finite_number(op, "y", index)

    try:
        new_blob = rewrite_widget_position(blob, x=new_x, y=new_y)
    except HmiprojProjectError as exc:
        raise HmiprojPatchError(
            f"ops[{index}] move_control: {exc}"
        ) from exc

    changed = new_blob != blob
    if changed:
        con.execute("UPDATE Screen SET Data=? WHERE Id=?", (new_blob, control_id))
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=f"pos ({old_x:g}, {old_y:g}) -> ({new_x:g}, {new_y:g})",
        touched_tables=("Screen",) if changed else (),
        changed=changed,
        screen_ids=(control_id,) if changed else (),
    )


@_handler("delete_control")
def _op_delete_control(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    control_name = _require_identifier(op, "control", index)

    screen = _screen_row(con, screen_name, index)
    screen_id = int(screen["Id"])
    control = _control_row(con, screen_id, control_name, index)
    control_id = int(control["Id"])
    target = f"{screen_name}/{control_name}"

    modified_group_ids: list[int] = []
    if _table_exists(con, "Screen"):
        group_rows = con.execute(
            'SELECT "Id", "Data" FROM "Screen" WHERE "ScreenId"=? AND "ClassName"=\'Group\' '
            "AND \"Id\"<>? ORDER BY \"Id\"",
            (screen_id, control_id),
        ).fetchall()
        for group_id, group_data in group_rows:
            if group_data is None:
                continue
            old_blob = bytes(group_data)
            new_blob = _remove_group_child_id(old_blob, control_id, target)
            if new_blob != old_blob:
                con.execute(
                    'UPDATE "Screen" SET "Data"=? WHERE "Id"=?',
                    (new_blob, int(group_id)),
                )
                modified_group_ids.append(int(group_id))

    deleted_i18n = 0
    if _table_exists(con, "i18n"):
        cursor = con.execute(
            "DELETE FROM i18n WHERE ClassName='ScreenScene' AND RefId=?",
            (str(control_id),),
        )
        deleted_i18n = int(cursor.rowcount or 0)

    deleted_events = 0
    if _table_exists(con, "function"):
        cursor = con.execute(
            "DELETE FROM function WHERE TableId=? AND Sender=?",
            (screen_id, control_id),
        )
        deleted_events = int(cursor.rowcount or 0)

    con.execute('DELETE FROM "Screen" WHERE "Id"=?', (control_id,))
    touched = ["Screen"]
    if deleted_i18n:
        touched.append("i18n")
    if deleted_events:
        touched.append("function")
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=(
            f"deleted control (Screen.Id={control_id}, "
            f"{deleted_events} event row(s), {deleted_i18n} i18n row(s))"
        ),
        touched_tables=touched,
        changed=True,
        screen_ids=modified_group_ids,
        removed_screen_ids=(control_id,),
    )


def _remove_group_child_id(blob: bytes, widget_id: int, target: str) -> bytes:
    """Remove ``widget_id`` from a Group's ``childIds`` byte-exactly."""

    try:
        properties = parse_property_stream(blob, qt_major=4)
    except Exception as exc:  # noqa: BLE001 - corrupt group row must fail closed
        raise HmiprojPatchError(
            f"{target}: Group property stream cannot be parsed: {exc}"
        ) from exc
    index = next(
        (i for i, prop in enumerate(properties) if prop.key == "childIds"), None
    )
    if index is None:
        return blob
    original = properties[index]
    if not isinstance(original.value, str):
        raise HmiprojPatchError(
            f"{target}: Group childIds is not text: {original.value!r}"
        )
    parts = [part.strip() for part in original.value.split(",") if part.strip()]
    if str(int(widget_id)) not in parts:
        return blob
    kept = [part for part in parts if part != str(int(widget_id))]
    trailing = original.value.endswith(",")
    new_value = ",".join(kept) + ("," if trailing and kept else "")
    try:
        pieces = [encode_property_stream([prop], qt_major=4) for prop in properties]
    except Exception as exc:  # noqa: BLE001
        raise HmiprojPatchError(f"{target}: Group re-encode failed: {exc}") from exc
    if b"".join(pieces) != blob:
        raise HmiprojPatchError(
            f"{target}: Group property stream is not byte-exact; refusing to rewrite childIds"
        )
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=new_value
    )
    new_pieces = list(pieces)
    new_pieces[index] = encode_property_stream([replacement], qt_major=4)
    return b"".join(new_pieces)


@_handler("rename_screen")
def _op_rename_screen(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    old_name = _require_identifier(op, "screen", index)
    new_name = _require_identifier(op, "new_name", index)
    screen = _screen_row(con, old_name, index)
    screen_id = int(screen["Id"])
    target = old_name

    if new_name == old_name:
        return _outcome(
            index=index,
            op=op["op"],
            target=target,
            summary=f"screen name unchanged ({new_name!r})",
            changed=False,
        )

    duplicate = con.execute(
        "SELECT Id FROM ScreenList WHERE Name=? AND Id<>?", (new_name, screen_id)
    ).fetchone()
    if duplicate is not None:
        raise HmiprojPatchError(
            f"ops[{index}] rename_screen: screen {new_name!r} already exists "
            f"(Id {duplicate[0]})"
        )

    con.execute(
        "UPDATE ScreenList SET Name=? WHERE Id=?", (new_name, screen_id)
    )
    touched = ["ScreenList"]
    references = _rewrite_function_args(
        con,
        reference_type=2,
        reference_id=screen_id,
        new_name=new_name,
    )
    if references:
        touched.append("function")
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=(
            f"screen {old_name!r} -> {new_name!r} "
            f"(Id {screen_id}, {references} action arg(s) updated)"
        ),
        touched_tables=touched,
        changed=True,
    )


@_handler("set_connection_ip")
def _op_set_connection_ip(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    connection_name = _require_identifier(op, "connection", index)
    ip = op.get("ip")
    if not isinstance(ip, str):
        raise HmiprojPatchError(
            f"ops[{index}] set_connection_ip: 'ip' must be a string"
        )
    ip = ip.strip()
    if _IPV4_RE.fullmatch(ip) is None:
        raise HmiprojPatchError(
            f"ops[{index}] set_connection_ip: {ip!r} is not a strict IPv4 address"
        )

    connection = _connection_row(con, connection_name, index)
    connection_id = int(connection["Id"])
    target = connection_name
    blob = connection.get("Data")
    if blob is None:
        raise HmiprojPatchError(
            f"ops[{index}] set_connection_ip: connection {target!r} has no Data"
        )
    old_blob = bytes(blob)
    try:
        new_blob = patch_string_prop(
            old_blob, "IP_Address", ip, count_prefixed=True
        )
    except HmiprojPatchError as exc:
        raise HmiprojPatchError(
            f"ops[{index}] set_connection_ip: connection {target!r}: {exc}"
        ) from exc

    old_plc_address = connection.get("PLCAddress")
    new_plc_address = old_plc_address
    if (
        isinstance(old_plc_address, str)
        and _IPV4_RE.fullmatch(old_plc_address.strip()) is not None
    ):
        new_plc_address = ip

    data_changed = new_blob != old_blob
    plc_changed = new_plc_address != old_plc_address
    changed = data_changed or plc_changed
    if changed:
        if data_changed:
            con.execute(
                "UPDATE Connections SET Data=? WHERE Id=?",
                (new_blob, connection_id),
            )
        if plc_changed:
            con.execute(
                "UPDATE Connections SET PLCAddress=? WHERE Id=?",
                (new_plc_address, connection_id),
            )
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=(
            f"IP_Address -> {ip}"
            + (" (PLCAddress updated)" if plc_changed else "")
        ),
        touched_tables=("Connections",) if changed else (),
        changed=changed,
    )


@_handler("set_tag_start_value")
def _op_set_tag_start_value(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    tag_name = _require_identifier(op, "tag", index)
    raw_value = op.get("start_value")
    if isinstance(raw_value, bool):
        new_value = "1" if raw_value else "0"
    elif isinstance(raw_value, int):
        new_value = str(raw_value)
    elif isinstance(raw_value, float):
        if not _is_finite(raw_value):
            raise HmiprojPatchError(
                f"ops[{index}] set_tag_start_value: 'start_value' must be finite"
            )
        new_value = str(raw_value)
    elif isinstance(raw_value, str):
        new_value = raw_value
    else:
        raise HmiprojPatchError(
            f"ops[{index}] set_tag_start_value: 'start_value' must be a string, "
            "number, or boolean"
        )

    tag = _tag_row(con, tag_name, index)
    if "StartValue" not in tag:
        raise HmiprojPatchError(
            f"ops[{index}] set_tag_start_value: Tags table has no StartValue column"
        )
    tag_id = int(tag["Id"])
    old_value = tag["StartValue"]
    changed = old_value != new_value
    if changed:
        con.execute(
            "UPDATE Tags SET StartValue=? WHERE Id=?", (new_value, tag_id)
        )
    return _outcome(
        index=index,
        op=op["op"],
        target=tag_name,
        summary=f"StartValue {old_value!r} -> {new_value!r}",
        touched_tables=("Tags",) if changed else (),
        changed=changed,
    )


@_handler("update_tag_address")
def _op_update_tag_address(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    tag_name = _require_identifier(op, "tag", index)
    address = op.get("address")
    if not isinstance(address, str):
        raise HmiprojPatchError(
            f"ops[{index}] update_tag_address: 'address' must be a string"
        )
    address = address.strip()
    if not address or any(ord(char) < 32 for char in address):
        raise HmiprojPatchError(
            f"ops[{index}] update_tag_address: 'address' must be a non-empty "
            "string without control characters"
        )

    tag = _tag_row(con, tag_name, index)
    tag_id = int(tag["Id"])
    if "Address" not in tag:
        raise HmiprojPatchError(
            f"ops[{index}] update_tag_address: Tags table has no Address column"
        )
    connection_id = tag.get("ConnectionId")
    if not isinstance(connection_id, int) or connection_id <= 0:
        raise HmiprojPatchError(
            f"ops[{index}] update_tag_address: tag {tag_name!r} is an internal "
            "tag (no PLC connection); its address cannot be updated"
        )
    if _table_exists(con, "Connections"):
        if con.execute(
            "SELECT 1 FROM Connections WHERE Id=?", (connection_id,)
        ).fetchone() is None:
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: tag {tag_name!r} references "
                f"missing connection Id {connection_id}"
            )

    assignments = ["Address=?"]
    values: list[Any] = [address]
    summary_parts = [f"Address {tag['Address']!r} -> {address!r}"]

    if "cycle_id" in op:
        cycle_id = op["cycle_id"]
        if isinstance(cycle_id, bool) or not isinstance(cycle_id, int):
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: 'cycle_id' must be an integer"
            )
        if "AcquisitionCycleId" not in tag:
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: Tags table has no "
                "AcquisitionCycleId column"
            )
        if not _table_exists(con, "Cycles"):
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: project has no Cycles table"
            )
        if con.execute(
            "SELECT 1 FROM Cycles WHERE Id=?", (cycle_id,)
        ).fetchone() is None:
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: cycle Id {cycle_id} does not exist"
            )
        assignments.append("AcquisitionCycleId=?")
        values.append(cycle_id)
        summary_parts.append(f"AcquisitionCycleId -> {cycle_id}")

    if "comment" in op:
        comment = op["comment"]
        if comment is not None and not isinstance(comment, str):
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: 'comment' must be a string or null"
            )
        if "Comment" not in tag:
            raise HmiprojPatchError(
                f"ops[{index}] update_tag_address: Tags table has no Comment column"
            )
        assignments.append("Comment=?")
        values.append(comment)
        summary_parts.append(f"Comment -> {comment!r}")

    old_values = [tag.get(assign.split("=")[0]) for assign in assignments]
    changed = any(old != new for old, new in zip(old_values, values))
    if changed:
        con.execute(
            f"UPDATE Tags SET {', '.join(assignments)} WHERE Id=?",
            (*values, tag_id),
        )
    return _outcome(
        index=index,
        op=op["op"],
        target=tag_name,
        summary="; ".join(summary_parts),
        touched_tables=("Tags",) if changed else (),
        changed=changed,
    )


@_handler("rename_tag")
def _op_rename_tag(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    old_name = _require_identifier(op, "tag", index)
    new_name = _require_identifier(op, "new_name", index)
    tag = _tag_row(con, old_name, index)
    tag_id = int(tag["Id"])
    full_old_name = str(tag.get("Name") or old_name)
    target = full_old_name

    if new_name == full_old_name:
        return _outcome(
            index=index,
            op=op["op"],
            target=target,
            summary=f"tag name unchanged ({new_name!r})",
            changed=False,
        )

    duplicate = con.execute(
        "SELECT Id FROM Tags WHERE Name=? AND Id>0 AND Id<>?",
        (new_name, tag_id),
    ).fetchone()
    if duplicate is not None:
        raise HmiprojPatchError(
            f"ops[{index}] rename_tag: tag {new_name!r} already exists "
            f"(Id {duplicate[0]})"
        )

    _reject_script_references(con, full_old_name, index)
    touched = ["Tags"]
    references = _rewrite_function_args(
        con,
        reference_type=(1, 3),
        reference_id=tag_id,
        new_name=new_name,
    )
    if references:
        touched.append("function")
    array_updates = _rename_array_elements(con, tag_id, full_old_name, new_name)
    if array_updates:
        touched.append("Tags_Array")

    con.execute("UPDATE Tags SET Name=? WHERE Id=?", (new_name, tag_id))
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=(
            f"tag {old_name!r} -> {new_name!r} (Id {tag_id}, "
            f"{references} action arg(s), {array_updates} array element(s))"
        ),
        touched_tables=touched,
        changed=True,
    )


@_handler("sync_devxml")
def _op_sync_devxml(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    xml_path_raw = op.get("xml_path")
    if not isinstance(xml_path_raw, str) or not xml_path_raw.strip():
        raise HmiprojPatchError(
            f"ops[{index}] sync_devxml: 'xml_path' must be a non-empty file path"
        )
    project_dir = _ACTIVE_PROJECT_DIR.get()
    overrides = _ACTIVE_DEVXML_OVERRIDES.get()
    if project_dir is None or overrides is None:
        raise HmiprojPatchError(
            f"ops[{index}] sync_devxml requires apply_hmiproj_patch with a project directory"
        )
    connection_query = op.get("connection")
    symbols_raw = op.get("symbols")
    if symbols_raw is None:
        symbols: list[str] = []
    elif isinstance(symbols_raw, list):
        symbols = list(symbols_raw)
    else:
        raise HmiprojPatchError(
            f"ops[{index}] sync_devxml: 'symbols' must be a list of symbol names"
        )
    fail_on_missing = op.get("fail_on_missing_tags", False)
    if not isinstance(fail_on_missing, bool):
        raise HmiprojPatchError(
            f"ops[{index}] sync_devxml: 'fail_on_missing_tags' must be a boolean"
        )
    try:
        report, touched_tables = sync_devxml_on_connection(
            con,
            project_dir=project_dir,
            xml_path=xml_path_raw.strip(),
            connection_query=connection_query,
            symbols=symbols,
            fail_on_missing_tags=fail_on_missing,
            xml_overrides=overrides,
        )
    except DevXmlError as exc:
        raise HmiprojPatchError(f"ops[{index}] sync_devxml: {exc}") from exc

    overrides[report.connection_id] = Path(report.source_xml_path)
    summary_parts = [
        f"synced {report.target_xml_relpath} ({report.xml_symbols_after} symbols; "
        f"+{report.added_in_xml}/-{report.removed_in_xml})"
    ]
    if report.imported_tags:
        summary_parts.append(f"imported {len(report.imported_tags)} tag(s)")
    if report.backfilled_mappings:
        summary_parts.append(
            f"backfilled {report.backfilled_mappings} TagsMapping row(s)"
        )
    if report.missing_existing_tags:
        summary_parts.append(
            f"WARNING: {len(report.missing_existing_tags)} existing HMI tag(s) "
            "missing in new XML"
        )
    if report.type_changed_tags:
        summary_parts.append(
            f"WARNING: {len(report.type_changed_tags)} existing HMI tag(s) "
            "changed type"
        )
    return _outcome(
        index=index,
        op=op["op"],
        target=f"{report.connection_name} ({report.target_xml_relpath})",
        summary="; ".join(summary_parts),
        touched_tables=touched_tables,
        changed=True,
        details=report.to_dict(),
    )


@_handler("bind_control_tag")
def _op_bind_control_tag(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    control_name = _require_identifier(op, "control", index)
    tag_name = _require_identifier(op, "tag", index)

    screen = _screen_row(con, screen_name, index)
    control = _control_row(con, int(screen["Id"]), control_name, index)
    control_id = int(control["Id"])
    class_name = control.get("ClassName")
    if not isinstance(class_name, str) or not class_name:
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: control {control_name!r} has no class"
        )
    tag_imported = False
    devxml_touched: list[str] = []
    try:
        tag = _tag_row(con, tag_name, index)
    except HmiprojPatchError:
        project_dir = _ACTIVE_PROJECT_DIR.get()
        xml_overrides = _ACTIVE_DEVXML_OVERRIDES.get()
        if project_dir is None or (
            not (project_dir / "DevXml").is_dir() and not xml_overrides
        ):
            raise
        try:
            imported = ensure_devxml_tag(
                con,
                project_dir,
                tag_name,
                xml_overrides=xml_overrides,
                touched_tables=devxml_touched,
            )
        except DevXmlError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: {exc}"
            ) from exc
        if imported is None:
            raise
        tag = _tag_row(con, imported.name, index)
        tag_imported = True
    tag_id = int(tag["Id"])
    data_type = tag.get("DataType")
    array_count = tag.get("ArrayCount", 1)
    if isinstance(data_type, bool) or not isinstance(data_type, int):
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: tag {tag_name!r} has no integer DataType"
        )
    if array_count is not None and int(array_count) != 1:
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: tag {tag_name!r} is an array "
            f"(ArrayCount={array_count}); a scalar tag is required"
        )
    target = f"{screen_name}/{control_name}"

    requested_mode = op.get("write_tag_mode")
    if requested_mode is not None:
        if (
            isinstance(requested_mode, bool)
            or not isinstance(requested_mode, int)
            or requested_mode not in (2, 3)
        ):
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: 'write_tag_mode' must be 2 "
                f"(toggle) or 3 (momentary); got {requested_mode!r}"
            )
        if class_name != "BitButton":
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: 'write_tag_mode' is only "
                f"supported for BitButton (got {class_name})"
            )

    blob = control.get("Data")
    if blob is None:
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: control {target!r} has no Screen.Data"
        )
    blob = bytes(blob)
    properties = _parse_widget_blob(blob, target)
    allowed = _control_tag_types(
        class_name, properties, mode_override=requested_mode
    )
    if allowed is None:
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: {class_name} main-tag binding is "
            "not supported"
        )
    if data_type not in allowed:
        allowed_names = ", ".join(
            _TAG_TYPE_NAMES.get(value, str(value)) for value in sorted(allowed)
        )
        actual = _TAG_TYPE_NAMES.get(data_type, str(data_type))
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: {class_name} requires a scalar "
            f"{allowed_names} tag; tag {tag_name!r} has DataType {data_type} "
            f"({actual})"
        )

    write_tag_mode = next(
        (prop for prop in properties if prop.key == "writeTagMode"), None
    )
    current_mode = write_tag_mode.value if write_tag_mode is not None else None
    auto_properties: list[WidgetProperty] = []
    mode_override: int | None = None
    mode_note = ""
    if class_name == "BitButton":
        if write_tag_mode is not None and (
            isinstance(current_mode, bool) or not isinstance(current_mode, int)
        ):
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: control {target!r} "
                f"'writeTagMode' has non-integer value {current_mode!r}"
            )
        if requested_mode is not None:
            target_mode: int | None = requested_mode
        elif data_type == TAG_TYPE_BIT:
            if write_tag_mode is None:
                # ITP writes a bit tag from a momentary button (mode 3).  A
                # clipboard-pasted row can miss both carrier properties, so add
                # them instead of forcing the user to edit the property stream.
                # ``animated`` is only inserted when the row does not carry it
                # already, so the stream never holds a duplicate key.
                target_mode = 3
            elif current_mode in (2, 3):
                target_mode = int(current_mode)
            else:
                raise HmiprojPatchError(
                    f"ops[{index}] bind_control_tag: control {target!r} can only "
                    "bind a Bit tag with writeTagMode 2 or 3, but the row stores "
                    f"{current_mode!r}; pass an explicit write_tag_mode to "
                    "switch the button mode"
                )
        else:
            target_mode = None
        if target_mode is not None:
            if write_tag_mode is None and (
                requested_mode is not None or data_type == TAG_TYPE_BIT
            ):
                auto_properties.append(
                    WidgetProperty("writeTagMode", QVARIANT_INT, 0, target_mode)
                )
                mode_note = f"added writeTagMode={target_mode}"
                if target_mode == 3 and not any(
                    prop.key == "animated" for prop in properties
                ):
                    auto_properties.append(
                        WidgetProperty("animated", QVARIANT_BOOL, 0, True)
                    )
            elif (
                requested_mode is not None
                and write_tag_mode is not None
                and current_mode != requested_mode
            ):
                mode_override = int(requested_mode)
                mode_note = f"writeTagMode {current_mode} -> {requested_mode}"

    tag_id_prop = next(
        (prop for prop in properties if prop.key == "tagId"), None
    )
    inserted_tag_id = tag_id_prop is None
    old_tag_id: Any = -1
    working_blob = blob
    if tag_id_prop is not None:
        if tag_id_prop.qtype != QVARIANT_INT:
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: control {target!r} 'tagId' has "
                f"qtype {tag_id_prop.qtype}, expected int"
            )
        old_tag_id = tag_id_prop.value
    else:
        try:
            working_blob = insert_widget_properties(
                blob,
                [WidgetProperty("tagId", QVARIANT_INT, 0, -1)],
                position="tag_id",
            )
        except EngineeringDataError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: {exc}"
            ) from exc

    if auto_properties:
        try:
            working_blob = insert_widget_properties(
                working_blob, auto_properties, position="before_animation"
            )
        except EngineeringDataError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: {exc}"
            ) from exc
    if mode_override is not None:
        try:
            working_blob = rewrite_widget_int_property(
                working_blob, "writeTagMode", mode_override, qt_major=4
            )
        except EngineeringDataError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] bind_control_tag: {exc}"
            ) from exc

    try:
        new_blob = rewrite_widget_tag_id(working_blob, tag_id, qt_major=4)
    except EngineeringDataError as exc:
        raise HmiprojPatchError(
            f"ops[{index}] bind_control_tag: {exc}"
        ) from exc
    screen_changed = new_blob != blob
    if screen_changed:
        con.execute("UPDATE Screen SET Data=? WHERE Id=?", (new_blob, control_id))
    if inserted_tag_id:
        summary = (
            f"tagId inserted (-1) -> {tag_id} ({class_name} <- {tag_name!r})"
        )
    else:
        summary = (
            f"tagId {old_tag_id!r} -> {tag_id} ({class_name} <- {tag_name!r})"
        )
    if mode_note:
        summary += f" ({mode_note})"
    if tag_imported:
        summary += " (auto-imported from DevXml)"
    changed = screen_changed or tag_imported
    touched: list[str] = []
    if screen_changed:
        touched.append("Screen")
    if tag_imported:
        for table in devxml_touched or ("Tags",):
            if table not in touched:
                touched.append(table)
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=summary,
        touched_tables=touched,
        changed=changed,
        screen_ids=(control_id,) if screen_changed else (),
    )


@_handler("bind_screen_navigation")
def _op_bind_screen_navigation(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    control_name = _require_identifier(op, "control", index)
    target_screen_name = _require_identifier(op, "target_screen", index)
    trigger = op.get("trigger", "clicked()")
    if not isinstance(trigger, str) or not trigger.strip():
        raise HmiprojPatchError(
            f"ops[{index}] bind_screen_navigation: 'trigger' must be a "
            "non-empty string"
        )
    trigger = trigger.strip()

    screen = _screen_row(con, screen_name, index)
    screen_id = int(screen["Id"])
    control = _control_row(con, screen_id, control_name, index)
    control_id = int(control["Id"])
    target_screen = _screen_row(con, target_screen_name, index)
    target_screen_id = int(target_screen["Id"])
    args = f"({target_screen_name}#{target_screen_id}%2)"
    target = f"{screen_name}/{control_name} -> {target_screen_name}"

    class_name = control.get("ClassName")
    blob = control.get("Data")
    if class_name == "BitButton" and blob is not None:
        properties = _parse_widget_blob(bytes(blob), f"{screen_name}/{control_name}")
        mode = next(
            (prop.value for prop in properties if prop.key == "writeTagMode"),
            None,
        )
        if mode == BIT_BUTTON_NAV_MODE:
            return _bind_bit_button_builtin_navigation(
                con,
                index=index,
                op=op,
                target=target,
                control_id=control_id,
                screen_id=screen_id,
                blob=bytes(blob),
                target_screen_id=target_screen_id,
                trigger=trigger,
            )

    if not _table_exists(con, "function"):
        raise HmiprojPatchError(
            f"ops[{index}] bind_screen_navigation: project has no function table"
        )
    rows = con.execute(
        "SELECT Id, Args FROM function WHERE TableId=? AND Sender=? AND Signal=? "
        "AND Slot='ActivateScreen' ORDER BY Id",
        (screen_id, control_id, trigger),
    ).fetchall()
    if len(rows) > 1:
        raise HmiprojPatchError(
            f"ops[{index}] bind_screen_navigation: control {control_name!r} has "
            f"{len(rows)} ActivateScreen actions for {trigger!r}; refusing to "
            "choose one"
        )
    if rows:
        action_id, previous_args = int(rows[0][0]), rows[0][1]
        if previous_args == args:
            return _outcome(
                index=index,
                op=op["op"],
                target=target,
                summary=f"ActivateScreen unchanged ({args})",
                changed=False,
            )
        con.execute(
            "UPDATE function SET Args=? WHERE Id=?", (args, action_id)
        )
        changed = True
        summary = f"ActivateScreen {previous_args!r} -> {args!r}"
    else:
        action_id = con.execute(
            "SELECT COALESCE(MAX(Id),0)+1 FROM function"
        ).fetchone()[0]
        con.execute(
            "INSERT INTO function (Id, TableId, Sender, Signal, Slot, Args) "
            "VALUES (?,?,?,?,'ActivateScreen',?)",
            (action_id, screen_id, control_id, trigger, args),
        )
        changed = True
        summary = f"ActivateScreen inserted ({args})"
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=summary,
        touched_tables=("function",) if changed else (),
        changed=changed,
    )


def _bind_bit_button_builtin_navigation(
    con: sqlite3.Connection,
    *,
    index: int,
    op: dict[str, Any],
    target: str,
    control_id: int,
    screen_id: int,
    blob: bytes,
    target_screen_id: int,
    trigger: str,
) -> _OpOutcome:
    """Update a BitButton's native ``activeScreenId`` carrier instead of adding
    a second function-row carrier."""

    try:
        new_blob = rewrite_widget_screen_ref(blob, target_screen_id)
    except SerializeBridgeError as exc:
        raise HmiprojPatchError(
            f"ops[{index}] bind_screen_navigation: {exc}"
        ) from exc
    screen_changed = new_blob != blob
    if screen_changed:
        con.execute("UPDATE Screen SET Data=? WHERE Id=?", (new_blob, control_id))

    function_deleted = 0
    if _table_exists(con, "function"):
        cursor = con.execute(
            "DELETE FROM function WHERE TableId=? AND Sender=? AND Signal=? "
            "AND Slot='ActivateScreen'",
            (screen_id, control_id, trigger),
        )
        function_deleted = int(cursor.rowcount or 0)

    touched: list[str] = []
    if screen_changed:
        touched.append("Screen")
    if function_deleted:
        touched.append("function")
    changed = screen_changed or bool(function_deleted)
    return _outcome(
        index=index,
        op=op["op"],
        target=target,
        summary=(
            f"BitButton built-in activeScreenId -> {target_screen_id}"
            + (
                f" ({function_deleted} duplicate function row(s) removed)"
                if function_deleted
                else ""
            )
        ),
        touched_tables=touched,
        changed=changed,
        screen_ids=(control_id,) if screen_changed else (),
    )


@_handler("set_screen_bg_color")
def _op_set_screen_bg_color(
    con: sqlite3.Connection, index: int, op: dict[str, Any]
) -> _OpOutcome:
    screen_name = _require_identifier(op, "screen", index)
    color = op.get("bg_color")
    if not isinstance(color, str) or _COLOR_RE.fullmatch(color) is None:
        raise HmiprojPatchError(
            f"ops[{index}] set_screen_bg_color: 'bg_color' must be '#RRGGBB'"
        )
    screen = _screen_row(con, screen_name, index)
    screen_id = int(screen["Id"])
    blob = screen.get("Data")
    if blob is None or len(bytes(blob)) == 0:
        raise HmiprojPatchError(
            f"ops[{index}] set_screen_bg_color: screen {screen_name!r} has no "
            "property data to patch"
        )
    blob = bytes(blob)
    properties = _parse_widget_blob(blob, f"screen {screen_name!r}")
    existing = next(
        (prop for prop in properties if prop.key == "backgroundBrush"), None
    )

    if existing is None:
        brush = QBrushValue(style=1, color=QColorValue.from_hex(color))
        try:
            new_blob = rewrite_screen_property(
                blob, "backgroundBrush", brush, append_missing=True, qtype=QT_TYPE_QBRUSH
            )
        except HmiprojProjectError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] set_screen_bg_color: {exc}"
            ) from exc
    elif existing.qtype == QT_TYPE_QBRUSH:
        brush = QBrushValue(style=1, color=QColorValue.from_hex(color))
        try:
            new_blob = rewrite_screen_property(
                blob, "backgroundBrush", brush, qtype=QT_TYPE_QBRUSH
            )
        except HmiprojProjectError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] set_screen_bg_color: {exc}"
            ) from exc
    elif existing.qtype == QT_TYPE_QCOLOR:
        color_value = QColorValue.from_hex(color)
        try:
            new_blob = rewrite_screen_property(
                blob, "backgroundBrush", color_value, qtype=QT_TYPE_QCOLOR
            )
        except HmiprojProjectError as exc:
            raise HmiprojPatchError(
                f"ops[{index}] set_screen_bg_color: {exc}"
            ) from exc
    else:
        raise HmiprojPatchError(
            f"ops[{index}] set_screen_bg_color: screen {screen_name!r} "
            f"backgroundBrush has unsupported qtype {existing.qtype}"
        )

    changed = new_blob != blob
    if changed:
        con.execute(
            "UPDATE ScreenList SET Data=? WHERE Id=?", (new_blob, screen_id)
        )
    return _outcome(
        index=index,
        op=op["op"],
        target=screen_name,
        summary=f"backgroundBrush -> {color}",
        touched_tables=("ScreenList",) if changed else (),
        changed=changed,
    )


# ---------------------------------------------------------------------------
# Row lookup / constrained rewrite helpers
# ---------------------------------------------------------------------------


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE",
            (name,),
        ).fetchone()
        is not None
    )


def _fetch_single(
    con: sqlite3.Connection,
    sql: str,
    params: Sequence[Any],
    *,
    index: int,
    op: str,
    target: str,
) -> dict[str, Any]:
    cursor = con.execute(sql, tuple(params))
    columns = [description[0] for description in cursor.description or ()]
    rows = cursor.fetchall()
    if not rows:
        raise HmiprojPatchError(
            f"ops[{index}] {op}: {target} not found"
        )
    if len(rows) > 1:
        raise HmiprojPatchError(
            f"ops[{index}] {op}: {target} is ambiguous ({len(rows)} matches)"
        )
    return dict(zip(columns, rows[0]))


def _screen_row(
    con: sqlite3.Connection, name: str, index: int
) -> dict[str, Any]:
    if not _table_exists(con, "ScreenList"):
        raise HmiprojPatchError("project has no ScreenList table")
    return _fetch_single(
        con,
        "SELECT * FROM ScreenList WHERE Name=?",
        (name,),
        index=index,
        op="screen lookup",
        target=f"screen {name!r}",
    )


def _control_row(
    con: sqlite3.Connection, screen_id: int, name: str, index: int
) -> dict[str, Any]:
    if not _table_exists(con, "Screen"):
        raise HmiprojPatchError("project has no Screen table")
    return _fetch_single(
        con,
        "SELECT * FROM Screen WHERE ScreenId=? AND Name=?",
        (screen_id, name),
        index=index,
        op="control lookup",
        target=f"control {name!r} on screen Id {screen_id}",
    )


def _tag_row(con: sqlite3.Connection, name: str, index: int) -> dict[str, Any]:
    if not _table_exists(con, "Tags"):
        raise HmiprojPatchError("project has no Tags table")
    cursor = con.execute('SELECT * FROM "Tags" WHERE Id > 0 ORDER BY Id')
    columns = [description[0] for description in cursor.description or ()]
    rows = [dict(zip(columns, values)) for values in cursor.fetchall()]
    matches = match_tag_names(
        [str(row.get("Name")) for row in rows if row.get("Name") not in (None, "")],
        name,
    )
    if not matches:
        raise HmiprojPatchError(
            f"ops[{index}] tag lookup: tag {name!r} not found; the project may "
            "store it under its full name (e.g. 'Application.HMI.<name>')"
        )
    if len(matches) > 1:
        preview = ", ".join(repr(match) for match in matches[:8])
        raise HmiprojPatchError(
            f"ops[{index}] tag lookup: tag {name!r} is ambiguous; match the "
            f"full name: {preview}"
        )
    return next(row for row in rows if row.get("Name") == matches[0])


def _connection_row(
    con: sqlite3.Connection, name: str, index: int
) -> dict[str, Any]:
    if not _table_exists(con, "Connections"):
        raise HmiprojPatchError("project has no Connections table")
    return _fetch_single(
        con,
        "SELECT * FROM Connections WHERE Name=? AND Id>0",
        (name,),
        index=index,
        op="connection lookup",
        target=f"connection {name!r}",
    )


def _i18n_columns(con: sqlite3.Connection) -> list[str]:
    if not _table_exists(con, "i18n"):
        return []
    columns = [
        str(row[1])
        for row in con.execute("PRAGMA table_info('i18n')").fetchall()
    ]
    present = {
        column
        for column in columns
        if _LANG_COL_RE.fullmatch(column)
        and 1 <= int(_LANG_COL_RE.fullmatch(column).group(1)) <= 32
    }
    return sorted(present, key=lambda column: int(column.split("_")[1]))


def _resolve_lang_column(
    lang: Any, columns: Sequence[str], index: int, op: dict[str, Any]
) -> str:
    if not isinstance(lang, str) or not lang.strip():
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: 'lang' must be a non-empty string"
        )
    raw = lang.strip()
    canonical = LANG_ALIASES.get(raw.lower(), raw.lower())
    if canonical not in columns:
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: unsupported language {lang!r}; "
            "use zh_CN, en_US, zh_TW, or an i18n_1..i18n_32 column present "
            f"in this project ({', '.join(columns)})"
        )
    return canonical


def _is_non_empty_text(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def _parse_widget_blob(
    blob: bytes, target: str
) -> list[Any]:
    try:
        return parse_property_stream(blob, qt_major=4)
    except Exception as exc:
        raise HmiprojPatchError(
            f"{target}: Screen.Data property stream cannot be parsed: {exc}"
        ) from exc


def _control_tag_types(
    class_name: str,
    properties: Sequence[Any],
    *,
    mode_override: int | None = None,
) -> frozenset[int] | None:
    allowed = CONTROL_TAG_TYPES.get(class_name)
    if class_name == "BitButton":
        mode = next(
            (prop.value for prop in properties if prop.key == "writeTagMode"),
            None,
        )
        if mode_override is not None:
            mode = mode_override
        if mode == 3:
            return _BIT_TAG_TYPES
    return allowed


def _rewrite_function_args(
    con: sqlite3.Connection,
    *,
    reference_type: int | tuple[int, ...],
    reference_id: int,
    new_name: str,
) -> int:
    """Rename the display-name part of matching ``function.Args`` references.

    The vendor format is ``(name#id%refType[,extra])``.  Only the name is
    changed; the id, reference type, and trailing payload stay untouched.
    """

    if not _table_exists(con, "function"):
        return 0
    types = (
        {reference_type}
        if isinstance(reference_type, int)
        else set(reference_type)
    )
    updates: list[tuple[int, str]] = []
    for action_id, args in con.execute(
        "SELECT Id, Args FROM function ORDER BY Id"
    ).fetchall():
        if not isinstance(args, str):
            continue
        match = _ARGS_RE.fullmatch(args)
        if match is None:
            continue
        if int(match.group(3)) not in types:
            continue
        if int(match.group(2)) != reference_id:
            continue
        new_args = f"({new_name}#{reference_id}%{match.group(3)}{match.group(4)})"
        if new_args != args:
            updates.append((int(action_id), new_args))
    for action_id, new_args in updates:
        con.execute(
            "UPDATE function SET Args=? WHERE Id=?", (new_args, action_id)
        )
    return len(updates)


def _reject_script_references(
    con: sqlite3.Connection, tag_name: str, index: int
) -> None:
    """Fail closed when any user script body mentions ``tag_name``.

    ``ScriptList.Data`` is a 4-byte big-endian UTF-16BE byte length followed
    by the script text.  Raw UTF-16BE/UTF-8 scans are kept as a safety net for
    undecodable payloads.
    """

    if not _table_exists(con, "ScriptList"):
        return
    token = re.compile(
        r"(?<![A-Za-z0-9_.])" + re.escape(tag_name) + r"(?![A-Za-z0-9_.])"
    )
    raw_utf16 = tag_name.encode("utf-16-be")
    raw_utf8 = tag_name.encode("utf-8")
    hits: list[str] = []
    for script_id, name, data in con.execute(
        "SELECT Id, Name, Data FROM ScriptList ORDER BY Id"
    ).fetchall():
        if data is None:
            continue
        blob = bytes(data)
        body = b""
        if len(blob) >= 4 and struct.unpack_from(">I", blob, 0)[0] == len(blob) - 4:
            body = blob[4:]
        text = None
        if body:
            try:
                text = body.decode("utf-16-be")
            except UnicodeDecodeError:
                text = None
        if (text is not None and token.search(text)) or raw_utf16 in blob or raw_utf8 in blob:
            hits.append(f"{name!r} (Id {script_id})")
    if hits:
        raise HmiprojPatchError(
            f"ops[{index}] rename_tag: tag {tag_name!r} is referenced by "
            f"script body {', '.join(hits)}; refusing to rename a tag whose "
            "script text would be silently broken"
        )


def _rename_array_elements(
    con: sqlite3.Connection,
    tag_id: int,
    old_name: str,
    new_name: str,
) -> int:
    """Rename ``Tags_Array`` element rows that follow the ``parent[idx]``
    convention.  Rows whose names do not match the convention are left alone."""

    if not _table_exists(con, "Tags_Array"):
        return 0
    columns = {
        str(row[1])
        for row in con.execute("PRAGMA table_info('Tags_Array')").fetchall()
    }
    if not {"Id", "Name", "PId"} <= columns:
        return 0
    updates: list[tuple[str, int]] = []
    for element_id, element_name in con.execute(
        "SELECT Id, Name FROM Tags_Array WHERE PId=?", (tag_id,)
    ).fetchall():
        index = int(element_id) - (int(tag_id) << 16) - 1
        expected = f"{old_name}[{index}]"
        if element_name == expected:
            updates.append((f"{new_name}[{index}]", int(element_id)))
    for name, element_id in updates:
        con.execute(
            "UPDATE Tags_Array SET Name=? WHERE Id=?", (name, element_id)
        )
    return len(updates)


# ---------------------------------------------------------------------------
# Field validation helpers
# ---------------------------------------------------------------------------


def _require_identifier(
    op: dict[str, Any], field: str, index: int
) -> str:
    value = op.get(field)
    if not isinstance(value, str) or not value.strip():
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: '{field}' must be a non-empty string"
        )
    if any(ord(char) < 32 for char in value):
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: '{field}' must not contain control "
            "characters"
        )
    return value


def _require_text(op: dict[str, Any], field: str, index: int) -> str:
    value = op.get(field)
    if not isinstance(value, str):
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: '{field}' must be a string"
        )
    return value


def _finite_number(
    op: dict[str, Any],
    field: str,
    index: int,
    *,
    default: float | None = None,
) -> float:
    if field not in op:
        if default is None:
            raise HmiprojPatchError(
                f"ops[{index}] {op['op']}: '{field}' is required"
            )
        return float(default)
    value = op[field]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: '{field}' must be a finite number"
        )
    number = float(value)
    if not _is_finite(number):
        raise HmiprojPatchError(
            f"ops[{index}] {op['op']}: '{field}' must be a finite number"
        )
    return number


def _is_finite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))


# ---------------------------------------------------------------------------
# Snapshot / audit
# ---------------------------------------------------------------------------


def _table_names(con: sqlite3.Connection) -> list[str]:
    names = [
        str(row[0])
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    ]
    return [
        name
        for name in names
        if name == "sqlite_sequence" or not name.startswith("sqlite_")
    ]


def _ordered_rows(
    con: sqlite3.Connection, table: str
) -> list[tuple[Any, ...]]:
    try:
        return con.execute(
            f"SELECT * FROM {_quote_ident(table)} ORDER BY rowid"
        ).fetchall()
    except sqlite3.OperationalError:
        primary = [
            str(row[1])
            for row in con.execute(
                f"PRAGMA table_info({_quote_ident(table)})"
            ).fetchall()
            if int(row[5]) > 0
        ]
        order = (
            " ORDER BY " + ", ".join(_quote_ident(column) for column in primary)
            if primary
            else ""
        )
        return con.execute(
            f"SELECT * FROM {_quote_ident(table)}{order}"
        ).fetchall()


def _encode_db_value(value: Any) -> bytes:
    if value is None:
        return b"N"
    if isinstance(value, bool):
        return b"B1" if value else b"B0"
    if isinstance(value, int):
        return b"I" + str(value).encode("ascii")
    if isinstance(value, float):
        return b"F" + struct.pack(">d", value)
    if isinstance(value, str):
        return b"S" + value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        payload = bytes(value)
        return b"D" + struct.pack(">Q", len(payload)) + payload
    raise HmiprojPatchError(
        f"cannot snapshot unexpected SQLite value type {type(value).__name__}"
    )


def _table_digest(con: sqlite3.Connection, table: str) -> str:
    digest = hashlib.sha256()
    for row in _ordered_rows(con, table):
        row_digest = hashlib.sha256()
        for value in row:
            encoded = _encode_db_value(value)
            row_digest.update(struct.pack(">I", len(encoded)))
            row_digest.update(encoded)
        digest.update(row_digest.digest())
    return digest.hexdigest()


def _blob_digest(value: Any) -> str:
    if value is None:
        return "-"
    return hashlib.sha256(bytes(value)).hexdigest()


def _snapshot(con: sqlite3.Connection) -> _DbSnapshot:
    table_digests = {
        table: _table_digest(con, table) for table in _table_names(con)
    }
    screen_hashes: dict[int, str] = {}
    screen_classes: dict[int, str | None] = {}
    if _table_exists(con, "Screen"):
        for row_id, class_name, data in con.execute(
            "SELECT Id, ClassName, Data FROM Screen ORDER BY Id"
        ).fetchall():
            screen_hashes[int(row_id)] = _blob_digest(data)
            screen_classes[int(row_id)] = (
                str(class_name) if class_name is not None else None
            )
    return _DbSnapshot(
        table_digests=table_digests,
        screen_hashes=screen_hashes,
        screen_classes=screen_classes,
    )


def _audit(
    before: _DbSnapshot,
    after: _DbSnapshot,
    expected: _DbSnapshot,
    outcomes: Sequence[_OpOutcome],
) -> PatchAuditSummary:
    changed_tables = sorted(
        name
        for name in set(before.table_digests) | set(after.table_digests)
        if before.table_digests.get(name) != after.table_digests.get(name)
    )
    readback_table_mismatch = sorted(
        name
        for name in set(expected.table_digests) | set(after.table_digests)
        if expected.table_digests.get(name) != after.table_digests.get(name)
    )

    allowed_tables = {"sqlite_sequence", "TableTrigger"}
    expected_screens: set[int] = set()
    expected_removed_screens: set[int] = set()
    for outcome in outcomes:
        allowed_tables.update(outcome.result.touched_tables)
        expected_screens.update(outcome.screen_ids)
        expected_removed_screens.update(outcome.removed_screen_ids)

    unexpected_tables = [
        name for name in changed_tables if name not in allowed_tables
    ]

    before_ids = set(before.screen_hashes)
    after_ids = set(after.screen_hashes)
    expected_ids = set(expected.screen_hashes)
    added_screens = sorted(after_ids - before_ids)
    removed_screens = sorted(before_ids - after_ids)
    unexpected_removed_screens = sorted(
        screen_id
        for screen_id in removed_screens
        if screen_id not in expected_removed_screens
    )
    readback_screen_mismatch = sorted(
        screen_id
        for screen_id in expected_ids | after_ids
        if expected.screen_hashes.get(screen_id)
        != after.screen_hashes.get(screen_id)
    )
    changed_screens = {
        screen_id
        for screen_id in before_ids & after_ids
        if before.screen_hashes[screen_id] != after.screen_hashes[screen_id]
    }
    unexpected_screens = sorted(changed_screens - expected_screens)

    untouched_controls = sum(
        1
        for screen_id in before_ids & after_ids
        if screen_id not in expected_screens
        and before.screen_hashes[screen_id] == after.screen_hashes[screen_id]
        and before.screen_classes.get(screen_id) is not None
    )

    passed = not (
        readback_table_mismatch
        or unexpected_tables
        or added_screens
        or unexpected_removed_screens
        or readback_screen_mismatch
        or unexpected_screens
    )
    return PatchAuditSummary(
        tables_checked=len(before.table_digests),
        tables_changed=tuple(changed_tables),
        unexpected_table_changes=tuple(unexpected_tables),
        untouched_controls_verified=untouched_controls,
        passed=passed,
    )


def _audit_failure_message(audit: PatchAuditSummary) -> str:
    parts: list[str] = []
    if audit.unexpected_table_changes:
        parts.append(
            f"unexpected table change(s): {list(audit.unexpected_table_changes)}"
        )
    if not audit.passed and not parts:
        parts.append(
            "output readback differs from the edited database (control/table "
            "byte audit failed)"
        )
    if audit.tables_changed:
        parts.append(f"changed table(s): {list(audit.tables_changed)}")
    return "patch audit failed: " + "; ".join(parts)


# ---------------------------------------------------------------------------
# Project sidecars
# ---------------------------------------------------------------------------


def _copy_project_sidecars(src_path: Path, out_path: Path) -> None:
    """Copy top-level compile sidecars and resource subdirectories to out_dir.

    The ``.hmiproj`` itself is written separately; build/VCS directories are
    skipped so a large ``obj/`` tree is not duplicated.  Top-level sidecars
    include ``projectInfo.xml``, ``version`` (required by InoTouchPad to pack
    ``runtime.bin`` without legacy-upgrade fallback), ``iot.ini``,
    ``alarmtable.db``, and ``logo.*``.
    """

    src_dir = src_path.parent
    out_dir = out_path.parent
    try:
        if src_dir.resolve() == out_dir.resolve():
            return
        out_resolved = out_dir.resolve()
    except OSError:
        out_resolved = out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    for sidecar_name in _TOP_LEVEL_SIDECAR_FILES:
        sidecar = src_dir / sidecar_name
        if sidecar.is_file():
            shutil.copy2(sidecar, out_dir / sidecar.name)

    # ``logo.*`` is a top-level compile input (ITP reads logo.hex/png beside
    # the project), so it must travel with the sidecar copy rather than being
    # left behind with the source directory.
    for logo in sorted(src_dir.glob("logo.*")):
        if logo.is_file():
            shutil.copy2(logo, out_dir / logo.name)

    for child in sorted(src_dir.iterdir()):
        if not child.is_dir():
            continue
        if child.name.lower() in _TOP_LEVEL_SIDECAR_SKIP:
            continue
        try:
            child_resolved = child.resolve()
            # Never copy the output directory into itself (out may be nested
            # inside the source project directory).
            out_resolved.relative_to(child_resolved)
            continue
        except ValueError:
            pass
        except OSError:
            pass
        shutil.copytree(
            child, out_dir / child.name, dirs_exist_ok=True
        )


def _publish_synced_devxml(
    out_dir: Path, devxml_overrides: dict[int, Path]
) -> None:
    """Atomically copy synced PLC symbol XML files into ``<out_dir>/DevXml``."""

    dev_dir = out_dir / "DevXml"
    dev_dir.mkdir(parents=True, exist_ok=True)
    for conn_id, xml_src in sorted(devxml_overrides.items()):
        target = dev_dir / f"{int(conn_id)}.xml"
        try:
            if target.exists() and target.resolve() == xml_src.resolve():
                continue
        except OSError:
            pass
        tmp = dev_dir / f".{int(conn_id)}.{uuid4().hex}.xml.tmp"
        try:
            shutil.copy2(xml_src, tmp)
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise