"""Screen-level write methods (``HmiprojProject`` mixin)."""

from __future__ import annotations

from typing import Any, Iterable

from ..models import DuplicateScreenResult, ScreenKind
from .batch import HmiprojWriteBatch
from .components import _bind_template_blob, rewrite_screen_property
from .constants import (
    I18N_DEFAULT_LOCALE_COLUMN,
    I18N_SCREEN_LIST_CLASS,
    I18N_SCREEN_SCENE_CLASS,
    I18N_TITLE_PROP,
    KIND_TO_FOLDER_ID,
    SYSTEM_SCREEN_ID_START,
    _I18N_LOCALE_COLUMNS,
)
from .errors import HmiprojProjectError
from .kinds import (
    _register_popup_preinit_file,
    _validated_kind,
    build_minimal_screen_data,
    next_positive_screen_list_id,
    next_template_screen_list_id,
)


class _ProjectScreenWriteMixin:
    """Edit screen properties/i18n and create, duplicate or bind screens."""

    def set_screen_property(
        self,
        screen_list_id: int,
        key: str,
        value: Any,
        *,
        append_missing: bool = False,
        qtype: int | None = None,
    ) -> None:
        """Rewrite one property in ``ScreenList.Data`` while preserving every other byte.

        ``append_missing=True`` appends the property when the stream does not
        carry it yet (``qtype`` is then required); the default keeps the
        historical behaviour of refusing unknown keys.  ``qtype`` also acts as
        a type guard when the property already exists.
        """

        if value is None:
            raise HmiprojProjectError("NULL assignment is not supported by set_screen_property")
        row = self._screen_list_row(screen_list_id)
        blob = row["data"]
        if blob is None:
            raise HmiprojProjectError(
                f"ScreenList.Id={int(screen_list_id)} has no Data blob to edit"
            )

        new_blob = rewrite_screen_property(
            blob,
            key,
            value,
            append_missing=append_missing,
            qtype=qtype,
            qt_major=self.qt_major,
            context=f" for screen {int(screen_list_id)}",
        )

        self._execute_write(
            [self._screen_update_data_statement(screen_list_id, new_blob)]
        )

    def has_i18n_table(self) -> bool:
        """Return whether the copy carries ITP's ``i18n`` table."""
        return self._i18n_table_exists()

    def set_screen_titlei18n(
        self,
        screen_list_id: int,
        title: str,
        *,
        locale_column: str = I18N_DEFAULT_LOCALE_COLUMN,
    ) -> None:
        """Insert or update the popup title's ``i18n`` row.

        ITP resolves a popup ``title`` through the ``i18n`` table
        (``ClassName='ScreenList'``, ``RefId=<ScreenList.Id>``,
        ``propName='title'``).  Writing only ``ScreenList.Data.title`` leaves
        the editor's title field empty.  The editor-created row keeps the text
        in ``i18n_2`` (``zh_CN`` in the V1R7 baseline) and leaves the other
        locale columns NULL; this method mirrors that minimal shape.
        """

        if not isinstance(title, str):
            raise HmiprojProjectError("title i18n value must be a string")
        if locale_column not in _I18N_LOCALE_COLUMNS:
            raise HmiprojProjectError(
                f"unsupported i18n locale column {locale_column!r}"
            )
        if not self._i18n_table_exists():
            raise HmiprojProjectError("project has no i18n table")
        identifier = int(screen_list_id)
        class_literal = self._text_literal(I18N_SCREEN_LIST_CLASS)
        ref_literal = self._text_literal(str(identifier))
        prop_literal = self._text_literal(I18N_TITLE_PROP)
        title_literal = self._text_literal(title)
        rows = self._query(
            f'SELECT Id FROM "i18n" WHERE ClassName = {class_literal} '
            f"AND RefId = {ref_literal} AND propName = {prop_literal} "
            "ORDER BY Id LIMIT 1"
        )
        if rows:
            statement = (
                f'UPDATE "i18n" SET "{locale_column}" = {title_literal} '
                f"WHERE Id = {int(rows[0][0])}"
            )
        else:
            statement = (
                f'INSERT INTO "i18n" ("ClassName", "RefId", "propName", "{locale_column}") '
                f"VALUES ({class_literal}, {ref_literal}, {prop_literal}, {title_literal})"
            )
        self._execute_write([statement])

    def set_widget_i18n(
        self,
        widget_id: int,
        prop_name: str,
        text: str,
        *,
        locale_column: str = I18N_DEFAULT_LOCALE_COLUMN,
    ) -> None:
        """Insert or replace one widget ``ScreenScene`` row in the ``i18n`` table."""

        if not isinstance(text, str):
            raise HmiprojProjectError("widget i18n text must be a string")
        if not isinstance(prop_name, str) or not prop_name.strip():
            raise HmiprojProjectError("widget i18n prop_name must be a non-empty string")
        if locale_column not in _I18N_LOCALE_COLUMNS:
            raise HmiprojProjectError(
                f"unsupported i18n locale column {locale_column!r}"
            )
        if not self._i18n_table_exists():
            raise HmiprojProjectError("project has no i18n table")
        class_literal = self._text_literal(I18N_SCREEN_SCENE_CLASS)
        ref_literal = self._text_literal(str(int(widget_id)))
        prop_literal = self._text_literal(prop_name.strip())
        text_literal = self._text_literal(text)
        self._execute_write(
            [
                f'DELETE FROM "i18n" WHERE ClassName = {class_literal} '
                f"AND RefId = {ref_literal} AND propName = {prop_literal}",
                f'INSERT INTO "i18n" ("ClassName", "RefId", "propName", "{locale_column}") '
                f"VALUES ({class_literal}, {ref_literal}, {prop_literal}, {text_literal})",
            ]
        )

    def apply_statement_batch(self, statements: list[str]) -> dict[str, Any]:
        """Execute ``statements`` as one transaction through the native bridge.

        The bridge opens the encrypted database once, runs ``BEGIN``, every
        statement, then ``COMMIT``; any failure makes SQLite roll the whole
        transaction back.  An empty list is a no-op.  Use
        :meth:`begin_batch` to accumulate statements through the same
        builders as the per-operation methods.
        """

        if not statements:
            return {}
        return self._execute_write(["BEGIN", *statements, "COMMIT"])

    def begin_batch(
        self, *, excluded_screen_list_ids: Iterable[int] = ()
    ) -> "HmiprojWriteBatch":
        """Return a write batch committed once at :meth:`HmiprojWriteBatch.commit`.

        ``excluded_screen_list_ids`` are treated as already deleted (the
        rebuild clear pass), so data-resolution and existence checks answer
        from the post-clear state even though the DELETE statements only run
        at commit time.
        """

        return HmiprojWriteBatch(
            self, excluded_screen_list_ids=excluded_screen_list_ids
        )

    @staticmethod
    def activate_screen_args(screen_name: str, screen_list_id: int, mode: int = 2) -> str:
        """Format the vendored ``ActivateScreen`` argument expression.

        Phase 10b documents ``(画面名#ScreenList.Id%2)``; ``%2`` is the
        ``ScreenList.Id`` target-type suffix.
        """

        return f"({screen_name}#{int(screen_list_id)}%{int(mode)})"

    def duplicate_screen(self, source_screen_list_id: int, new_name: str) -> int:
        """Copy a screen row, its widget rows, and its events inside one transaction.

        Returns the new ``ScreenList.Id``; use :meth:`duplicate_screen_with_events`
        when the copied/skipped event counts are needed.
        """

        return self.duplicate_screen_with_events(source_screen_list_id, new_name).new_screen_list_id

    def duplicate_screen_with_events(
        self, source_screen_list_id: int, new_name: str
    ) -> DuplicateScreenResult:
        """Copy a screen, remap widget ids, and copy its ``function`` rows.

        Every event whose ``TableId`` equals the source screen is copied with
        ``TableId`` pointed at the new screen and ``Sender`` remapped through
        ``old widget id -> new widget id``.  ``Sender=-1`` (screen-level events)
        is preserved; any other sender that does not belong to a copied widget
        is skipped and counted.  Existing files are never touched.
        """

        source_id = int(source_screen_list_id)
        source = self._screen_list_row(source_id)

        widget_rows = self._query(
            'SELECT Id, Name, ClassName, Data IS NULL, hex(Data) FROM "Screen" '
            f"WHERE ScreenId = {source_id} ORDER BY Id"
        )

        max_screen_list = self._query(
            'SELECT MAX(Id) FROM "ScreenList" WHERE Id >= 0 AND Id < '
            f"{SYSTEM_SCREEN_ID_START}"
        )
        max_id = self._as_int(max_screen_list[0][0]) if max_screen_list else 0
        new_screen_list_id = max(1, max_id + 1)
        if new_screen_list_id >= SYSTEM_SCREEN_ID_START:
            raise HmiprojProjectError(
                f"no free ScreenList.Id below the system range {SYSTEM_SCREEN_ID_START}"
            )

        statements = ["BEGIN"]
        statements.append(
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") VALUES ('
            f"{new_screen_list_id}, {self._text_literal(new_name)}, "
            f"{self._blob_literal(source['data'])}, {self._int_literal(source['folder_id'])}, "
            f"{self._blob_literal(source['password'])})"
        )
        next_screen_id = self._next_screen_widget_id()
        id_map: dict[int, int] = {}
        for row in widget_rows:
            old_widget_id = self._as_int(row[0])
            data_blob = self._blob_from_row(row[3], row[4])
            statements.append(
                'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") VALUES ('
                f"{next_screen_id}, {new_screen_list_id}, {self._text_literal(row[1])}, "
                f"{self._text_literal(row[2])}, {self._blob_literal(data_blob)})"
            )
            id_map[old_widget_id] = next_screen_id
            next_screen_id += 1

        events_copied, events_skipped, statements = self._copy_screen_events(
            source_id, new_screen_list_id, id_map, statements
        )
        statements.append("COMMIT")

        # On any statement error the bridge stops and closes the connection;
        # SQLite rolls the open transaction back at close, so the copy keeps its
        # original content.
        self._execute_write(statements)
        return DuplicateScreenResult(
            new_screen_list_id=new_screen_list_id,
            widgets_copied=len(widget_rows),
            events_copied=events_copied,
            events_skipped=events_skipped,
        )

    def create_screen(
        self,
        kind: str,
        name: str,
        *,
        data: bytes | None = None,
        register_popup_preinit: bool = False,
    ) -> int:
        """Insert one new ``ScreenList`` row of the given kind in one transaction.

        Id allocation follows the Phase 12a editor SQL: normal/screen-in-screen/
        popup/keyboard share the positive segment (``max(0 < Id < 40000) + 1``,
        globally unique and clear of the system popup range), templates take
        ``MIN(Id <= -40000) - 1`` starting at ``-40001``.  ``FolderId`` comes
        from the kind and the matching ``ScreenFolder`` row must already exist.

        ``Data`` resolution order: an explicit ``data`` blob wins; otherwise the
        first visible same-kind row's blob is copied; otherwise a minimal
        stream is built via :func:`build_minimal_screen_data`.  Returns the new
        ``ScreenList.Id``.  The ``TableTrigger`` rows written by the
        ``trigger_Screenlist_*`` triggers are expected behaviour.
        """

        kind_value = _validated_kind(kind)
        if register_popup_preinit and kind_value != ScreenKind.POPUP:
            raise HmiprojProjectError("register_popup_preinit only applies to popup screens")
        folder_id = KIND_TO_FOLDER_ID[kind_value]
        if not self._screen_folder_exists(folder_id):
            raise HmiprojProjectError(
                f"ScreenFolder.Id={folder_id} does not exist; refusing to create a "
                f"{kind_value} screen without its folder"
            )

        if data is not None:
            blob = bytes(data)
        else:
            blob = self._copy_existing_screen_data(kind_value)
        if blob is None:
            blob = build_minimal_screen_data(kind_value, name, qt_major=self.qt_major)

        if kind_value == ScreenKind.TEMPLATE:
            new_id = next_template_screen_list_id(self._min_template_screen_list_id())
        else:
            new_id = next_positive_screen_list_id(self._max_positive_screen_list_id())

        statements = ["BEGIN"]
        statements.append(
            self._screen_insert_statement(new_id, name, blob, folder_id)
        )
        statements.append("COMMIT")
        self._execute_write(statements)

        if register_popup_preinit:
            _register_popup_preinit_file(self.path.parent, new_id)
        return new_id

    def bind_template(self, screen_list_id: int, template_id: int) -> None:
        """Append ``template_id`` to a screen's ``templateIds`` list in place.

        The stream is re-encoded property by property and compared byte for
        byte against the original before writing, so only ``templateIds``
        changes.  Binding a template that is already listed is a no-op.  When
        the screen has no ``templateIds`` property at all (the 70-byte minimal
        shape), a ``QStringList`` property with the single entry is appended.
        """

        target_id = int(screen_list_id)
        template_value = int(template_id)
        row = self._screen_list_row(target_id)
        blob = row["data"]
        if blob is None:
            raise HmiprojProjectError(
                f"ScreenList.Id={target_id} has no Data blob to edit"
            )

        new_blob = _bind_template_blob(
            blob,
            template_value,
            qt_major=self.qt_major,
            context=f" on screen {target_id}",
        )
        if new_blob is None:
            return
        self._execute_write(
            [self._screen_update_data_statement(target_id, new_blob)]
        )

    # -- statement builders -------------------------------------------------

    def _screen_insert_statement(
        self, new_id: int, name: str, blob: bytes, folder_id: int
    ) -> str:
        return (
            'INSERT INTO "ScreenList" ("Id", "Name", "Data", "FolderId", "Password") VALUES ('
            f"{int(new_id)}, {self._text_literal(name)}, {self._blob_literal(blob)}, "
            f"{int(folder_id)}, NULL)"
        )

    def _screen_update_data_statement(
        self, screen_list_id: int, blob: bytes
    ) -> str:
        return (
            f'UPDATE "ScreenList" SET "Data" = {self._blob_literal(blob)} '
            f'WHERE "Id" = {int(screen_list_id)}'
        )
