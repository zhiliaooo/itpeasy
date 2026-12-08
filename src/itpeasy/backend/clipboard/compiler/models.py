"""Compiler result models, shared constants and pure helpers.

This is the lowest layer of :mod:`itpeasy.backend.clipboard.compiler`.
Sibling compiler modules import these names; this module must not import any
of them, so the package dependency graph stays acyclic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from itpeasy.dsl.validator import ValidationResult
from itpeasy.profiles.base import ScreenEvent, WidgetBlock
from itpeasy.version.registry import ProfileResolution


IDENTITY_TRANSFORM = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
PADDED_FRAME_WIDGET_TYPES = frozenset({"text", "number_field", "string_field", "datetime"})
NATIVE_TEXT_INSET_X = 4
ALIGN_MAP = {
    "left": 129,    # Qt::AlignLeft | Qt::AlignVCenter (0x0081)
    "center": 132,  # Qt::AlignHCenter | Qt::AlignVCenter (0x0084)
    "right": 130,   # Qt::AlignRight | Qt::AlignVCenter (0x0082)
}
PEN_STYLE_MAP = {
    "none": 0,
    "solid": 1,
    "dashed": 2,
    "dotted": 3,
    "dash_dot": 4,
    "dash_dot_dot": 5,
}
ORIENTATION_MAP = {
    "horizontal": 1,
    "vertical": 2,
}
_DATE_FMT_XLATE = str.maketrans({"Y": "y", "D": "d", "m": "M"})
_TIME_FMT_XLATE = str.maketrans({"H": "h", "M": "m", "S": "s", "Z": "z"})


def _normalize_date_format(fmt: str) -> str:
    """Normalize user date format tokens (e.g. `YYYY-MM-DD`) to Qt 4 `QDateTime` syntax."""
    return fmt.strip().translate(_DATE_FMT_XLATE)


def _normalize_time_format(fmt: str) -> str:
    """Normalize user time format tokens (e.g. `HH:MM:SS`) to Qt 4 `QDateTime` syntax."""
    return fmt.strip().translate(_TIME_FMT_XLATE)
SIGNAL_MAP = {
    "press": "pressed()",
    "release": "released()",
    "click": "clicked()",
}


def resolve_screen_target(
    target_screen: str | None,
    screen_id: int | None,
    screen_name: str | None,
    screen_targets: dict[str, tuple[int, str]] | None = None,
) -> tuple[int, str]:
    """Resolve a target screen reference into `(int_screen_id, screen_name)`."""
    if screen_targets:
        if target_screen is not None and target_screen in screen_targets:
            sid, sname = screen_targets[target_screen]
            return int(sid), str(screen_name or sname)
        if screen_id is not None:
            for key in (str(screen_id), f"{int(screen_id):05d}"):
                if key in screen_targets:
                    sid, sname = screen_targets[key]
                    return int(sid), str(screen_name or sname)
        if target_screen is not None and target_screen.isdigit():
            for key in (str(int(target_screen)), f"{int(target_screen):05d}"):
                if key in screen_targets:
                    sid, sname = screen_targets[key]
                    return int(sid), str(screen_name or sname)

    resolved_sid: int | None = None
    if screen_id is not None:
        resolved_sid = int(screen_id)
    elif target_screen is not None and target_screen.strip().isdigit():
        resolved_sid = int(target_screen.strip())

    if resolved_sid is None or resolved_sid <= 0:
        raise ValueError(
            f"Cannot resolve navigation target (target_screen={target_screen!r}, screen_id={screen_id!r}) "
            "to a positive integer screen_id. Provide screen_targets or target_screen_id."
        )

    resolved_name = screen_name
    if not resolved_name:
        if target_screen and not target_screen.strip().isdigit():
            resolved_name = target_screen.strip()
        else:
            resolved_name = f"画面_{resolved_sid}"
    return resolved_sid, resolved_name


@dataclass(slots=True)
class CompiledScreen:
    resolution: ProfileResolution
    validation: ValidationResult
    widgets: list[WidgetBlock]
    clipboard_items: list[tuple[str, bytes]]
    events: list[ScreenEvent] = field(default_factory=list)
    screen_refs: list[tuple[int, str]] = field(default_factory=list)


@dataclass(slots=True)
class CompiledWidgetSteps:
    resolution: ProfileResolution
    validation: ValidationResult
    widgets: list[WidgetBlock]
    whole_screen_seed_items: list[tuple[str, bytes]]
    per_widget_items: list[list[tuple[str, bytes]]]
    full_clipboard_items: list[tuple[str, bytes]]
    events: list[ScreenEvent] = field(default_factory=list)
    screen_refs: list[tuple[int, str]] = field(default_factory=list)


NATIVE_ENVELOPE_KEYS = frozenset(
    {"className", "section", "id", "objectName", "transform", "geometry", "pos", "rect", "line"}
)


INT_GEOMETRY_QTYPES = frozenset({19, 21, 25})  # QRect, QSize, QPoint carry ints


class ExtraFidelityWarning(RuntimeWarning):
    """A raw ``extra`` value was re-encoded approximately or ignored.

    The native template keeps its captured bytes whenever a value cannot be
    rebuilt losslessly; this warning makes the degradation visible instead of
    silently dropping the override.
    """
