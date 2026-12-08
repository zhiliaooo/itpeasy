"""Industrial HMI QSS theme tokens and styleSheet generator (Qt 5 compatible)."""

from __future__ import annotations

from typing import Any

from .models import WidgetSpec

_QSS_BORDER_STYLE_MAP: dict[str, str] = {
    "solid": "solid",
    "dashed": "dashed",
    "dotted": "dotted",
    "dash_dot": "dot-dash",
    "dash_dot_dot": "dot-dot-dash",
}

THEMES: dict[str, dict[str, str]] = {
    "industrial_light_blue": {
        "bg_canvas": "#EEF4F9",
        "bg_card": "#FFFFFF",
        "bg_header": "#0F4C81",
        "bg_field": "#F7FBFE",
        "border": "#CFE0EC",
        "border_strong": "#8FB7D6",
        "text": "#16232E",
        "text_muted": "#5C7182",
        "text_inverse": "#FFFFFF",
        "primary": "#0078D4",
        "primary_border": "#005A9E",
        "secondary": "#E6F0F8",
        "secondary_text": "#0F4C81",
        "success": "#107C10",
        "warning": "#D97706",
        "danger": "#D13438",
    },
    "dark_scada": {
        "bg_canvas": "#0B1220",
        "bg_card": "#162235",
        "bg_header": "#0F172A",
        "bg_field": "#0F1A2B",
        "border": "#2B3E58",
        "border_strong": "#38BDF8",
        "text": "#F1F5F9",
        "text_muted": "#94A3B8",
        "text_inverse": "#FFFFFF",
        "primary": "#0284C7",
        "primary_border": "#38BDF8",
        "secondary": "#1E293B",
        "secondary_text": "#E2E8F0",
        "success": "#16A34A",
        "warning": "#D97706",
        "danger": "#DC2626",
    },
    "clean_gray": {
        "bg_canvas": "#E9ECEF",
        "bg_card": "#FFFFFF",
        "bg_header": "#2B3A4A",
        "bg_field": "#F8F9FA",
        "border": "#C5CDD5",
        "border_strong": "#7E8C9A",
        "text": "#1F2933",
        "text_muted": "#616E7C",
        "text_inverse": "#FFFFFF",
        "primary": "#2563EB",
        "primary_border": "#1D4ED8",
        "secondary": "#E5E7EB",
        "secondary_text": "#1F2933",
        "success": "#15803D",
        "warning": "#B45309",
        "danger": "#B91C1C",
    },
}


def get_theme(theme_name: str) -> dict[str, str]:
    return THEMES.get(theme_name, THEMES["industrial_light_blue"])


def _variant_defaults(widget: WidgetSpec, palette: dict[str, str]) -> dict[str, Any]:
    wtype = widget.type
    variant = (widget.variant or "default").lower()

    if wtype == "card":
        if variant == "header_bar":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["bg_header"],
                "border_color": palette["bg_header"],
                "border_width": 0,
                "border_radius": 0,
                "font_size": 18,
                "bold": True,
                "padding": "0px 16px",
            }
        return {
            "color": palette["text"],
            "bg_color": palette["bg_card"],
            "border_color": palette["border"],
            "border_width": 1,
            "border_radius": 8,
            "font_size": 14,
            "bold": False,
        }

    if wtype == "text":
        if variant == "header_bar":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["bg_header"],
                "border_radius": 0,
                "font_size": 18,
                "bold": True,
                "padding": "0px 14px",
            }
        if variant == "title":
            return {"color": palette["text"], "bg_color": "transparent", "font_size": 16, "bold": True}
        if variant == "subtitle":
            return {"color": palette["text_muted"], "bg_color": "transparent", "font_size": 13, "bold": False}
        if variant == "kpi":
            return {"color": palette["primary"], "bg_color": "transparent", "font_size": 24, "bold": True}
        if variant == "muted":
            return {"color": palette["text_muted"], "bg_color": "transparent", "font_size": 12, "bold": False}
        if variant == "badge_success":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["success"],
                "border_radius": 10,
                "font_size": 12,
                "bold": True,
                "padding": "2px 8px",
            }
        if variant == "badge_danger":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["danger"],
                "border_radius": 10,
                "font_size": 12,
                "bold": True,
                "padding": "2px 8px",
            }
        return {"color": palette["text"], "bg_color": "transparent", "font_size": 14, "bold": False}

    if wtype in ("button", "bit_button", "word_button"):
        if variant == "primary":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["primary"],
                "border_color": palette["primary_border"],
                "border_width": 1,
                "border_radius": 6,
                "font_size": 14,
                "bold": True,
            }
        if variant == "success":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["success"],
                "border_color": palette["success"],
                "border_width": 1,
                "border_radius": 6,
                "font_size": 14,
                "bold": True,
            }
        if variant == "warning":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["warning"],
                "border_color": palette["warning"],
                "border_width": 1,
                "border_radius": 6,
                "font_size": 14,
                "bold": True,
            }
        if variant == "danger":
            return {
                "color": palette["text_inverse"],
                "bg_color": palette["danger"],
                "border_color": palette["danger"],
                "border_width": 1,
                "border_radius": 6,
                "font_size": 14,
                "bold": True,
            }
        return {
            "color": palette["secondary_text"],
            "bg_color": palette["secondary"],
            "border_color": palette["border_strong"],
            "border_width": 1,
            "border_radius": 6,
            "font_size": 14,
            "bold": False,
        }

    if wtype in ("number_field", "string_field"):
        return {
            "color": palette["text"],
            "bg_color": palette["bg_field"],
            "border_color": palette["border"],
            "border_width": 1,
            "border_radius": 6,
            "font_size": 15,
            "bold": variant == "kpi",
        }

    if wtype == "datetime":
        return {
            "color": palette["text_inverse"] if variant == "header_bar" else palette["text"],
            "bg_color": "transparent",
            "border_width": 0,
            "font_size": 13,
            "bold": False,
        }

    if wtype == "progress_bar":
        fill_map = {
            "success": palette["success"],
            "warning": palette["warning"],
            "danger": palette["danger"],
        }
        return {
            "color": palette["text"],
            "bg_color": palette["bg_field"],
            "fill_color": fill_map.get(variant, palette["primary"]),
            "border_color": palette["border"],
            "border_width": 1,
            "border_radius": 6,
            "font_size": 12,
            "bold": False,
        }

    return {}


def build_widget_qss(widget: WidgetSpec, selector: str | None, theme_name: str) -> str | None:
    """Build a Qt QSS string for a widget, honoring raw `widget.qss` override when supplied."""
    if widget.qss:
        return widget.qss
    if not selector:
        return None

    palette = get_theme(theme_name)
    defaults = _variant_defaults(widget, palette)

    color = widget.color if widget.color is not None else defaults.get("color")
    bg_color = widget.bg_color if widget.bg_color is not None else defaults.get("bg_color")
    border_color = (
        widget.border_color if widget.border_color is not None else defaults.get("border_color")
    )
    border_width = (
        widget.border_width if widget.border_width is not None else defaults.get("border_width")
    )
    border_radius = (
        widget.border_radius if widget.border_radius is not None else defaults.get("border_radius")
    )
    font_size = widget.font_size if widget.font_size is not None else defaults.get("font_size")
    bold = widget.bold if widget.bold is not None else defaults.get("bold")
    padding = defaults.get("padding")

    rules: list[str] = []
    if color:
        rules.append(f"    color: {color};")
    if bg_color:
        rules.append(f"    background-color: {bg_color};")
    if border_width is not None and border_width > 0 and border_color:
        css_bstyle = _QSS_BORDER_STYLE_MAP.get(
            (widget.border_style or "solid").strip().lower(), "solid"
        )
        rules.append(f"    border: {border_width}px {css_bstyle} {border_color};")
    elif border_width == 0:
        rules.append("    border: none;")
    if border_radius is not None and border_radius > 0:
        rules.append(f"    border-radius: {border_radius}px;")
    if font_size is not None:
        rules.append(f"    font-size: {font_size}px;")
    if bold:
        rules.append("    font-weight: bold;")
    if widget.type in ("button", "bit_button", "word_button") and widget.align in ("left", "right"):
        rules.append(f"    text-align: {widget.align};")
        if not padding:
            padding = "0px 10px"
    elif widget.type in ("number_field", "string_field") and not padding:
        padding = "0px 8px"
    elif widget.type == "text" and not padding:
        has_box_bg = bool(bg_color and bg_color != "transparent") or bool(border_width and border_width > 0)
        if has_box_bg and widget.align in ("left", "right"):
            padding = "0px 6px"
    if padding:
        rules.append(f"    padding: {padding};")
    if widget.type == "progress_bar":
        pb_align = (
            widget.align.lower()
            if widget.align and widget.align.lower() in ("left", "center", "right")
            else "center"
        )
        rules.append(f"    text-align: {pb_align};")

    if not rules:
        return None
    main_qss = f"{selector} {{\r\n" + "\r\n".join(rules) + "\r\n}"
    if widget.type == "progress_bar":
        fill_color = widget.fill_color if widget.fill_color is not None else defaults.get("fill_color")
        if fill_color:
            chunk_rules = [f"    background-color: {fill_color};"]
            bw_eff = max(0, int(round(border_width))) if border_width is not None else 0
            if border_radius is not None and border_radius > 0:
                chunk_r = max(0, int(round(border_radius)) - bw_eff)
                if chunk_r > 0:
                    chunk_rules.append(f"    border-radius: {chunk_r}px;")
            chunk_qss = f"{selector}::chunk {{\r\n" + "\r\n".join(chunk_rules) + "\r\n}"
            return main_qss + "\r\n" + chunk_qss
    return main_qss
