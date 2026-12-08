"""MQTT publish / subscribe persistence for encrypted ``.hmiproj`` projects.

Vendor evidence (``V1R7C03SPC2``, local ``examples/`` projects):

* The broker configuration is a single ``PublishList`` row with ``Id = -1`` and
  ``Name = NULL``; ``Topic`` holds the ``<MQTTServer ...>...</MQTTServer>`` XML.
* Positive ``PublishList`` rows own ``PublishEntry`` rows via ``ParentId``.
  ``PublishEntry.TagName`` names a ``Tags`` row and ``TagId`` stores its
  ``Tags.Id`` (``-1`` means unbound, never written by this module).
* ``SubscribeList`` / ``SubscribeEntry`` mirror publish with subscription QoS.
* ``IOTPublishList`` / ``IOTPublishEntry`` are the industrial-IoT variant; its
  entries additionally carry ``Unit`` / ``Description`` / ``DisplayFormat``.
* Two table revisions are deployed and must both work:

  - ``button.hmiproj`` (modern): list tables have ``SortId REAL`` and entry
    tables have **no** ``SortId``;
  - ``MQTTPublisher.hmiproj`` / ``MQTTSubscriber.hmiproj`` (older): entry
    tables carry ``SortId TEXT`` and list tables have no ``SortId``.

  Every INSERT/UPDATE is therefore intersected with the deployed column set,
  exactly like the other file-backend writers.

The module is database-agnostic: public writers take a plain
``sqlite3.Connection`` (the M0 plaintext working copy or a stdlib in-memory
database in tests).  The file-level helper drives ``NativeSqliteCodec`` and
verifies the re-encrypted output before returning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from typing import Any, Sequence
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

from .codec import NativeSqliteCodec
from .connections import next_positive_id, quote_identifier, table_columns, table_exists

#: Publish scheduling mode -> stored ``SendMode`` integer.
SEND_MODES: dict[str, int] = {"cyclic": 0, "onChange": 1}

#: Empirically safe MQTT protocol versions (``3.1.1`` crashes the vendor MQTT
#: stack in live bisection; every vendor example uses ``3.1``).
MQTT_VERSIONS: tuple[str, ...] = ("3.1",)

#: Broker spec keys accepted by :func:`build_broker_xml`.
BROKER_KEYS: frozenset[str] = frozenset(
    {
        "host",
        "hostTag",
        "port",
        "portTag",
        "clientId",
        "clientIdTag",
        "version",
        "username",
        "usernameTag",
        "password",
        "passwordTag",
        "verify",
        "verifyTag",
        "autoConnect",
        "heartCycle",
        "idleTime",
        "startMark",
        "startMarkTag",
        "statusTag",
        "errorTag",
        "comment",
    }
)

_PUBLISH_SPEC_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "topic",
        "sendMode",
        "send_mode",
        "cycle",
        "retain",
        "qos",
        "compress",
        "checkDateTime",
        "check_date_time",
        "entries",
        # Read-only metadata emitted by ``read_mqtt_config`` so its output can
        # be fed straight back into this writer.
        "id",
        "sortId",
    }
)
_SUBSCRIBE_SPEC_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "topic",
        "qos",
        "compress",
        "checkDateTime",
        "check_date_time",
        "entries",
        "id",
        "sortId",
    }
)
_ENTRY_KEYS: frozenset[str] = frozenset(
    {"name", "tag", "tag_name", "tagName", "id", "parentId", "tagId", "sortId"}
)
_IOT_ENTRY_KEYS: frozenset[str] = _ENTRY_KEYS | {
    "unit",
    "description",
    "displayFormat",
    "display_format",
}

_TABLES: tuple[tuple[str, str], ...] = (
    (
        "PublishList",
        'CREATE TABLE IF NOT EXISTS "PublishList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"SendMode" INTEGER DEFAULT 0, "Cycle" INTEGER DEFAULT 5, '
        '"Retain" INTEGER DEFAULT 0, "Qos" INTEGER DEFAULT 0, '
        '"Compress" INTEGER DEFAULT 0, "CheckDateTime" INTEGER DEFAULT 0, '
        '"SortId" REAL)',
    ),
    (
        "PublishEntry",
        'CREATE TABLE IF NOT EXISTS "PublishEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1)',
    ),
    (
        "SubscribeList",
        'CREATE TABLE IF NOT EXISTS "SubscribeList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"Qos" INTEGER DEFAULT 0, "Compress" INTEGER DEFAULT 0, '
        '"CheckDateTime" INTEGER DEFAULT 0, "SortId" REAL)',
    ),
    (
        "SubscribeEntry",
        'CREATE TABLE IF NOT EXISTS "SubscribeEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1)',
    ),
    (
        "IOTPublishList",
        'CREATE TABLE IF NOT EXISTS "IOTPublishList" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "Name" TEXT, "Topic" TEXT, '
        '"SendMode" INTEGER DEFAULT 0, "Cycle" INTEGER DEFAULT 5, '
        '"Retain" INTEGER DEFAULT 0, "Qos" INTEGER DEFAULT 0, '
        '"Compress" INTEGER DEFAULT 0, "CheckDateTime" INTEGER DEFAULT 0, '
        '"SortId" REAL)',
    ),
    (
        "IOTPublishEntry",
        'CREATE TABLE IF NOT EXISTS "IOTPublishEntry" ('
        '"Id" INTEGER PRIMARY KEY AUTOINCREMENT, "ParentId" INTEGER, '
        '"Name" TEXT, "TagName" TEXT, "TagId" INTEGER DEFAULT -1, '
        '"Unit" TEXT, "Description" TEXT, "DisplayFormat" TEXT)',
    ),
)


class HmiprojMqttError(ValueError):
    """Raised when MQTT topics, entries, broker fields or tables are invalid."""


@dataclass(slots=True)
class MqttPublishTopicSpec:
    """One ``PublishList`` topic and its bound ``PublishEntry`` variables."""

    name: str
    topic: str
    send_mode: int = 0
    cycle: int = 5
    retain: bool = False
    qos: int = 0
    compress: bool = False
    check_date_time: bool = False
    entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class MqttSubscribeTopicSpec:
    """One ``SubscribeList`` topic and its bound ``SubscribeEntry`` variables."""

    name: str
    topic: str
    qos: int = 0
    compress: bool = False
    check_date_time: bool = False
    entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class MqttWriteResult:
    """Summary of one MQTT persistence call."""

    publish_topics: int = 0
    subscribe_topics: int = 0
    iot_publish_topics: int = 0
    publish_entries: int = 0
    subscribe_entries: int = 0
    iot_publish_entries: int = 0
    broker_written: bool = False
    replaced_existing: bool = False
    output_path: Path | None = None
    encrypted_verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "publish_topics": self.publish_topics,
            "subscribe_topics": self.subscribe_topics,
            "iot_publish_topics": self.iot_publish_topics,
            "publish_entries": self.publish_entries,
            "subscribe_entries": self.subscribe_entries,
            "iot_publish_entries": self.iot_publish_entries,
            "broker_written": self.broker_written,
            "replaced_existing": self.replaced_existing,
            "output_path": str(self.output_path) if self.output_path is not None else None,
            "encrypted_verified": self.encrypted_verified,
        }


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------
def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _as_int(
    value: Any,
    where: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HmiprojMqttError(f"{where} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise HmiprojMqttError(f"{where} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise HmiprojMqttError(f"{where} must be <= {maximum}, got {value}")
    return value


def _as_bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise HmiprojMqttError(f"{where} must be a bool, got {value!r}")
    return value


def _as_qos(value: Any, where: str) -> int:
    qos = _as_int(value, where, minimum=0, maximum=2)
    return qos


def _as_name(value: Any, where: str) -> str:
    if not _non_empty_str(value):
        raise HmiprojMqttError(f"{where} must be a non-empty string")
    text = str(value).strip()
    if len(text) > 64:
        raise HmiprojMqttError(f"{where} must be at most 64 characters")
    return text


def _as_topic(value: Any, where: str) -> str:
    if not _non_empty_str(value):
        raise HmiprojMqttError(f"{where} must be a non-empty topic string")
    return str(value).strip()


def _normalize_send_mode(value: Any, where: str) -> int:
    if isinstance(value, bool):
        raise HmiprojMqttError(f"{where} must be 'cyclic', 'onChange', 0 or 1")
    if isinstance(value, int):
        if value in (0, 1):
            return value
        raise HmiprojMqttError(f"{where} integer must be 0 or 1, got {value}")
    if isinstance(value, str):
        aliases = {"cyclic": 0, "onChange": 1, "on_change": 1}
        if value in aliases:
            return aliases[value]
    raise HmiprojMqttError(
        f"{where} must be 'cyclic', 'onChange', 0 or 1, got {value!r}"
    )


def _as_sequence(value: Any, where: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise HmiprojMqttError(f"{where} must be a sequence of objects")
    return value


# ---------------------------------------------------------------------------
# Spec coercion
# ---------------------------------------------------------------------------
def _coerce_publish_spec(item: Any, where: str) -> MqttPublishTopicSpec:
    if isinstance(item, MqttPublishTopicSpec):
        return item
    if not isinstance(item, dict):
        raise HmiprojMqttError(f"{where} must be a dict or MqttPublishTopicSpec")
    unknown = set(item) - _PUBLISH_SPEC_KEYS
    if unknown:
        raise HmiprojMqttError(f"{where} has unknown keys {sorted(unknown)}")
    send_mode_value = item.get("sendMode", item.get("send_mode", "cyclic"))
    return MqttPublishTopicSpec(
        name=item.get("name"),
        topic=item.get("topic"),
        send_mode=_normalize_send_mode(send_mode_value, f"{where}.sendMode"),
        cycle=item.get("cycle", 5),
        retain=item.get("retain", False),
        qos=item.get("qos", 0),
        compress=item.get("compress", False),
        check_date_time=item.get("checkDateTime", item.get("check_date_time", False)),
        entries=list(item.get("entries") or ()),
    )


def _coerce_subscribe_spec(item: Any, where: str) -> MqttSubscribeTopicSpec:
    if isinstance(item, MqttSubscribeTopicSpec):
        return item
    if not isinstance(item, dict):
        raise HmiprojMqttError(f"{where} must be a dict or MqttSubscribeTopicSpec")
    unknown = set(item) - _SUBSCRIBE_SPEC_KEYS
    if unknown:
        raise HmiprojMqttError(f"{where} has unknown keys {sorted(unknown)}")
    return MqttSubscribeTopicSpec(
        name=item.get("name"),
        topic=item.get("topic"),
        qos=item.get("qos", 0),
        compress=item.get("compress", False),
        check_date_time=item.get("checkDateTime", item.get("check_date_time", False)),
        entries=list(item.get("entries") or ()),
    )


def _validate_publish_spec(spec: MqttPublishTopicSpec, where: str) -> MqttPublishTopicSpec:
    return MqttPublishTopicSpec(
        name=_as_name(spec.name, f"{where}.name"),
        topic=_as_topic(spec.topic, f"{where}.topic"),
        send_mode=_normalize_send_mode(spec.send_mode, f"{where}.sendMode"),
        cycle=_as_int(spec.cycle, f"{where}.cycle", minimum=1, maximum=32767),
        retain=_as_bool(spec.retain, f"{where}.retain"),
        qos=_as_qos(spec.qos, f"{where}.qos"),
        compress=_as_bool(spec.compress, f"{where}.compress"),
        check_date_time=_as_bool(spec.check_date_time, f"{where}.checkDateTime"),
        entries=list(spec.entries),
    )


def _validate_subscribe_spec(
    spec: MqttSubscribeTopicSpec, where: str
) -> MqttSubscribeTopicSpec:
    return MqttSubscribeTopicSpec(
        name=_as_name(spec.name, f"{where}.name"),
        topic=_as_topic(spec.topic, f"{where}.topic"),
        qos=_as_qos(spec.qos, f"{where}.qos"),
        compress=_as_bool(spec.compress, f"{where}.compress"),
        check_date_time=_as_bool(spec.check_date_time, f"{where}.checkDateTime"),
        entries=list(spec.entries),
    )


def _resolve_entries(
    entries: Any,
    where: str,
    tag_ids: dict[str, int],
    *,
    iot: bool,
) -> list[dict[str, Any]]:
    items = _as_sequence(entries, f"{where}.entries")
    if not items:
        raise HmiprojMqttError(f"{where}.entries must be a non-empty list")
    allowed_keys = _IOT_ENTRY_KEYS if iot else _ENTRY_KEYS
    resolved: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for index, entry in enumerate(items):
        entry_where = f"{where}.entries[{index}]"
        if not isinstance(entry, dict):
            raise HmiprojMqttError(f"{entry_where} must be an object")
        unknown = set(entry) - allowed_keys
        if unknown:
            raise HmiprojMqttError(
                f"{entry_where} has unknown keys {sorted(unknown)} "
                f"(allowed: {sorted(allowed_keys)})"
            )
        entry_name = _as_name(entry.get("name"), f"{entry_where}.name")
        if entry_name in seen_names:
            raise HmiprojMqttError(f"{entry_where}.name duplicates {entry_name!r}")
        seen_names.add(entry_name)
        tag_name = entry.get("tag", entry.get("tag_name", entry.get("tagName")))
        if not _non_empty_str(tag_name):
            raise HmiprojMqttError(f"{entry_where}.tag must be a non-empty tag name")
        tag_name = str(tag_name).strip()
        if tag_name not in tag_ids:
            raise HmiprojMqttError(
                f"{entry_where}.tag references unknown tag {tag_name!r}"
            )
        record: dict[str, Any] = {
            "name": entry_name,
            "tag": tag_name,
            "tag_id": int(tag_ids[tag_name]),
        }
        if iot:
            for key in ("unit", "description"):
                value = entry.get(key)
                if value is not None and not isinstance(value, str):
                    raise HmiprojMqttError(f"{entry_where}.{key} must be a string")
                record[key] = value
            display_format = entry.get("displayFormat", entry.get("display_format"))
            if display_format is not None and not isinstance(display_format, str):
                raise HmiprojMqttError(
                    f"{entry_where}.displayFormat must be a string"
                )
            record["displayFormat"] = display_format
        resolved.append(record)
    return resolved


# ---------------------------------------------------------------------------
# Tag lookup / table helpers
# ---------------------------------------------------------------------------
def _load_tag_ids(
    con: sqlite3.Connection, tag_ids: dict[str, int] | None
) -> dict[str, int]:
    lookup: dict[str, int] = {}
    if table_exists(con, "Tags"):
        for name, tag_id in con.execute(
            'SELECT "Name", "Id" FROM "Tags" WHERE "Id" > 0'
        ):
            if name is not None:
                lookup[str(name)] = int(tag_id)
    if tag_ids is not None:
        if not isinstance(tag_ids, dict):
            raise HmiprojMqttError("tag_ids must be a dict of name -> positive int")
        for name, tag_id in tag_ids.items():
            if not _non_empty_str(name):
                raise HmiprojMqttError("tag_ids keys must be non-empty tag names")
            lookup[str(name)] = _as_int(
                tag_id, f"tag_ids[{name!r}]", minimum=1
            )
    return lookup


def _ensure_tables(con: sqlite3.Connection) -> None:
    for _, ddl in _TABLES:
        con.execute(ddl)


def _insert_row(
    con: sqlite3.Connection,
    table: str,
    values: dict[str, Any],
    columns: set[str],
) -> None:
    usable = {key: value for key, value in values.items() if key in columns}
    if not usable:
        raise HmiprojMqttError(f"none of the {table} columns exist on this revision")
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    con.execute(
        f"INSERT INTO {quote_identifier(table)} ({names}) VALUES ({placeholders})",
        tuple(usable.values()),
    )


def _update_row(
    con: sqlite3.Connection,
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
    if not usable:
        return
    assignments = ", ".join(f"{quote_identifier(key)} = ?" for key in usable)
    con.execute(
        f"UPDATE {quote_identifier(table)} SET {assignments} WHERE \"Id\" = ?",
        tuple(usable.values()) + (row_id,),
    )


def _read_rows(con: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    if not table_exists(con, table):
        return []
    cursor = con.execute(f'SELECT * FROM {quote_identifier(table)} ORDER BY "Id"')
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool_or_false(value: Any) -> bool:
    return bool(int(value)) if isinstance(value, (int, float)) else bool(value)


# ---------------------------------------------------------------------------
# Broker XML
# ---------------------------------------------------------------------------
def build_broker_xml(
    broker: dict[str, Any],
    tag_ids: dict[str, int] | None = None,
) -> str:
    """Build the vendor ``<MQTTServer>`` XML stored in ``PublishList(Id=-1)``.

    Only the empirically confirmed attributes are written.  Literal fields
    (``host``/``port``/``clientId``/``username``/``password``) and their
    ``*Tag`` variants are mutually exclusive; tag variants must resolve through
    ``tag_ids`` (or the project ``Tags`` table when called by a writer).
    """
    if not isinstance(broker, dict):
        raise HmiprojMqttError("broker must be an object")
    unknown = set(broker) - BROKER_KEYS
    if unknown:
        raise HmiprojMqttError(
            f"broker has unknown keys {sorted(unknown)} (allowed: {sorted(BROKER_KEYS)})"
        )
    lookup = {str(name): int(value) for name, value in (tag_ids or {}).items()}

    def tag_id(key: str) -> int:
        name = broker.get(key)
        if name is None:
            return -1
        if not _non_empty_str(name):
            raise HmiprojMqttError(f"broker.{key} must be a non-empty tag name")
        name = str(name).strip()
        if name not in lookup:
            raise HmiprojMqttError(f"broker.{key} references unknown tag {name!r}")
        return int(lookup[name])

    def exclusive(literal: str, tag: str) -> None:
        if literal in broker and tag in broker:
            raise HmiprojMqttError(
                f"broker: specify either {literal!r} or {tag!r}, not both"
            )

    exclusive("host", "hostTag")
    exclusive("port", "portTag")
    exclusive("clientId", "clientIdTag")
    exclusive("username", "usernameTag")
    exclusive("password", "passwordTag")

    if "host" in broker:
        if not _non_empty_str(broker["host"]):
            raise HmiprojMqttError("broker.host must be a non-empty string")
        host_mode, host_value = 1, str(broker["host"]).strip()
    elif "hostTag" in broker:
        host_mode, host_value = 2, str(tag_id("hostTag"))
    else:
        raise HmiprojMqttError("broker requires 'host' or 'hostTag'")

    if "port" in broker:
        port_mode, port_value = 1, str(
            _as_int(broker["port"], "broker.port", minimum=1, maximum=65535)
        )
    elif "portTag" in broker:
        port_mode, port_value = 2, str(tag_id("portTag"))
    else:
        port_mode, port_value = 1, "1883"

    if "clientIdTag" in broker:
        client_mode, client_value = 2, str(tag_id("clientIdTag"))
    else:
        client_mode = 1
        client_value = str(broker.get("clientId") or "")

    has_auth = bool(
        broker.get("username")
        or broker.get("usernameTag")
        or broker.get("password")
        or broker.get("passwordTag")
    )
    version = broker.get("version", "3.1")
    if version not in MQTT_VERSIONS:
        raise HmiprojMqttError(
            f"broker.version must be one of {list(MQTT_VERSIONS)}, got {version!r}"
        )
    verify = _as_bool(broker.get("verify", has_auth), "broker.verify")
    verify_tag_id = tag_id("verifyTag")
    if "usernameTag" in broker:
        user_mode, user_value = 2, str(tag_id("usernameTag"))
    else:
        user_mode = 1
        user_value = str(broker.get("username") or "")
    if "passwordTag" in broker:
        password_mode, password_value = 2, str(tag_id("passwordTag"))
    else:
        password_mode = 1
        password_value = str(broker.get("password") or "")

    heart_cycle = _as_int(
        broker.get("heartCycle", 5), "broker.heartCycle", minimum=1, maximum=3600
    )
    auto_connect = _as_bool(broker.get("autoConnect", True), "broker.autoConnect")
    idle_time = _as_int(
        broker.get("idleTime", 1), "broker.idleTime", minimum=0, maximum=3600
    )
    status_tag_id = tag_id("statusTag")
    error_tag_id = tag_id("errorTag")
    start_tag_id = tag_id("startMarkTag")
    start_mark = _as_bool(
        broker.get("startMark", start_tag_id != -1), "broker.startMark"
    )
    comment = broker.get("comment", "MQTTServer")
    if not isinstance(comment, str):
        raise HmiprojMqttError("broker.comment must be a string")

    return (
        "<MQTTServer MQTTVersion = %s>\t"
        "<Start startMark = %s startMarkTagId = %s>\t</Start>\t\n\t"
        "<IP ipValueMode = %s ipValue = %s>\t</IP>\t"
        "<Port portValueMode = %s portValue = %s>\t</Port>\t"
        "<Registration registrationValueMode = %s registrationValue = %s>\t</Registration>\t"
        "<Verify verifyMark = %s verifyTagId = %s>\t</Verify>\t"
        "<Username usernameValueMode = %s usernameValue = %s>\t</Username>\t"
        "<Password passwordValueMode = %s passwordValue = %s>\t</Password>\t"
        "<Other heartCycle = %s autoConnect = %s idleTime = %s statusTagId = %s "
        "errorTagId = %s comment = %s>\t</Other>\t"
        '<ServerCert serverCACheck = "0" serverCAName = ""/>\t'
        '<ClientCert clientCACheck = "0" clientCertName = "" clientKeyName = ""/>'
        "</MQTTServer>\t\n"
        % (
            quoteattr(str(version)),
            quoteattr("1" if start_mark else "0"),
            quoteattr(str(start_tag_id)),
            quoteattr(str(host_mode)),
            quoteattr(host_value),
            quoteattr(str(port_mode)),
            quoteattr(port_value),
            quoteattr(str(client_mode)),
            quoteattr(client_value),
            quoteattr("1" if verify else "0"),
            quoteattr(str(verify_tag_id)),
            quoteattr(str(user_mode)),
            quoteattr(user_value),
            quoteattr(str(password_mode)),
            quoteattr(password_value),
            quoteattr(str(heart_cycle)),
            quoteattr("1" if auto_connect else "0"),
            quoteattr(str(idle_time)),
            quoteattr(str(status_tag_id)),
            quoteattr(str(error_tag_id)),
            quoteattr(comment),
        )
    )


def _parse_broker_xml(xml_text: str) -> dict[str, Any]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise HmiprojMqttError(f"MQTT broker XML is invalid: {exc}") from exc
    if root.tag != "MQTTServer":
        raise HmiprojMqttError(
            f"MQTT broker XML root must be <MQTTServer>, got <{root.tag}>"
        )

    def attrs(tag: str) -> dict[str, str]:
        node = root.find(tag)
        return dict(node.attrib) if node is not None else {}

    start = attrs("Start")
    ip = attrs("IP")
    port = attrs("Port")
    registration = attrs("Registration")
    verify = attrs("Verify")
    username = attrs("Username")
    password = attrs("Password")
    other = attrs("Other")

    result: dict[str, Any] = {
        "version": root.get("MQTTVersion"),
        "startMark": _int_or_none(start.get("startMark")),
        "startMarkTagId": _int_or_none(start.get("startMarkTagId")),
        "hostMode": _int_or_none(ip.get("ipValueMode")),
        "portMode": _int_or_none(port.get("portValueMode")),
        "clientIdMode": _int_or_none(registration.get("registrationValueMode")),
        "verify": _int_or_none(verify.get("verifyMark")),
        "verifyTagId": _int_or_none(verify.get("verifyTagId")),
        "usernameMode": _int_or_none(username.get("usernameValueMode")),
        "passwordMode": _int_or_none(password.get("passwordValueMode")),
        "heartCycle": _int_or_none(other.get("heartCycle")),
        "autoConnect": _int_or_none(other.get("autoConnect")),
        "idleTime": _int_or_none(other.get("idleTime")),
        "statusTagId": _int_or_none(other.get("statusTagId")),
        "errorTagId": _int_or_none(other.get("errorTagId")),
        "comment": other.get("comment"),
        "host": ip.get("ipValue") if ip.get("ipValueMode") == "1" else None,
        "hostTagId": (
            _int_or_none(ip.get("ipValue")) if ip.get("ipValueMode") == "2" else None
        ),
        "port": port.get("portValue") if port.get("portValueMode") == "1" else None,
        "portTagId": (
            _int_or_none(port.get("portValue"))
            if port.get("portValueMode") == "2"
            else None
        ),
        "clientId": (
            registration.get("registrationValue")
            if registration.get("registrationValueMode") == "1"
            else None
        ),
        "clientIdTagId": (
            _int_or_none(registration.get("registrationValue"))
            if registration.get("registrationValueMode") == "2"
            else None
        ),
        "username": (
            username.get("usernameValue")
            if username.get("usernameValueMode") == "1"
            else None
        ),
        "password": (
            password.get("passwordValue")
            if password.get("passwordValueMode") == "1"
            else None
        ),
        "start": start,
        "ip": ip,
        "portAttrs": port,
        "registration": registration,
        "verifyAttrs": verify,
        "usernameAttrs": username,
        "passwordAttrs": password,
        "other": other,
        "rawXml": xml_text,
    }
    return result


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _attach_entries(
    rows: list[dict[str, Any]],
    entry_rows: list[dict[str, Any]],
) -> None:
    by_parent: dict[int, list[dict[str, Any]]] = {}
    for entry in entry_rows:
        parent_id = _int_or_none(entry.get("ParentId"))
        if parent_id is None or parent_id <= 0:
            continue
        record: dict[str, Any] = {
            "id": _int_or_none(entry.get("Id")),
            "parentId": parent_id,
            "name": entry.get("Name"),
            "tag": entry.get("TagName"),
            "tagId": _int_or_none(entry.get("TagId")),
        }
        if "Unit" in entry:
            record["unit"] = entry.get("Unit")
        if "Description" in entry:
            record["description"] = entry.get("Description")
        if "DisplayFormat" in entry:
            record["displayFormat"] = entry.get("DisplayFormat")
        if "SortId" in entry:
            record["sortId"] = entry.get("SortId")
        by_parent.setdefault(parent_id, []).append(record)
    for row in rows:
        row["entries"] = by_parent.get(int(row["id"]), [])


def read_mqtt_config(con: sqlite3.Connection) -> dict[str, Any]:
    """Read the broker XML plus every publish/subscribe/IoT topic and entry.

    Missing tables yield empty lists, so the function is safe on projects that
    never enabled MQTT.  A malformed broker XML is reported through
    ``brokerError`` instead of hiding the rest of the configuration.
    """
    result: dict[str, Any] = {
        "broker": None,
        "broker_xml": None,
        "publish": [],
        "subscribe": [],
        "iot_publish": [],
    }

    if table_exists(con, "PublishList"):
        row = con.execute(
            'SELECT "Topic" FROM "PublishList" WHERE "Id" = -1'
        ).fetchone()
        if row is not None and row[0] is not None:
            xml_text = str(row[0])
            result["broker_xml"] = xml_text
            try:
                result["broker"] = _parse_broker_xml(xml_text)
            except HmiprojMqttError as exc:
                result["brokerError"] = str(exc)

    if table_exists(con, "PublishList"):
        publish: list[dict[str, Any]] = []
        for row in _read_rows(con, "PublishList"):
            topic_id = _int_or_none(row.get("Id"))
            if topic_id is None or topic_id <= 0:
                continue
            publish.append(
                {
                    "id": topic_id,
                    "name": row.get("Name"),
                    "topic": row.get("Topic"),
                    "sendMode": _int_or_none(row.get("SendMode")),
                    "cycle": _int_or_none(row.get("Cycle")),
                    "retain": _bool_or_false(row.get("Retain")),
                    "qos": _int_or_none(row.get("Qos")),
                    "compress": _bool_or_false(row.get("Compress")),
                    "checkDateTime": _bool_or_false(row.get("CheckDateTime")),
                    "sortId": row.get("SortId"),
                    "entries": [],
                }
            )
        _attach_entries(publish, _read_rows(con, "PublishEntry"))
        result["publish"] = publish

    if table_exists(con, "SubscribeList"):
        subscribe: list[dict[str, Any]] = []
        for row in _read_rows(con, "SubscribeList"):
            topic_id = _int_or_none(row.get("Id"))
            if topic_id is None or topic_id <= 0:
                continue
            subscribe.append(
                {
                    "id": topic_id,
                    "name": row.get("Name"),
                    "topic": row.get("Topic"),
                    "qos": _int_or_none(row.get("Qos")),
                    "compress": _bool_or_false(row.get("Compress")),
                    "checkDateTime": _bool_or_false(row.get("CheckDateTime")),
                    "sortId": row.get("SortId"),
                    "entries": [],
                }
            )
        _attach_entries(subscribe, _read_rows(con, "SubscribeEntry"))
        result["subscribe"] = subscribe

    if table_exists(con, "IOTPublishList"):
        iot_publish: list[dict[str, Any]] = []
        for row in _read_rows(con, "IOTPublishList"):
            topic_id = _int_or_none(row.get("Id"))
            if topic_id is None or topic_id <= 0:
                continue
            iot_publish.append(
                {
                    "id": topic_id,
                    "name": row.get("Name"),
                    "topic": row.get("Topic"),
                    "sendMode": _int_or_none(row.get("SendMode")),
                    "cycle": _int_or_none(row.get("Cycle")),
                    "retain": _bool_or_false(row.get("Retain")),
                    "qos": _int_or_none(row.get("Qos")),
                    "compress": _bool_or_false(row.get("Compress")),
                    "checkDateTime": _bool_or_false(row.get("CheckDateTime")),
                    "sortId": row.get("SortId"),
                    "entries": [],
                }
            )
        _attach_entries(iot_publish, _read_rows(con, "IOTPublishEntry"))
        result["iot_publish"] = iot_publish

    return result


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def _publish_list_values(
    spec: MqttPublishTopicSpec, topic_id: int
) -> dict[str, Any]:
    return {
        "Id": topic_id,
        "Name": spec.name,
        "Topic": spec.topic,
        "SendMode": spec.send_mode,
        "Cycle": spec.cycle,
        "Retain": 1 if spec.retain else 0,
        "Qos": spec.qos,
        "Compress": 1 if spec.compress else 0,
        "CheckDateTime": 1 if spec.check_date_time else 0,
        "SortId": float(topic_id),
    }


def _subscribe_list_values(
    spec: MqttSubscribeTopicSpec, topic_id: int
) -> dict[str, Any]:
    return {
        "Id": topic_id,
        "Name": spec.name,
        "Topic": spec.topic,
        "Qos": spec.qos,
        "Compress": 1 if spec.compress else 0,
        "CheckDateTime": 1 if spec.check_date_time else 0,
        "SortId": float(topic_id),
    }


def _entry_values(entry: dict[str, Any], entry_id: int, topic_id: int) -> dict[str, Any]:
    return {
        "Id": entry_id,
        "ParentId": topic_id,
        "Name": entry["name"],
        "TagName": entry["tag"],
        "TagId": int(entry["tag_id"]),
        "SortId": entry["name"],
    }


def _iot_entry_values(
    entry: dict[str, Any], entry_id: int, topic_id: int
) -> dict[str, Any]:
    values = _entry_values(entry, entry_id, topic_id)
    values["Unit"] = entry.get("unit")
    values["Description"] = entry.get("description")
    values["DisplayFormat"] = entry.get("displayFormat")
    return values


def _write_topics(
    con: sqlite3.Connection,
    specs: Sequence[Any],
    resolved_entries: Sequence[Sequence[dict[str, Any]]],
    *,
    list_table: str,
    entry_table: str,
    list_values,
    entry_values,
) -> tuple[int, int]:
    """Upsert topic rows by ``Name`` and rewrite each topic's entries."""
    list_columns = set(table_columns(con, list_table))
    entry_columns = set(table_columns(con, entry_table))
    topic_count = 0
    entry_count = 0
    for spec, entries in zip(specs, resolved_entries):
        row = con.execute(
            f'SELECT "Id" FROM {quote_identifier(list_table)} '
            'WHERE "Name" = ? AND "Id" > 0',
            (spec.name,),
        ).fetchone()
        if row is None:
            topic_id = next_positive_id(con, list_table)
            _insert_row(con, list_table, list_values(spec, topic_id), list_columns)
        else:
            topic_id = int(row[0])
            con.execute(
                f'DELETE FROM {quote_identifier(entry_table)} WHERE "ParentId" = ?',
                (topic_id,),
            )
            _update_row(
                con, list_table, topic_id, list_values(spec, topic_id), list_columns
            )
        topic_count += 1
        for entry in entries:
            entry_id = next_positive_id(con, entry_table)
            _insert_row(
                con,
                entry_table,
                entry_values(entry, entry_id, topic_id),
                entry_columns,
            )
            entry_count += 1
    return topic_count, entry_count


def write_mqtt_topics(
    con: sqlite3.Connection,
    *,
    publishes: Sequence[Any] = (),
    subscribes: Sequence[Any] = (),
    tag_ids: dict[str, int] | None = None,
    broker: dict[str, Any] | None = None,
    iot_publishes: Sequence[Any] = (),
    replace_existing: bool = False,
) -> MqttWriteResult:
    """Validate and write MQTT topics/entries (and optionally broker XML).

    Validation is completed before any row is touched.  With
    ``replace_existing=True`` every positive topic row (and all entries) is
    replaced by the supplied sequence; the ``Id = -1`` broker row is preserved.
    Without it, an existing topic with the same ``Name`` is updated in place
    and its entries are rewritten, while other topics stay untouched.
    """
    if not isinstance(con, sqlite3.Connection):
        raise HmiprojMqttError("con must be a sqlite3.Connection")

    publish_specs = [
        _validate_publish_spec(
            _coerce_publish_spec(item, f"publishes[{index}]"),
            f"publishes[{index}]",
        )
        for index, item in enumerate(_as_sequence(publishes, "publishes"))
    ]
    subscribe_specs = [
        _validate_subscribe_spec(
            _coerce_subscribe_spec(item, f"subscribes[{index}]"),
            f"subscribes[{index}]",
        )
        for index, item in enumerate(_as_sequence(subscribes, "subscribes"))
    ]
    if iot_publishes:
        iot_source = _as_sequence(iot_publishes, "iot_publishes")
    else:
        iot_source = ()
    iot_specs = [
        _validate_publish_spec(
            _coerce_publish_spec(item, f"iot_publishes[{index}]"),
            f"iot_publishes[{index}]",
        )
        for index, item in enumerate(iot_source)
    ]

    for label, specs in (
        ("publish", publish_specs),
        ("subscribe", subscribe_specs),
        ("iot_publish", iot_specs),
    ):
        names: set[str] = set()
        for index, spec in enumerate(specs):
            if spec.name in names:
                raise HmiprojMqttError(
                    f"{label}[{index}].name duplicates {spec.name!r}"
                )
            names.add(spec.name)

    tag_lookup = _load_tag_ids(con, tag_ids)
    publish_entries = [
        _resolve_entries(spec.entries, f"publishes[{index}]", tag_lookup, iot=False)
        for index, spec in enumerate(publish_specs)
    ]
    subscribe_entries = [
        _resolve_entries(spec.entries, f"subscribes[{index}]", tag_lookup, iot=False)
        for index, spec in enumerate(subscribe_specs)
    ]
    iot_entries = [
        _resolve_entries(spec.entries, f"iot_publishes[{index}]", tag_lookup, iot=True)
        for index, spec in enumerate(iot_specs)
    ]

    broker_xml: str | None = None
    if broker is not None:
        broker_xml = build_broker_xml(broker, tag_lookup)

    _ensure_tables(con)

    if replace_existing:
        for entry_table, list_table in (
            ("PublishEntry", "PublishList"),
            ("SubscribeEntry", "SubscribeList"),
            ("IOTPublishEntry", "IOTPublishList"),
        ):
            con.execute(f'DELETE FROM {quote_identifier(entry_table)}')
            con.execute(
                f'DELETE FROM {quote_identifier(list_table)} WHERE "Id" > 0'
            )

    broker_written = False
    if broker_xml is not None:
        broker_columns = set(table_columns(con, "PublishList"))
        broker_row = con.execute(
            'SELECT "Id" FROM "PublishList" WHERE "Id" = -1'
        ).fetchone()
        broker_values = {
            "Id": -1,
            "Name": None,
            "Topic": broker_xml,
            "SendMode": 0,
            "Cycle": 5,
            "Retain": 0,
            "Qos": 0,
            "Compress": 0,
            "CheckDateTime": 0,
            "SortId": -1.0,
        }
        if broker_row is None:
            _insert_row(con, "PublishList", broker_values, broker_columns)
        else:
            _update_row(con, "PublishList", -1, broker_values, broker_columns)
        broker_written = True

    publish_topics, publish_entry_count = _write_topics(
        con,
        publish_specs,
        publish_entries,
        list_table="PublishList",
        entry_table="PublishEntry",
        list_values=_publish_list_values,
        entry_values=_entry_values,
    )
    subscribe_topics, subscribe_entry_count = _write_topics(
        con,
        subscribe_specs,
        subscribe_entries,
        list_table="SubscribeList",
        entry_table="SubscribeEntry",
        list_values=_subscribe_list_values,
        entry_values=_entry_values,
    )
    iot_topics, iot_entry_count = _write_topics(
        con,
        iot_specs,
        iot_entries,
        list_table="IOTPublishList",
        entry_table="IOTPublishEntry",
        list_values=_publish_list_values,
        entry_values=_iot_entry_values,
    )

    return MqttWriteResult(
        publish_topics=publish_topics,
        subscribe_topics=subscribe_topics,
        iot_publish_topics=iot_topics,
        publish_entries=publish_entry_count,
        subscribe_entries=subscribe_entry_count,
        iot_publish_entries=iot_entry_count,
        broker_written=broker_written,
        replaced_existing=bool(replace_existing),
    )


# ---------------------------------------------------------------------------
# File-level entry point
# ---------------------------------------------------------------------------
def write_mqtt_to_hmiproj(
    src: Path,
    out: Path,
    *,
    publishes: Sequence[Any] = (),
    subscribes: Sequence[Any] = (),
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
    broker: dict[str, Any] | None = None,
    tag_ids: dict[str, int] | None = None,
    iot_publishes: Sequence[Any] = (),
    replace_existing: bool = False,
) -> MqttWriteResult:
    """Write MQTT topics into an encrypted ``.hmiproj`` copy and verify it.

    ``src`` is only read; all mutations happen on a temporary plaintext copy
    owned by :meth:`NativeSqliteCodec.open_working_db`.  The re-encrypted
    ``out`` is never produced unless the codec's header + integrity checks
    pass, and this wrapper additionally re-runs ``verify_encrypted``.
    """
    codec_obj = codec if codec is not None else NativeSqliteCodec()
    src_path = Path(src)
    out_path = Path(out)
    with codec_obj.open_working_db(src_path, out=out_path, force=force, write=True) as con:
        result = write_mqtt_topics(
            con,
            publishes=publishes,
            subscribes=subscribes,
            tag_ids=tag_ids,
            broker=broker,
            iot_publishes=iot_publishes,
            replace_existing=replace_existing,
        )
    codec_obj.verify_encrypted(out_path)
    result.output_path = out_path
    result.encrypted_verified = True
    return result


__all__ = [
    "BROKER_KEYS",
    "HmiprojMqttError",
    "MQTT_VERSIONS",
    "MqttPublishTopicSpec",
    "MqttSubscribeTopicSpec",
    "MqttWriteResult",
    "SEND_MODES",
    "build_broker_xml",
    "read_mqtt_config",
    "write_mqtt_to_hmiproj",
    "write_mqtt_topics",
]