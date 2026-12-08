"""History data logs (``DataLogs``/``AlarmLogs``) for the file backend (v0.4).

Verified V1R7C03SPC2 layout (``PRAGMA table_info`` on the installed
``examples/Trend``, ``examples/AlarmLog``, ``examples/recipe`` and
``examples/Recipe_func`` projects):

* ``DataLogs``: Id, Name, NumOfDataRecordsPerLog (default 500), Path
  (0 local / 1 storage card / 2 USB), LoggingMethod (0 raise event /
  1 display system alarm / 2 circular log), FillLevel (default 90),
  EnableLoggingAtRuntimeStart (0/1), ResponseAtRuntimeStart (0 append /
  1 reset), Comment, SortId.
* ``AlarmLogs`` adds ``LogAlarmTextAndErrorLocation`` (default 1) before
  ``LoggingMethod``.  A deployed revision may order ``Password``/optional
  trailing columns differently, so every statement names its columns and is
  intersected with the columns that actually exist.
* Every vendor project keeps a system row ``Id = -1 ('<Undefined>')``.  That
  row is never selected for update and never deleted; new rows start at
  ``MAX(Id)+1 WHERE Id > 0``.
* Tag logging is bound on the variable row itself:
  ``Tags.DataLogId``, ``Tags.LoggingCycleId`` (``Cycles.Id``) and
  ``Tags.LoggingAcquisitionMode`` (0 on change / 1 on demand / 2 cyclic
  continuous).  The vendor samples use mode 2 and the 1 s cycle (3).

The writers are database-agnostic: they take a plain ``sqlite3.Connection``
(the M0 plaintext working copy, or a stdlib in-memory database in tests).
The file-level wrappers decrypt a copy through
:meth:`NativeSqliteCodec.open_working_db`.
"""

from __future__ import annotations

from collections.abc import Iterable as AbcIterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .codec import NativeSqliteCodec
from .connections import (
    EngineeringDataError,
    next_positive_id,
    quote_identifier,
    table_columns,
    table_exists,
)
from .tags import DEFAULT_ACQUISITION_CYCLE_ID, resolve_cycle_id

#: ``DataLogs.Path`` / ``AlarmLogs.Path`` semantics.
STORAGE_PATHS: dict[str, int] = {
    "local": 0,
    "sd": 1,
    "storagecard": 1,
    "usb": 2,
}

#: ``LoggingMethod`` semantics (the reference tool calls these raiseEvent /
#: displaySystemAlarm / circular).
LOGGING_METHODS: dict[str, int] = {
    "event": 0,
    "raiseevent": 0,
    "alarm": 1,
    "displaysystemalarm": 1,
    "circular": 2,
}

#: ``ResponseAtRuntimeStart`` semantics.
RESPONSE_AT_START: dict[str, int] = {"append": 0, "reset": 1}

#: ``Tags.LoggingAcquisitionMode`` semantics.
LOGGING_ACQUISITION_MODES: dict[str, int] = {
    "onchange": 0,
    "change": 0,
    "ondemand": 1,
    "demand": 1,
    "cyclic": 2,
    "continuous": 2,
}

DEFAULT_RECORDS = 500
DEFAULT_FILL_LEVEL = 90
DEFAULT_LOGGING_METHOD = "circular"
DEFAULT_STORAGE_PATH = "local"
DEFAULT_LOGGING_ACQUISITION_MODE = 2
NAME_MAX_LENGTH = 64
RECORDS_MIN = 1
RECORDS_MAX = 100_000
FILL_LEVEL_MIN = 1
FILL_LEVEL_MAX = 100

_DATA_LOG_KEYS = frozenset(
    {
        "name",
        "records",
        "path",
        "logging_method",
        "fill_level",
        "enable_at_start",
        "response_at_start",
        "reset_at_start",
        "comment",
        "tags",
    }
)

_ALARM_LOG_KEYS = frozenset(
    {
        "name",
        "records",
        "path",
        "logging_method",
        "fill_level",
        "enable_at_start",
        "response_at_start",
        "reset_at_start",
        "log_alarm_text_and_error_location",
        "comment",
        "alarm_classes",
    }
)


class HmiprojHistoryError(ValueError):
    """Raised when a history definition cannot be written safely."""


@dataclass(slots=True)
class DataLogSpec:
    """One ``DataLogs`` row plus the variables that log to it.

    ``tags`` entries are either a variable name or a dict with keys ``name``,
    optional ``cycle`` (a ``Cycles`` name or id, default 1 s) and optional
    ``mode`` (``on_change`` / ``on_demand`` / ``cyclic``, default ``cyclic``).
    ``tags=None`` leaves existing tag bindings untouched; ``tags=[]`` clears
    the variables currently bound to this log.
    """

    name: str
    records: int = DEFAULT_RECORDS
    path: str | int = DEFAULT_STORAGE_PATH
    logging_method: str | int = DEFAULT_LOGGING_METHOD
    fill_level: int = DEFAULT_FILL_LEVEL
    enable_at_start: bool = True
    response_at_start: str | int | bool = "append"
    comment: str = ""
    tags: list[str | dict[str, Any]] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DataLogSpec":
        if not isinstance(data, dict):
            raise HmiprojHistoryError(
                f"data log spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _DATA_LOG_KEYS
        if unknown:
            raise HmiprojHistoryError(
                f"data log spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_DATA_LOG_KEYS)})"
            )
        payload = dict(data)
        if "reset_at_start" in payload:
            if "response_at_start" in payload:
                raise HmiprojHistoryError(
                    "data log spec cannot set both response_at_start and "
                    "reset_at_start"
                )
            payload["response_at_start"] = payload.pop("reset_at_start")
        return cls(**payload)


@dataclass(slots=True)
class AlarmLogSpec:
    """One ``AlarmLogs`` row and optionally the alarm classes it records.

    ``alarm_classes`` entries are ``AlarmClasses.Name`` strings or positive
    ``AlarmClasses.Id`` integers.  ``None`` leaves existing ``LogId`` bindings
    untouched; a list replaces them for this log (classes previously pointing
    at this log but no longer listed are unbound).
    """

    name: str
    records: int = DEFAULT_RECORDS
    path: str | int = DEFAULT_STORAGE_PATH
    logging_method: str | int = DEFAULT_LOGGING_METHOD
    fill_level: int = DEFAULT_FILL_LEVEL
    enable_at_start: bool = True
    response_at_start: str | int | bool = "append"
    log_alarm_text_and_error_location: bool = True
    comment: str = ""
    alarm_classes: list[str | int] | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AlarmLogSpec":
        if not isinstance(data, dict):
            raise HmiprojHistoryError(
                f"alarm log spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _ALARM_LOG_KEYS
        if unknown:
            raise HmiprojHistoryError(
                f"alarm log spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_ALARM_LOG_KEYS)})"
            )
        payload = dict(data)
        if "reset_at_start" in payload:
            if "response_at_start" in payload:
                raise HmiprojHistoryError(
                    "alarm log spec cannot set both response_at_start and "
                    "reset_at_start"
                )
            payload["response_at_start"] = payload.pop("reset_at_start")
        return cls(**payload)


@dataclass(slots=True)
class HistoryWriteResult:
    """Outcome of :func:`write_history_to_hmiproj`."""

    out_project: Path
    data_log_ids: dict[str, int] = field(default_factory=dict)
    alarm_log_ids: dict[str, int] = field(default_factory=dict)
    tag_bindings: int = 0
    alarm_class_bindings: int = 0


@dataclass(slots=True)
class _TagBinding:
    name: str
    cycle: str | int | None = None
    mode: int = DEFAULT_LOGGING_ACQUISITION_MODE


@dataclass(slots=True)
class _PreparedDataLog:
    values: dict[str, Any]
    bindings: list[tuple[int, str, int, int]] | None


@dataclass(slots=True)
class _PreparedAlarmLog:
    values: dict[str, Any]
    class_ids: list[int] | None


def _semantic_key(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _enum_value(
    value: Any,
    mapping: dict[str, int],
    field_name: str,
    *,
    maximum: int,
) -> int:
    if isinstance(value, bool):
        raise HmiprojHistoryError(f"{field_name} must be a semantic name or integer")
    if isinstance(value, int):
        if not 0 <= value <= maximum:
            raise HmiprojHistoryError(f"{field_name} must be in 0..{maximum}")
        return value
    if isinstance(value, str):
        code = mapping.get(_semantic_key(value))
        if code is None:
            names = ", ".join(sorted(mapping))
            raise HmiprojHistoryError(
                f"unsupported {field_name} {value!r} (supported names: {names})"
            )
        return code
    raise HmiprojHistoryError(f"{field_name} must be a semantic name or integer")


def _normalize_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HmiprojHistoryError(f"{where}.name must be a non-empty string")
    if len(value) > NAME_MAX_LENGTH:
        raise HmiprojHistoryError(
            f"{where}.name must be at most {NAME_MAX_LENGTH} characters"
        )
    return value


def _int_in_range(value: Any, where: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HmiprojHistoryError(f"{where} must be an integer")
    if not minimum <= value <= maximum:
        raise HmiprojHistoryError(f"{where} must be in {minimum}..{maximum}")
    return value


def _bool_flag(value: Any, where: str) -> int:
    if not isinstance(value, bool):
        raise HmiprojHistoryError(f"{where} must be a boolean")
    return 1 if value else 0


def _response_at_start(value: Any, where: str) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    return _enum_value(value, RESPONSE_AT_START, where, maximum=1)


def _common_log_values(
    spec: DataLogSpec | AlarmLogSpec,
    where: str,
) -> dict[str, Any]:
    return {
        "Name": _normalize_name(spec.name, where),
        "NumOfDataRecordsPerLog": _int_in_range(
            spec.records, f"{where}.records", RECORDS_MIN, RECORDS_MAX
        ),
        "Path": _enum_value(spec.path, STORAGE_PATHS, f"{where}.path", maximum=2),
        "LoggingMethod": _enum_value(
            spec.logging_method, LOGGING_METHODS, f"{where}.logging_method",
            maximum=2,
        ),
        "FillLevel": _int_in_range(
            spec.fill_level, f"{where}.fill_level", FILL_LEVEL_MIN, FILL_LEVEL_MAX
        ),
        "EnableLoggingAtRuntimeStart": _bool_flag(
            spec.enable_at_start, f"{where}.enable_at_start"
        ),
        "ResponseAtRuntimeStart": _response_at_start(
            spec.response_at_start, f"{where}.response_at_start"
        ),
        "Comment": _text(spec.comment, f"{where}.comment"),
    }


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise HmiprojHistoryError(f"{where} must be a string")
    return value


def _normalize_tag_binding(item: str | dict[str, Any], where: str) -> _TagBinding:
    if isinstance(item, str):
        name = _normalize_name(item, where)
        return _TagBinding(name=name)
    if not isinstance(item, dict):
        raise HmiprojHistoryError(
            f"{where} must be a tag name or a mapping (got {type(item).__name__})"
        )
    unknown = set(item) - {"name", "cycle", "mode"}
    if unknown:
        raise HmiprojHistoryError(
            f"{where} has unknown keys {sorted(unknown)} "
            "(supported: ['cycle', 'mode', 'name'])"
        )
    name = _normalize_name(item.get("name"), where)
    mode_value = item.get("mode", "cyclic")
    if isinstance(mode_value, bool):
        raise HmiprojHistoryError(f"{where}.mode must be on_change/on_demand/cyclic")
    if isinstance(mode_value, int):
        mode = _int_in_range(mode_value, f"{where}.mode", 0, 2)
    elif isinstance(mode_value, str):
        mode = _enum_value(
            mode_value,
            LOGGING_ACQUISITION_MODES,
            f"{where}.mode",
            maximum=2,
        )
    else:
        raise HmiprojHistoryError(f"{where}.mode must be on_change/on_demand/cyclic")
    cycle = item.get("cycle")
    if cycle is not None and isinstance(cycle, bool):
        raise HmiprojHistoryError(f"{where}.cycle must be a cycle name or id")
    if cycle is not None and not isinstance(cycle, (str, int)):
        raise HmiprojHistoryError(f"{where}.cycle must be a cycle name or id")
    return _TagBinding(name=name, cycle=cycle, mode=mode)


def _normalize_tag_bindings(
    raw: Iterable[str | dict[str, Any]] | None,
    *,
    where: str,
) -> list[_TagBinding] | None:
    if raw is None:
        return None
    if isinstance(raw, (str, bytes)) or not isinstance(raw, AbcIterable):
        raise HmiprojHistoryError(f"{where}.tags must be a list")
    bindings: list[_TagBinding] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        binding = _normalize_tag_binding(item, f"{where}.tags[{index}]")
        if binding.name in seen:
            raise HmiprojHistoryError(
                f"{where}.tags: duplicate tag binding {binding.name!r}"
            )
        seen.add(binding.name)
        bindings.append(binding)
    return bindings


def _resolve_tag_id(
    con: Any,
    name: str,
    tag_ids: dict[str, int] | None,
    where: str,
) -> int:
    if not table_exists(con, "Tags"):
        raise HmiprojHistoryError(
            f"{where} binds tag {name!r}, but the project has no 'Tags' table"
        )
    if tag_ids is not None and name in tag_ids:
        tag_id = tag_ids[name]
        if isinstance(tag_id, bool) or not isinstance(tag_id, int) or tag_id <= 0:
            raise HmiprojHistoryError(
                f"{where}: tag_ids[{name!r}] must be a positive integer"
            )
        row = con.execute('SELECT Name FROM "Tags" WHERE Id = ?', (tag_id,)).fetchone()
        if row is None:
            raise HmiprojHistoryError(
                f"{where} binds tag {name!r} to Id {tag_id}, but no Tags row exists"
            )
        if row[0] != name:
            raise HmiprojHistoryError(
                f"{where} binds tag {name!r} to Id {tag_id}, but that row is {row[0]!r}"
            )
        return int(tag_id)
    row = con.execute(
        'SELECT Id FROM "Tags" WHERE Name = ? AND Id > 0 ORDER BY Id LIMIT 1',
        (name,),
    ).fetchone()
    if row is None:
        raise HmiprojHistoryError(
            f"{where} references undeclared tag {name!r}"
        )
    return int(row[0])


def _resolve_binding_cycle(con: Any, cycle: str | int | None, where: str) -> int:
    try:
        cycle_id = resolve_cycle_id(con, cycle)
    except EngineeringDataError as exc:
        raise HmiprojHistoryError(f"{where}: {exc}") from exc
    if table_exists(con, "Cycles") and con.execute(
        'SELECT 1 FROM "Cycles" WHERE Id = ?', (cycle_id,)
    ).fetchone() is None:
        raise HmiprojHistoryError(
            f"{where}: logging cycle id {cycle_id} does not exist in 'Cycles'"
        )
    return cycle_id


def _prepare_data_logs(
    con: Any,
    logs: Iterable[DataLogSpec | dict[str, Any]],
    tag_ids: dict[str, int] | None,
) -> list[_PreparedDataLog]:
    prepared: list[_PreparedDataLog] = []
    seen_names: set[str] = set()
    tag_owner: dict[str, str] = {}
    for index, item in enumerate(logs):
        where = f"dataLogs[{index}]"
        spec = DataLogSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, DataLogSpec):
            raise HmiprojHistoryError(
                f"{where} must be DataLogSpec or dict (got {type(item).__name__})"
            )
        values = _common_log_values(spec, where)
        if values["Name"] in seen_names:
            raise HmiprojHistoryError(
                f"duplicate data log name {values['Name']!r}"
            )
        seen_names.add(values["Name"])
        bindings = _normalize_tag_bindings(spec.tags, where=where)
        resolved: list[tuple[int, str, int, int]] | None = None
        if bindings is not None:
            resolved = []
            for binding in bindings:
                if binding.name in tag_owner:
                    raise HmiprojHistoryError(
                        f"tag {binding.name!r} is bound to both "
                        f"{tag_owner[binding.name]!r} and {values['Name']!r}"
                    )
                tag_owner[binding.name] = values["Name"]
                tag_id = _resolve_tag_id(
                    con, binding.name, tag_ids,
                    f"{where}.tags[{binding.name!r}]",
                )
                cycle_id = _resolve_binding_cycle(
                    con, binding.cycle,
                    f"{where}.tags[{binding.name!r}].cycle",
                )
                resolved.append((tag_id, binding.name, cycle_id, binding.mode))
        prepared.append(_PreparedDataLog(values=values, bindings=resolved))
    return prepared


def _prepare_alarm_logs(
    con: Any,
    alarm_logs: Iterable[AlarmLogSpec | dict[str, Any]],
) -> list[_PreparedAlarmLog]:
    prepared: list[_PreparedAlarmLog] = []
    seen_names: set[str] = set()
    class_owner: dict[int, str] = {}
    for index, item in enumerate(alarm_logs):
        where = f"alarmLogs[{index}]"
        spec = (
            AlarmLogSpec.from_dict(item) if isinstance(item, dict) else item
        )
        if not isinstance(spec, AlarmLogSpec):
            raise HmiprojHistoryError(
                f"{where} must be AlarmLogSpec or dict (got {type(item).__name__})"
            )
        values = _common_log_values(spec, where)
        values["LogAlarmTextAndErrorLocation"] = _bool_flag(
            spec.log_alarm_text_and_error_location,
            f"{where}.log_alarm_text_and_error_location",
        )
        if values["Name"] in seen_names:
            raise HmiprojHistoryError(
                f"duplicate alarm log name {values['Name']!r}"
            )
        seen_names.add(values["Name"])
        class_ids: list[int] | None = None
        if spec.alarm_classes is not None:
            if isinstance(spec.alarm_classes, (str, bytes)) or not isinstance(
                spec.alarm_classes, AbcIterable
            ):
                raise HmiprojHistoryError(f"{where}.alarm_classes must be a list")
            if not table_exists(con, "AlarmClasses"):
                raise HmiprojHistoryError(
                    f"{where}.alarm_classes is set, but the project has no "
                    "'AlarmClasses' table"
                )
            if "LogId" not in set(table_columns(con, "AlarmClasses")):
                raise HmiprojHistoryError(
                    f"{where}.alarm_classes is set, but 'AlarmClasses.LogId' "
                    "does not exist in this project revision"
                )
            class_ids = []
            seen_classes: set[int] = set()
            for class_index, ref in enumerate(spec.alarm_classes):
                class_where = f"{where}.alarm_classes[{class_index}]"
                class_id = _resolve_alarm_class_id(con, ref, class_where)
                if class_id in seen_classes:
                    raise HmiprojHistoryError(
                        f"{where}.alarm_classes: duplicate class id {class_id}"
                    )
                seen_classes.add(class_id)
                if class_id in class_owner:
                    raise HmiprojHistoryError(
                        f"alarm class {class_id} is bound to both "
                        f"{class_owner[class_id]!r} and {values['Name']!r}"
                    )
                class_owner[class_id] = values["Name"]
                class_ids.append(class_id)
        prepared.append(_PreparedAlarmLog(values=values, class_ids=class_ids))
    return prepared


def _resolve_alarm_class_id(con: Any, ref: Any, where: str) -> int:
    if isinstance(ref, bool):
        raise HmiprojHistoryError(
            f"{where} must be an AlarmClasses name or positive id"
        )
    if isinstance(ref, int):
        if ref <= 0:
            raise HmiprojHistoryError(f"{where} alarm class id must be positive")
        if con.execute(
            'SELECT 1 FROM "AlarmClasses" WHERE Id = ?', (ref,)
        ).fetchone() is None:
            raise HmiprojHistoryError(f"{where} alarm class id {ref} does not exist")
        return ref
    if isinstance(ref, str) and ref.strip():
        row = con.execute(
            'SELECT Id FROM "AlarmClasses" WHERE lower(Name) = lower(?) '
            "AND Id > 0 ORDER BY Id LIMIT 1",
            (ref,),
        ).fetchone()
        if row is None:
            raise HmiprojHistoryError(f"{where} references unknown alarm class {ref!r}")
        return int(row[0])
    raise HmiprojHistoryError(
        f"{where} must be an AlarmClasses name or positive id"
    )


def _insert_row(con: Any, table: str, values: dict[str, Any], columns: set[str]) -> None:
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f"INSERT INTO {quote_identifier(table)} ({names}) VALUES ({placeholders})",
        tuple(usable.values()),
    )


def _update_row(
    con: Any,
    table: str,
    row_id: int,
    values: dict[str, Any],
    columns: set[str],
) -> None:
    usable = {
        key: value
        for key, value in values.items()
        if key in columns and key != "Id"
    }
    assignments = ", ".join(f"{quote_identifier(key)} = ?" for key in usable)
    con.execute(
        f"UPDATE {quote_identifier(table)} SET {assignments} WHERE Id = ?",
        tuple(usable.values()) + (int(row_id),),
    )


def _upsert_log_row(
    con: Any,
    table: str,
    values: dict[str, Any],
    columns: set[str],
) -> int:
    row = con.execute(
        f'SELECT Id FROM {quote_identifier(table)} '
        'WHERE Name = ? AND Id > 0 ORDER BY Id LIMIT 1',
        (values["Name"],),
    ).fetchone()
    if row is not None:
        row_id = int(row[0])
        _update_row(con, table, row_id, values, columns)
    else:
        row_id = next_positive_id(con, table)
        payload = dict(values)
        payload["Id"] = row_id
        payload["SortId"] = float(row_id)
        _insert_row(con, table, payload, columns)
    return row_id


def _bind_log_tags(
    con: Any,
    log_id: int,
    log_name: str,
    bindings: list[tuple[int, str, int, int]],
) -> None:
    tag_columns = set(table_columns(con, "Tags"))
    if "DataLogId" not in tag_columns:
        raise HmiprojHistoryError(
            f"data log {log_name!r} declares tags, but 'Tags.DataLogId' "
            "does not exist in this project revision"
        )
    con.execute(
        'UPDATE "Tags" SET DataLogId = -1 WHERE DataLogId = ? AND Id > 0',
        (log_id,),
    )
    payload = {
        "DataLogId": log_id,
        "LoggingCycleId": None,
        "LoggingAcquisitionMode": None,
    }
    for tag_id, tag_name, cycle_id, mode in bindings:
        values = dict(payload)
        values["LoggingCycleId"] = cycle_id
        values["LoggingAcquisitionMode"] = mode
        usable = {key: value for key, value in values.items() if key in tag_columns}
        assignments = ", ".join(f"{quote_identifier(key)} = ?" for key in usable)
        cursor = con.execute(
            f'UPDATE "Tags" SET {assignments} WHERE Id = ?',
            tuple(usable.values()) + (int(tag_id),),
        )
        if cursor.rowcount == 0:
            raise HmiprojHistoryError(
                f"data log {log_name!r}: tag {tag_name!r} (Id {tag_id}) "
                "disappeared before the logging binding was written"
            )


def _read_table(con: Any, table: str) -> list[dict[str, Any]]:
    if not table_exists(con, table):
        return []
    columns = table_columns(con, table)
    rows = con.execute(
        f"SELECT * FROM {quote_identifier(table)} ORDER BY Id"
    ).fetchall()
    return [dict(zip(columns, row)) for row in rows]


def read_data_logs(con: Any) -> list[dict[str, Any]]:
    """Return every ``DataLogs`` row as a column-keyed dict (system row included)."""

    return _read_table(con, "DataLogs")


def read_alarm_logs(con: Any) -> list[dict[str, Any]]:
    """Return every ``AlarmLogs`` row as a column-keyed dict (system row included)."""

    return _read_table(con, "AlarmLogs")


def write_data_logs(
    con: Any,
    logs: Iterable[DataLogSpec | dict[str, Any]],
    *,
    tag_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Insert or update every declared ``DataLogs`` row; return ``name -> Id``.

    Rows are matched by ``Name`` among positive ids, so re-running keeps ids
    stable.  The vendor ``Id = -1`` system row is never touched.  When a spec
    declares ``tags``, the variables are rebound in ``Tags`` (``DataLogId``,
    ``LoggingCycleId``, ``LoggingAcquisitionMode``) before the function
    returns.
    """

    if not table_exists(con, "DataLogs"):
        raise HmiprojHistoryError("the project has no 'DataLogs' table")
    prepared = _prepare_data_logs(con, logs, tag_ids)
    columns = set(table_columns(con, "DataLogs"))
    ids: dict[str, int] = {}
    for item in prepared:
        row_id = _upsert_log_row(con, "DataLogs", item.values, columns)
        ids[str(item.values["Name"])] = row_id
        if item.bindings is not None:
            _bind_log_tags(
                con, row_id, str(item.values["Name"]), item.bindings
            )
    return ids


def write_alarm_logs(
    con: Any,
    alarm_logs: Iterable[AlarmLogSpec | dict[str, Any]],
) -> dict[str, int]:
    """Insert or update every declared ``AlarmLogs`` row; return ``name -> Id``.

    When a spec declares ``alarm_classes``, their ``AlarmClasses.LogId`` is
    rebound to this log.  Classes previously pointing at the log but no longer
    listed are reset to ``-1``.  Declaring the same class for two logs in one
    call is rejected before any row is written.
    """

    if not table_exists(con, "AlarmLogs"):
        raise HmiprojHistoryError("the project has no 'AlarmLogs' table")
    prepared = _prepare_alarm_logs(con, alarm_logs)
    columns = set(table_columns(con, "AlarmLogs"))
    ids: dict[str, int] = {}
    for item in prepared:
        row_id = _upsert_log_row(con, "AlarmLogs", item.values, columns)
        ids[str(item.values["Name"])] = row_id
        if item.class_ids is not None:
            con.execute(
                'UPDATE "AlarmClasses" SET LogId = -1 WHERE LogId = ?',
                (row_id,),
            )
            for class_id in item.class_ids:
                cursor = con.execute(
                    'UPDATE "AlarmClasses" SET LogId = ? WHERE Id = ?',
                    (row_id, int(class_id)),
                )
                if cursor.rowcount == 0:
                    raise HmiprojHistoryError(
                        f"alarm log {item.values['Name']!r}: alarm class "
                        f"{class_id} disappeared before the binding was written"
                    )
    return ids


def _tag_binding_names(
    logs: Iterable[DataLogSpec | dict[str, Any]],
) -> set[str]:
    names: set[str] = set()
    for index, item in enumerate(logs):
        spec = DataLogSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, DataLogSpec):
            raise HmiprojHistoryError(
                f"dataLogs[{index}] must be DataLogSpec or dict "
                f"(got {type(item).__name__})"
            )
        bindings = _normalize_tag_bindings(spec.tags, where=f"dataLogs[{index}]")
        if bindings:
            names.update(binding.name for binding in bindings)
    return names


def _alarm_class_refs(
    alarm_logs: Iterable[AlarmLogSpec | dict[str, Any]],
) -> set[str]:
    refs: set[str] = set()
    for item in alarm_logs:
        spec = AlarmLogSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, AlarmLogSpec):
            continue
        for ref in spec.alarm_classes or []:
            refs.add(str(ref))
    return refs


def write_history_to_hmiproj(
    src: str | Path,
    out: str | Path,
    data_logs: Iterable[DataLogSpec | dict[str, Any]] | None = None,
    alarm_logs: Iterable[AlarmLogSpec | dict[str, Any]] | None = None,
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> HistoryWriteResult:
    """Write history definitions into an encrypted copy of ``src`` at ``out``.

    ``src`` is never modified; the working copy is decrypted, edited, re-encrypted
    and verified atomically by :meth:`NativeSqliteCodec.open_working_db`.
    """

    data_items = list(data_logs) if data_logs is not None else None
    alarm_items = list(alarm_logs) if alarm_logs is not None else None
    if not data_items and not alarm_items:
        raise HmiprojHistoryError(
            "write_history_to_hmiproj needs at least one data log or alarm log"
        )
    data_items = data_items or []
    alarm_items = alarm_items or []
    # Validate the declarations before opening the working copy so a malformed
    # spec never produces a re-encrypted output file.
    _tag_binding_names(data_items)
    _alarm_class_refs(alarm_items)
    out_path = Path(out)
    effective_codec = codec or NativeSqliteCodec()
    with effective_codec.open_working_db(
        Path(src), out=out_path, write=True, force=force
    ) as con:
        data_ids = write_data_logs(con, data_items) if data_items else {}
        alarm_ids = write_alarm_logs(con, alarm_items) if alarm_items else {}
    return HistoryWriteResult(
        out_project=out_path,
        data_log_ids=data_ids,
        alarm_log_ids=alarm_ids,
        tag_bindings=len(_tag_binding_names(data_items)),
        alarm_class_bindings=len(_alarm_class_refs(alarm_items)),
    )


__all__ = [
    "DEFAULT_FILL_LEVEL",
    "DEFAULT_LOGGING_ACQUISITION_MODE",
    "DEFAULT_LOGGING_METHOD",
    "DEFAULT_RECORDS",
    "DEFAULT_STORAGE_PATH",
    "LOGGING_ACQUISITION_MODES",
    "LOGGING_METHODS",
    "RESPONSE_AT_START",
    "STORAGE_PATHS",
    "AlarmLogSpec",
    "DataLogSpec",
    "HistoryWriteResult",
    "HmiprojHistoryError",
    "read_alarm_logs",
    "read_data_logs",
    "write_alarm_logs",
    "write_data_logs",
    "write_history_to_hmiproj",
]