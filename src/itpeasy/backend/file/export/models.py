"""Data carriers and constants for the ``.hmiproj`` exporter."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from itpeasy.dsl.models import ActionSpec


#: DSL action type carrying the raw native ``Slot``/``Args``/``Signal`` text.
NATIVE_ACTION_TYPE = "native"


class HmiprojExportError(RuntimeError):
    """Raised when an export cannot start (missing catalog/codec environment)."""


@dataclass(slots=True, frozen=True)
class ExportIssue:
    """One non-fatal export problem, rendered into the report."""

    code: str
    screen_list_id: int | None
    widget: str | None
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "screen_list_id": self.screen_list_id,
            "widget": self.widget,
            "message": self.message,
        }


@dataclass(slots=True)
class ExportResult:
    """Exported DSL spec plus the skip/unmap accounting."""

    source: Path
    mode: str  # "project" | "screen"
    spec: dict[str, Any]
    skipped_screens: list[dict[str, Any]] = field(default_factory=list)
    skipped_widgets: list[dict[str, Any]] = field(default_factory=list)
    unmapped_events: list[dict[str, Any]] = field(default_factory=list)
    dropped_screen_properties: Counter[str] = field(default_factory=Counter)
    issues: list[ExportIssue] = field(default_factory=list)
    #: ``Screen`` rows with ``ClassName='Group'`` recorded in provenance.
    groups_exported: int = 0
    #: Side-car provenance payload (``--provenance``), or ``None`` when disabled.
    #: Lives outside the spec dict so ``validate-project`` keeps accepting it.
    provenance: dict[str, Any] | None = None

    def report(self) -> dict[str, Any]:
        """Return the summary payload: counts plus skipped/unmapped details."""
        spec = self.spec
        if self.mode == "project":
            screen_dicts = (
                list(spec.get("screens", []))
                + list(spec.get("templates", []))
                + list(spec.get("popups", []))
                + list(spec.get("screen_in_screens", []))
                + list(spec.get("keyboards", []))
            )
        else:
            screen_dicts = [spec]
        widget_count = sum(len(s.get("widgets", [])) for s in screen_dicts)
        exported_events: list[dict[str, Any]] = []
        for screen in screen_dicts:
            for widget in screen.get("widgets") or []:
                exported_events.extend(widget.get("events") or [])
            exported_events.extend(screen.get("screen_events") or [])
        native_count = sum(
            1
            for event in exported_events
            for action in event.get("actions") or []
            if action.get("type") == NATIVE_ACTION_TYPE
        )
        screen_count = len(screen_dicts)
        return {
            "source": str(self.source),
            "mode": self.mode,
            "screens": {
                "exported": screen_count,
                "skipped": len(self.skipped_screens),
                "skipped_detail": self.skipped_screens,
            },
            "widgets": {
                "exported": widget_count,
                "skipped": len(self.skipped_widgets),
                "skipped_detail": self.skipped_widgets,
            },
            "groups": {
                "exported": self.groups_exported,
            },
            "events": {
                "exported": len(exported_events),
                "native": native_count,
                "unmapped": len(self.unmapped_events),
                "unmapped_detail": self.unmapped_events,
            },
            "dropped_screen_properties": dict(self.dropped_screen_properties),
            "warnings": [issue.to_dict() for issue in self.issues],
        }


@dataclass(slots=True, frozen=True)
class ScreenRefArgs:
    """Parsed ``(name#ScreenList.Id%2[,x,y])`` event argument expression."""

    name: str
    screen_id: int
    x: int
    y: int


@dataclass(slots=True, frozen=True)
class MappedEventRow:
    """One native ``function`` row mapped to a DSL event/action pair.

    ``trigger`` is the DSL trigger for the three mapped signals, or the raw
    signal text for unknown signals.  ``signal`` carries that raw text so a
    round-trip keeps ``loaded()``/``timeout()`` exactly.  ``code`` is set when
    the row must be reported instead of exported (dangling nav target).
    """

    trigger: str
    signal: str | None
    action: ActionSpec | None = None
    code: str | None = None
    target_name: str | None = None
    target_id: int | None = None


@dataclass(slots=True, frozen=True)
class WidgetGeometry:
    """Recovered canvas geometry for one widget row."""

    x: float
    y: float
    width: float | None
    height: float | None
    x2: float | None = None
    y2: float | None = None
