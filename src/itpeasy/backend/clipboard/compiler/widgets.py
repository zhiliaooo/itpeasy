"""Compile widget specs into clipboard property blocks.

Handwritten catalog widgets, native template substitution, geometry, pen
styling, status/font payloads and padding lowering live here.  Event actions
are compiled by :mod:`.actions`; raw extra properties by :mod:`.extra`.
"""

from __future__ import annotations

import base64
from dataclasses import replace
from typing import Any

from itpeasy.dsl.models import WidgetSpec
from itpeasy.dsl.themes import _variant_defaults, build_widget_qss, get_theme
from itpeasy.profiles.base import ScreenEvent, WidgetBlock
from itpeasy.qt.datastream import (
    QColorValue,
    QFontValue,
    WidgetProperty,
    decode_status_data,
    encode_i18n_fonts,
    encode_status_data,
    parse_property_stream,
)

from ..whitebox import (
    build_status_data_from_states,
    encode_rect_state_colors,
)
from .actions import _compile_widget_actions
from .extra import _encode_extra_props, _extra_widget_property
from .models import (
    ALIGN_MAP,
    IDENTITY_TRANSFORM,
    INT_GEOMETRY_QTYPES,
    NATIVE_TEXT_INSET_X,
    ORIENTATION_MAP,
    PADDED_FRAME_WIDGET_TYPES,
    PEN_STYLE_MAP,
    _normalize_date_format,
    _normalize_time_format,
)

from .whitebox_props import (
    _DSL_META_EXTRA_KEYS,
    _apply_alarm_bar_style,
    _apply_slider_style,
    _apply_timer_style,
    _apply_trend_view_style,
    _compile_chart_whitebox_props,
    _compile_visibility_props,
    _number_field_is_hex,
    _resolve_number_field_text,
)


def _find_animation_section_index(props: list[WidgetProperty]) -> int | None:
    """Locate the index of the animation ``section`` marker inside a widget stream."""
    for idx, prop in enumerate(props):
        if prop.key == "section" and isinstance(prop.value, str) and prop.value.endswith("Animation"):
            return idx
    section_indices = [idx for idx, prop in enumerate(props) if prop.key == "section"]
    if len(section_indices) >= 2:
        return section_indices[1]
    return None


def _geometry_props(
    geometry_mode: str, widget: WidgetSpec, width: float, height: float
) -> list[WidgetProperty]:
    """Envelope geometry for the catalog's `geometry_mode`."""
    if geometry_mode == "top_left_geometry":
        return [
            WidgetProperty("geometry", 20, 0, (0.0, 0.0, width, height)),
            WidgetProperty("pos", 26, 0, (float(widget.x), float(widget.y))),
        ]
    if geometry_mode == "centered_geometry":
        hw, hh = width / 2.0, height / 2.0
        return [
            WidgetProperty("geometry", 20, 0, (-hw, -hh, width, height)),
            WidgetProperty("pos", 26, 0, (float(widget.x) + hw, float(widget.y) + hh)),
        ]
    if geometry_mode == "top_left_rect":
        return [
            WidgetProperty("rect", 20, 0, (0.0, 0.0, width, height)),
            WidgetProperty("pos", 26, 0, (float(widget.x), float(widget.y))),
        ]
    if geometry_mode == "line":
        if (
            widget.x2 is None
            and widget.y2 is None
            and widget.width is not None
            and widget.height is not None
        ):
            w_f, h_f = float(widget.width), float(widget.height)
            thin = max(4.0, float(widget.border_width or 1) + 1.0)
            if abs(h_f) <= thin and abs(w_f) > abs(h_f) * 4.0:
                dx, dy = w_f, 0.0
            elif abs(w_f) <= thin and abs(h_f) > abs(w_f) * 4.0:
                dx, dy = 0.0, h_f
            else:
                dx, dy = w_f, h_f
        else:
            dx = (widget.x2 - widget.x) if widget.x2 is not None else width
            dy = (widget.y2 - widget.y) if widget.y2 is not None else (
                float(widget.height) if widget.height is not None else 0.0
            )
        return [
            WidgetProperty("line", 24, 0, (0.0, 0.0, float(dx), float(dy))),
            WidgetProperty("pos", 26, 0, (float(widget.x), float(widget.y))),
        ]
    raise ValueError(f"Unknown geometry_mode={geometry_mode!r} for widget {widget.type!r}")


def _native_geometry_values(
    meta: dict[str, Any], widget: WidgetSpec, width: float, height: float
) -> dict[str, Any]:
    """Values the captured geometry keys should carry after compilation.

    The template keeps exactly the keys the captured instance wrote (`pos` plus
    `geometry`/`rect`, absolute `geometry` for TrendView, `line` for line-ish
    classes), so substitution must follow that shape instead of inventing keys.
    Line classes are translated only: the captured point set is left untouched.
    """
    mode = meta.get("geometry_mode", "top_left_geometry")
    captured = meta.get("captured_geo") or {}
    x, y = float(widget.x), float(widget.y)
    values: dict[str, Any] = {}
    geo = captured.get("geometry")
    rect = captured.get("rect")
    if mode == "centered_geometry" and geo:
        gx, gy, cap_w, cap_h = geo
        sx = width / cap_w if cap_w else 1.0
        sy = height / cap_h if cap_h else 1.0
        values["geometry"] = (gx * sx, gy * sy, width, height)
        values["pos"] = (x + width / 2.0, y + height / 2.0)
    elif mode == "absolute_geometry" and geo:
        values["geometry"] = (x, y, width, height)
    elif mode == "top_left_rect" and rect:
        rx, ry, cap_w, cap_h = rect
        sx = width / cap_w if cap_w else 1.0
        sy = height / cap_h if cap_h else 1.0
        values["rect"] = (rx * sx, ry * sy, width, height)
        values["pos"] = (x, y)
    elif mode == "line":
        values["pos"] = (x, y)
    else:
        values["pos"] = (x, y)
        if geo:
            gx, gy, cap_w, cap_h = geo
            sx = width / cap_w if cap_w else 1.0
            sy = height / cap_h if cap_h else 1.0
            values["geometry"] = (gx * sx, gy * sy, width, height)
    return values


def _compile_native_widget(
    widget: WidgetSpec,
    *,
    meta: dict[str, Any],
    item_id: int,
    index: int,
) -> tuple[WidgetBlock, list[ScreenEvent], list[tuple[int, str, int]]]:
    """Compile a class that has no handwritten template, using its captured stream.

    The template is the whole property stream a real ITP instance wrote --
    `className`, the leading `section` marker, `id`, `objectName`, auto-resize
    flags, `transform`, geometry and the trailing animation `section` included.
    Values are substituted in place, so property order, section positions and
    untouched payloads stay byte-identical to the capture.

    Stripping the envelope and re-emitting it was what a previous revision did,
    and ITP dropped every such widget while pasting: the leading `section` had
    become the animation section instead of the concrete base class.
    """
    class_name = meta["class_name"]
    default_w, default_h = meta.get("default_size", [100.0, 40.0])
    width = float(widget.width if widget.width is not None else default_w)
    height = float(widget.height if widget.height is not None else default_h)
    object_name = widget.name or f"{class_name}_{index}"

    template = parse_property_stream(
        base64.b64decode(meta["template_stream_b64"]), qt_major=int(meta.get("qt_major", 4))
    )
    declared: dict[str, Any] = meta.get("properties") or {}
    enum_tables: dict[str, dict[str, int]] = meta.get("enums") or {}

    overrides: dict[str, Any] = dict(widget.extra)
    style_props: dict[str, WidgetProperty] = {}
    if class_name == "TrendView":
        _apply_trend_view_style(widget, overrides)
    elif class_name == "Slider":
        _apply_slider_style(widget, overrides)
    elif class_name == "TimerItem":
        _apply_timer_style(widget, overrides)
    elif class_name == "AlarmBar":
        style_props = _apply_alarm_bar_style(widget, overrides)
    whitebox_props = _compile_chart_whitebox_props(class_name, overrides)
    if style_props:
        for k, v in style_props.items():
            whitebox_props.setdefault(k, v)
    if meta.get("supports_text") and widget.text is not None:
        overrides["text"] = widget.text
    if meta.get("supports_tag_id") and widget.tag_id is not None:
        overrides["tagId"] = int(widget.tag_id)
    if meta.get("supports_stylesheet") and widget.qss:
        overrides["styleSheet"] = widget.qss

    envelope = {
        "id": WidgetProperty("id", 2, 0, item_id),
        "objectName": WidgetProperty("objectName", 10, 0, object_name),
        "transform": WidgetProperty("transform", 81, 0, IDENTITY_TRANSFORM),
    }
    geometry_values = _native_geometry_values(meta, widget, width, height)

    props: list[WidgetProperty] = []
    for prop in template:
        if prop.key == "className":
            if str(prop.value) != class_name:
                raise ValueError(
                    f"native template for {widget.type!r} carries className={prop.value!r}, "
                    f"expected {class_name!r}"
                )
            props.append(prop)
        elif prop.key in envelope:
            props.append(envelope[prop.key])
        elif prop.key in geometry_values:
            value = geometry_values[prop.key]
            if prop.qtype in INT_GEOMETRY_QTYPES:
                value = tuple(int(round(component)) for component in value)
            props.append(WidgetProperty(prop.key, prop.qtype, prop.is_null, value))
        elif prop.key in whitebox_props:
            props.append(whitebox_props.pop(prop.key))
        elif prop.key in overrides:
            value = overrides.pop(prop.key)
            spec = declared.get(prop.key) or {}
            if "qtype" not in spec and "qtype_id" not in spec and prop.qtype is not None:
                # The recovered class_properties map is a superset of the
                # observed catalog but can omit inherited properties (e.g.
                # Gauge's isHorizonal from Bar).  The captured template still
                # carries the authoritative qtype for this stream; qtype 0 is
                # an invalid/null variant and must be kept, not guessed.
                spec = {**spec, "qtype": prop.qtype}
            props.append(
                _extra_widget_property(prop.key, value, spec, enum_tables)
                or prop
            )
        else:
            props.append(prop)

    extras = list(whitebox_props.values()) + _encode_extra_props(
        overrides, declared, enum_tables, {prop.key for prop in props} | set(whitebox_props)
    )
    if extras:
        anim_idx = _find_animation_section_index(props)
        insert_at = anim_idx if anim_idx is not None else len(props)
        props[insert_at:insert_at] = extras

    vis_props = _compile_visibility_props(widget)
    if vis_props:
        anim_idx = _find_animation_section_index(props)
        if anim_idx is not None:
            props[anim_idx + 1 : anim_idx + 1] = vis_props
        else:
            props.extend(vis_props)

    return WidgetBlock(props=props), [], []


def _append_pen_props(
    props: list[WidgetProperty],
    *,
    pen_w: float | int | None,
    border_style: str | None,
) -> None:
    """Append Qt `penStyle` / `penWidth` properties for shape borders and lines."""
    pen_style_val = (
        PEN_STYLE_MAP.get(border_style.strip().lower()) if border_style is not None else None
    )
    if pen_w is None and pen_style_val is None:
        return
    pen_w_int = max(0, int(round(pen_w))) if pen_w is not None else 1
    if pen_w_int == 0 or pen_style_val == 0:
        props.append(WidgetProperty("penStyle", 2, 0, 0))
        props.append(WidgetProperty("penWidth", 2, 0, 0))
    else:
        if pen_style_val is not None:
            props.append(WidgetProperty("penStyle", 2, 0, pen_style_val))
        props.append(WidgetProperty("penWidth", 2, 0, pen_w_int))


def _compile_single_widget(
    widget: WidgetSpec,
    *,
    item_id: int,
    index: int,
    theme_name: str,
    catalog: dict[str, Any],
    next_event_id: int = 1,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    self_screen: tuple[int, str] | None = None,
) -> tuple[
    WidgetBlock,
    list[ScreenEvent],
    list[tuple[int, str, int]],
    int,
    list[ValidationIssue],
]:
    meta = catalog[widget.type]
    if meta.get("template") == "native":
        block, events, refs = _compile_native_widget(
            widget, meta=meta, item_id=item_id, index=index
        )
        # Native classes bind events through the same header event table; the
        # captured template stream stays untouched.
        ev_events, ev_refs, next_event_id, ev_warnings = _compile_widget_actions(
            widget,
            item_id=item_id,
            next_event_id=next_event_id,
            screen_targets=screen_targets,
            popup_targets=popup_targets,
            self_screen=self_screen,
        )
        return block, events + ev_events, refs + ev_refs, next_event_id, ev_warnings
    class_name = meta["class_name"]
    anim_section = meta["animation_section"]
    geom_mode = meta["geometry_mode"]
    def_w, def_h = meta.get("default_size", [100, 40])
    width = float(widget.width if widget.width is not None else def_w)
    height = float(widget.height if widget.height is not None else def_h)
    object_name = widget.name or f"{class_name}_{index}"

    props: list[WidgetProperty] = [
        WidgetProperty("className", 10, 0, class_name),
        WidgetProperty("section", 10, 0, "AbstractItem"),
        WidgetProperty("id", 2, 0, item_id),
        WidgetProperty("objectName", 10, 0, object_name),
    ]

    if meta.get("has_auto_resize"):
        props.append(WidgetProperty("autoResize", 1, 0, False))

    props.append(WidgetProperty("transform", 81, 0, IDENTITY_TRANSFORM))
    props.extend(_geometry_props(geom_mode, widget, width, height))

    if meta.get("has_operation_record"):
        props.append(WidgetProperty("operationRecordEnabled", 1, 0, True))

    if meta.get("supports_text"):
        if widget.type == "number_field":
            text_val = _resolve_number_field_text(
                widget, str(meta.get("default_text", "00000.00"))
            )
        else:
            text_val = widget.text
            if text_val is None:
                text_val = meta.get("default_text", "" if widget.type == "card" else widget.type)
        props.append(WidgetProperty("text", 10, 0, text_val))

    if meta.get("supports_tag_id"):
        props.append(WidgetProperty("tagId", 2, 0, int(widget.tag_id)))

    if "status_data_b64" in meta or "fill_style" in meta:
        palette = get_theme(theme_name)
        vdef = _variant_defaults(widget, palette)
        bg_hex = widget.bg_color if widget.bg_color is not None else vdef.get("bg_color")
        if "status_data_b64" in meta:
            raw_status = base64.b64decode(meta["status_data_b64"])
            states_spec = widget.extra.get("states")
            if isinstance(states_spec, list) and states_spec:
                # High-level multi-state DSL -> white-box statusData; the vendor
                # template is the skeleton so fonts/unknown fields survive.
                raw_status = build_status_data_from_states(
                    states_spec, template_raw=raw_status
                )
            elif widget.type in ("bit_button", "word_button"):
                fg_hex = widget.color if widget.color is not None else vdef.get("color")
                status_val = decode_status_data(raw_status)
                for entry in status_val.entries:
                    if widget.text is not None:
                        entry.text = widget.text
                    if isinstance(fg_hex, str) and fg_hex.startswith("#"):
                        entry.fg_color = QColorValue.from_hex(fg_hex)
                    if isinstance(bg_hex, str) and bg_hex.startswith("#"):
                        entry.bg_color = QColorValue.from_hex(bg_hex)
                raw_status = encode_status_data(status_val)
            props.append(WidgetProperty("statusData", 12, 0, raw_status))
        if "fill_style" in meta:
            if widget.type in ("bit_button", "word_button") and bg_hex == "transparent":
                fill_style_val = 0
            else:
                fill_style_val = int(meta["fill_style"])
            props.append(WidgetProperty("fillStyle", 2, 0, fill_style_val))

    # Compile dual-mode navigation / popup / previous-screen widget events
    widget_events, widget_screen_refs, next_event_id, event_warnings = (
        _compile_widget_actions(
            widget,
            item_id=item_id,
            next_event_id=next_event_id,
            screen_targets=screen_targets,
            popup_targets=popup_targets,
            self_screen=self_screen,
            props=props,
        )
    )

    for extra_def in meta.get("extra_props", []):
        if extra_def["key"] not in widget.extra:
            props.append(WidgetProperty(extra_def["key"], int(extra_def["qtype"]), 0, extra_def["value"]))

    if widget.type == "number_field":
        props.append(WidgetProperty("upperLimit", 10, 0, "<No limit>#0"))
        props.append(WidgetProperty("lowerLimit", 10, 0, "<No limit>#0"))
    elif widget.type == "datetime":
        if widget.show_date is not None and "displayDate" not in widget.extra:
            props.append(WidgetProperty("displayDate", 1, 0, bool(widget.show_date)))
        if widget.show_time is not None and "displayTime" not in widget.extra:
            props.append(WidgetProperty("displayTime", 1, 0, bool(widget.show_time)))
        if widget.show_weekday is not None and "displayDay" not in widget.extra:
            props.append(WidgetProperty("displayDay", 1, 0, bool(widget.show_weekday)))
        if widget.date_format is not None and "dateDisplayMode" not in widget.extra:
            props.append(WidgetProperty("dateDisplayMode", 10, 0, _normalize_date_format(widget.date_format)))
        if widget.time_format is not None and "timeDisplayMode" not in widget.extra:
            props.append(WidgetProperty("timeDisplayMode", 10, 0, _normalize_time_format(widget.time_format)))
    elif widget.type == "progress_bar":
        if "textVisible" not in widget.extra:
            props.append(
                WidgetProperty(
                    "textVisible",
                    1,
                    0,
                    True if widget.text_visible is None else bool(widget.text_visible),
                )
            )
        if widget.min_value is not None and "minimum" not in widget.extra:
            props.append(WidgetProperty("minimum", 6, 0, float(widget.min_value)))
        if widget.max_value is not None and "maximum" not in widget.extra:
            props.append(WidgetProperty("maximum", 6, 0, float(widget.max_value)))
        if widget.value is not None and "value" not in widget.extra:
            props.append(WidgetProperty("value", 6, 0, float(widget.value)))
        if widget.orientation is not None and "orientation" not in widget.extra:
            ori_val = ORIENTATION_MAP.get(widget.orientation.strip().lower())
            if ori_val is not None:
                props.append(WidgetProperty("orientation", 2, 0, ori_val))
        if widget.inverted is not None and "invertedAppearance" not in widget.extra:
            props.append(WidgetProperty("invertedAppearance", 1, 0, bool(widget.inverted)))
        if widget.format is not None and "format" not in widget.extra:
            props.append(WidgetProperty("format", 10, 0, widget.format))
        if widget.show_decimal is not None and "showDecimalPoint" not in widget.extra:
            props.append(WidgetProperty("showDecimalPoint", 1, 0, bool(widget.show_decimal)))

    if meta.get("supports_shape_colors"):
        palette = get_theme(theme_name)
        vdef = _variant_defaults(widget, palette)
        bg_hex = widget.bg_color or vdef.get("bg_color") or palette["bg_card"]
        fg_hex = widget.border_color or vdef.get("border_color") or palette["border"]
        pen_w = widget.border_width if widget.border_width is not None else vdef.get("border_width", 1)
        radius = widget.border_radius if widget.border_radius is not None else vdef.get("border_radius", 0)
        if bg_hex == "transparent":
            props.append(WidgetProperty("fillStyle", 2, 0, 0))
        elif isinstance(bg_hex, str) and bg_hex.startswith("#"):
            props.append(WidgetProperty("backgroundColor", 67, 0, QColorValue.from_hex(bg_hex)))
        if isinstance(fg_hex, str) and fg_hex.startswith("#"):
            props.append(WidgetProperty("foregroundColor", 67, 0, QColorValue.from_hex(fg_hex)))
        _append_pen_props(props, pen_w=pen_w, border_style=widget.border_style)
        if class_name == "RectItem" and radius and radius > 0:
            max_r = max(1, int(min(width, height) // 2))
            r_px = max(1, min(int(round(radius)), max_r))
            props.append(WidgetProperty("drawShape", 2, 0, 1))
            props.append(WidgetProperty("xRadius", 2, 0, r_px))
            props.append(WidgetProperty("yRadius", 2, 0, r_px))
            props.append(WidgetProperty("percent", 1, 0, False))

    if meta.get("supports_line_color"):
        palette = get_theme(theme_name)
        fg_hex = widget.border_color or widget.color or palette["border"]
        pen_w = widget.border_width if widget.border_width is not None else 1
        if isinstance(fg_hex, str) and fg_hex.startswith("#"):
            props.append(WidgetProperty("foregroundColor", 67, 0, QColorValue.from_hex(fg_hex)))
        _append_pen_props(props, pen_w=pen_w, border_style=widget.border_style)

    if meta.get("supports_fill_color"):
        palette = get_theme(theme_name)
        vdef = _variant_defaults(widget, palette)
        bg_hex = widget.bg_color if widget.bg_color is not None else vdef.get("bg_color")
        if isinstance(bg_hex, str) and bg_hex.startswith("#"):
            props.append(WidgetProperty("fillStyle", 2, 0, 1))
            props.append(WidgetProperty("backgroundColor", 67, 0, QColorValue.from_hex(bg_hex)))

    if meta.get("supports_font") or meta.get("supports_fill_color"):
        palette = get_theme(theme_name)
        vdef = _variant_defaults(widget, palette)
        fsize = widget.font_size if widget.font_size is not None else vdef.get("font_size")
        fbold = widget.bold if widget.bold is not None else bool(vdef.get("bold", False))
        if fsize is not None or fbold:
            qfont = QFontValue.make(pixel_size=int(fsize or 14), bold=bool(fbold))
            props.append(WidgetProperty("font", 64, 0, qfont))
            props.append(WidgetProperty("i18nFonts", 12, 0, encode_i18n_fonts(qfont)))

    if meta.get("supports_stylesheet"):
        qss = build_widget_qss(widget, meta.get("qss_selector"), theme_name)
        if qss:
            props.append(WidgetProperty("styleSheet", 10, 0, qss))

    if widget.type == "number_field" and _number_field_is_hex(widget):
        if "showMode" not in widget.extra:
            props.append(WidgetProperty("showMode", 2, 0, 0))
        eff_ml = int(widget.max_length) if widget.max_length is not None else 4
        eff_dec = int(widget.decimals) if widget.decimals is not None else 0
        props.append(WidgetProperty("maxLength", 2, 0, eff_ml))
        props.append(WidgetProperty("decimals", 2, 0, eff_dec))
    else:
        if widget.type in ("number_field", "string_field") and widget.max_length is not None:
            props.append(WidgetProperty("maxLength", 2, 0, int(widget.max_length)))
        if widget.type == "number_field" and widget.decimals is not None:
            props.append(WidgetProperty("decimals", 2, 0, int(widget.decimals)))

    if widget.align is not None and widget.align.lower() in ALIGN_MAP:
        props.append(WidgetProperty("alignment", 2, 0, ALIGN_MAP[widget.align.lower()]))
    elif widget.type == "number_field":
        props.append(WidgetProperty("alignment", 2, 0, ALIGN_MAP["center"]))

    # Optional user-supplied raw extra properties. When the recovered class schema
    # knows the property, translate enum names to the integer ITP expects and emit
    # QColor values as such; otherwise keep the plain Python-type inference.
    # JSON-dict payloads exported from native rows are re-encoded to their
    # QDataStream value types. Generated keys win: an extra with the same key is
    # skipped so the stream never carries duplicate names.
    declared_props: dict[str, Any] = meta.get("properties") or {}
    enum_tables: dict[str, dict[str, int]] = meta.get("enums") or {}
    # The white-box DSL keys are consumed above and are not native Qt
    # properties; never append them to the raw-extra stream.
    extra_input = {
        key: value for key, value in widget.extra.items() if key not in _DSL_META_EXTRA_KEYS
    }
    props.extend(
        _encode_extra_props(
            extra_input, declared_props, enum_tables, {prop.key for prop in props}
        )
    )

    props.append(WidgetProperty("section", 10, 0, anim_section))

    # Dynamic visibility (WidgetItemAnimation / ShapeItemAnimation).
    vis_props = _compile_visibility_props(widget)
    if vis_props:
        props.extend(vis_props)

    # RectItem native state colours live in the ShapeItemAnimation section:
    # `appData` is an un-counted concatenation of 31-byte range rows, with
    # `appTagType=0` selecting the vendor's Integer Range mode.
    state_colors = widget.extra.get("state_colors")
    if class_name == "RectItem" and isinstance(state_colors, list) and state_colors:
        raw_tag = widget.extra.get("state_tag", widget.tag_id)
        try:
            tag_id = int(raw_tag)
        except (TypeError, ValueError):
            tag_id = int(widget.tag_id) if widget.tag_id is not None else -1
        app_data = encode_rect_state_colors(state_colors)
        props.extend(
            [
                WidgetProperty("appEnabled", 1, 0, True),
                WidgetProperty("appTagId", 2, 0, tag_id),
                WidgetProperty("appTagType", 2, 0, 0),
                WidgetProperty("appData", 12, 0, app_data),
            ]
        )
    return (
        WidgetBlock(props=props),
        widget_events,
        widget_screen_refs,
        next_event_id,
        event_warnings,
    )


def _expand_padded_widget(
    widget: WidgetSpec,
    *,
    index: int,
    theme_name: str,
    catalog: dict[str, Any],
) -> list[WidgetSpec]:
    """Lower padded or boxed `text`/IO/`datetime` into outer `RectItem` frame + inset transparent widget."""
    if widget.type not in PADDED_FRAME_WIDGET_TYPES or widget.qss is not None:
        return [widget]
    pad_l = widget.padding_left if widget.padding_left is not None else (widget.padding_x or 0)
    pad_r = widget.padding_right if widget.padding_right is not None else (widget.padding_x or 0)

    meta = catalog[widget.type]
    def_w, def_h = meta.get("default_size", [100, 40])
    width = float(widget.width if widget.width is not None else def_w)
    height = float(widget.height if widget.height is not None else def_h)

    palette = get_theme(theme_name)
    vdef = _variant_defaults(widget, palette)
    bg_hex = widget.bg_color if widget.bg_color is not None else vdef.get("bg_color")
    bd_hex = widget.border_color if widget.border_color is not None else vdef.get("border_color")
    bd_w_raw = widget.border_width if widget.border_width is not None else vdef.get("border_width")
    bd_w = max(0, int(round(bd_w_raw))) if bd_w_raw is not None else 0
    radius_raw = (
        widget.border_radius if widget.border_radius is not None else vdef.get("border_radius")
    )
    radius = max(0, int(round(radius_raw))) if radius_raw is not None else 0
    has_bg = isinstance(bg_hex, str) and bg_hex.startswith("#")
    has_border = bd_w > 0 and isinstance(bd_hex, str) and bd_hex.startswith("#")
    has_outer_frame = has_bg or has_border

    needs_padding = pad_l > 0 or pad_r > 0
    needs_text_box_lowering = (
        widget.type == "text" and has_outer_frame and (has_border or radius > 0)
    )
    if not needs_padding and not needs_text_box_lowering:
        return [widget]

    min_inset = bd_w if has_outer_frame else 0
    inset_l = max(min_inset, pad_l - NATIVE_TEXT_INSET_X) if pad_l > 0 else min_inset
    inset_r = max(min_inset, pad_r - NATIVE_TEXT_INSET_X) if pad_r > 0 else min_inset
    inset_y = bd_w if has_outer_frame else 0
    inner_w = max(1.0, width - float(inset_l + inset_r))
    inner_h = max(1.0, height - float(2 * inset_y))
    inner_x = float(widget.x) + float(inset_l)
    inner_y = float(widget.y) + float(inset_y)
    base_name = widget.name or f"{meta['class_name']}_{index}"

    inner_spec = replace(
        widget,
        x=inner_x,
        y=inner_y,
        width=inner_w,
        height=inner_h,
        name=base_name,
        bg_color="transparent",
        border_color=None,
        border_width=0,
        border_style=None,
        border_radius=0,
        padding_x=None,
        padding_left=None,
        padding_right=None,
    )
    if not has_outer_frame:
        return [inner_spec]

    frame_spec = WidgetSpec(
        type="card",
        x=float(widget.x),
        y=float(widget.y),
        width=width,
        height=height,
        name=f"{base_name}_Frame",
        bg_color=bg_hex if has_bg else "transparent",
        border_color=bd_hex if has_border else (bg_hex if has_bg else "#CBD5E1"),
        border_width=bd_w if has_border else 0,
        border_style=widget.border_style if has_border else None,
        border_radius=radius,
    )
    return [frame_spec, inner_spec]
