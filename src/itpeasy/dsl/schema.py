"""Single-source Canonical HMI DSL v1.0 JSON Schemas, field hints, and per-widget contracts.

All external AI surfaces (MCP ``inputSchema``, ``itp_widget_schema``, MCP resource
``itpeasy://docs/dsl-schema``, and ``WidgetSpec.from_dict`` unknown-field diagnostics)
derive their widget field contracts from this module so an AI client with zero access
to ``itpeasy`` source code knows the exact schema for all 15 core DSL widgets and all
44 verified native template widgets.
"""

from __future__ import annotations

from typing import Any

from .actions import CODEC_ACTION_TYPES

#: Exact valid top-level keys accepted by :class:`itpeasy.dsl.models.WidgetSpec`.
WIDGET_SPEC_FIELDS: frozenset[str] = frozenset(
    {
        "type",
        "x",
        "y",
        "width",
        "height",
        "x2",
        "y2",
        "name",
        "text",
        "variant",
        "align",
        "font_size",
        "bold",
        "color",
        "bg_color",
        "border_color",
        "border_width",
        "border_style",
        "border_radius",
        "padding_x",
        "padding_left",
        "padding_right",
        "qss",
        "max_length",
        "decimals",
        "show_date",
        "show_time",
        "show_weekday",
        "date_format",
        "time_format",
        "fill_color",
        "value",
        "min_value",
        "max_value",
        "text_visible",
        "orientation",
        "inverted",
        "format",
        "show_decimal",
        "tag",
        "tag_id",
        "visibility",
        "extra",
        "events",
        "navigate_to",
        "target_screen_id",
        "target_screen_name",
        "nav_mode",
        "open_popup",
        "popup_x",
        "popup_y",
        "close_popup",
        "close_all_popups",
        "navigate_back",
    }
)

#: Common field names hallucinated by external AI clients -> exact Canonical DSL hint.
COMMON_FIELD_MISTAKES: dict[str, str] = {
    "kind": "use 'type' (e.g. \"type\": \"text\")",
    "widget_type": "use 'type'",
    "class_name": "use 'type' (DSL widget kind, e.g. \"text\" / \"button\" / \"gauge\")",
    "left": "use top-level 'x'",
    "top": "use top-level 'y'",
    "w": "use top-level 'width'",
    "h": "use top-level 'height'",
    "pos": "use top-level numeric 'x' and 'y' (do NOT nest inside 'pos')",
    "position": "use top-level numeric 'x' and 'y' (do NOT nest inside 'position')",
    "size": "use top-level numeric 'width' and 'height' (do NOT nest inside 'size')",
    "rect": "use top-level numeric 'x', 'y', 'width', 'height' (do NOT nest inside 'rect')",
    "bounds": "use top-level numeric 'x', 'y', 'width', 'height' (do NOT nest inside 'bounds')",
    "geometry": "use top-level numeric 'x', 'y', 'width', 'height' (do NOT put geometry in top-level or extra)",
    "label": "use 'text'",
    "content": "use 'text'",
    "caption": "use 'text'",
    "title": "use 'text' (on WidgetSpec; 'title' is a ScreenSpec popup field)",
    "background": "use 'bg_color' (hex '#RRGGBB' or 'transparent')",
    "background_color": "use 'bg_color' (hex '#RRGGBB' or 'transparent')",
    "fill": "use 'bg_color' (or 'fill_color' for progress_bar)",
    "text_color": "use 'color' (hex '#RRGGBB')",
    "fg_color": "use 'color' (hex '#RRGGBB')",
    "font_color": "use 'color' (hex '#RRGGBB')",
    "radius": "use 'border_radius' (integer px)",
    "corner_radius": "use 'border_radius' (integer px)",
    "stroke_color": "use 'border_color' (hex '#RRGGBB')",
    "stroke_width": "use 'border_width' (integer px)",
    "stroke_style": "use 'border_style' ('solid'|'dashed'|'dotted'|'dash_dot'|'dash_dot_dot'|'none')",
    "font_weight": "use 'bold' (boolean true/false)",
    "text_align": "use 'align' ('left'|'center'|'right')",
    "alignment": "use 'align' ('left'|'center'|'right')",
    "padding": "use 'padding_x', 'padding_left', or 'padding_right' (integer px)",
    "style": "use top-level style fields ('color', 'bg_color', 'font_size', 'border_*') or raw 'qss'",
    "stylesheet": "use 'qss' (Qt 4.8.6 QSS string)",
    "styleSheet": "use 'qss' (Qt 4.8.6 QSS string)",
    "id": "use 'name' (unique widget identifier string)",
    "object_name": "use 'name'",
    "objectName": "use 'name'",
    "min": "use 'min_value'",
    "max": "use 'max_value'",
    "properties": "use top-level DSL fields for geometry/text/style, and 'extra' for verified native Qt properties",
    "props": "use top-level DSL fields for geometry/text/style, and 'extra' for verified native Qt properties",
}

#: Universal placement rule highlighted to every external AI client.
DSL_GEOMETRY_RULE = (
    "Every widget MUST place its widget kind and coordinates at the TOP LEVEL of the widget object: "
    "`type`, `x`, `y`, `width`, `height` (or `x`, `y`, `x2`, `y2` for `line`). "
    "NEVER nest coordinates inside `pos`, `rect`, `bounds`, `geometry`, or `extra`. "
    "NEVER use `kind`, `w`, `h`, `left`, `top`, `label`, `background_color`, `text_color`, or `radius`. "
    "`widgets[]` array order IS the Z-order (bottom-to-top): always put `card`/`rect` backgrounds BEFORE child controls."
)

#: Verified DSL contracts for all 15 hand-authored core DSL widgets.
DSL_WIDGET_SPECS: dict[str, dict[str, Any]] = {
    "text": {
        "class_name": "TextField",
        "category": "display",
        "default_size": [120, 36],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius",
            "padding_x", "padding_left", "padding_right", "qss", "extra", "events",
        ],
        "variants": ["default", "header_bar", "title", "subtitle", "kpi", "muted", "badge_success", "badge_danger"],
        "notes": (
            "Text label / badge / KPI readout. Set `bg_color: 'transparent'` for clean labels over cards. "
            "Rounded/bordered `text` (or `badge_success`/`badge_danger`) automatically compiles to a backing "
            "`RectItem` + transparent `TextField` for crisp Qt4 rounded borders. Use `padding_x`/`padding_left`/"
            "`padding_right` only when explicit horizontal inset is needed."
        ),
        "example": {
            "type": "text",
            "name": "lbl_title",
            "x": 32,
            "y": 84,
            "width": 220,
            "height": 32,
            "text": "当前线速度",
            "font_size": 16,
            "bold": True,
            "color": "#16283C",
            "bg_color": "transparent",
            "align": "left",
        },
    },
    "card": {
        "class_name": "RectItem",
        "category": "container",
        "default_size": [280, 160],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "variant",
            "bg_color", "border_color", "border_width", "border_style", "border_radius", "extra",
        ],
        "variants": ["default", "header_bar"],
        "notes": (
            "Background card or top header bar (`RectItem`). Does NOT display `text`—put separate `text`/control "
            "widgets AFTER the `card` in `widgets[]` so they render on top (Z-order). Supports solid/dashed/dotted "
            "`border_style` and pixel `border_radius`."
        ),
        "example": {
            "type": "card",
            "name": "card_status",
            "x": 16,
            "y": 72,
            "width": 480,
            "height": 220,
            "bg_color": "#FFFFFF",
            "border_color": "#D7DEE8",
            "border_width": 1,
            "border_radius": 10,
        },
    },
    "rect": {
        "class_name": "RectItem",
        "category": "shape",
        "default_size": [160, 100],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "variant",
            "bg_color", "border_color", "border_width", "border_style", "border_radius", "extra",
        ],
        "variants": ["default"],
        "notes": "Plain vector rectangle (`RectItem`) for dividers, status pills, or geometric panels. Does not render `text`.",
        "example": {
            "type": "rect",
            "name": "status_dot",
            "x": 660,
            "y": 24,
            "width": 12,
            "height": 12,
            "bg_color": "#4ADE80",
            "border_width": 0,
            "border_radius": 6,
        },
    },
    "ellipse": {
        "class_name": "EllipseItem",
        "category": "shape",
        "default_size": [100, 100],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name",
            "bg_color", "border_color", "border_width", "border_style", "extra",
        ],
        "variants": ["default"],
        "notes": "Circle (`width == height`) or ellipse (`EllipseItem`) for indicator dots or decorative rings.",
        "example": {
            "type": "ellipse",
            "name": "lamp_run",
            "x": 40,
            "y": 40,
            "width": 24,
            "height": 24,
            "bg_color": "#16A34A",
            "border_color": "#0F4C81",
            "border_width": 1,
        },
    },
    "line": {
        "class_name": "Line",
        "category": "shape",
        "default_size": [200, 2],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "x2", "y2", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "x2", "y2", "width", "height", "name",
            "color", "border_color", "border_width", "border_style", "extra",
        ],
        "variants": ["default"],
        "notes": (
            "Straight separator/connector line (`Line`). Prefer explicit endpoints `x`, `y`, `x2`, `y2` "
            "(also accepts thin box `width`/`height`). Stroke color uses `border_color` (or `color`), "
            "thickness uses `border_width`, pattern uses `border_style` (`solid`/`dashed`/`dotted`/`dash_dot`/`dash_dot_dot`)."
        ),
        "example": {
            "type": "line",
            "name": "sep_header",
            "x": 32,
            "y": 124,
            "x2": 480,
            "y2": 124,
            "border_color": "#D7DEE8",
            "border_width": 1,
            "border_style": "solid",
        },
    },
    "button": {
        "class_name": "Button",
        "category": "control",
        "default_size": [120, 44],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius", "qss",
            "navigate_to", "target_screen_id", "target_screen_name", "nav_mode",
            "open_popup", "popup_x", "popup_y", "close_popup", "close_all_popups", "navigate_back",
            "events", "extra",
        ],
        "variants": ["default", "primary", "success", "warning", "danger"],
        "notes": (
            "General push button (`Button`). Recommended touch target >= 88x44 (minimum 44x40). "
            "Supports screen navigation (`navigate_to`, `navigate_back`), popup control (`open_popup`, "
            "`close_popup: 'self'`, `close_all_popups: true`), and custom `events[]` (e.g. `set_bit`, `set_value`, `run_script`)."
        ),
        "example": {
            "type": "button",
            "name": "btn_start",
            "x": 32,
            "y": 680,
            "width": 140,
            "height": 48,
            "text": "启动运行",
            "variant": "primary",
            "font_size": 14,
            "bold": True,
            "border_radius": 8,
        },
    },
    "bit_button": {
        "class_name": "BitButton",
        "category": "control",
        "default_size": [64, 48],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius", "qss",
            "tag_id", "navigate_to", "target_screen_id", "target_screen_name", "nav_mode",
            "events", "extra",
        ],
        "variants": ["default", "primary", "success", "warning", "danger"],
        "notes": (
            "PLC bit switch button (`BitButton`) with built-in OFF/ON dual-state template. "
            "Bind PLC bit via `tag_id`; when `navigate_to` is set, compiles to native built-in screen switch by default."
        ),
        "example": {
            "type": "bit_button",
            "name": "sw_enable",
            "x": 200,
            "y": 680,
            "width": 120,
            "height": 48,
            "text": "使能开关",
            "variant": "success",
            "tag_id": -1,
        },
    },
    "word_button": {
        "class_name": "WordButton",
        "category": "control",
        "default_size": [108, 44],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius", "qss",
            "tag_id", "events", "extra",
        ],
        "variants": ["default", "primary", "success", "warning", "danger"],
        "notes": "Multi-state PLC word button (`WordButton`). Bind PLC word tag via `tag_id`.",
        "example": {
            "type": "word_button",
            "name": "btn_mode",
            "x": 340,
            "y": 680,
            "width": 120,
            "height": 48,
            "text": "模式切换",
            "variant": "default",
            "tag_id": -1,
        },
    },
    "number_field": {
        "class_name": "NumberIOField",
        "category": "io_field",
        "default_size": [140, 36],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius",
            "padding_x", "padding_left", "padding_right", "qss",
            "max_length", "decimals", "tag_id", "events", "extra",
        ],
        "variants": ["default", "kpi"],
        "notes": (
            "Numeric display / setpoint input (`NumberIOField`). Use `decimals` (decimal places), "
            "`max_length` (total characters), `align` (usually `'right'`), and optional `text` preview value "
            "(e.g. `'320.0'`). Omit `padding_*` unless explicit edge inset is required (keeps single-block compilation)."
        ),
        "example": {
            "type": "number_field",
            "name": "num_speed_set",
            "x": 160,
            "y": 150,
            "width": 140,
            "height": 40,
            "text": "320.0",
            "decimals": 1,
            "max_length": 6,
            "align": "right",
            "font_size": 15,
            "color": "#16283C",
            "bg_color": "#FBFDFF",
            "border_color": "#CFE0EC",
            "border_width": 1,
            "border_radius": 6,
        },
    },
    "string_field": {
        "class_name": "StringIOField",
        "category": "io_field",
        "default_size": [180, 36],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "text", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_style", "border_radius",
            "padding_x", "padding_left", "padding_right", "qss",
            "max_length", "tag_id", "events", "extra",
        ],
        "variants": ["default"],
        "notes": "String display / recipe-name input (`StringIOField`). Set `max_length`, `align`, and `tag_id`.",
        "example": {
            "type": "string_field",
            "name": "str_recipe",
            "x": 160,
            "y": 200,
            "width": 200,
            "height": 40,
            "text": "CPP-258",
            "max_length": 24,
            "align": "left",
            "font_size": 14,
            "border_radius": 6,
        },
    },
    "bit_indicator": {
        "class_name": "BitIndicator",
        "category": "indicator",
        "default_size": [48, 48],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": ["type", "x", "y", "width", "height", "name", "tag_id", "extra"],
        "variants": ["default"],
        "notes": "PLC bit status indicator lamp (`BitIndicator`) with built-in OFF/ON states. Does not support QSS.",
        "example": {
            "type": "bit_indicator",
            "name": "ind_plc_ok",
            "x": 740,
            "y": 140,
            "width": 36,
            "height": 36,
            "tag_id": -1,
        },
    },
    "word_indicator": {
        "class_name": "WordIndicator",
        "category": "indicator",
        "default_size": [48, 48],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": ["type", "x", "y", "width", "height", "name", "tag_id", "extra"],
        "variants": ["default"],
        "notes": "Multi-state PLC word indicator (`WordIndicator`). Does not support QSS.",
        "example": {
            "type": "word_indicator",
            "name": "ind_alarm_lvl",
            "x": 800,
            "y": 140,
            "width": 48,
            "height": 48,
            "tag_id": -1,
        },
    },
    "datetime": {
        "class_name": "DateTimeField",
        "category": "display",
        "default_size": [196, 36],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "variant",
            "align", "font_size", "bold", "color", "bg_color",
            "border_color", "border_width", "border_radius",
            "padding_x", "padding_left", "padding_right", "qss",
            "show_date", "show_time", "show_weekday", "date_format", "time_format", "extra",
        ],
        "variants": ["default", "header_bar"],
        "notes": (
            "System date/time readout (`DateTimeField`). Control visibility with `show_date`, `show_time`, "
            "`show_weekday`, and formats via `date_format` (e.g. `'yyyy-MM-dd'`) / `time_format` (e.g. `'hh:mm:ss'`)."
        ),
        "example": {
            "type": "datetime",
            "name": "hdr_clock",
            "x": 808,
            "y": 10,
            "width": 200,
            "height": 36,
            "variant": "header_bar",
            "show_date": True,
            "show_time": True,
            "show_weekday": False,
            "align": "right",
            "font_size": 13,
        },
    },
    "progress_bar": {
        "class_name": "ProgressBarItem",
        "category": "display",
        "default_size": [200, 36],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "variant",
            "align", "font_size", "bold", "color", "bg_color", "fill_color",
            "border_color", "border_width", "border_radius", "qss",
            "value", "min_value", "max_value", "text_visible", "orientation",
            "inverted", "format", "show_decimal", "tag_id", "extra",
        ],
        "variants": ["default", "primary", "success", "warning", "danger"],
        "notes": (
            "Styled progress / load bar (`ProgressBarItem`, QProgressBar QSS). Set `value`, `min_value`, `max_value`, "
            "`fill_color`, `text_visible`, `orientation` (`'horizontal'`/`'vertical'`), `inverted`, `format` (e.g. `'%p%'`), "
            "and `show_decimal`."
        ),
        "example": {
            "type": "progress_bar",
            "name": "pb_tension",
            "x": 32,
            "y": 260,
            "width": 260,
            "height": 28,
            "variant": "primary",
            "min_value": 0,
            "max_value": 100,
            "value": 68,
            "fill_color": "#0F6A80",
            "text_visible": True,
            "orientation": "horizontal",
            "border_radius": 6,
        },
    },
    "bar": {
        "class_name": "Bar",
        "category": "display",
        "default_size": [80, 180],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name",
            "value", "min_value", "max_value", "orientation", "tag_id", "extra",
        ],
        "variants": ["default"],
        "notes": (
            "Industrial tank/level bar graph with scale ticks (`Bar`). Defaults to vertical (`80x180`); "
            "does NOT support QSS (configure scale/colors via `extra` properties from `itp_widget_schema(kind='bar')`)."
        ),
        "example": {
            "type": "bar",
            "name": "bar_tank_level",
            "x": 860,
            "y": 140,
            "width": 80,
            "height": 180,
            "min_value": 0,
            "max_value": 100,
            "value": 55,
            "tag_id": -1,
        },
    },
}


def build_native_template_dsl_spec(
    kind: str,
    *,
    class_name: str,
    default_size: list[float] | tuple[float, float] | None = None,
    context_dependent_crash: bool = False,
    unsafe_reason: str | None = None,
) -> dict[str, Any]:
    """Build a uniform Canonical DSL contract for any of the 44 native template widgets."""
    w = int(round(default_size[0])) if default_size and len(default_size) >= 2 else 200
    h = int(round(default_size[1])) if default_size and len(default_size) >= 2 else 120
    notes = (
        f"Native ITP template widget (`{class_name}`). Place position/size in top-level "
        "`x`, `y`, `width`, `height` (never in `extra.geometry`). Customize verified Qt properties "
        "in `extra` using exact property names from `native_qt_properties`."
    )
    if context_dependent_crash:
        notes = (
            f"WARNING [context_dependent_crash=true]: `{class_name}` crashes InoTouchPad when the "
            "target project lacks its runtime context tables (alarm query, recipe, embedded screen, etc.). "
            + (unsafe_reason or "Avoid emitting unless the target project supplies the required context.")
        )
    return {
        "class_name": class_name,
        "category": "native_template",
        "default_size": [w, h],
        "required_fields": ["type", "x", "y"],
        "geometry_fields": ["x", "y", "width", "height"],
        "supported_dsl_fields": [
            "type", "x", "y", "width", "height", "name", "tag_id", "qss", "events", "extra",
        ],
        "variants": ["default"],
        "context_dependent_crash": context_dependent_crash,
        "notes": notes,
        "example": {
            "type": kind,
            "name": f"{kind}_1",
            "x": 40,
            "y": 100,
            "width": w,
            "height": h,
            "extra": {},
        },
    }


def validate_widget_dict_keys(data: dict[str, Any]) -> None:
    """Reject unknown top-level `WidgetSpec` keys with exact field-name correction hints."""
    unknown = sorted(k for k in data.keys() if k not in WIDGET_SPEC_FIELDS)
    if not unknown:
        return
    hints: list[str] = []
    for key in unknown:
        suggestion = COMMON_FIELD_MISTAKES.get(key) or COMMON_FIELD_MISTAKES.get(key.lower())
        if suggestion:
            hints.append(f"{key!r} -> {suggestion}")
        else:
            hints.append(f"{key!r} (unknown; put verified native Qt properties inside 'extra')")
    raise ValueError(
        "WidgetSpec contains unsupported top-level field(s): "
        + "; ".join(hints)
        + ". Valid geometry/style keys are top-level 'type', 'x', 'y', 'width', 'height', "
        "'text', 'font_size', 'color', 'bg_color', 'border_color', 'border_width', 'border_radius', etc."
    )


# ---------------------------------------------------------------------------
# JSON Schemas embedded directly into MCP `tools/list` inputSchema
# ---------------------------------------------------------------------------

CANVAS_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Screen resolution in pixels (e.g. {\"width\": 1024, \"height\": 768}).",
    "properties": {
        "width": {"type": "number", "default": 1024},
        "height": {"type": "number", "default": 768},
    },
}

ACTION_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["type"],
    "properties": {
        "type": {
            "type": "string",
            "description": (
                "Action type: 'activate_screen', 'activate_previous_screen', 'show_popup', "
                "'hide_popup', 'hide_all_popups', 'native', or one of the 30 semantic actions "
                f"({', '.join(sorted(CODEC_ACTION_TYPES)[:8])}, ...)."
            ),
        },
        "target_screen": {"type": "string"},
        "screen_id": {"type": "integer"},
        "screen_name": {"type": "string"},
        "params": {"type": "object"},
        "slot": {"type": "string"},
        "args": {"type": "string"},
        "signal": {"type": "string"},
    },
}

EVENT_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["actions"],
    "properties": {
        "trigger": {
            "type": "string",
            "default": "press",
            "description": "Event trigger: 'press', 'release', 'click', 'loaded', 'cleared', or raw Qt signal.",
        },
        "actions": {"type": "array", "items": ACTION_SPEC_JSON_SCHEMA},
        "signal": {"type": "string"},
    },
}

WIDGET_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Single HMI widget. ALL coordinates and core style fields are TOP-LEVEL: "
        "`type`, `x`, `y`, `width`, `height`, `text`, `font_size`, `color`, `bg_color`, "
        "`border_color`, `border_width`, `border_radius`, `align`, `bold`. "
        "NEVER use `kind`, `w`, `h`, `left`, `top`, `pos`, `rect`, `geometry`, or `label`."
    ),
    "required": ["type", "x", "y"],
    "additionalProperties": False,
    "properties": {
        "type": {
            "type": "string",
            "description": (
                "Widget kind: 15 core DSL types (text, card, rect, ellipse, line, button, bit_button, "
                "word_button, number_field, string_field, bit_indicator, word_indicator, datetime, "
                "progress_bar, bar) or 44 native template kinds (e.g. gauge, slider, meter, trend_view, "
                "alarm_view, qr_code, knob, led_light, table — call itp_widget_schema to inspect all 59)."
            ),
        },
        "x": {"type": "number", "description": "Top-left X coordinate in pixels (start X for `line`)."},
        "y": {"type": "number", "description": "Top-left Y coordinate in pixels (start Y for `line`)."},
        "width": {"type": "number", "description": "Widget width in pixels."},
        "height": {"type": "number", "description": "Widget height in pixels."},
        "x2": {"type": "number", "description": "End X coordinate in pixels (for `line` only)."},
        "y2": {"type": "number", "description": "End Y coordinate in pixels (for `line` only)."},
        "name": {"type": "string", "description": "Unique widget objectName identifier."},
        "text": {"type": "string", "description": "Display caption/text (for text, button, number_field, string_field, etc.)."},
        "variant": {
            "type": "string",
            "default": "default",
            "description": "Theme preset: default, header_bar, title, subtitle, kpi, muted, badge_success, badge_danger, primary, success, warning, danger.",
        },
        "align": {"type": "string", "enum": ["left", "center", "right"]},
        "font_size": {"type": "integer", "description": "Font size in pixels."},
        "bold": {"type": "boolean", "description": "Bold font weight toggle."},
        "color": {"type": "string", "description": "Text/foreground hex color '#RRGGBB'."},
        "bg_color": {"type": "string", "description": "Background fill hex color '#RRGGBB' or 'transparent'."},
        "border_color": {"type": "string", "description": "Border/stroke hex color '#RRGGBB'."},
        "border_width": {"type": "integer", "description": "Border/stroke width in pixels (0 for borderless)."},
        "border_style": {
            "type": "string",
            "enum": ["none", "solid", "dashed", "dotted", "dash_dot", "dash_dot_dot"],
        },
        "border_radius": {"type": "integer", "description": "Corner radius in pixels."},
        "padding_x": {"type": "integer", "description": "Symmetric horizontal text inset in pixels."},
        "padding_left": {"type": "integer"},
        "padding_right": {"type": "integer"},
        "qss": {"type": "string", "description": "Optional raw Qt 4.8.6 QSS override."},
        "max_length": {"type": "integer", "description": "Max characters (number_field / string_field)."},
        "decimals": {"type": "integer", "description": "Decimal places (number_field)."},
        "show_date": {"type": "boolean", "description": "Show date part (datetime)."},
        "show_time": {"type": "boolean", "description": "Show time part (datetime)."},
        "show_weekday": {"type": "boolean", "description": "Show weekday (datetime)."},
        "date_format": {"type": "string", "description": "Date format string (datetime)."},
        "time_format": {"type": "string", "description": "Time format string (datetime)."},
        "fill_color": {"type": "string", "description": "Bar chunk fill hex color (progress_bar)."},
        "value": {"type": "number", "description": "Preview/initial numeric value (progress_bar / bar)."},
        "min_value": {"type": "number", "description": "Minimum range value (progress_bar / bar)."},
        "max_value": {"type": "number", "description": "Maximum range value (progress_bar / bar)."},
        "text_visible": {"type": "boolean", "description": "Show percentage/value text (progress_bar)."},
        "orientation": {"type": "string", "enum": ["horizontal", "vertical"]},
        "inverted": {"type": "boolean"},
        "format": {"type": "string", "description": "Display format string such as '%p%' (progress_bar)."},
        "show_decimal": {"type": "boolean"},
        "tag": {
            "type": ["string", "null"],
            "description": (
                "Semantic variable binding by name from ProjectSpec.tags[] (offline .hmiproj file backend). "
                "Automatically resolves to native tagId during rebuild."
            ),
        },
        "tag_id": {"type": "integer", "default": -1, "description": "Optional bound PLC tag ID (-1 = unbound)."},
        "visibility": {
            "type": ["object", "null"],
            "description": (
                "Optional dynamic visibility animation (WidgetItemAnimation / ShapeItemAnimation): "
                "e.g. {\"tag\": \"Mode\", \"min\": 1, \"max\": 1, \"inverted\": false} "
                "(visible when tag value is in [min, max]; set inverted=true to hide in that range)."
            ),
            "properties": {
                "tag": {"type": "string", "description": "Variable name from ProjectSpec.tags[]."},
                "tag_id": {"type": "integer", "description": "Raw numeric Tags.Id (optional if 'tag' is set)."},
                "min": {"type": "integer", "default": 1},
                "max": {"type": "integer", "default": 1},
                "inverted": {"type": "boolean", "default": False},
            },
        },
        "extra": {
            "type": "object",
            "description": (
                "Verified native Qt properties (check itp_widget_schema first; never put x/y/width/height here), "
                "plus whitebox shorthands: `states` (multi-state list for bit/word indicator & button), "
                "`state_colors` + `state_tag` (multi-state color list for rect/card), "
                "`dark_mode`/`transparent_bg`/`axis_color`/`x_mode`/`x_min`/`point_amount`/`show_ruler`/`show_table` (trend_view/slider), "
                "`move_speed`/`move_direction`/`text_mode`/`auto_hide` (alarm_bar), "
                "`interval_ms`/`single_shot` (timer), `number_format` ('dec'|'hex', number_field), "
                "`pie_channels` (pie_chart), `xy_channels` (xy_curve), `dyn_curve`/`dyn_segments` (dyn_curve), "
                "`monitor_items` (tag_monitor_view), `column_widths` (alarm_view/operation_record_view), "
                "and `pixmapName`/`iconName` (custom image filenames or local file paths)."
            ),
        },
        "events": {"type": "array", "items": EVENT_SPEC_JSON_SCHEMA},
        "navigate_to": {"type": "string", "description": "Target screen_key or screen_name to activate on press."},
        "target_screen_id": {"type": "integer"},
        "target_screen_name": {"type": "string"},
        "nav_mode": {"type": "string", "enum": ["event", "builtin"]},
        "open_popup": {"type": "string", "description": "Popup screen_key or screen_name to show on press."},
        "popup_x": {"type": "integer", "default": -1},
        "popup_y": {"type": "integer", "default": -1},
        "close_popup": {"type": "string", "description": "Popup key/name or 'self' to hide."},
        "close_all_popups": {"type": "boolean", "default": False},
        "navigate_back": {"type": "boolean", "default": False},
    },
}

GROUP_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["name", "children"],
    "properties": {
        "name": {"type": "string"},
        "children": {"type": "array", "items": {"type": "string"}},
        "z_value": {"type": ["number", "null"]},
        "extra": {"type": "object"},
    },
}

SCREEN_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Canonical ScreenSpec JSON object. Required: `widgets` (ordered bottom-to-top Z-order). "
        "Recommended: `screen_name`, `canvas: {\"width\": 1024, \"height\": 768}`, `bg_color`."
    ),
    "required": ["widgets"],
    "properties": {
        "dsl_version": {"type": "string", "default": "1.0"},
        "project_name": {"type": "string"},
        "screen_name": {"type": "string", "default": "AI_Screen"},
        "screen_key": {"type": "string"},
        "screen_id": {"type": "integer"},
        "screen_kind": {
            "type": "string",
            "enum": ["normal", "template", "popup", "screen_in_screen", "keyboard"],
            "default": "normal",
        },
        "canvas": CANVAS_JSON_SCHEMA,
        "bg_color": {"type": "string", "description": "Screen canvas background hex color '#RRGGBB'."},
        "theme": {
            "type": "string",
            "enum": ["industrial_light_blue", "dark_scada", "clean_gray"],
            "default": "industrial_light_blue",
        },
        "templates": {"type": "array", "items": {"type": "string"}, "description": "Template screen_keys attached to this screen."},
        "title_enabled": {"type": "boolean", "default": True},
        "show_template": {"type": ["boolean", "null"]},
        "title": {"type": ["string", "null"]},
        "is_modal": {"type": ["boolean", "null"]},
        "screen_events": {"type": "array", "items": EVENT_SPEC_JSON_SCHEMA},
        "groups": {"type": "array", "items": GROUP_SPEC_JSON_SCHEMA},
        "widgets": {
            "type": "array",
            "description": "Ordered Z-order list of widgets (backgrounds/cards FIRST, foreground text/controls AFTER).",
            "items": WIDGET_SPEC_JSON_SCHEMA,
        },
    },
}

CONNECTION_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "PLC communication connection (`Connections` table, offline .hmiproj backend). "
        "18 verified vendor drivers: Inovance H5U/Easy/AM600/H3u/H2u/H5uQlink, Modbus TCP/RTU, "
        "Siemens S7-1200/S7-1500/S7-200 SMART, Omron FINS TCP, Mitsubishi FX3U/FX5U/MelSec-Q\\L."
    ),
    "required": ["name", "driver"],
    "properties": {
        "name": {"type": "string", "description": "Unique connection name."},
        "driver": {
            "type": "string",
            "description": (
                "Driver alias or vendor name (e.g. 'h5u', 'easy', 'am600', 'h3u', 'h2u', 'h5u_qlink', "
                "'h5u_qlink_tcp', 'modbus_tcp', 'modbus_rtu', 's7_1200', 's7_1500', 's7_200_smart', "
                "'omron_fins', 'fx3u', 'fx5u', 'fx5u_ascii', 'melsec_q', 'melsec_q_ascii')."
            ),
        },
        "interface": {"type": ["string", "null"], "description": "Ethernet or COM1/COM2/COM3."},
        "ip": {"type": ["string", "null"], "description": "PLC IPv4 address for Ethernet drivers."},
        "port": {"type": ["integer", "null"]},
        "station": {"type": ["integer", "null"], "description": "PLC station / Modbus unit ID."},
        "timeout_ms": {"type": ["integer", "null"]},
        "comment": {"type": "string", "default": ""},
        "enabled": {"type": "boolean", "default": True},
        "params": {"type": "object", "description": "Optional driver-specific tuning parameters."},
    },
}

TAG_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Scalar HMI/PLC variable (`Tags` table, offline .hmiproj backend).",
    "required": ["name", "data_type"],
    "properties": {
        "name": {"type": "string", "description": "Unique variable name referenced by widget.tag / alarms / events."},
        "data_type": {
            "type": "string",
            "enum": [
                "Bit",
                "Int8",
                "UInt8",
                "Word",
                "Int16",
                "UInt16",
                "Int32",
                "UInt32",
                "Float",
                "Double",
                "String",
            ],
        },
        "connection": {
            "type": ["string", "null"],
            "description": "Connection name from connections[], or null/empty for internal HMI tag.",
        },
        "address": {
            "type": ["string", "null"],
            "description": (
                "PLC register address strictly validated per driver (e.g. Modbus '4x 1' / '0x 1', "
                "H5U/Easy/FX 'D 100' / 'M 0', S7 'DB1.DBW0' / 'M 0.0', FINS 'D 100', AM600 'MW 0' / 'MX 0.0')."
            ),
        },
        "address_base": {
            "type": "integer",
            "enum": [8, 10],
            "default": 10,
            "description": "Set to 8 for octal X/Y register indices on Easy/H5U/FX5U drivers.",
        },
        "length": {"type": ["integer", "null"], "description": "Byte length (default 10 for String)."},
        "start_value": {"type": ["string", "number", "boolean", "null"]},
        "cycle": {"type": ["string", "integer", "null"], "description": "Acquisition cycle (default '1s')."},
        "retain": {"type": "boolean", "default": False, "description": "Power-loss retention for internal tags."},
        "min_value": {"type": ["number", "null"]},
        "max_value": {"type": ["number", "null"]},
        "comment": {"type": "string", "default": ""},
    },
}

ALARM_CLASS_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Customization for a built-in AlarmClasses row (Errors/Warnings/System).",
    "required": ["name"],
    "properties": {
        "name": {"type": "string", "enum": ["Errors", "Warnings", "System"]},
        "display_name": {"type": ["string", "null"], "description": "Display label (1..32 chars), synced to i18n."},
        "acknowledgment": {"type": ["boolean", "null"], "description": "Whether this class requires acknowledgment."},
        "c_color": {"type": ["string", "null"], "description": "Incoming alarm hex color '#RRGGBB'."},
        "cd_color": {"type": ["string", "null"], "description": "Incoming+Outgoing hex color '#RRGGBB'."},
        "ca_color": {"type": ["string", "null"], "description": "Incoming+Ack hex color '#RRGGBB' (requires acknowledgment=true)."},
        "cda_color": {"type": ["string", "null"], "description": "Incoming+Outgoing+Ack hex color '#RRGGBB' (requires acknowledgment=true)."},
        "c_text": {"type": ["string", "null"], "description": "Incoming state text (1..16 chars, e.g. '发生')."},
        "d_text": {"type": ["string", "null"], "description": "Outgoing state text (1..16 chars, e.g. '恢复')."},
        "a_text": {"type": ["string", "null"], "description": "Acknowledged state text (1..16 chars, requires acknowledgment=true)."},
    },
}

ALARM_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Discrete or analog alarm (`DiscreteAlarms` / `AnalogAlarms`, offline .hmiproj backend).",
    "required": ["kind", "text", "tag"],
    "properties": {
        "kind": {"type": "string", "enum": ["discrete", "analog"]},
        "text": {"type": "string", "description": "Alarm message text."},
        "tag": {"type": "string", "description": "Trigger variable name from tags[]."},
        "number": {"type": ["integer", "null"]},
        "alarm_class": {"type": "string", "enum": ["Errors", "Warnings", "System"], "default": "Errors"},
        "trigger_bit": {"type": "integer", "default": 0, "description": "Bit offset for discrete alarms (0..15)."},
        "trigger_mode": {"type": "integer", "default": 0},
        "limit": {"type": ["number", "null"], "description": "Constant threshold value for analog alarms (mutually exclusive with limit_tag)."},
        "limit_tag": {"type": ["string", "null"], "description": "Dynamic threshold variable name for analog alarms (mutually exclusive with limit)."},
        "limit_mode": {"type": "string", "enum": ["high", "low"], "default": "high"},
        "delay": {"type": "integer", "default": 0},
        "info_text": {"type": "string", "default": ""},
        "acknowledgment": {"type": "boolean", "default": True},
        "hmi_ack_tag": {"type": ["string", "null"], "description": "HMI acknowledgment 16-bit integer tag (discrete alarms with external PLC trigger tag)."},
        "hmi_ack_bit": {"type": ["integer", "null"], "description": "HMI acknowledgment bit offset 0..15 (paired with hmi_ack_tag)."},
        "plc_ack_tag": {"type": ["string", "null"], "description": "PLC acknowledgment tag (must equal trigger tag; discrete alarms with external PLC trigger tag)."},
        "plc_ack_bit": {"type": ["integer", "null"], "description": "PLC acknowledgment bit offset 0..15 (must differ from trigger_bit)."},
    },
}

PROJECT_SPEC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Multi-screen Canonical ProjectSpec JSON object (supports all 5 ITP screen kinds, "
        "plus offline-file-backend engineering tables: connections, tags, alarm_classes, alarms)."
    ),
    "required": ["screens"],
    "properties": {
        "dsl_version": {"type": "string", "default": "1.0"},
        "project_name": {"type": "string"},
        "theme": {
            "type": "string",
            "enum": ["industrial_light_blue", "dark_scada", "clean_gray"],
            "default": "industrial_light_blue",
        },
        "canvas": CANVAS_JSON_SCHEMA,
        "device_model": {
            "type": "string",
            "description": (
                "Target InoTouchPad physical-device model name from the local vendor catalog "
                "(e.g. 'IT7150E'). Validated against `canvas`; with a registered device template "
                "or an explicit `device_type`, the exact model is written into the project."
            ),
        },
        "device_type": {
            "type": "integer",
            "minimum": 0,
            "description": (
                "Explicit ITP DeviceType integer stored in `ScreenList.Id=-1`. This is the "
                "authoritative model selector when provided; per-model values are not derivable "
                "from `deviceType.xml` alone."
            ),
        },
        "is_rotate": {
            "type": "boolean",
            "description": "True requests portrait orientation (swap canvas width/height in the project device metadata).",
        },
        "start_screen": {"type": "string"},
        "connections": {"type": "array", "items": CONNECTION_SPEC_JSON_SCHEMA},
        "tags": {"type": "array", "items": TAG_SPEC_JSON_SCHEMA},
        "alarm_classes": {"type": "array", "items": ALARM_CLASS_SPEC_JSON_SCHEMA},
        "alarms": {"type": "array", "items": ALARM_SPEC_JSON_SCHEMA},
        "images": {
            "type": "array",
            "description": (
                "Optional custom image assets staged into <out_dir>/images/ during offline rebuild "
                "(e.g. [{\"name\": \"logo.png\", \"path\": \"/abs/logo.png\"}] or "
                "[{\"name\": \"icon.png\", \"base64\": \"...\"}])."
            ),
            "items": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},
                    "path": {"type": "string"},
                    "base64": {"type": "string"},
                },
            },
        },
        "screens": {"type": "array", "items": SCREEN_SPEC_JSON_SCHEMA},
        "templates": {"type": "array", "items": SCREEN_SPEC_JSON_SCHEMA},
        "popups": {"type": "array", "items": SCREEN_SPEC_JSON_SCHEMA},
        "screen_in_screens": {"type": "array", "items": SCREEN_SPEC_JSON_SCHEMA},
        "keyboards": {"type": "array", "items": SCREEN_SPEC_JSON_SCHEMA},
    },
}


def render_dsl_schema_markdown(
    native_templates: list[dict[str, Any]] | None = None,
) -> str:
    """Render a complete, self-contained Markdown reference of Canonical DSL v1.0 for AI clients."""
    import json

    lines: list[str] = [
        "# Canonical HMI DSL v1.0 完整字段与全控件参考手册",
        "",
        "> 面向所有外部 AI 客户端的唯一权威字段规范——**无需查阅源码，严格照此编写 JSON 即可一次通过校验与编译**。",
        "",
        "## 1. 最核心规则（必读，避免 90% 字段错误）",
        "",
        "- **位置与尺寸必须写在控件对象顶层**：`x`、`y`、`width`、`height`（单位 px；`line` 推荐 `x`、`y`、`x2`、`y2`）。",
        "- **严禁使用以下错误键名**（校验器/解析器会直接报错拒绝）：",
        "  - ❌ `kind` → ✅ `type`",
        "  - ❌ `left` / `top` / `w` / `h` / `pos` / `rect` / `bounds` / `geometry` → ✅ 顶层 `x` / `y` / `width` / `height`",
        "  - ❌ `label` / `content` / `caption` → ✅ `text`",
        "  - ❌ `background` / `background_color` → ✅ `bg_color`；❌ `text_color` / `fg_color` → ✅ `color`",
        "  - ❌ `radius` / `corner_radius` → ✅ `border_radius`；❌ `stroke_color`/`stroke_width` → ✅ `border_color`/`border_width`",
        "  - ❌ `font_weight` → ✅ `bold`（布尔值）；❌ `text_align` → ✅ `align`（`left`/`center`/`right`）",
        "- **Z-order 渲染顺序**：`widgets[]` 靠前的在底层、靠后的在顶层——**必须先放 `card`/`rect` 背景，再放内部的 `text`、输入框与按钮**。",
        "- **`extra` 仅用于高级原生 Qt 属性**：绝对不要把 `x`/`y`/`width`/`height`/`text`/`font_size`/`color` 塞进 `extra`。",
        "",
        "## 2. 单页 `ScreenSpec` 完整黄金样例",
        "",
        "```json",
        json.dumps(
            {
                "dsl_version": "1.0",
                "screen_name": "主监控画面",
                "screen_key": "main_monitor",
                "canvas": {"width": 1024, "height": 768},
                "bg_color": "#E9EDF3",
                "theme": "industrial_light_blue",
                "widgets": [
                    {
                        "type": "card",
                        "name": "hdr_bg",
                        "x": 0,
                        "y": 0,
                        "width": 1024,
                        "height": 56,
                        "variant": "header_bar",
                    },
                    {
                        "type": "text",
                        "name": "hdr_title",
                        "x": 20,
                        "y": 10,
                        "width": 320,
                        "height": 36,
                        "text": "分切机主控监控",
                        "font_size": 20,
                        "bold": True,
                        "color": "#FFFFFF",
                        "bg_color": "transparent",
                        "align": "left",
                    },
                    DSL_WIDGET_SPECS["datetime"]["example"],
                    DSL_WIDGET_SPECS["card"]["example"],
                    DSL_WIDGET_SPECS["text"]["example"],
                    DSL_WIDGET_SPECS["line"]["example"],
                    DSL_WIDGET_SPECS["number_field"]["example"],
                    DSL_WIDGET_SPECS["progress_bar"]["example"],
                    DSL_WIDGET_SPECS["button"]["example"],
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "```",
        "",
        "## 3. 多页 `ProjectSpec` 顶层结构",
        "",
        "- `project_name`（string）、`theme`（`industrial_light_blue` | `dark_scada` | `clean_gray`）、`canvas`（`{\"width\": 1024, \"height\": 768}`）、`start_screen`（`screen_key`）。新建工程时 `project_name` 同时用于输出 `.hmiproj` 文件名、元数据 `Name` 与 `projectInfo.xml`（可用 `itp_hmiproj_rebuild` 的 `project_name` 参数覆盖）。",
        "- 设备型号（仅离线 `.hmiproj` 文件轨支持）：`device_model`（厂商目录型号名，如 `\"IT7150E\"`）、`device_type`（ITP `DeviceType` 整数，显式指定时优先级最高）、`is_rotate`（布尔，竖屏）。**`DeviceType` 按型号区分，不能仅凭分辨率推断**；未注册型号模板时必须显式传 `device_type`，或先调用 `itp_register_device_template` 注册该型号的空白工程。",
        "- 5 类画面集合：`screens[]`（普通画面）、`templates[]`（公共模板，通过普通画面的 `templates: [\"<key>\"]` 引用）、`popups[]`（弹窗，通常较小如 `480×260`）、`screen_in_screens[]`（画中画）、`keyboards[]`（自定义键盘）",
        "- 画面内组合：`groups: [{\"name\": \"grp_1\", \"children\": [\"widget_a\", \"widget_b\"]}]`（仅文件轨和剪贴板新建整页支持）",
        "- 工业工程数据表（仅离线 `.hmiproj` 文件轨支持）：",
        "  - `connections[]`：全部 **18 个原厂验证 PLC 驱动**（汇川 `h5u`/`easy`/`am600`/`h3u`/`h2u`/`h5u_qlink`/`h5u_qlink_tcp`、`modbus_tcp`/`modbus_rtu`/`modbus`、西门子 `s7_1200`/`s7_1500`/`s7_200_smart`、欧姆龙 `omron_fins`、三菱 `fx3u`/`fx5u`/`fx5u_ascii`/`melsec_q`/`melsec_q_ascii`）",
        "  - `tags[]`：变量表（`Bit`/`Int8`/`UInt8`/`Word`/`Int16`/`UInt16`/`Int32`/`UInt32`/`Float`/`Double`/`String`），**严格按驱动校验寄存器地址**：",
        "    - `name` 支持短名/全名互查：PLC 导入的全局变量常存为 `Application.HMI.<短名>`，传短名按 `.` 后缀匹配（大小写不敏感），返回/更新都落到完整名，避免重复建行。",
        "    - `group`（可选）：`TagList` 组名（如 `\"标签变量组_301\"`）或正整数 `TagList.Id`。更新已有变量时省略 `group` 会保留原 `GroupId`；新变量省略时使用项目默认组并记录 note；组不存在时降级到默认组。",
        "    - Modbus TCP/RTU：必须写 `0x N` / `1x N`（Bit）、`3x N[.b]` / `4x N[.b]` / `5x N` / `6x N`（禁止写 `40001`）",
        "    - 汇川 H5U / Easy / H3u / H2u：`D N` / `R N` / `M N` / `X N` / `Y N`（Easy/H5U 八进制 X/Y 传 `address_base: 8`）",
        "    - 汇川 AM600：`MW N` / `MD N` / `MX byte.bit` / `QX byte.bit` / `IX byte.bit`",
        "    - 西门子 S7-1200 / S7-200 SMART：`DB1.DBW0` / `DB1.DBD0` / `DB1.DBX0.0` / `MW 0` / `VD 0` / `M 0.0`",
        "    - 欧姆龙 FINS TCP：`D 100` / `W 10` / `CIO 0.0`；三菱 FX3U/FX5U/MelSec-Q：`D 100` / `M 0` / `X 0` / `CV2 200`",
        "    - 禁止对只读输入区（`1x`/`3x`/`X`/`I`）做写操作或 `command`/`setpoint` 绑定；支持用 `itp_import_point_table` 直接导入 CSV/TSV/JSON 点表。",
        "  - `alarm_classes[]`：定制内置报警类（`Errors` / `Warnings` / `System`）的 `display_name`、`acknowledgment`、4 态配色（`c_color`/`cd_color`/`ca_color`/`cda_color`）与 3 态文案（`c_text`/`d_text`/`a_text`），并自动同步 `i18n`",
        "  - `alarms[]`：报警表（`kind: \"discrete\" | \"analog\"`、`text`、`tag`、`alarm_class: \"Errors\" | \"Warnings\" | \"System\"`；模拟量支持常量 `limit` 或动态变量 `limit_tag` 互斥；离散量配合外部 PLC 触发变量支持 `hmi_ack_tag`/`hmi_ack_bit` 与 `plc_ack_tag`/`plc_ack_bit`）",
        "  - `images[]`：自定义图片资产（`[{\"name\": \"logo.png\", \"path\": \"...\"}]` 或 `base64`），离线重建自动写入 `<out_dir>/images/`；控件 `extra.pixmapName` / `extra.iconName` 也可直接传本地图片路径自动入库。",
        "  - 控件顶层写 `tag: \"<TagName>\"` 与 `visibility: {\"tag\": \"<TagName>\", \"min\": 1, \"max\": 1, \"inverted\": false}` 时，离线重建自动解析为真实 `tagId` 并写入 `WidgetItemAnimation`。",
        "- 高级白盒快捷 `extra` 字段与高频控件属性：",
        "  - `bit_indicator` / `word_indicator` / `bit_button` / `word_button`：`extra.states = [{\"value\": 0, \"text\": \"停止\", \"bg_color\": \"#64748B\", \"color\": \"#FFFFFF\"}, {\"value\": 1, \"text\": \"运行\", \"bg_color\": \"#22C55E\", \"color\": \"#FFFFFF\"}]` 自动编码原生多态 `statusData`",
        "  - `rect` / `card`：`extra.state_colors = [{\"value\": 0, \"bg_color\": \"#64748B\"}, {\"value\": 1, \"bg_color\": \"#22C55E\"}]` + `extra.state_tag: \"<TagName>\"` 自动编码原生 `appData`",
        "  - `number_field`：设 `decimals: 0` 时自动清理默认 `.00` 掩码为纯整数位；`extra.number_format: \"hex\"` 自动设为 16 进制显示（`showMode=0`, `0000`）",
        "  - `alarm_bar`：支持 `bg_color`/`color`/`font_size`/`bold` 与 `extra.move_speed`/`move_direction`（`right_to_left`|`left_to_right`）/`text_mode`/`auto_hide`，离线重建自动同步全局 `qss` 表的 `#AlarmBarFrame`",
        "  - `timer`：支持 `extra.interval_ms`（毫秒正整数）与 `extra.single_shot`（bool）",
        "  - `trend_view` / `slider`：支持 `bg_color`/`color`/`fill_color` 及 `extra.dark_mode`/`transparent_bg`/`axis_color`/`x_mode`（`time`|`points`|`constant`）/`x_min`/`point_amount`/`show_ruler`/`show_table`/`left_y_min`/`left_y_max`",
        "  - `pie_chart`：`extra.pie_channels = [{\"name\": \"A线\", \"tag\": \"ProdA\", \"color\": \"#3B82F6\"}, {\"name\": \"B线\", \"tag\": \"ProdB\", \"color\": \"#22C55E\"}]` 自动编码 `pieData`",
        "  - `xy_curve`：`extra.xy_channels = [{\"x_tag\": \"PosX\", \"y_tag\": \"PosY\", \"control_tag\": \"Ctrl\", \"sample_points\": 20, \"x_min\": 0, \"x_max\": 100, \"y_min\": 0, \"y_max\": 100, \"color\": \"#3B82F6\"}]` 自动编码 `xyChannelData` + `channelNumber`",
        "  - `dyn_curve`：`extra.dyn_segments = [[0, 0, 100, 100, 1]]` 自动编码 `dynCurveData`",
        "  - `tag_monitor_view`：`extra.monitor_items = [{\"tag\": \"RunFlag\", \"description\": \"运行状态\", \"off_label\": \"停止\", \"on_label\": \"运行\"}]` 自动编码 `tagMonitorData`",
        "  - `alarm_view` / `operation_record_view`：`extra.column_widths = [80, 160, 260, 120]` 自动编码 `columnWidths`",
        "",
        "## 4. 全部 15 类核心实测 DSL 控件速查",
        "",
        "| `type` | 底层 Qt 类 | 默认尺寸 | 专属/核心字段 | 可用 `variant` | 关键注意事项 |",
        "| :--- | :--- | :---: | :--- | :--- | :--- |",
    ]
    for kind, spec in DSL_WIDGET_SPECS.items():
        sz = f"{spec['default_size'][0]}×{spec['default_size'][1]}"
        fields = ", ".join(
            f"`{f}`"
            for f in spec["supported_dsl_fields"]
            if f not in ("type", "x", "y", "width", "height", "name", "extra")
        )
        variants = ", ".join(f"`{v}`" for v in spec["variants"])
        lines.append(
            f"| `{kind}` | `{spec['class_name']}` | {sz} | {fields} | {variants} | {spec['notes']} |"
        )

    lines.extend(["", "### 15 类核心控件最小可用 JSON 示例", ""])
    for kind, spec in DSL_WIDGET_SPECS.items():
        lines.append(f"**`{kind}`** (`{spec['class_name']}`):")
        lines.append("```json")
        lines.append(json.dumps(spec["example"], ensure_ascii=False, indent=2))
        lines.append("```")

    if native_templates:
        safe_tpl = [t for t in native_templates if not t.get("context_dependent_crash")]
        unsafe_tpl = [t for t in native_templates if t.get("context_dependent_crash")]
        lines.extend(
            [
                "",
                f"## 5. 原生模板高级控件（共 {len(native_templates)} 类：{len(safe_tpl)} 安全 / {len(unsafe_tpl)} 上下文依赖高危）",
                "",
                "所有原生模板控件同样采用顶层 `type`, `x`, `y`, `width`, `height`, `name`, `tag_id`, `extra`, `events`。",
                "修改 `extra` 属性前**必须先调 `itp_widget_schema(kind=\"<type>\")`** 获取精确 Qt 属性名与枚举值。",
                "",
                "### 5.1 已实测单实例安全（31 类，可直接使用）",
                "",
                "| `type` | 底层 Qt 类 | 默认尺寸 |",
                "| :--- | :--- | :---: |",
            ]
        )
        for t in safe_tpl:
            ds = t.get("default_size") or [100, 100]
            lines.append(f"| `{t['kind']}` | `{t['class_name']}` | {int(round(ds[0]))}×{int(round(ds[1]))} |")

        lines.extend(
            [
                "",
                "### 5.2 上下文依赖崩溃高危控件（13 类，默认禁止生成）",
                "",
                "> 以下控件在缺少对应工程上下文（报警查询、配方库、画中画、WiFi 配置等）时会导致 ITP 崩溃，`itp_hmiproj_rebuild` 默认拦截：",
                "",
                "| `type` | 底层 Qt 类 |",
                "| :--- | :--- |",
            ]
        )
        for t in unsafe_tpl:
            lines.append(f"| `{t['kind']}` | `{t['class_name']}` |")

    lines.extend(
        [
            "",
            "## 6. 交互、导航与 30 类语义事件动作",
            "",
            "- **按钮快捷导航字段**（推荐优先使用，无需手写 `events`）：`navigate_to: \"<screen_key>\"`、`navigate_back: true`、`open_popup: \"<popup_key>\"`、`close_popup: \"self\"`、`close_all_popups: true`。",
            "- **事件表结构**：`events: [{\"trigger\": \"press\", \"actions\": [{\"type\": \"<action_type>\", \"params\": {...}}]}]`。",
            "- **已验证 30 类语义动作 `type`**："
            + ", ".join(f"`{a}`" for a in sorted(CODEC_ACTION_TYPES))
            + "。",
            "",
            "## 7. `itp_hmiproj_configure` 6 大工程子系统 JSON 样例",
            "",
            "调用 `itp_hmiproj_configure(project_path, action=\"write\", out_path, ...)` 一次原子配置脚本、调度、历史、趋势、配方与 MQTT：",
            "```json",
            json.dumps(
                {
                    "scripts": [
                        {
                            "name": "calc_speed",
                            "body": "var s = SmartTags(\"LineSpeed\");\nif (s > 100) { SmartTags(\"OverSpeed\") = 1; }",
                            "comment": "线速度监控脚本",
                        }
                    ],
                    "schedulers": [
                        {
                            "name": "Sched_1s",
                            "event": "1s",
                            "actions": [{"type": "run_script", "script": "calc_speed"}],
                        }
                    ],
                    "data_logs": [
                        {
                            "name": "Log_Process",
                            "records": 50000,
                            "path": "SDCard",
                            "logging_method": "circular",
                            "tags": [{"name": "LineSpeed", "cycle": "1s", "mode": "cyclic"}],
                        }
                    ],
                    "alarm_logs": [
                        {
                            "name": "Log_Alarm",
                            "records": 20000,
                            "path": "SDCard",
                            "alarm_classes": ["Errors", "Warnings"],
                        }
                    ],
                    "trends": [
                        {
                            "name": "SpeedCurve",
                            "screen": "Main",
                            "control": "TrendView_1",
                            "tag": "LineSpeed",
                            "trend_type": "data_log",
                            "data_log": "Log_Process",
                            "color": "#3B82F6",
                        }
                    ],
                    "recipes": [
                        {
                            "name": "Recipe_Slitter",
                            "elements": [
                                {"name": "TargetSpeed", "tag": "LineSpeed"},
                                {"name": "TensionSet", "tag": "TensionPV"},
                            ],
                            "records": [
                                {"name": "标准膜", "values": {"TargetSpeed": "120", "TensionSet": "45"}}
                            ],
                        }
                    ],
                    "mqtt": {
                        "broker": {
                            "host": "192.168.1.50",
                            "port": 1883,
                            "client_id": "hmi_line1",
                            "username": "hmi",
                            "password": "secret",
                        },
                        "publishes": [
                            {
                                "name": "Pub_Speed",
                                "topic": "factory/line1/speed",
                                "qos": 1,
                                "entries": [{"key": "speed", "tag": "LineSpeed"}],
                            }
                        ],
                        "subscribes": [
                            {
                                "name": "Sub_Cmd",
                                "topic": "factory/line1/cmd",
                                "qos": 1,
                                "entries": [{"key": "start", "tag": "StartCmd"}],
                            }
                        ],
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
            "## 8. `itp_import_point_table` 点表批量导入",
            "",
            "- 支持 `CSV` / `TSV` / `JSON` 文件路径或原文，自动识别中英文列名（`变量名`/`name`、`连接`/`connection`、`驱动`/`driver`、`数据类型`/`data_type`、`地址`/`address`、`角色`/`role`=`command|setpoint|feedback`、`画面`/`screen`、`控件`/`control`）。",
            "- `mode=\"parse\"` 输出校验规范后的 `connections`/`tags`/`bindings`；`mode=\"merge_spec\"` 直接合入 `ProjectSpec` 并做全量校验；`mode=\"apply_hmiproj\"` 无损写入加密 `.hmiproj` 副本。",
        ]
    )
    return "\n".join(lines) + "\n"


__all__ = [
    "ACTION_SPEC_JSON_SCHEMA",
    "ALARM_SPEC_JSON_SCHEMA",
    "CANVAS_JSON_SCHEMA",
    "COMMON_FIELD_MISTAKES",
    "CONNECTION_SPEC_JSON_SCHEMA",
    "DSL_GEOMETRY_RULE",
    "DSL_WIDGET_SPECS",
    "EVENT_SPEC_JSON_SCHEMA",
    "GROUP_SPEC_JSON_SCHEMA",
    "PROJECT_SPEC_JSON_SCHEMA",
    "SCREEN_SPEC_JSON_SCHEMA",
    "TAG_SPEC_JSON_SCHEMA",
    "WIDGET_SPEC_FIELDS",
    "WIDGET_SPEC_JSON_SCHEMA",
    "build_native_template_dsl_spec",
    "render_dsl_schema_markdown",
    "validate_widget_dict_keys",
]
