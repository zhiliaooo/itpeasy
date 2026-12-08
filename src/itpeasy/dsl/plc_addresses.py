"""Per-driver PLC register address validation, normalization & driver metadata (18 drivers).

This module lives in ``itpeasy.dsl`` and uses Python standard library only so
that the DSL validator, CSV/JSON point-table importer, and offline ``.hmiproj``
file backend share one single source of truth without violating layer boundaries.

Evidence base (InoTouchPad V1R7C03SPC2):
  * Vendor ``UnifiedDevices/BlockAddressSpace/inovance_predefinition.xml``
  * Editor-saved ``.hmiproj`` connection/tag rows across all 18 verified drivers
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

# ---------------------------------------------------------------------------
# Canonical vendor driver names (18 verified drivers: 13 Ethernet + 5 Serial)
# ---------------------------------------------------------------------------

MODBUS_TCP = "MODBUS TCP/IP"
MODBUS_SERIAL = "MODBUS"
MODBUS_RTU_BASE1 = "MODBUS RTU Base1"

INOVANCE_H5U_TCP = "Inovance H5uTcp"
INOVANCE_EASY_TCP = "Inovance EasyTcp"
INOVANCE_AM600_TCP = "Inovance Am600Tcp"
INOVANCE_H3U_MODBUS_TCP = "Inovance H3uModbusTcp"
INOVANCE_H5U_QLINK_TCP = "Inovance H5uQlinkTcp"
INOVANCE_H2U = "Inovance H2u"
INOVANCE_H5U_QLINK = "Inovance H5uQlink"

SIEMENS_S7_1200 = "Siemens S7-1200(ETHERNET)"
SIEMENS_S7_200_SMART = "Siemens S7-200 SMART(ETHERNET)"

OMRON_FINS_TCP = "Omron FINS TCP"

MITSUBISHI_FX3U = "Mitsubishi FX3U"
MITSUBISHI_FX5U_BIN = "Mitsubishi FX5U-ETHERNET(Binary)"
MITSUBISHI_FX5U_ASCII = "Mitsubishi FX5U-ETHERNET(ASCII)"
MITSUBISHI_MELSEC_QL_BIN = r"Mitsubishi MelSec-Q\L(Binary)"
MITSUBISHI_MELSEC_QL_ASCII = r"Mitsubishi MelSec-Q\L(ASCII)"

#: Ethernet drivers that use the 11-property ``plc_profiles`` blob layout.
PLC_PROFILE_ETHERNET_DRIVERS: frozenset[str] = frozenset(
    {
        INOVANCE_H5U_TCP,
        INOVANCE_EASY_TCP,
        INOVANCE_H5U_QLINK_TCP,
        SIEMENS_S7_1200,
        SIEMENS_S7_200_SMART,
        OMRON_FINS_TCP,
        MITSUBISHI_FX5U_BIN,
        MITSUBISHI_FX5U_ASCII,
        MITSUBISHI_MELSEC_QL_BIN,
        MITSUBISHI_MELSEC_QL_ASCII,
    }
)

#: Ethernet drivers that use the 8-property Modbus-style TCP blob layout.
MODBUS_STYLE_TCP_DRIVERS: frozenset[str] = frozenset(
    {
        MODBUS_TCP,
        INOVANCE_AM600_TCP,
        INOVANCE_H3U_MODBUS_TCP,
    }
)

#: All 13 verified Ethernet PLC drivers.
ETHERNET_DRIVERS: frozenset[str] = PLC_PROFILE_ETHERNET_DRIVERS | MODBUS_STYLE_TCP_DRIVERS

#: All 5 verified Serial (RS232/RS485) PLC drivers.
SERIAL_DRIVERS: frozenset[str] = frozenset(
    {
        MODBUS_SERIAL,
        MODBUS_RTU_BASE1,
        INOVANCE_H2U,
        INOVANCE_H5U_QLINK,
        MITSUBISHI_FX3U,
    }
)

#: All 18 verified vendor PLC drivers.
ALL_PLC_DRIVERS: frozenset[str] = ETHERNET_DRIVERS | SERIAL_DRIVERS

#: Max ``readCount`` / ``writeCount`` override per driver (default upper bound is 120).
DRIVER_MAX_BATCH_COUNT: dict[str, int] = {
    OMRON_FINS_TCP: 246,
}

#: Drivers whose ``X``/``Y`` indices support octal ``address_base=8``.
OCTAL_XY_DRIVERS: frozenset[str] = frozenset(
    {
        INOVANCE_EASY_TCP,
        INOVANCE_H5U_TCP,
        INOVANCE_H5U_QLINK_TCP,
        INOVANCE_H5U_QLINK,
        INOVANCE_H2U,
        INOVANCE_H3U_MODBUS_TCP,
        MITSUBISHI_FX3U,
        MITSUBISHI_FX5U_BIN,
        MITSUBISHI_FX5U_ASCII,
    }
)

#: Tag scalar type -> ``(Tags.DataType code, default byte length)``.
PLC_TAG_TYPE_CODES: dict[str, tuple[int, int]] = {
    "Int8": (1, 1),
    "UInt8": (2, 1),
    "Word": (3, 2),
    "Int16": (3, 2),
    "UInt16": (4, 2),
    "Int32": (5, 4),
    "UInt32": (6, 4),
    "Float": (7, 4),
    "Double": (8, 8),
    "Bit": (9, 1),
    "String": (10, 10),
}

_S7_WORD_TYPES: dict[str, int] = {"Word": -1, "Int16": -1, "UInt16": -1, "String": -1}
_S7_DWORD_TYPES: dict[str, int] = {"Int32": -1, "UInt32": -1, "Float": -1, "Double": 0}
_S7_SMART_DWORD_TYPES: dict[str, int] = {"Int32": -1, "UInt32": -1, "Float": -1}
_S7_BYTE_TYPES: dict[str, int] = {"Int8": 0, "UInt8": 0}
_EASY_WORD_TYPES: dict[str, int] = {
    "Word": -1,
    "Int16": -1,
    "UInt16": -1,
    "Int32": -1,
    "UInt32": -1,
    "Float": -1,
    "String": -1,
}
_FINS_WORD_TYPES: dict[str, int] = {
    "Word": -1,
    "Int16": -1,
    "UInt16": -1,
    "Int32": -1,
    "UInt32": -1,
    "Float": -1,
    "Double": 0,
    "String": -1,
}
_MITSUBISHI_WORD_TYPES: dict[str, int] = {
    "Word": -1,
    "Int16": -1,
    "UInt16": -1,
    "Int32": -1,
    "UInt32": -1,
    "Float": -1,
    "String": -1,
}
_MITSUBISHI_DWORD_TYPES: dict[str, int] = {"Int32": -1, "UInt32": -1}

#: Verified ``(region -> {tag_type: IsSwapHLByte})`` table for the 10 Ethernet PLC profiles.
PLC_PROFILE_ADDRESS_TYPES: dict[str, dict[str, dict[str, int]]] = {
    SIEMENS_S7_1200: {
        "DBn.": {"Bit": 0},
        "DBn": dict(_S7_BYTE_TYPES),
        "DBWn": dict(_S7_WORD_TYPES),
        "DBDn": dict(_S7_DWORD_TYPES),
        "I.": {"Bit": 0},
        "Q.": {"Bit": 0},
        "M.": {"Bit": 0},
        "I": dict(_S7_BYTE_TYPES),
        "Q": dict(_S7_BYTE_TYPES),
        "M": dict(_S7_BYTE_TYPES),
        "IW": dict(_S7_WORD_TYPES),
        "QW": dict(_S7_WORD_TYPES),
        "MW": dict(_S7_WORD_TYPES),
        "ID": dict(_S7_DWORD_TYPES),
        "QD": dict(_S7_DWORD_TYPES),
        "MD": dict(_S7_DWORD_TYPES),
    },
    SIEMENS_S7_200_SMART: {
        "I.": {"Bit": 0},
        "Q.": {"Bit": -1},
        "M.": {"Bit": -1},
        "V.": {"Bit": -1},
        "I": dict(_S7_BYTE_TYPES),
        "Q": dict(_S7_BYTE_TYPES),
        "M": dict(_S7_BYTE_TYPES),
        "V": dict(_S7_BYTE_TYPES),
        "IW": dict(_S7_WORD_TYPES),
        "QW": dict(_S7_WORD_TYPES),
        "MW": dict(_S7_WORD_TYPES),
        "VW": dict(_S7_WORD_TYPES),
        "ID": dict(_S7_SMART_DWORD_TYPES),
        "QD": dict(_S7_SMART_DWORD_TYPES),
        "MD": dict(_S7_SMART_DWORD_TYPES),
        "VD": dict(_S7_SMART_DWORD_TYPES),
    },
    INOVANCE_EASY_TCP: {
        "D": dict(_EASY_WORD_TYPES),
        "R": dict(_EASY_WORD_TYPES),
        "W": dict(_EASY_WORD_TYPES),
        "UW": dict(_EASY_WORD_TYPES),
        "D.": {"Bit": 0},
        "R.": {"Bit": 0},
        "W.": {"Bit": 0},
        "S": {"Bit": 0},
        "X": {"Bit": 0},
        "Y": {"Bit": 0},
        "M": {"Bit": 0},
        "B": {"Bit": 0},
    },
    OMRON_FINS_TCP: {
        "D.": {"Bit": -1},
        "W.": {"Bit": -1},
        "CIO.": {"Bit": -1},
        "C.": {"Bit": -1},
        "H.": {"Bit": -1},
        "A.": {"Bit": -1},
        "T.": {"Bit": -1},
        "D": dict(_FINS_WORD_TYPES),
        "W": dict(_FINS_WORD_TYPES),
        "CIO": dict(_FINS_WORD_TYPES),
        "C": dict(_FINS_WORD_TYPES),
        "H": dict(_FINS_WORD_TYPES),
        "A": dict(_FINS_WORD_TYPES),
        "T": dict(_FINS_WORD_TYPES),
        "C_Flag": {"Bit": 0},
        "T_Flag": {"Bit": 0},
    },
    INOVANCE_H5U_TCP: {
        "D": dict(_EASY_WORD_TYPES),
        "R": dict(_EASY_WORD_TYPES),
        "W": dict(_EASY_WORD_TYPES),
        "UW": dict(_EASY_WORD_TYPES),
        "D.": {"Bit": 0},
        "R.": {"Bit": 0},
        "W.": {"Bit": 0},
        "X": {"Bit": 0},
        "Y": {"Bit": 0},
        "S": {"Bit": 0},
        "M": {"Bit": 0},
        "B": {"Bit": 0},
        "UB": {"Bit": 0},
    },
    INOVANCE_H5U_QLINK_TCP: {
        "D": dict(_EASY_WORD_TYPES),
        "R": dict(_EASY_WORD_TYPES),
        "D.": {"Bit": 0},
        "R.": {"Bit": 0},
        "X": {"Bit": 0},
        "Y": {"Bit": 0},
        "S": {"Bit": 0},
        "M": {"Bit": 0},
        "B": {"Bit": 0},
    },
    MITSUBISHI_FX5U_BIN: {
        **{
            area: {"Bit": 0}
            for area in (
                "X",
                "Y",
                "M",
                "L",
                "F",
                "B",
                "SB",
                "S",
                "SM",
                "TS",
                "TC",
                "STS",
                "STC",
                "CS",
                "CC",
                "LCS",
                "LCC",
            )
        },
        **{
            area: dict(_MITSUBISHI_WORD_TYPES)
            for area in ("D", "SD", "R", "W", "SW", "CN", "STN", "TN", "Z")
        },
        **{
            area + ".": {"Bit": 0}
            for area in ("D", "SD", "R", "W", "SW", "CN", "STN", "TN", "Z")
        },
        "LCN": dict(_MITSUBISHI_DWORD_TYPES),
        "LZ": dict(_MITSUBISHI_DWORD_TYPES),
    },
    MITSUBISHI_MELSEC_QL_BIN: {
        **{
            area: {"Bit": 0}
            for area in (
                "X",
                "Y",
                "M",
                "L",
                "F",
                "V",
                "B",
                "TS",
                "TC",
                "SS",
                "SC",
                "CS",
                "CC",
                "SB",
                "S",
                "DX",
                "DY",
                "SM",
            )
        },
        **{
            area: dict(_MITSUBISHI_WORD_TYPES)
            for area in ("SD", "D", "W", "TN", "SN", "CN", "SW", "Z", "R", "ZR")
        },
        **{
            area + ".": {"Bit": 0}
            for area in ("SD", "D", "W", "TN", "SN", "CN", "SW", "Z", "R", "ZR")
        },
    },
}
PLC_PROFILE_ADDRESS_TYPES[MITSUBISHI_FX5U_ASCII] = PLC_PROFILE_ADDRESS_TYPES[
    MITSUBISHI_FX5U_BIN
]
PLC_PROFILE_ADDRESS_TYPES[MITSUBISHI_MELSEC_QL_ASCII] = PLC_PROFILE_ADDRESS_TYPES[
    MITSUBISHI_MELSEC_QL_BIN
]

_LEGACY_DRIVER_TAG_TYPES: dict[str, frozenset[str]] = {
    MODBUS_TCP: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "Double", "String"}),
    MODBUS_SERIAL: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "Double", "String"}),
    MODBUS_RTU_BASE1: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "Double", "String"}),
    INOVANCE_H5U_QLINK: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "String"}),
    MITSUBISHI_FX3U: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "UInt32", "Float", "String"}),
    INOVANCE_H2U: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "String"}),
    INOVANCE_H3U_MODBUS_TCP: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "String"}),
    INOVANCE_AM600_TCP: frozenset({"Bit", "Word", "Int16", "UInt16", "Int32", "Float", "Double", "String"}),
}

_MODBUS_BIT_AREA_RE = re.compile(r"^(0x|1x)\s*(\d{1,5})$", re.IGNORECASE)
_MODBUS_WORD_AREA_RE = re.compile(r"^(3x|4x|5x|6x)\s*(\d{1,5})(?:\.(\d{1,2}))?$", re.IGNORECASE)
_INOVANCE_H_BIT_RE = re.compile(r"^(X|Y|S|M|SM|T|C)\s*(\d{1,5})$", re.IGNORECASE)
_INOVANCE_H_WORD_RE = re.compile(r"^(D|R|SD|T|C)\s*(\d{1,5})(?:\.(\d{1,2}))?$", re.IGNORECASE)
_AM600_BIT_RE = re.compile(r"^(QX|IX|MX|Q|I)\s*(\d{1,6})\.([0-7])$", re.IGNORECASE)
_AM600_SIMPLE_BIT_RE = re.compile(r"^(SM)\s*(\d{1,5})$", re.IGNORECASE)
_AM600_WORD_RE = re.compile(
    r"^(QW|IW|MW|SD|QD|ID|MD)\s*(\d{1,5})(?:\.(\d{1,2}))?$", re.IGNORECASE
)
_DB_BIT_RE = re.compile(r"^DB([0-9]{1,5})(?:\.DBX|\s+)([0-9]{1,5})\.([0-7])$", re.IGNORECASE)
_DB_BYTE_RE = re.compile(r"^(?:DB([0-9]{1,5})\.DBB|DB([0-9]{1,5})\s+)([0-9]{1,5})$", re.IGNORECASE)
_DB_WORD_RE = re.compile(r"^(?:DB([0-9]{1,5})\.DBW|DBW([0-9]{1,5})\s+)([0-9]{1,5})$", re.IGNORECASE)
_DB_DWORD_RE = re.compile(r"^(?:DB([0-9]{1,5})\.DBD|DBD([0-9]{1,5})\s+)([0-9]{1,5})$", re.IGNORECASE)
_GENERIC_PLC_ADDR_RE = re.compile(r"^([A-Za-z_]+)\s*([0-9]{1,9})(?:\.([0-9]{1,2}))?$")


@dataclass(frozen=True, slots=True)
class NormalizedPlcAddress:
    """Validated and normalized PLC register address ready for ``Tags`` storage."""

    driver: str
    data_type: str
    saved_address: str
    is_swap_hl_byte: int = 0
    is_input_only: bool = False


class PlcAddressError(ValueError):
    """Raised when a PLC register address does not match its driver rules."""


def is_input_only_address(driver: str, address: str) -> bool:
    """Return True when ``address`` targets a read-only PLC input register area."""
    addr = (address or "").strip()
    upper = addr.upper()
    if driver in (SIEMENS_S7_1200, SIEMENS_S7_200_SMART):
        return upper.startswith(("I ", "IW ", "ID "))
    if driver in (
        INOVANCE_EASY_TCP,
        INOVANCE_H5U_TCP,
        INOVANCE_H5U_QLINK_TCP,
        MITSUBISHI_FX5U_BIN,
        MITSUBISHI_FX5U_ASCII,
        INOVANCE_H2U,
        INOVANCE_H3U_MODBUS_TCP,
        INOVANCE_H5U_QLINK,
        MITSUBISHI_FX3U,
    ):
        return upper.startswith("X ")
    if driver in (MITSUBISHI_MELSEC_QL_BIN, MITSUBISHI_MELSEC_QL_ASCII):
        return upper.startswith(("X ", "DX "))
    if driver in (MODBUS_TCP, MODBUS_SERIAL, MODBUS_RTU_BASE1):
        return addr.lower().startswith(("1x ", "3x "))
    if driver == INOVANCE_AM600_TCP:
        return upper.startswith(("I ", "IX ", "IB ", "IW ", "ID "))
    return False


def _validate_plc_profile_address(
    driver: str,
    data_type: str,
    address: str,
    *,
    address_base: int = 10,
) -> NormalizedPlcAddress:
    addr = address.strip()
    if address_base == 8:
        octal = (
            re.fullmatch(r"([XYxy])\s*([0-7]{1,5})", addr)
            if driver in OCTAL_XY_DRIVERS
            else None
        )
        if not octal:
            raise PlcAddressError(
                f"octal address_base=8 is supported only for X/Y octal addresses on "
                f"Easy/H5U/FX5U drivers (got {address!r} on {driver!r})"
            )
        addr = f"{octal.group(1).upper()} {int(octal.group(2), 8)}"

    db_bit = _DB_BIT_RE.fullmatch(addr) if driver == SIEMENS_S7_1200 else None
    db_byte = _DB_BYTE_RE.fullmatch(addr) if driver == SIEMENS_S7_1200 else None
    db_word = _DB_WORD_RE.fullmatch(addr) if driver == SIEMENS_S7_1200 else None
    db_dword = _DB_DWORD_RE.fullmatch(addr) if driver == SIEMENS_S7_1200 else None

    if db_bit and int(db_bit.group(1)) > 0:
        region = "DBn."
        saved = f"DB{int(db_bit.group(1))} {int(db_bit.group(2))}.{db_bit.group(3)}"
    elif db_word and int(db_word.group(1) or db_word.group(2)) > 0:
        region = "DBWn"
        saved = f"DBW{int(db_word.group(1) or db_word.group(2))} {int(db_word.group(3))}"
    elif db_dword and int(db_dword.group(1) or db_dword.group(2)) > 0:
        region = "DBDn"
        saved = f"DBD{int(db_dword.group(1) or db_dword.group(2))} {int(db_dword.group(3))}"
    elif db_byte and int(db_byte.group(1) or db_byte.group(2)) > 0:
        region = "DBn"
        saved = f"DB{int(db_byte.group(1) or db_byte.group(2))} {int(db_byte.group(3))}"
    else:
        match = _GENERIC_PLC_ADDR_RE.fullmatch(addr)
        bit_max = 7 if driver in (SIEMENS_S7_1200, SIEMENS_S7_200_SMART) else 15
        if not match or (match.group(3) is not None and int(match.group(3)) > bit_max):
            raise PlcAddressError(
                f"invalid PLC address {address!r} for {driver!r}"
            )
        raw_area = match.group(1)
        if raw_area.lower() == "c_flag":
            area_name = "C_Flag"
        elif raw_area.lower() == "t_flag":
            area_name = "T_Flag"
        else:
            area_name = raw_area.upper()
        region = area_name + ("." if match.group(3) is not None else "")
        saved = f"{area_name} {int(match.group(2))}"
        if match.group(3) is not None:
            saved += f".{int(match.group(3))}"

    swaps = PLC_PROFILE_ADDRESS_TYPES[driver].get(region, {})
    if data_type not in swaps:
        supported_regions = ", ".join(sorted(PLC_PROFILE_ADDRESS_TYPES[driver]))
        raise PlcAddressError(
            f"unsupported address/type combination on {driver!r}: {address!r} / {data_type} "
            f"(region {region!r}; supported regions: {supported_regions})"
        )
    return NormalizedPlcAddress(
        driver=driver,
        data_type=data_type,
        saved_address=saved,
        is_swap_hl_byte=int(swaps[data_type]),
        is_input_only=is_input_only_address(driver, saved),
    )


def _validate_legacy_driver_address(
    driver: str,
    data_type: str,
    address: str,
    *,
    address_base: int = 10,
) -> NormalizedPlcAddress:
    allowed_types = _LEGACY_DRIVER_TAG_TYPES[driver]
    if data_type not in allowed_types:
        raise PlcAddressError(
            f"tag type {data_type!r} is not supported on {driver!r} "
            f"(supported: {', '.join(sorted(allowed_types))})"
        )
    addr = address.strip()
    if address_base == 8:
        octal = (
            re.fullmatch(r"([XYxy])\s*([0-7]{1,5})", addr)
            if driver in OCTAL_XY_DRIVERS
            else None
        )
        if not octal:
            raise PlcAddressError(
                f"octal address_base=8 is supported only for X/Y octal addresses "
                f"(got {address!r} on {driver!r})"
            )
        addr = f"{octal.group(1).upper()} {int(octal.group(2), 8)}"

    if driver in (MODBUS_TCP, MODBUS_SERIAL, MODBUS_RTU_BASE1):
        base1 = driver == MODBUS_RTU_BASE1
        lo_addr, hi_addr = (1, 65536) if base1 else (0, 65535)
        mb = _MODBUS_BIT_AREA_RE.fullmatch(addr)
        if mb:
            area = mb.group(1).lower()
            idx = int(mb.group(2))
            if data_type != "Bit":
                raise PlcAddressError(
                    f"{area} area only supports Bit tags on {driver!r}, got {data_type} ({address!r})"
                )
            if not lo_addr <= idx <= hi_addr:
                raise PlcAddressError(
                    f"address {address!r} exceeds documented {lo_addr}..{hi_addr} range on {driver!r}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        mw = _MODBUS_WORD_AREA_RE.fullmatch(addr)
        if mw:
            area = mw.group(1).lower()
            idx = int(mw.group(2))
            bit_s = mw.group(3)
            if not lo_addr <= idx <= hi_addr:
                raise PlcAddressError(
                    f"address {address!r} exceeds documented {lo_addr}..{hi_addr} range on {driver!r}"
                )
            if bit_s is not None:
                bit_idx = int(bit_s)
                if data_type != "Bit" or area == "5x" or bit_idx > 15:
                    raise PlcAddressError(
                        f"address {address!r} is an invalid bit-offset form for {data_type} on {driver!r}"
                    )
                saved = f"{area} {idx}.{bit_idx}"
                return NormalizedPlcAddress(
                    driver=driver,
                    data_type=data_type,
                    saved_address=saved,
                    is_input_only=is_input_only_address(driver, saved),
                )
            if data_type == "Bit":
                if area == "5x":
                    raise PlcAddressError(f"5x area does not support Bit tags ({address!r})")
                raise PlcAddressError(
                    f"Bit tag on {area} requires '{area} N.b' (b=0..15) or '0x/1x N', got {address!r}"
                )
            if area == "5x" and data_type not in ("Int32", "Float", "Double"):
                raise PlcAddressError(
                    f"5x area requires Int32/Float/Double on {driver!r}, got {data_type}"
                )
            if area == "6x" and data_type not in ("Word", "Int16", "UInt16"):
                raise PlcAddressError(
                    f"6x area requires Word/Int16/UInt16 on {driver!r}, got {data_type}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        hint = ""
        if re.fullmatch(r"[0134]\d{4,5}", addr):
            prefix = {"0": "0x", "1": "1x", "3": "3x", "4": "4x"}[addr[0]]
            offset = int(addr[1:])
            hint = f" (hint: InoTouchPad uses area prefix syntax like '{prefix} {offset}', not '{addr}')"
        raise PlcAddressError(
            f"invalid Modbus address {address!r} for {driver!r}: expected "
            f"'0x/1x N' (Bit), '3x/4x N[.b]', '5x N', or '6x N[.b]'{hint}"
        )

    if driver == INOVANCE_H5U_QLINK:
        m_bit = re.fullmatch(r"^(X|Y|S|M|B)\s*(\d{1,5})$", addr, re.IGNORECASE)
        if m_bit:
            area, idx = m_bit.group(1).upper(), int(m_bit.group(2))
            limits = {"X": 1023, "Y": 1023, "S": 4095, "M": 7999, "B": 32767}
            if data_type != "Bit":
                raise PlcAddressError(
                    f"{area} area only supports Bit tags on {driver!r}, got {data_type}"
                )
            if idx > limits[area]:
                raise PlcAddressError(
                    f"address {address!r} exceeds {area} 0..{limits[area]} range on {driver!r}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        m_word = re.fullmatch(r"^(D|R)\s*(\d{1,5})(?:\.(\d{1,2}))?$", addr, re.IGNORECASE)
        if m_word:
            area, idx, bit_s = m_word.group(1).upper(), int(m_word.group(2)), m_word.group(3)
            limit = 7999 if area == "D" else 32767
            if idx > limit:
                raise PlcAddressError(
                    f"address {address!r} exceeds {area} 0..{limit} range on {driver!r}"
                )
            if bit_s is not None:
                bit_idx = int(bit_s)
                if data_type != "Bit" or bit_idx > 15:
                    raise PlcAddressError(
                        f"address {address!r} invalid bit offset for {driver!r} {data_type}"
                    )
                saved = f"{area} {idx}.{bit_idx}"
                return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=saved)
            if data_type == "Bit":
                raise PlcAddressError(
                    f"Bit tag on {area} requires '{area} N.b' (b=0..15), got {address!r}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=saved)
        raise PlcAddressError(
            f"invalid address {address!r} for {driver!r} (supported: X/Y/S/M/B, D/R)"
        )

    if driver == MITSUBISHI_FX3U:
        m_bit = re.fullmatch(r"^(X|Y|S|M|SM|T|C)\s*(\d{1,5})$", addr, re.IGNORECASE)
        if m_bit:
            area, idx = m_bit.group(1).upper(), int(m_bit.group(2))
            limits = {
                "X": (0, 500),
                "Y": (0, 500),
                "S": (0, 4095),
                "M": (0, 7999),
                "SM": (8000, 9999),
                "T": (0, 511),
                "C": (0, 255),
            }
            lo, hi = limits[area]
            if data_type != "Bit":
                raise PlcAddressError(
                    f"{area} area only supports Bit tags on {driver!r}, got {data_type}"
                )
            if not lo <= idx <= hi:
                raise PlcAddressError(
                    f"address {address!r} exceeds {area} {lo}..{hi} range on {driver!r}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        m_dw = re.fullmatch(r"^(CV2)\s*(\d{1,5})$", addr, re.IGNORECASE)
        if m_dw:
            idx = int(m_dw.group(2))
            if data_type not in ("Int32", "UInt32"):
                raise PlcAddressError(
                    f"CV2 area only supports Int32/UInt32 on {driver!r}, got {data_type}"
                )
            if not 200 <= idx <= 255:
                raise PlcAddressError(
                    f"address {address!r} exceeds CV2 200..255 range on {driver!r}"
                )
            return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=f"CV2 {idx}")
        m_word = re.fullmatch(
            r"^(TV|D|SD|CV|R|Z)\s*(\d{1,5})(?:\.(\d{1,2}))?$", addr, re.IGNORECASE
        )
        if m_word:
            area, idx, bit_s = m_word.group(1).upper(), int(m_word.group(2)), m_word.group(3)
            limits = {
                "TV": (0, 511),
                "D": (0, 7999),
                "SD": (8000, 8511),
                "CV": (0, 199),
                "R": (0, 32767),
                "Z": (0, 7),
            }
            lo, hi = limits[area]
            if not lo <= idx <= hi:
                raise PlcAddressError(
                    f"address {address!r} exceeds {area} {lo}..{hi} range on {driver!r}"
                )
            if bit_s is not None:
                bit_idx = int(bit_s)
                if data_type != "Bit" or bit_idx > 15:
                    raise PlcAddressError(
                        f"address {address!r} invalid bit offset for {driver!r} {data_type}"
                    )
                return NormalizedPlcAddress(
                    driver=driver, data_type=data_type, saved_address=f"{area} {idx}.{bit_idx}"
                )
            if data_type == "Bit":
                raise PlcAddressError(
                    f"Bit tag on {area} requires '{area} N.b' (b=0..15), got {address!r}"
                )
            return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=f"{area} {idx}")
        raise PlcAddressError(
            f"invalid address {address!r} for {driver!r} "
            "(supported: X/Y/S/M/SM/T/C, TV/D/SD/CV/CV2/R/Z)"
        )

    if driver in (INOVANCE_H2U, INOVANCE_H3U_MODBUS_TCP):
        is_h3u = driver == INOVANCE_H3U_MODBUS_TCP
        hb = _INOVANCE_H_BIT_RE.fullmatch(addr)
        if hb:
            area, idx = hb.group(1).upper(), int(hb.group(2))
            if area == "SM" and not is_h3u:
                raise PlcAddressError(
                    f"SM area is only supported on {INOVANCE_H3U_MODBUS_TCP!r}, got {address!r}"
                )
            if data_type == "Bit":
                if idx > 65535:
                    raise PlcAddressError(
                        f"address {address!r} exceeds documented 0..65535 range on {driver!r}"
                    )
                saved = f"{area} {idx}"
                return NormalizedPlcAddress(
                    driver=driver,
                    data_type=data_type,
                    saved_address=saved,
                    is_input_only=is_input_only_address(driver, saved),
                )
            if area not in ("T", "C"):
                raise PlcAddressError(
                    f"{area} area only supports Bit tags on {driver!r}, got {data_type} ({address!r})"
                )
        hw = _INOVANCE_H_WORD_RE.fullmatch(addr)
        if hw:
            area, idx, bit_s = hw.group(1).upper(), int(hw.group(2)), hw.group(3)
            if area in ("R", "SD") and not is_h3u:
                raise PlcAddressError(
                    f"{area} area is only supported on {INOVANCE_H3U_MODBUS_TCP!r}, got {address!r}"
                )
            if idx > 65535:
                raise PlcAddressError(
                    f"address {address!r} exceeds documented 0..65535 range on {driver!r}"
                )
            if bit_s is not None:
                bit_idx = int(bit_s)
                if data_type != "Bit" or bit_idx > 15:
                    raise PlcAddressError(
                        f"address {address!r} invalid bit offset for {driver!r} {data_type}"
                    )
                return NormalizedPlcAddress(
                    driver=driver, data_type=data_type, saved_address=f"{area} {idx}.{bit_idx}"
                )
            if data_type == "Bit":
                raise PlcAddressError(
                    f"Bit tag on {driver!r} word area needs '{area} N.b' (e.g. 'D 1.0'), got {address!r}"
                )
            return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=f"{area} {idx}")
        raise PlcAddressError(
            f"invalid address {address!r} for {driver!r} "
            f"(supported: D/T/C{'/R/SD' if is_h3u else ''}, X/Y/S/M{'/SM' if is_h3u else ''})"
        )

    if driver == INOVANCE_AM600_TCP:
        ab = _AM600_BIT_RE.fullmatch(addr)
        if ab:
            area, idx, bit_idx = ab.group(1).upper(), int(ab.group(2)), int(ab.group(3))
            if data_type != "Bit":
                raise PlcAddressError(
                    f"bit address {address!r} requires Bit tag on {driver!r}, got {data_type}"
                )
            if idx > 131071:
                raise PlcAddressError(f"address {address!r} exceeds Am600 byte limit (0..131071)")
            saved = f"{area} {idx}.{bit_idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        asb = _AM600_SIMPLE_BIT_RE.fullmatch(addr)
        if asb:
            idx = int(asb.group(2))
            if data_type != "Bit":
                raise PlcAddressError(f"SM area requires Bit tag on {driver!r}, got {data_type}")
            if idx > 7999:
                raise PlcAddressError(f"address {address!r} exceeds SM 0..7999 range on {driver!r}")
            return NormalizedPlcAddress(driver=driver, data_type=data_type, saved_address=f"SM {idx}")
        aw = _AM600_WORD_RE.fullmatch(addr)
        if aw:
            area, idx, bit_s = aw.group(1).upper(), int(aw.group(2)), aw.group(3)
            if idx > 65535:
                raise PlcAddressError(f"address {address!r} exceeds Am600 register limit (0..65535)")
            if bit_s is not None:
                bit_idx = int(bit_s)
                if data_type != "Bit" or area not in ("MW", "SD") or bit_idx > 15:
                    raise PlcAddressError(
                        f"address {address!r} invalid bit address for {driver!r}"
                    )
                return NormalizedPlcAddress(
                    driver=driver, data_type=data_type, saved_address=f"{area} {idx}.{bit_idx}"
                )
            if data_type == "Bit":
                raise PlcAddressError(
                    f"Bit tag on {driver!r} requires QX/IX/MX byte.bit, SM N, or MW/SD N.b, got {address!r}"
                )
            if area in ("QW", "IW") and data_type not in ("Word", "Int16", "UInt16"):
                raise PlcAddressError(
                    f"{area} only supports 16-bit integer types on {driver!r}, got {data_type}"
                )
            if area in ("QD", "ID") and data_type not in ("Int32", "Float", "Double"):
                raise PlcAddressError(
                    f"{area} only supports Int32/Float/Double on {driver!r}, got {data_type}"
                )
            if area == "MD" and data_type not in ("Int32", "Float", "Double", "String"):
                raise PlcAddressError(
                    f"MD only supports Int32/Float/Double/String on {driver!r}, got {data_type}"
                )
            saved = f"{area} {idx}"
            return NormalizedPlcAddress(
                driver=driver,
                data_type=data_type,
                saved_address=saved,
                is_input_only=is_input_only_address(driver, saved),
            )
        raise PlcAddressError(
            f"invalid address {address!r} for {driver!r} "
            "(supported: QX/IX/MX byte.bit, SM N, QW/IW/MW/SD/QD/ID/MD N)"
        )

    raise PlcAddressError(f"unsupported PLC driver {driver!r}")


def validate_and_normalize_plc_address(
    driver: str,
    data_type: str,
    address: str,
    *,
    address_base: int = 10,
) -> NormalizedPlcAddress:
    """Validate and normalize one external PLC tag address for ``driver``.

    Raises :class:`PlcAddressError` with a concrete remediation hint when the
    address area, numeric bounds, bit index, or tag type is invalid for the
    target vendor driver.
    """
    if not isinstance(driver, str) or driver not in ALL_PLC_DRIVERS:
        raise PlcAddressError(f"unsupported PLC driver {driver!r}")
    if not isinstance(address, str) or not address.strip():
        raise PlcAddressError(f"PLC address for {driver!r} must be a non-empty string")
    if isinstance(address_base, bool) or address_base not in (8, 10):
        raise PlcAddressError(f"address_base must be 8 or 10 (got {address_base!r})")
    if driver in PLC_PROFILE_ADDRESS_TYPES:
        return _validate_plc_profile_address(
            driver, data_type, address, address_base=address_base
        )
    return _validate_legacy_driver_address(
        driver, data_type, address, address_base=address_base
    )


def max_batch_count_for_driver(driver: str) -> int:
    """Return the documented upper bound for ``readCount`` / ``writeCount``."""
    return int(DRIVER_MAX_BATCH_COUNT.get(driver, 120))


__all__ = [
    "ALL_PLC_DRIVERS",
    "DRIVER_MAX_BATCH_COUNT",
    "ETHERNET_DRIVERS",
    "INOVANCE_AM600_TCP",
    "INOVANCE_EASY_TCP",
    "INOVANCE_H2U",
    "INOVANCE_H3U_MODBUS_TCP",
    "INOVANCE_H5U_QLINK",
    "INOVANCE_H5U_QLINK_TCP",
    "INOVANCE_H5U_TCP",
    "MITSUBISHI_FX3U",
    "MITSUBISHI_FX5U_ASCII",
    "MITSUBISHI_FX5U_BIN",
    "MITSUBISHI_MELSEC_QL_ASCII",
    "MITSUBISHI_MELSEC_QL_BIN",
    "MODBUS_RTU_BASE1",
    "MODBUS_SERIAL",
    "MODBUS_STYLE_TCP_DRIVERS",
    "MODBUS_TCP",
    "NormalizedPlcAddress",
    "OCTAL_XY_DRIVERS",
    "OMRON_FINS_TCP",
    "PLC_PROFILE_ADDRESS_TYPES",
    "PLC_PROFILE_ETHERNET_DRIVERS",
    "PLC_TAG_TYPE_CODES",
    "PlcAddressError",
    "SERIAL_DRIVERS",
    "SIEMENS_S7_1200",
    "SIEMENS_S7_200_SMART",
    "is_input_only_address",
    "max_batch_count_for_driver",
    "validate_and_normalize_plc_address",
]
