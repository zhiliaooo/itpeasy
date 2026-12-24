"""Parse InoTouchPad ``DevXml/*.xml`` symbol libraries and import symbols.

Inovance ``EIPTagsAccess`` / ``*TagsAccess`` connections keep their exported
PLC symbol configuration under ``<project_dir>/DevXml/<connection_id>.xml``.
InoTouchPad only copies a symbol into the ``Tags`` table when a widget binds to
it, so a freshly imported XML file is not visible in ``Tags`` yet.  This module
parses the CODESYS-style symbol XML (primitive types, arrays and structs) and
resolves a requested variable to a :class:`TagSpec`, including the connection's
configured variable group from ``Connections.TagsTree`` when present.
"""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterable
import xml.etree.ElementTree as ET

from itpeasy.dsl.models import TagSpec

from .connections import (
    EngineeringDataError,
    decode_connection_data,
    next_positive_id,
    quote_identifier,
    table_columns,
)
from .tags import (
    DEFAULT_TAG_GROUP_ID,
    build_tag_row_values,
    default_tag_group_id,
    match_tag_names,
    resolve_cycle_id,
    tag_group_names,
)


class DevXmlError(ValueError):
    """Raised when a DevXml symbol library cannot be read or resolved."""


@dataclass(slots=True, frozen=True)
class DevXmlConnection:
    """Connection metadata needed for symbol lookup."""

    id: int
    name: str
    driver: str
    data: bytes | None = None
    tags_tree: bytes | None = None


@dataclass(slots=True, frozen=True)
class DevXmlSymbol:
    """One scalar leaf parsed from a symbol XML file."""

    name: str
    data_type: str
    address: str
    length: int | None = None
    comment: str = ""


@dataclass(slots=True, frozen=True)
class _TypeInfo:
    kind: str
    name: str
    iecname: str = ""
    typeclass: str = ""
    base: str | None = None
    bounds: tuple[tuple[int, int], ...] = ()
    members: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class _DevXmlIndex:
    symbols: dict[str, DevXmlSymbol]


_INDEX_CACHE: dict[tuple[str, int, int], _DevXmlIndex] = {}
_INDEX_LOCK = threading.Lock()
_ARRAY_RE = re.compile(r"^\s*ARRAY\s*\[(.*?)\]\s+OF\s+", re.IGNORECASE)
_RANGE_RE = re.compile(r"^\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*$")
_SCALAR_MAP: dict[str, tuple[str, str]] = {
    "BOOL": ("Bit", "BOOL"),
    "SINT": ("Int8", "SINT"),
    "USINT": ("UInt8", "USINT"),
    "BYTE": ("UInt8", "BYTE"),
    "INT": ("Word", "INT"),
    "WORD": ("Word", "WORD"),
    "UINT": ("UInt16", "UINT"),
    "DINT": ("Int32", "DINT"),
    "UDINT": ("UInt32", "UDINT"),
    "DWORD": ("UInt32", "DWORD"),
    "REAL": ("Float", "REAL"),
    "LREAL": ("Double", "LREAL"),
}
_STRING_RE = re.compile(r"^STRING\s*(?:\((\d+)\))?$", re.IGNORECASE)
_TAGS_ACCESS_SUFFIX = "tagsaccess"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _direct_text(element: ET.Element, local_name: str) -> str:
    for child in element:
        if _local(child.tag) == local_name:
            text = child.text
            return text.strip() if isinstance(text, str) else ""
    return ""


def _parse_bounds(iecname: str) -> tuple[tuple[int, int], ...]:
    match = _ARRAY_RE.match(iecname or "")
    if match is None:
        return ()
    bounds: list[tuple[int, int]] = []
    for part in match.group(1).split(","):
        item = _RANGE_RE.match(part)
        if item is None:
            return ()
        low, high = int(item.group(1)), int(item.group(2))
        if high < low:
            return ()
        bounds.append((low, high))
    return tuple(bounds)


def _parse_type_list(root: ET.Element) -> dict[str, _TypeInfo]:
    types: dict[str, _TypeInfo] = {}
    type_list = next(
        (child for child in root if _local(child.tag) == "TypeList"), None
    )
    if type_list is None:
        return types
    for child in type_list:
        kind = _local(child.tag)
        name = (child.attrib.get("name") or "").strip()
        if not name:
            continue
        if kind == "TypeSimple":
            types[name] = _TypeInfo(
                kind="simple",
                name=name,
                iecname=(child.attrib.get("iecname") or "").strip(),
                typeclass=(child.attrib.get("typeclass") or "").strip(),
            )
        elif kind == "TypeArray":
            iec = (child.attrib.get("iecname") or "").strip()
            base = (child.attrib.get("basetype") or "").strip() or None
            types[name] = _TypeInfo(
                kind="array",
                name=name,
                iecname=iec,
                base=base,
                bounds=_parse_bounds(iec),
            )
        elif kind == "TypeUserDef":
            members: list[tuple[str, str]] = []
            for member in child:
                if _local(member.tag) != "UserDefElement":
                    continue
                member_name = (
                    member.attrib.get("name") or member.attrib.get("iecname") or ""
                ).strip()
                member_type = (member.attrib.get("type") or "").strip()
                if member_name and member_type:
                    members.append((member_name, member_type))
            if members:
                types[name] = _TypeInfo(
                    kind="userdef",
                    name=name,
                    iecname=(child.attrib.get("iecname") or "").strip(),
                    typeclass=(child.attrib.get("typeclass") or "").strip(),
                    members=tuple(members),
                )
    return types


def _map_simple(info: _TypeInfo) -> tuple[str, str, int | None] | None:
    iec = (info.iecname or "").strip().upper()
    if not iec:
        return None
    string_match = _STRING_RE.fullmatch(iec)
    if string_match is not None:
        length: int | None = None
        if string_match.group(1) is not None:
            try:
                length = max(1, min(256, int(string_match.group(1))))
            except ValueError:
                length = None
        return ("String", "STRING", length)
    mapped = _SCALAR_MAP.get(iec)
    if mapped is None:
        return None
    return (mapped[0], mapped[1], None)


def _expand_type(
    types: dict[str, _TypeInfo],
    type_name: str,
    base_name: str,
    *,
    stack: tuple[str, ...] = (),
) -> Iterable[DevXmlSymbol]:
    if len(stack) > 32:
        return
    info = types.get(type_name)
    if info is None:
        return
    if info.kind == "simple":
        mapped = _map_simple(info)
        if mapped is None:
            return
        data_type, address, length = mapped
        yield DevXmlSymbol(
            name=base_name,
            data_type=data_type,
            address=address,
            length=length,
        )
        return
    if info.kind == "array":
        if not info.base or not info.bounds:
            return
        ranges = [range(low, high + 1) for low, high in info.bounds]
        total = 1
        for dim in ranges:
            total *= len(dim)
        if total <= 0 or total > 200_000:
            return
        for indices in itertools.product(*ranges):
            suffix = "[" + ",".join(str(index) for index in indices) + "]"
            yield from _expand_type(
                types,
                info.base,
                base_name + suffix,
                stack=stack,
            )
        return
    if info.kind == "userdef":
        if info.name in stack:
            return
        next_stack = stack + (info.name,)
        for member_name, member_type in info.members:
            yield from _expand_type(
                types,
                member_type,
                f"{base_name}.{member_name}",
                stack=next_stack,
            )


def _parse_symbol_index(path: Path) -> _DevXmlIndex:
    try:
        tree = ET.parse(path)
    except ET.ParseError as exc:
        raise DevXmlError(f"cannot parse DevXml file {path.name}: {exc}") from exc
    except OSError as exc:
        raise DevXmlError(f"cannot read DevXml file {path.name}: {exc}") from exc
    root = tree.getroot()
    types = _parse_type_list(root)
    node_list = next(
        (child for child in root if _local(child.tag) == "NodeList"), None
    )
    symbols: dict[str, DevXmlSymbol] = {}
    if node_list is None:
        return _DevXmlIndex(symbols=symbols)

    def walk(parent: ET.Element, path_parts: list[str]) -> None:
        for node in parent:
            if _local(node.tag) != "Node":
                continue
            name = (node.attrib.get("name") or "").strip()
            if not name:
                continue
            parts = path_parts + [name]
            node_type = (node.attrib.get("type") or "").strip()
            if node_type:
                type_info = types.get(node_type)
                if type_info is not None:
                    comment = _direct_text(node, "Comment")
                    for symbol in _expand_type(types, node_type, ".".join(parts)):
                        if symbol.name in symbols:
                            continue
                        if comment:
                            symbol = DevXmlSymbol(
                                name=symbol.name,
                                data_type=symbol.data_type,
                                address=symbol.address,
                                length=symbol.length,
                                comment=comment,
                            )
                        symbols[symbol.name] = symbol
            for child in node:
                if _local(child.tag) == "Node":
                    walk(node, parts)
                    break

    walk(node_list, [])
    return _DevXmlIndex(symbols=symbols)


def _load_symbol_index(path: Path) -> _DevXmlIndex:
    try:
        stat = path.stat()
    except OSError as exc:
        raise DevXmlError(f"cannot stat DevXml file {path.name}: {exc}") from exc
    key = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    with _INDEX_LOCK:
        cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    parsed = _parse_symbol_index(path)
    with _INDEX_LOCK:
        # Keep the cache bounded when projects are edited repeatedly.
        if len(_INDEX_CACHE) > 64:
            _INDEX_CACHE.clear()
        _INDEX_CACHE[key] = parsed
    return parsed


def _is_tags_access_driver(driver: str) -> bool:
    return str(driver or "").strip().casefold().endswith(_TAGS_ACCESS_SUFFIX)


def _devxml_dir(project_dir: str | Path) -> Path:
    return Path(project_dir) / "DevXml"


def _xml_candidates(project_dir: Path, connection: DevXmlConnection) -> list[Path]:
    dev_dir = _devxml_dir(project_dir)
    if not dev_dir.is_dir():
        return []
    preferred = dev_dir / f"{int(connection.id)}.xml"
    if preferred.is_file():
        return [preferred]
    if connection.data:
        try:
            decoded = decode_connection_data(connection.data)
        except Exception:  # noqa: BLE001 - malformed vendor blob is non-fatal
            decoded = {}
        raw_path = decoded.get("XmlFilePath") if isinstance(decoded, dict) else None
        if isinstance(raw_path, str) and raw_path.strip():
            filename = Path(raw_path.replace("\\", "/")).name
            candidate = dev_dir / filename
            if candidate.is_file():
                return [candidate]
    return []


def _default_group_id(tag_groups: dict[int, str]) -> int:
    if DEFAULT_TAG_GROUP_ID in tag_groups:
        return DEFAULT_TAG_GROUP_ID
    positive = sorted(group_id for group_id in tag_groups if group_id > 0)
    return positive[0] if positive else DEFAULT_TAG_GROUP_ID


def _group_id_from_tags_tree(
    blob: bytes | None, tag_groups: dict[int, str]
) -> int | None:
    if not blob:
        return None
    marker = blob.find(b"groupId")
    if marker < 0:
        return None
    tail = blob[marker + len(b"groupId") :]
    if len(tail) < 4:
        return None
    valid = {group_id for group_id in tag_groups if group_id > 0}
    # The vendor tail observed is ``00 01 04 <int32 little-endian>``.  Probe
    # both byte orders over the short tail and accept only ids present in
    # TagList, so an unrelated QVariant-shaped tail cannot pick a bogus group.
    for offset in range(0, max(0, len(tail) - 3)):
        chunk = tail[offset : offset + 4]
        if len(chunk) != 4:
            break
        for byteorder in ("little", "big"):
            candidate = int.from_bytes(chunk, byteorder)
            if candidate in valid:
                return candidate
    return None


def connection_group_id(
    connection: DevXmlConnection, tag_groups: dict[int, str]
) -> int:
    """Resolve the variable group ITP uses for a connection's imported tags."""

    from_tree = _group_id_from_tags_tree(connection.tags_tree, tag_groups)
    if from_tree is not None:
        return from_tree
    match = re.search(r"_(\d+)(?:_|$)", connection.name or "")
    if match is not None:
        suffix = "_" + match.group(1)
        candidates = [
            group_id
            for group_id, name in tag_groups.items()
            if group_id > 0 and isinstance(name, str) and name.endswith(suffix)
        ]
        if len(candidates) == 1:
            return candidates[0]
    return _default_group_id(tag_groups)


def connection_metadata_from_con(con: Any) -> list[DevXmlConnection]:
    """Read connection metadata using a native SQLite connection."""

    if not _table_exists(con, "Connections"):
        return []
    columns = {
        str(row[1]) for row in con.execute('PRAGMA table_info("Connections")').fetchall()
    }
    select = ['"Id"', '"Name"', '"Driver"']
    select.append('"Data"' if "Data" in columns else "NULL")
    select.append('"TagsTree"' if "TagsTree" in columns else "NULL")
    rows = con.execute(
        f'SELECT {", ".join(select)} FROM "Connections" WHERE "Id" > 0 ORDER BY "Id"'
    ).fetchall()
    result: list[DevXmlConnection] = []
    for row in rows:
        data = bytes(row[3]) if row[3] is not None else None
        tags_tree = bytes(row[4]) if row[4] is not None else None
        result.append(
            DevXmlConnection(
                id=int(row[0]),
                name=str(row[1] or ""),
                driver=str(row[2] or ""),
                data=data,
                tags_tree=tags_tree,
            )
        )
    return result


def connection_metadata_from_project(project: Any) -> list[DevXmlConnection]:
    """Read connection metadata through an :class:`HmiprojProject` reader."""

    table_rows = project._query(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'Connections'"
    )
    if not table_rows:
        return []
    columns = {
        str(row[1])
        for row in project._query('PRAGMA table_info("Connections")')
        if len(row) > 1 and row[1]
    }
    select = ['"Id"', '"Name"', '"Driver"']
    select.append('"Data" IS NULL, hex("Data")' if "Data" in columns else "NULL, NULL")
    select.append(
        '"TagsTree" IS NULL, hex("TagsTree")' if "TagsTree" in columns else "NULL, NULL"
    )
    rows = project._query(
        f'SELECT {", ".join(select)} FROM "Connections" WHERE "Id" > 0 ORDER BY "Id"'
    )
    result: list[DevXmlConnection] = []
    for row in rows:
        data = (
            None
            if row[3] in ("1", 1, None)
            else bytes.fromhex(str(row[4] or ""))
        )
        tags_tree = (
            None
            if row[5] in ("1", 1, None)
            else bytes.fromhex(str(row[6] or ""))
        )
        result.append(
            DevXmlConnection(
                id=int(row[0]),
                name=str(row[1] or ""),
                driver=str(row[2] or ""),
                data=data,
                tags_tree=tags_tree,
            )
        )
    return result


def project_tag_groups_from_project(project: Any) -> dict[int, str]:
    table_rows = project._query(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'TagList'"
    )
    if not table_rows:
        return {}
    rows = project._query('SELECT "Id", "Name" FROM "TagList" ORDER BY "Id"')
    return {
        int(row[0]): str(row[1] or "")
        for row in rows
        if row[0] is not None and row[1] not in (None, "")
    }


def connection_metadata_to_map(
    connections: Iterable[DevXmlConnection],
) -> dict[str, DevXmlConnection]:
    return {connection.name: connection for connection in connections if connection.name}


def resolve_devxml_tag_spec(
    connections: Iterable[DevXmlConnection],
    tag_groups: dict[int, str],
    project_dir: str | Path,
    query: str,
) -> TagSpec | None:
    """Resolve ``query`` (short or full symbol name) to a pending ``TagSpec``.

    Returns ``None`` when no matching symbol exists in any ``DevXml`` file; an
    ambiguous match across symbols/connections raises :class:`DevXmlError`.
    """

    if not isinstance(query, str) or not query.strip():
        return None
    directory = Path(project_dir)
    if not _devxml_dir(directory).is_dir():
        return None
    matches: list[tuple[DevXmlConnection, DevXmlSymbol]] = []
    for connection in connections:
        if not connection.name or not _is_tags_access_driver(connection.driver):
            continue
        for xml_path in _xml_candidates(directory, connection):
            index = _load_symbol_index(xml_path)
            names = list(index.symbols)
            matched_names = match_tag_names(names, query)
            for name in matched_names:
                symbol = index.symbols.get(name)
                if symbol is not None:
                    matches.append((connection, symbol))
    if not matches:
        return None
    # Deduplicate the same (connection, symbol) hit from overlapping aliases.
    unique: dict[tuple[str, str], tuple[DevXmlConnection, DevXmlSymbol]] = {}
    for connection, symbol in matches:
        unique[(connection.name, symbol.name)] = (connection, symbol)
    resolved = list(unique.values())
    if len(resolved) > 1:
        preview = ", ".join(
            f"{symbol.name} @ {connection.name}"
            for connection, symbol in resolved[:8]
        )
        raise DevXmlError(
            f"DevXml symbol {query!r} is ambiguous ({len(resolved)} matches: "
            f"{preview}); pass the full PLC symbol name"
        )
    connection, symbol = resolved[0]
    group_id = connection_group_id(connection, tag_groups)
    return TagSpec(
        name=symbol.name,
        data_type=symbol.data_type,
        connection=connection.name,
        address=symbol.address,
        length=symbol.length,
        group=group_id if group_id in tag_groups else None,
        comment=symbol.comment,
        cycle=None,
    )


def ensure_devxml_tag(
    con: Any,
    project_dir: str | Path,
    query: str,
) -> TagSpec | None:
    """Write a symbol resolved from ``DevXml`` into ``Tags`` and return it.

    The row is inserted directly with only the deployed ``Tags`` columns so an
    old project revision is never altered schema-wise during a patch.  This
    keeps the patch audit's untouched-table invariant intact.
    """

    connections = connection_metadata_from_con(con)
    tag_groups = tag_group_names(con)
    spec = resolve_devxml_tag_spec(connections, tag_groups, project_dir, query)
    if spec is None:
        return None
    connection = next(
        (item for item in connections if item.name == spec.connection), None
    )
    if connection is None or spec.connection is None:
        raise DevXmlError(
            f"DevXml symbol {spec.name!r} has no matching connection"
        )
    try:
        columns = set(table_columns(con, "Tags"))
    except Exception as exc:  # noqa: BLE001
        raise DevXmlError(f"cannot read Tags columns: {exc}") from exc
    if not columns:
        raise DevXmlError("the project has no 'Tags' table")
    group_id = (
        int(spec.group)
        if isinstance(spec.group, int) and not isinstance(spec.group, bool)
        and int(spec.group) > 0
        else default_tag_group_id(con)
    )
    tag_id = next_positive_id(con, "Tags")
    try:
        values = build_tag_row_values(
            spec,
            tag_id=tag_id,
            connection_id=connection.id,
            driver=connection.driver,
            group_id=group_id,
            cycle_id=resolve_cycle_id(con, spec.cycle),
        )
    except EngineeringDataError as exc:
        raise DevXmlError(
            f"cannot add DevXml symbol {spec.name!r} to Tags: {exc}"
        ) from exc
    usable = {key: value for key, value in values.items() if key in columns}
    names = ", ".join(quote_identifier(key) for key in usable)
    placeholders = ", ".join("?" for _ in usable)
    try:
        con.execute(
            f'INSERT INTO "Tags" ({names}) VALUES ({placeholders})',
            tuple(usable.values()),
        )
    except Exception as exc:  # noqa: BLE001
        raise DevXmlError(
            f"cannot insert DevXml symbol {spec.name!r} into Tags: {exc}"
        ) from exc
    return spec


def _table_exists(con: Any, name: str) -> bool:
    return (
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? COLLATE NOCASE",
            (name,),
        ).fetchone()
        is not None
    )


__all__ = [
    "DevXmlConnection",
    "DevXmlError",
    "DevXmlSymbol",
    "connection_group_id",
    "connection_metadata_from_con",
    "connection_metadata_from_project",
    "connection_metadata_to_map",
    "ensure_devxml_tag",
    "project_tag_groups_from_project",
    "resolve_devxml_tag_spec",
]
