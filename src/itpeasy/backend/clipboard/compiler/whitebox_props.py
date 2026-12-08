"""Compile dynamic visibility and white-box chart DSL into native Qt properties.

The vendor ``PieChart`` / ``XYCurve`` / ``DynCurve`` / ``TagMonitorView`` /
``AlarmView`` controls consume opaque binary blobs.  This module translates the
high-level DSL shorthands (``pie_channels``, ``xy_channels`` …) into those
blobs and folds ``visibility`` into ``WidgetItemAnimation`` properties.
"""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.models import WidgetSpec
from itpeasy.qt.datastream import (
    QFontValue,
    WidgetProperty,
    encode_i18n_fonts,
)

from ..whitebox_charts import (
    build_xy_channel_data,
    encode_dyn_curve_data,
    encode_int_list,
    encode_pie_data,
    encode_tag_monitor_data,
)

#: High-level DSL keys consumed by the white-box encoders / style helpers above.
#: They are not native Qt properties and must never be emitted as raw extras.
_DSL_META_EXTRA_KEYS: frozenset[str] = frozenset(
    {
        "states",
        "state_colors",
        "state_tag",
        "pie_channels",
        "xy_channels",
        "dyn_curve",
        "dyn_segments",
        "monitor_items",
        "column_widths",
        "number_format",
        "numberFormat",
    }
)

_SLIDER_TICK_POSITIONS: dict[str, int] = {
    "none": 0,
    "above": 1,
    "below": 2,
    "both": 3,
}

_TREND_X_MODES: dict[str, int] = {
    "time": 0,
    "points": 1,
    "constant": 2,
}

_ALARM_BAR_DIRECTIONS: dict[str, int] = {
    "right_to_left": 1,
    "righttoleft": 1,
    "left": 1,
    "rtl": 1,
    "left_to_right": 2,
    "lefttoright": 2,
    "right": 2,
    "ltr": 2,
}

_ALARM_BAR_DISPLAY_TYPES: dict[str, int] = {
    "only_message": 0,
    "onlymessage": 0,
    "message": 0,
    "only_date": 1,
    "onlydate": 1,
    "only_time": 2,
    "onlytime": 2,
    "message_and_date": 3,
    "messageanddate": 3,
    "message_and_time": 4,
    "messageandtime": 4,
    "date_and_time": 5,
    "dateandtime": 5,
    "show_all": 6,
    "showall": 6,
    "all": 6,
}

_TREND_BOOL_ALIASES: tuple[tuple[str, str], ...] = (
    ("show_ruler", "showRuler"),
    ("show_table", "showTable"),
    ("show_table_grid", "showTableGrid"),
    ("show_x_axis", "showXAxis"),
    ("show_left_y_axis", "showLeftYAxis"),
    ("show_right_y_axis", "showRightYAxis"),
    ("show_mark_labels", "showMarkLabels"),
    ("show_x_mark_lines", "showXMarkLines"),
    ("show_left_y_mark_lines", "showLeftYMarkLines"),
    ("show_right_y_mark_lines", "showRightYMarkLines"),
    ("from_left", "fromLeft"),
    ("show_curve_data", "showCurveData"),
)

_TREND_FLOAT_ALIASES: tuple[tuple[str, str], ...] = (
    ("x_min", "xMin"),
    ("x_max", "xMax"),
    ("left_y_min", "leftYMin"),
    ("left_y_max", "leftYMax"),
    ("right_y_min", "rightYMin"),
    ("right_y_max", "rightYMax"),
)

_TREND_INT_ALIASES: tuple[tuple[str, str], ...] = (
    ("point_amount", "pointAmount"),
    ("time_interval", "timeInterval"),
    ("table_row_count", "tableRowCount"),
)

_TREND_COLOR_ALIASES: tuple[tuple[str, str], ...] = (
    ("axis_color", "Y1AxisColor"),
    ("y1_axis_color", "Y1AxisColor"),
    ("y2_axis_color", "Y2AxisColor"),
    ("y3_axis_color", "Y3AxisColor"),
    ("y4_axis_color", "Y4AxisColor"),
    ("ruler_color", "rulerColor"),
    ("scale_color", "scaleColor"),
)


def _coerce_slider_orientation(value: Any) -> int | None:
    """Map ``horizontal``/``vertical`` (or the native 1/2 ids) to Qt's enum."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in (1, 2) else None
    if isinstance(value, str):
        return {"horizontal": 1, "vertical": 2}.get(value.strip().lower())
    return None


def _coerce_slider_tick_position(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 3 else None
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _SLIDER_TICK_POSITIONS:
            return _SLIDER_TICK_POSITIONS[key]
        return {"no_ticks": 0, "ticks_above": 1, "ticks_below": 2, "ticks_both": 3}.get(key)
    return None


def _apply_trend_view_style(widget: WidgetSpec, overrides: dict[str, Any]) -> None:
    """Translate TrendView styling & axis shorthands into native Qt properties.

    Nothing is injected unless the caller supplied one of these fields, so the
    default byte output stays identical to the captured template.
    """
    dark_mode = overrides.pop("dark_mode", None)
    transparent = overrides.pop("transparent_bg", None)
    if transparent is None:
        transparent = overrides.pop("transparent", None)

    mapped: dict[str, Any] = {}
    if dark_mode:
        mapped["trendTransparent"] = True
        mapped["backgroundView"] = "#192328"
        mapped["scaleColor"] = "#ABBABF"
        mapped["rulerColor"] = "#344248"
    if transparent is not None:
        mapped["trendTransparent"] = bool(transparent)
    if isinstance(widget.bg_color, str) and widget.bg_color.startswith("#"):
        mapped["backgroundView"] = widget.bg_color
    elif widget.bg_color == "transparent":
        mapped["trendTransparent"] = True

    for alias, qt_key in _TREND_COLOR_ALIASES:
        val = overrides.pop(alias, None)
        if isinstance(val, str) and val.startswith("#"):
            mapped[qt_key] = val

    raw_xmode = overrides.pop("x_mode", None)
    if raw_xmode is None and "xMode" in overrides and isinstance(overrides["xMode"], str):
        raw_xmode = overrides.pop("xMode")
    if raw_xmode is not None:
        if isinstance(raw_xmode, str):
            code = _TREND_X_MODES.get(raw_xmode.strip().lower())
            if code is not None:
                mapped["xMode"] = code
        elif isinstance(raw_xmode, int) and not isinstance(raw_xmode, bool) and raw_xmode in (0, 1, 2):
            mapped["xMode"] = raw_xmode

    for alias, qt_key in _TREND_BOOL_ALIASES:
        if alias in overrides:
            val = overrides.pop(alias)
            if isinstance(val, bool):
                mapped[qt_key] = val

    for alias, qt_key in _TREND_FLOAT_ALIASES:
        if alias in overrides:
            val = overrides.pop(alias)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                mapped[qt_key] = float(val)

    for alias, qt_key in _TREND_INT_ALIASES:
        if alias in overrides:
            val = overrides.pop(alias)
            if isinstance(val, int) and not isinstance(val, bool):
                mapped[qt_key] = int(val)

    if widget.decimals is not None and "decimals" not in overrides:
        mapped["decimals"] = int(widget.decimals)

    for key, value in mapped.items():
        overrides.setdefault(key, value)


def _apply_slider_style(widget: WidgetSpec, overrides: dict[str, Any]) -> None:
    """Translate Slider orientation/track colours into native Qt properties."""
    alias_orientation = overrides.pop("orientation", None)
    alias_tick = overrides.pop("tick_position", None)
    alias_show_value = overrides.pop("current_value_show", None)
    alias_bar_back = overrides.pop("bar_back_color", None)
    alias_bar = overrides.pop("bar_color", None)
    alias_slider = overrides.pop("slider_color", None)
    alias_slider_pen = overrides.pop("slider_pen_color", None)

    mapped: dict[str, Any] = {}
    orientation = _coerce_slider_orientation(alias_orientation)
    if orientation is None:
        orientation = _coerce_slider_orientation(widget.orientation)
    if orientation is not None:
        mapped["orientation"] = orientation
    tick = _coerce_slider_tick_position(alias_tick)
    if tick is not None:
        mapped["tickPosition"] = tick
    if isinstance(alias_show_value, bool):
        mapped["currentValueShow"] = alias_show_value
    if isinstance(widget.bg_color, str) and widget.bg_color.startswith("#"):
        mapped["barBackColor"] = widget.bg_color
    if isinstance(widget.fill_color, str) and widget.fill_color.startswith("#"):
        mapped["barColor"] = widget.fill_color
    if isinstance(widget.color, str) and widget.color.startswith("#"):
        mapped["sliderColor"] = widget.color
    if isinstance(widget.border_color, str) and widget.border_color.startswith("#"):
        mapped["sliderPenColor"] = widget.border_color
    for alias, prop in (
        (alias_bar_back, "barBackColor"),
        (alias_bar, "barColor"),
        (alias_slider, "sliderColor"),
        (alias_slider_pen, "sliderPenColor"),
    ):
        if isinstance(alias, str) and alias.startswith("#"):
            mapped[prop] = alias
    for key, value in mapped.items():
        overrides.setdefault(key, value)


def _apply_timer_style(widget: WidgetSpec, overrides: dict[str, Any]) -> None:
    """Translate TimerItem DSL shorthands (``interval_ms``/``single_shot``) into native Qt properties."""
    del widget
    raw_interval = overrides.pop("interval_ms", None)
    if raw_interval is None and "intervalMs" in overrides:
        raw_interval = overrides.pop("intervalMs")
    if isinstance(raw_interval, int) and not isinstance(raw_interval, bool) and raw_interval > 0:
        overrides.setdefault("interval", int(raw_interval))

    if "single_shot" in overrides:
        raw_ss = overrides.pop("single_shot")
        if isinstance(raw_ss, bool):
            overrides.setdefault("singleShot", raw_ss)


def _apply_alarm_bar_style(
    widget: WidgetSpec, overrides: dict[str, Any]
) -> dict[str, WidgetProperty]:
    """Translate AlarmBar theme/behavior fields into native Qt properties."""
    extra_props: dict[str, WidgetProperty] = {}
    has_custom_color = False
    if isinstance(widget.bg_color, str) and widget.bg_color.startswith("#"):
        overrides.setdefault("backgroundColor", widget.bg_color)
        has_custom_color = True
    if isinstance(widget.color, str) and widget.color.startswith("#"):
        overrides.setdefault("foregroundColor", widget.color)
        has_custom_color = True
    if has_custom_color:
        overrides.setdefault("isSystemStyle", False)

    if widget.font_size is not None or widget.bold is not None:
        qfont = QFontValue.make(
            pixel_size=int(widget.font_size or 14),
            bold=bool(widget.bold or False),
        )
        if "font" not in overrides:
            extra_props["font"] = WidgetProperty("font", 64, 0, qfont)
        if "i18nFonts" not in overrides:
            extra_props["i18nFonts"] = WidgetProperty("i18nFonts", 12, 0, encode_i18n_fonts(qfont))

    if "move_speed" in overrides:
        val = overrides.pop("move_speed")
        if isinstance(val, int) and not isinstance(val, bool):
            overrides.setdefault("moveSpeed", int(val))

    raw_dir = overrides.pop("move_direction", None)
    if raw_dir is None and "moveDirection" in overrides and isinstance(overrides["moveDirection"], str):
        raw_dir = overrides.pop("moveDirection")
    if raw_dir is not None:
        if isinstance(raw_dir, str):
            code = _ALARM_BAR_DIRECTIONS.get(raw_dir.strip().lower())
            if code is not None:
                overrides.setdefault("moveDirection", code)
        elif isinstance(raw_dir, int) and not isinstance(raw_dir, bool) and raw_dir in (1, 2):
            overrides.setdefault("moveDirection", raw_dir)

    raw_mode = overrides.pop("text_mode", None)
    if raw_mode is None and "textMode" in overrides and isinstance(overrides["textMode"], str):
        raw_mode = overrides.pop("textMode")
    if raw_mode is not None:
        if isinstance(raw_mode, str):
            code = _ALARM_BAR_DISPLAY_TYPES.get(raw_mode.strip().lower())
            if code is not None:
                overrides.setdefault("textMode", code)
        elif isinstance(raw_mode, int) and not isinstance(raw_mode, bool) and 0 <= raw_mode <= 6:
            overrides.setdefault("textMode", raw_mode)

    for alias, qt_key in (
        ("auto_hide", "autoHide"),
        ("time_sequence", "timeSequence"),
        ("is_topping", "isTopping"),
        ("is_msec_time", "isMsecTime"),
        ("is_system_style", "isSystemStyle"),
    ):
        if alias in overrides:
            val = overrides.pop(alias)
            if isinstance(val, bool):
                overrides.setdefault(qt_key, val)

    return extra_props


def _number_field_is_hex(widget: WidgetSpec) -> bool:
    raw = widget.extra.get("number_format", widget.extra.get("numberFormat"))
    return isinstance(raw, str) and raw.strip().lower() == "hex"


def _resolve_number_field_text(widget: WidgetSpec, default_text: str) -> str:
    """Resolve ``NumberIOField.text`` mask cleanly for integer/decimal/hex modes.

    Avoids leaving the vendor template's ``'00000.00'`` decimal suffix visible
    when ``decimals == 0`` or ``number_format == 'hex'``.
    """
    is_hex = _number_field_is_hex(widget)
    if is_hex and widget.text is None:
        ml = max(1, int(widget.max_length)) if widget.max_length is not None else 4
        return "0" * ml

    if widget.text is None:
        if widget.decimals is None:
            return default_text
        dec = max(0, int(widget.decimals))
        if dec == 0:
            ml = max(1, int(widget.max_length)) if widget.max_length is not None else 5
            return "0" * ml
        int_digits = max(1, int(widget.max_length) - dec) if widget.max_length is not None else 5
        return ("0" * int_digits) + "." + ("0" * dec)

    text_val = widget.text
    if (
        not is_hex
        and widget.decimals is not None
        and int(widget.decimals) == 0
        and "." in text_val
        and set(text_val).issubset({"0", ".", "+", "-", " "})
    ):
        int_part = text_val.split(".", 1)[0].strip()
        ml = max(1, int(widget.max_length)) if widget.max_length is not None else max(1, len(int_part))
        return "0" * ml
    return text_val

_PIE_DEFAULT_COLORS: tuple[str, ...] = (
    "#3B82F6",
    "#22C55E",
    "#F59E0B",
    "#EF4444",
    "#8B5CF6",
    "#14B8A6",
    "#EC4899",
    "#64748B",
)


def _compile_visibility_props(widget: WidgetSpec) -> list[WidgetProperty]:
    """Build native ``WidgetItemAnimation`` / ``ShapeItemAnimation`` visibility props."""
    vis = widget.visibility
    if not isinstance(vis, dict) or not vis:
        return []
    raw_tid = vis.get("tag_id")
    try:
        tag_id = int(raw_tid) if raw_tid is not None and not isinstance(raw_tid, bool) else -1
    except (TypeError, ValueError):
        tag_id = -1
    v_min = int(vis.get("min", 1))
    v_max = int(vis.get("max", 1))
    inverted = bool(vis.get("inverted", False))
    return [
        WidgetProperty("viEnabled", 1, 0, True),
        WidgetProperty("viStatus", 1, 0, not inverted),
        WidgetProperty("viBottom", 2, 0, v_min),
        WidgetProperty("viTop", 2, 0, v_max),
        WidgetProperty("viTagId", 2, 0, tag_id),
    ]


def _normalize_xy_channel_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """Translate snake_case DSL keys into the vendor camelCase fields."""
    alias_map = {
        "channel_index": "channelIndex",
        "x_tag_id": "xSourceTagId",
        "y_tag_id": "ySourceTagId",
        "control_tag_id": "controlTagId",
        "line_width": "lineWidth",
        "line_style": "lineStyle",
        "point_count_tag_id": "pointCountTagId",
        "sample_points": "samplePoints",
        "x_min_tag_id": "xMinTagId",
        "x_max_tag_id": "xMaxTagId",
        "y_min_tag_id": "yMinTagId",
        "y_max_tag_id": "yMaxTagId",
        "x_min": "xMin",
        "x_max": "xMax",
        "y_min": "yMin",
        "y_max": "yMax",
        "v1_ext": "v1Ext",
    }
    ignored_name_keys = {
        "x_tag",
        "y_tag",
        "control_tag",
        "point_count_tag",
        "x_min_tag",
        "x_max_tag",
        "y_min_tag",
        "y_max_tag",
    }
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k in ignored_name_keys:
            continue
        out[alias_map.get(k, k)] = v
    return out


def _compile_chart_whitebox_props(
    class_name: str,
    overrides: dict[str, Any],
) -> dict[str, WidgetProperty]:
    """Compile high-level chart/curve/monitor DSL shorthands into native Qt properties."""
    compiled: dict[str, WidgetProperty] = {}

    if class_name == "PieChart" and "pie_channels" in overrides:
        raw_channels = overrides.pop("pie_channels")
        if isinstance(raw_channels, list):
            normalized_pie: list[dict[str, Any]] = []
            for idx, item in enumerate(raw_channels):
                if not isinstance(item, dict):
                    continue
                tag_id = item.get("tagId", item.get("tag_id", -1))
                normalized_pie.append(
                    {
                        "name": str(item.get("name", f"Slice_{idx + 1}")),
                        "tagId": int(tag_id) if not isinstance(tag_id, bool) else -1,
                        "color": item.get(
                            "color", _PIE_DEFAULT_COLORS[idx % len(_PIE_DEFAULT_COLORS)]
                        ),
                    }
                )
            # ``channelCount`` MUST precede ``pieData`` in the Qt stream:
            # ``PieChart::setChannelCount`` resets the channel table to empty
            # default slots, so ``pieData`` must populate it afterwards.
            if "channelCount" not in overrides:
                compiled["channelCount"] = WidgetProperty(
                    "channelCount", 2, 0, len(normalized_pie)
                )
            compiled["pieData"] = WidgetProperty("pieData", 12, 0, encode_pie_data(normalized_pie))

    if class_name == "XYCurve" and "xy_channels" in overrides:
        raw_xy = overrides.pop("xy_channels")
        if isinstance(raw_xy, list):
            normalized_xy = [
                _normalize_xy_channel_entry(ch)
                for ch in raw_xy
                if isinstance(ch, dict)
            ]
            blob = build_xy_channel_data(normalized_xy, schema_level=1)
            if "channelNumber" not in overrides:
                compiled["channelNumber"] = WidgetProperty(
                    "channelNumber", 2, 0, len(normalized_xy)
                )
            compiled["xyChannelData"] = WidgetProperty("xyChannelData", 12, 0, blob)

    if class_name == "DynCurve" and ("dyn_curve" in overrides or "dyn_segments" in overrides):
        raw_dyn = overrides.pop("dyn_curve", None)
        raw_segs = overrides.pop("dyn_segments", None)
        if isinstance(raw_dyn, dict):
            doc = dict(raw_dyn)
            doc.setdefault("versionVariant", {"type": 5, "value": 1, "flag": 0})
            compiled["dynCurveData"] = WidgetProperty(
                "dynCurveData", 12, 0, encode_dyn_curve_data(doc)
            )
        elif isinstance(raw_segs, list):
            segments = [
                {"fields": list(seg["fields"])} if isinstance(seg, dict) else {"fields": list(seg)}
                for seg in raw_segs
            ]
            doc = {
                "versionVariant": {"type": 5, "value": 1, "flag": 0},
                "segments": segments,
                "trailingParam": 0,
            }
            compiled["dynCurveData"] = WidgetProperty(
                "dynCurveData", 12, 0, encode_dyn_curve_data(doc)
            )

    if class_name == "TagMonitorView" and "monitor_items" in overrides:
        raw_items = overrides.pop("monitor_items")
        if isinstance(raw_items, list):
            items: list[dict[str, Any]] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                if "states" in item and isinstance(item["states"], list):
                    states = item["states"]
                else:
                    states = [
                        {"flag": 0, "label": str(item.get("off_label", "OFF"))},
                        {"flag": 1, "label": str(item.get("on_label", "ON"))},
                    ]
                items.append(
                    {
                        "tag": str(item.get("tag", "")),
                        "description": str(item.get("description", "")),
                        "states": states,
                    }
                )
            doc = {
                "versionVariant": {"type": 5, "value": 1, "flag": 0},
                "items": items,
            }
            compiled["tagMonitorData"] = WidgetProperty(
                "tagMonitorData", 12, 0, encode_tag_monitor_data(doc)
            )

    if class_name in ("AlarmView", "OperationRecordView") and "column_widths" in overrides:
        raw_widths = overrides.pop("column_widths")
        if isinstance(raw_widths, list) and raw_widths:
            compiled["columnWidths"] = WidgetProperty(
                "columnWidths", 12, 0, encode_int_list([int(w) for w in raw_widths])
            )

    # Drop any unused meta keys so they never leak as raw extras.
    for meta_key in _DSL_META_EXTRA_KEYS:
        overrides.pop(meta_key, None)

    return compiled