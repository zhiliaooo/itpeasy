"""Read-side model over an encrypted ``.hmiproj`` SQLite database.

Split out of :mod:`itpeasy.backend.file.project` (P31-G); the public class name,
constructor and method signatures are unchanged.
"""

from __future__ import annotations

import binascii
from pathlib import Path
from typing import Any

from ..codec import NativeSqliteCodec
from ..models import ScreenRecord
from itpeasy.qt.datastream import (
    WidgetProperty,
    encode_property_stream,
    parse_property_stream,
)
from .constants import SYSTEM_SCREEN_ID_START, TEMPLATE_ID_MAX, WIDGET_ID_LIMIT
from .errors import HmiprojProjectError
from .kinds import classify_folder, screen_is_visible
from .write_screens import _ProjectScreenWriteMixin
from .write_widgets import _ProjectWidgetWriteMixin


class _ProjectReadMixin:
    """Read-side queries and the shared row/blob/literal helpers."""

    # -- read ---------------------------------------------------------------

    def list_screens(self) -> list[ScreenRecord]:
        """Merge ``ScreenList`` rows with their widget rows and folder category.

        ``kind`` comes from ``ScreenList.FolderId`` resolved through the
        ``ScreenFolder`` name map; ``visible`` is inferred by
        :func:`screen_is_visible` (pending ITP acceptance, see Phase 12b).
        """

        folder_rows = self._query('SELECT Id, Name FROM "ScreenFolder"')
        folder_names = {
            self._as_int(row[0]): row[1] or "" for row in folder_rows
        }
        screen_list_rows = self._query(
            'SELECT Id, Name, length(Data), FolderId FROM "ScreenList" ORDER BY Id'
        )
        widget_rows = self._query('SELECT ScreenId, ClassName FROM "Screen"')

        widgets_by_screen: dict[int, list[str | None]] = {}
        for screen_id, class_name in widget_rows:
            widgets_by_screen.setdefault(self._as_int(screen_id), []).append(class_name)

        records: list[ScreenRecord] = []
        for row in screen_list_rows:
            screen_list_id = self._as_int(row[0])
            folder_id = self._as_int(row[3], default=-1)
            kind = classify_folder(folder_id, folder_names.get(folder_id, ""))
            widget_classes = [name for name in widgets_by_screen.get(screen_list_id, []) if name]
            distinct = set(widget_classes)
            records.append(
                ScreenRecord(
                    screen_list_id=screen_list_id,
                    name=row[1] or "",
                    class_name=next(iter(distinct)) if len(distinct) == 1 else None,
                    has_screen_row=bool(widget_classes),
                    data_length=self._as_int(row[2]),
                    widget_count=len(widget_classes),
                    folder_id=folder_id,
                    kind=kind,
                    visible=screen_is_visible(screen_list_id, kind),
                )
            )
        return records

    def screen_properties(self, screen_list_id: int) -> list[WidgetProperty]:
        """Parse ``ScreenList.Data`` and, for popup/template screens, the matching ``Screen.Data``.

        Normal screens have one ``Screen`` row per widget, so only screens whose
        own properties identify them as popups/templates append the single
        screen-level row.
        """

        row = self._screen_list_row(screen_list_id)
        blob = row["data"]
        properties = self._parse(blob) if blob is not None else []

        screen_rows = self._query(
            "SELECT Data IS NULL, hex(Data) FROM \"Screen\" "
            f"WHERE ScreenId = {int(screen_list_id)} ORDER BY Id"
        )
        if len(screen_rows) == 1 and self._is_popup_or_template(properties, screen_list_id):
            child = self._blob_from_row(screen_rows[0][0], screen_rows[0][1])
            if child is not None:
                properties.extend(self._parse(child))
        return properties

    def screen_list_properties(self, screen_list_id: int) -> list[WidgetProperty]:
        """Parse only ``ScreenList.Data`` without the popup/template merge.

        ``screen_properties`` appends a popup/template's single ``Screen`` row
        for the system alarm-popup shape.  A user popup that happens to own
        exactly one widget row is indistinguishable there, so screen-level
        consumers (export) use this raw reader when row ownership is ambiguous.
        """

        row = self._screen_list_row(screen_list_id)
        blob = row["data"]
        return self._parse(blob) if blob is not None else []

    def widget_properties(self, screen_list_id: int) -> list[tuple[int, str | None, list[WidgetProperty]]]:
        """Parse every ``Screen`` widget row belonging to a screen, in ``Id`` order."""

        rows = self._query(
            "SELECT Id, ClassName, Data IS NULL, hex(Data) FROM \"Screen\" "
            f"WHERE ScreenId = {int(screen_list_id)} ORDER BY Id"
        )
        result: list[tuple[int, str | None, list[WidgetProperty]]] = []
        for row in rows:
            blob = self._blob_from_row(row[2], row[3])
            result.append(
                (
                    self._as_int(row[0]),
                    row[1],
                    self._parse(blob) if blob is not None else [],
                )
            )
        return result

    def screen_row_name(self, screen_row_id: int) -> str:
        """Return one ``Screen`` row's ``Name`` (empty when missing)."""

        rows = self._query(
            f'SELECT Name FROM "Screen" WHERE Id = {int(screen_row_id)}'
        )
        return (rows[0][0] or "") if rows else ""

    def screen_row_names(self) -> dict[int, str]:
        """Return every ``Screen`` row's ``Name`` in a single query.

        A full-project export needs one label per widget row.  Querying
        ``screen_row_name`` per row costs one native bridge round-trip each
        (3,775 calls / ~12.8s on the field project) with a 0% cache hit rate
        because every ``Screen.Id`` is unique.  One full-table scan replaces
        them all; it uses no bound parameters, so the SQLite variable limit is
        not a concern.
        """

        rows = self._query('SELECT Id, Name FROM "Screen"')
        return {
            self._as_int(row[0]): (row[1] or "")
            for row in rows
        }

    def screen_list_ids_by_name(self, name: str) -> list[int]:
        """Return every ``ScreenList.Id`` whose ``Name`` equals ``name``."""

        if not isinstance(name, str) or not name:
            return []
        literal = self._text_literal(name)
        rows = self._query(
            f'SELECT Id FROM "ScreenList" WHERE Name = {literal} ORDER BY Id'
        )
        return [self._as_int(row[0]) for row in rows]

    def tag_ids_by_name(self) -> dict[str, int]:
        """Return ``Tags.Name -> Tags.Id`` for the project's positive tag rows."""

        rows = self._query('SELECT Id, Name FROM "Tags" WHERE Id > 0 ORDER BY Id')
        return {
            row[1]: self._as_int(row[0])
            for row in rows
            if row[1] is not None and row[1] != ""
        }

    def next_widget_id_for_screen(self, screen_list_id: int) -> int:
        """Allocate the next ``Screen.Id`` for an append into one screen.

        The vendor database keys ``Screen`` by the global ``Id``, so a
        per-screen ``MAX(Id) + 1`` alone can collide with another screen's
        rows.  The safe allocation is therefore ``MAX(global, screen) + 1``
        inside the normal widget range; the screen's own maximum is what the
        append ordering expects, and the global maximum keeps ids unique.
        """

        rows = self._query(
            f'SELECT MAX(Id) FROM "Screen" WHERE ScreenId = {int(screen_list_id)} '
            f"AND Id >= 0 AND Id < {WIDGET_ID_LIMIT}"
        )
        screen_max = self._as_int(rows[0][0], default=-1) if rows else -1
        global_next = self._next_screen_widget_id()
        new_id = max(global_next, screen_max + 1)
        if new_id >= WIDGET_ID_LIMIT:
            raise HmiprojProjectError(
                f"no free Screen.Id below the system range {WIDGET_ID_LIMIT}"
            )
        return new_id

    # -- helpers ------------------------------------------------------------

    def _query(self, sql: str) -> list[list[str | None]]:
        return self.codec.query(self.path, sql)

    def _execute_write(self, statements: list[str]) -> dict[str, Any]:
        response = self.codec._execute(
            db_path=self.path,
            read_only=False,
            statements=statements,
            continue_on_error=False,
        )
        if not response.get("ok"):
            raise HmiprojProjectError(str(response.get("error") or "SQLite write failed"))
        return response

    def _screen_exists(self, screen_list_id: int) -> bool:
        rows = self._query(
            f'SELECT COUNT(*) FROM "ScreenList" WHERE Id = {int(screen_list_id)}'
        )
        return bool(rows) and self._as_int(rows[0][0]) > 0

    def _screen_folder_exists(self, folder_id: int) -> bool:
        rows = self._query(
            f'SELECT COUNT(*) FROM "ScreenFolder" WHERE Id = {int(folder_id)}'
        )
        return bool(rows) and self._as_int(rows[0][0]) > 0

    def _max_positive_screen_list_id(self) -> int | None:
        rows = self._query(
            'SELECT MAX(Id) FROM "ScreenList" WHERE Id > 0 AND Id < '
            f"{SYSTEM_SCREEN_ID_START}"
        )
        if not rows or rows[0][0] is None:
            return None
        return self._as_int(rows[0][0])

    def _min_template_screen_list_id(self) -> int | None:
        rows = self._query(
            f'SELECT MIN(Id) FROM "ScreenList" WHERE Id <= {TEMPLATE_ID_MAX}'
        )
        if not rows or rows[0][0] is None:
            return None
        return self._as_int(rows[0][0])

    def _copy_existing_screen_data(self, kind: str) -> bytes | None:
        """Return the first visible same-kind row's ``Data`` blob, or ``None``.

        Rows whose ``Data`` is NULL carry no shape to copy, so they are
        skipped; creation then falls back to :func:`build_minimal_screen_data`.
        """

        for record in self.list_screens():
            if record.kind != kind or not record.visible or record.data_length <= 0:
                continue
            row = self._screen_list_row(record.screen_list_id)
            if row["data"] is not None:
                return row["data"]
        return None

    def _next_screen_widget_id(self) -> int:
        """Allocate the next id in the normal widget range.

        System rows (``Screen.Id`` 0/100000, ``ScreenId >= 40000``) and the
        negative template/placeholder ids stay out of this range, matching the
        Phase 10a evidence.
        """

        rows = self._query(
            f'SELECT MAX(Id) FROM "Screen" WHERE Id >= 0 AND Id < {WIDGET_ID_LIMIT}'
        )
        current = self._as_int(rows[0][0], default=-1) if rows else -1
        new_id = current + 1
        if new_id >= WIDGET_ID_LIMIT:
            raise HmiprojProjectError(
                f"no free Screen.Id below the system range {WIDGET_ID_LIMIT}"
            )
        return new_id

    def _next_function_id(self) -> int:
        rows = self._query('SELECT MAX(Id) FROM "function"')
        current = self._as_int(rows[0][0], default=0) if rows else 0
        return current + 1

    def _function_columns(self) -> set[str]:
        rows = self._query('PRAGMA table_info("function")')
        return {row[1] or "" for row in rows}

    def _function_table_exists(self) -> bool:
        rows = self._query(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND lower(name) = 'function'"
        )
        return bool(rows)

    def _i18n_table_exists(self) -> bool:
        rows = self._query(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND lower(name) = 'i18n'"
        )
        return bool(rows)

    def _copy_screen_events(
        self,
        source_screen_list_id: int,
        new_screen_list_id: int,
        id_map: dict[int, int],
        statements: list[str],
    ) -> tuple[int, int, list[str]]:
        """Append INSERT statements for the source screen's ``function`` rows.

        Returns ``(copied, skipped, statements)``.  ``Signal``/``Slot``/``Args``
        are read back as hex so the copy preserves their exact bytes.
        """

        if not self._function_table_exists():
            return 0, 0, statements
        rows = self._query(
            "SELECT Id, Sender, Signal IS NULL, hex(Signal), Slot IS NULL, hex(Slot), "
            'Args IS NULL, hex(Args) FROM "function" '
            f"WHERE TableId = {int(source_screen_list_id)} ORDER BY Id"
        )
        copied = 0
        skipped = 0
        pending: list[tuple[int, str | None, str | None, str | None, str | None, str | None, str | None]] = []
        for row in rows:
            if row[1] is None:
                skipped += 1
                continue
            sender = int(row[1])
            if sender == -1:
                new_sender = -1
            elif sender in id_map:
                new_sender = id_map[sender]
            else:
                skipped += 1
                continue
            pending.append(
                (new_sender, row[2], row[3], row[4], row[5], row[6], row[7])
            )

        next_event_id = self._next_function_id()
        for new_sender, signal_null, signal_hex, slot_null, slot_hex, args_null, args_hex in pending:
            statements.append(
                'INSERT INTO "function" ("Id", "TableId", "Sender", "Signal", "Slot", "Args") VALUES ('
                f"{next_event_id}, {int(new_screen_list_id)}, {new_sender}, "
                f"{self._preserved_text(signal_null, signal_hex)}, "
                f"{self._preserved_text(slot_null, slot_hex)}, "
                f"{self._preserved_text(args_null, args_hex)})"
            )
            next_event_id += 1
            copied += 1
        return copied, skipped, statements

    @staticmethod
    def _preserved_text(is_null: str | None, hex_text: str | None) -> str:
        if is_null in ("1", 1):
            return "NULL"
        return f"CAST(x'{hex_text or ''}' AS TEXT)"

    def _screen_list_row(self, screen_list_id: int) -> dict[str, Any]:
        rows = self._query(
            'SELECT Id, Name, length(Data), Data IS NULL, hex(Data), FolderId, '
            'Password IS NULL, hex(Password) FROM "ScreenList" '
            f'WHERE Id = {int(screen_list_id)}'
        )
        if not rows:
            raise HmiprojProjectError(f"ScreenList.Id={int(screen_list_id)} does not exist")
        row = rows[0]
        return {
            "id": int(screen_list_id),
            "name": row[1] or "",
            "data": self._blob_from_row(row[3], row[4]),
            "folder_id": row[5],
            "password": self._blob_from_row(row[6], row[7]),
        }

    def _parse(self, blob: bytes) -> list[WidgetProperty]:
        try:
            return parse_property_stream(blob, qt_major=self.qt_major)
        except Exception as exc:
            raise HmiprojProjectError(f"cannot parse property stream: {exc}") from exc

    def _encode_one(self, prop: WidgetProperty) -> bytes:
        return encode_property_stream([prop], qt_major=self.qt_major)

    @staticmethod
    def _is_popup_or_template(properties: list[WidgetProperty], screen_list_id: int) -> bool:
        if int(screen_list_id) < 0:
            return True
        keys = {prop.key for prop in properties}
        return bool(keys & {"sceneRect", "isModal", "title"})

    @staticmethod
    def _as_int(value: str | None, default: int = 0) -> int:
        if value is None or value == "":
            return default
        return int(value)

    @staticmethod
    def _blob_from_row(is_null: str | None, hex_text: str | None) -> bytes | None:
        """Rebuild a binary column from ``column IS NULL`` + ``hex(column)``.

        SQLite's ``hex(NULL)`` is the empty string, so the null flag is required
        to tell a NULL column apart from a zero-length blob.
        """

        if is_null in ("1", 1):
            return None
        return binascii.unhexlify(hex_text or "")

    @staticmethod
    def _blob_literal(blob: bytes | None) -> str:
        return "NULL" if blob is None else f"x'{blob.hex()}'"

    @staticmethod
    def _text_literal(value: str | None) -> str:
        if value is None:
            return "NULL"
        encoded = value.encode("utf-8").hex()
        return f"CAST(x'{encoded}' AS TEXT)"

    @staticmethod
    def _int_literal(value: str | None) -> str:
        return "NULL" if value is None else str(int(value))


class HmiprojProject(_ProjectReadMixin, _ProjectScreenWriteMixin, _ProjectWidgetWriteMixin):
    """Read screens/widgets and perform the minimal project writes."""

    def __init__(
        self,
        *,
        codec: NativeSqliteCodec,
        path: Path,
        qt_major: int = 4,
    ) -> None:
        self.codec = codec
        self.path = Path(path)
        self.qt_major = qt_major
