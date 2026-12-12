"""Write discrete and analog alarms into ``DiscreteAlarms``/``AnalogAlarms``.

Verified V1R7C03SPC2 column sets (from ``PRAGMA table_info`` on the installed
``examples/button/button.hmiproj``):

* ``AnalogAlarms``: Id, Text, Number, Class, TriggerTag, LimitValue,
  TriggerMode, HysteresisMode, Hysteresis, HysteresisInPercent, Delay,
  Infotext, AlarmGroup, Acknowledgment, DataType, SortId.
* ``DiscreteAlarms``: Id, Text, Number, Class, TriggerTag, TriggerBit,
  Infotext, AlarmGroup, HMIAckTag, HMIAckBit, PLCAckTag, PLCAckBit,
  ConnectionId, Acknowledgment, DataType, SortId, TriggerMode.

Semantics confirmed by the vendor projects and the reference alarm tooling:

* ``TriggerMode`` for analog rows is ``0`` = ``<`` (low limit) and ``1`` = ``>``
  (high limit); ``LimitValue`` is ``<number>#1`` for a constant threshold
  (``#0`` = no limit, ``#2`` = tag reference).
* ``Class`` 1/2/3 map to the built-in ``AlarmClasses`` rows
  Errors/Warnings/System.  ``DataType`` repeats the bound tag's ``DataType``.
* Editor-saved projects keep the alarm text in the ``i18n`` table
  (``ClassName``/``RefId``/``propName``), while the ``Text`` column may carry
  the ``<i18n>`` XML.  Both are written here so the runtime list is populated
  without opening the project in ITP first.

Rows are rewritten from the spec: positive rows of both alarm tables are
removed before insertion (the rebuild treats the DSL as the project source of
truth), system/reference rows are untouched, and columns are intersected with
the deployed revision so a different bottom-plate schema never fails SQL.
"""

from __future__ import annotations

from typing import Any, Iterable
import re
import xml.sax.saxutils as saxutils

from itpeasy.dsl.models import (
    ALARM_CLASS_NAMES,
    AlarmClassSpec,
    AlarmSpec,
    normalize_alarm_kind,
)

from .connections import (
    EngineeringDataError,
    next_positive_id,
    quote_identifier,
    table_columns,
    table_exists,
)
from .tags import tag_catalog

#: Built-in ``AlarmClasses`` ids written by the vendor baseline.
BUILTIN_ALARM_CLASS_IDS: dict[str, int] = {
    "errors": 1,
    "warnings": 2,
    "system": 3,
}

#: DSL field -> ``AlarmClasses`` DB column name (columns contain spaces).
ALARM_CLASS_COLUMN_MAP: dict[str, str] = {
    "c_color": "C color",
    "cd_color": "CD color",
    "ca_color": "CA color",
    "cda_color": "CDA color",
    "c_text": "C text",
    "d_text": "D text",
    "a_text": "A text",
}

#: Numeric tag ``Tags.DataType`` codes (Int8..Double = 1..8).
_NUMERIC_TAG_TYPE_CODES: frozenset[int] = frozenset({1, 2, 3, 4, 5, 6, 7, 8})
#: 16-bit integer tag ``Tags.DataType`` codes (Word/Int16=3, UInt16=4).
_ACK_16BIT_TAG_TYPE_CODES: frozenset[int] = frozenset({3, 4})

_I18N_XML_TEXT_RE = re.compile(
    r"<text\b[^>]*\blang\s*=\s*['\"]([^'\"]+)['\"][^>]*>(.*?)</text>",
    re.S,
)

#: Analog ``limit_mode`` -> ``TriggerMode`` (0 = "<", 1 = ">").
ANALOG_TRIGGER_MODES: dict[str, int] = {"low": 0, "high": 1}


def i18n_text(text: str) -> str:
    """Return the vendor ``<i18n>`` XML payload used by alarm Text columns."""

    escaped = saxutils.escape(str(text))
    return (
        "<i18n>\n"
        "    <text lang='i18n_1'>%s</text>\n"
        "    <text lang='i18n_2'>%s</text>\n"
        "    <text lang='i18n_3'>%s</text>\n"
        "</i18n>\n" % (escaped, escaped, escaped)
    )


def alarm_class_id(con: Any, class_name: str) -> int:
    """Resolve ``AlarmSpec.alarm_class`` to an ``AlarmClasses.Id``."""

    if table_exists(con, "AlarmClasses"):
        row = con.execute(
            'SELECT Id FROM "AlarmClasses" WHERE lower(Name) = lower(?)',
            (class_name,),
        ).fetchone()
        if row is not None:
            return int(row[0])
    builtin = BUILTIN_ALARM_CLASS_IDS.get(class_name.strip().lower())
    if builtin is not None:
        return builtin
    raise EngineeringDataError(
        f"alarm class {class_name!r} is not a built-in Errors/Warnings/System class"
    )


def _tag_info_map(con: Any, tag_ids: dict[str, int] | None) -> dict[str, dict[str, Any]]:
    catalog = tag_catalog(con, include_aliases=True)
    if tag_ids is None:
        return catalog
    missing = [name for name in tag_ids if name not in catalog]
    if missing:
        raise EngineeringDataError(
            "tags were not written before alarms: " + ", ".join(sorted(missing))
        )
    return catalog


def _i18n_write(
    con: Any,
    class_name: str,
    ref_id: int,
    prop_name: str,
    text: str,
    *,
    zh_only: bool = False,
) -> None:
    """Upsert one ``i18n`` row (the runtime source for alarm text)."""

    if not table_exists(con, "i18n"):
        return
    con.execute(
        'DELETE FROM "i18n" WHERE ClassName = ? AND RefId = ? AND propName = ?',
        (class_name, str(int(ref_id)), prop_name),
    )
    columns = set(table_columns(con, "i18n"))
    row_id = next_positive_id(con, "i18n")
    values = {
        "Id": row_id,
        "ClassName": class_name,
        "RefId": str(int(ref_id)),
        "propName": prop_name,
        "i18n_1": None if zh_only else text,
        "i18n_2": text,
        "i18n_3": None if zh_only else text,
    }
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f'INSERT INTO "i18n" ({names}) VALUES ({placeholders})',
        tuple(usable.values()),
    )


def _insert_row(
    con: Any, table: str, values: dict[str, Any], columns: set[str]
) -> None:
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f"INSERT INTO {quote_identifier(table)} ({names}) VALUES ({placeholders})",
        tuple(usable.values()),
    )


def _require(con: Any, table: str) -> set[str]:
    if not table_exists(con, table):
        raise EngineeringDataError(f"the project has no {table!r} table")
    return set(table_columns(con, table))


def _extract_i18n_xml_text(raw: Any, fallback: str) -> str:
    if raw is None:
        return fallback
    text = str(raw).strip()
    if not text:
        return fallback
    matches = _I18N_XML_TEXT_RE.findall(text)
    if not matches:
        return text
    by_lang = {lang: saxutils.unescape(body) for lang, body in matches}
    for lang in ("i18n_2", "i18n_1", "i18n_3"):
        if by_lang.get(lang):
            return by_lang[lang]
    return fallback


def sync_alarm_class_i18n(con: Any) -> int:
    """Ensure every ``AlarmClasses`` row has a ``DisplayName`` row in ``i18n``.

    ITP's runtime alarm table reads class labels from ``i18n`` rather than
    parsing ``AlarmClasses.DisplayName`` XML on the fly.  Base templates ship
    without ``ClassName='AlarmClasses'`` rows, leaving the runtime class
    column blank unless seeded here.
    """

    if not table_exists(con, "AlarmClasses") or not table_exists(con, "i18n"):
        return 0
    columns = set(table_columns(con, "AlarmClasses"))
    if "DisplayName" not in columns:
        return 0
    rows = con.execute(
        'SELECT Id, Name, DisplayName FROM "AlarmClasses" WHERE Id > 0 ORDER BY Id'
    ).fetchall()
    seeded = 0
    for row_id, name, disp in rows:
        exists = con.execute(
            'SELECT 1 FROM "i18n" WHERE ClassName = ? AND RefId = ? AND propName = ?',
            ("AlarmClasses", str(int(row_id)), "DisplayName"),
        ).fetchone()
        if exists is not None:
            continue
        label = _extract_i18n_xml_text(disp, str(name or ""))
        if label:
            _i18n_write(con, "AlarmClasses", int(row_id), "DisplayName", label)
            seeded += 1
    return seeded


def write_alarm_classes(
    con: Any,
    alarm_classes: Iterable[AlarmClassSpec | dict[str, Any]],
) -> list[int]:
    """Update built-in ``AlarmClasses`` rows (Errors/Warnings/System).

    Customizes ``DisplayName``, ``Acknowledgment``, 4-state colors
    (``C color`` / ``CD color`` / ``CA color`` / ``CDA color``), and 3-state
    texts (``C text`` / ``D text`` / ``A text``), then syncs ``i18n``.
    """

    columns = _require(con, "AlarmClasses")
    updated: list[int] = []
    seen: set[str] = set()
    builtin_lower = {name.lower() for name in ALARM_CLASS_NAMES}

    for item in alarm_classes:
        try:
            spec = AlarmClassSpec.from_dict(item) if isinstance(item, dict) else item
        except ValueError as exc:
            raise EngineeringDataError(str(exc)) from exc
        if not isinstance(spec, AlarmClassSpec):
            raise EngineeringDataError(
                f"alarm class spec must be AlarmClassSpec or dict (got {type(item).__name__})"
            )
        key = spec.name.strip().lower()
        if key not in builtin_lower:
            raise EngineeringDataError(
                f"alarm class {spec.name!r} is not a built-in Errors/Warnings/System class"
            )
        if key in seen:
            raise EngineeringDataError(f"duplicate alarm class {spec.name!r}")
        seen.add(key)

        row_id = alarm_class_id(con, spec.name)
        updates: dict[str, Any] = {}
        if spec.display_name is not None and "DisplayName" in columns:
            updates["DisplayName"] = i18n_text(spec.display_name)
        if spec.acknowledgment is not None and "Acknowledgment" in columns:
            updates["Acknowledgment"] = 1 if spec.acknowledgment else 0
        for field_name, col_name in ALARM_CLASS_COLUMN_MAP.items():
            val = getattr(spec, field_name)
            if val is not None and col_name in columns:
                updates[col_name] = val

        if updates:
            assignments = ", ".join(f"{quote_identifier(col)} = ?" for col in updates)
            con.execute(
                f'UPDATE "AlarmClasses" SET {assignments} WHERE Id = ?',
                (*updates.values(), row_id),
            )
        if spec.display_name is not None:
            _i18n_write(con, "AlarmClasses", row_id, "DisplayName", spec.display_name)
        updated.append(row_id)

    sync_alarm_class_i18n(con)
    return updated


def write_alarms(
    con: Any,
    alarms: Iterable[AlarmSpec | dict[str, Any]],
    tag_ids: dict[str, int] | None = None,
    *,
    alarm_classes: Iterable[AlarmClassSpec | dict[str, Any]] | None = None,
) -> list[tuple[str, int]]:
    """Rewrite every declared alarm; return ``[(kind, row_id), ...]``.

    Calls must run after :func:`tags.write_tags` so ``TriggerTag`` can point at
    the real ``Tags.Id``.  ``tag_ids`` is the name -> id map returned by that
    writer (used as a guard; the full tag catalog is always re-read for types
    and connection ids).
    """

    if alarm_classes is not None:
        write_alarm_classes(con, alarm_classes)
    else:
        sync_alarm_class_i18n(con)

    analog_columns = _require(con, "AnalogAlarms")
    discrete_columns = _require(con, "DiscreteAlarms")
    tag_map = _tag_info_map(con, tag_ids)
    con.execute('DELETE FROM "AnalogAlarms" WHERE Id > 0')
    con.execute('DELETE FROM "DiscreteAlarms" WHERE Id > 0')

    written: list[tuple[str, int]] = []
    seen_numbers: dict[str, set[int]] = {"analog": set(), "discrete": set()}

    for item in alarms:
        try:
            spec = AlarmSpec.from_dict(item) if isinstance(item, dict) else item
        except ValueError as exc:
            raise EngineeringDataError(str(exc)) from exc
        if not isinstance(spec, AlarmSpec):
            raise EngineeringDataError(
                f"alarm spec must be AlarmSpec or dict (got {type(item).__name__})"
            )
        kind = normalize_alarm_kind(spec.kind)
        if kind is None:
            raise EngineeringDataError(
                f"alarm {spec.text!r}: unsupported kind {spec.kind!r}"
            )
        tag = tag_map.get(spec.tag)
        if tag is None:
            raise EngineeringDataError(
                f"alarm {spec.text!r} references undeclared tag {spec.tag!r}"
            )
        tag_type = int(tag["data_type"])
        hmi_ack_tag_id = -1
        hmi_ack_bit_val = -1
        plc_ack_tag_id = -1
        plc_ack_bit_val = -1
        limit_value_expr = ""

        # DataType ids: Int8=1, UInt8=2, Word/Int16=3, UInt16=4, Int32=5,
        # UInt32=6, Float=7, Double=8, Bit=9, String=10.
        if kind == "discrete":
            if spec.limit_tag is not None:
                raise EngineeringDataError(
                    f"discrete alarm {spec.text!r} does not support 'limit_tag'"
                )
            if tag_type == 10:
                raise EngineeringDataError(
                    f"discrete alarm {spec.text!r} cannot bind String tag {spec.tag!r}"
                )
            if tag_type == 9 and int(spec.trigger_bit) != 0:
                raise EngineeringDataError(
                    f"discrete alarm {spec.text!r}: Bit tag {spec.tag!r} only "
                    "supports trigger_bit 0"
                )
            if not 0 <= int(spec.trigger_bit) <= 15:
                raise EngineeringDataError(
                    f"discrete alarm {spec.text!r}: trigger_bit must be in 0..15"
                )
            for pair_name, ack_tag_name, ack_bit in (
                ("hmi_ack", spec.hmi_ack_tag, spec.hmi_ack_bit),
                ("plc_ack", spec.plc_ack_tag, spec.plc_ack_bit),
            ):
                if (ack_tag_name is None) != (ack_bit is None):
                    raise EngineeringDataError(
                        f"discrete alarm {spec.text!r}: {pair_name}_tag and {pair_name}_bit must be specified together"
                    )
                if ack_tag_name is None:
                    continue
                if int(tag["connection_id"]) <= 0:
                    raise EngineeringDataError(
                        f"discrete alarm {spec.text!r}: {pair_name}_tag requires an external PLC trigger tag"
                    )
                ack_info = tag_map.get(ack_tag_name)
                if ack_info is None:
                    raise EngineeringDataError(
                        f"discrete alarm {spec.text!r} references undeclared {pair_name}_tag {ack_tag_name!r}"
                    )
                ack_dtype = int(ack_info["data_type"])
                if ack_dtype not in _ACK_16BIT_TAG_TYPE_CODES:
                    raise EngineeringDataError(
                        f"discrete alarm {spec.text!r}: {pair_name}_tag {ack_tag_name!r} "
                        f"must be a 16-bit integer tag (DataType={ack_dtype})"
                    )
                if isinstance(ack_bit, bool) or not isinstance(ack_bit, int) or not 0 <= ack_bit <= 15:
                    raise EngineeringDataError(
                        f"discrete alarm {spec.text!r}: {pair_name}_bit must be in 0..15"
                    )
                if pair_name == "plc_ack":
                    if ack_tag_name != spec.tag:
                        raise EngineeringDataError(
                            f"discrete alarm {spec.text!r}: plc_ack_tag must match trigger tag {spec.tag!r}"
                        )
                    if ack_bit == int(spec.trigger_bit):
                        raise EngineeringDataError(
                            f"discrete alarm {spec.text!r}: plc_ack_bit must differ from trigger_bit"
                        )
                    plc_ack_tag_id = int(ack_info["id"])
                    plc_ack_bit_val = int(ack_bit)
                else:
                    hmi_ack_tag_id = int(ack_info["id"])
                    hmi_ack_bit_val = int(ack_bit)
            numbers = seen_numbers["discrete"]
        else:
            if any(
                x is not None
                for x in (spec.hmi_ack_tag, spec.hmi_ack_bit, spec.plc_ack_tag, spec.plc_ack_bit)
            ):
                raise EngineeringDataError(
                    f"analog alarm {spec.text!r} does not support hmi_ack_tag/plc_ack_tag"
                )
            if tag_type not in _NUMERIC_TAG_TYPE_CODES:
                raise EngineeringDataError(
                    f"analog alarm {spec.text!r} needs a numeric tag; "
                    f"{spec.tag!r} has DataType={tag_type}"
                )
            if spec.limit is not None and spec.limit_tag is not None:
                raise EngineeringDataError(
                    f"analog alarm {spec.text!r} cannot specify both 'limit' and 'limit_tag'"
                )
            if spec.limit_tag is not None:
                limit_info = tag_map.get(spec.limit_tag)
                if limit_info is None:
                    raise EngineeringDataError(
                        f"analog alarm {spec.text!r} references undeclared limit_tag {spec.limit_tag!r}"
                    )
                limit_dtype = int(limit_info["data_type"])
                if limit_dtype not in _NUMERIC_TAG_TYPE_CODES:
                    raise EngineeringDataError(
                        f"analog alarm {spec.text!r}: limit_tag {spec.limit_tag!r} "
                        f"must be numeric (DataType={limit_dtype})"
                    )
                limit_value_expr = f"{int(limit_info['id'])}#2"
            elif spec.limit is not None:
                limit_value_expr = f"{float(spec.limit):g}#1"
            else:
                raise EngineeringDataError(
                    f"analog alarm {spec.text!r} requires a constant 'limit' or variable 'limit_tag'"
                )
            if spec.limit_mode not in ANALOG_TRIGGER_MODES:
                raise EngineeringDataError(
                    f"analog alarm {spec.text!r}: limit_mode must be 'high' or 'low'"
                )
            numbers = seen_numbers["analog"]

        number = int(spec.number) if spec.number is not None else None
        if number is None:
            number = 1
            while number in numbers:
                number += 1
        if number in numbers:
            raise EngineeringDataError(
                f"alarm {spec.text!r}: duplicate alarm number {number} in {kind} alarms"
            )
        numbers.add(number)

        class_id = alarm_class_id(con, spec.alarm_class)
        message = i18n_text(spec.text)
        acknowledgment = 1 if spec.acknowledgment else 0

        if kind == "analog":
            row_id = next_positive_id(con, "AnalogAlarms")
            values = {
                "Id": row_id,
                "Text": message,
                "Number": number,
                "Class": class_id,
                "TriggerTag": int(tag["id"]),
                "LimitValue": limit_value_expr,
                "TriggerMode": ANALOG_TRIGGER_MODES[spec.limit_mode],
                "HysteresisMode": 0,
                "Hysteresis": 0,
                "HysteresisInPercent": 0,
                "Delay": int(spec.delay),
                "Infotext": i18n_text(spec.info_text) if spec.info_text else "",
                "AlarmGroup": -1,
                "Acknowledgment": acknowledgment,
                "DataType": tag_type,
                "SortId": float(row_id),
            }
            _insert_row(con, "AnalogAlarms", values, analog_columns)
            _i18n_write(con, "AnalogAlarms", row_id, "Text", spec.text)
            if spec.info_text:
                _i18n_write(
                    con, "AnalogAlarms", row_id, "Infotext", spec.info_text,
                    zh_only=True,
                )
            written.append(("analog", row_id))
        else:
            row_id = next_positive_id(con, "DiscreteAlarms")
            connection_id = int(tag["connection_id"])
            values = {
                "Id": row_id,
                "Text": message,
                "Number": number,
                "Class": class_id,
                "TriggerTag": int(tag["id"]),
                "TriggerBit": int(spec.trigger_bit),
                "Infotext": i18n_text(spec.info_text) if spec.info_text else "",
                "AlarmGroup": -1,
                "HMIAckTag": hmi_ack_tag_id,
                "HMIAckBit": hmi_ack_bit_val,
                "PLCAckTag": plc_ack_tag_id,
                "PLCAckBit": plc_ack_bit_val,
                "ConnectionId": connection_id if connection_id > 0 else -1,
                "Acknowledgment": acknowledgment,
                "DataType": tag_type,
                "SortId": float(row_id),
                "TriggerMode": int(spec.trigger_mode),
            }
            _insert_row(con, "DiscreteAlarms", values, discrete_columns)
            _i18n_write(con, "DiscreteAlarms", row_id, "Text", spec.text)
            if spec.info_text:
                _i18n_write(
                    con, "DiscreteAlarms", row_id, "Infotext", spec.info_text,
                    zh_only=True,
                )
            written.append(("discrete", row_id))

    return written


__all__ = [
    "ALARM_CLASS_COLUMN_MAP",
    "ANALOG_TRIGGER_MODES",
    "BUILTIN_ALARM_CLASS_IDS",
    "alarm_class_id",
    "i18n_text",
    "sync_alarm_class_i18n",
    "write_alarm_classes",
    "write_alarms",
]