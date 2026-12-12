"""Losslessly read engineering database tables back into the Canonical DSL.

The M1 writers in :mod:`itpeasy.backend.file.connections`, ``tags`` and
``alarms`` turn ``ConnectionSpec`` / ``TagSpec`` / ``AlarmSpec`` dictionaries
into vendor rows.  This module performs the inverse direction for an arbitrary
existing ``.hmiproj`` project:

* ``Connections.Data`` is decoded from its Qt4 ``QVariantMap`` blob; the
  first-class fields (IP / port / station / timeout) are lifted out and the
  driver tuning knobs land in ``params`` so re-writing the exported dictionary
  reproduces the exact same BLOB.
* ``Tags`` rows recover the canonical data type, connection name, address,
  String length, start value, acquisition cycle name, retain flag and the
  ``value#1`` constant lower/upper limits.
* ``DiscreteAlarms`` / ``AnalogAlarms`` recover their text from the ``i18n``
  table (or the ``<i18n>`` XML copy in the ``Text`` column) plus the trigger
  tag, number, class, mode and optional operator notes.
* Rows that this M1 baseline cannot represent (an undecodable ``Data`` blob, a
  tag with an unknown ``DataType`` code, ...) are reported in ``warnings`` and,
  for connections, in ``unsupported_connections`` instead of being dropped
  silently.  Connections whose driver is outside the 18 verified PLC families
  are exported with ``driver_mode="raw"`` (passthrough) rather than dropped, so
  symbolic drivers such as Inovance ``EIPTagsAccess`` survive the round-trip.

``ScriptList`` / ``DataLogs`` / ``Trends`` are read-only summaries: their row
counts are exposed in ``stats`` but they are not mapped to the DSL.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import re
import sqlite3
import struct
from pathlib import Path
from typing import Any, Iterable, Sequence
from xml.sax.saxutils import unescape

from itpeasy.dsl.models import (
    ETHERNET_CONNECTION_DRIVERS,
    SERIAL_CONNECTION_DRIVERS,
    normalize_connection_driver,
)
from itpeasy.dsl.plc_addresses import max_batch_count_for_driver

from .alarms import ALARM_CLASS_COLUMN_MAP, BUILTIN_ALARM_CLASS_IDS
from .codec import NativeSqliteCodec
from .connections import (
    DRIVER_PROFILES,
    EngineeringDataError,
    decode_connection_data,
    quote_identifier,
    table_columns,
    table_exists,
)
from .tags import TAG_DATA_TYPE_BY_CODE, tag_group_names

#: ``AlarmClasses.Id`` -> canonical DSL alarm class name.
ALARM_CLASS_NAME_BY_ID: dict[int, str] = {
    class_id: name for name, class_id in BUILTIN_ALARM_CLASS_IDS.items()
}
_BUILTIN_ALARM_CLASS_NAMES: frozenset[str] = frozenset(
    name.lower() for name in ALARM_CLASS_NAME_BY_ID.values()
)

#: Mirrors ``dsl/validator.py`` ``_CONNECTION_PARAM_RANGES``: exported params
#: must satisfy these bounds for the result to pass ``validate_project``.
CONNECTION_PARAM_RANGES: dict[str, tuple[int, int]] = {
    "readCount": (1, 120),
    "writeCount": (1, 120),
    "interval": (0, 512),
    "unitId": (1, 255),
    "responseDelay": (0, 1000),
    "resendCounts": (0, 10),
    "commDelay": (0, 1000),
}

#: Mirrors ``dsl/validator.py`` ``_SERIAL_PARAM_KEYS`` (serial drivers only).
SERIAL_PARAM_KEYS: frozenset[str] = frozenset(
    {"baudRate", "dataBits", "stopBits", "parity", "mode", "modes", "maxCapacity"}
)

#: First-class ``Connections.Data`` keys lifted into ``ConnectionSpec`` fields.
_FIRST_CLASS_KEYS: dict[str, tuple[str, ...]] = {
    "ip": ("IP_Address", "IP", "ip"),
    "port": ("Port", "port"),
    "station": ("stationNum", "station"),
    "timeout_ms": ("timeout", "timeout_ms"),
}

_IGNORED_DATA_KEYS: frozenset[str] = frozenset(
    {"Interface", "IP_Address", "IP", "ip", "Port", "port", "stationNum", "station",
     "timeout", "timeout_ms"}
)

#: ``Connections.Data`` properties whose value is a fixed vendor constant: the
#: M1 profiles always write them from ``DriverProperty.default`` and the DSL has
#: no knob for them (e.g. ``addrDisplayMode``), so they are not warnings.
_FIXED_PROFILE_PROPS: frozenset[str] = frozenset(
    prop.prop
    for profile in DRIVER_PROFILES.values()
    for prop in profile.properties
    if prop.key is None
)

_LANG_COLUMN_PATTERN = re.compile(r"^i18n_(\d+)$", re.I)
_I18N_TEXT_PATTERN = re.compile(
    r"<text\b[^>]*\blang\s*=\s*['\"](?P<lang>[^'\"]+)['\"][^>]*>"
    r"(?P<text>.*?)</text>",
    re.S,
)
_TEXT_LANGUAGE_PRIORITY: tuple[str, ...] = ("i18n_2", "i18n_1", "i18n_3")

_READ_ONLY_TABLES: tuple[tuple[str, str], ...] = (
    ("ScriptList", "script_list"),
    ("DataLogs", "data_logs"),
    ("Trends", "trends"),
)


@dataclass(slots=True)
class EngineeringExportResult:
    """Result of :func:`export_engineering_data_from_connection`."""

    connections: tuple[dict[str, Any], ...]
    tags: tuple[dict[str, Any], ...]
    alarms: tuple[dict[str, Any], ...]
    unsupported_connections: tuple[dict[str, Any], ...]
    warnings: tuple[str, ...]
    stats: dict[str, int]
    alarm_classes: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Small row helpers
# ---------------------------------------------------------------------------


def _column_names(cursor: sqlite3.Cursor) -> list[str]:
    return [str(description[0]) for description in cursor.description or ()]


def _row_get(row: dict[str, Any], key: str, default: Any = None) -> Any:
    if key in row:
        return row[key]
    lowered = key.lower()
    for name, value in row.items():
        if str(name).lower() == lowered:
            return value
    return default


def _fetch_rows(
    con: sqlite3.Connection, table: str, *, order_by: str = "Id"
) -> list[dict[str, Any]]:
    cursor = con.execute(
        f"SELECT * FROM {quote_identifier(table)} ORDER BY {quote_identifier(order_by)}"
    )
    names = _column_names(cursor)
    return [dict(zip(names, values)) for values in cursor.fetchall()]


def _row_id(row: dict[str, Any]) -> int | None:
    try:
        return int(_row_get(row, "Id"))
    except (TypeError, ValueError):
        return None


def _as_int(
    value: Any, warnings: list[str], label: str
) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        warnings.append(f"{label}: expected an integer (got {value!r})")
        return None


def _positive_row_count(con: sqlite3.Connection, table: str) -> int:
    if not table_exists(con, table):
        return 0
    columns = {str(name).lower() for name in table_columns(con, table)}
    if "id" in columns:
        row = con.execute(
            f"SELECT COUNT(*) FROM {quote_identifier(table)} WHERE Id > 0"
        ).fetchone()
    else:
        row = con.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()
    return int(row[0]) if row is not None else 0


def _id_name_map(con: sqlite3.Connection, table: str) -> dict[int, str]:
    if not table_exists(con, table):
        return {}
    try:
        rows = con.execute(
            f'SELECT Id, Name FROM {quote_identifier(table)} WHERE Id > 0 ORDER BY Id'
        ).fetchall()
    except sqlite3.Error:
        return {}
    return {
        int(row_id): str(name)
        for row_id, name in rows
        if name is not None and str(name) != ""
    }


def _first_present(decoded: dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        if key in decoded and decoded[key] is not None:
            return decoded[key]
    return None


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def _exportable_param_keys(driver: str) -> frozenset[str]:
    keys = set(CONNECTION_PARAM_RANGES)
    if driver in SERIAL_CONNECTION_DRIVERS:
        keys |= SERIAL_PARAM_KEYS
    return frozenset(keys)


def _profile_param_keys(driver: str) -> dict[str, str]:
    """Map a ``Connections.Data`` property name to its DSL ``params`` key.

    The wire names are not always the DSL names (``Unit_ID`` -> ``unitId``);
    first-class properties (``IP_Address``/``Port``/``stationNum``/``timeout``)
    and fixed vendor constants (``key is None``) are excluded.
    """

    mapping: dict[str, str] = {}
    profile = DRIVER_PROFILES.get(driver)
    if profile is None:
        return mapping
    first_class = {"ip", "port", "station", "timeout_ms"}
    for prop in profile.properties:
        if prop.key is None or prop.key in first_class:
            continue
        mapping[prop.prop] = prop.key
    return mapping


def _export_params(
    decoded: dict[str, Any], driver: str, label: str, warnings: list[str]
) -> dict[str, Any]:
    allowed = _exportable_param_keys(driver)
    mapping = _profile_param_keys(driver)
    params: dict[str, Any] = {}
    for key, value in decoded.items():
        if key in _IGNORED_DATA_KEYS or key in _FIXED_PROFILE_PROPS:
            continue
        if key not in mapping:
            warnings.append(
                f"{label}: Data property {key!r} is outside the M1 driver "
                "profile and was not exported"
            )
            continue
        param_key = mapping[key]
        if param_key not in allowed:
            warnings.append(
                f"{label}: Data property {key!r} has no DSL parameter and was "
                "not exported"
            )
            continue
        if value is None:
            continue
        if param_key in CONNECTION_PARAM_RANGES:
            resolved = _as_int(value, warnings, f"{label}: Data[{key!r}]")
            if resolved is None:
                continue
            low, high = CONNECTION_PARAM_RANGES[param_key]
            if param_key in ("readCount", "writeCount"):
                high = max(high, max_batch_count_for_driver(driver))
            if not low <= resolved <= high:
                warnings.append(
                    f"{label}: Data[{key!r}]={resolved} is outside the DSL "
                    f"range {low}..{high}; omitted"
                )
                continue
            params[param_key] = resolved
            continue
        params[param_key] = value
    return params


def export_connections(
    con: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Decode positive ``Connections`` rows into ``ConnectionSpec`` dictionaries.

    Returns ``(connections, unsupported_connections, warnings)``.  System rows
    (``Id <= 0``: ``<Undefined>`` and ``<Internal tag>``) are skipped.  A row
    whose driver is outside the verified M1 set is exported with
    ``driver_mode="raw"`` (keeping its original driver string and row
    metadata), so the Canonical DSL can round-trip passthrough drivers such as
    Inovance ``EIPTagsAccess``.  A row whose ``Data`` blob cannot be decoded is
    recorded in ``unsupported_connections`` with enough raw metadata for an
    operator to inspect it.
    """

    if not table_exists(con, "Connections"):
        raise EngineeringDataError("the project has no 'Connections' table")
    warnings: list[str] = []
    connections: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    for row in _fetch_rows(con, "Connections"):
        row_id = _row_id(row)
        if row_id is None or row_id <= 0:
            continue
        name = str(_row_get(row, "Name") or "").strip()
        raw_driver = str(_row_get(row, "Driver") or "").strip()
        label = f"connection {name or '<unnamed>'!r} (Id={row_id})"
        if not name:
            warnings.append(f"{label}: missing Name; skipped")
            continue
        driver = normalize_connection_driver(raw_driver)
        is_raw_driver = driver is None or driver not in DRIVER_PROFILES

        blob = _row_get(row, "Data")
        decoded: dict[str, Any] = {}
        if blob is None:
            warnings.append(f"{label}: missing Data blob; exported with defaults")
        else:
            try:
                decoded = decode_connection_data(bytes(blob))
            except (TypeError, ValueError, sqlite3.Error, struct.error) as exc:
                unsupported.append(
                    {
                        "id": row_id,
                        "name": name,
                        "driver": raw_driver,
                        "interface": _row_get(row, "Interface"),
                        "reason": f"Data blob could not be decoded: {exc}",
                    }
                )
                warnings.append(
                    f"{label}: Data blob could not be decoded ({exc}); recorded "
                    "in unsupported_connections"
                )
                continue

        interface_value = _row_get(row, "Interface")
        if interface_value is None or str(interface_value).strip() == "":
            interface_value = _first_present(decoded, ("Interface",))
        interface = (
            None if interface_value is None else str(interface_value).strip() or None
        )

        port = _as_int(
            _first_present(decoded, _FIRST_CLASS_KEYS["port"]),
            warnings,
            f"{label}: Port",
        )
        station = _as_int(
            _first_present(decoded, _FIRST_CLASS_KEYS["station"]),
            warnings,
            f"{label}: station",
        )
        timeout_ms = _as_int(
            _first_present(decoded, _FIRST_CLASS_KEYS["timeout_ms"]),
            warnings,
            f"{label}: timeout",
        )
        ip_value = _first_present(decoded, _FIRST_CLASS_KEYS["ip"])
        ip = None if ip_value is None else str(ip_value).strip() or None

        raw_enabled = _row_get(row, "Enabled")
        if raw_enabled is None:
            raw_enabled = _row_get(row, "Online")
        enabled = True if raw_enabled is None else bool(
            _as_int(raw_enabled, warnings, f"{label}: Enabled") or 0
        )

        comment = str(_row_get(row, "Comment") or "")

        if is_raw_driver:
            # Driver outside the 18 verified families (e.g. Inovance
            # ``EIPTagsAccess`` symbolic addressing).  Keep the raw vendor
            # string and the connection row metadata so the DSL round-trips;
            # the Data blob is not mapped to vendor tuning ``params`` because
            # no verified profile exists for it.
            connections.append(
                {
                    "id": row_id,
                    "name": name,
                    "driver": raw_driver,
                    "driver_mode": "raw",
                    "interface": interface,
                    "ip": ip,
                    "port": port,
                    "station": station,
                    "timeout_ms": timeout_ms,
                    "comment": comment,
                    "enabled": enabled,
                    "params": {},
                }
            )
            warnings.append(
                f"{label}: unsupported driver {raw_driver!r}; exported in raw "
                "passthrough mode (driver_mode='raw')"
            )
            continue

        if (
            interface is not None
            and driver in ETHERNET_CONNECTION_DRIVERS
            and interface.lower() == "ethernet"
        ):
            # ``Ethernet`` is the canonical default; omitting it keeps the DSL
            # minimal without changing how the row is written back.
            interface = None

        params = _export_params(decoded, driver, label, warnings)

        connections.append(
            {
                "name": name,
                "driver": driver,
                "interface": interface,
                "ip": ip,
                "port": port,
                "station": station,
                "timeout_ms": timeout_ms,
                "comment": comment,
                "enabled": enabled,
                "params": params,
            }
        )
    return connections, unsupported, warnings


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


def _cycle_names(con: sqlite3.Connection) -> dict[int, str]:
    if not table_exists(con, "Cycles"):
        return {}
    try:
        rows = con.execute('SELECT Id, Name FROM "Cycles" ORDER BY Id').fetchall()
    except sqlite3.Error:
        return {}
    return {
        int(row_id): str(name)
        for row_id, name in rows
        if name is not None and str(name) != ""
    }


def _parse_limit(raw: Any) -> tuple[float | None, bool]:
    """Parse a ``value#1`` / ``<No limit>#0`` constant limit.

    Returns ``(value, is_constant)``.  ``#0`` (and ``<No limit>``) is the
    vendor "no limit" constant; ``#2`` is a tag reference that the M1
    ``TagSpec``/``AlarmSpec`` numeric limits cannot represent.
    """

    if raw is None:
        return None, True
    text = str(raw).strip()
    if text == "" or text.lower().startswith("<no limit>"):
        return None, True
    head = text
    if "#" in text:
        head, _separator, mode = text.rpartition("#")
        mode = mode.strip()
        if mode == "0":
            return None, True
        if mode != "1":
            return None, False
    try:
        value = float(head)
    except ValueError:
        return None, False
    if not math.isfinite(value):
        return None, False
    return value, True


def _parse_start_value(raw: Any, data_type: str) -> Any:
    if raw is None:
        return None
    text = str(raw)
    if text == "":
        return None
    if data_type == "Bit":
        lowered = text.strip().lower()
        if lowered in {"1", "true"}:
            return True
        if lowered in {"0", "false"}:
            return False
        return text
    if data_type == "String":
        return text
    stripped = text.strip()
    try:
        return int(stripped)
    except ValueError:
        try:
            number = float(stripped)
        except ValueError:
            return text
        return number if math.isfinite(number) else text


def export_tags(
    con: sqlite3.Connection,
    *,
    connection_id_to_name: dict[int, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Decode positive ``Tags`` rows into ``TagSpec`` dictionaries."""

    if not table_exists(con, "Tags"):
        raise EngineeringDataError("the project has no 'Tags' table")
    warnings: list[str] = []
    if connection_id_to_name is None:
        connection_id_to_name = _id_name_map(con, "Connections")
    cycles = _cycle_names(con)
    groups = tag_group_names(con)
    tags: list[dict[str, Any]] = []

    for row in _fetch_rows(con, "Tags"):
        row_id = _row_id(row)
        if row_id is None or row_id <= 0:
            continue
        name = str(_row_get(row, "Name") or "").strip()
        label = f"tag {name or '<unnamed>'!r} (Id={row_id})"
        if not name:
            warnings.append(f"{label}: missing Name; skipped")
            continue
        data_type_code = _as_int(
            _row_get(row, "DataType"), warnings, f"{label}: DataType"
        )
        data_type = (
            None if data_type_code is None else TAG_DATA_TYPE_BY_CODE.get(data_type_code)
        )
        if data_type is None:
            warnings.append(
                f"{label}: unsupported DataType code {data_type_code!r}; skipped"
            )
            continue

        connection_id = _as_int(
            _row_get(row, "ConnectionId"), warnings, f"{label}: ConnectionId"
        ) or 0
        connection: str | None = None
        if connection_id > 0:
            connection = connection_id_to_name.get(connection_id)
            if connection is None:
                warnings.append(
                    f"{label}: ConnectionId {connection_id} has no declared "
                    "connection; skipped"
                )
                continue

        group_id = _as_int(_row_get(row, "GroupId"), warnings, f"{label}: GroupId")
        if group_id is not None and group_id <= 0:
            group_id = None
        if group_id is not None and groups and group_id not in groups:
            warnings.append(
                f"{label}: GroupId {group_id} is missing from 'TagList'; "
                "group_name is null"
            )

        address_value = _row_get(row, "Address")
        address: str | None
        if address_value is None:
            address = None
        else:
            address_text = str(address_value)
            address = (
                None
                if address_text.strip() == ""
                or address_text.strip().lower() == "<no address>"
                else address_text
            )

        length: int | None = None
        if data_type == "String":
            raw_length = _as_int(
                _row_get(row, "Length"), warnings, f"{label}: Length"
            )
            if raw_length is None or raw_length <= 0:
                if raw_length is not None:
                    warnings.append(
                        f"{label}: Length {raw_length} is invalid; defaulted to 10"
                    )
                length = 10
            else:
                length = raw_length

        start_value = _parse_start_value(_row_get(row, "StartValue"), data_type)

        cycle: str | int | None = None
        cycle_id = _as_int(
            _row_get(row, "AcquisitionCycleId"),
            warnings,
            f"{label}: AcquisitionCycleId",
        )
        if cycle_id is not None and cycle_id > 0:
            cycle = cycles.get(cycle_id, cycle_id)
            if cycle_id not in cycles and cycles:
                warnings.append(
                    f"{label}: acquisition cycle Id {cycle_id} is missing from "
                    "'Cycles'; exported as the raw id"
                )

        retain_value = _as_int(_row_get(row, "Retain"), warnings, f"{label}: Retain")
        retain = bool(retain_value) if retain_value is not None else False

        lower, lower_constant = _parse_limit(_row_get(row, "LowerLimit"))
        if not lower_constant:
            warnings.append(
                f"{label}: LowerLimit is not a constant value#1 expression; "
                "min_value was dropped"
            )
        upper, upper_constant = _parse_limit(_row_get(row, "UpperLimit"))
        if not upper_constant:
            warnings.append(
                f"{label}: UpperLimit is not a constant value#1 expression; "
                "max_value was dropped"
            )

        tags.append(
            {
                "name": name,
                "data_type": data_type,
                "connection": connection,
                "address": address,
                "length": length,
                "start_value": start_value,
                "cycle": cycle,
                "retain": retain,
                "min_value": lower,
                "max_value": upper,
                "comment": str(_row_get(row, "Comment") or ""),
                "group_id": group_id,
                "group_name": groups.get(group_id) if group_id is not None else None,
                "group": group_id,
            }
        )
    return tags, warnings


# ---------------------------------------------------------------------------
# Alarms
# ---------------------------------------------------------------------------


def _alarm_class_names(con: sqlite3.Connection) -> dict[int, str]:
    names = dict(ALARM_CLASS_NAME_BY_ID)
    if not table_exists(con, "AlarmClasses"):
        return names
    try:
        rows = con.execute(
            'SELECT Id, Name FROM "AlarmClasses" ORDER BY Id'
        ).fetchall()
    except sqlite3.Error:
        return names
    for class_id, name in rows:
        if name is not None and str(name) != "":
            names[int(class_id)] = str(name)
    return names


def _i18n_translation_map(
    con: sqlite3.Connection,
) -> dict[tuple[str, str, str], dict[str, str]]:
    if not table_exists(con, "i18n"):
        return {}
    columns: list[str] = []
    for column in table_columns(con, "i18n"):
        match = _LANG_COLUMN_PATTERN.fullmatch(column)
        if match is None:
            continue
        index = int(match.group(1))
        if 1 <= index <= 32:
            columns.append(f"i18n_{index}")
    if not columns:
        return {}
    columns.sort(key=lambda column: int(column.split("_")[1]))
    quoted = ", ".join(quote_identifier(column) for column in columns)
    try:
        rows = con.execute(
            f'SELECT ClassName, RefId, propName, {quoted} FROM "i18n"'
        ).fetchall()
    except sqlite3.Error:
        return {}
    result: dict[tuple[str, str, str], dict[str, str]] = {}
    for values in rows:
        class_name, ref_id, prop_name = values[:3]
        translations: dict[str, str] = {}
        for column, value in zip(columns, values[3:]):
            if value is not None and str(value).strip() != "":
                translations[column] = str(value)
        if translations:
            result[(str(class_name or ""), str(ref_id or ""), str(prop_name or ""))] = (
                translations
            )
    return result


def _lang_sort_key(column: str) -> int:
    parts = column.split("_")
    if len(parts) == 2 and parts[0].lower() == "i18n" and parts[1].isdigit():
        return int(parts[1])
    return 999


def _text_from_column(raw: Any) -> str:
    """Extract the preferred language text from a plain/``<i18n>`` XML value."""

    if raw is None:
        return ""
    text = str(raw)
    matches = _I18N_TEXT_PATTERN.findall(text)
    if not matches:
        return text
    found = {str(lang): unescape(body) for lang, body in matches}
    for column in _TEXT_LANGUAGE_PRIORITY:
        if found.get(column):
            return found[column]
    for column in sorted(found, key=_lang_sort_key):
        if found[column]:
            return found[column]
    return ""


def _resolve_alarm_text(
    translations: dict[tuple[str, str, str], dict[str, str]],
    class_name: str,
    row_id: int,
    prop_name: str,
    raw_value: Any,
) -> str:
    found = translations.get((class_name, str(row_id), prop_name)) or {}
    for column in _TEXT_LANGUAGE_PRIORITY:
        if found.get(column):
            return found[column]
    for column in sorted(found, key=_lang_sort_key):
        if found[column]:
            return found[column]
    return _text_from_column(raw_value)


def _alarm_class_name(
    class_id: int | None,
    class_names: dict[int, str],
    label: str,
    warnings: list[str],
) -> str:
    if class_id is not None and class_id in class_names:
        name = class_names[class_id]
        if name.lower() not in _BUILTIN_ALARM_CLASS_NAMES:
            warnings.append(
                f"{label}: alarm class {name!r} (Id={class_id}) is not one of "
                "Errors/Warnings/System; exported as 'Errors' to stay valid"
            )
            return "Errors"
        return name
    warnings.append(
        f"{label}: unknown alarm class Id {class_id!r}; exported as 'Errors'"
    )
    return "Errors"


_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _parse_alarm_limit(raw: Any) -> tuple[float | None, int | None, bool]:
    """Parse ``AnalogAlarms.LimitValue`` -> ``(const_limit, limit_tag_id, ok)``.

    Supports ``<number>#1`` (constant threshold) and ``<tag_id>#2`` (variable
    threshold).  ``<No limit>#0`` or unparseable values return ``(None, None, False)``.
    """

    if raw is None:
        return None, None, False
    text = str(raw).strip()
    if not text:
        return None, None, False
    if "#" in text:
        head, _sep, mode = text.rpartition("#")
        mode = mode.strip()
        if mode == "2":
            try:
                tag_id = int(head.strip())
            except ValueError:
                return None, None, False
            return (None, tag_id, True) if tag_id > 0 else (None, None, False)
        if mode != "1":
            return None, None, False
    else:
        head = text
    try:
        value = float(head)
    except ValueError:
        return None, None, False
    if not math.isfinite(value):
        return None, None, False
    return value, None, True


def export_alarm_classes(
    con: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Decode built-in ``AlarmClasses`` rows into ``AlarmClassSpec`` dicts."""

    if not table_exists(con, "AlarmClasses"):
        return [], []
    warnings: list[str] = []
    translations = _i18n_translation_map(con)
    canonical_by_lower = {
        "errors": "Errors",
        "warnings": "Warnings",
        "system": "System",
    }
    classes: list[dict[str, Any]] = []
    for row in _fetch_rows(con, "AlarmClasses"):
        row_id = _row_id(row)
        if row_id is None or row_id <= 0:
            continue
        raw_name = str(_row_get(row, "Name") or "").strip()
        canonical = canonical_by_lower.get(raw_name.lower())
        if canonical is None:
            continue
        disp = _resolve_alarm_text(
            translations,
            "AlarmClasses",
            row_id,
            "DisplayName",
            _row_get(row, "DisplayName"),
        ).strip()
        ack_raw = _as_int(
            _row_get(row, "Acknowledgment"),
            warnings,
            f"alarm class {canonical}: Acknowledgment",
        )
        ack = bool(ack_raw) if ack_raw is not None else None
        entry: dict[str, Any] = {
            "name": canonical,
            "display_name": disp if disp and len(disp) <= 32 else None,
            "acknowledgment": ack,
        }
        for field_name, col_name in ALARM_CLASS_COLUMN_MAP.items():
            raw_val = _row_get(row, col_name)
            if ack is False and field_name in ("ca_color", "cda_color", "a_text"):
                entry[field_name] = None
                continue
            if field_name.endswith("_color"):
                s = str(raw_val or "").strip()
                entry[field_name] = s.lower() if _HEX_COLOR_RE.match(s) else None
            else:
                s = str(raw_val or "").strip()
                entry[field_name] = s if s and len(s) <= 16 else None
        classes.append(entry)
    return classes, warnings


def export_alarms(
    con: sqlite3.Connection,
    *,
    tag_id_to_name: dict[int, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Decode discrete and analog alarm rows into ``AlarmSpec`` dictionaries.

    Discrete rows are emitted first (ordered by ``Id``), then analog rows.
    ``tag_id_to_name`` should contain the exported tags only; an alarm that
    references a tag the DSL export could not represent is skipped with a
    warning rather than producing an invalid tag reference.
    """

    if not table_exists(con, "DiscreteAlarms") and not table_exists(con, "AnalogAlarms"):
        raise EngineeringDataError(
            "the project has neither 'DiscreteAlarms' nor 'AnalogAlarms'"
        )
    warnings: list[str] = []
    tag_names = (
        tag_id_to_name
        if tag_id_to_name is not None
        else _id_name_map(con, "Tags")
    )
    class_names = _alarm_class_names(con)
    translations = _i18n_translation_map(con)
    alarms: list[dict[str, Any]] = []

    discrete_rows = (
        _fetch_rows(con, "DiscreteAlarms") if table_exists(con, "DiscreteAlarms") else []
    )
    for row in discrete_rows:
        row_id = _row_id(row)
        if row_id is None or row_id <= 0:
            continue
        label = f"discrete alarm Id={row_id}"
        text = _resolve_alarm_text(
            translations, "DiscreteAlarms", row_id, "Text", _row_get(row, "Text")
        )
        if text.strip() == "":
            warnings.append(f"{label}: missing Text; skipped")
            continue
        tag_id = _as_int(
            _row_get(row, "TriggerTag"), warnings, f"{label}: TriggerTag"
        )
        tag = None if tag_id is None else tag_names.get(tag_id)
        if tag is None:
            warnings.append(
                f"{label}: TriggerTag {tag_id!r} is not an exported tag; skipped"
            )
            continue
        number = _as_int(_row_get(row, "Number"), warnings, f"{label}: Number")
        if number is not None and number <= 0:
            number = None
        class_id = _as_int(_row_get(row, "Class"), warnings, f"{label}: Class")
        trigger_bit = _as_int(
            _row_get(row, "TriggerBit"), warnings, f"{label}: TriggerBit"
        )
        if trigger_bit is None:
            trigger_bit = 0
        if not 0 <= trigger_bit <= 15:
            warnings.append(
                f"{label}: TriggerBit {trigger_bit} is outside 0..15; exported as 0"
            )
            trigger_bit = 0
        trigger_mode = _as_int(
            _row_get(row, "TriggerMode"), warnings, f"{label}: TriggerMode"
        )
        if trigger_mode is None:
            trigger_mode = 0
        info_text = _resolve_alarm_text(
            translations, "DiscreteAlarms", row_id, "Infotext", _row_get(row, "Infotext")
        )
        acknowledgment_id = _as_int(
            _row_get(row, "Acknowledgment"),
            warnings,
            f"{label}: Acknowledgment",
        )
        hmi_ack_tag: str | None = None
        hmi_ack_bit: int | None = None
        raw_hmi_tag = _as_int(_row_get(row, "HMIAckTag"), warnings, f"{label}: HMIAckTag")
        raw_hmi_bit = _as_int(_row_get(row, "HMIAckBit"), warnings, f"{label}: HMIAckBit")
        if raw_hmi_tag is not None and raw_hmi_tag > 0:
            resolved = tag_names.get(raw_hmi_tag)
            if resolved is not None and raw_hmi_bit is not None and 0 <= raw_hmi_bit <= 15:
                hmi_ack_tag = resolved
                hmi_ack_bit = raw_hmi_bit
            else:
                warnings.append(
                    f"{label}: HMIAckTag={raw_hmi_tag}/HMIAckBit={raw_hmi_bit} could not be resolved; omitted"
                )
        plc_ack_tag: str | None = None
        plc_ack_bit: int | None = None
        raw_plc_tag = _as_int(_row_get(row, "PLCAckTag"), warnings, f"{label}: PLCAckTag")
        raw_plc_bit = _as_int(_row_get(row, "PLCAckBit"), warnings, f"{label}: PLCAckBit")
        if raw_plc_tag is not None and raw_plc_tag > 0:
            resolved = tag_names.get(raw_plc_tag)
            if resolved is not None and raw_plc_bit is not None and 0 <= raw_plc_bit <= 15:
                plc_ack_tag = resolved
                plc_ack_bit = raw_plc_bit
            else:
                warnings.append(
                    f"{label}: PLCAckTag={raw_plc_tag}/PLCAckBit={raw_plc_bit} could not be resolved; omitted"
                )
        alarms.append(
            {
                "kind": "discrete",
                "text": text,
                "tag": tag,
                "number": number,
                "alarm_class": _alarm_class_name(
                    class_id, class_names, label, warnings
                ),
                "trigger_bit": trigger_bit,
                "trigger_mode": trigger_mode,
                "limit": None,
                "limit_tag": None,
                "limit_mode": "high",
                "delay": 0,
                "info_text": info_text,
                "acknowledgment": bool(acknowledgment_id)
                if acknowledgment_id is not None
                else False,
                "hmi_ack_tag": hmi_ack_tag,
                "hmi_ack_bit": hmi_ack_bit,
                "plc_ack_tag": plc_ack_tag,
                "plc_ack_bit": plc_ack_bit,
            }
        )

    analog_rows = (
        _fetch_rows(con, "AnalogAlarms") if table_exists(con, "AnalogAlarms") else []
    )
    for row in analog_rows:
        row_id = _row_id(row)
        if row_id is None or row_id <= 0:
            continue
        label = f"analog alarm Id={row_id}"
        text = _resolve_alarm_text(
            translations, "AnalogAlarms", row_id, "Text", _row_get(row, "Text")
        )
        if text.strip() == "":
            warnings.append(f"{label}: missing Text; skipped")
            continue
        tag_id = _as_int(
            _row_get(row, "TriggerTag"), warnings, f"{label}: TriggerTag"
        )
        tag = None if tag_id is None else tag_names.get(tag_id)
        if tag is None:
            warnings.append(
                f"{label}: TriggerTag {tag_id!r} is not an exported tag; skipped"
            )
            continue
        limit, limit_tag_id, limit_ok = _parse_alarm_limit(_row_get(row, "LimitValue"))
        limit_tag: str | None = None
        if not limit_ok:
            warnings.append(
                f"{label}: LimitValue {_row_get(row, 'LimitValue')!r} does not "
                "carry a constant value#1 or variable tagId#2 threshold; skipped"
            )
            continue
        if limit_tag_id is not None:
            limit_tag = tag_names.get(limit_tag_id)
            if limit_tag is None:
                warnings.append(
                    f"{label}: LimitValue tag Id={limit_tag_id} is not an exported tag; skipped"
                )
                continue
        trigger_mode = _as_int(
            _row_get(row, "TriggerMode"), warnings, f"{label}: TriggerMode"
        )
        if trigger_mode == 0:
            limit_mode = "low"
        elif trigger_mode == 1:
            limit_mode = "high"
        else:
            warnings.append(
                f"{label}: TriggerMode {trigger_mode!r} is not 0/1; exported "
                "as 'high'"
            )
            limit_mode = "high"
        number = _as_int(_row_get(row, "Number"), warnings, f"{label}: Number")
        if number is not None and number <= 0:
            number = None
        class_id = _as_int(_row_get(row, "Class"), warnings, f"{label}: Class")
        delay = _as_int(_row_get(row, "Delay"), warnings, f"{label}: Delay")
        if delay is None or delay < 0:
            if delay is not None:
                warnings.append(
                    f"{label}: Delay {delay} is negative; exported as 0"
                )
            delay = 0
        info_text = _resolve_alarm_text(
            translations, "AnalogAlarms", row_id, "Infotext", _row_get(row, "Infotext")
        )
        acknowledgment_id = _as_int(
            _row_get(row, "Acknowledgment"),
            warnings,
            f"{label}: Acknowledgment",
        )
        alarms.append(
            {
                "kind": "analog",
                "text": text,
                "tag": tag,
                "number": number,
                "alarm_class": _alarm_class_name(
                    class_id, class_names, label, warnings
                ),
                "trigger_bit": 0,
                "trigger_mode": trigger_mode if trigger_mode is not None else 1,
                "limit": limit,
                "limit_tag": limit_tag,
                "limit_mode": limit_mode,
                "delay": delay,
                "info_text": info_text,
                "acknowledgment": bool(acknowledgment_id)
                if acknowledgment_id is not None
                else False,
                "hmi_ack_tag": None,
                "hmi_ack_bit": None,
                "plc_ack_tag": None,
                "plc_ack_bit": None,
            }
        )

    return alarms, warnings


# ---------------------------------------------------------------------------
# Aggregate / file-level wrappers
# ---------------------------------------------------------------------------


def _exported_tag_id_map(con: sqlite3.Connection, tags: Sequence[dict[str, Any]]) -> dict[int, str]:
    exported_names = {str(tag["name"]) for tag in tags}
    return {
        row_id: name
        for row_id, name in _id_name_map(con, "Tags").items()
        if name in exported_names
    }


def export_engineering_data_from_connection(
    con: sqlite3.Connection,
) -> EngineeringExportResult:
    """Export connections, tags, alarms and read-only summaries from ``con``."""

    warnings: list[str] = []

    connections: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = []
    try:
        connections, unsupported, connection_warnings = export_connections(con)
        warnings.extend(connection_warnings)
    except EngineeringDataError as exc:
        warnings.append(str(exc))

    connection_names = _id_name_map(con, "Connections")

    tags: list[dict[str, Any]] = []
    try:
        tags, tag_warnings = export_tags(
            con, connection_id_to_name=connection_names
        )
        warnings.extend(tag_warnings)
    except EngineeringDataError as exc:
        warnings.append(str(exc))

    tag_names = _exported_tag_id_map(con, tags)

    alarm_classes: list[dict[str, Any]] = []
    try:
        alarm_classes, class_warnings = export_alarm_classes(con)
        warnings.extend(class_warnings)
    except EngineeringDataError as exc:
        warnings.append(str(exc))

    alarms: list[dict[str, Any]] = []
    try:
        alarms, alarm_warnings = export_alarms(con, tag_id_to_name=tag_names)
        warnings.extend(alarm_warnings)
    except EngineeringDataError as exc:
        warnings.append(str(exc))

    stats: dict[str, int] = {
        "connections_total": _positive_row_count(con, "Connections"),
        "connections": len(connections),
        "unsupported_connections": len(unsupported),
        "tags_total": _positive_row_count(con, "Tags"),
        "tags": len(tags),
        "alarm_classes": len(alarm_classes),
        "alarms": len(alarms),
        "discrete_alarms": sum(
            1 for alarm in alarms if alarm["kind"] == "discrete"
        ),
        "analog_alarms": sum(1 for alarm in alarms if alarm["kind"] == "analog"),
    }
    for table, stat_key in _READ_ONLY_TABLES:
        stats[stat_key] = _positive_row_count(con, table)

    return EngineeringExportResult(
        connections=tuple(connections),
        tags=tuple(tags),
        alarms=tuple(alarms),
        unsupported_connections=tuple(unsupported),
        warnings=tuple(warnings),
        stats=stats,
        alarm_classes=tuple(alarm_classes),
    )


def export_engineering_data(
    project_path: Path,
    *,
    codec: NativeSqliteCodec | None = None,
) -> EngineeringExportResult:
    """Read engineering data from an encrypted ``.hmiproj`` (source untouched)."""

    active_codec = codec if codec is not None else NativeSqliteCodec()
    with active_codec.open_working_db(Path(project_path), write=False) as con:
        return export_engineering_data_from_connection(con)


__all__ = [
    "ALARM_CLASS_NAME_BY_ID",
    "CONNECTION_PARAM_RANGES",
    "SERIAL_PARAM_KEYS",
    "TAG_DATA_TYPE_BY_CODE",
    "EngineeringExportResult",
    "export_alarm_classes",
    "export_alarms",
    "export_connections",
    "export_engineering_data",
    "export_engineering_data_from_connection",
    "export_tags",
]