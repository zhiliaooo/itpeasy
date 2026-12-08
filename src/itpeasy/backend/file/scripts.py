"""Read/write user QtScript bodies (``ScriptList``) and schedulers.

Verified vendor layout (V1R7C03SPC2, ``examples/`` projects + reference
evidence):

* ``ScriptList(Id, Name, Param, Comment, Data BLOB, FolderId DEFAULT -1,
  Password BLOB)``.
* ``ScriptList.Data`` = ``u32 big-endian byte length`` + UTF-16BE script text.
  Vendor bodies use CRLF line endings; :func:`encode_script_body` normalizes
  every body to CRLF before encoding, and :func:`decode_script_body` verifies
  the declared length matches the payload.
* ``ScriptList.Param`` is ``NULL`` in all 29 vendor sample rows, so the vendor
  encoding is unconfirmed.  This module writes a compact UTF-8 JSON array when
  parameters are declared and accepts JSON, comma-separated text, or the same
  length-prefixed UTF-16BE form when reading, so round-trips stay lossless.
* ``Schedulers(Name, Event, Description, Id, Comment, EventId, SortId)`` with
  ``EventId`` 1/2/4/8/12 = ``X秒``/``每分钟``/``每天``/``切换画面``/``启动``.
  ``Description`` is ``<sec>#`` for ``seconds`` and ``HH:MM#-1`` for ``daily``.
* A scheduler triggers through ``function(TableId=-1, Sender=Scheduler.Id,
  Signal='triggered()', Slot=<script or builtin>, Args=<'''()'' or raw>)``.

All writers take a plain ``sqlite3.Connection`` (the M0 plaintext working copy
from :meth:`NativeSqliteCodec.open_working_db`, or a stdlib in-memory database
in tests).  Every script is linted with
:func:`itpeasy.dsl.script_lint.lint_qtscript` before any row is touched, so a
rejected script can never leave a half-written project behind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sqlite3
import struct
from typing import Any, Iterable, Sequence

from itpeasy.dsl.script_lint import (
    builtin_name_collision,
    is_valid_script_name,
    lint_qtscript,
)

from .codec import NativeSqliteCodec
from .connections import (
    next_positive_id,
    quote_identifier,
    table_columns,
    table_exists,
)

__all__ = [
    "HmiprojScriptError",
    "MAX_SCRIPT_BYTES",
    "SCHEDULER_EVENTS",
    "SCHEDULER_SINGLETON_EVENTS",
    "SCRIPT_HEADER_BYTES",
    "SchedulerRecord",
    "ScriptRecord",
    "ScriptWriteResult",
    "decode_params",
    "decode_script_body",
    "encode_params",
    "encode_script_body",
    "normalize_script_code",
    "read_scripts",
    "read_schedulers",
    "write_scripts",
    "write_scripts_to_hmiproj",
    "write_schedulers",
]

SCRIPT_HEADER_BYTES = 4
MAX_SCRIPT_BYTES = 1 << 20

#: ``event key -> (vendor Event label, EventId)`` verified on R26.0 samples.
SCHEDULER_EVENTS: dict[str, tuple[str, int]] = {
    "seconds": ("X秒", 1),
    "minute": ("每分钟", 2),
    "daily": ("每天", 4),
    "screenChange": ("切换画面", 8),
    "startup": ("启动", 12),
}
SCHEDULER_SINGLETON_EVENTS = frozenset({"screenChange", "startup"})

_EVENT_KEY_BY_ID = {event_id: key for key, (_label, event_id) in SCHEDULER_EVENTS.items()}
_EVENT_KEY_BY_LABEL = {label: key for key, (label, _event_id) in SCHEDULER_EVENTS.items()}
_DAILY_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_SCRIPT_DICT_KEYS = frozenset(
    {"name", "body", "code", "params", "comment", "folder_id"}
)
_SCHEDULER_KEYS = frozenset(
    {
        "name",
        "event",
        "event_id",
        "description",
        "script",
        "slot",
        "args",
        "tag",
        "value",
        "interval",
        "time",
        "comment",
        "actions",
    }
)


class HmiprojScriptError(ValueError):
    """Raised when a script/scheduler cannot be encoded or written safely."""


@dataclass(slots=True)
class ScriptRecord:
    """One ``ScriptList`` row decoded from the project database."""

    script_id: int
    name: str
    params: tuple[str, ...]
    body: str
    comment: str = ""
    folder_id: int = -1

    def to_dict(self) -> dict[str, Any]:
        return {
            "script_id": int(self.script_id),
            "name": self.name,
            "params": list(self.params),
            "body": self.body,
            "comment": self.comment,
            "folder_id": int(self.folder_id),
        }


@dataclass(slots=True)
class SchedulerRecord:
    """One ``Schedulers`` row plus its ``function(TableId=-1)`` actions."""

    scheduler_id: int
    name: str
    event: str
    event_id: int
    description: str = ""
    comment: str = ""
    actions: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scheduler_id": int(self.scheduler_id),
            "name": self.name,
            "event": self.event,
            "event_id": int(self.event_id),
            "description": self.description,
            "comment": self.comment,
            "actions": [dict(action) for action in self.actions],
        }


@dataclass(slots=True)
class ScriptWriteResult:
    """Summary of one :func:`write_scripts_to_hmiproj` call."""

    scripts_written: int
    schedulers_written: int
    script_ids: dict[str, int] = field(default_factory=dict)
    scheduler_ids: dict[str, int] = field(default_factory=dict)
    lint_warnings: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "scripts_written": int(self.scripts_written),
            "schedulers_written": int(self.schedulers_written),
            "script_ids": dict(self.script_ids),
            "scheduler_ids": dict(self.scheduler_ids),
            "lint_warnings": [dict(issue) for issue in self.lint_warnings],
        }


# -- ScriptList encoding ------------------------------------------------------


def normalize_script_code(code: str) -> str:
    """Normalize every line ending to CRLF (the vendor sample convention)."""

    if not isinstance(code, str):
        raise HmiprojScriptError(
            f"script body must be a string (got {type(code).__name__})"
        )
    return code.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def encode_script_body(code: str) -> bytes:
    """Encode a body as ``u32 big-endian length + UTF-16BE text``."""

    raw = normalize_script_code(code).encode("utf-16-be")
    if len(raw) > MAX_SCRIPT_BYTES:
        raise HmiprojScriptError(
            f"script body is larger than {MAX_SCRIPT_BYTES} bytes"
        )
    return struct.pack(">I", len(raw)) + raw


def decode_script_body(blob: Any) -> str:
    """Decode ``ScriptList.Data`` and verify the declared byte length."""

    if blob is None:
        raise HmiprojScriptError("ScriptList.Data is NULL")
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise HmiprojScriptError(
            f"ScriptList.Data is not a BLOB (got {type(blob).__name__})"
        )
    raw = bytes(blob)
    if len(raw) < SCRIPT_HEADER_BYTES:
        raise HmiprojScriptError(
            "ScriptList.Data is not a length-prefixed blob "
            f"({len(raw)} bytes)"
        )
    declared = struct.unpack(">I", raw[:SCRIPT_HEADER_BYTES])[0]
    body = raw[SCRIPT_HEADER_BYTES:]
    if declared != len(body):
        raise HmiprojScriptError(
            f"ScriptList.Data header says {declared} bytes, body has {len(body)}"
        )
    try:
        return body.decode("utf-16-be")
    except UnicodeDecodeError as exc:
        raise HmiprojScriptError(
            f"ScriptList.Data is not valid UTF-16BE: {exc}"
        ) from exc


def encode_params(params: Sequence[str]) -> str | None:
    """Encode declared parameters for the unverified ``ScriptList.Param`` column."""

    values = [str(item).strip() for item in (params or ()) if str(item).strip()]
    if not values:
        return None
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def decode_params(raw: Any) -> tuple[str, ...]:
    """Decode ``ScriptList.Param`` tolerantly (JSON / text / UTF-16BE blob)."""

    if raw is None:
        return ()
    if isinstance(raw, (bytes, bytearray, memoryview)):
        blob = bytes(raw)
        if len(blob) >= SCRIPT_HEADER_BYTES and (
            struct.unpack(">I", blob[:SCRIPT_HEADER_BYTES])[0] == len(blob) - 4
        ):
            try:
                text = blob[4:].decode("utf-16-be")
            except UnicodeDecodeError:
                text = blob.decode("utf-8", errors="replace")
        else:
            text = blob.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    text = text.strip()
    if not text:
        return ()
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, list):
            return tuple(
                str(item).strip() for item in data if str(item).strip()
            )
    return tuple(
        part.strip() for part in re.split(r"[,;]", text) if part.strip()
    )


# -- database helpers ---------------------------------------------------------


def _fetch_rows(
    con: sqlite3.Connection, table: str, order_by: str = "Id"
) -> list[dict[str, Any]]:
    """Return every row as a lower-cased column dict, without assuming columns."""

    cursor = con.execute(
        f'SELECT * FROM {quote_identifier(table)} ORDER BY {quote_identifier(order_by)}'
    )
    keys = [str(column[0]).lower() for column in cursor.description or ()]
    return [
        {key: value for key, value in zip(keys, row)}
        for row in cursor.fetchall()
    ]


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_script(item: dict[str, Any] | ScriptRecord) -> ScriptRecord:
    if isinstance(item, ScriptRecord):
        return item
    if not isinstance(item, dict):
        raise HmiprojScriptError(
            f"script spec must be ScriptRecord or dict (got {type(item).__name__})"
        )
    unknown = set(item) - _SCRIPT_DICT_KEYS
    if unknown:
        raise HmiprojScriptError(
            "script spec has unknown keys "
            f"{sorted(unknown)} (supported: {sorted(_SCRIPT_DICT_KEYS)})"
        )
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HmiprojScriptError("script 'name' must be a non-empty string")
    body = item.get("body")
    if body is None:
        body = item.get("code")
    if not isinstance(body, str):
        raise HmiprojScriptError(f"script {name!r}: 'body'/'code' must be a string")
    params = item.get("params") or ()
    if isinstance(params, str):
        params_tuple = tuple(
            part.strip() for part in params.split(",") if part.strip()
        )
    elif isinstance(params, (list, tuple)):
        params_tuple = tuple(str(part).strip() for part in params if str(part).strip())
    else:
        raise HmiprojScriptError(
            f"script {name!r}: 'params' must be a list, tuple or comma string"
        )
    comment = item.get("comment", "")
    if comment is None:
        comment = ""
    if not isinstance(comment, str):
        raise HmiprojScriptError(f"script {name!r}: 'comment' must be a string")
    folder_id = item.get("folder_id", -1)
    if isinstance(folder_id, bool) or not isinstance(folder_id, int):
        raise HmiprojScriptError(f"script {name!r}: 'folder_id' must be an integer")
    return ScriptRecord(
        script_id=0,
        name=name.strip(),
        params=params_tuple,
        body=body,
        comment=comment,
        folder_id=folder_id,
    )


def _prepare_scripts(
    scripts: Iterable[dict[str, Any] | ScriptRecord],
) -> list[ScriptRecord]:
    records: list[ScriptRecord] = []
    seen: set[str] = set()
    for item in scripts:
        record = _coerce_script(item)
        if record.name in seen:
            raise HmiprojScriptError(f"duplicate script name {record.name!r}")
        if not is_valid_script_name(record.name):
            raise HmiprojScriptError(
                f"script name {record.name!r} is not a valid identifier "
                "(1..64 ASCII letters, digits, '_' or '$')"
            )
        if builtin_name_collision(record.name):
            raise HmiprojScriptError(
                f"script name {record.name!r} collides with a vendor builtin "
                "action slot; use a project-specific prefix"
            )
        encoded = normalize_script_code(record.body).encode("utf-16-be")
        if len(encoded) > MAX_SCRIPT_BYTES:
            raise HmiprojScriptError(
                f"script {record.name!r}: body is larger than {MAX_SCRIPT_BYTES} bytes"
            )
        seen.add(record.name)
        records.append(record)
    return records


def _lint_scripts(
    records: Sequence[ScriptRecord],
    known_tags: dict[str, str] | None,
    strict_lint: bool,
) -> list[dict[str, Any]]:
    """Run the QtScript linter; raise on errors when ``strict_lint`` is set."""

    all_issues: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for record in records:
        result = lint_qtscript(
            record.body,
            script_name=record.name,
            known_tags=known_tags,
            params=record.params,
        )
        for issue in result.issues:
            entry = {"script_name": record.name, **issue.to_dict()}
            all_issues.append(entry)
            if issue.severity == "error":
                errors.append(entry)
    if errors and strict_lint:
        details = "\n".join(
            f"  script {entry['script_name']!r} line {entry['line']}: "
            f"[{entry['code']}] {entry['message']}"
            + (f"  -> {entry['hint']}" if entry.get("hint") else "")
            for entry in errors
        )
        raise HmiprojScriptError(
            "QtScript pre-flight lint rejected the write "
            f"({len(errors)} error(s)); nothing was written:\n{details}"
        )
    if strict_lint:
        return [issue for issue in all_issues if issue["severity"] == "warning"]
    return all_issues


def _delete_stale_scripts(con: sqlite3.Connection, names: Sequence[str]) -> None:
    """Remove scripts outside the batch and every reference that would dangle."""

    stale = [str(name) for name in names if name]
    if not stale:
        return
    placeholders = ",".join("?" for _ in stale)
    function_exists = table_exists(con, "function")
    scheduler_exists = table_exists(con, "Schedulers")
    scheduler_ids: set[int] = set()
    if function_exists:
        if scheduler_exists:
            rows = con.execute(
                'SELECT DISTINCT "Sender" FROM "function" '
                f'WHERE "TableId" = -1 AND "Slot" IN ({placeholders})',
                stale,
            ).fetchall()
            scheduler_ids = {
                int(row[0]) for row in rows if row[0] is not None
            }
        con.execute(
            f'DELETE FROM "function" WHERE "Slot" IN ({placeholders})', stale
        )
        if scheduler_ids:
            sender_placeholders = ",".join("?" for _ in scheduler_ids)
            if scheduler_exists:
                con.execute(
                    f'DELETE FROM "Schedulers" WHERE "Id" IN ({sender_placeholders})',
                    tuple(sorted(scheduler_ids)),
                )
            con.execute(
                'DELETE FROM "function" WHERE "TableId" = -1 '
                f'AND "Sender" IN ({sender_placeholders})',
                tuple(sorted(scheduler_ids)),
            )
    con.execute(
        f'DELETE FROM "ScriptList" WHERE "Name" IN ({placeholders})', stale
    )


def _apply_scripts(
    con: sqlite3.Connection,
    records: Sequence[ScriptRecord],
    *,
    replace_existing: bool,
) -> dict[str, int]:
    """Insert/update the prepared records; return ``name -> ScriptList.Id``."""

    if not table_exists(con, "ScriptList"):
        raise HmiprojScriptError(
            "the project has no 'ScriptList' table; scripts cannot be stored"
        )
    columns = set(table_columns(con, "ScriptList"))
    existing = {
        str(name): int(script_id)
        for script_id, name in con.execute(
            'SELECT "Id", "Name" FROM "ScriptList" WHERE "Id" > 0'
        ).fetchall()
        if isinstance(name, str) and name
    }
    if replace_existing:
        _delete_stale_scripts(
            con, [name for name in existing if name not in {r.name for r in records}]
        )
        existing = {
            str(name): int(script_id)
            for script_id, name in con.execute(
                'SELECT "Id", "Name" FROM "ScriptList" WHERE "Id" > 0'
            ).fetchall()
            if isinstance(name, str) and name
        }

    ids: dict[str, int] = {}
    for record in records:
        values = {
            "Name": record.name,
            "Param": encode_params(record.params),
            "Comment": record.comment,
            "Data": encode_script_body(record.body),
            "FolderId": int(record.folder_id),
            "Password": None,
        }
        if record.name in existing:
            script_id = existing[record.name]
            updatable = {
                key: value
                for key, value in values.items()
                if key in columns and key not in {"Name", "FolderId", "Password"}
            }
            if updatable:
                assignments = ", ".join(
                    f"{quote_identifier(key)} = ?" for key in updatable
                )
                con.execute(
                    f'UPDATE "ScriptList" SET {assignments} WHERE "Id" = ?',
                    tuple(updatable.values()) + (script_id,),
                )
        else:
            script_id = next_positive_id(con, "ScriptList")
            insertable = {
                key: value for key, value in values.items() if key in columns
            }
            insertable["Id"] = script_id
            names = ", ".join(quote_identifier(key) for key in insertable)
            placeholders = ", ".join("?" for _ in insertable)
            con.execute(
                f'INSERT INTO "ScriptList" ({names}) VALUES ({placeholders})',
                tuple(insertable.values()),
            )
            existing[record.name] = script_id
        ids[record.name] = script_id
    return ids


# -- ScriptList public API ----------------------------------------------------


def read_scripts(con: sqlite3.Connection) -> list[ScriptRecord]:
    """Read every user script (positive ``Id``) from ``ScriptList``."""

    if not table_exists(con, "ScriptList"):
        return []
    records: list[ScriptRecord] = []
    for row in _fetch_rows(con, "ScriptList"):
        script_id = _coerce_int(row.get("id"), default=0)
        name = row.get("name")
        if script_id <= 0 or not isinstance(name, str) or not name:
            continue
        body = decode_script_body(row.get("data"))
        records.append(
            ScriptRecord(
                script_id=script_id,
                name=name,
                params=decode_params(row.get("param")),
                body=body,
                comment=str(row.get("comment") or ""),
                folder_id=_coerce_int(row.get("folderid"), default=-1),
            )
        )
    return records


def write_scripts(
    con: sqlite3.Connection,
    scripts: Sequence[dict[str, Any] | ScriptRecord],
    *,
    known_tags: dict[str, str] | None = None,
    strict_lint: bool = True,
    replace_existing: bool = False,
) -> dict[str, int]:
    """Upsert scripts, linting every body before touching the database.

    ``strict_lint=True`` (default) raises :class:`HmiprojScriptError` listing
    every error-level trap, and no SQL is executed.  With
    ``strict_lint=False`` the bodies are written and the caller is responsible
    for reviewing them.  ``replace_existing=True`` deletes scripts that are not
    in this batch together with their ``function`` rows (and any scheduler that
    would lose its bound script).
    """

    records = _prepare_scripts(scripts)
    _lint_scripts(records, known_tags, strict_lint)
    return _apply_scripts(con, records, replace_existing=replace_existing)


# -- Schedulers ----------------------------------------------------------------


def _resolve_script_name(
    con: sqlite3.Connection, name: str, script_ids: dict[str, int] | None
) -> int:
    if script_ids is not None and name in script_ids:
        return int(script_ids[name])
    if table_exists(con, "ScriptList"):
        row = con.execute(
            'SELECT "Id" FROM "ScriptList" WHERE "Name" = ? AND "Id" > 0',
            (name,),
        ).fetchone()
        if row is not None:
            return int(row[0])
    raise HmiprojScriptError(
        f"scheduler references undeclared script {name!r}"
    )


def _resolve_tag_id(
    con: sqlite3.Connection, name: str, tag_ids: dict[str, int] | None
) -> int:
    if tag_ids is not None and name in tag_ids:
        return int(tag_ids[name])
    if table_exists(con, "Tags"):
        row = con.execute(
            'SELECT "Id" FROM "Tags" WHERE "Name" = ? AND "Id" > 0', (name,)
        ).fetchone()
        if row is not None:
            return int(row[0])
    raise HmiprojScriptError(f"scheduler action references unknown tag {name!r}")


def _format_number(value: Any) -> str:
    if isinstance(value, bool):
        raise HmiprojScriptError("numeric value must not be a boolean")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise HmiprojScriptError(f"numeric value must be finite (got {value!r})")
        return str(int(value)) if value.is_integer() else f"{value:g}"
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise HmiprojScriptError(f"numeric value expected (got {value!r})") from exc
    if not math.isfinite(number):
        raise HmiprojScriptError(f"numeric value must be finite (got {value!r})")
    return str(int(number)) if number.is_integer() else f"{number:g}"


def _resolve_event(item: dict[str, Any]) -> tuple[str, str, int]:
    raw_event = item.get("event")
    if raw_event is None and "event_id" in item:
        event_id = _coerce_int(item.get("event_id"), default=-1)
        key = _EVENT_KEY_BY_ID.get(event_id)
        if key is None:
            raise HmiprojScriptError(
                f"scheduler {item.get('name')!r}: unknown event_id {event_id}"
            )
        label, resolved_id = SCHEDULER_EVENTS[key]
        return key, label, resolved_id
    text = str(raw_event or "").strip()
    if text in SCHEDULER_EVENTS:
        label, event_id = SCHEDULER_EVENTS[text]
        return text, label, event_id
    key = _EVENT_KEY_BY_LABEL.get(text)
    if key is not None:
        label, event_id = SCHEDULER_EVENTS[key]
        return key, label, event_id
    raise HmiprojScriptError(
        f"scheduler {item.get('name')!r}: event must be one of "
        f"{sorted(SCHEDULER_EVENTS)} (or a vendor label such as 'X秒')"
    )


def _scheduler_description(
    event_key: str, item: dict[str, Any]
) -> str | None:
    description = item.get("description")
    if event_key == "seconds":
        if "interval" not in item:
            if description is None:
                raise HmiprojScriptError(
                    "scheduler 'seconds' event requires 'interval' (0.1..60)"
                )
            return str(description)
        if isinstance(item.get("interval"), bool):
            raise HmiprojScriptError(
                "scheduler 'interval' must be a number in [0.1, 60]"
            )
        try:
            interval = float(item.get("interval"))
        except (TypeError, ValueError) as exc:
            raise HmiprojScriptError(
                f"scheduler 'interval' must be a number in [0.1, 60] "
                f"(got {item.get('interval')!r})"
            ) from exc
        if not 0.1 <= interval <= 60.0:
            raise HmiprojScriptError(
                f"scheduler 'interval' must be in [0.1, 60] (got {interval})"
            )
        return f"{_format_number(interval)}#"
    if event_key == "daily":
        if "time" not in item:
            if description is None:
                raise HmiprojScriptError(
                    "scheduler 'daily' event requires 'time' as 'HH:MM'"
                )
            return str(description)
        time_text = str(item.get("time") or "").strip()
        if not _DAILY_TIME_RE.match(time_text):
            raise HmiprojScriptError(
                f"scheduler 'time' must be 'HH:MM' 24h (got {item.get('time')!r})"
            )
        return f"{time_text}#-1"
    return None


def _build_action(
    con: sqlite3.Connection,
    action: dict[str, Any],
    scheduler_name: str,
    script_ids: dict[str, int] | None,
    tag_ids: dict[str, int] | None,
) -> dict[str, Any]:
    if not isinstance(action, dict):
        raise HmiprojScriptError(
            f"scheduler {scheduler_name!r}: actions must be objects"
        )
    mode_names = [
        key for key in ("script", "slot", "tag") if action.get(key) is not None
    ]
    if len(mode_names) != 1:
        raise HmiprojScriptError(
            f"scheduler {scheduler_name!r}: each action needs exactly one of "
            "'script', 'slot' or 'tag'"
        )
    mode = mode_names[0]
    signal = str(action.get("signal") or "triggered()")
    if mode == "script":
        script = str(action.get("script") or "").strip()
        if not script:
            raise HmiprojScriptError(
                f"scheduler {scheduler_name!r}: 'script' must be a non-empty name"
            )
        _resolve_script_name(con, script, script_ids)
        return {"signal": signal, "slot": script, "args": "()"}
    if mode == "tag":
        tag = str(action.get("tag") or "").strip()
        if not tag:
            raise HmiprojScriptError(
                f"scheduler {scheduler_name!r}: 'tag' must be a non-empty name"
            )
        tag_id = _resolve_tag_id(con, tag, tag_ids)
        slot = "SetValue"
        if "value" not in action:
            raise HmiprojScriptError(
                f"scheduler {scheduler_name!r}: tag action requires 'value'"
            )
        args = f"({tag}#{tag_id}%1,{_format_number(action.get('value'))})"
        return {"signal": signal, "slot": slot, "args": args}
    slot = str(action.get("slot") or "").strip()
    if not slot:
        raise HmiprojScriptError(
            f"scheduler {scheduler_name!r}: 'slot' must be a non-empty action name"
        )
    args = action.get("args")
    if args is not None and not isinstance(args, str):
        raise HmiprojScriptError(
            f"scheduler {scheduler_name!r}: 'args' must be a string or null"
        )
    return {"signal": signal, "slot": slot, "args": args}


def _scheduler_actions(
    con: sqlite3.Connection,
    item: dict[str, Any],
    script_ids: dict[str, int] | None,
    tag_ids: dict[str, int] | None,
) -> list[dict[str, Any]]:
    name = str(item.get("name") or "")
    raw_actions = item.get("actions")
    if raw_actions is not None:
        if not isinstance(raw_actions, (list, tuple)) or not raw_actions:
            raise HmiprojScriptError(
                f"scheduler {name!r}: 'actions' must be a non-empty list"
            )
        return [
            _build_action(con, action, name, script_ids, tag_ids)
            for action in raw_actions
        ]
    action_keys = {key for key in ("script", "slot", "tag") if item.get(key) is not None}
    if not action_keys:
        raise HmiprojScriptError(
            f"scheduler {name!r}: needs 'script', 'slot', 'tag' or 'actions'"
        )
    top_level = {
        key: item[key] for key in ("script", "slot", "tag", "args", "value")
        if key in item
    }
    return [_build_action(con, top_level, name, script_ids, tag_ids)]


def read_schedulers(con: sqlite3.Connection) -> list[SchedulerRecord]:
    """Read every ``Schedulers`` row with its ``function(TableId=-1)`` actions."""

    if not table_exists(con, "Schedulers"):
        return []
    actions_by_sender: dict[int, list[dict[str, Any]]] = {}
    if table_exists(con, "function"):
        for row in _fetch_rows(con, "function"):
            table_id = _coerce_int(row.get("tableid"), default=0)
            sender = _coerce_int(row.get("sender"), default=0)
            if table_id != -1 or sender == 0:
                continue
            actions_by_sender.setdefault(sender, []).append(
                {
                    "signal": str(row.get("signal") or ""),
                    "slot": str(row.get("slot") or ""),
                    "args": row.get("args"),
                }
            )
    records: list[SchedulerRecord] = []
    for row in _fetch_rows(con, "Schedulers"):
        scheduler_id = _coerce_int(row.get("id"), default=0)
        if scheduler_id == 0:
            continue
        event_id = _coerce_int(row.get("eventid"), default=0)
        event = _EVENT_KEY_BY_ID.get(event_id)
        if event is None:
            event = _EVENT_KEY_BY_LABEL.get(
                str(row.get("event") or "").strip(),
                str(row.get("event") or ""),
            )
        records.append(
            SchedulerRecord(
                scheduler_id=scheduler_id,
                name=str(row.get("name") or ""),
                event=event,
                event_id=event_id,
                description=str(row.get("description") or ""),
                comment=str(row.get("comment") or ""),
                actions=tuple(actions_by_sender.get(scheduler_id, ())),
            )
        )
    return records


def _apply_schedulers(
    con: sqlite3.Connection,
    schedulers: Sequence[dict[str, Any]],
    *,
    script_ids: dict[str, int] | None = None,
    tag_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    if not schedulers:
        return {}
    if not table_exists(con, "Schedulers"):
        raise HmiprojScriptError(
            "the project has no 'Schedulers' table; schedulers cannot be stored"
        )
    function_exists = table_exists(con, "function")
    columns = set(table_columns(con, "Schedulers"))
    function_columns = (
        set(table_columns(con, "function")) if function_exists else set()
    )
    existing = {
        str(name): int(scheduler_id)
        for scheduler_id, name in con.execute(
            'SELECT "Id", "Name" FROM "Schedulers" WHERE "Id" > 0'
        ).fetchall()
        if isinstance(name, str) and name
    }
    batch_names = {
        str(item.get("name") or "").strip()
        for item in schedulers
        if isinstance(item, dict)
    }

    ids: dict[str, int] = {}
    seen: set[str] = set()
    seen_singletons: dict[str, str] = {}
    next_function_id = (
        next_positive_id(con, "function") if function_exists else 0
    )
    for raw_item in schedulers:
        if not isinstance(raw_item, dict):
            raise HmiprojScriptError(
                f"scheduler spec must be a dict (got {type(raw_item).__name__})"
            )
        unknown = set(raw_item) - _SCHEDULER_KEYS
        if unknown:
            raise HmiprojScriptError(
                f"scheduler spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_SCHEDULER_KEYS)})"
            )
        name = str(raw_item.get("name") or "").strip()
        if not name or len(name) > 64:
            raise HmiprojScriptError(
                "scheduler 'name' must be a 1..64 character string"
            )
        if name in seen:
            raise HmiprojScriptError(f"duplicate scheduler name {name!r}")
        seen.add(name)
        event_key, event_label, event_id = _resolve_event(raw_item)
        if event_key in SCHEDULER_SINGLETON_EVENTS:
            if event_key in seen_singletons:
                raise HmiprojScriptError(
                    f"scheduler {name!r}: system event {event_key!r} can only be "
                    "configured once per project"
                )
            seen_singletons[event_key] = name
            existing_row = con.execute(
                'SELECT "Name" FROM "Schedulers" '
                'WHERE "EventId" = ? AND "Name" != ? LIMIT 1',
                (event_id, name),
            ).fetchone()
            if existing_row is not None:
                raise HmiprojScriptError(
                    f"scheduler {name!r}: system event {event_key!r} is already "
                    f"configured by {existing_row[0]!r}; only one per project"
                )
        description = _scheduler_description(event_key, raw_item)
        comment = raw_item.get("comment", "")
        if comment is None:
            comment = ""
        if not isinstance(comment, str):
            raise HmiprojScriptError(
                f"scheduler {name!r}: 'comment' must be a string"
            )
        actions = _scheduler_actions(con, raw_item, script_ids, tag_ids)
        values = {
            "Name": name,
            "Event": event_label,
            "Description": description,
            "Comment": comment,
            "EventId": event_id,
            "SortId": None,
            "Id": None,
        }
        if name in existing:
            scheduler_id = existing[name]
            values["SortId"] = float(scheduler_id)
            updatable = {
                key: value
                for key, value in values.items()
                if key in columns and key not in {"Id", "Name"}
            }
            assignments = ", ".join(
                f"{quote_identifier(key)} = ?" for key in updatable
            )
            con.execute(
                f'UPDATE "Schedulers" SET {assignments} WHERE "Id" = ?',
                tuple(updatable.values()) + (scheduler_id,),
            )
        else:
            scheduler_id = next_positive_id(con, "Schedulers")
            values["Id"] = scheduler_id
            values["SortId"] = float(scheduler_id)
            insertable = {
                key: value for key, value in values.items() if key in columns
            }
            names = ", ".join(quote_identifier(key) for key in insertable)
            placeholders = ", ".join("?" for _ in insertable)
            con.execute(
                f'INSERT INTO "Schedulers" ({names}) VALUES ({placeholders})',
                tuple(insertable.values()),
            )
            existing[name] = scheduler_id

        if function_exists:
            con.execute(
                'DELETE FROM "function" WHERE "TableId" = -1 AND "Sender" = ?',
                (scheduler_id,),
            )
            for action in actions:
                function_values = {
                    "Id": next_function_id,
                    "TableId": -1,
                    "Sender": scheduler_id,
                    "Signal": action["signal"],
                    "Slot": action["slot"],
                    "Args": action["args"],
                }
                insertable = {
                    key: value
                    for key, value in function_values.items()
                    if key in function_columns
                }
                names = ", ".join(quote_identifier(key) for key in insertable)
                placeholders = ", ".join("?" for _ in insertable)
                con.execute(
                    f'INSERT INTO "function" ({names}) VALUES ({placeholders})',
                    tuple(insertable.values()),
                )
                next_function_id += 1
        elif actions:
            raise HmiprojScriptError(
                "the project has no 'function' table; scheduler actions cannot "
                "be bound"
            )
        ids[name] = scheduler_id
    return ids


def write_schedulers(
    con: sqlite3.Connection,
    schedulers: Sequence[dict[str, Any]],
    *,
    script_ids: dict[str, int] | None = None,
    tag_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Upsert ``Schedulers`` rows and their ``function(TableId=-1)`` bindings.

    Each scheduler dict accepts ``name``, ``event`` (canonical key or vendor
    label), ``interval`` (``seconds``), ``time`` (``daily``), ``comment`` and
    exactly one of ``script`` / ``slot`` / ``tag`` (or an ``actions`` list of
    those).  A ``tag`` action writes ``SetValue`` with
    ``(TagName#TagId%1,value)``; ``slot`` passes a builtin action through.
    """

    return _apply_schedulers(
        con, schedulers, script_ids=script_ids, tag_ids=tag_ids
    )


# -- file-level convenience ----------------------------------------------------


def _tag_type_map(con: sqlite3.Connection) -> dict[str, str] | None:
    """``name -> type label`` from ``Tags``/``Tags_Array`` for lint reference checks.

    Returns ``None`` when neither table exists so the linter treats tag types as
    unverified instead of reporting every literal reference as unknown.
    """

    found_table = False
    mapping: dict[str, str] = {}
    for table in ("Tags", "Tags_Array"):
        if not table_exists(con, table):
            continue
        found_table = True
        try:
            rows = con.execute(
                f'SELECT "Name", "DataType" FROM {quote_identifier(table)}'
            ).fetchall()
        except sqlite3.Error:
            continue
        for name, data_type in rows:
            if not isinstance(name, str) or not name or name in mapping:
                continue
            mapping[name] = "Bit" if _coerce_int(data_type, default=0) == 9 else "Data"
    return mapping if found_table else None


def write_scripts_to_hmiproj(
    src: Path,
    out: Path,
    scripts: Sequence[dict[str, Any] | ScriptRecord] = (),
    schedulers: Sequence[dict[str, Any]] = (),
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
    known_tags: dict[str, str] | None = None,
    strict_lint: bool = True,
    replace_existing: bool = False,
) -> ScriptWriteResult:
    """Write scripts and schedulers into a re-encrypted copy of ``src``.

    The plaintext working copy comes from
    :meth:`NativeSqliteCodec.open_working_db`; on lint failure the context
    manager aborts before encryption, so ``out`` is never created or modified.
    """

    src_path = Path(src)
    out_path = Path(out)
    resolved_codec = codec or NativeSqliteCodec()
    records = _prepare_scripts(scripts)
    with resolved_codec.open_working_db(
        src_path, out=out_path, force=force, write=True
    ) as con:
        resolved_tags = (
            known_tags if known_tags is not None else _tag_type_map(con)
        )
        warnings = _lint_scripts(records, resolved_tags, strict_lint)
        script_ids = _apply_scripts(
            con, records, replace_existing=replace_existing
        )
        scheduler_ids = _apply_schedulers(
            con, list(schedulers or ()), script_ids=script_ids
        )
    return ScriptWriteResult(
        scripts_written=len(script_ids),
        schedulers_written=len(scheduler_ids),
        script_ids=script_ids,
        scheduler_ids=scheduler_ids,
        lint_warnings=tuple(warnings),
    )