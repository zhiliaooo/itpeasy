"""Write PLC communication rows into the ``Connections`` table (M1).

The module is database-agnostic on purpose: every public writer takes a plain
``sqlite3.Connection`` (the M0 plaintext working copy, or a stdlib in-memory
database in tests).  The Qt payload is encoded with the pure
:mod:`itpeasy.qt.datastream` codec, so no vendor DLL is required for the
encoding/hardening tests.

Verified layout (V1R7C03SPC2, ``examples/`` projects + reference evidence):

* ``Connections.Data`` is a ``QVariantMap`` stream: ``u32 count`` followed by
  ``(QString key, QVariant)`` pairs in the exact vendor property order.  The
  integers are ``QVariant int`` (qtype 2) and the strings are
  ``QVariant QString`` (qtype 10); re-encoding the known vendor constant blobs
  is byte-for-byte identical.
* System rows ``Id = -1 ('<Undefined>')`` and ``Id = 0 ('<Internal tag>')``
  are never touched.
* New rows start at ``MAX(Id)+1 WHERE Id > 0`` (at least 1) and keep the
  vendor column defaults (``Other = 10``, ``Online/Enabled`` from ``enabled``).

Driver coverage is the M1 80/20 set: Inovance H5U / Easy / AM600 Ethernet,
Modbus TCP, Modbus RTU (serial), and Siemens S7-1200/S7-1500 Ethernet (the
S7-1500 alias resolves to the verified S7-1200 Ethernet driver shape).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from itpeasy.dsl.models import (
    ETHERNET_CONNECTION_DRIVERS,
    SERIAL_CONNECTION_DRIVERS,
    ConnectionSpec,
    normalize_connection_driver,
)
from itpeasy.qt.datastream import QVariantValue, read_qvariant_map, write_qvariant_map

#: QVariant metatype ids used inside ``Connections.Data``.
QVARIANT_INT = 2
QVARIANT_STRING = 10
#: Qt metatype id of ``QStringList`` (the ``modes`` entry of a serial port).
QVARIANT_STRING_LIST = 11

_SERIAL_INTERFACES: tuple[str, ...] = ("COM1", "COM2", "COM3")
_CANONICAL_ETHERNET_INTERFACE = "Ethernet"


class EngineeringDataError(ValueError):
    """Raised when engineering data cannot be encoded or written safely."""


@dataclass(frozen=True, slots=True)
class DriverProperty:
    """One ``Connections.Data`` map entry, in vendor byte order."""

    prop: str
    key: str | None
    qtype: int
    default: Any = None


@dataclass(frozen=True, slots=True)
class DriverProfile:
    """Saved connection shape for one verified vendor driver."""

    driver: str
    interface: str
    old_driver: str | None
    properties: tuple[DriverProperty, ...]


def _int(prop: str, key: str | None, default: int) -> DriverProperty:
    return DriverProperty(prop=prop, key=key, qtype=QVARIANT_INT, default=default)


def _str(prop: str, key: str | None, default: str | None = None) -> DriverProperty:
    return DriverProperty(prop=prop, key=key, qtype=QVARIANT_STRING, default=default)


def _plc_profile(
    driver: str,
    *,
    read_count: int,
    timeout_ms: int,
    port: int,
    old_driver: str,
    write_count: int | None = None,
    station: int = 1,
) -> DriverProfile:
    """Ethernet PLC profile (``plc_profiles`` 11-property vendor field order)."""

    return DriverProfile(
        driver=driver,
        interface=_CANONICAL_ETHERNET_INTERFACE,
        old_driver=old_driver,
        properties=(
            _int("writeCount", "writeCount", read_count if write_count is None else write_count),
            _int("timeout", "timeout_ms", timeout_ms),
            _int("stationNum", "station", station),
            _int("responseDelay", "responseDelay", 0),
            _int("resendCounts", "resendCounts", 3),
            _int("readCount", "readCount", read_count),
            _int("interval", "interval", 5),
            _int("commDelay", "commDelay", 0),
            _int("addrDisplayMode", None, 10),
            _int("Port", "port", port),
            _str("IP_Address", "ip"),
        ),
    )


def _modbus_tcp_profile(
    driver: str, *, interval: int, old_driver: str | None = None
) -> DriverProfile:
    return DriverProfile(
        driver=driver,
        interface=_CANONICAL_ETHERNET_INTERFACE,
        old_driver=old_driver,
        properties=(
            _int("writeCount", "writeCount", 120),
            _int("stationNum", "station", 1),
            _int("readCount", "readCount", 120),
            _int("interval", "interval", interval),
            _int("Unit_ID", "unitId", 1),
            _int("Port", "port", 502),
            _str("Interface", None, _CANONICAL_ETHERNET_INTERFACE),
            _str("IP_Address", "ip"),
        ),
    )


def _modbus_serial_profile(driver: str, *, batch_count: int = 120) -> DriverProfile:
    return DriverProfile(
        driver=driver,
        interface="COM1",
        old_driver=None,
        properties=(
            _int("writeCount", "writeCount", batch_count),
            _int("timeout", "timeout_ms", 200),
            _int("stationNum", "station", 1),
            _int("responseDelay", "responseDelay", 0),
            _int("resendCounts", "resendCounts", 3),
            _int("readCount", "readCount", batch_count),
            _int("interval", "interval", 5),
            _int("commDelay", "commDelay", 0),
            _str("Interface", None, "COM1"),
        ),
    )


#: Canonical driver -> saved connection profile (18 verified vendor drivers).
DRIVER_PROFILES: dict[str, DriverProfile] = {
    # Inovance Ethernet & Serial
    "Inovance H5uTcp": _plc_profile(
        "Inovance H5uTcp",
        read_count=120,
        timeout_ms=100,
        port=12939,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    "Inovance EasyTcp": _plc_profile(
        "Inovance EasyTcp",
        read_count=120,
        timeout_ms=100,
        port=12939,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    "Inovance H5uQlinkTcp": _plc_profile(
        "Inovance H5uQlinkTcp",
        read_count=120,
        timeout_ms=200,
        port=502,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    "Inovance Am600Tcp": _modbus_tcp_profile(
        "Inovance Am600Tcp", interval=0, old_driver=None
    ),
    "Inovance H3uModbusTcp": _modbus_tcp_profile(
        "Inovance H3uModbusTcp", interval=5, old_driver=None
    ),
    "Inovance H2u": _modbus_serial_profile("Inovance H2u", batch_count=32),
    "Inovance H5uQlink": _modbus_serial_profile("Inovance H5uQlink", batch_count=120),
    # Modbus TCP & Serial
    "MODBUS TCP/IP": _modbus_tcp_profile("MODBUS TCP/IP", interval=5),
    "MODBUS": _modbus_serial_profile("MODBUS", batch_count=120),
    "MODBUS RTU Base1": _modbus_serial_profile("MODBUS RTU Base1", batch_count=120),
    # Siemens S7 Ethernet
    "Siemens S7-1200(ETHERNET)": _plc_profile(
        "Siemens S7-1200(ETHERNET)",
        read_count=20,
        timeout_ms=200,
        port=102,
        old_driver="Inovance H3uModbusTcp",
    ),
    "Siemens S7-200 SMART(ETHERNET)": _plc_profile(
        "Siemens S7-200 SMART(ETHERNET)",
        read_count=20,
        timeout_ms=200,
        port=102,
        old_driver="Siemens S7-1200(ETHERNET)",
    ),
    # Omron FINS TCP
    "Omron FINS TCP": _plc_profile(
        "Omron FINS TCP",
        read_count=246,
        timeout_ms=200,
        port=9600,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    # Mitsubishi Serial & Ethernet
    "Mitsubishi FX3U": _modbus_serial_profile("Mitsubishi FX3U", batch_count=32),
    "Mitsubishi FX5U-ETHERNET(Binary)": _plc_profile(
        "Mitsubishi FX5U-ETHERNET(Binary)",
        read_count=28,
        write_count=64,
        timeout_ms=100,
        port=4999,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    "Mitsubishi FX5U-ETHERNET(ASCII)": _plc_profile(
        "Mitsubishi FX5U-ETHERNET(ASCII)",
        read_count=120,
        timeout_ms=200,
        port=4999,
        station=255,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    r"Mitsubishi MelSec-Q\L(Binary)": _plc_profile(
        r"Mitsubishi MelSec-Q\L(Binary)",
        read_count=120,
        timeout_ms=200,
        port=4999,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
    r"Mitsubishi MelSec-Q\L(ASCII)": _plc_profile(
        r"Mitsubishi MelSec-Q\L(ASCII)",
        read_count=120,
        timeout_ms=200,
        port=4999,
        old_driver="Siemens S7-200 SMART(ETHERNET)",
    ),
}


# ---------------------------------------------------------------------------
# Small shared SQL helpers (also used by tags.py / alarms.py)
# ---------------------------------------------------------------------------


def quote_identifier(name: str) -> str:
    """Quote an internal literal identifier (never user input)."""

    return '"' + str(name).replace('"', '""') + '"'


def table_exists(con: Any, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND lower(name) = lower(?)",
        (table,),
    ).fetchone()
    return row is not None


def table_columns(con: Any, table: str) -> list[str]:
    return [
        str(row[1])
        for row in con.execute(f"PRAGMA table_info({quote_identifier(table)})")
    ]


def next_positive_id(con: Any, table: str, column: str = "Id") -> int:
    """Return ``MAX(column)+1`` over positive rows (at least 1)."""

    row = con.execute(
        f'SELECT COALESCE(MAX({quote_identifier(column)}), 0) '
        f'FROM {quote_identifier(table)} '
        f'WHERE {quote_identifier(column)} > 0'
    ).fetchone()
    value = 0 if row is None or row[0] is None else int(row[0])
    return max(value + 1, 1)


def _select_columns(columns: set[str], values: dict[str, Any]) -> dict[str, Any]:
    """Keep only values whose column exists on the deployed table revision."""

    return {key: value for key, value in values.items() if key in columns}


def _insert_row(con: Any, table: str, values: dict[str, Any], columns: set[str]) -> None:
    usable = _select_columns(columns, values)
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
        for key, value in _select_columns(columns, values).items()
        if key != "Id"
    }
    assignments = ", ".join(f"{quote_identifier(key)} = ?" for key in usable)
    con.execute(
        f"UPDATE {quote_identifier(table)} SET {assignments} WHERE Id = ?",
        tuple(usable.values()) + (int(row_id),),
    )


# ---------------------------------------------------------------------------
# Connections.Data encoding
# ---------------------------------------------------------------------------


def normalize_connection_spec(spec: ConnectionSpec | dict[str, Any]) -> ConnectionSpec:
    """Coerce a dict to :class:`ConnectionSpec`; reject unknown drivers."""

    resolved = ConnectionSpec.from_dict(spec) if isinstance(spec, dict) else spec
    if not isinstance(resolved, ConnectionSpec):
        raise EngineeringDataError(
            f"connection spec must be ConnectionSpec or dict (got {type(spec).__name__})"
        )
    canonical = normalize_connection_driver(resolved.driver)
    if canonical is None or canonical not in DRIVER_PROFILES:
        raise EngineeringDataError(
            f"connection {resolved.name!r}: unsupported driver {resolved.driver!r}"
        )
    if canonical != resolved.driver:
        resolved.driver = canonical
    return resolved


def _property_value(spec: ConnectionSpec, prop: DriverProperty) -> Any:
    if prop.key is None:
        value = prop.default
    else:
        if prop.key in {"ip", "port", "station", "timeout_ms"}:
            value = getattr(spec, prop.key)
        else:
            value = spec.params.get(prop.key)
        if value is None:
            value = prop.default
    if value is None:
        if prop.qtype == QVARIANT_STRING and prop.prop == "IP_Address":
            return "127.0.0.1"
        raise EngineeringDataError(
            f"connection {spec.name!r}: {prop.prop!r} needs a value"
        )
    if prop.qtype == QVARIANT_INT:
        if isinstance(value, bool):
            raise EngineeringDataError(
                f"connection {spec.name!r}: {prop.prop!r} must be an integer"
            )
        return int(value)
    return str(value)


def connection_interface(spec: ConnectionSpec) -> str:
    """Return the ``Connections.Interface`` value for a validated connection."""

    profile = DRIVER_PROFILES[spec.driver]
    requested = (spec.interface or profile.interface).strip()
    if spec.driver in ETHERNET_CONNECTION_DRIVERS:
        if requested.lower() != _CANONICAL_ETHERNET_INTERFACE.lower():
            raise EngineeringDataError(
                f"connection {spec.name!r}: Ethernet driver {spec.driver!r} "
                f"requires interface 'Ethernet' (got {spec.interface!r})"
            )
        return _CANONICAL_ETHERNET_INTERFACE
    if spec.driver in SERIAL_CONNECTION_DRIVERS:
        upper = requested.upper()
        if upper not in _SERIAL_INTERFACES:
            raise EngineeringDataError(
                f"connection {spec.name!r}: serial driver {spec.driver!r} "
                f"requires one of {', '.join(_SERIAL_INTERFACES)} "
                f"(got {spec.interface!r})"
            )
        return upper
    return requested


def connection_data_blob(spec: ConnectionSpec | dict[str, Any]) -> bytes:
    """Encode ``Connections.Data`` for one connection (Qt ``QVariantMap``)."""

    resolved = normalize_connection_spec(spec)
    profile = DRIVER_PROFILES[resolved.driver]
    entries: dict[str, QVariantValue] = {}
    for prop in profile.properties:
        if prop.prop == "Interface":
            value: Any = connection_interface(resolved)
        else:
            value = _property_value(resolved, prop)
        entries[prop.prop] = QVariantValue(
            qtype=prop.qtype, is_null=0, value=value
        )
    return write_qvariant_map(entries, qt_major=4)


def decode_connection_data(blob: bytes) -> dict[str, Any]:
    """Decode ``Connections.Data`` into plain ``{property: value}`` pairs."""

    parsed, _end = read_qvariant_map(bytes(blob), qt_major=4)
    return {key: variant.value for key, variant in parsed.items()}


def connection_row_values(
    spec: ConnectionSpec | dict[str, Any],
    connection_id: int,
) -> dict[str, Any]:
    """Build the full ``Connections`` row payload (system columns included)."""

    resolved = normalize_connection_spec(spec)
    profile = DRIVER_PROFILES[resolved.driver]
    enabled = 1 if resolved.enabled else 0
    return {
        "Id": int(connection_id),
        "Name": resolved.name,
        "Driver": profile.driver,
        "Online": enabled,
        "Data": connection_data_blob(resolved),
        "Comment": resolved.comment,
        "oldDriver": profile.old_driver,
        "Interface": connection_interface(resolved),
        "PLCAddress": None,
        "Other": 10,
        "SortId": float(connection_id),
        "TagsTree": None,
        "Enabled": enabled,
    }


#: Physical serial port defaults evidenced from the vendor COM1/COM2/COM3
#: ``PhysicalDevices.Properties`` blobs (reference R26.0 samples).
_SERIAL_PORT_DEFAULTS: dict[str, dict[str, Any]] = {
    "COM1": {
        "stopBits": "1",
        "stopBitsType": QVARIANT_STRING,
        "parity": "None",
        "modes": ("RS485", "RS422"),
        "mode": "RS485",
        "dataBits": "8",
        "dataBitsType": QVARIANT_STRING,
    },
    "COM2": {
        "stopBits": "1",
        "stopBitsType": QVARIANT_STRING,
        "parity": "Even",
        "modes": ("RS232",),
        "mode": "RS232",
        "dataBits": "7",
        "dataBitsType": QVARIANT_STRING,
    },
    "COM3": {
        "stopBits": 1,
        "stopBitsType": QVARIANT_INT,
        "parity": "None",
        "modes": ("RS485",),
        "mode": "RS485",
        "dataBits": 8,
        "dataBitsType": QVARIANT_INT,
    },
}


def serial_physical_properties(
    interface: str,
    params: dict[str, Any] | None = None,
) -> bytes:
    """Encode ``PhysicalDevices.Properties`` for a COM port (vendor layout).

    The vendor blob is a ``QVariantMap`` with the fixed key order
    ``stopBits, parity, modes, mode, maxCapacity, dataBits, baudRate``.
    ``params`` may override the documented serial settings; when it does not,
    the COM1/COM2/COM3 sample defaults are used as-is.
    """

    if interface not in _SERIAL_PORT_DEFAULTS:
        raise EngineeringDataError(f"unsupported serial interface {interface!r}")
    defaults = _SERIAL_PORT_DEFAULTS[interface]
    params = params or {}

    def _typed(key: str, default: Any) -> QVariantValue:
        value = params.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise EngineeringDataError(
                f"serial {interface} parameter {key!r} must be an integer or string"
            )
        return QVariantValue(
            qtype=QVARIANT_INT if isinstance(value, int) else QVARIANT_STRING,
            is_null=0,
            value=int(value) if isinstance(value, int) else str(value),
        )

    raw_modes = params.get("modes", list(defaults["modes"]))
    if (
        not isinstance(raw_modes, (list, tuple))
        or not raw_modes
        or any(not isinstance(item, str) or not item for item in raw_modes)
    ):
        raise EngineeringDataError(
            f"serial {interface} 'modes' must be a non-empty string list"
        )
    mode = params.get("mode", defaults["mode"])
    if not isinstance(mode, str) or not mode:
        raise EngineeringDataError(
            f"serial {interface} parameter 'mode' must be a non-empty string"
        )
    raw_baud = params.get("baudRate", 9600)
    if isinstance(raw_baud, bool) or not isinstance(raw_baud, int) or raw_baud <= 0:
        raise EngineeringDataError(
            f"serial {interface} parameter 'baudRate' must be a positive integer"
        )
    raw_capacity = params.get("maxCapacity", 32)
    if (
        isinstance(raw_capacity, bool)
        or not isinstance(raw_capacity, int)
        or raw_capacity <= 0
    ):
        raise EngineeringDataError(
            f"serial {interface} parameter 'maxCapacity' must be a positive integer"
        )

    entries: dict[str, QVariantValue] = {
        "stopBits": _typed("stopBits", defaults["stopBits"]),
        "parity": _typed("parity", defaults["parity"]),
        "modes": QVariantValue(
            qtype=QVARIANT_STRING_LIST, is_null=0, value=[str(item) for item in raw_modes]
        ),
        "mode": QVariantValue(qtype=QVARIANT_STRING, is_null=0, value=mode),
        "maxCapacity": QVariantValue(
            qtype=QVARIANT_INT, is_null=0, value=int(raw_capacity)
        ),
        "dataBits": _typed("dataBits", defaults["dataBits"]),
        "baudRate": QVariantValue(
            qtype=QVARIANT_INT, is_null=0, value=int(raw_baud)
        ),
    }
    return write_qvariant_map(entries, qt_major=4)


def write_serial_physical_devices(
    con: Any,
    connections: Iterable[ConnectionSpec],
) -> int:
    """Configure used COM ports when their ``PhysicalDevices.Properties`` is NULL.

    Existing user configuration is never overwritten; a missing COM row is
    appended with the next positive id.  Returns the number of written rows
    (0 when the project has no ``PhysicalDevices`` table, as in reduced test
    batteries).
    """

    if not table_exists(con, "PhysicalDevices"):
        return 0
    columns = set(table_columns(con, "PhysicalDevices"))
    written = 0
    seen: set[str] = set()
    for spec in connections:
        if spec.driver not in SERIAL_CONNECTION_DRIVERS:
            continue
        interface = connection_interface(spec)
        if interface in seen:
            continue
        seen.add(interface)
        blob = serial_physical_properties(interface, spec.params)
        row = con.execute(
            'SELECT Id, Properties FROM "PhysicalDevices" WHERE Name = ?',
            (interface,),
        ).fetchone()
        if row is not None:
            if row[1] is not None:
                continue
            con.execute(
                'UPDATE "PhysicalDevices" SET Properties = ? WHERE Id = ?',
                (blob, int(row[0])),
            )
        else:
            values = {
                "Id": next_positive_id(con, "PhysicalDevices"),
                "Name": interface,
                "Properties": blob,
            }
            usable = {key: value for key, value in values.items() if key in columns}
            names = ", ".join(quote_identifier(key) for key in usable)
            placeholders = ", ".join("?" for _ in usable)
            con.execute(
                f'INSERT INTO "PhysicalDevices" ({names}) VALUES ({placeholders})',
                tuple(usable.values()),
            )
        written += 1
    return written


def write_connections(
    con: Any,
    connections: Iterable[ConnectionSpec | dict[str, Any]],
) -> dict[str, int]:
    """Insert or update every declared connection; return ``name -> Id``.

    Rows are matched by ``Name`` among positive ids, so re-running a rebuild
    keeps ids stable.  The two system rows are never selected for update.
    """

    if not table_exists(con, "Connections"):
        raise EngineeringDataError("the project has no 'Connections' table")
    columns = set(table_columns(con, "Connections"))
    ids: dict[str, int] = {}
    normalized: list[ConnectionSpec] = []
    for item in connections:
        spec = normalize_connection_spec(item)
        normalized.append(spec)
        if spec.name in ids:
            raise EngineeringDataError(f"duplicate connection name {spec.name!r}")
        row = con.execute(
            'SELECT Id FROM "Connections" WHERE Name = ? AND Id > 0',
            (spec.name,),
        ).fetchone()
        if row is not None:
            connection_id = int(row[0])
            values = connection_row_values(spec, connection_id)
            _update_row(con, "Connections", connection_id, values, columns)
        else:
            connection_id = next_positive_id(con, "Connections")
            values = connection_row_values(spec, connection_id)
            _insert_row(con, "Connections", values, columns)
        ids[spec.name] = connection_id
    write_serial_physical_devices(con, normalized)
    return ids


def connection_drivers(con: Any) -> dict[str, str]:
    """Return ``Name -> Driver`` for every positive ``Connections`` row."""

    if not table_exists(con, "Connections"):
        return {}
    return {
        str(name): str(driver or "")
        for name, driver in con.execute(
            'SELECT Name, Driver FROM "Connections" WHERE Id > 0'
        ).fetchall()
        if name is not None
    }


def ensure_connection_schema(con: Any) -> None:
    """No-op hook kept for symmetry with :func:`tags.ensure_tag_schema`.

    ``Connections`` has been stable across the verified baseline and the
    compatibility columns of the M1 scope live on the tag tables only.
    """

    if not table_exists(con, "Connections"):
        raise EngineeringDataError("the project has no 'Connections' table")


__all__ = [
    "DRIVER_PROFILES",
    "DriverProfile",
    "DriverProperty",
    "EngineeringDataError",
    "QVARIANT_INT",
    "QVARIANT_STRING",
    "QVARIANT_STRING_LIST",
    "connection_data_blob",
    "connection_drivers",
    "connection_interface",
    "connection_row_values",
    "decode_connection_data",
    "ensure_connection_schema",
    "next_positive_id",
    "normalize_connection_spec",
    "quote_identifier",
    "serial_physical_properties",
    "table_columns",
    "table_exists",
    "write_connections",
    "write_serial_physical_devices",
]