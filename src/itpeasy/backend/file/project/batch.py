"""Transactional write batch (``HmiprojWriteBatch``).

Split out of :mod:`itpeasy.backend.file.project` (P31-G); behaviour unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable

from ..models import ScreenKind
from ..serialize import SerializeBridgeError, rewrite_widget_zvalue
from .components import (
    _bind_template_blob,
    append_group_child_id,
    rewrite_group_zvalue,
    rewrite_screen_property,
    rewrite_widget_position,
)
from .constants import (
    I18N_DEFAULT_LOCALE_COLUMN,
    I18N_SCREEN_LIST_CLASS,
    I18N_SCREEN_SCENE_CLASS,
    I18N_TITLE_PROP,
    KIND_TO_FOLDER_ID,
    SYSTEM_SCREEN_ID_START,
    TEMPLATE_ID_MAX,
    WIDGET_ID_LIMIT,
    _I18N_LOCALE_COLUMNS,
)
from .errors import HmiprojProjectError, ZValueAlignmentError
from .kinds import (
    _register_popup_preinit_file,
    _validated_kind,
    build_minimal_screen_data,
    classify_folder,
    next_positive_screen_list_id,
    next_template_screen_list_id,
    screen_is_visible,
)

if TYPE_CHECKING:
    from .model import HmiprojProject


#: Sentinel for "this screen's Group row has not been inspected yet".
_GROUP_UNKNOWN = object()


class HmiprojWriteBatch:
    """Accumulate project writes for one ``BEGIN ... COMMIT`` bridge call.

    Every method mirrors the per-operation :class:`HmiprojProject` method of
    the same name.  Reads that the per-operation path issues against the live
    database (screen existence, first visible same-kind screen data, the first
    ``Group`` row, id maxima) are answered from a snapshot taken when the first
    write is generated plus this batch's own bookkeeping, so the committed rows
    are exactly the rows the per-operation sequence would have produced.
    Statements are built by the same :class:`HmiprojProject` helpers as the
    single-write path, and nothing reaches the database until :meth:`commit`.
    """

    def __init__(
        self,
        project: HmiprojProject,
        *,
        excluded_screen_list_ids: Iterable[int] = (),
    ) -> None:
        self._project = project
        self._excluded = {int(value) for value in excluded_screen_list_ids}
        self.statements: list[str] = []
        self._committed = False
        self._screen_rows: list[tuple[int, str, bool, bytes | None]] | None = None
        self._existing_screen_ids: set[int] | None = None
        self._folder_ids: set[int] | None = None
        self._function_columns: set[str] | None = None
        self._screen_data: dict[int, bytes] = {}
        self._screen_kind: dict[int, str] = {}
        self._created_screens: set[int] = set()
        self._group_state: dict[int, object] = {}
        self._positive_cursor_initialized = False
        self._positive_cursor: int | None = None
        self._template_cursor_initialized = False
        self._template_cursor: int | None = None
        self._widget_cursor: int | None = None
        self._function_cursor: int | None = None
        self._popup_preinit_ids: list[int] = []
        self._i18n_title_keys: set[tuple[str, str]] = set()

    # -- batch lifecycle ----------------------------------------------------

    def append_statements(self, statements: list[str]) -> None:
        """Append raw SQL (e.g. the rebuild clear pass) before the batch writes."""

        self._ensure_open()
        self.statements.extend(statements)

    def commit(self) -> None:
        """Send every statement as one transaction; SQLite rolls back on error."""

        self._ensure_open()
        self._committed = True
        if self.statements:
            self._project.apply_statement_batch(self.statements)
        for screen_list_id in self._popup_preinit_ids:
            _register_popup_preinit_file(
                self._project.path.parent, screen_list_id
            )

    def _ensure_open(self) -> None:
        if self._committed:
            raise HmiprojProjectError("write batch is already committed")

    # -- screen writes -------------------------------------------------------

    def create_screen(
        self,
        kind: str,
        name: str,
        *,
        data: bytes | None = None,
        register_popup_preinit: bool = False,
    ) -> int:
        """Mirror of :meth:`HmiprojProject.create_screen` inside the batch.

        ``Data`` resolution follows the single-write order: explicit ``data``,
        then the first visible same-kind row's blob (from the post-clear
        snapshot plus screens created earlier in this batch), then
        :func:`build_minimal_screen_data`.
        """

        kind_value = _validated_kind(kind)
        if register_popup_preinit and kind_value != ScreenKind.POPUP:
            raise HmiprojProjectError("register_popup_preinit only applies to popup screens")
        folder_id = KIND_TO_FOLDER_ID[kind_value]
        self._ensure_folder(folder_id, kind_value)
        blob = self._resolve_screen_data(kind_value, name, data)

        if kind_value == ScreenKind.TEMPLATE:
            current = (
                self._template_cursor
                if self._template_cursor_initialized
                else self._min_template_screen_list_id()
            )
            new_id = next_template_screen_list_id(current)
            self._template_cursor = new_id
            self._template_cursor_initialized = True
        else:
            current = (
                self._positive_cursor
                if self._positive_cursor_initialized
                else self._max_positive_screen_list_id()
            )
            new_id = next_positive_screen_list_id(current)
            self._positive_cursor = new_id
            self._positive_cursor_initialized = True

        self.statements.append(
            self._project._screen_insert_statement(new_id, name, blob, folder_id)
        )
        self._created_screens.add(new_id)
        self._screen_data[new_id] = blob
        self._screen_kind[new_id] = kind_value
        if register_popup_preinit:
            self._popup_preinit_ids.append(new_id)
        return new_id

    def set_screen_property(
        self,
        screen_list_id: int,
        key: str,
        value: Any,
        *,
        append_missing: bool = False,
        qtype: int | None = None,
    ) -> None:
        """Mirror of :meth:`HmiprojProject.set_screen_property` inside the batch."""

        if value is None:
            raise HmiprojProjectError("NULL assignment is not supported by set_screen_property")
        identifier = int(screen_list_id)
        blob = self._current_screen_data(identifier)
        if blob is None:
            raise HmiprojProjectError(
                f"ScreenList.Id={identifier} has no Data blob to edit"
            )
        new_blob = rewrite_screen_property(
            blob,
            key,
            value,
            append_missing=append_missing,
            qtype=qtype,
            qt_major=self._project.qt_major,
            context=f" for screen {identifier}",
        )
        self.statements.append(
            self._project._screen_update_data_statement(identifier, new_blob)
        )
        self._screen_data[identifier] = new_blob

    def has_i18n_table(self) -> bool:
        """Mirror of :meth:`HmiprojProject.has_i18n_table` inside the batch."""

        return self._project.has_i18n_table()

    def set_screen_titlei18n(
        self,
        screen_list_id: int,
        title: str,
        *,
        locale_column: str = I18N_DEFAULT_LOCALE_COLUMN,
    ) -> None:
        """Mirror of :meth:`HmiprojProject.set_screen_titlei18n` inside the batch."""

        if not isinstance(title, str):
            raise HmiprojProjectError("title i18n value must be a string")
        if locale_column not in _I18N_LOCALE_COLUMNS:
            raise HmiprojProjectError(
                f"unsupported i18n locale column {locale_column!r}"
            )
        if not self._project.has_i18n_table():
            raise HmiprojProjectError("project has no i18n table")
        identifier = int(screen_list_id)
        key = (str(identifier), locale_column)
        class_literal = self._project._text_literal(I18N_SCREEN_LIST_CLASS)
        ref_literal = self._project._text_literal(str(identifier))
        prop_literal = self._project._text_literal(I18N_TITLE_PROP)
        title_literal = self._project._text_literal(title)
        if key in self._i18n_title_keys:
            # A previous call in this batch inserted the row; update it by
            # natural key (the INSERT statement runs earlier in the transaction).
            statement = (
                f'UPDATE "i18n" SET "{locale_column}" = {title_literal} '
                f"WHERE ClassName = {class_literal} AND RefId = {ref_literal} "
                f"AND propName = {prop_literal}"
            )
        else:
            rows = self._project._query(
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
            self._i18n_title_keys.add(key)
        self.statements.append(statement)

    def set_widget_i18n(
        self,
        widget_id: int,
        prop_name: str,
        text: str,
        *,
        locale_column: str = I18N_DEFAULT_LOCALE_COLUMN,
    ) -> None:
        """Mirror of :meth:`HmiprojProject.set_widget_i18n` inside the batch."""

        if not isinstance(text, str):
            raise HmiprojProjectError("widget i18n text must be a string")
        if not isinstance(prop_name, str) or not prop_name.strip():
            raise HmiprojProjectError("widget i18n prop_name must be a non-empty string")
        if locale_column not in _I18N_LOCALE_COLUMNS:
            raise HmiprojProjectError(
                f"unsupported i18n locale column {locale_column!r}"
            )
        if not self._project.has_i18n_table():
            raise HmiprojProjectError("project has no i18n table")
        class_literal = self._project._text_literal(I18N_SCREEN_SCENE_CLASS)
        ref_literal = self._project._text_literal(str(int(widget_id)))
        prop_literal = self._project._text_literal(prop_name.strip())
        text_literal = self._project._text_literal(text)
        self.statements.append(
            f'DELETE FROM "i18n" WHERE ClassName = {class_literal} '
            f"AND RefId = {ref_literal} AND propName = {prop_literal}"
        )
        self.statements.append(
            f'INSERT INTO "i18n" ("ClassName", "RefId", "propName", "{locale_column}") '
            f"VALUES ({class_literal}, {ref_literal}, {prop_literal}, {text_literal})"
        )

    def bind_template(self, screen_list_id: int, template_id: int) -> None:
        """Mirror of :meth:`HmiprojProject.bind_template` inside the batch."""

        identifier = int(screen_list_id)
        blob = self._current_screen_data(identifier)
        if blob is None:
            raise HmiprojProjectError(
                f"ScreenList.Id={identifier} has no Data blob to edit"
            )
        new_blob = _bind_template_blob(
            blob,
            template_id,
            qt_major=self._project.qt_major,
            context=f" on screen {identifier}",
        )
        if new_blob is None:
            return
        self.statements.append(
            self._project._screen_update_data_statement(identifier, new_blob)
        )
        self._screen_data[identifier] = new_blob

    # -- widget writes -------------------------------------------------------

    def add_widget_copy(
        self,
        screen_list_id: int,
        *,
        class_name: str,
        data: bytes | None,
        source_name: str | None = None,
        name: str | None = None,
        x: float | None = None,
        y: float | None = None,
        align_z_value: bool = False,
    ) -> int:
        """Batch twin of :meth:`HmiprojProject.add_widget` with preloaded row data.

        ``class_name``/``data``/``source_name`` come from the source project's
        ``Screen`` row (the caller preloads it); the row bytes are copied
        verbatim apart from an optional ``pos`` rewrite, exactly like
        ``add_widget``.  ``align_z_value`` mirrors the single-write path: the
        rewritten ``zValue`` is committed in the same batch transaction, and a
        byte-exact rewrite failure releases the allocated id and raises so the
        caller can retry with the verbatim row.
        """

        target_id = int(screen_list_id)
        self._ensure_screen_exists(target_id)
        class_name = class_name or ""
        if not class_name:
            raise HmiprojProjectError(
                "source widget has no ClassName; refusing to copy a placeholder row"
            )
        if data is None:
            raise HmiprojProjectError("source widget has no Data blob")
        blob = bytes(data)
        if x is not None or y is not None:
            blob = rewrite_widget_position(blob, x=x, y=y, qt_major=self._project.qt_major)

        new_widget_id = self._allocate_widget_id()
        if align_z_value:
            try:
                blob = rewrite_widget_zvalue(
                    blob, float(new_widget_id), qt_major=self._project.qt_major
                )
            except SerializeBridgeError as exc:
                self._release_widget_id(new_widget_id)
                raise ZValueAlignmentError(
                    f"zValue alignment for {class_name!r} failed: {exc}"
                ) from exc
        new_name = name if name is not None else (source_name or f"{class_name}_{new_widget_id}")
        self._append_widget_row(target_id, new_widget_id, class_name, blob, new_name)
        return new_widget_id

    def add_widget_data(
        self,
        screen_list_id: int,
        class_name: str,
        data: bytes,
        *,
        name: str | None = None,
    ) -> int:
        """Mirror of :meth:`HmiprojProject.add_widget_data` inside the batch."""

        target_id = int(screen_list_id)
        self._ensure_screen_exists(target_id)
        class_name = (class_name or "").strip()
        if not class_name:
            raise HmiprojProjectError("class_name must not be empty")
        blob = bytes(data)
        if not blob:
            raise HmiprojProjectError("widget data must not be empty")

        new_widget_id = self._allocate_widget_id()
        try:
            blob = rewrite_widget_zvalue(
                blob, float(new_widget_id), qt_major=self._project.qt_major
            )
        except SerializeBridgeError as exc:
            # The single-write path re-queries MAX(Id) on the next call, so a
            # failed zValue rewrite must not consume the id.
            self._release_widget_id(new_widget_id)
            raise HmiprojProjectError(
                f"widget data for {class_name!r} cannot carry zValue: {exc}"
            ) from exc
        new_name = name if name is not None else f"{class_name}_{new_widget_id}"
        self._append_widget_row(target_id, new_widget_id, class_name, blob, new_name)
        return new_widget_id

    def add_group_row(
        self,
        screen_list_id: int,
        data: bytes,
        *,
        name: str | None = None,
        z_value: float | None = None,
        align_z_value: bool = False,
    ) -> int:
        """Mirror of :meth:`HmiprojProject.add_group_row` inside the batch."""

        target_id = int(screen_list_id)
        self._ensure_screen_exists(target_id)
        blob = bytes(data)
        if not blob:
            raise HmiprojProjectError("group data must not be empty")
        new_group_id = self._allocate_widget_id()
        try:
            blob = rewrite_group_zvalue(
                blob,
                new_group_id=new_group_id,
                z_value=z_value,
                align_z_value=align_z_value,
                qt_major=self._project.qt_major,
            )
        except HmiprojProjectError:
            # The single-write path re-queries MAX(Id) on the next call, so a
            # failed zValue rewrite must not consume the id.
            self._release_widget_id(new_group_id)
            raise
        new_name = name if name is not None else f"Group_{new_group_id}"
        self.statements.append(
            self._project._widget_insert_statement(
                new_group_id, target_id, new_name, "Group", blob
            )
        )
        # Keep the first-group bookkeeping used by later normal widget inserts.
        state = self._group_state.get(target_id, _GROUP_UNKNOWN)
        if state is _GROUP_UNKNOWN:
            if target_id in self._created_screens:
                state = None
            else:
                state = self._load_group_state(target_id)
            self._group_state[target_id] = state
        if state is None:
            self._group_state[target_id] = (new_group_id, blob)
        return new_group_id

    def _append_widget_row(
        self,
        screen_list_id: int,
        widget_id: int,
        class_name: str,
        blob: bytes,
        name: str,
    ) -> None:
        self.statements.append(
            self._project._widget_insert_statement(
                widget_id, screen_list_id, name, class_name, blob
            )
        )

        state = self._group_state.get(screen_list_id, _GROUP_UNKNOWN)
        if state is _GROUP_UNKNOWN:
            # A screen created in this batch had no Screen rows before its
            # first batch insert, so it cannot carry a pre-existing Group row.
            if screen_list_id in self._created_screens:
                state = None
            else:
                state = self._load_group_state(screen_list_id)
            self._group_state[screen_list_id] = state
        if state is not None:
            group_id, group_blob = state
            updated = append_group_child_id(
                group_blob, widget_id, qt_major=self._project.qt_major
            )
            self.statements.append(
                self._project._widget_update_data_statement(group_id, updated)
            )
            self._group_state[screen_list_id] = (group_id, updated)
        elif class_name == "Group":
            self._group_state[screen_list_id] = (widget_id, blob)

    def _allocate_widget_id(self) -> int:
        if self._widget_cursor is None:
            self._widget_cursor = self._widget_id_seed()
        new_id = self._widget_cursor
        if new_id >= WIDGET_ID_LIMIT:
            raise HmiprojProjectError(
                f"no free Screen.Id below the system range {WIDGET_ID_LIMIT}"
            )
        self._widget_cursor = new_id + 1
        return new_id

    def _widget_id_seed(self) -> int:
        """``MAX(Screen.Id)+1`` as seen after the clear pass.

        Rows owned by an excluded (about-to-be-deleted) screen must not raise
        the seed: the single-write path runs the DELETE statements before its
        first ``MAX`` query, and the batch must allocate the same ids.
        """

        rows = self._project._query(
            f'SELECT Id, ScreenId FROM "Screen" WHERE Id >= 0 AND Id < '
            f"{WIDGET_ID_LIMIT} ORDER BY Id DESC"
        )
        for row in rows:
            widget_id = self._project._as_int(row[0])
            screen_id = None if row[1] is None else self._project._as_int(row[1])
            if screen_id is not None and screen_id in self._excluded:
                continue
            return widget_id + 1
        return 0

    def _function_id_seed(self) -> int:
        """``MAX(function.Id)+1`` as seen after the clear pass."""

        rows = self._project._query('SELECT Id, TableId FROM "function" ORDER BY Id DESC')
        for row in rows:
            table_id = None if row[1] is None else self._project._as_int(row[1])
            if table_id is not None and table_id in self._excluded:
                continue
            return int(row[0]) + 1
        return 1

    def _release_widget_id(self, widget_id: int) -> None:
        if self._widget_cursor == widget_id + 1:
            self._widget_cursor = widget_id

    # -- event writes --------------------------------------------------------

    def add_event(
        self,
        screen_list_id: int,
        *,
        sender_screen_id: int,
        slot: str,
        args: str | None,
        signal: str = "clicked()",
    ) -> int:
        """Mirror of :meth:`HmiprojProject.add_event` inside the batch.

        ``args=None`` keeps the vendor SQL NULL representation.
        """

        target_id = int(screen_list_id)
        self._ensure_screen_exists(target_id)
        columns = self._function_column_set()
        required = {"Id", "TableId", "Sender", "Signal", "Slot", "Args"}
        missing = required - columns
        if missing:
            raise HmiprojProjectError(
                f"function table is missing column(s): {', '.join(sorted(missing))}"
            )
        if not slot:
            raise HmiprojProjectError("event slot must not be empty")

        if self._function_cursor is None:
            self._function_cursor = self._function_id_seed()
        event_id = self._function_cursor
        self._function_cursor += 1
        self.statements.append(
            self._project._event_insert_statement(
                event_id, target_id, int(sender_screen_id), signal, slot, args
            )
        )
        return event_id

    # -- read bookkeeping ----------------------------------------------------

    def _load_screen_rows(self) -> list[tuple[int, str, bool, bytes | None]]:
        if self._screen_rows is None:
            rows = self._project._query(
                'SELECT sl.Id, sl.FolderId, sf.Name, sl.Data IS NULL, hex(sl.Data) '
                'FROM "ScreenList" sl LEFT JOIN "ScreenFolder" sf '
                "ON sf.Id = sl.FolderId ORDER BY sl.Id"
            )
            parsed: list[tuple[int, str, bool, bytes | None]] = []
            existing: set[int] = set()
            for row in rows:
                screen_id = self._project._as_int(row[0])
                if screen_id in self._excluded:
                    continue
                folder_id = self._project._as_int(row[1], default=-1)
                kind = classify_folder(folder_id, row[2])
                blob = self._project._blob_from_row(row[3], row[4])
                parsed.append(
                    (screen_id, kind, screen_is_visible(screen_id, kind), blob)
                )
                existing.add(screen_id)
            self._screen_rows = parsed
            self._existing_screen_ids = existing
        return self._screen_rows

    def _max_positive_screen_list_id(self) -> int | None:
        """Post-clear ``MAX(Id)`` for the positive screen segment.

        The single-write path queries the live database; the batch must
        instead ignore the rows the clear pass is about to delete, exactly as
        if the DELETE statements had run first.
        """

        ids = [
            screen_id
            for screen_id, _kind, _visible, _blob in self._load_screen_rows()
            if 0 < screen_id < SYSTEM_SCREEN_ID_START
        ]
        return max(ids) if ids else None

    def _min_template_screen_list_id(self) -> int | None:
        """Post-clear ``MIN(Id)`` for the template segment (``Id <= -40000``)."""

        ids = [
            screen_id
            for screen_id, _kind, _visible, _blob in self._load_screen_rows()
            if screen_id <= TEMPLATE_ID_MAX
        ]
        return min(ids) if ids else None

    def _resolve_screen_data(
        self, kind: str, name: str, data: bytes | None
    ) -> bytes:
        if data is not None:
            return bytes(data)
        candidates = list(self._load_screen_rows())
        for screen_id in self._created_screens:
            candidates.append(
                (screen_id, self._screen_kind[screen_id], True, self._screen_data[screen_id])
            )
        for _screen_id, row_kind, visible, blob in sorted(
            candidates, key=lambda item: item[0]
        ):
            if row_kind != kind or not visible or not blob:
                continue
            return blob
        return build_minimal_screen_data(kind, name, qt_major=self._project.qt_major)

    def _current_screen_data(self, screen_list_id: int) -> bytes | None:
        if screen_list_id in self._screen_data:
            return self._screen_data[screen_list_id]
        self._ensure_screen_exists(screen_list_id)
        for row_id, _kind, _visible, blob in self._load_screen_rows():
            if row_id == screen_list_id:
                if blob is not None:
                    self._screen_data[screen_list_id] = blob
                return blob
        return None

    def _ensure_screen_exists(self, screen_list_id: int) -> None:
        identifier = int(screen_list_id)
        if identifier in self._created_screens:
            return
        if self._existing_screen_ids is None:
            self._load_screen_rows()
        if identifier not in self._existing_screen_ids:
            raise HmiprojProjectError(f"ScreenList.Id={identifier} does not exist")

    def _ensure_folder(self, folder_id: int, kind: str) -> None:
        if self._folder_ids is None:
            rows = self._project._query('SELECT Id FROM "ScreenFolder"')
            self._folder_ids = {
                self._project._as_int(row[0]) for row in rows if row
            }
        if int(folder_id) not in self._folder_ids:
            raise HmiprojProjectError(
                f"ScreenFolder.Id={int(folder_id)} does not exist; refusing to create a "
                f"{kind} screen without its folder"
            )

    def _function_column_set(self) -> set[str]:
        if self._function_columns is None:
            self._function_columns = self._project._function_columns()
        return self._function_columns

    def _load_group_state(self, screen_list_id: int) -> tuple[int, bytes] | None:
        rows = self._project._query(
            "SELECT Id, Data IS NULL, hex(Data) FROM \"Screen\" "
            f"WHERE ScreenId = {int(screen_list_id)} AND ClassName = 'Group' ORDER BY Id"
        )
        if not rows:
            return None
        group_id = self._project._as_int(rows[0][0])
        group_blob = self._project._blob_from_row(rows[0][1], rows[0][2])
        if group_blob is None:
            raise HmiprojProjectError(
                f"Group Screen.Id={group_id} in screen {int(screen_list_id)} has no Data blob"
            )
        return (group_id, group_blob)
