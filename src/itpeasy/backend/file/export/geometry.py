"""Canvas geometry recovery from native widget property streams."""

from __future__ import annotations

from typing import Any

from itpeasy.qt.datastream import WidgetProperty

from .models import WidgetGeometry


def extract_widget_geometry(
    properties: list[WidgetProperty],
) -> tuple[WidgetGeometry | None, str | None]:
    """Recover ``(x, y, width, height)`` from the envelope properties.

    Streams store ``geometry``/``rect`` relative to the widget origin plus an
    absolute ``pos``, so ``x = pos + origin.x`` works for every
    ``geometry_mode`` (top-left, centered, top-left rect).  ``Line`` rows carry
    a ``line`` delta instead and become ``x2``/``y2``.  Returns
    ``(None, reason)`` when nothing usable exists.
    """

    pos = next((p.value for p in properties if p.key == "pos"), None)
    box = next((p.value for p in properties if p.key in ("geometry", "rect")), None)
    line = next((p.value for p in properties if p.key == "line"), None)

    def _pair(value: Any) -> tuple[float, float] | None:
        if isinstance(value, (tuple, list)) and len(value) == 2:
            return (float(value[0]), float(value[1]))
        return None

    def _rect(value: Any) -> tuple[float, float, float, float] | None:
        if isinstance(value, (tuple, list)) and len(value) == 4:
            return (float(value[0]), float(value[1]), float(value[2]), float(value[3]))
        return None

    if line is not None:
        delta = _rect(line)
        point = _pair(pos) or (0.0, 0.0)
        if delta is None:
            return None, "line property is not a 4-tuple"
        return (
            WidgetGeometry(
                x=point[0],
                y=point[1],
                width=None,
                height=None,
                x2=point[0] + delta[2],
                y2=point[1] + delta[3],
            ),
            None,
        )
    if box is not None:
        rect = _rect(box)
        if rect is None:
            return None, "geometry property is not a 4-tuple"
        point = _pair(pos) or (0.0, 0.0)
        return (
            WidgetGeometry(
                x=point[0] + rect[0],
                y=point[1] + rect[1],
                width=rect[2],
                height=rect[3],
            ),
            None,
        )
    if pos is not None:
        point = _pair(pos)
        if point is None:
            return None, "pos property is not a point"
        return WidgetGeometry(x=point[0], y=point[1], width=None, height=None), None
    return None, "no geometry/pos/line properties in stream"
