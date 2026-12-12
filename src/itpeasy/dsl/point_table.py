"""Industrial PLC point-table (CSV / TSV / JSON) parser, validator, and spec merger.

Converts real-world PLC I/O spreadsheets or JSON point tables into validated
Canonical DSL ``connections``, ``tags``, and widget ``bindings`` while enforcing:

* All 18 verified vendor PLC drivers and per-driver register address rules
  (:mod:`itpeasy.dsl.plc_addresses`).
* Point role discipline (``command`` / ``setpoint`` / ``feedback``): refuses
  writing to read-only PLC input registers (Modbus ``1x``/``3x``, Inovance /
  Mitsubishi ``X``, Siemens ``I/IW/ID``, AM600 ``I/IX/IB/IW/ID``).
* Duplicate PLC address detection on the same connection.
* Optional screen/control binding resolution into a ``ProjectSpec`` dict.
"""

from __future__ import annotations

import copy
import csv
from dataclasses import asdict, dataclass
import io
import json
from pathlib import Path
from typing import Any

from .models import (
    NUMERIC_TAG_DATA_TYPES,
    ConnectionSpec,
    TagSpec,
    normalize_connection_driver,
    normalize_tag_data_type,
)
from .plc_addresses import (
    PlcAddressError,
    validate_and_normalize_plc_address,
)

POINT_ROLES: frozenset[str] = frozenset({"command", "setpoint", "feedback"})

#: Flexible CSV/TSV column header aliases (English & Simplified Chinese).
_HEADER_ALIASES: dict[str, str] = {
    "name": "name",
    "tag": "name",
    "tag_name": "name",
    "tagname": "name",
    "变量名": "name",
    "点名": "name",
    "名称": "name",
    "connection": "connection",
    "conn": "connection",
    "plc": "connection",
    "连接": "connection",
    "连接名": "connection",
    "设备": "connection",
    "driver": "driver",
    "驱动": "driver",
    "协议": "driver",
    "ip": "ip",
    "ip_address": "ip",
    "port": "port",
    "端口": "port",
    "station": "station",
    "站号": "station",
    "interface": "interface",
    "接口": "interface",
    "type": "data_type",
    "data_type": "data_type",
    "datatype": "data_type",
    "数据类型": "data_type",
    "类型": "data_type",
    "address": "address",
    "addr": "address",
    "register": "address",
    "地址": "address",
    "寄存器": "address",
    "寄存器地址": "address",
    "address_base": "address_base",
    "addressbase": "address_base",
    "进制": "address_base",
    "role": "role",
    "rw": "role",
    "direction": "role",
    "角色": "role",
    "读写": "role",
    "属性": "role",
    "cycle": "cycle",
    "周期": "cycle",
    "采集周期": "cycle",
    "group": "group",
    "group_id": "group",
    "group_name": "group",
    "组": "group",
    "变量组": "group",
    "length": "length",
    "长度": "length",
    "start_value": "start_value",
    "startvalue": "start_value",
    "初值": "start_value",
    "默认值": "start_value",
    "min": "min_value",
    "min_value": "min_value",
    "下限": "min_value",
    "最小值": "min_value",
    "max": "max_value",
    "max_value": "max_value",
    "上限": "max_value",
    "最大值": "max_value",
    "retain": "retain",
    "断电保持": "retain",
    "comment": "comment",
    "desc": "comment",
    "description": "comment",
    "备注": "comment",
    "说明": "comment",
    "screen": "screen",
    "画面": "screen",
    "画面名": "screen",
    "control": "control",
    "widget": "control",
    "控件": "control",
    "控件名": "control",
}

_ROLE_ALIASES: dict[str, str] = {
    "command": "command",
    "cmd": "command",
    "w": "command",
    "write": "command",
    "命令": "command",
    "控制": "command",
    "写": "command",
    "setpoint": "setpoint",
    "sp": "setpoint",
    "rw": "setpoint",
    "readwrite": "setpoint",
    "设定": "setpoint",
    "设定值": "setpoint",
    "参数": "setpoint",
    "读写": "setpoint",
    "feedback": "feedback",
    "fb": "feedback",
    "r": "feedback",
    "ro": "feedback",
    "read": "feedback",
    "readonly": "feedback",
    "反馈": "feedback",
    "状态": "feedback",
    "只读": "feedback",
    "监测": "feedback",
}

_BIT_COMMAND_WIDGET_TYPES: frozenset[str] = frozenset(
    {"bit_button", "button", "text_switch", "graphic_switch"}
)
_NUMERIC_COMMAND_WIDGET_TYPES: frozenset[str] = frozenset(
    {"word_button", "number_field", "slider", "knob"}
)
_FEEDBACK_DISPLAY_WIDGET_TYPES: frozenset[str] = frozenset(
    {
        "bit_indicator",
        "word_indicator",
        "progress_bar",
        "round_progress_bar",
        "bar",
        "gauge",
        "meter",
        "led_light",
        "alarm_query_view",
        "tag_monitor_view",
        "number_field",
        "string_field",
        "symbolic_io_field",
        "graphic_io_field",
        "card",
        "rect",
        "text",
    }
)


class PointTableError(ValueError):
    """Raised when a PLC point table fails parsing or validation."""


@dataclass(slots=True)
class PointTableParseResult:
    """Validated engineering output extracted from a CSV / TSV / JSON point table."""

    connections: list[dict[str, Any]]
    tags: list[dict[str, Any]]
    bindings: list[dict[str, Any]]
    roles: dict[str, str]
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_header(raw: str) -> str:
    key = (raw or "").strip().lstrip("\ufeff").lower().replace("-", "_").replace(" ", "_")
    return _HEADER_ALIASES.get(key, key)


def _normalize_role(raw: Any, default: str = "feedback") -> str:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    if not isinstance(raw, str):
        raise PointTableError(f"point role must be a string (got {raw!r})")
    key = raw.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    resolved = _ROLE_ALIASES.get(key)
    if resolved is None:
        raise PointTableError(
            f"invalid point role {raw!r} (expected one of {sorted(POINT_ROLES)})"
        )
    return resolved


def _parse_bool(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw or "").strip().lower()
    if text in ("1", "true", "yes", "y", "on", "是"):
        return True
    if text in ("", "0", "false", "no", "n", "off", "否"):
        return False
    raise PointTableError(f"cannot parse boolean value {raw!r}")


def _parse_optional_int(raw: Any, field_name: str) -> int | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise PointTableError(f"{field_name} must be an integer, got boolean")
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise PointTableError(f"{field_name} must be an integer (got {raw!r})") from exc


def _parse_optional_float(raw: Any, field_name: str) -> float | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise PointTableError(f"{field_name} must be numeric, got boolean")
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError) as exc:
        raise PointTableError(f"{field_name} must be numeric (got {raw!r})") from exc


def _parse_csv_text(
    text: str,
    *,
    delimiter: str | None = None,
    default_connection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cleaned = text.lstrip("\ufeff")
    first_line = next((line for line in cleaned.splitlines() if line.strip()), "")
    if delimiter is None:
        delimiter = "\t" if "\t" in first_line and "," not in first_line else ","
    reader = csv.DictReader(io.StringIO(cleaned), delimiter=delimiter)
    if not reader.fieldnames:
        raise PointTableError("CSV/TSV point table is empty or missing header row")

    connections_by_name: dict[str, dict[str, Any]] = {}
    if default_connection is not None:
        conn_copy = dict(default_connection)
        if not conn_copy.get("name"):
            raise PointTableError("default_connection requires 'name'")
        connections_by_name[str(conn_copy["name"]).strip()] = conn_copy

    points: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    for row_index, raw_row in enumerate(reader, start=2):
        row = {_normalize_header(k): (v.strip() if isinstance(v, str) else v) for k, v in raw_row.items() if k is not None}
        if not any(str(v or "").strip() for v in row.values()):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            raise PointTableError(f"row {row_index}: missing required 'name' / '变量名'")
        conn_name = str(row.get("connection") or "").strip()
        if not conn_name and default_connection is not None:
            conn_name = str(default_connection["name"]).strip()
        driver = str(row.get("driver") or "").strip()
        if conn_name and driver and conn_name not in connections_by_name:
            conn_obj: dict[str, Any] = {"name": conn_name, "driver": driver}
            if row.get("ip"):
                conn_obj["ip"] = str(row["ip"]).strip()
            port = _parse_optional_int(row.get("port"), f"row {row_index}.port")
            if port is not None:
                conn_obj["port"] = port
            station = _parse_optional_int(row.get("station"), f"row {row_index}.station")
            if station is not None:
                conn_obj["station"] = station
            if row.get("interface"):
                conn_obj["interface"] = str(row["interface"]).strip()
            connections_by_name[conn_name] = conn_obj

        point: dict[str, Any] = {
            "name": name,
            "data_type": row.get("data_type") or "",
            "role": _normalize_role(row.get("role"), default="feedback"),
        }
        if conn_name:
            point["connection"] = conn_name
        if row.get("address"):
            point["address"] = str(row["address"]).strip()
        addr_base = _parse_optional_int(row.get("address_base"), f"row {row_index}.address_base")
        if addr_base is not None:
            point["address_base"] = addr_base
        length = _parse_optional_int(row.get("length"), f"row {row_index}.length")
        if length is not None:
            point["length"] = length
        if row.get("cycle"):
            point["cycle"] = str(row["cycle"]).strip()
        if row.get("group") not in (None, ""):
            point["group"] = row["group"]
        if row.get("start_value") not in (None, ""):
            point["start_value"] = row["start_value"]
        min_v = _parse_optional_float(row.get("min_value"), f"row {row_index}.min_value")
        if min_v is not None:
            point["min_value"] = min_v
        max_v = _parse_optional_float(row.get("max_value"), f"row {row_index}.max_value")
        if max_v is not None:
            point["max_value"] = max_v
        if row.get("retain") not in (None, ""):
            point["retain"] = _parse_bool(row["retain"])
        if row.get("comment"):
            point["comment"] = str(row["comment"])
        points.append(point)

        screen = str(row.get("screen") or "").strip()
        control = str(row.get("control") or "").strip()
        if screen and control:
            bindings.append({"screen": screen, "control": control, "tag": name})

    return {
        "connections": list(connections_by_name.values()),
        "points": points,
        "bindings": bindings,
    }


def parse_point_table(
    source: str | Path | dict[str, Any],
    *,
    format: str = "auto",
    default_connection: dict[str, Any] | None = None,
    existing_connections: dict[str, str] | None = None,
) -> PointTableParseResult:
    """Parse and strictly validate a CSV, TSV, or JSON PLC point table.

    ``source`` may be a dict (JSON payload), a local file path, or raw CSV/TSV/JSON
    text.  ``existing_connections`` optionally maps already-declared connection
    names to their canonical vendor driver strings (used when merging into an
    existing spec or ``.hmiproj``).
    """
    fmt = (format or "auto").strip().lower()
    raw_table: dict[str, Any]

    if isinstance(source, dict):
        raw_table = source
    else:
        text: str
        if isinstance(source, Path) or (
            isinstance(source, str)
            and "\n" not in source
            and "\r" not in source
            and Path(source).is_file()
        ):
            path = Path(source)
            text = path.read_text(encoding="utf-8-sig")
            if fmt == "auto":
                suffix = path.suffix.lower()
                if suffix == ".json":
                    fmt = "json"
                elif suffix == ".tsv":
                    fmt = "tsv"
                else:
                    fmt = "csv"
        else:
            text = str(source)
            if fmt == "auto":
                stripped = text.lstrip("\ufeff").strip()
                fmt = "json" if stripped.startswith("{") else "csv"

        if fmt == "json":
            try:
                loaded = json.loads(text)
            except json.JSONDecodeError as exc:
                raise PointTableError(f"invalid JSON point table: {exc}") from exc
            if not isinstance(loaded, dict):
                raise PointTableError("JSON point table must be an object")
            raw_table = loaded
        elif fmt in ("csv", "tsv"):
            raw_table = _parse_csv_text(
                text,
                delimiter="\t" if fmt == "tsv" else None,
                default_connection=default_connection,
            )
        else:
            raise PointTableError(f"unsupported point table format {format!r} (expected auto/csv/tsv/json)")

    raw_connections = list(raw_table.get("connections") or [])
    if default_connection is not None:
        dc_name = str(default_connection.get("name") or "").strip()
        if dc_name and not any(
            isinstance(c, dict) and str(c.get("name") or "").strip() == dc_name
            for c in raw_connections
        ):
            raw_connections.insert(0, dict(default_connection))

    raw_points = raw_table.get("points")
    if raw_points is None:
        raw_points = raw_table.get("tags")
    if not isinstance(raw_points, list) or not raw_points:
        raise PointTableError("point table requires a non-empty 'points' (or 'tags') list")
    raw_bindings = list(raw_table.get("bindings") or [])

    # 1. Validate connections and build driver lookup.
    drivers: dict[str, str] = {}
    raw_connection_names: set[str] = set()
    existing_drivers: dict[str, str] = {}
    if existing_connections:
        for cname, drv in existing_connections.items():
            if not isinstance(drv, str) or not drv.strip():
                continue
            name = str(cname)
            existing_drivers[name] = drv.strip()
            canon = normalize_connection_driver(drv)
            if canon:
                drivers[name] = canon
            else:
                # The connection exists in the target .hmiproj with a driver
                # outside the 18 verified families (e.g. EIPTagsAccess).  Keep
                # the original driver so tag references resolve and symbolic
                # addresses are passed through verbatim.
                drivers[name] = drv.strip()
                raw_connection_names.add(name)

    validated_connections: list[dict[str, Any]] = []
    seen_conns: set[str] = set()
    for idx, item in enumerate(raw_connections):
        payload: Any = item
        existing_driver: str | None = None
        if isinstance(item, dict):
            payload = dict(item)
            conn_name = str(payload.get("name") or "").strip()
            existing_driver = existing_drivers.get(conn_name)
            if existing_driver is not None:
                declared = payload.get("driver")
                if not isinstance(declared, str) or not declared.strip():
                    payload["driver"] = existing_driver
                if normalize_connection_driver(existing_driver) is None:
                    payload.setdefault("driver_mode", "raw")
        try:
            conn_spec = ConnectionSpec.from_dict(payload)
        except ValueError as exc:
            raise PointTableError(f"connections[{idx}]: {exc}") from exc
        if conn_spec.name in seen_conns:
            raise PointTableError(f"duplicate connection name {conn_spec.name!r}")
        seen_conns.add(conn_spec.name)
        drivers[conn_spec.name] = conn_spec.driver
        if conn_spec.driver_mode == "raw":
            raw_connection_names.add(conn_spec.name)
        # A raw row that already exists in the project is authoritative and is
        # not rewritten: the file-backend connection writer only handles the 18
        # verified drivers.
        if (
            existing_driver is not None
            and normalize_connection_driver(existing_driver) is None
        ):
            continue
        validated_connections.append(conn_spec.to_dict())

    # 2. Validate points (type, address per driver, role vs read-only input, uniqueness).
    validated_tags: list[dict[str, Any]] = []
    roles: dict[str, str] = {}
    warnings: list[str] = []
    seen_tag_names: set[str] = set()
    seen_plc_addrs: dict[tuple[str, str], str] = {}

    for idx, raw_pt in enumerate(raw_points):
        if not isinstance(raw_pt, dict):
            raise PointTableError(f"points[{idx}] must be an object")
        role = _normalize_role(raw_pt.get("role"), default="feedback")
        tag_payload = {
            k: v for k, v in raw_pt.items() if k not in ("role", "screen", "control")
        }
        if "type" in tag_payload and "data_type" not in tag_payload:
            tag_payload["data_type"] = tag_payload.pop("type")
        if "min" in tag_payload and "min_value" not in tag_payload:
            tag_payload["min_value"] = tag_payload.pop("min")
        if "max" in tag_payload and "max_value" not in tag_payload:
            tag_payload["max_value"] = tag_payload.pop("max")
        if "startValue" in tag_payload and "start_value" not in tag_payload:
            tag_payload["start_value"] = tag_payload.pop("startValue")

        try:
            tag_spec = TagSpec.from_dict(tag_payload)
        except ValueError as exc:
            raise PointTableError(f"points[{idx}]: {exc}") from exc

        if tag_spec.name in seen_tag_names:
            raise PointTableError(f"duplicate point name {tag_spec.name!r}")
        seen_tag_names.add(tag_spec.name)

        if role == "command" and tag_spec.data_type not in ({"Bit"} | NUMERIC_TAG_DATA_TYPES):
            raise PointTableError(
                f"command point {tag_spec.name!r} must be Bit or numeric (got {tag_spec.data_type})"
            )

        if tag_spec.connection:
            driver = drivers.get(tag_spec.connection)
            if driver is None:
                raise PointTableError(
                    f"point {tag_spec.name!r} references unknown connection {tag_spec.connection!r}"
                )
            if not tag_spec.address:
                raise PointTableError(
                    f"external PLC point {tag_spec.name!r} requires a non-empty 'address'"
                )
            if tag_spec.connection in raw_connection_names:
                # Raw passthrough connection: the symbolic address (LREAL /
                # REAL / BOOL / ...) is kept verbatim; only duplicate detection
                # applies.
                addr_key = (tag_spec.connection, tag_spec.address)
                if addr_key in seen_plc_addrs:
                    raise PointTableError(
                        f"duplicate PLC address {tag_spec.address!r} on connection "
                        f"{tag_spec.connection!r} (points {seen_plc_addrs[addr_key]!r} "
                        f"and {tag_spec.name!r})"
                    )
                seen_plc_addrs[addr_key] = tag_spec.name
            else:
                try:
                    norm = validate_and_normalize_plc_address(
                        driver,
                        tag_spec.data_type,
                        tag_spec.address,
                        address_base=tag_spec.address_base,
                    )
                except PlcAddressError as exc:
                    raise PointTableError(f"point {tag_spec.name!r}: {exc}") from exc

                if role in ("command", "setpoint") and norm.is_input_only:
                    raise PointTableError(
                        f"read-only PLC input address {norm.saved_address!r} ({driver}) "
                        f"cannot be used for {role!r} point {tag_spec.name!r}"
                    )
                addr_key = (tag_spec.connection, norm.saved_address)
                if addr_key in seen_plc_addrs:
                    raise PointTableError(
                        f"duplicate PLC address {norm.saved_address!r} on connection "
                        f"{tag_spec.connection!r} (points {seen_plc_addrs[addr_key]!r} and {tag_spec.name!r})"
                    )
                seen_plc_addrs[addr_key] = tag_spec.name
                tag_spec.address = norm.saved_address
                tag_spec.address_base = 10  # already normalized to decimal vendor form

        if tag_spec.data_type == "String":
            if tag_spec.length is None:
                tag_spec.length = 10
            if tag_spec.start_value is None:
                tag_spec.start_value = ""
        if tag_spec.cycle is None:
            tag_spec.cycle = "100ms"

        roles[tag_spec.name] = role
        validated_tags.append(tag_spec.to_dict())

    # 3. Validate bindings.
    validated_bindings: list[dict[str, Any]] = []
    seen_targets: set[tuple[str, str]] = set()
    for idx, b in enumerate(raw_bindings):
        if not isinstance(b, dict):
            raise PointTableError(f"bindings[{idx}] must be an object")
        screen = str(b.get("screen") or "").strip()
        control = str(b.get("control") or "").strip()
        tag_name = str(b.get("tag") or "").strip()
        if not screen or not control or not tag_name:
            raise PointTableError(
                f"bindings[{idx}] requires non-empty 'screen', 'control', and 'tag'"
            )
        if tag_name not in roles:
            raise PointTableError(
                f"bindings[{idx}] references unknown point {tag_name!r}"
            )
        target = (screen, control)
        if target in seen_targets:
            raise PointTableError(
                f"bindings[{idx}] duplicates binding target {target!r}"
            )
        seen_targets.add(target)
        validated_bindings.append({"screen": screen, "control": control, "tag": tag_name})

    return PointTableParseResult(
        connections=validated_connections,
        tags=validated_tags,
        bindings=validated_bindings,
        roles=roles,
        warnings=warnings,
    )


def merge_point_table_into_spec(
    project_spec: dict[str, Any],
    parsed: PointTableParseResult,
    *,
    update_existing: bool = False,
) -> dict[str, Any]:
    """Merge parsed connections, tags, and widget bindings into a ``ProjectSpec`` dict."""
    merged = copy.deepcopy(project_spec)
    conns: list[dict[str, Any]] = list(merged.get("connections") or [])
    conns_by_name = {
        str(c.get("name")): idx for idx, c in enumerate(conns) if isinstance(c, dict)
    }
    for conn in parsed.connections:
        cname = conn["name"]
        if cname in conns_by_name:
            if update_existing:
                conns[conns_by_name[cname]] = dict(conn)
        else:
            conns_by_name[cname] = len(conns)
            conns.append(dict(conn))
    if conns:
        merged["connections"] = conns

    tags: list[dict[str, Any]] = list(merged.get("tags") or [])
    tags_by_name = {
        str(t.get("name")): idx for idx, t in enumerate(tags) if isinstance(t, dict)
    }
    for tag in parsed.tags:
        tname = tag["name"]
        if tname in tags_by_name:
            if not update_existing:
                raise PointTableError(
                    f"point {tname!r} already exists in project spec (pass update_existing=True to overwrite)"
                )
            tags[tags_by_name[tname]] = dict(tag)
        else:
            tags_by_name[tname] = len(tags)
            tags.append(dict(tag))
    if tags:
        merged["tags"] = tags

    # Apply widget bindings by (screen_name | screen_key, widget_name).
    if parsed.bindings:
        tag_type_by_name = {
            str(t.get("name")): normalize_tag_data_type(t.get("data_type", t.get("type")))
            for t in tags
            if isinstance(t, dict)
        }
        widget_index: dict[tuple[str, str], dict[str, Any]] = {}
        for coll in ("screens", "popups", "templates", "screen_in_screens", "keyboards"):
            for scr in merged.get(coll) or []:
                if not isinstance(scr, dict):
                    continue
                snames = {
                    str(scr.get(k)).strip()
                    for k in ("screen_name", "screen_key")
                    if scr.get(k)
                }
                for w in scr.get("widgets") or []:
                    if not isinstance(w, dict) or not w.get("name"):
                        continue
                    wname = str(w["name"]).strip()
                    for sname in snames:
                        widget_index[(sname, wname)] = w

        for binding in parsed.bindings:
            target_w = widget_index.get((binding["screen"], binding["control"]))
            if target_w is None:
                raise PointTableError(
                    f"binding target ({binding['screen']!r}, {binding['control']!r}) not found in project spec"
                )
            tname = binding["tag"]
            role = parsed.roles.get(tname, "feedback")
            wtype = str(target_w.get("type") or "").strip().lower()
            ttype = tag_type_by_name.get(tname)

            if role == "command":
                if ttype == "Bit" and wtype not in _BIT_COMMAND_WIDGET_TYPES:
                    raise PointTableError(
                        f"Bit command point {tname!r} cannot bind widget {binding['control']!r} ({wtype})"
                    )
                if ttype != "Bit" and wtype not in _NUMERIC_COMMAND_WIDGET_TYPES:
                    raise PointTableError(
                        f"numeric command point {tname!r} cannot bind widget {binding['control']!r} ({wtype})"
                    )
            elif role == "feedback" and wtype not in _FEEDBACK_DISPLAY_WIDGET_TYPES:
                raise PointTableError(
                    f"feedback point {tname!r} cannot bind control widget {binding['control']!r} ({wtype})"
                )

            if wtype in ("rect", "card") and isinstance(target_w.get("extra"), dict) and "state_colors" in target_w["extra"]:
                target_w["extra"]["state_tag"] = tname
            else:
                target_w["tag"] = tname

    return merged


__all__ = [
    "POINT_ROLES",
    "PointTableError",
    "PointTableParseResult",
    "merge_point_table_into_spec",
    "parse_point_table",
]
