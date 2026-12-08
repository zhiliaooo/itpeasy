"""Manage the vendor 32-language ``i18n`` table of an InoTouchPad project.

Verified V1R7C03SPC2 layout (``PRAGMA table_info('i18n')`` on the installed
``examples/button/button.hmiproj``)::

    i18n(Id, ClassName, RefId, propName, i18n_1 .. i18n_32)

``i18n_1`` is ``en_US``, ``i18n_2`` is ``zh_CN`` and ``i18n_3`` is ``zh_TW``;
the remaining columns carry the other 29 vendor locales.  Editor-saved rows
keep their translated strings in these columns, while the ``Text`` columns of
the alarm tables may additionally carry an ``<i18n>`` XML copy.

The module is database-agnostic on purpose: every public reader/writer takes a
plain ``sqlite3.Connection`` (the M0 plaintext working copy, or a stdlib
in-memory database in tests).  The two file-level wrappers run through
:class:`~itpeasy.backend.file.codec.NativeSqliteCodec.open_working_db`, so an
encrypted ``.hmiproj`` is only ever touched through a temporary plaintext copy.

``ScreenScene`` rows reference ``Screen.Id`` (a widget row); the companion
``screen_name``/``control_name`` fields are resolved through
``Screen.ScreenId -> ScreenList.Id`` so exported entries are readable by both
humans and AI clients without a second lookup.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from .codec import NativeSqliteCodec
from .connections import quote_identifier, table_columns, table_exists

#: Standard language aliases -> vendor ``i18n_<n>`` column.
LANG_ALIASES: dict[str, str] = {
    "en_us": "i18n_1",
    "en": "i18n_1",
    "zh_cn": "i18n_2",
    "zh": "i18n_2",
    "zh_tw": "i18n_3",
}

#: Every vendor language column, in numeric order.
LANG_COLUMNS: tuple[str, ...] = tuple(f"i18n_{index}" for index in range(1, 33))

_LANG_COLUMN_PATTERN = re.compile(r"^i18n_(\d+)$", re.I)


class HmiprojI18nError(ValueError):
    """Raised when ``i18n`` lookups or updates cannot be performed safely."""


@dataclass(slots=True)
class I18nEntry:
    """One ``i18n`` row with only its non-empty translations."""

    entry_id: int
    class_name: str
    ref_id: str | None
    prop_name: str
    translations: dict[str, str]
    screen_name: str | None = None
    control_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class I18nAuditReport:
    """Missing-translation audit for a set of exported entries."""

    total_entries: int
    active_languages: tuple[str, ...]
    missing_by_language: dict[str, int]
    missing_entries: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class I18nUpdateResult:
    """Outcome of a bulk translation update."""

    updated_rows: int
    updated_cells: int
    skipped_missing_ids: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Column / language resolution
# ---------------------------------------------------------------------------


def resolve_lang_column(lang: str) -> str:
    """Resolve a language alias or explicit ``i18n_1..i18n_32`` column name.

    Accepted aliases are ``en``/``en_US`` (``i18n_1``), ``zh``/``zh_CN``
    (``i18n_2``) and ``zh_TW`` (``i18n_3``), matched case-insensitively.
    Explicit column names are case-insensitive as well but must fall in the
    vendor range 1..32.
    """

    if not isinstance(lang, str) or not lang.strip():
        raise HmiprojI18nError(
            "lang must be a non-empty language code (e.g. 'zh_CN', 'en_US') "
            "or an i18n column name"
        )
    text = lang.strip()
    alias = LANG_ALIASES.get(text.lower())
    if alias is not None:
        return alias
    match = _LANG_COLUMN_PATTERN.fullmatch(text)
    if match is not None:
        index = int(match.group(1))
        if 1 <= index <= 32:
            return f"i18n_{index}"
    raise HmiprojI18nError(
        f"unsupported lang {lang!r} (use en_US, zh_CN, zh_TW, or i18n_1..i18n_32)"
    )


def _deployed_i18n_columns(con: sqlite3.Connection) -> list[str]:
    """Return the deployed ``i18n_1..i18n_32`` columns, numerically sorted."""

    if not table_exists(con, "i18n"):
        raise HmiprojI18nError("the project has no 'i18n' table")
    present: list[tuple[int, str]] = []
    for column in table_columns(con, "i18n"):
        match = _LANG_COLUMN_PATTERN.fullmatch(column)
        if match is None:
            continue
        index = int(match.group(1))
        if 1 <= index <= 32:
            present.append((index, f"i18n_{index}"))
    present.sort()
    columns = [column for _index, column in present]
    if not columns:
        raise HmiprojI18nError("the 'i18n' table has no i18n_1..i18n_32 columns")
    return columns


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


def _text_value(value: Any) -> str | None:
    """Return ``value`` as text unless it is NULL or blank; blank cells stay empty."""

    if value is None:
        return None
    text = str(value)
    if text.strip() == "":
        return None
    return text


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def _screen_scene_names(
    con: sqlite3.Connection, control_ids: Sequence[int]
) -> dict[int, tuple[str | None, str | None]]:
    """Map ``Screen.Id`` -> (screen name, control name) for ``ScreenScene`` rows."""

    ids = sorted({int(item) for item in control_ids})
    if not ids:
        return {}
    if not table_exists(con, "Screen") or not table_exists(con, "ScreenList"):
        return {}
    placeholders = ", ".join("?" for _ in ids)
    try:
        rows = con.execute(
            'SELECT s.Id, sl.Name, s.Name FROM "Screen" s '
            'LEFT JOIN "ScreenList" sl ON sl.Id = s.ScreenId '
            f"WHERE s.Id IN ({placeholders})",
            tuple(ids),
        ).fetchall()
    except sqlite3.Error:
        return {}
    resolved: dict[int, tuple[str | None, str | None]] = {}
    for control_id, screen_name, control_name in rows:
        resolved[int(control_id)] = (
            None if screen_name is None else str(screen_name),
            None if control_name is None else str(control_name),
        )
    return resolved


def _numeric_ref_id(ref_id: str | None) -> int | None:
    if ref_id is None:
        return None
    text = ref_id.strip()
    if not text:
        return None
    if text[0] in "+-":
        text = text[1:]
    if not text.isdigit():
        return None
    try:
        return int(ref_id.strip())
    except ValueError:
        return None


def export_i18n_entries(
    con: sqlite3.Connection,
    *,
    class_names: Sequence[str] | None = None,
    include_system: bool = False,
) -> list[I18nEntry]:
    """Read ``i18n`` rows into :class:`I18nEntry` objects.

    * ``include_system=False`` (default) hides the system rows with a negative
      ``Id`` (the built-in dialog texts).
    * ``class_names`` restricts the export to those exact ``ClassName`` values.
    * ``ScreenScene`` rows with a numeric ``RefId`` gain ``screen_name`` and
      ``control_name`` by joining ``Screen`` and ``ScreenList``.
    """

    columns = _deployed_i18n_columns(con)
    allowed = None if class_names is None else set(str(name) for name in class_names)

    cursor = con.execute('SELECT * FROM "i18n" ORDER BY Id')
    names = _column_names(cursor)
    entries: list[I18nEntry] = []
    pending_names: list[tuple[I18nEntry, int]] = []
    for values in cursor.fetchall():
        row = dict(zip(names, values))
        try:
            entry_id = int(_row_get(row, "Id"))
        except (TypeError, ValueError):
            continue
        if not include_system and entry_id < 0:
            continue
        class_name = str(_row_get(row, "ClassName") or "")
        if allowed is not None and class_name not in allowed:
            continue
        ref_value = _row_get(row, "RefId")
        ref_id = None if ref_value is None else str(ref_value)
        if ref_id is not None and ref_id.strip() == "":
            ref_id = None
        prop_name = str(_row_get(row, "propName") or "")
        translations: dict[str, str] = {}
        for column in columns:
            text = _text_value(_row_get(row, column))
            if text is not None:
                translations[column] = text
        entry = I18nEntry(
            entry_id=entry_id,
            class_name=class_name,
            ref_id=ref_id,
            prop_name=prop_name,
            translations=translations,
        )
        entries.append(entry)
        if class_name == "ScreenScene":
            control_id = _numeric_ref_id(ref_id)
            if control_id is not None:
                pending_names.append((entry, control_id))

    if pending_names:
        resolved = _screen_scene_names(
            con, [control_id for _entry, control_id in pending_names]
        )
        for entry, control_id in pending_names:
            names_for_control = resolved.get(control_id)
            if names_for_control is None:
                continue
            entry.screen_name, entry.control_name = names_for_control
    return entries


def audit_i18n_completeness(
    entries: Sequence[I18nEntry],
    required_langs: Sequence[str],
) -> I18nAuditReport:
    """Report missing translations for every required language column."""

    columns: list[str] = []
    for lang in required_langs:
        column = resolve_lang_column(lang)
        if column not in columns:
            columns.append(column)
    missing_by_language: dict[str, int] = {column: 0 for column in columns}
    missing_entries: list[dict[str, Any]] = []
    for entry in entries:
        for column in columns:
            if entry.translations.get(column):
                continue
            missing_by_language[column] += 1
            missing_entries.append(
                {
                    "entry_id": entry.entry_id,
                    "class_name": entry.class_name,
                    "ref_id": entry.ref_id,
                    "prop_name": entry.prop_name,
                    "screen_name": entry.screen_name,
                    "control_name": entry.control_name,
                    "language": column,
                }
            )
    return I18nAuditReport(
        total_entries=len(entries),
        active_languages=tuple(columns),
        missing_by_language=missing_by_language,
        missing_entries=tuple(missing_entries),
    )


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


def _resolve_named_i18n_row(
    con: sqlite3.Connection, update: dict[str, Any], index: int
) -> int:
    """Resolve ``(screen, control, prop_name)`` to the ``i18n`` row id."""

    screen = update.get("screen")
    control = update.get("control")
    prop_name = update.get("prop_name", "text")
    if not isinstance(screen, str) or not screen.strip():
        raise HmiprojI18nError(
            f"updates[{index}]: an update needs 'entry_id' or a non-empty "
            "'screen' plus 'control'"
        )
    if not isinstance(control, str) or not control.strip():
        raise HmiprojI18nError(
            f"updates[{index}]: control must be a non-empty string"
        )
    if not isinstance(prop_name, str) or not prop_name.strip():
        raise HmiprojI18nError(
            f"updates[{index}]: prop_name must be a non-empty string"
        )
    for table in ("ScreenList", "Screen"):
        if not table_exists(con, table):
            raise HmiprojI18nError(f"the project has no {table!r} table")

    screen_rows = con.execute(
        'SELECT Id FROM "ScreenList" WHERE Name = ?', (screen.strip(),)
    ).fetchall()
    if not screen_rows:
        raise HmiprojI18nError(
            f"updates[{index}]: screen {screen!r} not found"
        )
    if len(screen_rows) > 1:
        raise HmiprojI18nError(
            f"updates[{index}]: screen {screen!r} is ambiguous "
            f"({len(screen_rows)} matches)"
        )
    screen_id = int(screen_rows[0][0])
    control_rows = con.execute(
        'SELECT Id FROM "Screen" WHERE ScreenId = ? AND Name = ?',
        (screen_id, control.strip()),
    ).fetchall()
    if not control_rows:
        raise HmiprojI18nError(
            f"updates[{index}]: control {control!r} not found on screen "
            f"{screen!r}"
        )
    if len(control_rows) > 1:
        raise HmiprojI18nError(
            f"updates[{index}]: control {control!r} on screen {screen!r} is "
            f"ambiguous ({len(control_rows)} matches)"
        )
    control_id = int(control_rows[0][0])
    row = con.execute(
        'SELECT Id FROM "i18n" WHERE ClassName = ? AND RefId = ? AND propName = ? '
        "ORDER BY Id",
        ("ScreenScene", str(control_id), prop_name.strip()),
    ).fetchone()
    if row is None:
        raise HmiprojI18nError(
            f"updates[{index}]: control {screen!r}/{control!r} has no i18n row "
            f"for propName {prop_name.strip()!r}"
        )
    return int(row[0])


def _resolved_translations(
    update: dict[str, Any],
    index: int,
    deployed: set[str],
) -> dict[str, Any]:
    """Validate and normalize the ``translations`` payload of one update."""

    translations = update.get("translations")
    if translations is None:
        lang = update.get("lang")
        if lang is not None:
            translations = {lang: update.get("text")}
    if translations is None:
        return {}
    if not isinstance(translations, dict):
        raise HmiprojI18nError(
            f"updates[{index}]: 'translations' must be an object"
        )
    resolved: dict[str, Any] = {}
    for lang, value in translations.items():
        column = resolve_lang_column(lang)
        if column not in deployed:
            raise HmiprojI18nError(
                f"updates[{index}]: this project has no {column!r} column "
                f"(deployed: {', '.join(sorted(deployed))})"
            )
        if value is not None and not isinstance(value, str):
            raise HmiprojI18nError(
                f"updates[{index}]: translation for {lang!r} must be a string "
                "or null"
            )
        resolved[column] = value
    return resolved


def apply_i18n_translations(
    con: sqlite3.Connection,
    updates: Sequence[dict[str, Any]],
) -> I18nUpdateResult:
    """Update only the requested language columns.

    Each update locates a row by ``entry_id`` or by ``(screen, control,
    prop_name)`` and carries ``translations`` mapping language aliases or
    ``i18n_k`` column names to strings (``None`` clears a cell).  A missing
    ``entry_id`` is reported in ``skipped_missing_ids``; an unresolvable named
    locator raises :class:`HmiprojI18nError`.  No other language column is
    touched.
    """

    deployed = set(_deployed_i18n_columns(con))
    changed: dict[int, set[str]] = {}
    skipped: list[int] = []
    for index, update in enumerate(updates):
        if not isinstance(update, dict):
            raise HmiprojI18nError(
                f"updates[{index}] must be an object (got "
                f"{type(update).__name__})"
            )
        translations = _resolved_translations(update, index, deployed)
        if not translations:
            continue

        entry_id = update.get("entry_id")
        if entry_id is not None:
            if isinstance(entry_id, bool) or not isinstance(entry_id, int):
                raise HmiprojI18nError(
                    f"updates[{index}]: 'entry_id' must be an integer"
                )
            row = con.execute(
                'SELECT Id FROM "i18n" WHERE Id = ?', (entry_id,)
            ).fetchone()
            if row is None:
                if entry_id not in skipped:
                    skipped.append(entry_id)
                continue
            row_id = int(row[0])
        else:
            row_id = _resolve_named_i18n_row(con, update, index)

        columns = list(translations)
        quoted = ", ".join(quote_identifier(column) for column in columns)
        current = con.execute(
            f'SELECT {quoted} FROM "i18n" WHERE Id = ?', (row_id,)
        ).fetchone()
        if current is None:
            if row_id not in skipped:
                skipped.append(row_id)
            continue
        pending: dict[str, Any] = {}
        for column, value in zip(columns, current):
            if value != translations[column]:
                pending[column] = translations[column]
        if not pending:
            continue
        assignments = ", ".join(
            f"{quote_identifier(column)} = ?" for column in pending
        )
        con.execute(
            f'UPDATE "i18n" SET {assignments} WHERE Id = ?',
            tuple(pending.values()) + (row_id,),
        )
        changed.setdefault(row_id, set()).update(pending)

    return I18nUpdateResult(
        updated_rows=len(changed),
        updated_cells=sum(len(columns) for columns in changed.values()),
        skipped_missing_ids=tuple(skipped),
    )


# ---------------------------------------------------------------------------
# File-level wrappers (encrypted ``.hmiproj`` through the M0 bridge)
# ---------------------------------------------------------------------------


def export_i18n_from_hmiproj(
    src: Path,
    *,
    class_names: Sequence[str] | None = None,
    include_system: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> list[I18nEntry]:
    """Read the ``i18n`` table of an encrypted ``.hmiproj`` (source untouched)."""

    active_codec = codec if codec is not None else NativeSqliteCodec()
    with active_codec.open_working_db(Path(src), write=False) as con:
        return export_i18n_entries(
            con, class_names=class_names, include_system=include_system
        )


def apply_i18n_to_hmiproj(
    src: Path,
    out: Path,
    updates: Sequence[dict[str, Any]],
    *,
    force: bool = False,
    codec: NativeSqliteCodec | None = None,
) -> I18nUpdateResult:
    """Apply translations and deliver a verified encrypted copy at ``out``."""

    active_codec = codec if codec is not None else NativeSqliteCodec()
    with active_codec.open_working_db(
        Path(src), out=Path(out), write=True, force=force
    ) as con:
        return apply_i18n_translations(con, updates)


__all__ = [
    "LANG_ALIASES",
    "LANG_COLUMNS",
    "HmiprojI18nError",
    "I18nAuditReport",
    "I18nEntry",
    "I18nUpdateResult",
    "apply_i18n_to_hmiproj",
    "apply_i18n_translations",
    "audit_i18n_completeness",
    "export_i18n_entries",
    "export_i18n_from_hmiproj",
    "resolve_lang_column",
]