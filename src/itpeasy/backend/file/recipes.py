"""Recipe tables (``RecipeList`` + ``Elements`` + ``DataRecords``, v0.4).

Verified V1R7C03SPC2 layout (``PRAGMA table_info`` on ``examples/recipe`` and
``examples/Recipe_func``):

* ``RecipeList``: Name, DisplayName, Id (autoincrement), Version,
  StorageLocation, Path, SynchronizeOffline (default 3), SynchronizeConnection
  (default -1), Infotext, FolderId (default -1), Password, NumOfElements,
  NumOfDataRecords.  The deployed revisions disagree about the physical order
  of the trailing columns (``Password`` before/after ``NumOf*``), so every
  statement names its columns and is intersected with the deployed set.
* ``Elements``: Id, Name, DisplayName, TagId, DefaultValue (TEXT, default
  ``'0'``), Decimal, Infotext, RecipeId, TagType, ArrayCount, OldArrayCount,
  TagLength.  The vendor rows use ``TagType=3`` (Word/Int16) and
  ``TagLength=2`` with per-recipe ``Id`` 1..N.
* ``DataRecords``: Name, DisplayName, Id, Data, recipeId, UpdateDisplayName.
  ``Data`` is ``u32BE declared byte length + zlib.compress(u16LE values)`` —
  verified against both vendor recipe projects (see the reference
  ``round14_controls.encode_datarecord_values`` implementation).  Records use
  per-recipe ``Id`` 1..N.
* ``DisplayName`` columns carry the vendor ``<i18n>`` XML payload for the
  three baseline languages.  Plain strings passed through the DSL are wrapped
  in that XML shape; an already-formed ``<i18n>`` payload is stored verbatim.

The writer only accepts 16-bit integer variables (``Tags.DataType`` 3 Word/
Int16 or 4 UInt16 with ``Length=2``) because the record payload stores one
unsigned 16-bit value per element.  Element ``TagType``/``TagLength`` are
copied from the bound ``Tags`` row, never invented.
"""

from __future__ import annotations

from collections.abc import Iterable as AbcIterable
from dataclasses import dataclass, field
from pathlib import Path
import struct
from typing import Any, Iterable
import xml.sax.saxutils as saxutils
import zlib

from .codec import NativeSqliteCodec
from .connections import (
    next_positive_id,
    quote_identifier,
    table_columns,
    table_exists,
)

#: ``Elements.TagType`` values accepted by the u16 record codec: 3 Word/Int16,
#: 4 UInt16.
ELEMENT_TAG_DATA_TYPE_CODES = frozenset({3, 4})

DEFAULT_SYNCHRONIZE_OFFLINE = 3
DEFAULT_SYNCHRONIZE_CONNECTION = -1
DEFAULT_FOLDER_ID = -1
DEFAULT_DECIMAL = 0
DEFAULT_UPDATE_DISPLAY_NAME = 0
NAME_MAX_LENGTH = 64

_RECIPE_KEYS = frozenset(
    {
        "name",
        "elements",
        "records",
        "display_name",
        "version",
        "storage_location",
        "path",
        "synchronize_offline",
        "synchronize_connection",
        "infotext",
        "folder_id",
        "password",
    }
)

_ELEMENT_KEYS = frozenset(
    {
        "name",
        "tag",
        "default_value",
        "decimal",
        "display_name",
        "infotext",
    }
)

_RECORD_KEYS = frozenset(
    {"values", "name", "display_name", "update_display_name"}
)

_RECIPE_I18N = (
    "<i18n>\n"
    "    <text lang='i18n_1'>{en}</text>\n"
    "    <text lang='i18n_2'>{zh}</text>\n"
    "    <text lang='i18n_3'>{zh}</text>\n"
    "</i18n>\n"
)

_ELEMENT_I18N = (
    "<i18n>\t\t\t\t\t\t\t <text lang='i18n_1'>{en}</text>"
    "\t\t\t\t\t\t\t <text lang='i18n_2'>{zh}</text>"
    "\t\t\t\t\t\t\t <text lang='i18n_3'>{zh}</text>"
    "\t\t\t\t\t\t\t </i18n>"
)

_RECORD_I18N = (
    "<i18n>\t\t\t\t\t   <text lang='i18n_1'>{en}</text>"
    "\t\t\t\t\t   <text lang='i18n_2'>{zh}</text>"
    "\t\t\t\t\t   <text lang='i18n_3'>{zh}</text>"
    "\t\t\t\t\t   </i18n>"
)


class HmiprojRecipeError(ValueError):
    """Raised when a recipe definition cannot be encoded or written safely."""


@dataclass(slots=True)
class RecipeElementSpec:
    """One recipe element bound to a 16-bit integer variable."""

    name: str
    tag: str | int
    default_value: str | int | float = "0"
    decimal: int = DEFAULT_DECIMAL
    display_name: str | None = None
    infotext: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecipeElementSpec":
        if not isinstance(data, dict):
            raise HmiprojRecipeError(
                f"recipe element spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _ELEMENT_KEYS
        if unknown:
            raise HmiprojRecipeError(
                f"recipe element spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_ELEMENT_KEYS)})"
            )
        return cls(**data)


@dataclass(slots=True)
class RecipeRecordSpec:
    """One predefined ``DataRecords`` row (values in element declaration order)."""

    values: list[int]
    name: str | None = None
    display_name: str | None = None
    update_display_name: int = DEFAULT_UPDATE_DISPLAY_NAME

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecipeRecordSpec":
        if not isinstance(data, dict):
            raise HmiprojRecipeError(
                f"recipe record spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _RECORD_KEYS
        if unknown:
            raise HmiprojRecipeError(
                f"recipe record spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_RECORD_KEYS)})"
            )
        return cls(**data)


@dataclass(slots=True)
class RecipeSpec:
    """One ``RecipeList`` row plus its elements and predefined records.

    ``elements`` accepts :class:`RecipeElementSpec` objects, dicts, or bare
    tag-name strings (the reference DSL shorthand: name = bound variable).
    ``records`` accepts :class:`RecipeRecordSpec` objects, dicts, or bare
    value rows (automatic ``DataRecord_N`` name).  Records must carry one
    0..65535 integer per element.
    """

    name: str
    elements: list[RecipeElementSpec | dict[str, Any] | str] = field(
        default_factory=list
    )
    records: list[RecipeRecordSpec | dict[str, Any] | list[int]] = field(
        default_factory=list
    )
    display_name: str | None = None
    version: str | None = None
    storage_location: str | None = None
    path: str | None = None
    synchronize_offline: int = DEFAULT_SYNCHRONIZE_OFFLINE
    synchronize_connection: int = DEFAULT_SYNCHRONIZE_CONNECTION
    infotext: str = ""
    folder_id: int = DEFAULT_FOLDER_ID
    password: bytes | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecipeSpec":
        if not isinstance(data, dict):
            raise HmiprojRecipeError(
                f"recipe spec must be a mapping (got {type(data).__name__})"
            )
        unknown = set(data) - _RECIPE_KEYS
        if unknown:
            raise HmiprojRecipeError(
                f"recipe spec has unknown keys {sorted(unknown)} "
                f"(supported: {sorted(_RECIPE_KEYS)})"
            )
        return cls(**data)


@dataclass(slots=True)
class _PreparedRecipe:
    name: str
    recipe_values: dict[str, Any]
    element_rows: list[dict[str, Any]]
    record_rows: list[dict[str, Any]]


def encode_datarecord_values(values: Iterable[int]) -> bytes:
    """Encode ``DataRecords.Data``: ``u32BE length + zlib(u16LE values)``."""

    if isinstance(values, (str, bytes)) or not isinstance(values, AbcIterable):
        raise HmiprojRecipeError("data record values must be a list of integers")
    payload_parts: list[bytes] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int):
            raise HmiprojRecipeError(
                f"data record value {value!r} must be an integer in 0..65535"
            )
        if not 0 <= value <= 0xFFFF:
            raise HmiprojRecipeError(
                f"data record value {value!r} must be in 0..65535"
            )
        payload_parts.append(struct.pack("<H", value))
    payload = b"".join(payload_parts)
    if not payload:
        raise HmiprojRecipeError("a data record needs at least one element value")
    return struct.pack(">I", len(payload)) + zlib.compress(payload)


def decode_datarecord_values(data: bytes) -> list[int]:
    """Decode ``DataRecords.Data`` back into element values."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise HmiprojRecipeError("DataRecords.Data must be a bytes-like value")
    raw = bytes(data)
    if len(raw) < 4:
        raise HmiprojRecipeError("DataRecords.Data is shorter than its u32 header")
    try:
        (declared,) = struct.unpack_from(">I", raw, 0)
        payload = zlib.decompress(raw[4:])
    except (struct.error, zlib.error) as exc:
        raise HmiprojRecipeError(
            f"DataRecords.Data is not u32BE length + zlib: {exc}"
        ) from exc
    if len(payload) != declared or declared % 2:
        raise HmiprojRecipeError(
            "DataRecords.Data declaration/length mismatch "
            f"(declared {declared}, decompressed {len(payload)})"
        )
    return [
        struct.unpack_from("<H", payload, offset)[0]
        for offset in range(0, declared, 2)
    ]


def _normalize_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HmiprojRecipeError(f"{where}.name must be a non-empty string")
    if len(value) > NAME_MAX_LENGTH:
        raise HmiprojRecipeError(
            f"{where}.name must be at most {NAME_MAX_LENGTH} characters"
        )
    return value


def _optional_text(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HmiprojRecipeError(f"{where} must be a string or null")
    return value


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise HmiprojRecipeError(f"{where} must be a string")
    return value


def _integer(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HmiprojRecipeError(f"{where} must be an integer")
    return value


def _display_name(
    value: str | None,
    name: str,
    template: str,
    where: str,
) -> str:
    text = value if value is not None else name
    text = _text(text, where)
    if text.lstrip().startswith("<i18n"):
        return text
    escaped = saxutils.escape(text)
    return template.format(en=escaped, zh=escaped)


def _default_value_text(value: Any, where: str) -> str:
    if isinstance(value, bool):
        raise HmiprojRecipeError(f"{where} must be a string or number")
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:g}"
    raise HmiprojRecipeError(f"{where} must be a string or number")


def _resolve_tag_info(
    con: Any,
    ref: Any,
    tag_ids: dict[str, int] | None,
    where: str,
) -> dict[str, Any]:
    if isinstance(ref, bool) or ref is None:
        raise HmiprojRecipeError(f"{where}.tag must be a tag name or positive id")
    if not table_exists(con, "Tags"):
        raise HmiprojRecipeError(
            f"{where}.tag is set, but the project has no 'Tags' table"
        )
    columns = set(table_columns(con, "Tags"))
    fields = ["Id", "Name", "DataType"]
    fields.append("Length" if "Length" in columns else "-1 AS Length")
    fields.append("ArrayCount" if "ArrayCount" in columns else "1 AS ArrayCount")
    select_tag = f'SELECT {", ".join(fields)} FROM "Tags" '

    def fetch(sql: str, args: tuple[Any, ...]) -> Any:
        return con.execute(select_tag + sql, args).fetchone()

    row: Any = None
    if isinstance(ref, int):
        if ref <= 0:
            raise HmiprojRecipeError(f"{where}.tag id must be positive")
        row = fetch("WHERE Id = ?", (ref,))
        if row is None:
            raise HmiprojRecipeError(f"{where}: Tags.Id {ref} does not exist")
    elif isinstance(ref, str) and ref.strip():
        if tag_ids is not None and ref in tag_ids:
            tag_id = tag_ids[ref]
            if isinstance(tag_id, bool) or not isinstance(tag_id, int) or tag_id <= 0:
                raise HmiprojRecipeError(
                    f"{where}: tag_ids[{ref!r}] must be a positive integer"
                )
            row = fetch("WHERE Id = ?", (tag_id,))
            if row is None:
                raise HmiprojRecipeError(
                    f"{where}: tag {ref!r} maps to Id {tag_id}, but no Tags "
                    "row exists"
                )
            if row[1] != ref:
                raise HmiprojRecipeError(
                    f"{where}: tag {ref!r} maps to Id {tag_id}, but that row "
                    f"is {row[1]!r}"
                )
        else:
            row = fetch(
                "WHERE Name = ? AND Id > 0 ORDER BY Id LIMIT 1", (ref,)
            )
            if row is None:
                raise HmiprojRecipeError(
                    f"{where} references undeclared tag {ref!r}"
                )
    else:
        raise HmiprojRecipeError(f"{where}.tag must be a tag name or positive id")

    data_type = int(row[2] or 0)
    if data_type not in ELEMENT_TAG_DATA_TYPE_CODES:
        raise HmiprojRecipeError(
            f"{where}: recipe elements need a 16-bit integer tag "
            f"(DataType 3/4), {row[1]!r} has DataType={data_type}"
        )
    length = int(row[3] or -1)
    if length != 2:
        raise HmiprojRecipeError(
            f"{where}: recipe elements need a 2-byte tag, {row[1]!r} has "
            f"Length={length}"
        )
    array_count = int(row[4] or 1)
    if array_count != 1:
        raise HmiprojRecipeError(
            f"{where}: recipe elements require scalar tags, {row[1]!r} has "
            f"ArrayCount={array_count}"
        )
    return {
        "id": int(row[0]),
        "name": str(row[1]),
        "data_type": data_type,
        "length": length,
    }


def _prepare_recipe(
    con: Any,
    spec: RecipeSpec,
    tag_ids: dict[str, int] | None,
    index: int,
) -> _PreparedRecipe:
    where = f"recipes[{index}]"
    if not isinstance(spec, RecipeSpec):
        raise HmiprojRecipeError(
            f"{where} must be RecipeSpec or dict (got {type(spec).__name__})"
        )
    name = _normalize_name(spec.name, where)
    where = f"recipe {name!r}"

    raw_elements = spec.elements
    if isinstance(raw_elements, (str, bytes)) or not isinstance(
        raw_elements, AbcIterable
    ):
        raise HmiprojRecipeError(f"{where}.elements must be a list")
    element_rows: list[dict[str, Any]] = []
    element_names: set[str] = set()
    for element_index, item in enumerate(raw_elements):
        element_where = f"{where}.elements[{element_index}]"
        if isinstance(item, str):
            # Reference DSL shorthand: a bare tag name is both the element
            # name and the bound variable.
            element = RecipeElementSpec(name=item, tag=item)
        elif isinstance(item, dict):
            element = RecipeElementSpec.from_dict(item)
        else:
            element = item
        if not isinstance(element, RecipeElementSpec):
            raise HmiprojRecipeError(
                f"{element_where} must be RecipeElementSpec or dict "
                f"(got {type(item).__name__})"
            )
        element_name = _normalize_name(element.name, element_where)
        if element_name in element_names:
            raise HmiprojRecipeError(
                f"{where}.elements: duplicate element name {element_name!r}"
            )
        element_names.add(element_name)
        tag_info = _resolve_tag_info(
            con, element.tag, tag_ids, element_where
        )
        decimal = _integer(element.decimal, f"{element_where}.decimal")
        if decimal < 0:
            raise HmiprojRecipeError(
                f"{element_where}.decimal must be non-negative"
            )
        element_rows.append(
            {
                "Id": element_index + 1,
                "Name": element_name,
                "DisplayName": _display_name(
                    element.display_name,
                    element_name,
                    _ELEMENT_I18N,
                    f"{element_where}.display_name",
                ),
                "TagId": int(tag_info["id"]),
                "DefaultValue": _default_value_text(
                    element.default_value, f"{element_where}.default_value"
                ),
                "Decimal": decimal,
                "Infotext": _text(
                    element.infotext, f"{element_where}.infotext"
                ),
                "TagType": int(tag_info["data_type"]),
                "ArrayCount": 1,
                "OldArrayCount": 1,
                "TagLength": int(tag_info["length"]),
            }
        )

    raw_records = spec.records
    if isinstance(raw_records, (str, bytes)) or not isinstance(
        raw_records, AbcIterable
    ):
        raise HmiprojRecipeError(f"{where}.records must be a list")
    record_rows: list[dict[str, Any]] = []
    for record_index, item in enumerate(raw_records):
        record_where = f"{where}.records[{record_index}]"
        if isinstance(item, (list, tuple)):
            # Reference DSL shorthand: a bare value row uses an automatic name.
            record = RecipeRecordSpec(values=list(item))
        elif isinstance(item, dict):
            record = RecipeRecordSpec.from_dict(item)
        else:
            record = item
        if not isinstance(record, RecipeRecordSpec):
            raise HmiprojRecipeError(
                f"{record_where} must be RecipeRecordSpec or dict "
                f"(got {type(item).__name__})"
            )
        values = record.values
        if isinstance(values, (str, bytes)) or not isinstance(values, AbcIterable):
            raise HmiprojRecipeError(
                f"{record_where}.values must be a list of integers"
            )
        value_list = list(values)
        if len(value_list) != len(element_rows):
            raise HmiprojRecipeError(
                f"{record_where}: {len(value_list)} values for "
                f"{len(element_rows)} elements"
            )
        record_name = record.name if record.name is not None else (
            f"DataRecord_{record_index + 1}"
        )
        record_name = _normalize_name(record_name, record_where)
        update_display_name = record.update_display_name
        if isinstance(update_display_name, bool):
            update_display_name = 1 if update_display_name else 0
        else:
            update_display_name = _integer(
                update_display_name, f"{record_where}.update_display_name"
            )
        if update_display_name not in (0, 1):
            raise HmiprojRecipeError(
                f"{record_where}.update_display_name must be 0 or 1"
            )
        record_rows.append(
            {
                "Name": record_name,
                "DisplayName": _display_name(
                    record.display_name,
                    record_name,
                    _RECORD_I18N,
                    f"{record_where}.display_name",
                ),
                "Id": record_index + 1,
                "Data": encode_datarecord_values(value_list),
                "UpdateDisplayName": update_display_name,
            }
        )

    synchronize_offline = _integer(
        spec.synchronize_offline, f"{where}.synchronize_offline"
    )
    synchronize_connection = _integer(
        spec.synchronize_connection, f"{where}.synchronize_connection"
    )
    folder_id = _integer(spec.folder_id, f"{where}.folder_id")
    password = spec.password
    if password is not None and not isinstance(
        password, (bytes, bytearray, memoryview)
    ):
        raise HmiprojRecipeError(f"{where}.password must be bytes or null")
    recipe_values = {
        "Name": name,
        "DisplayName": _display_name(
            spec.display_name, name, _RECIPE_I18N, f"{where}.display_name"
        ),
        "Version": _optional_text(spec.version, f"{where}.version"),
        "StorageLocation": (
            None
            if spec.storage_location is None
            else str(spec.storage_location)
        ),
        "Path": _optional_text(spec.path, f"{where}.path"),
        "SynchronizeOffline": synchronize_offline,
        "SynchronizeConnection": synchronize_connection,
        "Infotext": _text(spec.infotext, f"{where}.infotext"),
        "FolderId": folder_id,
        "Password": None if password is None else bytes(password),
        "NumOfElements": len(element_rows),
        "NumOfDataRecords": len(record_rows),
    }
    return _PreparedRecipe(
        name=name,
        recipe_values=recipe_values,
        element_rows=element_rows,
        record_rows=record_rows,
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


def write_recipes(
    con: Any,
    recipes: Iterable[RecipeSpec | dict[str, Any]],
    *,
    tag_ids: dict[str, int] | None = None,
    connection_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Insert or update every declared recipe; return ``name -> RecipeList.Id``.

    Recipe identity is ``RecipeList.Name`` among positive ids.  Re-running a
    recipe rewrites its ``Elements`` and ``DataRecords`` rows and refreshes
    ``NumOfElements``/``NumOfDataRecords``; other recipes are untouched.  The
    vendor ``Id = -1`` system row is never modified.

    ``connection_ids`` is accepted for call-site symmetry with the tag and
    connection writers.  Recipe rows store only ``Tags.Id`` (``Elements.TagId``
    has a foreign key to ``Tags``), so it does not alter the payload.
    """

    if not table_exists(con, "RecipeList"):
        raise HmiprojRecipeError("the project has no 'RecipeList' table")
    if not table_exists(con, "Elements"):
        raise HmiprojRecipeError("the project has no 'Elements' table")
    if not table_exists(con, "DataRecords"):
        raise HmiprojRecipeError("the project has no 'DataRecords' table")
    if isinstance(recipes, (str, bytes)) or not isinstance(recipes, AbcIterable):
        raise HmiprojRecipeError("recipes must be a list of recipe specs")
    prepared: list[_PreparedRecipe] = []
    seen: set[str] = set()
    for index, item in enumerate(recipes):
        spec = RecipeSpec.from_dict(item) if isinstance(item, dict) else item
        if not isinstance(spec, RecipeSpec):
            raise HmiprojRecipeError(
                f"recipes[{index}] must be RecipeSpec or dict "
                f"(got {type(item).__name__})"
            )
        recipe = _prepare_recipe(con, spec, tag_ids, index)
        if recipe.name in seen:
            raise HmiprojRecipeError(f"duplicate recipe name {recipe.name!r}")
        seen.add(recipe.name)
        prepared.append(recipe)

    recipe_columns = set(table_columns(con, "RecipeList"))
    element_columns = set(table_columns(con, "Elements"))
    record_columns = set(table_columns(con, "DataRecords"))
    ids: dict[str, int] = {}
    for recipe in prepared:
        row = con.execute(
            'SELECT Id FROM "RecipeList" WHERE Name = ? AND Id > 0 '
            "ORDER BY Id LIMIT 1",
            (recipe.name,),
        ).fetchone()
        if row is not None:
            recipe_id = int(row[0])
            _update_row(
                con, "RecipeList", recipe_id, recipe.recipe_values,
                recipe_columns,
            )
        else:
            recipe_id = next_positive_id(con, "RecipeList")
            payload = dict(recipe.recipe_values)
            payload["Id"] = recipe_id
            _insert_row(con, "RecipeList", payload, recipe_columns)
        con.execute(
            'DELETE FROM "Elements" WHERE RecipeId = ?', (recipe_id,)
        )
        con.execute(
            'DELETE FROM "DataRecords" WHERE "recipeId" = ?', (recipe_id,)
        )
        for element in recipe.element_rows:
            payload = dict(element)
            payload["RecipeId"] = recipe_id
            _insert_row(con, "Elements", payload, element_columns)
        for record in recipe.record_rows:
            payload = dict(record)
            payload["recipeId"] = recipe_id
            _insert_row(con, "DataRecords", payload, record_columns)
        ids[recipe.name] = recipe_id
    return ids


def read_recipes(con: Any) -> list[dict[str, Any]]:
    """Return recipes with nested ``Elements``/``DataRecords`` rows.

    Scalar keys keep the vendor column names.  Each nested element additionally
    carries ``TagName``; each record additionally carries ``Values`` decoded
    from ``DataRecords.Data`` (``[]`` when the blob is NULL).
    """

    if not table_exists(con, "RecipeList"):
        return []
    recipe_columns = table_columns(con, "RecipeList")
    rows = con.execute('SELECT * FROM "RecipeList" ORDER BY Id').fetchall()
    tag_names: dict[int, str] = {}
    if table_exists(con, "Tags"):
        tag_names = {
            int(row_id): str(name)
            for row_id, name in con.execute(
                'SELECT Id, Name FROM "Tags" WHERE Id > 0'
            ).fetchall()
            if name is not None
        }
    element_columns = (
        table_columns(con, "Elements") if table_exists(con, "Elements") else []
    )
    record_columns = (
        table_columns(con, "DataRecords")
        if table_exists(con, "DataRecords")
        else []
    )
    recipes: list[dict[str, Any]] = []
    for row in rows:
        recipe = dict(zip(recipe_columns, row))
        recipe_id = int(recipe.get("Id") or 0)
        elements: list[dict[str, Any]] = []
        if element_columns:
            for element_row in con.execute(
                'SELECT * FROM "Elements" WHERE RecipeId = ? ORDER BY Id',
                (recipe_id,),
            ).fetchall():
                element = dict(zip(element_columns, element_row))
                tag_id = element.get("TagId")
                element["TagName"] = (
                    tag_names.get(int(tag_id)) if tag_id is not None else None
                )
                elements.append(element)
        records: list[dict[str, Any]] = []
        if record_columns:
            for record_row in con.execute(
                'SELECT * FROM "DataRecords" WHERE "recipeId" = ? ORDER BY Id',
                (recipe_id,),
            ).fetchall():
                record = dict(zip(record_columns, record_row))
                data = record.get("Data")
                record["Values"] = (
                    [] if data is None else decode_datarecord_values(data)
                )
                records.append(record)
        recipe["Elements"] = elements
        recipe["DataRecords"] = records
        recipes.append(recipe)
    return recipes


def write_recipes_to_hmiproj(
    src: str | Path,
    out: str | Path,
    recipes: Iterable[RecipeSpec | dict[str, Any]],
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
    tag_ids: dict[str, int] | None = None,
    connection_ids: dict[str, int] | None = None,
) -> dict[str, int]:
    """Write recipes into an encrypted copy of ``src`` at ``out``."""

    recipe_items = list(recipes)
    if not recipe_items:
        raise HmiprojRecipeError("write_recipes_to_hmiproj needs at least one recipe")
    effective_codec = codec or NativeSqliteCodec()
    with effective_codec.open_working_db(
        Path(src), out=Path(out), write=True, force=force
    ) as con:
        return write_recipes(
            con,
            recipe_items,
            tag_ids=tag_ids,
            connection_ids=connection_ids,
        )


__all__ = [
    "DEFAULT_SYNCHRONIZE_CONNECTION",
    "DEFAULT_SYNCHRONIZE_OFFLINE",
    "ELEMENT_TAG_DATA_TYPE_CODES",
    "HmiprojRecipeError",
    "RecipeElementSpec",
    "RecipeRecordSpec",
    "RecipeSpec",
    "decode_datarecord_values",
    "encode_datarecord_values",
    "read_recipes",
    "write_recipes",
    "write_recipes_to_hmiproj",
]