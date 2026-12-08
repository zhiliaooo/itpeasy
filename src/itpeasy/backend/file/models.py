"""Result models for the ``.hmiproj`` (native encrypted SQLite) MVP."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from itpeasy.dsl.kinds import ScreenKind


@dataclass(slots=True, frozen=True)
class ScreenRecord:
    """A row from ``ScreenList`` merged with its ``Screen`` widget rows.

    ``folder_id``/``kind``/``visible`` are additive fields with defaults so
    earlier positional construction stays valid.  ``visible`` follows the
    Phase 12b inference (positive ids and ``<= -40000`` templates), pending
    ITP screenshot acceptance; see ``docs/re/phase-12b-screen-kind-classifier.md``.
    """

    screen_list_id: int
    name: str
    class_name: str | None
    has_screen_row: bool
    data_length: int
    widget_count: int
    folder_id: int = -1
    kind: str = ScreenKind.UNKNOWN
    visible: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "screen_list_id": self.screen_list_id,
            "name": self.name,
            "class_name": self.class_name,
            "has_screen_row": self.has_screen_row,
            "data_length": self.data_length,
            "widget_count": self.widget_count,
            "folder_id": self.folder_id,
            "kind": self.kind,
            "visible": self.visible,
        }


@dataclass(slots=True, frozen=True)
class HmiprojInfo:
    """Read-only summary of an ``.hmiproj`` project database."""

    file_size: int
    header_hex: str
    encrypted: bool
    sqlite_version: str
    page_size: int
    page_count: int
    table_count: int
    screen_count: int
    screen_names: tuple[str, ...]
    font_count: int
    qss_count: int
    integrity_ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_size": self.file_size,
            "header_hex": self.header_hex,
            "encrypted": self.encrypted,
            "sqlite_version": self.sqlite_version,
            "page_size": self.page_size,
            "page_count": self.page_count,
            "table_count": self.table_count,
            "screen_count": self.screen_count,
            "screen_names": list(self.screen_names),
            "font_count": self.font_count,
            "qss_count": self.qss_count,
            "integrity_ok": self.integrity_ok,
        }


@dataclass(slots=True, frozen=True)
class DuplicateScreenResult:
    """Outcome of copying one screen, its widget rows, and its ``function`` rows."""

    new_screen_list_id: int
    widgets_copied: int
    events_copied: int
    events_skipped: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "new_screen_list_id": self.new_screen_list_id,
            "widgets_copied": self.widgets_copied,
            "events_copied": self.events_copied,
            "events_skipped": self.events_skipped,
        }


@dataclass(slots=True, frozen=True)
class RebuildResult:
    """Outcome of rebuilding a project copy from an exported DSL spec (Phase 15)."""

    out_project: Path
    spec_path: Path
    #: ``None`` when the rebuild ran without a source project (Phase 16:
    #: widget rows are compiled from the spec instead of copied).
    source_project: Path | None
    base_project: Path
    screens_created: int
    widgets_created: int
    events_created: int
    #: old ``ScreenList.Id`` -> new ``ScreenList.Id``
    screen_id_map: dict[int, int]
    #: old ``Screen`` row ``Id`` -> new ``Screen`` row ``Id``
    widget_id_map: dict[int, int]
    #: ``ScreenList.Id`` rows removed by the clear pass
    cleared_screen_ids: tuple[int, ...]
    #: non-fatal notes (unmapped event targets, missing provenance, ...)
    warnings: tuple[str, ...]
    #: transaction granularity: ``"single"`` (one transaction for the whole
    #: rebuild) or ``"per-operation"`` (one transaction per write op).
    transactions: str
    integrity_ok: bool
    still_encrypted: bool
    #: ``None`` when no source project was used.
    source_sha256: str | None
    out_sha256: str
    #: Screen-level property write-back counters (``backgroundBrush`` /
    #: ``isTitleEnabled``: written, failed, skipped + skip reasons).
    screen_properties: dict[str, Any] = field(default_factory=dict)
    #: ``BitButton`` built-in ``activeScreenId`` values remapped to rebuilt
    #: screen ids (one carrier in ``Screen.Data``; no duplicate function row).
    builtin_nav_remapped: int = 0
    #: ``screen_in_screen`` / ``keyboard`` rows left untouched because the DSL
    #: cannot rebuild them (and the spec did not name their old id).
    preserved_screen_ids: tuple[int, ...] = ()
    #: ``Group`` rows created: source-mode provenance shells (Phase 23) plus
    #: screen-level DSL ``groups`` on ``--no-source`` rebuilds (Phase 26).
    groups_rebuilt: int = 0
    #: ``Group`` rows not created: missing/ambiguous child, nested group,
    #: overlapping membership, source-mode provenance Groups in ``--no-source``
    #: (Phase 23), or a malformed DSL ``groups`` entry (Phase 26).
    groups_skipped: int = 0
    #: Source-mode opt-in ``align_z_value`` rewrites: widgets whose source
    #: ``zValue`` equalled their source row id and were re-pointed at the new
    #: ``Screen.Id``.
    z_values_aligned: int = 0
    #: Widgets where alignment was requested but refused/unsafe (custom
    #: stacking, missing/non-double ``zValue``, byte guard); the copied row
    #: keeps its source bytes.
    z_values_skipped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "out_project": str(self.out_project),
            "spec_path": str(self.spec_path),
            "source_project": str(self.source_project),
            "base_project": str(self.base_project),
            "screens_created": self.screens_created,
            "widgets_created": self.widgets_created,
            "events_created": self.events_created,
            "screen_id_map": {
                str(old): new for old, new in self.screen_id_map.items()
            },
            "widget_id_map": {
                str(old): new for old, new in self.widget_id_map.items()
            },
            "cleared_screen_ids": list(self.cleared_screen_ids),
            "warnings": list(self.warnings),
            "transactions": self.transactions,
            "integrity_ok": self.integrity_ok,
            "still_encrypted": self.still_encrypted,
            "source_sha256": self.source_sha256,
            "out_sha256": self.out_sha256,
            "screen_properties": self.screen_properties,
            "builtin_nav_remapped": self.builtin_nav_remapped,
            "preserved_screen_ids": list(self.preserved_screen_ids),
            "groups_rebuilt": self.groups_rebuilt,
            "groups_skipped": self.groups_skipped,
            "z_values_aligned": self.z_values_aligned,
            "z_values_skipped": self.z_values_skipped,
        }


@dataclass(slots=True, frozen=True)
class WriteProbeResult:
    """Outcome of the non-destructive write probe performed on a copy."""

    success: bool
    out_path: Path
    out_size: int
    still_encrypted: bool
    integrity_ok: bool
    original_sha256: str
    output_sha256: str
    differing_pages: tuple[int, ...]
    max_page: int
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "out_path": str(self.out_path),
            "out_size": self.out_size,
            "still_encrypted": self.still_encrypted,
            "integrity_ok": self.integrity_ok,
            "original_sha256": self.original_sha256,
            "output_sha256": self.output_sha256,
            "differing_pages": list(self.differing_pages),
            "max_page": self.max_page,
            "notes": list(self.notes),
        }