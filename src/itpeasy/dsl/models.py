"""Version-independent Canonical Screen & Widget DSL data models (v1.0)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import re
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION

from .actions import (
    ACTION_CODECS,
    ACTIVATE_SCREEN_BY_NUMBER as ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE,
    ALARM_VIEW_ACKNOWLEDGE_ALARM as ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE,
    ALARM_VIEW_SHOW_OPERATOR_NOTES as ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE,
    CODEC_ACTION_SLOTS,
    CODEC_ACTION_TYPES,
    DECREASE_VALUE as DECREASE_VALUE_ACTION_TYPE,
    DELETE_DATA_RECORD as DELETE_DATA_RECORD_ACTION_TYPE,
    GET_DATA_RECORD_FROM_PLC as GET_DATA_RECORD_FROM_PLC_ACTION_TYPE,
    GET_DATA_RECORD_NAME as GET_DATA_RECORD_NAME_ACTION_TYPE,
    GET_DATA_RECORD_TAGS_FROM_PLC as GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE,
    GET_PASSWORD as GET_PASSWORD_ACTION_TYPE,
    GET_USER_NAME as GET_USER_NAME_ACTION_TYPE,
    INCREASE_VALUE as INCREASE_VALUE_ACTION_TYPE,
    INVERT_BIT as INVERT_BIT_ACTION_TYPE,
    INVERT_BIT_IN_TAG as INVERT_BIT_IN_TAG_ACTION_TYPE,
    LOAD_DATA_RECORD as LOAD_DATA_RECORD_ACTION_TYPE,
    LOGOFF as LOGOFF_ACTION_TYPE,
    LOGON as LOGON_ACTION_TYPE,
    LOG_TAG_GROUP as LOG_TAG_GROUP_ACTION_TYPE,
    NO_PARAM_ACTION_TYPES,
    OPEN_CONTROL_PANEL as OPEN_CONTROL_PANEL_ACTION_TYPE,
    PUBLISH_TAG as PUBLISH_TAG_ACTION_TYPE,
    RANDOM as RANDOM_ACTION_TYPE,
    RECIPE_ACTION_ITEM_SHAPES,
    RESET_BIT as RESET_BIT_ACTION_TYPE,
    RUN_SCRIPT as RUN_SCRIPT_ACTION_TYPE,
    SAVE_DATA_RECORD as SAVE_DATA_RECORD_ACTION_TYPE,
    SEMANTIC_WIDGET_REF_ACTION_TYPES,
    SET_BIT as SET_BIT_ACTION_TYPE,
    SET_BIT_IN_TAG as SET_BIT_IN_TAG_ACTION_TYPE,
    SET_DATA_RECORD_TAGS_TO_PLC as SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE,
    SET_DATA_RECORD_TO_PLC as SET_DATA_RECORD_TO_PLC_ACTION_TYPE,
    SET_LANGUAGE as SET_LANGUAGE_ACTION_TYPE,
    SET_RECIPE_TAGS as SET_RECIPE_TAGS_ACTION_TYPE,
    SET_VALUE as SET_VALUE_ACTION_TYPE,
)

#: Semantic action types recovered from raw native `function` rows (P31-A).
#: Actions.py is the single source of truth; these aliases are re-exported for
#: compatibility with the existing model/validator/export module spellings.
SEMANTIC_ACTION_TYPES = CODEC_ACTION_TYPES
SEMANTIC_ACTION_SLOTS = {
    codec.action_type: codec.slot for codec in ACTION_CODECS
}
SEMANTIC_WIDGET_REF_ACTION_TYPES = SEMANTIC_WIDGET_REF_ACTION_TYPES
NO_PARAM_ACTION_TYPES = NO_PARAM_ACTION_TYPES
RECIPE_ACTION_ITEM_SHAPES = RECIPE_ACTION_ITEM_SHAPES


# ---------------------------------------------------------------------------
# Engineering data vocabulary (M1): PLC connections + tags + alarms.
#
# The canonical driver strings are the exact vendor ``Connections.Driver``
# values verified against the V1R7C03SPC2 install (``examples/`` projects and
# ``inovance_predefinition.xml``).  Aliases are accepted at the DSL boundary
# and normalized to those literals; the file backend stores the literal.
# ---------------------------------------------------------------------------

from .plc_addresses import (
    ALL_PLC_DRIVERS,
    ETHERNET_DRIVERS,
    INOVANCE_AM600_TCP,
    INOVANCE_EASY_TCP,
    INOVANCE_H2U,
    INOVANCE_H3U_MODBUS_TCP,
    INOVANCE_H5U_QLINK,
    INOVANCE_H5U_QLINK_TCP,
    INOVANCE_H5U_TCP,
    MITSUBISHI_FX3U,
    MITSUBISHI_FX5U_ASCII,
    MITSUBISHI_FX5U_BIN,
    MITSUBISHI_MELSEC_QL_ASCII,
    MITSUBISHI_MELSEC_QL_BIN,
    MODBUS_RTU_BASE1,
    MODBUS_SERIAL,
    MODBUS_TCP,
    OMRON_FINS_TCP,
    SERIAL_DRIVERS,
    SIEMENS_S7_1200,
    SIEMENS_S7_200_SMART,
)

#: Vendor driver names supported by the offline file backend (18 verified drivers).
SUPPORTED_CONNECTION_DRIVERS: frozenset[str] = ALL_PLC_DRIVERS

#: Drivers whose transport is Ethernet (they carry an IPv4 address/port).
ETHERNET_CONNECTION_DRIVERS: frozenset[str] = ETHERNET_DRIVERS

#: Serial (RS232/RS485) drivers; their ``interface`` is COM1/COM2/COM3.
SERIAL_CONNECTION_DRIVERS: frozenset[str] = SERIAL_DRIVERS

#: Canonical tag scalar types (``Tags.DataType`` codes live in the file backend).
TAG_DATA_TYPES: frozenset[str] = frozenset(
    {
        "Bit",
        "Int8",
        "UInt8",
        "Word",
        "Int16",
        "UInt16",
        "Int32",
        "UInt32",
        "Float",
        "Double",
        "String",
    }
)

#: Numeric tag types (everything except ``Bit`` and ``String``).
NUMERIC_TAG_DATA_TYPES: frozenset[str] = frozenset(
    {"Int8", "UInt8", "Word", "Int16", "UInt16", "Int32", "UInt32", "Float", "Double"}
)

_CONNECTION_DRIVER_ALIASES: dict[str, str] = {
    # Inovance H5U Ethernet.
    "h5u": INOVANCE_H5U_TCP,
    "h5u tcp": INOVANCE_H5U_TCP,
    "h5utcp": INOVANCE_H5U_TCP,
    "inovance h5u": INOVANCE_H5U_TCP,
    "inovance h5u tcp": INOVANCE_H5U_TCP,
    "inovance h5utcp": INOVANCE_H5U_TCP,
    "汇川 h5u": INOVANCE_H5U_TCP,
    # Inovance H5U Qlink (TCP & Serial).
    "h5u qlink": INOVANCE_H5U_QLINK,
    "h5uqlink": INOVANCE_H5U_QLINK,
    "inovance h5uqlink": INOVANCE_H5U_QLINK,
    "h5u qlink tcp": INOVANCE_H5U_QLINK_TCP,
    "h5uqlinktcp": INOVANCE_H5U_QLINK_TCP,
    "inovance h5uqlinktcp": INOVANCE_H5U_QLINK_TCP,
    # Inovance Easy Ethernet.
    "easy": INOVANCE_EASY_TCP,
    "easy tcp": INOVANCE_EASY_TCP,
    "easytcp": INOVANCE_EASY_TCP,
    "inovance easy": INOVANCE_EASY_TCP,
    "inovance easy tcp": INOVANCE_EASY_TCP,
    "inovance easytcp": INOVANCE_EASY_TCP,
    "汇川 easy": INOVANCE_EASY_TCP,
    # Inovance AM600 Ethernet.
    "am600": INOVANCE_AM600_TCP,
    "am600 tcp": INOVANCE_AM600_TCP,
    "am600tcp": INOVANCE_AM600_TCP,
    "inovance am600": INOVANCE_AM600_TCP,
    "inovance am600 tcp": INOVANCE_AM600_TCP,
    "inovance am600tcp": INOVANCE_AM600_TCP,
    "汇川 am600": INOVANCE_AM600_TCP,
    # Inovance H2u (Serial) & H3u Modbus TCP.
    "h2u": INOVANCE_H2U,
    "inovance h2u": INOVANCE_H2U,
    "汇川 h2u": INOVANCE_H2U,
    "h3u": INOVANCE_H3U_MODBUS_TCP,
    "h3u tcp": INOVANCE_H3U_MODBUS_TCP,
    "h3u modbus tcp": INOVANCE_H3U_MODBUS_TCP,
    "h3umodbustcp": INOVANCE_H3U_MODBUS_TCP,
    "inovance h3u": INOVANCE_H3U_MODBUS_TCP,
    "inovance h3umodbustcp": INOVANCE_H3U_MODBUS_TCP,
    "汇川 h3u": INOVANCE_H3U_MODBUS_TCP,
    # Modbus TCP.
    "modbus tcp": MODBUS_TCP,
    "modbus tcp ip": MODBUS_TCP,
    "modbus tcp/ip": MODBUS_TCP,
    "modbustcp": MODBUS_TCP,
    # Modbus RTU (serial).
    "modbus rtu": MODBUS_RTU_BASE1,
    "modbus rtu base1": MODBUS_RTU_BASE1,
    "modbusrtu": MODBUS_RTU_BASE1,
    # Generic serial Modbus keeps the vendor ``MODBUS`` driver.
    "modbus": MODBUS_SERIAL,
    "modbus serial": MODBUS_SERIAL,
    # Siemens S7-1200/S7-1500 Ethernet.
    "s7 1200": SIEMENS_S7_1200,
    "s7 1200(ethernet)": SIEMENS_S7_1200,
    "s71200": SIEMENS_S7_1200,
    "siemens s7 1200": SIEMENS_S7_1200,
    "siemens s7 1200(ethernet)": SIEMENS_S7_1200,
    "西门子 s7 1200": SIEMENS_S7_1200,
    "西门子 s7 1200(ethernet)": SIEMENS_S7_1200,
    "s7 1500": SIEMENS_S7_1200,
    "s7 1500(ethernet)": SIEMENS_S7_1200,
    "s71500": SIEMENS_S7_1200,
    "siemens s7 1500": SIEMENS_S7_1200,
    "siemens s7 1500(ethernet)": SIEMENS_S7_1200,
    "西门子 s7 1500": SIEMENS_S7_1200,
    "西门子 s7 1500(ethernet)": SIEMENS_S7_1200,
    # Siemens S7-200 SMART Ethernet.
    "s7 200": SIEMENS_S7_200_SMART,
    "s7 200 smart": SIEMENS_S7_200_SMART,
    "s7 200 smart(ethernet)": SIEMENS_S7_200_SMART,
    "s7200": SIEMENS_S7_200_SMART,
    "s7200 smart": SIEMENS_S7_200_SMART,
    "siemens s7 200 smart": SIEMENS_S7_200_SMART,
    "siemens s7 200 smart(ethernet)": SIEMENS_S7_200_SMART,
    "西门子 s7 200 smart": SIEMENS_S7_200_SMART,
    # Omron FINS TCP.
    "omron fins": OMRON_FINS_TCP,
    "omron fins tcp": OMRON_FINS_TCP,
    "fins": OMRON_FINS_TCP,
    "fins tcp": OMRON_FINS_TCP,
    "欧姆龙 fins": OMRON_FINS_TCP,
    # Mitsubishi FX3U (Serial).
    "fx3u": MITSUBISHI_FX3U,
    "mitsubishi fx3u": MITSUBISHI_FX3U,
    "三菱 fx3u": MITSUBISHI_FX3U,
    # Mitsubishi FX5U Ethernet (Binary / ASCII).
    "fx5u": MITSUBISHI_FX5U_BIN,
    "fx5u tcp": MITSUBISHI_FX5U_BIN,
    "fx5u ethernet": MITSUBISHI_FX5U_BIN,
    "fx5u ethernet(binary)": MITSUBISHI_FX5U_BIN,
    "mitsubishi fx5u": MITSUBISHI_FX5U_BIN,
    "mitsubishi fx5u ethernet(binary)": MITSUBISHI_FX5U_BIN,
    "三菱 fx5u": MITSUBISHI_FX5U_BIN,
    "fx5u ascii": MITSUBISHI_FX5U_ASCII,
    "fx5u ethernet(ascii)": MITSUBISHI_FX5U_ASCII,
    "mitsubishi fx5u ascii": MITSUBISHI_FX5U_ASCII,
    "mitsubishi fx5u ethernet(ascii)": MITSUBISHI_FX5U_ASCII,
    # Mitsubishi MelSec-Q\L Ethernet (Binary / ASCII).
    "melsec q": MITSUBISHI_MELSEC_QL_BIN,
    "melsec ql": MITSUBISHI_MELSEC_QL_BIN,
    "melsec q l": MITSUBISHI_MELSEC_QL_BIN,
    "melsec q l(binary)": MITSUBISHI_MELSEC_QL_BIN,
    "mitsubishi melsec q l": MITSUBISHI_MELSEC_QL_BIN,
    "mitsubishi melsec q l(binary)": MITSUBISHI_MELSEC_QL_BIN,
    "三菱 q": MITSUBISHI_MELSEC_QL_BIN,
    "melsec q ascii": MITSUBISHI_MELSEC_QL_ASCII,
    "melsec ql ascii": MITSUBISHI_MELSEC_QL_ASCII,
    "melsec q l(ascii)": MITSUBISHI_MELSEC_QL_ASCII,
    "mitsubishi melsec q l(ascii)": MITSUBISHI_MELSEC_QL_ASCII,
}

_TAG_DATA_TYPE_ALIASES: dict[str, str] = {
    "bit": "Bit",
    "bool": "Bit",
    "int8": "Int8",
    "uint8": "UInt8",
    "word": "Word",
    "int16": "Int16",
    "uint16": "UInt16",
    "int32": "Int32",
    "uint32": "UInt32",
    "float": "Float",
    "double": "Double",
    "string": "String",
}

_ALARM_KIND_ALIASES: dict[str, str] = {
    "analog": "analog",
    "analogue": "analog",
    "analog_alarm": "analog",
    "discrete": "discrete",
    "discrete_alarm": "discrete",
}

ALARM_CLASS_NAMES: tuple[str, ...] = ("Errors", "Warnings", "System")

ALARM_LIMIT_MODES: frozenset[str] = frozenset({"high", "low"})


def _normalized_driver_key(value: str) -> str:
    text = value.strip().lower()
    for separator in ("-", "_", "/", "\\"):
        text = text.replace(separator, " ")
    return " ".join(text.split())


def normalize_connection_driver(driver: Any) -> str | None:
    """Return the canonical vendor driver string, or ``None`` when unsupported."""

    if not isinstance(driver, str):
        return None
    text = driver.strip()
    if not text:
        return None
    if text in SUPPORTED_CONNECTION_DRIVERS:
        return text
    return _CONNECTION_DRIVER_ALIASES.get(_normalized_driver_key(text))


def normalize_tag_data_type(data_type: Any) -> str | None:
    """Return the canonical tag type name (case-insensitive), or ``None``."""

    if not isinstance(data_type, str):
        return None
    text = data_type.strip()
    if not text:
        return None
    if text in TAG_DATA_TYPES:
        return text
    return _TAG_DATA_TYPE_ALIASES.get(text.lower())


def normalize_alarm_kind(kind: Any) -> str | None:
    """Return ``"analog"`` / ``"discrete"``, or ``None`` for unknown kinds."""

    if not isinstance(kind, str):
        return None
    return _ALARM_KIND_ALIASES.get(kind.strip().lower())


def _parse_connection_driver_mode(data: dict[str, Any], name: str) -> str:
    """Resolve ``driver_mode`` (or the ``raw_driver`` boolean alias).

    ``"vendor"`` (default) keeps the strict 18-driver whitelist; ``"raw"`` is an
    explicit opt-in for passthrough drivers such as ``EIPTagsAccess``.
    """

    mode = "vendor"
    raw_mode = data.get("driver_mode")
    if raw_mode is not None:
        if not isinstance(raw_mode, str) or not raw_mode.strip():
            raise ValueError(
                f"ConnectionSpec {name!r} 'driver_mode' must be a non-empty string."
            )
        text = raw_mode.strip().lower()
        if text in ("vendor", "raw"):
            mode = text
        elif text in ("passthrough", "raw_passthrough", "raw passthrough"):
            mode = "raw"
        else:
            raise ValueError(
                f"ConnectionSpec {name!r} 'driver_mode' must be 'vendor' or "
                f"'raw' (got {raw_mode!r})."
            )
    raw_flag = data.get("raw_driver")
    if raw_flag is not None:
        if not isinstance(raw_flag, bool):
            raise ValueError(
                f"ConnectionSpec {name!r} 'raw_driver' must be a boolean."
            )
        if raw_flag:
            mode = "raw"
    return mode


@dataclass(slots=True)
class ConnectionSpec:
    """One PLC communication connection (``Connections`` table row).

    ``driver`` accepts a canonical vendor driver name or one of the documented
    aliases (H5U/Easy/AM600 Ethernet, Modbus TCP/RTU, Siemens S7-1200/1500
    Ethernet); :meth:`from_dict` normalizes it.  Driver-specific tuning knobs
    that have no first-class field (``readCount``/``writeCount``/``interval``/
    ``unitId``/``responseDelay``/``resendCounts``/``commDelay``) live in
    ``params`` and are written into the Qt ``Connections.Data`` property blob.

    ``driver_mode`` is ``"vendor"`` (default) for the 18 verified drivers and
    ``"raw"`` for an explicitly opted-in passthrough connection, such as the
    Inovance ``EIPTagsAccess`` symbolic-addressing driver.  Raw connections keep
    the original driver string and symbolic addresses (``LREAL`` / ``REAL`` /
    ``BOOL``) verbatim and bypass the strict PLC-address validation; unknown
    drivers without this explicit opt-in are still rejected.
    """

    name: str
    driver: str
    interface: str | None = None
    ip: str | None = None
    port: int | None = None
    station: int | None = None
    timeout_ms: int | None = None
    comment: str = ""
    enabled: bool = True
    params: dict[str, Any] = field(default_factory=dict)
    driver_mode: str = "vendor"

    @property
    def is_raw(self) -> bool:
        """Whether this connection uses raw (passthrough) driver addressing."""

        return self.driver_mode == "raw"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConnectionSpec":
        if not isinstance(data, dict):
            raise ValueError(
                f"ConnectionSpec entry must be an object (got {type(data).__name__})."
            )
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("ConnectionSpec requires a non-empty 'name'.")
        driver = data.get("driver")
        if not isinstance(driver, str) or not driver.strip():
            raise ValueError(
                f"ConnectionSpec {name!r} requires a non-empty 'driver'."
            )
        driver_mode = _parse_connection_driver_mode(data, name)
        if driver_mode == "raw":
            # Raw/passthrough drivers keep their original vendor string: the
            # symbolic address space (LREAL/REAL/BOOL/...) is not one of the 18
            # verified PLC address families, so no normalization applies.
            canonical = driver.strip()
        else:
            canonical = normalize_connection_driver(driver)
            if canonical is None:
                supported = ", ".join(sorted(SUPPORTED_CONNECTION_DRIVERS))
                raise ValueError(
                    f"ConnectionSpec {name!r} has unsupported driver {driver!r} "
                    f"(supported vendor drivers: {supported}; pass "
                    "driver_mode='raw' to opt into a passthrough driver)."
                )

        def optional_int(key: str) -> int | None:
            value = data.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    f"ConnectionSpec {name!r} field {key!r} must be an integer or null "
                    f"(got {type(value).__name__})."
                )
            return value

        def optional_str(key: str) -> str | None:
            value = data.get(key)
            if value is None:
                return None
            if not isinstance(value, str):
                raise ValueError(
                    f"ConnectionSpec {name!r} field {key!r} must be a string or null "
                    f"(got {type(value).__name__})."
                )
            return value.strip() or None

        raw_params = data.get("params") or {}
        if not isinstance(raw_params, dict):
            raise ValueError(
                f"ConnectionSpec {name!r} 'params' must be an object."
            )
        raw_enabled = data.get("enabled", True)
        if not isinstance(raw_enabled, bool):
            raise ValueError(
                f"ConnectionSpec {name!r} 'enabled' must be a boolean."
            )
        comment = data.get("comment", "")
        if not isinstance(comment, str):
            raise ValueError(
                f"ConnectionSpec {name!r} 'comment' must be a string."
            )
        return cls(
            name=name.strip(),
            driver=canonical,
            interface=optional_str("interface"),
            ip=optional_str("ip"),
            port=optional_int("port"),
            station=optional_int("station"),
            timeout_ms=optional_int("timeout_ms"),
            comment=comment,
            enabled=raw_enabled,
            params=dict(raw_params),
            driver_mode=driver_mode,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TagSpec:
    """One project variable (``Tags`` table row).

    ``connection=None`` (or an empty string) declares an internal tag
    (``ConnectionId = 0``); otherwise ``connection`` must match a declared
    :class:`ConnectionSpec` and ``address`` is mandatory.  ``cycle`` accepts
    either a ``Cycles.Id`` integer or a cycle name such as ``"1s"``/``"100ms"``.
    """

    name: str
    data_type: str
    connection: str | None = None
    address: str | None = None
    length: int | None = None
    start_value: str | int | float | bool | None = None
    cycle: str | int | None = None
    retain: bool = False
    min_value: float | None = None
    max_value: float | None = None
    comment: str = ""
    address_base: int = 10
    #: ``TagList`` group as a name (``"标签变量组_301"``) or a positive
    #: ``TagList.Id``.  ``None`` keeps the existing row's group on update and
    #: falls back to the project default for new rows.
    group: str | int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TagSpec":
        if not isinstance(data, dict):
            raise ValueError(
                f"TagSpec entry must be an object (got {type(data).__name__})."
            )
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("TagSpec requires a non-empty 'name'.")
        data_type = data.get("data_type", data.get("type"))
        canonical = normalize_tag_data_type(data_type)
        if canonical is None:
            supported = ", ".join(sorted(TAG_DATA_TYPES))
            raise ValueError(
                f"TagSpec {name!r} has unsupported data_type {data_type!r} "
                f"(supported: {supported})."
            )
        connection = data.get("connection")
        if connection is not None and not isinstance(connection, str):
            raise ValueError(
                f"TagSpec {name!r} 'connection' must be a string or null."
            )
        connection = (connection or "").strip() or None
        address = data.get("address")
        if address is not None and not isinstance(address, str):
            raise ValueError(
                f"TagSpec {name!r} 'address' must be a string or null."
            )
        address = (address or "").strip() or None

        def optional_int(key: str) -> int | None:
            value = data.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    f"TagSpec {name!r} field {key!r} must be an integer or null."
                )
            return value

        def optional_float(key: str) -> float | None:
            value = data.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"TagSpec {name!r} field {key!r} must be a number or null."
                )
            resolved = float(value)
            if not math.isfinite(resolved):
                raise ValueError(
                    f"TagSpec {name!r} field {key!r} must be finite."
                )
            return resolved

        start_value = data.get("start_value")
        if start_value is not None and not isinstance(
            start_value, (str, int, float, bool)
        ):
            raise ValueError(
                f"TagSpec {name!r} 'start_value' must be a string, number, bool or null."
            )
        cycle = data.get("cycle")
        if cycle is not None and (
            isinstance(cycle, bool) or not isinstance(cycle, (int, str))
        ):
            raise ValueError(
                f"TagSpec {name!r} 'cycle' must be an integer, string or null."
            )
        if isinstance(cycle, str):
            cycle = cycle.strip() or None
        raw_retain = data.get("retain", False)
        if not isinstance(raw_retain, bool):
            raise ValueError(f"TagSpec {name!r} 'retain' must be a boolean.")
        comment = data.get("comment", "")
        if not isinstance(comment, str):
            raise ValueError(f"TagSpec {name!r} 'comment' must be a string.")
        length = optional_int("length")
        if length is not None and length <= 0:
            raise ValueError(f"TagSpec {name!r} 'length' must be positive.")
        raw_base = data.get("address_base", data.get("addressBase", 10))
        if isinstance(raw_base, bool) or not isinstance(raw_base, int) or raw_base not in (8, 10):
            raise ValueError(f"TagSpec {name!r} 'address_base' must be 8 or 10.")
        raw_group = data.get(
            "group", data.get("group_name", data.get("groupName", data.get("group_id")))
        )
        group: str | int | None
        if raw_group is None or (isinstance(raw_group, str) and not raw_group.strip()):
            group = None
        elif isinstance(raw_group, bool) or not isinstance(raw_group, (str, int)):
            raise ValueError(
                f"TagSpec {name!r} 'group' must be a TagList name, a positive "
                "TagList.Id, or null."
            )
        elif isinstance(raw_group, int):
            if raw_group <= 0:
                raise ValueError(
                    f"TagSpec {name!r} 'group' Id must be positive (got {raw_group})."
                )
            group = raw_group
        else:
            group = raw_group.strip()
            if group.isdigit() and int(group) > 0:
                group = int(group)
        return cls(
            name=name.strip(),
            data_type=canonical,
            connection=connection,
            address=address,
            length=length,
            start_value=start_value,
            cycle=cycle,
            retain=raw_retain,
            min_value=optional_float("min_value"),
            max_value=optional_float("max_value"),
            comment=comment,
            address_base=raw_base,
            group=group,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

#: Built-in alarm class customization fields -> ``AlarmClasses`` DB column names.
ALARM_CLASS_COLOR_FIELDS: tuple[tuple[str, str], ...] = (
    ("c_color", "cColor"),
    ("cd_color", "cdColor"),
    ("ca_color", "caColor"),
    ("cda_color", "cdaColor"),
)
ALARM_CLASS_TEXT_FIELDS: tuple[tuple[str, str], ...] = (
    ("c_text", "cText"),
    ("d_text", "dText"),
    ("a_text", "aText"),
)


@dataclass(slots=True)
class AlarmClassSpec:
    """Customization for one built-in ``AlarmClasses`` row (Errors/Warnings/System)."""

    name: str
    display_name: str | None = None
    acknowledgment: bool | None = None
    c_color: str | None = None
    cd_color: str | None = None
    ca_color: str | None = None
    cda_color: str | None = None
    c_text: str | None = None
    d_text: str | None = None
    a_text: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AlarmClassSpec":
        if not isinstance(data, dict):
            raise ValueError(
                f"AlarmClassSpec entry must be an object (got {type(data).__name__})."
            )
        raw_name = data.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("AlarmClassSpec requires a non-empty 'name'.")
        canonical_map = {n.lower(): n for n in ALARM_CLASS_NAMES}
        canonical_name = canonical_map.get(raw_name.strip().lower())
        if canonical_name is None:
            raise ValueError(
                f"AlarmClassSpec 'name' must be one of {list(ALARM_CLASS_NAMES)} "
                f"(got {raw_name!r}); user-defined alarm classes are not shown by ITP."
            )

        raw_disp = data.get("display_name")
        if raw_disp is None and "displayName" in data:
            raw_disp = data.get("displayName")
        display_name: str | None = None
        if raw_disp is not None:
            if not isinstance(raw_disp, str) or not raw_disp.strip() or len(raw_disp) > 32:
                raise ValueError(
                    "AlarmClassSpec 'display_name' must be a string of 1..32 characters."
                )
            display_name = raw_disp.strip()

        raw_ack = data.get("acknowledgment")
        acknowledgment: bool | None = None
        if raw_ack is not None:
            if not isinstance(raw_ack, bool):
                raise ValueError("AlarmClassSpec 'acknowledgment' must be a boolean.")
            acknowledgment = raw_ack

        colors: dict[str, str | None] = {}
        for snake, camel in ALARM_CLASS_COLOR_FIELDS:
            val = data.get(snake)
            if val is None and camel in data:
                val = data.get(camel)
            if val is not None:
                if not isinstance(val, str) or not _HEX_COLOR_RE.match(val.strip()):
                    raise ValueError(
                        f"AlarmClassSpec {snake!r} must be a '#RRGGBB' color string."
                    )
                val = val.strip().lower()
            colors[snake] = val

        texts: dict[str, str | None] = {}
        for snake, camel in ALARM_CLASS_TEXT_FIELDS:
            val = data.get(snake)
            if val is None and camel in data:
                val = data.get(camel)
            if val is not None:
                if not isinstance(val, str) or not val.strip() or len(val) > 16:
                    raise ValueError(
                        f"AlarmClassSpec {snake!r} must be a string of 1..16 characters."
                    )
                val = val.strip()
            texts[snake] = val

        if acknowledgment is False and (
            colors["ca_color"] is not None
            or colors["cda_color"] is not None
            or texts["a_text"] is not None
        ):
            raise ValueError(
                "AlarmClassSpec ca_color/cda_color/a_text require acknowledgment=true."
            )

        return cls(
            name=canonical_name,
            display_name=display_name,
            acknowledgment=acknowledgment,
            c_color=colors["c_color"],
            cd_color=colors["cd_color"],
            ca_color=colors["ca_color"],
            cda_color=colors["cda_color"],
            c_text=texts["c_text"],
            d_text=texts["d_text"],
            a_text=texts["a_text"],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AlarmSpec:
    """One discrete or analog alarm row (``DiscreteAlarms``/``AnalogAlarms``)."""

    kind: str
    text: str
    tag: str
    number: int | None = None
    alarm_class: str = "Errors"
    trigger_bit: int = 0
    trigger_mode: int = 0
    limit: float | None = None
    limit_tag: str | None = None
    limit_mode: str = "high"
    delay: int = 0
    info_text: str = ""
    acknowledgment: bool = True
    hmi_ack_tag: str | None = None
    hmi_ack_bit: int | None = None
    plc_ack_tag: str | None = None
    plc_ack_bit: int | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AlarmSpec":
        if not isinstance(data, dict):
            raise ValueError(
                f"AlarmSpec entry must be an object (got {type(data).__name__})."
            )
        kind = normalize_alarm_kind(data.get("kind"))
        if kind is None:
            raise ValueError(
                f"AlarmSpec requires 'kind' \"analog\" or \"discrete\" "
                f"(got {data.get('kind')!r})."
            )
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("AlarmSpec requires a non-empty 'text'.")
        tag = data.get("tag")
        if not isinstance(tag, str) or not tag.strip():
            raise ValueError("AlarmSpec requires a non-empty 'tag'.")
        number = data.get("number")
        if number is not None and (
            isinstance(number, bool) or not isinstance(number, int) or number <= 0
        ):
            raise ValueError("AlarmSpec 'number' must be a positive integer or null.")
        alarm_class = data.get("alarm_class", "Errors")
        if not isinstance(alarm_class, str) or not alarm_class.strip():
            raise ValueError("AlarmSpec 'alarm_class' must be a non-empty string.")
        trigger_bit = data.get("trigger_bit", 0)
        if isinstance(trigger_bit, bool) or not isinstance(trigger_bit, int):
            raise ValueError("AlarmSpec 'trigger_bit' must be an integer.")
        trigger_mode = data.get("trigger_mode", 0)
        if isinstance(trigger_mode, bool) or not isinstance(trigger_mode, int):
            raise ValueError("AlarmSpec 'trigger_mode' must be an integer.")
        limit = data.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, (int, float)):
                raise ValueError("AlarmSpec 'limit' must be a number or null.")
            limit = float(limit)
            if not math.isfinite(limit):
                raise ValueError("AlarmSpec 'limit' must be finite.")
        raw_limit_tag = data.get("limit_tag")
        if raw_limit_tag is None and "limitTag" in data:
            raw_limit_tag = data.get("limitTag")
        limit_tag: str | None = None
        if raw_limit_tag is not None:
            if not isinstance(raw_limit_tag, str) or not raw_limit_tag.strip():
                raise ValueError("AlarmSpec 'limit_tag' must be a non-empty string or null.")
            limit_tag = raw_limit_tag.strip()
        if limit is not None and limit_tag is not None:
            raise ValueError(
                "AlarmSpec cannot specify both constant 'limit' and variable 'limit_tag'."
            )
        limit_mode = data.get("limit_mode", "high")
        if not isinstance(limit_mode, str) or limit_mode.strip().lower() not in (
            ALARM_LIMIT_MODES
        ):
            raise ValueError(
                "AlarmSpec 'limit_mode' must be \"high\" or \"low\"."
            )
        delay = data.get("delay", 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            raise ValueError("AlarmSpec 'delay' must be a non-negative integer.")
        info_text = data.get("info_text", "")
        if not isinstance(info_text, str):
            raise ValueError("AlarmSpec 'info_text' must be a string.")
        acknowledgment = data.get("acknowledgment", True)
        if not isinstance(acknowledgment, bool):
            raise ValueError("AlarmSpec 'acknowledgment' must be a boolean.")

        def _parse_ack_pair(
            tag_snake: str, tag_camel: str, bit_snake: str, bit_camel: str
        ) -> tuple[str | None, int | None]:
            raw_t = data.get(tag_snake)
            if raw_t is None and tag_camel in data:
                raw_t = data.get(tag_camel)
            raw_b = data.get(bit_snake)
            if raw_b is None and bit_camel in data:
                raw_b = data.get(bit_camel)
            if (raw_t is None) != (raw_b is None):
                raise ValueError(
                    f"AlarmSpec '{tag_snake}' and '{bit_snake}' must be specified together."
                )
            if raw_t is None:
                return None, None
            if not isinstance(raw_t, str) or not raw_t.strip():
                raise ValueError(f"AlarmSpec '{tag_snake}' must be a non-empty string.")
            if isinstance(raw_b, bool) or not isinstance(raw_b, int) or not 0 <= raw_b <= 15:
                raise ValueError(f"AlarmSpec '{bit_snake}' must be an integer in 0..15.")
            return raw_t.strip(), int(raw_b)

        hmi_ack_tag, hmi_ack_bit = _parse_ack_pair(
            "hmi_ack_tag", "hmiAckTag", "hmi_ack_bit", "hmiAckBit"
        )
        plc_ack_tag, plc_ack_bit = _parse_ack_pair(
            "plc_ack_tag", "plcAckTag", "plc_ack_bit", "plcAckBit"
        )

        return cls(
            kind=kind,
            text=text,
            tag=tag.strip(),
            number=number,
            alarm_class=alarm_class.strip(),
            trigger_bit=trigger_bit,
            trigger_mode=trigger_mode,
            limit=limit,
            limit_tag=limit_tag,
            limit_mode=limit_mode.strip().lower(),
            delay=delay,
            info_text=info_text,
            acknowledgment=acknowledgment,
            hmi_ack_tag=hmi_ack_tag,
            hmi_ack_bit=hmi_ack_bit,
            plc_ack_tag=plc_ack_tag,
            plc_ack_bit=plc_ack_bit,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CanvasSpec:
    width: float = 1024.0
    height: float = 768.0

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CanvasSpec":
        if not data:
            return cls()
        return cls(
            width=float(data.get("width", 1024.0)),
            height=float(data.get("height", 768.0)),
        )


@dataclass(slots=True)
class ActionSpec:
    """Single action inside an event (e.g. screen navigation or raw passthrough).

    Semantic script/variable actions (``run_script``/``set_value``/
    ``set_bit_in_tag``/``random``) still populate ``slot``/``args``/``signal``
    with the exact original ``function`` row text, so a DB round-trip keeps
    names, spaces, ``<No value>``, SQL NULL and ``%n`` namespaces byte-for-byte.
    Their verified structure lives in ``params`` for validation; authored
    actions without raw text rebuild ``Args`` from ``params``.
    """

    type: str
    target_screen: str | None = None
    screen_id: int | None = None
    screen_name: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    #: Native passthrough payload (``type="native"``).  ``slot``/``args``/
    #: ``signal`` keep the exact ``function`` row text so a DB round-trip does
    #: not lose actions outside the five semantic mappings.
    slot: str | None = None
    args: str | None = None
    signal: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ActionSpec":
        if "type" not in data:
            raise ValueError("ActionSpec missing required field 'type'.")
        return cls(
            type=str(data["type"]).strip(),
            target_screen=(
                str(data["target_screen"]) if data.get("target_screen") is not None else None
            ),
            screen_id=int(data["screen_id"]) if data.get("screen_id") is not None else None,
            screen_name=(
                str(data["screen_name"]) if data.get("screen_name") is not None else None
            ),
            params=dict(data.get("params", {})),
            slot=str(data["slot"]) if data.get("slot") is not None else None,
            args=str(data["args"]) if data.get("args") is not None else None,
            signal=str(data["signal"]) if data.get("signal") is not None else None,
        )


@dataclass(slots=True)
class EventSpec:
    """Trigger + ordered list of actions bound to a widget or a screen."""

    trigger: str = "press"
    actions: list[ActionSpec] = field(default_factory=list)
    #: Raw native ``Signal`` text when ``trigger`` is not one of the mapped
    #: triggers (``press``/``release``/``click``); ``None`` for mapped events.
    signal: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventSpec":
        raw_actions = data.get("actions")
        if raw_actions is None and "type" in data:
            raw_actions = [data]
        if not isinstance(raw_actions, list):
            raise ValueError("EventSpec requires an 'actions' list.")
        return cls(
            trigger=str(data.get("trigger", "press")).strip().lower(),
            actions=[ActionSpec.from_dict(a) for a in raw_actions],
            signal=str(data["signal"]) if data.get("signal") is not None else None,
        )


@dataclass(slots=True)
class WidgetSpec:
    type: str
    x: float
    y: float
    width: float | None = None
    height: float | None = None
    x2: float | None = None
    y2: float | None = None
    name: str | None = None
    text: str | None = None
    variant: str = "default"
    align: str | None = None
    font_size: int | None = None
    bold: bool | None = None
    color: str | None = None
    bg_color: str | None = None
    border_color: str | None = None
    border_width: int | None = None
    border_style: str | None = None
    border_radius: int | None = None
    padding_x: int | None = None
    padding_left: int | None = None
    padding_right: int | None = None
    qss: str | None = None
    max_length: int | None = None
    decimals: int | None = None
    show_date: bool | None = None
    show_time: bool | None = None
    show_weekday: bool | None = None
    date_format: str | None = None
    time_format: str | None = None
    fill_color: str | None = None
    value: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    text_visible: bool | None = None
    orientation: str | None = None
    inverted: bool | None = None
    format: str | None = None
    show_decimal: bool | None = None
    #: Semantic tag binding by project variable name (M1).  The file backend
    #: resolves it to the native ``tagId`` property; ``tag_id`` stays the raw
    #: numeric carrier for exported/clipboard specs.
    tag: str | None = None
    tag_id: int = -1
    #: Optional dynamic visibility rule (``WidgetItemAnimation`` / ``ShapeItemAnimation``):
    #: ``{"tag": "Mode", "min": 1, "max": 1, "inverted": False}`` (or ``tag_id``).
    visibility: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    events: list[EventSpec] = field(default_factory=list)
    navigate_to: str | None = None
    target_screen_id: int | None = None
    target_screen_name: str | None = None
    nav_mode: str | None = None
    open_popup: str | None = None
    popup_x: int = -1
    popup_y: int = -1
    close_popup: str | None = None
    close_all_popups: bool = False
    navigate_back: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WidgetSpec":
        from .schema import validate_widget_dict_keys

        if not isinstance(data, dict):
            raise ValueError(f"WidgetSpec entry must be an object (got {type(data).__name__}).")
        validate_widget_dict_keys(data)
        raw_tag = data.get("tag")
        if raw_tag is not None and not isinstance(raw_tag, str):
            raise ValueError(
                "WidgetSpec 'tag' must be a variable-name string or null "
                f"(got {type(raw_tag).__name__})."
            )
        tag = (raw_tag or "").strip() or None
        if "type" not in data:
            raise ValueError(
                "WidgetSpec missing required field 'type' "
                "(e.g. \"type\": \"text\", \"x\": 32, \"y\": 80, \"width\": 200, \"height\": 36)."
            )
        raw_events = data.get("events") or []
        if not isinstance(raw_events, list):
            raise ValueError("WidgetSpec 'events' must be a list.")
        raw_visibility = data.get("visibility")
        if raw_visibility is not None and not isinstance(raw_visibility, dict):
            raise ValueError(
                "WidgetSpec 'visibility' must be an object or null "
                f"(got {type(raw_visibility).__name__})."
            )
        return cls(
            type=str(data["type"]).strip(),
            x=float(data.get("x", 0.0)),
            y=float(data.get("y", 0.0)),
            width=float(data["width"]) if data.get("width") is not None else None,
            height=float(data["height"]) if data.get("height") is not None else None,
            x2=float(data["x2"]) if data.get("x2") is not None else None,
            y2=float(data["y2"]) if data.get("y2") is not None else None,
            name=str(data["name"]) if data.get("name") is not None else None,
            text=str(data["text"]) if data.get("text") is not None else None,
            variant=str(data.get("variant", "default")),
            align=str(data["align"]) if data.get("align") is not None else None,
            font_size=int(data["font_size"]) if data.get("font_size") is not None else None,
            bold=bool(data["bold"]) if data.get("bold") is not None else None,
            color=str(data["color"]) if data.get("color") is not None else None,
            bg_color=str(data["bg_color"]) if data.get("bg_color") is not None else None,
            border_color=str(data["border_color"]) if data.get("border_color") is not None else None,
            border_width=int(data["border_width"]) if data.get("border_width") is not None else None,
            border_style=(
                str(data["border_style"]).strip().lower()
                if data.get("border_style") is not None
                else None
            ),
            border_radius=(
                int(data["border_radius"]) if data.get("border_radius") is not None else None
            ),
            padding_x=int(data["padding_x"]) if data.get("padding_x") is not None else None,
            padding_left=int(data["padding_left"]) if data.get("padding_left") is not None else None,
            padding_right=int(data["padding_right"]) if data.get("padding_right") is not None else None,
            qss=str(data["qss"]) if data.get("qss") is not None else None,
            max_length=int(data["max_length"]) if data.get("max_length") is not None else None,
            decimals=int(data["decimals"]) if data.get("decimals") is not None else None,
            show_date=bool(data["show_date"]) if data.get("show_date") is not None else None,
            show_time=bool(data["show_time"]) if data.get("show_time") is not None else None,
            show_weekday=bool(data["show_weekday"]) if data.get("show_weekday") is not None else None,
            date_format=str(data["date_format"]) if data.get("date_format") is not None else None,
            time_format=str(data["time_format"]) if data.get("time_format") is not None else None,
            fill_color=str(data["fill_color"]) if data.get("fill_color") is not None else None,
            value=float(data["value"]) if data.get("value") is not None else None,
            min_value=float(data["min_value"]) if data.get("min_value") is not None else None,
            max_value=float(data["max_value"]) if data.get("max_value") is not None else None,
            text_visible=bool(data["text_visible"]) if data.get("text_visible") is not None else None,
            orientation=(
                str(data["orientation"]).strip().lower()
                if data.get("orientation") is not None
                else None
            ),
            inverted=bool(data["inverted"]) if data.get("inverted") is not None else None,
            format=str(data["format"]) if data.get("format") is not None else None,
            show_decimal=bool(data["show_decimal"]) if data.get("show_decimal") is not None else None,
            tag=tag,
            tag_id=int(data.get("tag_id", -1)),
            visibility=dict(raw_visibility) if raw_visibility is not None else None,
            extra=dict(data.get("extra", {})),
            events=[EventSpec.from_dict(ev) for ev in raw_events],
            navigate_to=str(data["navigate_to"]) if data.get("navigate_to") is not None else None,
            target_screen_id=(
                int(data["target_screen_id"]) if data.get("target_screen_id") is not None else None
            ),
            target_screen_name=(
                str(data["target_screen_name"])
                if data.get("target_screen_name") is not None
                else None
            ),
            nav_mode=str(data["nav_mode"]).strip().lower() if data.get("nav_mode") is not None else None,
            open_popup=str(data["open_popup"]) if data.get("open_popup") is not None else None,
            popup_x=int(data.get("popup_x", -1)),
            popup_y=int(data.get("popup_y", -1)),
            close_popup=str(data["close_popup"]) if data.get("close_popup") is not None else None,
            close_all_popups=bool(data.get("close_all_popups", False)),
            navigate_back=bool(data.get("navigate_back", False)),
        )


@dataclass(slots=True)
class GroupSpec:
    """Native ``Group`` logical container (``Screen.ClassName='Group'``).

    ITP stores a Group as an ordinary ``Screen`` row whose ``Data.childIds``
    text lists the member widget ids; it is not a project-tree parent.  The
    DSL carries the membership by widget *name* so a hand-written or
    ``--no-source`` spec can rebuild the row after the compiler allocates the
    real ids.  Children keep the given order: the vendor ``childIds`` order is
    independent of the Z order (Phase 22).

    ``z_value`` is an optional explicit native double.  ``None`` means "use the
    new Group row id", mirroring the compiled widget convention
    ``zValue == Screen.Id``.  ``extra`` round-trips future native keys; the
    ``--no-source`` rebuild currently refuses to interpret any of them and
    reports a warning instead (the opaque ``struct*/vi*/mov*`` semantics are
    not verified).
    """

    name: str
    children: list[str] = field(default_factory=list)
    z_value: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GroupSpec":
        if not isinstance(data, dict):
            raise ValueError(
                f"GroupSpec entry must be an object (got {type(data).__name__})."
            )
        if "name" not in data:
            raise ValueError("GroupSpec missing required field 'name'.")
        name = data["name"]
        if not isinstance(name, str):
            raise ValueError(
                f"GroupSpec 'name' must be a string (got {type(name).__name__})."
            )
        raw_children = data.get("children")
        if not isinstance(raw_children, list):
            raise ValueError("GroupSpec requires a 'children' list.")
        children: list[str] = []
        for index, child in enumerate(raw_children):
            if not isinstance(child, str):
                raise ValueError(
                    f"GroupSpec children[{index}] must be a widget name string "
                    f"(got {type(child).__name__})."
                )
            children.append(child)
        raw_z_value = data.get("z_value")
        z_value: float | None
        if raw_z_value is None:
            z_value = None
        else:
            if isinstance(raw_z_value, bool) or not isinstance(
                raw_z_value, (int, float)
            ):
                raise ValueError(
                    "GroupSpec 'z_value' must be a number or null "
                    f"(got {type(raw_z_value).__name__})."
                )
            z_value = float(raw_z_value)
            if not math.isfinite(z_value):
                raise ValueError(
                    f"GroupSpec 'z_value' is not a finite number: {raw_z_value!r}"
                )
        raw_extra = data.get("extra")
        if raw_extra is None:
            raw_extra = {}
        elif not isinstance(raw_extra, dict):
            raise ValueError(
                "GroupSpec 'extra' must be an object "
                f"(got {type(raw_extra).__name__})."
            )
        return cls(
            name=name,
            children=children,
            z_value=z_value,
            extra=dict(raw_extra),
        )


@dataclass(slots=True)
class ScreenSpec:
    widgets: list[WidgetSpec]
    dsl_version: str = DSL_SCHEMA_VERSION
    project_name: str = ""
    screen_name: str = "AI_Screen"
    bg_color: str | None = None
    theme: str = "industrial_light_blue"
    canvas: CanvasSpec = field(default_factory=CanvasSpec)
    screen_key: str | None = None
    screen_id: int | None = None
    screen_kind: str = "normal"
    templates: list[str] = field(default_factory=list)
    title_enabled: bool = True
    #: Screen-level template visibility (native ``showTemplate``).  Only an
    #: explicit ``False`` is carried: ``True`` and a missing key both mean
    #: "show" in ITP, so the exporter leaves those as ``None`` to avoid
    #: needless byte churn on rebuild.
    show_template: bool | None = None
    #: Popup title (native ``title``) when it differs from ``screen_name``.
    #: ``None`` when missing or when it equals the screen name (ITP's default).
    title: str | None = None
    #: Native screen z-order bounds (``zMaxValue``/``zMinValue`` QVariant
    #: doubles).  ``None`` when the source stream lacks the key; specs exported
    #: before this carrier existed therefore keep the old rebuild behaviour
    #: (no write, minimal stream defaults stay untouched).
    z_max_value: float | None = None
    z_min_value: float | None = None
    #: Popup modality (native ``isModal``).  Popup-only; ``None`` means "not
    #: written by this spec" (older JSON), an explicit bool is written back
    #: verbatim.
    is_modal: bool | None = None
    #: Native per-screen switch animation id (``ScreenAnimation``, QVariant
    #: int).  ``None`` when absent so older specs write nothing.
    screen_animation: int | None = None
    #: Raw hex of the screen-level ``i18nFonts`` QByteArray.  The payload is a
    #: ``QMap<QString, QFont>`` builder structure that the DSL does not model,
    #: so it is carried byte-for-byte instead of decoded into a guessed shape.
    i18n_fonts_hex: str | None = None
    device_canvas: CanvasSpec | None = None
    #: Screen-object events (native ``function.Sender = -1`` rows).  Optional;
    #: older specs without the key parse to an empty list.
    screen_events: list[EventSpec] = field(default_factory=list)
    #: Native ``Group`` logical containers.  Screen-level on purpose: ITP has
    #: no ``group`` widget kind and the clipboard cannot carry one.  Optional;
    #: older specs without the key parse to an empty list and keep their
    #: rebuild behaviour byte-for-byte.
    groups: list[GroupSpec] = field(default_factory=list)

    @property
    def resolved_key(self) -> str:
        return self.screen_key or self.screen_name

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScreenSpec":
        raw_widgets = data.get("widgets")
        if not isinstance(raw_widgets, list):
            raise ValueError("ScreenSpec requires a 'widgets' list.")
        raw_templates = data.get("templates") or []
        if not isinstance(raw_templates, list):
            raise ValueError("ScreenSpec 'templates' must be a list.")
        raw_screen_events = data.get("screen_events") or []
        if not isinstance(raw_screen_events, list):
            raise ValueError("ScreenSpec 'screen_events' must be a list.")
        raw_groups = data.get("groups")
        if raw_groups is None:
            raw_groups = []
        elif not isinstance(raw_groups, list):
            raise ValueError("ScreenSpec 'groups' must be a list.")
        raw_show_template = data.get("show_template")
        if raw_show_template is not None and not isinstance(raw_show_template, bool):
            raise ValueError(
                "ScreenSpec 'show_template' must be a bool or null "
                f"(got {type(raw_show_template).__name__})."
            )
        raw_title = data.get("title")
        if raw_title is not None and not isinstance(raw_title, str):
            raise ValueError(
                "ScreenSpec 'title' must be a string or null "
                f"(got {type(raw_title).__name__})."
            )

        def _optional_float(key: str) -> float | None:
            value = data.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(
                    f"ScreenSpec {key!r} must be a number or null "
                    f"(got {type(value).__name__})."
                )
            try:
                return float(value)
            except (OverflowError, ValueError) as exc:
                raise ValueError(
                    f"ScreenSpec {key!r} is not a finite number: {value!r}"
                ) from exc

        raw_is_modal = data.get("is_modal")
        if raw_is_modal is not None and not isinstance(raw_is_modal, bool):
            raise ValueError(
                "ScreenSpec 'is_modal' must be a bool or null "
                f"(got {type(raw_is_modal).__name__})."
            )
        raw_screen_animation = data.get("screen_animation")
        if raw_screen_animation is not None and (
            isinstance(raw_screen_animation, bool)
            or not isinstance(raw_screen_animation, int)
        ):
            raise ValueError(
                "ScreenSpec 'screen_animation' must be an int or null "
                f"(got {type(raw_screen_animation).__name__})."
            )
        raw_i18n_fonts_hex = data.get("i18n_fonts_hex")
        if raw_i18n_fonts_hex is not None and not isinstance(raw_i18n_fonts_hex, str):
            raise ValueError(
                "ScreenSpec 'i18n_fonts_hex' must be a hex string or null "
                f"(got {type(raw_i18n_fonts_hex).__name__})."
            )
        return cls(
            dsl_version=str(data.get("dsl_version", DSL_SCHEMA_VERSION)),
            project_name=str(data.get("project_name") or ""),
            screen_name=str(data.get("screen_name", "AI_Screen")),
            bg_color=str(data["bg_color"]) if data.get("bg_color") is not None else None,
            theme=str(data.get("theme", "industrial_light_blue")),
            canvas=CanvasSpec.from_dict(data.get("canvas")),
            widgets=[WidgetSpec.from_dict(w) for w in raw_widgets],
            screen_key=str(data["screen_key"]) if data.get("screen_key") is not None else None,
            screen_id=int(data["screen_id"]) if data.get("screen_id") is not None else None,
            screen_kind=str(data.get("screen_kind", "normal")).strip().lower(),
            templates=[str(t) for t in raw_templates],
            title_enabled=bool(data.get("title_enabled", True)),
            show_template=raw_show_template,
            title=raw_title,
            z_max_value=_optional_float("z_max_value"),
            z_min_value=_optional_float("z_min_value"),
            is_modal=raw_is_modal,
            screen_animation=raw_screen_animation,
            i18n_fonts_hex=raw_i18n_fonts_hex,
            device_canvas=(
                CanvasSpec.from_dict(data["device_canvas"])
                if data.get("device_canvas") is not None
                else None
            ),
            screen_events=[EventSpec.from_dict(ev) for ev in raw_screen_events],
            groups=[GroupSpec.from_dict(group) for group in raw_groups],
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ProjectSpec:
    """Multi-screen Canonical HMI Project DSL.

    Normal screens, templates, and popups participate in navigation.  Screen-in-
    screens (ITP FolderId 0) and keyboard screens (FolderId 3) are kept in their
    own collections: ITP creates them in dedicated tree folders and they are not
    navigation/start-screen targets.  Keyboard screens are allowed to be empty;
    normal screens still require content.
    """

    screens: list[ScreenSpec]
    dsl_version: str = DSL_SCHEMA_VERSION
    project_name: str = ""
    theme: str = "industrial_light_blue"
    canvas: CanvasSpec = field(default_factory=CanvasSpec)
    #: Target physical device.  ``device_model`` is the vendor catalog name
    #: (e.g. ``"IT7150E"``); ``device_type`` is the opaque ITP ``DeviceType``
    #: integer stored in ``ScreenList.Id=-1``.  ``is_rotate`` requests the
    #: portrait orientation.  A model alone is validated against the canvas but
    #: does not set ``DeviceType`` unless a registered device template or an
    #: explicit ``device_type`` provides it.
    device_model: str = ""
    device_type: int | None = None
    is_rotate: bool | None = None
    start_screen: str | None = None
    templates: list[ScreenSpec] = field(default_factory=list)
    popups: list[ScreenSpec] = field(default_factory=list)
    screen_in_screens: list[ScreenSpec] = field(default_factory=list)
    keyboards: list[ScreenSpec] = field(default_factory=list)
    #: Engineering data (M1).  Empty lists keep older specs behaving exactly
    #: like before (no ``Connections``/``Tags``/``Alarms`` writes).
    connections: list[ConnectionSpec] = field(default_factory=list)
    tags: list[TagSpec] = field(default_factory=list)
    alarm_classes: list[AlarmClassSpec] = field(default_factory=list)
    alarms: list[AlarmSpec] = field(default_factory=list)
    #: Optional custom image assets copied into ``<out_dir>/images/`` during
    #: offline ``.hmiproj`` rebuild: ``[{"name": "logo.png", "path": "..."}]``
    #: or ``[{"name": "logo.png", "base64": "..."}]``.
    images: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectSpec":
        raw_screens = data.get("screens")
        if not isinstance(raw_screens, list):
            raise ValueError("ProjectSpec requires a 'screens' list.")
        dsl_version = str(data.get("dsl_version", DSL_SCHEMA_VERSION))
        project_name = str(data.get("project_name") or "")
        theme = str(data.get("theme", "industrial_light_blue"))
        raw_canvas = data.get("canvas")
        canvas = CanvasSpec.from_dict(raw_canvas)

        def _parse_group(
            items: list[Any],
            *,
            default_kind: str,
            default_prefix: str,
            default_canvas_dict: dict[str, Any] | None,
            is_popup: bool = False,
        ) -> list[ScreenSpec]:
            out: list[ScreenSpec] = []
            for idx, raw_s in enumerate(items, start=1):
                merged = dict(raw_s)
                merged.setdefault("dsl_version", dsl_version)
                merged.setdefault("project_name", project_name)
                merged.setdefault("theme", theme)
                merged.setdefault("screen_kind", default_kind)
                if "canvas" not in merged and default_canvas_dict is not None:
                    merged["canvas"] = default_canvas_dict
                if is_popup and "device_canvas" not in merged and raw_canvas is not None:
                    merged["device_canvas"] = raw_canvas
                merged.setdefault("screen_name", merged.get("screen_key") or f"{default_prefix}_{idx}")
                out.append(ScreenSpec.from_dict(merged))
            return out

        raw_templates = data.get("templates") or []
        raw_popups = data.get("popups") or []
        raw_screen_in_screens = data.get("screen_in_screens") or []
        raw_keyboards = data.get("keyboards") or []
        if not isinstance(raw_templates, list) or not isinstance(raw_popups, list):
            raise ValueError("ProjectSpec 'templates' and 'popups' must be lists.")
        if not isinstance(raw_screen_in_screens, list) or not isinstance(raw_keyboards, list):
            raise ValueError(
                "ProjectSpec 'screen_in_screens' and 'keyboards' must be lists."
            )

        templates = _parse_group(
            raw_templates,
            default_kind="template",
            default_prefix="Template",
            default_canvas_dict=raw_canvas,
        )
        popups = _parse_group(
            raw_popups,
            default_kind="popup",
            default_prefix="Popup",
            default_canvas_dict={"width": 512.0, "height": 384.0},
            is_popup=True,
        )
        screens = _parse_group(
            raw_screens,
            default_kind="normal",
            default_prefix="Screen",
            default_canvas_dict=raw_canvas,
        )
        screen_in_screens = _parse_group(
            raw_screen_in_screens,
            default_kind="screen_in_screen",
            default_prefix="Embedded",
            default_canvas_dict={"width": 400.0, "height": 480.0},
        )
        keyboards = _parse_group(
            raw_keyboards,
            default_kind="keyboard",
            default_prefix="Keyboard",
            default_canvas_dict=raw_canvas,
        )

        def _parse_engineering(
            key: str, parser: Any
        ) -> list[Any]:
            raw = data.get(key)
            if raw is None:
                return []
            if not isinstance(raw, list):
                raise ValueError(f"ProjectSpec {key!r} must be a list.")
            return [parser(item) for item in raw]

        raw_images = data.get("images")
        if raw_images is None:
            parsed_images: list[dict[str, Any]] = []
        elif isinstance(raw_images, list):
            parsed_images = []
            for idx, item in enumerate(raw_images):
                if not isinstance(item, dict):
                    raise ValueError(f"ProjectSpec images[{idx}] must be an object.")
                parsed_images.append(dict(item))
        else:
            raise ValueError("ProjectSpec 'images' must be a list.")

        raw_alarm_classes = data.get("alarm_classes")
        if raw_alarm_classes is None and "alarmClasses" in data:
            raw_alarm_classes = data.get("alarmClasses")
        if raw_alarm_classes is None:
            parsed_alarm_classes: list[AlarmClassSpec] = []
        elif isinstance(raw_alarm_classes, list):
            parsed_alarm_classes = [AlarmClassSpec.from_dict(item) for item in raw_alarm_classes]
        else:
            raise ValueError("ProjectSpec 'alarm_classes' must be a list.")

        raw_device_type = data.get("device_type")
        if raw_device_type is not None:
            if isinstance(raw_device_type, bool) or not isinstance(raw_device_type, int):
                raise ValueError("ProjectSpec 'device_type' must be an integer ITP DeviceType value.")
            if raw_device_type < 0:
                raise ValueError("ProjectSpec 'device_type' must be a non-negative integer.")
        raw_is_rotate = data.get("is_rotate")
        if raw_is_rotate is not None and not isinstance(raw_is_rotate, bool):
            raise ValueError("ProjectSpec 'is_rotate' must be a boolean.")

        return cls(
            dsl_version=dsl_version,
            project_name=project_name,
            theme=theme,
            canvas=canvas,
            device_model=str(data.get("device_model") or "").strip(),
            device_type=raw_device_type,
            is_rotate=raw_is_rotate,
            start_screen=str(data["start_screen"]) if data.get("start_screen") is not None else None,
            screens=screens,
            templates=templates,
            popups=popups,
            screen_in_screens=screen_in_screens,
            keyboards=keyboards,
            connections=_parse_engineering("connections", ConnectionSpec.from_dict),
            tags=_parse_engineering("tags", TagSpec.from_dict),
            alarm_classes=parsed_alarm_classes,
            alarms=_parse_engineering("alarms", AlarmSpec.from_dict),
            images=parsed_images,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
