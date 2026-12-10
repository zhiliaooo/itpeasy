"""Write project variables into ``Tags`` (M1) and rewrite widget ``tagId``.

Verified column layout (V1R7C03SPC2 baseline):

* ``Tags`` keeps ``Id = -1 ('<Undefined>')`` untouched; new rows start at
  ``MAX(Id)+1 WHERE Id > 0``.
* ``Tags.DataType``: Bit=9, Word/Int16=3, UInt16=4, Int32=5, Float=7,
  Double=8, String=10; ``Length`` is 1/2/4/8 bytes and a String defaults to
  10 bytes (1..256 allowed).
* ``ConnectionId = 0`` with ``Driver = '<Internal tag>'`` for internal tags;
  external tags bind a positive ``Connections.Id`` and store the connection
  driver name.
* Newer editor revisions append ``IsSwapHLByte``/``StructId``/
  ``EnableOperationRecord`` to the tag tables.  :func:`ensure_tag_schema`
  adds those columns when missing (``ALTER TABLE ... INTEGER DEFAULT``), and
  every INSERT is additionally intersected with the deployed column set so a
  different table revision can never fail the statement.

Widget rows store their bound variable as the native ``tagId`` (QVariant int).
:func:`rewrite_widget_tag_id` changes only that property, verifies the whole
stream re-encodes byte-for-byte first, and inserts ``tagId`` at the compiler's
slot when a compiled row does not carry it yet (BitButton/WordButton/
BitIndicator/WordIndicator inherit ``tagId`` from ``AbstractItem`` but the
clipboard catalog does not mark them ``supports_tag_id``).
:func:`insert_widget_properties` splices any missing native property (e.g.
BitButton's ``writeTagMode``/``animated``) in front of the trailing animation
section while keeping every existing byte.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterable

from itpeasy.dsl.models import (
    NUMERIC_TAG_DATA_TYPES,
    TagSpec,
    normalize_tag_data_type,
)
from itpeasy.dsl.plc_addresses import (
    ALL_PLC_DRIVERS,
    PlcAddressError,
    validate_and_normalize_plc_address,
)
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)

from .connections import (
    EngineeringDataError,
    next_positive_id,
    quote_identifier,
    table_columns,
    table_exists,
)

#: QVariant metatype id of a ``tagId`` property (native ``int``).
QVARIANT_INT = 2

#: QVariant metatype id of a native ``bool`` property (e.g. ``animated``).
QVARIANT_BOOL = 1

#: ``(DataType, element byte length)`` verified across the vendor samples.
TAG_DATA_TYPE_CODES: dict[str, tuple[int, int]] = {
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

#: Compatibility columns newer editors union over ``Tags``/``Tags_Array``.
TAG_COMPATIBILITY_COLUMNS: tuple[tuple[str, int], ...] = (
    ("IsSwapHLByte", 0),
    ("StructId", -1),
    ("EnableOperationRecord", 0),
)

DEFAULT_ACQUISITION_CYCLE_ID = 3  # the vendor ``Cycles`` row named ``1s``.

_CYCLE_NAME_PATTERN = re.compile(r"^(?P<value>\d+)(?P<unit>ms|s|sec|min|h)$", re.I)
_CYCLE_UNITS: dict[str, tuple[int, int, int]] = {
    # unit -> (CycleUnit, min CycleTime, max CycleTime)
    "ms": (0, 100, 65_535_000),
    "s": (1, 1, 65_535),
    "sec": (1, 1, 65_535),
    "min": (2, 1, 1_092),
    "h": (3, 1, 18),
}

_TAG_ID_REF_PATTERN = re.compile(r"\(([^()#]+)#(\d+)%1(?=[,)])")


@dataclass(frozen=True, slots=True)
class TagTypeInfo:
    name: str
    code: int
    length: int


def tag_type_info(data_type: str) -> TagTypeInfo:
    canonical = normalize_tag_data_type(data_type)
    if canonical is None:
        supported = ", ".join(sorted(TAG_DATA_TYPE_CODES))
        raise EngineeringDataError(
            f"unsupported tag data_type {data_type!r} (supported: {supported})"
        )
    code, length = TAG_DATA_TYPE_CODES[canonical]
    return TagTypeInfo(name=canonical, code=code, length=length)


def ensure_tag_schema(con: Any) -> None:
    """Add the V2/vendor compatibility columns to the tag tables when missing."""

    for table in ("Tags", "Tags_Array"):
        if not table_exists(con, table):
            continue
        existing = set(table_columns(con, table))
        for name, default in TAG_COMPATIBILITY_COLUMNS:
            if name in existing:
                continue
            con.execute(
                f'ALTER TABLE {quote_identifier(table)} '
                f'ADD COLUMN {quote_identifier(name)} INTEGER DEFAULT({int(default)})'
            )


def _limit_text(value: float | None) -> str:
    if value is None:
        return "<No limit>#0"
    return f"{float(value):g}#1"


def _start_value_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def resolve_cycle_id(con: Any, cycle: str | int | None) -> int:
    """Resolve ``TagSpec.cycle`` to a ``Cycles.Id`` (default 1s = 3).

    Integer values are used as ids.  A name is matched case-insensitively
    against ``Cycles.Name``; a missing name such as ``"500ms"`` is inserted as
    a new ``Cycles`` row so the DSL never needs a second lookup table.
    """

    if cycle is None:
        return DEFAULT_ACQUISITION_CYCLE_ID
    if isinstance(cycle, bool):
        raise EngineeringDataError("tag cycle must be an integer id or a name")
    if isinstance(cycle, int):
        if cycle <= 0:
            raise EngineeringDataError("tag cycle id must be positive")
        return cycle
    name = str(cycle).strip()
    if not name:
        return DEFAULT_ACQUISITION_CYCLE_ID
    if not table_exists(con, "Cycles"):
        raise EngineeringDataError(
            "the project has no 'Cycles' table; use a numeric cycle id"
        )
    row = con.execute(
        'SELECT Id FROM "Cycles" WHERE lower(Name) = lower(?) AND Id > 0',
        (name,),
    ).fetchone()
    if row is not None:
        return int(row[0])
    match = _CYCLE_NAME_PATTERN.fullmatch(name)
    if match is None:
        raise EngineeringDataError(
            f"unknown acquisition cycle {cycle!r} (use a Cycles name such as "
            "'1s'/'100ms' or a numeric Cycles.Id)"
        )
    amount = int(match.group("value"))
    unit_name = match.group("unit").lower()
    unit_code, minimum, maximum = _CYCLE_UNITS[unit_name]
    if not minimum <= amount <= maximum:
        raise EngineeringDataError(
            f"acquisition cycle {cycle!r} is outside the vendor range "
            f"{minimum}..{maximum}"
        )
    cycle_id = next_positive_id(con, "Cycles")
    canonical_name = f"{amount}{'ms' if unit_name == 'ms' else unit_name}"
    columns = set(table_columns(con, "Cycles"))
    values = {
        "Id": cycle_id,
        "CycleTime": amount,
        "CycleUnit": unit_code,
        "Name": canonical_name,
        "Comment": "",
        "SortId": float(cycle_id),
    }
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f'INSERT INTO "Cycles" ({names}) VALUES ({placeholders})',
        tuple(usable.values()),
    )
    return cycle_id


def _connection_info(
    con: Any, connection_ids: dict[str, int] | None
) -> dict[str, tuple[int, str]]:
    if connection_ids is not None:
        drivers = {
            str(name): str(driver or "")
            for name, driver in con.execute(
                'SELECT Name, Driver FROM "Connections" WHERE Id > 0'
            ).fetchall()
        }
        return {
            name: (int(connection_id), drivers.get(name, ""))
            for name, connection_id in connection_ids.items()
        }
    rows = con.execute(
        'SELECT Id, Name, Driver FROM "Connections" WHERE Id > 0'
    ).fetchall()
    return {
        str(name): (int(connection_id), str(driver or ""))
        for connection_id, name, driver in rows
        if name is not None
    }


def tag_row_values(
    con: Any,
    spec: TagSpec,
    *,
    tag_id: int,
    connection_ids: dict[str, int] | None,
    connections: dict[str, tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Build the full ``Tags`` row payload for one variable."""

    info = tag_type_info(spec.data_type)
    if info.name == "String" and spec.length is not None:
        if not 1 <= int(spec.length) <= 256:
            raise EngineeringDataError(
                f"tag {spec.name!r}: String length must be in 1..256 "
                f"(got {spec.length})"
            )
        length = int(spec.length)
    else:
        length = info.length

    is_swap_hl_byte = 0
    if spec.connection:
        resolved = connections if connections is not None else _connection_info(
            con, connection_ids
        )
        if spec.connection not in resolved:
            raise EngineeringDataError(
                f"tag {spec.name!r}: connection {spec.connection!r} is not "
                "declared in the project"
            )
        connection_id, driver = resolved[spec.connection]
        if not spec.address:
            raise EngineeringDataError(
                f"tag {spec.name!r}: external PLC tags require a non-empty 'address'"
            )
        if driver in ALL_PLC_DRIVERS:
            try:
                normalized_addr = validate_and_normalize_plc_address(
                    driver,
                    info.name,
                    spec.address,
                    address_base=int(getattr(spec, "address_base", 10)),
                )
            except PlcAddressError as exc:
                raise EngineeringDataError(f"tag {spec.name!r}: {exc}") from exc
            address = normalized_addr.saved_address
            is_swap_hl_byte = normalized_addr.is_swap_hl_byte
        else:
            address = spec.address
    else:
        connection_id = 0
        driver = "<Internal tag>"
        address = spec.address or "<No address>"

    values = {
        "Id": int(tag_id),
        "Name": spec.name,
        "ConnectionId": connection_id,
        "DataType": info.code,
        "Length": length,
        "ArrayCount": 1,
        "Address": address,
        "AcquisitionCycleId": resolve_cycle_id(con, spec.cycle),
        "AcquisitionMode": 1,
        "DataLogId": -1,
        "LoggingCycleId": DEFAULT_ACQUISITION_CYCLE_ID,
        "LoggingAcquisitionMode": 2,
        "UpperLimit": _limit_text(spec.max_value),
        "UpperLimitAlarm": "0#-1",
        "LowerLimit": _limit_text(spec.min_value),
        "LowerLimitAlarm": "0#-1",
        "LinearScaling": 0,
        "UpperPLCScalingValue": 10,
        "LowerPLCScalingValue": 0,
        "UpperHMIScalingValue": 100,
        "LowerHMIScalingValue": 0,
        "StartValue": _start_value_text(spec.start_value),
        "Retain": 1 if spec.retain else 0,
        "Driver": driver,
        "GroupId": 2,
        "Comment": spec.comment,
        "SortId": float(tag_id),
        "IndexTagId": -1,
        "IsSwapHLByte": is_swap_hl_byte,
        "StructId": -1,
        "EnableOperationRecord": 0,
    }
    return values


def write_tags(
    con: Any,
    tags: Iterable[TagSpec | dict[str, Any]],
    connection_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Insert or update every declared tag; return ``name -> Tags.Id``.

    ``Tags``/``Tags_Array`` compatibility columns are added first when the
    deployed revision lacks them.  Rows are matched by ``Name`` among positive
    ids so a rebuild keeps ids stable.
    """

    if not table_exists(con, "Tags"):
        raise EngineeringDataError("the project has no 'Tags' table")
    ensure_tag_schema(con)
    columns = set(table_columns(con, "Tags"))
    connections = _connection_info(con, connection_ids)

    ids: dict[str, int] = {}
    for item in tags:
        spec = TagSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, TagSpec):
            raise EngineeringDataError(
                f"tag spec must be TagSpec or dict (got {type(item).__name__})"
            )
        if spec.name in ids:
            raise EngineeringDataError(f"duplicate tag name {spec.name!r}")
        row = con.execute(
            'SELECT Id FROM "Tags" WHERE Name = ? AND Id > 0', (spec.name,)
        ).fetchone()
        if row is not None:
            tag_id = int(row[0])
            values = tag_row_values(
                con,
                spec,
                tag_id=tag_id,
                connection_ids=connection_ids,
                connections=connections,
            )
            usable = {
                key: value
                for key, value in values.items()
                if key in columns and key != "Id"
            }
            assignments = ", ".join(
                f"{quote_identifier(key)} = ?" for key in usable
            )
            con.execute(
                f'UPDATE "Tags" SET {assignments} WHERE Id = ?',
                tuple(usable.values()) + (tag_id,),
            )
        else:
            tag_id = next_positive_id(con, "Tags")
            values = tag_row_values(
                con,
                spec,
                tag_id=tag_id,
                connection_ids=connection_ids,
                connections=connections,
            )
            usable = {key: value for key, value in values.items() if key in columns}
            names = ", ".join(quote_identifier(key) for key in usable)
            placeholders = ", ".join("?" for _ in usable)
            con.execute(
                f'INSERT INTO "Tags" ({names}) VALUES ({placeholders})',
                tuple(usable.values()),
            )
        ids[spec.name] = tag_id
    return ids


def tag_catalog(con: Any) -> dict[str, dict[str, Any]]:
    """Return ``name -> {id, data_type, connection_id, address}`` for tags."""

    if not table_exists(con, "Tags"):
        return {}
    return {
        str(name): {
            "id": int(row_id),
            "data_type": int(data_type),
            "connection_id": int(connection_id or 0),
            "address": address,
        }
        for row_id, name, connection_id, data_type, address in con.execute(
            'SELECT Id, Name, ConnectionId, DataType, Address FROM "Tags" WHERE Id > 0'
        ).fetchall()
        if name is not None
    }


def numeric_tag_types() -> frozenset[str]:
    """Canonical names of numeric tag types (valid for analog alarms)."""

    return frozenset(NUMERIC_TAG_DATA_TYPES)


def _animation_section_index(properties: Iterable[WidgetProperty]) -> int | None:
    """Return the index of the trailing ``*Animation`` section marker."""

    return next(
        (
            index
            for index, prop in enumerate(properties)
            if prop.key == "section"
            and isinstance(prop.value, str)
            and prop.value.endswith("Animation")
        ),
        None,
    )


def _ordered_insert_index(
    properties: list[WidgetProperty], limit: int, position: str
) -> int:
    """Map an insertion position to an index in ``properties[:limit]``.

    ``before_animation`` inserts right in front of the trailing animation
    section (or at the end when the row has none).  ``tag_id`` mirrors the
    clipboard compiler's order -- ``... text, tagId, statusData/fillStyle ...``
    -- falling back to the geometry envelope when the row has no ``text``.
    """

    if position == "before_animation":
        return limit
    if position == "tag_id":
        for anchor in (
            "text",
            "pos",
            "geometry",
            "rect",
            "line",
            "transform",
            "objectName",
        ):
            for index, prop in enumerate(properties[:limit]):
                if prop.key == anchor:
                    return index + 1
        return limit
    raise EngineeringDataError(
        f"unknown widget property insertion position {position!r}"
    )


def insert_widget_properties(
    blob: bytes,
    properties: Iterable[WidgetProperty],
    *,
    position: str = "before_animation",
    qt_major: int = 4,
) -> bytes:
    """Insert native properties into a widget stream without moving old bytes.

    Every existing property is re-encoded on its own and compared
    byte-for-byte against ``blob`` first, so the original segments are only
    split at the requested slot and re-joined around the new fragment.  This
    keeps the non-destructive invariant of the patch engine: only the target
    widget's ``Screen.Data`` changes, and only by the inserted keys.
    """

    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise EngineeringDataError("insert_widget_properties: blob must be bytes")
    additions = list(properties)
    if not additions:
        return bytes(blob)
    data = bytes(blob)
    props = parse_property_stream(data, qt_major=qt_major)
    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in props]
    if b"".join(pieces) != data:
        raise EngineeringDataError(
            "widget property stream is not byte-exact; refusing to insert properties"
        )
    animation_index = _animation_section_index(props)
    limit = animation_index if animation_index is not None else len(props)
    index = _ordered_insert_index(props, limit, position)
    fragment = encode_property_stream(additions, qt_major=qt_major)
    return b"".join(pieces[:index]) + fragment + b"".join(pieces[index:])


def rewrite_widget_tag_id(
    blob: bytes,
    tag_id: int,
    *,
    qt_major: int = 4,
) -> bytes:
    """Return ``blob`` with only the widget's ``tagId`` property changed.

    The existing property stream is re-encoded property by property and
    compared byte-for-byte against the original first, so every other byte is
    preserved.  When the row has no ``tagId`` yet it is inserted at the
    compiler's ``tagId`` slot (after ``text`` and before the animation
    section) as a native ``int`` property.
    """

    if isinstance(tag_id, bool) or not isinstance(tag_id, int):
        raise EngineeringDataError(f"tag_id must be an integer (got {tag_id!r})")
    props = parse_property_stream(blob, qt_major=qt_major)
    pieces = [encode_property_stream([prop], qt_major=qt_major) for prop in props]
    if b"".join(pieces) != blob:
        raise EngineeringDataError(
            "widget property stream is not byte-exact; refusing to rewrite tagId"
        )
    index = next((i for i, prop in enumerate(props) if prop.key == "tagId"), None)
    if index is None:
        return insert_widget_properties(
            blob,
            [
                WidgetProperty(
                    key="tagId", qtype=QVARIANT_INT, is_null=0, value=int(tag_id)
                )
            ],
            position="tag_id",
            qt_major=qt_major,
        )
    original = props[index]
    if original.qtype != QVARIANT_INT:
        raise EngineeringDataError(
            f"'tagId' has unexpected qtype {original.qtype}; refusing to rewrite"
        )
    try:
        current = int(original.value)
    except (TypeError, ValueError) as exc:
        raise EngineeringDataError(
            f"'tagId' is not an integer: {original.value!r}"
        ) from exc
    if current == int(tag_id):
        return blob
    replacement = WidgetProperty(
        key=original.key, qtype=original.qtype, is_null=0, value=int(tag_id)
    )
    new_piece = encode_property_stream([replacement], qt_major=qt_major)
    if len(new_piece) != len(pieces[index]):
        raise EngineeringDataError("tagId re-encode changed the property size")
    new_pieces = list(pieces)
    new_pieces[index] = new_piece
    for position, (before, after) in enumerate(zip(pieces, new_pieces)):
        if position != index and before != after:
            raise EngineeringDataError("unmodified property changed during re-encode")
    return b"".join(new_pieces)


def rewrite_tag_refs_in_text(text: str, tag_ids: dict[str, int]) -> str:
    """Rewrite ``(name#id%1...)`` tag references to the declared ids.

    Only the ``%1`` (``Tags.Id``) namespace is touched; screen (%2), widget
    (%6), alarm-group (%7) and publish (%10) references stay verbatim.
    """

    if not isinstance(text, str) or not tag_ids:
        return text

    def _replace(match: re.Match[str]) -> str:
        raw_name = match.group(1)
        name = raw_name if raw_name in tag_ids else raw_name.strip()
        new_id = tag_ids.get(name)
        if new_id is None:
            return match.group(0)
        return f"({raw_name}#{int(new_id)}%1"

    return _TAG_ID_REF_PATTERN.sub(_replace, text)


__all__ = [
    "DEFAULT_ACQUISITION_CYCLE_ID",
    "QVARIANT_BOOL",
    "QVARIANT_INT",
    "TAG_COMPATIBILITY_COLUMNS",
    "TAG_DATA_TYPE_CODES",
    "TagTypeInfo",
    "ensure_tag_schema",
    "insert_widget_properties",
    "numeric_tag_types",
    "resolve_cycle_id",
    "rewrite_tag_refs_in_text",
    "rewrite_widget_tag_id",
    "tag_catalog",
    "tag_row_values",
    "tag_type_info",
    "write_tags",
]