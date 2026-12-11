"""Projector helper: one native widget row into a ``WidgetSpec``."""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.models import WidgetSpec
from itpeasy.qt.datastream import WidgetProperty

from .geometry import extract_widget_geometry
from .models import ExportIssue, WidgetGeometry
from .variants import _json_value


#: Envelope/preamble property keys shared by every widget stream.  They are
#: produced by the compiler (or ITP itself), carry no user-facing value, and
#: are excluded from ``WidgetSpec.extra``.  ``geometry``/``pos``/``rect``/
#: ``line`` are consumed by the geometry recovery instead.
ENVELOPE_PROPERTY_KEYS = frozenset(
    {
        "className",
        "section",
        "id",
        "objectName",
        "transform",
        "sceneBoundingRect",
        "zValue",
        "childIds",
        "geometry",
        "pos",
        "rect",
        "line",
    }
)


def build_widget(
    kind: str,
    label: str,
    props: list[WidgetProperty],
    screen_list_id: int,
    *,
    tag_names_by_id: dict[int, str] | None = None,
) -> tuple[WidgetSpec, list[ExportIssue]]:
    """Build one DSL widget; ``tag_names_by_id`` resolves the native ``tagId``.

    ``tag_id`` is always kept verbatim (``-1``/``0`` mean unbound).  Only a
    positive id present in ``tag_names_by_id`` fills ``tag``; an unresolved id
    keeps ``tag=None`` so no variable name is ever invented here.
    """

    issues: list[ExportIssue] = []
    geometry, reason = extract_widget_geometry(props)
    if geometry is None:
        issues.append(
            ExportIssue(
                code="GEOMETRY_MISSING",
                screen_list_id=screen_list_id,
                widget=label,
                message=f"widget {label!r} geometry unavailable ({reason}); defaults to 0",
            )
        )
        geometry = WidgetGeometry(x=0.0, y=0.0, width=None, height=None)

    text: str | None = None
    tag_id = -1
    extra: dict[str, Any] = {}
    for prop in props:
        if prop.key in ENVELOPE_PROPERTY_KEYS or prop.value is None:
            # Envelope keys belong to the compiler preamble; NULL payloads
            # (unset QStrings) would fail the DSL schema type check.
            continue
        if prop.key == "text" and isinstance(prop.value, str):
            text = prop.value
            continue
        if prop.key == "tagId":
            try:
                tag_id = int(prop.value)
            except (TypeError, ValueError):
                extra[prop.key] = _json_value(
                    prop.value, qtype=prop.qtype, is_null=prop.is_null
                )
            continue
        extra[prop.key] = _json_value(
            prop.value, qtype=prop.qtype, is_null=prop.is_null
        )

    # ``tagId`` is a native ``Tags.Id``; the DSL binds variables by name.
    # Resolve through the project map so ``tag``/``tag_id`` stay a pair.
    tag = None
    if tag_id > 0 and tag_names_by_id:
        tag = tag_names_by_id.get(tag_id)

    widget = WidgetSpec(
        type=kind,
        x=round(float(geometry.x)),
        y=round(float(geometry.y)),
        width=round(float(geometry.width)) if geometry.width is not None else None,
        height=round(float(geometry.height)) if geometry.height is not None else None,
        x2=round(float(geometry.x2)) if geometry.x2 is not None else None,
        y2=round(float(geometry.y2)) if geometry.y2 is not None else None,
        name=label,
        text=text,
        tag=tag,
        tag_id=tag_id,
        extra=extra,
    )
    return widget, issues
