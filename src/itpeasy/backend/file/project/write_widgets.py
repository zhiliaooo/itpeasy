"""Widget, Group and event write methods (``HmiprojProject`` mixin)."""

from __future__ import annotations

from pathlib import Path

from itpeasy.backend.file.serialize import (
    SerializeBridgeError,
    rewrite_widget_zvalue,
)
from .components import (
    append_group_child_id,
    rewrite_group_zvalue,
    rewrite_widget_position,
)
from .constants import WIDGET_ID_LIMIT
from .errors import HmiprojProjectError, ZValueAlignmentError


class _ProjectWidgetWriteMixin:
    """Insert copied/built widget and Group rows and ``function`` events."""

    def add_widget(
        self,
        screen_list_id: int,
        *,
        source_project: Path,
        source_screen_row_id: int,
        name: str | None = None,
        x: float | None = None,
        y: float | None = None,
        align_z_value: bool = False,
    ) -> int:
        """Copy one ``Screen`` row from another project into ``screen_list_id``.

        The source row's ``ClassName`` and ``Data`` are copied verbatim; only
        ``pos`` is rewritten when ``x``/``y`` are given.  The new widget gets a
        globally unique ``Screen.Id`` in the normal widget range.  If the target
        screen has a ``Group`` row, the new id is appended to its ``childIds``.
        Returns the new ``Screen.Id``.

        ``align_z_value=True`` (opt-in, rebuild-only) rewrites the copied row's
        ``zValue`` to the new ``Screen.Id`` so the vendor invariant
        ``zValue == Screen.Id`` is restored; the caller is expected to have
        verified that the source row followed that convention.  A byte-exact
        rewrite failure raises :class:`HmiprojProjectError` *before* the INSERT,
        so the caller can retry with the verbatim row.
        """

        target_id = int(screen_list_id)
        if not self._screen_exists(target_id):
            raise HmiprojProjectError(f"ScreenList.Id={target_id} does not exist")

        source_path = Path(source_project)
        source_rows = self.codec.query(
            source_path,
            'SELECT Name, ClassName, Data IS NULL, hex(Data) FROM "Screen" '
            f"WHERE Id = {int(source_screen_row_id)}",
        )
        if not source_rows:
            raise HmiprojProjectError(
                f"Screen.Id={int(source_screen_row_id)} does not exist in {source_path}"
            )
        source_name, class_name, data_is_null, data_hex = source_rows[0]
        class_name = class_name or ""
        if not class_name:
            raise HmiprojProjectError(
                f"Screen.Id={int(source_screen_row_id)} has no ClassName; refusing to copy a placeholder row"
            )
        blob = self._blob_from_row(data_is_null, data_hex)
        if blob is None:
            raise HmiprojProjectError(
                f"Screen.Id={int(source_screen_row_id)} has no Data blob"
            )
        if x is not None or y is not None:
            blob = rewrite_widget_position(blob, x=x, y=y, qt_major=self.qt_major)

        new_widget_id = self._next_screen_widget_id()
        if align_z_value:
            try:
                blob = rewrite_widget_zvalue(
                    blob, float(new_widget_id), qt_major=self.qt_major
                )
            except SerializeBridgeError as exc:
                raise ZValueAlignmentError(
                    f"zValue alignment for {class_name!r} failed: {exc}"
                ) from exc
        new_name = name if name is not None else (source_name or f"{class_name}_{new_widget_id}")
        return self._insert_widget_row(
            target_id, new_widget_id, class_name, blob, new_name
        )

    def add_widget_data(
        self,
        screen_list_id: int,
        class_name: str,
        data: bytes,
        *,
        name: str | None = None,
        update_group: bool = True,
        widget_id: int | None = None,
    ) -> int:
        """Insert one ``Screen`` row from already-built row bytes (Phase 16 bridge).

        ``data`` is the envelope-free property stream (e.g.
        :func:`itpeasy.hmiproj.serialize.widget_row_data` output).  The row
        gets a globally unique ``Screen.Id``; when the stream carries a
        ``zValue`` property it is rewritten to that id (vendor rows write
        ``zValue == Screen.Id``) before insertion.  ``name`` defaults to
        ``"{class_name}_{id}"``.  If the target screen has a ``Group`` row, the
        new id is appended to its ``childIds`` unless ``update_group=False``
        (the incremental append path preserves every pre-existing row
        byte-for-byte).  ``widget_id`` lets a caller that already allocated the
        next per-screen id (see
        :meth:`HmiprojProject.next_widget_id_for_screen`) use it instead of
        the default global allocation.  Returns the new ``Screen.Id``.
        """

        target_id = int(screen_list_id)
        if not self._screen_exists(target_id):
            raise HmiprojProjectError(f"ScreenList.Id={target_id} does not exist")
        class_name = (class_name or "").strip()
        if not class_name:
            raise HmiprojProjectError("class_name must not be empty")
        blob = bytes(data)
        if not blob:
            raise HmiprojProjectError("widget data must not be empty")

        new_widget_id = (
            int(widget_id) if widget_id is not None else self._next_screen_widget_id()
        )
        if widget_id is not None:
            if not 0 <= new_widget_id < WIDGET_ID_LIMIT:
                raise HmiprojProjectError(
                    f"Screen.Id={new_widget_id} is outside the widget range "
                    f"0..{WIDGET_ID_LIMIT - 1}"
                )
            existing = self._query(
                f'SELECT COUNT(*) FROM "Screen" WHERE Id = {new_widget_id}'
            )
            if existing and self._as_int(existing[0][0]) > 0:
                raise HmiprojProjectError(
                    f"Screen.Id={new_widget_id} already exists; refusing to overwrite"
                )
        try:
            blob = rewrite_widget_zvalue(blob, float(new_widget_id), qt_major=self.qt_major)
        except SerializeBridgeError as exc:
            raise HmiprojProjectError(
                f"widget data for {class_name!r} cannot carry zValue: {exc}"
            ) from exc
        new_name = name if name is not None else f"{class_name}_{new_widget_id}"
        return self._insert_widget_row(
            target_id,
            new_widget_id,
            class_name,
            blob,
            new_name,
            update_group=update_group,
        )

    def add_group_row(
        self,
        screen_list_id: int,
        data: bytes,
        *,
        name: str | None = None,
        z_value: float | None = None,
        align_z_value: bool = False,
    ) -> int:
        """Insert a ``Group`` row without touching other groups.

        ``data`` is the Group property stream (source mode: the source blob
        with ``childIds`` already rewritten to rebuilt ids; ``--no-source``:
        :func:`build_group_data` output).  This method never appends the new
        row to an existing Group's ``childIds`` (the dedicated Group pass
        handles multiple groups explicitly).

        Source mode keeps the source ``zValue`` bytes untouched by default.
        ``align_z_value=True`` rewrites it to the id allocated for this row
        (the P26 ``--no-source`` convention, mirroring compiled widget rows);
        ``z_value`` writes one explicit finite double instead.  Both options
        are mutually exclusive and use the byte-exact guard.
        """

        target_id = int(screen_list_id)
        if not self._screen_exists(target_id):
            raise HmiprojProjectError(f"ScreenList.Id={target_id} does not exist")
        blob = bytes(data)
        if not blob:
            raise HmiprojProjectError("group data must not be empty")
        new_group_id = self._next_screen_widget_id()
        blob = rewrite_group_zvalue(
            blob,
            new_group_id=new_group_id,
            z_value=z_value,
            align_z_value=align_z_value,
            qt_major=self.qt_major,
        )
        new_name = name if name is not None else f"Group_{new_group_id}"
        self._execute_write(
            [
                "BEGIN",
                self._widget_insert_statement(
                    new_group_id, target_id, new_name, "Group", blob
                ),
                "COMMIT",
            ]
        )
        return new_group_id

    def _insert_widget_row(
        self,
        screen_list_id: int,
        new_widget_id: int,
        class_name: str,
        blob: bytes,
        name: str,
        *,
        update_group: bool = True,
    ) -> int:
        """Shared insert path: write one ``Screen`` row and optionally update Group childIds."""

        target_id = int(screen_list_id)
        statements = ["BEGIN"]
        statements.append(
            self._widget_insert_statement(
                new_widget_id, target_id, name, class_name, blob
            )
        )

        group_rows = (
            self._query(
                "SELECT Id, Data IS NULL, hex(Data) FROM \"Screen\" "
                f"WHERE ScreenId = {target_id} AND ClassName = 'Group' ORDER BY Id"
            )
            if update_group
            else []
        )
        if group_rows:
            group_id = self._as_int(group_rows[0][0])
            group_blob = self._blob_from_row(group_rows[0][1], group_rows[0][2])
            if group_blob is None:
                raise HmiprojProjectError(
                    f"Group Screen.Id={group_id} in screen {target_id} has no Data blob"
                )
            updated_group = append_group_child_id(
                group_blob, new_widget_id, qt_major=self.qt_major
            )
            statements.append(
                self._widget_update_data_statement(group_id, updated_group)
            )

        statements.append("COMMIT")
        self._execute_write(statements)
        return new_widget_id

    def add_event(
        self,
        screen_list_id: int,
        *,
        sender_screen_id: int,
        slot: str,
        args: str | None,
        signal: str = "clicked()",
    ) -> int:
        """Insert one row into the ``function`` event table.

        ``TableId`` is the owning screen's ``ScreenList.Id`` and ``Sender`` is
        either a widget ``Screen.Id`` or ``-1`` for the screen object itself.
        ``args=None`` writes SQL NULL, the vendor representation of "no
        arguments" (an empty string is a different value and is never emitted
        for an absent Args).  Returns the new ``function.Id``.
        """

        target_id = int(screen_list_id)
        if not self._screen_exists(target_id):
            raise HmiprojProjectError(f"ScreenList.Id={target_id} does not exist")
        columns = self._function_columns()
        required = {"Id", "TableId", "Sender", "Signal", "Slot", "Args"}
        missing = required - columns
        if missing:
            raise HmiprojProjectError(
                f"function table is missing column(s): {', '.join(sorted(missing))}"
            )
        if not slot:
            raise HmiprojProjectError("event slot must not be empty")

        new_event_id = self._next_function_id()
        statements = ["BEGIN"]
        statements.append(
            self._event_insert_statement(
                new_event_id, target_id, int(sender_screen_id), signal, slot, args
            )
        )
        statements.append("COMMIT")
        self._execute_write(statements)
        return new_event_id

    # -- statement builders -------------------------------------------------

    def _widget_insert_statement(
        self,
        widget_id: int,
        screen_list_id: int,
        name: str,
        class_name: str,
        blob: bytes,
    ) -> str:
        return (
            'INSERT INTO "Screen" ("Id", "ScreenId", "Name", "ClassName", "Data") VALUES ('
            f"{int(widget_id)}, {int(screen_list_id)}, {self._text_literal(name)}, "
            f"{self._text_literal(class_name)}, {self._blob_literal(blob)})"
        )

    def _widget_update_data_statement(self, widget_id: int, blob: bytes) -> str:
        return (
            f'UPDATE "Screen" SET "Data" = {self._blob_literal(blob)} '
            f'WHERE "Id" = {int(widget_id)}'
        )

    def _event_insert_statement(
        self,
        event_id: int,
        table_id: int,
        sender: int,
        signal: str,
        slot: str,
        args: str | None,
    ) -> str:
        return (
            'INSERT INTO "function" ("Id", "TableId", "Sender", "Signal", "Slot", "Args") VALUES ('
            f"{int(event_id)}, {int(table_id)}, {int(sender)}, "
            f"{self._text_literal(signal)}, {self._text_literal(slot)}, "
            f"{self._text_literal(args)})"
        )
