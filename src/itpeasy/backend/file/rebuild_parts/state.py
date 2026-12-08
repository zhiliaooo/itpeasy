"""Mutable state carried between the mechanical rebuild stages (P31-G)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..codec import NativeSqliteCodec
from ..project import HmiprojProject, HmiprojWriteBatch


@dataclass(slots=True)
class RebuildState:
    """Everything the stage passes share during one ``rebuild_from_spec``."""

    spec: dict[str, Any]
    provenance_by_row: dict[int, dict[str, Any]]
    source_project: Path | None
    codec: NativeSqliteCodec
    project: HmiprojProject
    writer: HmiprojProject | HmiprojWriteBatch
    qt_major: int
    pos_tolerance: float
    align_z_value: bool
    warnings: list[str]

    rows: list[Iterable[Any]] = field(default_factory=list)
    cleared_ids: list[int] = field(default_factory=list)
    preserved_rows: list[dict[str, Any]] = field(default_factory=list)
    screen_id_map: dict[int, int] = field(default_factory=dict)
    name_to_new_id: dict[str, int] = field(default_factory=dict)
    new_screen_id_by_entry: dict[tuple[str, int], int] = field(
        default_factory=dict
    )
    screen_targets: dict[str, tuple[int, str]] = field(default_factory=dict)
    popup_targets: dict[str, tuple[int, str]] = field(default_factory=dict)
    source_rows: dict[int, dict[str, Any]] = field(default_factory=dict)
    widget_id_map: dict[int, int] = field(default_factory=dict)
    widget_id_by_entry_index: dict[tuple[str, int, int], int] = field(
        default_factory=dict
    )
    widget_ids_by_entry_name: dict[
        tuple[str, int], dict[str, list[int]]
    ] = field(default_factory=dict)
    builtin_skip_positions: dict[
        tuple[str, int, int], tuple[int, int]
    ] = field(default_factory=dict)
    builtin_shorthand_nav_widgets: set[tuple[str, int, int]] = field(
        default_factory=set
    )
    screens_created: int = 0
    widgets_created: int = 0
    events_created: int = 0
    groups_rebuilt: int = 0
    groups_skipped: int = 0
    builtin_nav_remapped: int = 0
    z_values_aligned: int = 0
    z_values_skipped: int = 0
