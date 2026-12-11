"""Reader mixin: project metadata, screen records and native rows."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from itpeasy.qt.datastream import WidgetProperty, parse_property_stream

from ..codec import HmiprojCodecError
from ..models import ScreenKind, ScreenRecord
from ..serialize import bit_button_nav_target
from .models import ExportIssue


#: System alarm popups occupy ``ScreenList.Id >= 40000``; they are ITP built-ins
#: and must not be re-created by a future write-back, so they are skipped.
SYSTEM_SCREEN_ID_START = 40000


class _ReaderMixin:
    """Read-only queries against the native project database."""

    def _screen_skip_reason(
        self, record: ScreenRecord
    ) -> tuple[str, bool, str] | None:
        """Return ``(code, warn, detail)`` for screens that must be skipped."""

        if not record.visible:
            # Deletion tombstones and the Id=-1 metadata row: expected shape,
            # reported in the skipped list only (no warning).
            return ("TOMBSTONE", False, "deletion tombstone or hidden row")
        if record.screen_list_id >= SYSTEM_SCREEN_ID_START:
            return (
                "SYSTEM_SCREEN",
                True,
                "system alarm popup (Id >= 40000) is an ITP built-in",
            )
        kind = ScreenKind(record.kind)
        if kind == ScreenKind.UNKNOWN:
            return ("UNKNOWN_SCREEN_KIND", True, "folder id/name did not classify")
        return None

    def _read_project_metadata(self, path: Path) -> dict[str, Any]:
        """Parse the ``ScreenList.Id=-1`` engineering-metadata row (optional)."""

        rows = self.codec.query(path, 'SELECT Data IS NULL, hex(Data) FROM "ScreenList" WHERE Id = -1')
        if not rows or rows[0][0] in ("1", 1):
            return {}
        try:
            properties = parse_property_stream(
                bytes.fromhex(rows[0][1] or ""), qt_major=self.qt_major
            )
        except Exception:
            return {}
        meta: dict[str, Any] = {}
        for prop in properties:
            if prop.key == "ScreenSize" and isinstance(prop.value, (tuple, list)) and len(prop.value) == 2:
                meta["canvas"] = {"width": float(prop.value[0]), "height": float(prop.value[1])}
            elif prop.key == "StartScreen":
                try:
                    meta["start_screen_id"] = int(prop.value)
                except (TypeError, ValueError):
                    pass
            elif prop.key == "Name" and isinstance(prop.value, str):
                meta["project_name"] = prop.value
            elif prop.key == "DeviceType":
                try:
                    meta["device_type"] = int(prop.value)
                except (TypeError, ValueError):
                    pass
            elif prop.key == "IsRotate":
                if isinstance(prop.value, bool):
                    meta["is_rotate"] = prop.value
                else:
                    try:
                        meta["is_rotate"] = bool(int(prop.value))
                    except (TypeError, ValueError):
                        pass
        return meta

    def _screen_canvas(
        self,
        record: ScreenRecord,
        properties: list[WidgetProperty],
        project_canvas: dict[str, float],
    ) -> dict[str, float]:
        if record.kind == ScreenKind.POPUP:
            scene = next((p.value for p in properties if p.key == "sceneRect"), None)
            if isinstance(scene, (tuple, list)) and len(scene) == 4 and scene[2] and scene[3]:
                return {"width": float(scene[2]), "height": float(scene[3])}
        return dict(project_canvas)

    @staticmethod
    def _screen_row_name(
        project: Any | None, row_id: int, row_names: dict[int, str] | None = None
    ) -> str:
        """Return one widget row's ``Screen.Name`` (empty when absent)."""

        if row_names is not None:
            return row_names.get(row_id) or ""
        if project is not None:
            reader = getattr(project, "screen_row_name", None)
            if reader is not None:
                return reader(row_id) or ""
        return ""

    def _widget_label(
        self,
        props: list[WidgetProperty],
        row_id: int,
        project: Any | None = None,
        row_names: dict[int, str] | None = None,
    ) -> str:
        """Return the exported widget name.

        Patch operations (``bind_control_tag``, ``set_control_text`` …) address
        a widget by its database ``Screen.Name``, so that column wins over the
        compiler preamble's ``objectName``; ``row_<id>`` is the last resort for
        synthetic rows that carry neither.

        ``row_names`` is the preloaded ``Screen.Id -> Name`` map used by
        project-wide export.  When supplied it replaces the per-row
        ``screen_row_name`` query; when omitted (single-screen/test paths) the
        original per-row reader keeps the same semantics.
        """

        row_name = self._screen_row_name(project, row_id, row_names)
        if row_name:
            return row_name
        object_name = next(
            (p.value for p in props if p.key == "objectName" and isinstance(p.value, str)),
            None,
        )
        return object_name or f"row_{row_id}"

    @staticmethod
    def _dedupe_widget_name(name: str, exported: list[Any]) -> str:
        """Return ``name``, or ``name_<n>`` when an earlier row already used it.

        ``exported`` holds the widgets built so far for one screen in row
        (``Id``) order, so the first occurrence keeps the plain name and later
        duplicates take the next free suffix; a literal ``输入_11_2`` row also
        blocks that suffix.  Only names change, never widget order.
        """

        used = {widget.name for widget in exported}
        if name not in used:
            return name
        index = 2
        while f"{name}_{index}" in used:
            index += 1
        return f"{name}_{index}"

    def _template_names(
        self,
        value: Any,
        names_by_id: dict[int, str],
        record: ScreenRecord,
        issues: list[ExportIssue],
    ) -> list[str]:
        refs: list[str] = []
        if not isinstance(value, (list, tuple)):
            return refs
        for item in value:
            try:
                template_id = int(item)
            except (TypeError, ValueError):
                continue
            name = names_by_id.get(template_id)
            if name:
                refs.append(name)
            else:
                issues.append(
                    ExportIssue(
                        code="TEMPLATE_REF_UNRESOLVED",
                        screen_list_id=record.screen_list_id,
                        widget=None,
                        message=(
                            f"templateIds entry {item!r} does not match any ScreenList row"
                        ),
                    )
                )
        return refs

    def _bit_button_nav_target(self, props: list[WidgetProperty]) -> int | None:
        """Return the built-in nav target of a BitButton row, or ``None``."""

        return bit_button_nav_target(props)

    def _read_script_names(self, path: Path) -> set[str]:
        """Return the project's ``ScriptList.Name`` texts.

        ``Slot`` stores a script name verbatim (phase-21 §3.1), so membership —
        not a ``Script_`` prefix — identifies a script call.  A project with no
        scripts (the v5 acceptance copy) yields an empty set and its script-like
        rows stay ``native``.  Synthetic/legacy databases without the table
        also degrade to the empty set (raw ``native``) instead of aborting the
        whole export; a real bridge failure still surfaces on the next query.
        """

        if self.codec is None:
            return set()
        try:
            rows = self.codec.query(path, 'SELECT Name FROM "ScriptList"')
        except (HmiprojCodecError, sqlite3.Error):
            return set()
        names: set[str] = set()
        for row in rows:
            name = row[0] if row else None
            if isinstance(name, str) and name:
                names.add(name)
        return names

    def _read_tag_names(self, path: Path) -> dict[int, str]:
        """Return the project's positive ``Tags.Id -> Name`` map.

        Widget rows only carry the native numeric ``tagId``; the semantic DSL
        binds variables by name, so projection joins them through this map.
        The lookup is a single read-only ``codec.query`` (the bridge never
        opens the project for writing here).  A missing ``Tags`` table in a
        synthetic/legacy database degrades to an empty map: every
        ``WidgetSpec.tag`` then stays ``None`` instead of inventing a name.
        """

        if self.codec is None:
            return {}
        try:
            rows = self.codec.query(path, 'SELECT Id, Name FROM "Tags" WHERE Id > 0')
        except (HmiprojCodecError, sqlite3.Error):
            return {}
        names: dict[int, str] = {}
        for row in rows:
            if not row or len(row) < 2:
                continue
            try:
                row_id = int(row[0])
            except (TypeError, ValueError):
                continue
            name = row[1]
            if not isinstance(name, str):
                continue
            # ``export_tags`` strips ``Tags.Name``; mirror that so ``tag``
            # matches the exported ``tags[]`` entry exactly.
            stripped = name.strip()
            if stripped:
                names[row_id] = stripped
        return names

    def _read_function_rows(self, path: Path) -> list[dict[str, Any]]:
        rows = self.codec.query(
            path,
            'SELECT Id, TableId, Sender, Signal IS NULL, hex(Signal), '
            'Slot IS NULL, hex(Slot), Args IS NULL, hex(Args) FROM "function" ORDER BY Id',
        )

        def _text(is_null: Any, hex_text: Any) -> str | None:
            if is_null in ("1", 1):
                return None
            return bytes.fromhex(hex_text or "").decode("utf-8", errors="replace")

        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                table_id = int(row[1])
                sender = int(row[2])
            except (TypeError, ValueError):
                continue
            out.append(
                {
                    "id": row[0],
                    "table_id": table_id,
                    "sender": sender,
                    "signal": _text(row[3], row[4]) or "",
                    "slot": _text(row[5], row[6]) or "",
                    # None preserves SQL NULL (different from an empty string).
                    "args": _text(row[7], row[8]),
                }
            )
        return out
