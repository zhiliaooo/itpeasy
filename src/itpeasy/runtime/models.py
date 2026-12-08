"""Result and history dataclasses shared by the runtime controller and transports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any



@dataclass(slots=True)
class HistoryEntry:
    entry_id: str
    created_at: str
    project_name: str
    profile_version: str
    widget_count: int
    mode: str
    pasted: bool
    spec_dict: dict[str, Any]
    screenshot_path: str | None = None
    paste_scope: str = "widgets"
    paste_strategy: str = "batch"

    def to_summary(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "created_at": self.created_at,
            "project_name": self.project_name,
            "profile_version": self.profile_version,
            "widget_count": self.widget_count,
            "mode": self.mode,
            "pasted": self.pasted,
            "screenshot_path": self.screenshot_path,
            "paste_scope": self.paste_scope,
            "paste_strategy": self.paste_strategy,
        }



@dataclass(slots=True)
class ApplyResult:
    ok: bool
    entry_id: str
    mode_requested: str
    mode_executed: str
    clipboard_written: bool
    pasted: bool
    profile_version: str
    widget_count: int
    warnings: list[str] = field(default_factory=list)
    downgrade_reason: str | None = None
    screenshot_path: str | None = None
    window_title: str | None = None
    debug: dict[str, Any] = field(default_factory=dict)
    paste_scope: str = "widgets"
    strategy_requested: str = "batch"
    strategy_executed: str = "batch"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)



@dataclass(slots=True)
class UndoResult:
    ok: bool
    undone: bool
    message: str
    screenshot_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)



@dataclass(slots=True)
class ProjectApplyResult:
    ok: bool
    project_name: str
    mode_requested: str
    mode_executed: str
    pasted: bool
    profile_version: str
    screen_count: int
    screen_targets: dict[str, list[Any]] = field(default_factory=dict)
    screens: list[dict[str, Any]] = field(default_factory=list)
    templates: list[dict[str, Any]] = field(default_factory=list)
    popups: list[dict[str, Any]] = field(default_factory=list)
    screen_in_screens: list[dict[str, Any]] = field(default_factory=list)
    keyboards: list[dict[str, Any]] = field(default_factory=list)
    template_targets: dict[str, list[Any]] = field(default_factory=dict)
    popup_targets: dict[str, list[Any]] = field(default_factory=dict)
    screen_in_screen_targets: dict[str, list[Any]] = field(default_factory=dict)
    keyboard_targets: dict[str, list[Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    downgrade_reason: str | None = None
    window_title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
