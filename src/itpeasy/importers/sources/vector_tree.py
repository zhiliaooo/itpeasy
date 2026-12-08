"""Generic Vector Scene-Graph importer supporting Tencent Ardot, Figma, and JSON/JSONL + layout trees."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from typing import Any

from ..base import BaseDesignImporter
from ..ir import (
    DesignBox,
    DesignDocument,
    DesignInteraction,
    DesignNode,
    DesignPage,
    DesignStyle,
    ImportOptions,
    blend_hex_over,
    extract_color_with_alpha,
    extract_first_gradient_color,
    parse_css_border_shorthand,
    parse_css_box_shadow_ring,
    parse_css_padding_horizontal,
    parse_css_radius_px,
)


def _is_jsonl_text(text: str) -> bool:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    return all(ln.startswith("{") and ln.endswith("}") for ln in lines[:3])


def _parse_json_or_jsonl(text: str) -> Any:
    stripped = (text or "").lstrip()
    if not stripped:
        raise ValueError("Empty design JSON/JSONL input.")
    if stripped.startswith("{") and "\n" in stripped and _is_jsonl_text(stripped):
        return [json.loads(ln) for ln in stripped.splitlines() if ln.strip()]
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        if _is_jsonl_text(stripped):
            return [json.loads(ln) for ln in stripped.splitlines() if ln.strip()]
        raise


_CONTAINER_NODE_TYPES = frozenset({"DOCUMENT", "PAGE", "CANVAS"})
_SUPPLEMENTARY_PROP_KEYS = (
    "dashPattern",
    "strokeDashes",
    "strokeWeight",
    "individualStrokeWeights",
    "strokeTopWeight",
    "strokeRightWeight",
    "strokeBottomWeight",
    "strokeLeftWeight",
    "padding",
    "paddingLeft",
    "paddingRight",
    "paddingTop",
    "paddingBottom",
    "effects",
    "cornerRadius",
    "rectangleCornerRadii",
    "topLeftRadius",
    "topRightRadius",
    "bottomRightRadius",
    "bottomLeftRadius",
    "opacity",
    "fills",
    "strokes",
    "fontSize",
    "fontName",
    "fontWeight",
    "textAlignHorizontal",
    "textAlignVertical",
    "lineHeight",
    "letterSpacing",
    "fillStyleId",
    "strokeStyleId",
    "textStyleId",
    "effectStyleId",
    "characters",
    "style",
    "_dev_text_fills",
)
_STROKE_META_KEYS = (
    "strokeWeight",
    "dashPattern",
    "strokeDashes",
    "individualStrokeWeights",
    "strokeTopWeight",
    "strokeRightWeight",
    "strokeBottomWeight",
    "strokeLeftWeight",
)


def _is_extra_props_stem(stem: str) -> bool:
    low = stem.lower()
    if "layout" in low:
        return False
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", low) if tok]
    return any(tok in ("props", "prop", "strokes", "css", "devcss", "styles", "style") for tok in tokens)


def _hex_to_solid_paint(hex_color: str, alpha: float = 1.0) -> dict[str, Any]:
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    return {
        "type": "SOLID",
        "color": {"r": r, "g": g, "b": b},
        "opacity": max(0.0, min(1.0, float(alpha))),
        "visible": True,
    }


def _css_dict_to_extra_props(css_obj: dict[str, Any]) -> dict[str, Any]:
    """Convert Ardot `use_dev_mode(action='generate_css')` `css` groups into vector node props."""
    flat: dict[str, str] = {}
    layout_grp: dict[str, str] = {}
    style_grp: dict[str, str] = {}
    typo_grp: dict[str, str] = {}
    for grp_name, target in (("layout", layout_grp), ("style", style_grp), ("typography", typo_grp)):
        sub = css_obj.get(grp_name)
        if isinstance(sub, dict):
            for k, v in sub.items():
                if v is not None:
                    ks = str(k).strip().lower()
                    vs = str(v).strip()
                    target[ks] = vs
                    flat[ks] = vs
    for grp_name in ("position", "other"):
        sub = css_obj.get(grp_name)
        if isinstance(sub, dict):
            for k, v in sub.items():
                if v is not None:
                    flat[str(k).strip().lower()] = str(v).strip()
    # Also support flat CSS dicts directly
    for k, v in css_obj.items():
        if isinstance(v, (str, int, float)):
            ks = str(k).strip().lower()
            flat.setdefault(ks, str(v).strip())

    out: dict[str, Any] = {}

    # Background fill (solid or gradient first stop)
    bg_raw = style_grp.get("background") or style_grp.get("background-color") or flat.get("background") or flat.get("background-color")
    if bg_raw:
        bg_hex, bg_alpha = extract_color_with_alpha(bg_raw)
        if bg_hex and bg_alpha > 0.0:
            out["fills"] = [_hex_to_solid_paint(bg_hex, bg_alpha)]
        else:
            grad_hex, grad_alpha = extract_first_gradient_color(bg_raw)
            if grad_hex and grad_alpha > 0.0:
                out["fills"] = [
                    {
                        "type": "GRADIENT_LINEAR",
                        "gradientStops": [
                            {
                                "position": 0.0,
                                "color": {
                                    "r": int(grad_hex[1:3], 16) / 255.0,
                                    "g": int(grad_hex[3:5], 16) / 255.0,
                                    "b": int(grad_hex[5:7], 16) / 255.0,
                                    "a": grad_alpha,
                                },
                            }
                        ],
                        "visible": True,
                    }
                ]

    # Text color (stored separately so it only applies to TEXT nodes without polluting FRAME fills)
    txt_col_raw = typo_grp.get("color") or flat.get("color")
    if txt_col_raw:
        tc_hex, tc_alpha = extract_color_with_alpha(txt_col_raw)
        if tc_hex and tc_alpha > 0.0:
            out["_dev_text_fills"] = [_hex_to_solid_paint(tc_hex, tc_alpha)]

    # Borders (uniform + individual sides)
    border_col_hex: str | None = None
    border_col_alpha = 1.0
    border_style_tok: str | None = None
    border_w: int | None = None
    side_widths = [0, 0, 0, 0]
    has_side_border = False
    if "border" in flat:
        bw, bs, bc, ba = parse_css_border_shorthand(flat["border"])
        if bw is not None:
            border_w = bw
        if bs:
            border_style_tok = bs
        if bc:
            border_col_hex, border_col_alpha = bc, ba
    for idx, side_key in enumerate(("border-top", "border-right", "border-bottom", "border-left")):
        if side_key in flat:
            bw, bs, bc, ba = parse_css_border_shorthand(flat[side_key])
            if bw is not None and bw > 0:
                side_widths[idx] = bw
                has_side_border = True
            if bs and not border_style_tok:
                border_style_tok = bs
            if bc and not border_col_hex:
                border_col_hex, border_col_alpha = bc, ba

    if not border_col_hex and "box-shadow" in flat:
        rw, rc, ra = parse_css_box_shadow_ring(flat["box-shadow"])
        if rw and rc:
            border_w = rw
            border_col_hex, border_col_alpha = rc, ra
            border_style_tok = "solid"

    if border_col_hex and (has_side_border or (border_w is not None and border_w > 0)):
        out["strokes"] = [_hex_to_solid_paint(border_col_hex, border_col_alpha)]
        if has_side_border:
            out["individualStrokeWeights"] = {
                "top": side_widths[0],
                "right": side_widths[1],
                "bottom": side_widths[2],
                "left": side_widths[3],
            }
            out["strokeWeight"] = max(side_widths)
        else:
            out["strokeWeight"] = border_w
        if border_style_tok == "dashed":
            out["dashPattern"] = [4, 3]
        elif border_style_tok == "dotted":
            out["dashPattern"] = [1, 2]
        else:
            out["dashPattern"] = []

    # Corner radius (uniform or 4-corner CSS)
    rad_candidates: list[int] = []
    for rk in (
        "border-radius",
        "border-top-left-radius",
        "border-top-right-radius",
        "border-bottom-right-radius",
        "border-bottom-left-radius",
    ):
        if rk in flat:
            parsed_r = parse_css_radius_px(flat[rk])
            if parsed_r is not None:
                rad_candidates.append(parsed_r)
    if rad_candidates:
        out["cornerRadius"] = max(rad_candidates)

    # Opacity & Shadow
    if "opacity" in flat:
        try:
            out["opacity"] = max(0.0, min(1.0, float(flat["opacity"])))
        except ValueError:
            pass
    if "box-shadow" in flat and flat["box-shadow"].lower() != "none":
        out["effects"] = [{"type": "DROP_SHADOW", "visible": True}]

    # Typography
    if "font-size" in flat:
        m_fs = re.search(r"(\d+(?:\.\d+)?)", flat["font-size"])
        if m_fs:
            out["fontSize"] = int(round(float(m_fs.group(1))))
    if "font-weight" in flat:
        fw_raw = flat["font-weight"].lower()
        if fw_raw.isdigit():
            out["fontWeight"] = int(fw_raw)
        elif fw_raw in ("bold", "bolder"):
            out["fontWeight"] = 700
        elif fw_raw in ("normal", "regular"):
            out["fontWeight"] = 400
    if "text-align" in flat:
        ta = flat["text-align"].lower()
        if ta in ("left", "start"):
            out["textAlignHorizontal"] = "LEFT"
        elif ta == "center":
            out["textAlignHorizontal"] = "CENTER"
        elif ta in ("right", "end"):
            out["textAlignHorizontal"] = "RIGHT"

    # Explicit line-height (Qt4 QLabel ignores CSS line-height, so the vector
    # importer turns it into per-line TEXT nodes instead).  Keep the unit so a
    # percentage can be resolved against the node font size later.
    lh_raw = typo_grp.get("line-height") or flat.get("line-height")
    if lh_raw:
        lh_unit = _css_line_height_unit(lh_raw)
        if lh_unit is not None:
            out["lineHeight"] = lh_unit

    # Horizontal padding
    pl, pr = parse_css_padding_horizontal(flat)
    if pl is not None:
        out["paddingLeft"] = pl
    if pr is not None:
        out["paddingRight"] = pr

    return out


_LINE_HEIGHT_PX_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*(?:px)?$", re.IGNORECASE)
_LINE_HEIGHT_PCT_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*%$")


def _css_line_height_unit(value: Any) -> dict[str, Any] | None:
    """Normalize a CSS ``line-height`` value into an Ardot/Figma-style unit dict."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return {"unit": "PIXELS", "value": float(value)} if float(value) > 0 else None
    text = str(value).strip().lower()
    if not text or text in ("normal", "auto", "inherit", "initial"):
        return None
    pct = _LINE_HEIGHT_PCT_RE.fullmatch(text)
    if pct:
        val = float(pct.group(1))
        return {"unit": "PERCENT", "value": val} if val > 0 else None
    px = _LINE_HEIGHT_PX_RE.fullmatch(text)
    if px:
        val = float(px.group(1))
        if val <= 0:
            return None
        # A bare number in CSS is a font-size multiplier -> percent.
        if text.endswith("px"):
            return {"unit": "PIXELS", "value": val}
        return {"unit": "PERCENT", "value": val * 100.0}
    return None


def _line_height_px(value: Any, font_size: float | None) -> float | None:
    """Resolve a node/CSS line-height carrier into pixels."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if float(value) > 0 else None
    if isinstance(value, str):
        unit = _css_line_height_unit(value)
        return _line_height_px(unit, font_size)
    if isinstance(value, dict):
        payload = value.get("value")
        if isinstance(payload, str):
            payload = _LINE_HEIGHT_PX_RE.fullmatch(payload.strip())
            payload = float(payload.group(1)) if payload else None
        if isinstance(payload, bool) or not isinstance(payload, (int, float)):
            return None
        number = float(payload)
        if number <= 0:
            return None
        unit = str(value.get("unit") or "").strip().upper()
        if unit in ("", "PIXELS", "PIXEL", "PX"):
            return number
        if unit in ("PERCENT", "%"):
            return font_size * number / 100.0 if font_size else None
        return None
    return None


def _extract_line_height_px(raw: dict[str, Any], font_size: float | None) -> float | None:
    """Read the explicit pixel line-height from a vector node or its ``dev_css``."""
    for key in ("lineHeight", "line-height"):
        if raw.get(key) is not None:
            resolved = _line_height_px(raw[key], font_size)
            if resolved is not None:
                return resolved
    for css_key in ("dev_css", "devCss"):
        css = raw.get(css_key)
        if not isinstance(css, dict):
            continue
        for candidate in (
            css.get("line-height"),
            css.get("lineHeight"),
            (css.get("typography") or {}).get("line-height")
            if isinstance(css.get("typography"), dict)
            else None,
        ):
            resolved = _line_height_px(candidate, font_size)
            if resolved is not None:
                return resolved
    style = raw.get("style")
    if isinstance(style, dict):
        for candidate in (style.get("lineHeight"), style.get("line-height")):
            resolved = _line_height_px(candidate, font_size)
            if resolved is not None:
                return resolved
    return None


def _split_multiline_text_node(
    node: DesignNode,
    raw: dict[str, Any],
    order_counter: list[int],
    split_stats: dict[str, int] | None = None,
) -> list[DesignNode]:
    """Split a table-cell-like multiline TEXT node into one node per line.

    Qt 4.8 ``QLabel`` ignores CSS ``line-height``, so an Ardot/Figma table column
    with explicit ``lineHeight`` (for example 38 px for 16 px text) would render
    vertically squeezed.  Emitting one ``TEXT`` node per line with
    ``y = top + idx * lineHeight`` reproduces the design's row rhythm exactly.

    Only nodes with an explicit *pixel* line-height >= 1.35x the font size and a
    bbox tall enough for all lines are split; ordinary paragraphs (no explicit
    line-height, or a bbox that does not fit) are left untouched.
    """
    if node.kind != "text" or not node.text or node.box is None:
        return [node]
    lines = node.text.split("\n")
    if len(lines) < 2 or not any(line.strip() for line in lines):
        return [node]
    font_size = node.style.font_size
    if not font_size or font_size <= 0:
        return [node]
    line_height = _extract_line_height_px(raw, float(font_size))
    if line_height is None or line_height < float(font_size) * 1.35:
        return [node]
    if len(lines) * line_height > node.box.height * 1.35:
        return [node]

    split: list[DesignNode] = []
    for idx, line in enumerate(lines):
        if not line.strip():
            continue
        if idx == 0:
            paint_order = node.paint_order
        else:
            paint_order = order_counter[0]
            order_counter[0] += 1
        split.append(
            replace(
                node,
                node_id=f"{node.node_id}__line_{idx}",
                name=f"{node.name}__line_{idx}",
                box=DesignBox(
                    x=node.box.x,
                    y=node.box.y + idx * line_height,
                    width=node.box.width,
                    height=min(line_height, max(float(font_size) * 1.4, line_height)),
                ),
                text=line,
                interaction=node.interaction if idx == 0 else None,
                children=node.children if idx == 0 else [],
                paint_order=paint_order,
            )
        )
    if len(split) < 2:
        return [node]
    if split_stats is not None:
        split_stats["multiline_text_splits"] = split_stats.get("multiline_text_splits", 0) + 1
    return split


def _index_styles_catalog(obj: Any, out: dict[str, dict[str, Any]]) -> None:
    """Index Ardot `fetch_styles` or Figma `styles` definitions by `styleId`."""
    if isinstance(obj, list):
        for item in obj:
            _index_styles_catalog(item, out)
        return
    if not isinstance(obj, dict):
        return
    if isinstance(obj.get("data"), (dict, list)):
        _index_styles_catalog(obj["data"], out)
    styles = obj.get("styles")
    if isinstance(styles, list):
        for st in styles:
            if isinstance(st, dict):
                sid = st.get("styleId") or st.get("id") or st.get("key")
                if sid:
                    out[str(sid)] = st
    elif isinstance(styles, dict):
        for sid, st in styles.items():
            if isinstance(st, dict):
                out[str(sid)] = st
    # Direct single style object
    if obj.get("styleId") and any(k in obj for k in ("fills", "strokes", "fontSize", "fontName", "effects")):
        out[str(obj["styleId"])] = obj


def _index_full_subtrees(obj: Any, out: dict[str, list[dict[str, Any]]]) -> None:
    """Index full `children` lists by node `id` so truncated `children='...'` subtrees can be stitched."""
    if isinstance(obj, list):
        for item in obj:
            _index_full_subtrees(item, out)
        return
    if not isinstance(obj, dict):
        return
    if "_meta" in obj or "_resolvedComponent" in obj or "_propertyMap" in obj:
        return
    for wrap_key in ("data", "nodes", "extra_props", "props", "style_props"):
        sub = obj.get(wrap_key)
        if isinstance(sub, (list, dict)):
            _index_full_subtrees(sub, out)
    nid = obj.get("id") or obj.get("node_id")
    children = obj.get("children")
    if nid and isinstance(children, list) and any(isinstance(c, dict) for c in children):
        # Only index rich structural child dicts (never stripped `properties=[...]` dicts that lack name/text/geometry)
        dict_children = [c for c in children if isinstance(c, dict)]
        has_rich = any(
            any(k in c for k in ("name", "characters", "text", "x", "y", "width", "height", "layout"))
            for c in dict_children
        )
        if has_rich:
            out[str(nid)] = dict_children
            for ch in dict_children:
                _index_full_subtrees(ch, out)


def _stitch_truncated_subtrees(
    raw: dict[str, Any],
    subtrees_by_id: dict[str, list[dict[str, Any]]],
    *,
    seen: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Recursively replace `children='...'` with concrete child lists indexed from supplementary reads."""
    nid = str(raw.get("id") or "")
    children = raw.get("children")
    if isinstance(children, str) and nid and nid in subtrees_by_id and nid not in seen:
        stitched = dict(raw)
        next_seen = seen | {nid}
        stitched["children"] = [
            _stitch_truncated_subtrees(ch, subtrees_by_id, seen=next_seen)
            for ch in subtrees_by_id[nid]
            if isinstance(ch, dict)
        ]
        return stitched
    if isinstance(children, list):
        changed = False
        new_children: list[Any] = []
        next_seen = seen | ({nid} if nid else frozenset())
        for ch in children:
            if isinstance(ch, dict):
                sc = _stitch_truncated_subtrees(ch, subtrees_by_id, seen=next_seen)
                if sc is not ch:
                    changed = True
                new_children.append(sc)
            else:
                new_children.append(ch)
        if changed:
            stitched = dict(raw)
            stitched["children"] = new_children
            return stitched
    return raw


def _index_node_extra_props(obj: Any, out: dict[str, dict[str, Any]]) -> None:
    """Recursively index supplementary Ardot/Figma node props AND `use_dev_mode(generate_css)` results by `id`."""
    if isinstance(obj, list):
        for item in obj:
            _index_node_extra_props(item, out)
        return
    if not isinstance(obj, dict):
        return
    if "_meta" in obj or "_resolvedComponent" in obj or "_propertyMap" in obj:
        return

    # Ardot `use_dev_mode(action="generate_css")` entry: {"nodeId": "...", "css": {...}}
    if isinstance(obj.get("css"), dict) and (obj.get("nodeId") or obj.get("node_id") or obj.get("id")):
        dev_nid = str(obj.get("nodeId") or obj.get("node_id") or obj.get("id"))
        converted = _css_dict_to_extra_props(obj["css"])
        if converted:
            target = out.setdefault(dev_nid, {})
            target.update(converted)
        return

    for wrap_key in ("data", "nodes", "results", "extra_props", "props", "style_props", "dev_css"):
        sub = obj.get(wrap_key)
        if isinstance(sub, (list, dict)):
            _index_node_extra_props(sub, out)

    nid = obj.get("id") or obj.get("node_id")
    if nid:
        extracted = {
            k: obj[k]
            for k in _SUPPLEMENTARY_PROP_KEYS
            if k in obj and obj[k] is not None
        }
        if extracted:
            target = out.setdefault(str(nid), {})
            target.update(extracted)

    children = obj.get("children")
    if isinstance(children, list):
        for ch in children:
            _index_node_extra_props(ch, out)


def _index_layout_bounds(layout_obj: Any, out: dict[str, DesignBox]) -> None:
    """Recursively index Ardot `capture_layout` / generic bounds dicts by `node_id`."""
    if isinstance(layout_obj, list):
        for item in layout_obj:
            _index_layout_bounds(item, out)
        return
    if not isinstance(layout_obj, dict):
        return
    if "data" in layout_obj and isinstance(layout_obj["data"], (list, dict)):
        _index_layout_bounds(layout_obj["data"], out)
    if "layouts" in layout_obj and isinstance(layout_obj["layouts"], (list, dict)):
        _index_layout_bounds(layout_obj["layouts"], out)
    if "capture_layout" in layout_obj and isinstance(layout_obj["capture_layout"], (list, dict)):
        _index_layout_bounds(layout_obj["capture_layout"], out)
    if "layout" in layout_obj and isinstance(layout_obj["layout"], (list, dict)):
        _index_layout_bounds(layout_obj["layout"], out)

    nid = layout_obj.get("id") or layout_obj.get("node_id")
    b = layout_obj.get("bounds") or layout_obj.get("absoluteBoundingBox") or layout_obj.get("rect")
    if not isinstance(b, dict) and layout_obj.get("x") is not None and layout_obj.get("y") is not None:
        b = layout_obj
    if nid and isinstance(b, dict) and b.get("x") is not None and b.get("y") is not None:
        w = b.get("width")
        h = b.get("height")
        if w is not None and h is not None:
            try:
                out[str(nid)] = DesignBox(float(b["x"]), float(b["y"]), float(w), float(h))
            except (TypeError, ValueError):
                pass
    for ch in layout_obj.get("children") or []:
        _index_layout_bounds(ch, out)


def _extract_node_box(
    raw: dict[str, Any],
    *,
    parent_abs: tuple[float, float] | None,
    bounds_by_id: dict[str, DesignBox],
) -> DesignBox | None:
    nid = str(raw.get("id") or "")
    if nid and nid in bounds_by_id:
        return bounds_by_id[nid]

    for key in ("absoluteBoundingBox", "absoluteRenderBounds", "bounds", "rect"):
        b = raw.get(key)
        if isinstance(b, dict):
            rx, ry, rw, rh = b.get("x"), b.get("y"), b.get("width"), b.get("height")
            if all(isinstance(v, (int, float)) for v in (rx, ry, rw, rh)):
                return DesignBox(float(rx), float(ry), float(rw), float(rh))

    rx = raw.get("x")
    ry = raw.get("y")
    rw = raw.get("width")
    rh = raw.get("height")
    if all(isinstance(v, (int, float)) for v in (rx, ry, rw, rh)):
        ox, oy = parent_abs if parent_abs is not None else (0.0, 0.0)
        return DesignBox(float(ox + float(rx)), float(oy + float(ry)), float(rw), float(rh))
    return None


def _inspect_paints(
    paints: Any,
    *,
    backdrop_hex: str | None = None,
) -> tuple[str | None, bool, bool]:
    """Return `(resolved_hex, has_gradient, has_image_fill)` for a vector paint array."""
    if not isinstance(paints, list):
        return None, False, False
    resolved: str | None = None
    has_gradient = False
    has_image = False
    for p in paints:
        if not isinstance(p, dict) or p.get("visible") is False:
            continue
        ptype = str(p.get("type") or "").upper()
        if "IMAGE" in ptype or p.get("imageRef") or p.get("imageHash"):
            has_image = True
            continue
        if "GRADIENT" in ptype or isinstance(p.get("gradientStops"), list):
            has_gradient = True
        col, alpha = extract_color_with_alpha(p)
        if col:
            if alpha < 0.99 and backdrop_hex:
                col = blend_hex_over(col, alpha, backdrop_hex)
            if resolved is None:
                resolved = col
            continue
        stops = p.get("gradientStops")
        if isinstance(stops, list) and stops:
            has_gradient = True
            col, alpha = extract_color_with_alpha(stops[0])
            if col:
                if alpha < 0.99 and backdrop_hex:
                    col = blend_hex_over(col, alpha, backdrop_hex)
                if resolved is None:
                    resolved = col
    return resolved, has_gradient, has_image


def _first_paint_color(paints: Any, *, backdrop_hex: str | None = None) -> str | None:
    col, _, _ = _inspect_paints(paints, backdrop_hex=backdrop_hex)
    return col


def _extract_border_style(raw: dict[str, Any], stroke_weight: float) -> str | None:
    dashes = raw.get("dashPattern")
    if dashes is None:
        dashes = raw.get("strokeDashes")
    if not isinstance(dashes, list) or not dashes:
        return None
    nums = [float(d) for d in dashes if isinstance(d, (int, float)) and float(d) > 0.0]
    if not nums:
        return None
    if nums[0] <= max(2.0, stroke_weight * 1.2):
        return "dotted"
    if len(nums) >= 6 and len({round(v, 1) for v in nums[::2]}) >= 2:
        return "dash_dot_dot"
    if len(nums) >= 4 and len({round(v, 1) for v in nums[::2]}) >= 2:
        return "dash_dot"
    return "dashed"


def _extract_border_sides(
    raw: dict[str, Any],
    strokes_color: str | None,
) -> tuple[int, int, int, int] | None:
    if not strokes_color:
        return None
    ind = raw.get("individualStrokeWeights")
    if isinstance(ind, dict):
        vals = [ind.get("top"), ind.get("right"), ind.get("bottom"), ind.get("left")]
    else:
        vals = [
            raw.get("strokeTopWeight"),
            raw.get("strokeRightWeight"),
            raw.get("strokeBottomWeight"),
            raw.get("strokeLeftWeight"),
        ]
    if not any(isinstance(v, (int, float)) for v in vals):
        return None
    sides = tuple(
        max(0, int(round(float(v)))) if isinstance(v, (int, float)) else 0 for v in vals
    )
    if max(sides) <= 0 or len(set(sides)) <= 1:
        return None
    return (sides[0], sides[1], sides[2], sides[3])


def _extract_corner_radius(raw: dict[str, Any]) -> int | None:
    cr = raw.get("cornerRadius")
    if isinstance(cr, (int, float)):
        return max(0, int(round(cr)))
    if isinstance(cr, dict):
        vals = [float(v) for v in cr.values() if isinstance(v, (int, float))]
        if vals:
            return max(0, int(round(max(vals))))
    rcr = raw.get("rectangleCornerRadii")
    if isinstance(rcr, (list, tuple)):
        vals = [float(v) for v in rcr if isinstance(v, (int, float))]
        if vals:
            return max(0, int(round(max(vals))))
    indiv = [
        float(raw[k])
        for k in ("topLeftRadius", "topRightRadius", "bottomRightRadius", "bottomLeftRadius")
        if isinstance(raw.get(k), (int, float))
    ]
    if indiv:
        return max(0, int(round(max(indiv))))
    return None


def _extract_horizontal_padding(raw: dict[str, Any]) -> tuple[int | None, int | None]:
    """Extract positive horizontal padding from `paddingLeft`/`paddingRight` or `padding` dict."""
    pad_l_raw = raw.get("paddingLeft")
    pad_r_raw = raw.get("paddingRight")
    if pad_l_raw is None or pad_r_raw is None:
        pad_obj = raw.get("padding")
        if isinstance(pad_obj, dict):
            if pad_l_raw is None:
                pad_l_raw = pad_obj.get("left")
            if pad_r_raw is None:
                pad_r_raw = pad_obj.get("right")
        elif isinstance(pad_obj, (int, float)):
            if pad_l_raw is None:
                pad_l_raw = pad_obj
            if pad_r_raw is None:
                pad_r_raw = pad_obj
    padding_left = (
        int(round(float(pad_l_raw)))
        if isinstance(pad_l_raw, (int, float)) and float(pad_l_raw) > 0.0
        else None
    )
    padding_right = (
        int(round(float(pad_r_raw)))
        if isinstance(pad_r_raw, (int, float)) and float(pad_r_raw) > 0.0
        else None
    )
    return padding_left, padding_right


def _extract_bold(raw: dict[str, Any]) -> bool | None:
    fw = raw.get("fontWeight")
    if isinstance(fw, (int, float)):
        return fw >= 600
    if isinstance(fw, str) and fw.isdigit():
        return int(fw) >= 600
    fn = raw.get("fontName")
    if isinstance(fn, dict):
        style = str(fn.get("style") or "").lower()
        if any(tok in style for tok in ("bold", "semibold", "heavy", "black", "medium")):
            return "medium" not in style or "bold" in style or "semibold" in style
        if "regular" in style or "normal" in style:
            return False
    style_obj = raw.get("style")
    if isinstance(style_obj, dict) and isinstance(style_obj.get("fontWeight"), (int, float)):
        return style_obj["fontWeight"] >= 600
    return None


def _extract_align(raw: dict[str, Any]) -> str | None:
    val = raw.get("textAlignHorizontal")
    if not val and isinstance(raw.get("style"), dict):
        val = raw["style"].get("textAlignHorizontal")
    if not val:
        return None
    s = str(val).strip().lower()
    if s in ("left", "center", "right"):
        return s
    return None


def _extract_font_size(raw: dict[str, Any]) -> int | None:
    fs = raw.get("fontSize")
    if not isinstance(fs, (int, float)) and isinstance(raw.get("style"), dict):
        fs = raw["style"].get("fontSize")
    if isinstance(fs, (int, float)) and fs > 0:
        return int(round(fs))
    return None


def _extract_interaction(raw: dict[str, Any], id_to_name: dict[str, str]) -> DesignInteraction | None:
    tid = raw.get("transitionNodeID")
    if tid:
        target = id_to_name.get(str(tid), str(tid))
        return DesignInteraction(trigger="press", action_type="navigate", target_page=target)

    reactions = raw.get("reactions")
    if isinstance(reactions, list):
        for r in reactions:
            if not isinstance(r, dict):
                continue
            trig_obj = r.get("trigger") or {}
            trig = "press"
            if isinstance(trig_obj, dict):
                tt = str(trig_obj.get("type") or "").upper()
                if "CLICK" in tt or "TAP" in tt:
                    trig = "click"
            act = r.get("action") or (r.get("actions")[0] if isinstance(r.get("actions"), list) and r.get("actions") else None)
            if isinstance(act, dict):
                nav = str(act.get("navigation") or act.get("type") or "").upper()
                if nav == "BACK":
                    return DesignInteraction(trigger=trig, action_type="navigate_back")
                dest = act.get("destinationId") or act.get("transitionNodeID") or act.get("target")
                if dest:
                    target = id_to_name.get(str(dest), str(dest))
                    action_type = "open_popup" if nav in ("OVERLAY", "OPEN_OVERLAY", "SHOW_POPUP") else "navigate"
                    return DesignInteraction(trigger=trig, action_type=action_type, target_page=target)
    return None


def _node_kind_from_raw(raw: dict[str, Any], box: DesignBox | None) -> str:
    raw_type = str(raw.get("type") or "").upper()
    if raw_type in ("FRAME", "INSTANCE", "COMPONENT", "COMPONENT_SET", "SECTION"):
        return "frame"
    if raw_type == "GROUP":
        return "group"
    if raw_type == "TEXT":
        return "text"
    if raw_type == "LINE":
        return "line"
    if raw_type == "ELLIPSE":
        return "ellipse"
    if raw_type == "VECTOR":
        rw = raw.get("width")
        rh = raw.get("height")
        if isinstance(rw, (int, float)) and isinstance(rh, (int, float)):
            if float(rw) <= 3.0 or float(rh) <= 3.0:
                return "line"
        elif box is not None and (box.width <= 3.0 or box.height <= 3.0):
            return "line"
        return "vector"
    if raw_type == "RECTANGLE":
        return "rect"
    return "unknown"


def _normalize_vector_tree(
    raw: dict[str, Any],
    *,
    parent_abs: tuple[float, float] | None,
    bounds_by_id: dict[str, DesignBox],
    id_to_name: dict[str, str],
    order_counter: list[int],
    ancestor_ids: tuple[str, ...] = (),
    parent_bg: str | None = None,
    extra_props_by_id: dict[str, dict[str, Any]] | None = None,
    styles_by_id: dict[str, dict[str, Any]] | None = None,
    ancestor_visible: bool = True,
    unresolved_autolayout: list[tuple[str, str]] | None = None,
    truncated_subtrees: list[tuple[str, str]] | None = None,
    stroke_stats: dict[str, int] | None = None,
    split_stats: dict[str, int] | None = None,
) -> list[DesignNode]:
    nid = str(raw.get("id") or f"vnode_{order_counter[0]}")
    name = str(raw.get("name") or nid)
    if extra_props_by_id and nid in extra_props_by_id:
        merged_raw = dict(raw)
        for pk, pv in extra_props_by_id[nid].items():
            cur = merged_raw.get(pk)
            should_fill = (
                pk not in merged_raw
                or cur is None
                or (isinstance(cur, list) and len(cur) == 0 and isinstance(pv, list) and len(pv) > 0)
                or (pk == "cornerRadius" and isinstance(cur, str) and isinstance(pv, (int, float)))
            )
            if should_fill:
                merged_raw[pk] = pv
        raw = merged_raw

    # Resolve shared styles (`fetch_styles` / Figma `styles`) when direct visual fields were omitted
    if styles_by_id:
        merged_style_raw: dict[str, Any] | None = None
        for sid_key, target_keys in (
            ("fillStyleId", ("fills",)),
            ("strokeStyleId", ("strokes",)),
            ("textStyleId", ("fontSize", "fontName", "fontWeight", "lineHeight", "letterSpacing")),
            ("effectStyleId", ("effects",)),
        ):
            sid = raw.get(sid_key)
            if not sid or str(sid) not in styles_by_id:
                continue
            st_def = styles_by_id[str(sid)]
            for tk in target_keys:
                if tk in st_def and st_def[tk] is not None:
                    cur = raw.get(tk) if merged_style_raw is None else merged_style_raw.get(tk)
                    if cur is None or (isinstance(cur, list) and len(cur) == 0):
                        if merged_style_raw is None:
                            merged_style_raw = dict(raw)
                        merged_style_raw[tk] = st_def[tk]
        if merged_style_raw is not None:
            raw = merged_style_raw

    node_visible = bool(raw.get("visible", True)) and not bool(raw.get("removed", False))
    effective_visible = ancestor_visible and node_visible
    box = _extract_node_box(raw, parent_abs=parent_abs, bounds_by_id=bounds_by_id)
    if effective_visible and box is None and unresolved_autolayout is not None:
        if any(isinstance(raw.get(k), str) for k in ("x", "y", "width", "height")):
            unresolved_autolayout.append((nid, name))
    kind = _node_kind_from_raw(raw, box)

    raw_fills = raw.get("fills") or raw.get("background")
    if kind == "text" and (not raw_fills) and raw.get("_dev_text_fills"):
        raw_fills = raw["_dev_text_fills"]
    fills_color, fill_has_grad, fill_has_img = _inspect_paints(
        raw_fills, backdrop_hex=parent_bg
    )
    effective_bg = fills_color if (kind != "text" and fills_color) else parent_bg
    strokes_color, stroke_has_grad, _ = _inspect_paints(raw.get("strokes"), backdrop_hex=effective_bg)
    if effective_visible and strokes_color is not None and stroke_stats is not None:
        stroke_stats["stroked"] += 1
        if any(k in raw for k in _STROKE_META_KEYS):
            stroke_stats["with_meta"] += 1
    stroke_weight = raw.get("strokeWeight")
    border_sides = _extract_border_sides(raw, strokes_color)
    border_width: int | None = None
    if border_sides is not None:
        border_width = max(border_sides)
    elif strokes_color is not None:
        if isinstance(stroke_weight, (int, float)):
            w_int = int(round(float(stroke_weight)))
            if w_int <= 0 and kind != "line":
                strokes_color = None
                border_width = 0
            else:
                border_width = max(1, w_int)
        else:
            border_width = 1
    border_style = _extract_border_style(
        raw, float(border_width if border_width is not None else (stroke_weight or 1.0))
    )

    padding_left, padding_right = _extract_horizontal_padding(raw)

    if kind in ("rect", "frame") and fill_has_img and not fills_color and not (raw.get("children") or []):
        kind = "image"

    text_val = raw.get("characters") if raw.get("characters") is not None else raw.get("text")
    text_str = str(text_val) if text_val is not None else None

    if kind == "text":
        text_color = fills_color
        bg_color = None
    else:
        text_color = None
        bg_color = fills_color

    if kind == "line" and border_width is None:
        border_width = max(1, int(round(min(box.width, box.height)))) if box is not None else 1

    effects = raw.get("effects")
    has_shadow = bool(
        isinstance(effects, list)
        and any(isinstance(e, dict) and e.get("visible", True) and "SHADOW" in str(e.get("type", "")).upper() for e in effects)
    )

    style = DesignStyle(
        bg_color=bg_color,
        color=text_color,
        border_color=strokes_color,
        border_width=border_width,
        border_style=border_style,
        border_sides=border_sides,
        border_radius=_extract_corner_radius(raw),
        padding_left=padding_left,
        padding_right=padding_right,
        font_size=_extract_font_size(raw),
        bold=_extract_bold(raw),
        align=_extract_align(raw),
        opacity=float(raw.get("opacity", 1.0)),
        has_shadow=has_shadow,
        has_gradient=fill_has_grad or stroke_has_grad,
        has_image_fill=fill_has_img,
    )

    raw_w = float(raw["width"]) if isinstance(raw.get("width"), (int, float)) else None
    raw_h = float(raw["height"]) if isinstance(raw.get("height"), (int, float)) else None
    raw_rot = float(raw["rotation"]) if isinstance(raw.get("rotation"), (int, float)) else 0.0

    paint_idx = order_counter[0]
    order_counter[0] += 1
    next_parent_abs = (box.x, box.y) if box is not None else None
    child_ancestors = ancestor_ids + (nid,)

    children_nodes: list[DesignNode] = []
    raw_children = raw.get("children")
    if isinstance(raw_children, str) and effective_visible and truncated_subtrees is not None:
        truncated_subtrees.append((nid, name))
    for ch in (raw_children if isinstance(raw_children, list) else []):
        if isinstance(ch, dict):
            children_nodes.extend(
                _normalize_vector_tree(
                    ch,
                    parent_abs=next_parent_abs,
                    bounds_by_id=bounds_by_id,
                    id_to_name=id_to_name,
                    order_counter=order_counter,
                    ancestor_ids=child_ancestors,
                    parent_bg=effective_bg,
                    extra_props_by_id=extra_props_by_id,
                    styles_by_id=styles_by_id,
                    ancestor_visible=effective_visible,
                    unresolved_autolayout=unresolved_autolayout,
                    truncated_subtrees=truncated_subtrees,
                    stroke_stats=stroke_stats,
                    split_stats=split_stats,
                )
            )

    node = DesignNode(
        node_id=nid,
        name=name,
        kind=kind,
        box=box,
        style=style,
        text=text_str,
        interaction=_extract_interaction(raw, id_to_name),
        children=children_nodes,
        visible=node_visible,
        paint_order=paint_idx,
        rotation=raw_rot,
        raw_width=raw_w,
        raw_height=raw_h,
        ancestor_ids=ancestor_ids,
    )
    return _split_multiline_text_node(node, raw, order_counter, split_stats)


def _find_title_in_nodes(nodes: list[DesignNode]) -> str | None:
    for n in nodes:
        nm = n.name.strip()
        if n.kind == "text" and n.text and any(k in nm for k in ("页名", "PageTitle", "页面标题")):
            return n.text.strip()
        found = _find_title_in_nodes(n.children)
        if found:
            return found
    return None


def _sanitize_key(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "_", (raw or "").strip()).strip("_")
    return cleaned or fallback


class VectorTreeImporter(BaseDesignImporter):
    """Generic Vector Scene-Graph importer supporting Ardot, Figma, MasterGo, and Sketch-like trees."""

    source_id: str = "vector_tree"

    def can_import(self, payload: Any) -> bool:
        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists():
                if p.is_dir():
                    return any(p.glob("*.json")) or any(p.glob("*.jsonl"))
                if p.suffix.lower() in (".json", ".jsonl"):
                    return True
            if isinstance(payload, str):
                s = payload.lstrip()
                if s.startswith("{") or s.startswith("["):
                    return True
            return False
        return isinstance(payload, (dict, list))

    def _load_layout_item(self, item: Any, bounds_by_id: dict[str, DesignBox]) -> None:
        if item is None:
            return
        if isinstance(item, list):
            for sub in item:
                if isinstance(sub, (str, Path)) and len(str(sub)) < 512:
                    sp = Path(str(sub))
                    if sp.exists():
                        self._load_layout_item(sp, bounds_by_id)
                        continue
                _index_layout_bounds(sub, bounds_by_id)
            return
        if isinstance(item, (str, Path)):
            lp = Path(str(item))
            if lp.exists():
                if lp.is_dir():
                    for lf in sorted(list(lp.glob("*.json")) + list(lp.glob("*.jsonl"))):
                        _index_layout_bounds(_parse_json_or_jsonl(lf.read_text(encoding="utf-8")), bounds_by_id)
                else:
                    _index_layout_bounds(_parse_json_or_jsonl(lp.read_text(encoding="utf-8")), bounds_by_id)
                return
            _index_layout_bounds(_parse_json_or_jsonl(str(item)), bounds_by_id)
            return
        _index_layout_bounds(item, bounds_by_id)

    def _load_extra_props_item(
        self,
        item: Any,
        out: dict[str, dict[str, Any]],
        styles_out: dict[str, dict[str, Any]],
        subtrees_out: dict[str, list[dict[str, Any]]],
    ) -> None:
        if item is None:
            return
        if isinstance(item, list):
            for sub in item:
                if isinstance(sub, (str, Path)) and len(str(sub)) < 512:
                    sp = Path(str(sub))
                    if sp.exists():
                        self._load_extra_props_item(sp, out, styles_out, subtrees_out)
                        continue
                _index_node_extra_props(sub, out)
                _index_styles_catalog(sub, styles_out)
                _index_full_subtrees(sub, subtrees_out)
            return
        if isinstance(item, (str, Path)):
            ep = Path(str(item))
            if ep.exists():
                if ep.is_dir():
                    for ef in sorted(list(ep.glob("*.json")) + list(ep.glob("*.jsonl"))):
                        parsed = _parse_json_or_jsonl(ef.read_text(encoding="utf-8"))
                        _index_node_extra_props(parsed, out)
                        _index_styles_catalog(parsed, styles_out)
                        _index_full_subtrees(parsed, subtrees_out)
                else:
                    parsed = _parse_json_or_jsonl(ep.read_text(encoding="utf-8"))
                    _index_node_extra_props(parsed, out)
                    _index_styles_catalog(parsed, styles_out)
                    _index_full_subtrees(parsed, subtrees_out)
                return
            parsed = _parse_json_or_jsonl(str(item))
            _index_node_extra_props(parsed, out)
            _index_styles_catalog(parsed, styles_out)
            _index_full_subtrees(parsed, subtrees_out)
            return
        _index_node_extra_props(item, out)
        _index_styles_catalog(item, styles_out)
        _index_full_subtrees(item, subtrees_out)

    def _load_raw_and_layout(
        self, payload: Any, options: ImportOptions
    ) -> tuple[
        Any,
        dict[str, DesignBox],
        dict[str, dict[str, Any]],
        dict[str, dict[str, Any]],
        dict[str, list[dict[str, Any]]],
        str,
    ]:
        bounds_by_id: dict[str, DesignBox] = {}
        extra_props_by_id: dict[str, dict[str, Any]] = {}
        styles_by_id: dict[str, dict[str, Any]] = {}
        subtrees_by_id: dict[str, list[dict[str, Any]]] = {}
        doc_title = "Vector Design"

        if options.layout_payload is not None:
            self._load_layout_item(options.layout_payload, bounds_by_id)
        for supp in (options.extra_props_payload, options.dev_css_payload, options.styles_payload):
            if supp is not None:
                self._load_extra_props_item(supp, extra_props_by_id, styles_by_id, subtrees_by_id)

        raw = payload
        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists():
                if p.is_dir():
                    jsonls = sorted(p.glob("*.jsonl"))
                    jsons = sorted(p.glob("*.json"))
                    for lf in jsons + jsonls:
                        stem_low = lf.stem.lower()
                        if "layout" in stem_low:
                            _index_layout_bounds(_parse_json_or_jsonl(lf.read_text(encoding="utf-8")), bounds_by_id)
                        elif _is_extra_props_stem(lf.stem):
                            parsed_supp = _parse_json_or_jsonl(lf.read_text(encoding="utf-8"))
                            _index_node_extra_props(parsed_supp, extra_props_by_id)
                            _index_styles_catalog(parsed_supp, styles_by_id)
                            _index_full_subtrees(parsed_supp, subtrees_by_id)
                    main_jsonls = [
                        jf
                        for jf in jsonls
                        if "layout" not in jf.stem.lower() and not _is_extra_props_stem(jf.stem)
                    ]
                    main_jsons = [
                        jf
                        for jf in jsons
                        if "layout" not in jf.stem.lower() and not _is_extra_props_stem(jf.stem)
                    ]
                    if main_jsonls:
                        batch_first = [jf for jf in main_jsonls if "batch_read" in jf.stem.lower()]
                        chosen_jsonl = batch_first[0] if batch_first else main_jsonls[0]
                        raw = _parse_json_or_jsonl(chosen_jsonl.read_text(encoding="utf-8"))
                        for other in main_jsonls:
                            if other != chosen_jsonl:
                                _index_full_subtrees(_parse_json_or_jsonl(other.read_text(encoding="utf-8")), subtrees_by_id)
                        doc_title = p.name
                    elif main_jsons:
                        batch_first = [jf for jf in main_jsons if "batch_read" in jf.stem.lower()]
                        chosen_json = batch_first[0] if batch_first else main_jsons[0]
                        raw = json.loads(chosen_json.read_text(encoding="utf-8"))
                        for other in main_jsons:
                            if other != chosen_json:
                                _index_full_subtrees(json.loads(other.read_text(encoding="utf-8")), subtrees_by_id)
                        doc_title = chosen_json.stem
                    elif jsonls:
                        raw = _parse_json_or_jsonl(jsonls[0].read_text(encoding="utf-8"))
                        doc_title = p.name
                    elif jsons:
                        raw = json.loads(jsons[0].read_text(encoding="utf-8"))
                        doc_title = jsons[0].stem
                    else:
                        raise FileNotFoundError(f"No .json or .jsonl design files found in {p}")
                else:
                    doc_title = p.stem
                    raw = _parse_json_or_jsonl(p.read_text(encoding="utf-8"))
            else:
                raw = _parse_json_or_jsonl(str(payload))

        if isinstance(raw, dict):
            _index_layout_bounds(raw, bounds_by_id)
            if any(k in raw for k in ("extra_props", "props", "style_props", "dev_css")):
                _index_node_extra_props(raw, extra_props_by_id)
                _index_full_subtrees(raw, subtrees_by_id)
            if "styles" in raw:
                _index_styles_catalog(raw, styles_by_id)
            doc_title = str(raw.get("name") or raw.get("title") or doc_title)

        return raw, bounds_by_id, extra_props_by_id, styles_by_id, subtrees_by_id, doc_title

    def _extract_top_level_nodes(self, raw: Any) -> list[dict[str, Any]]:
        if isinstance(raw, list):
            nodes: list[dict[str, Any]] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                if "_meta" in item or "_resolvedComponent" in item or "_propertyMap" in item:
                    continue
                itype = str(item.get("type") or "").upper()
                if itype in _CONTAINER_NODE_TYPES and isinstance(item.get("children"), list):
                    nodes.extend(self._extract_top_level_nodes(item["children"]))
                elif item.get("type"):
                    nodes.append(item)
                elif isinstance(item.get("children"), list):
                    nodes.extend(self._extract_top_level_nodes(item["children"]))
                elif any(k in item for k in ("batch_read", "nodes", "pages", "document", "data")):
                    nodes.extend(self._extract_top_level_nodes(item))
            return nodes

        if not isinstance(raw, dict):
            raise ValueError(f"Unsupported vector payload type: {type(raw).__name__}")

        if "batch_read" in raw:
            br = raw["batch_read"]
            if isinstance(br, str):
                br = _parse_json_or_jsonl(br)
            return self._extract_top_level_nodes(br)

        if "nodes" in raw and isinstance(raw["nodes"], list):
            return self._extract_top_level_nodes(raw["nodes"])

        if "pages" in raw and isinstance(raw["pages"], list):
            collected: list[dict[str, Any]] = []
            for pg in raw["pages"]:
                if isinstance(pg, dict) and isinstance(pg.get("children"), list):
                    collected.extend(ch for ch in pg["children"] if isinstance(ch, dict))
                elif isinstance(pg, dict) and pg.get("type"):
                    collected.append(pg)
            return collected

        if "document" in raw and isinstance(raw["document"], dict):
            doc = raw["document"]
            canvases = doc.get("children") or []
            collected = []
            for cv in canvases:
                if isinstance(cv, dict) and str(cv.get("type", "")).upper() in ("CANVAS", "PAGE"):
                    collected.extend(ch for ch in (cv.get("children") or []) if isinstance(ch, dict))
                elif isinstance(cv, dict):
                    collected.append(cv)
            return collected

        if str(raw.get("type") or "").upper() in _CONTAINER_NODE_TYPES and isinstance(raw.get("children"), list):
            return self._extract_top_level_nodes(raw["children"])

        if "data" in raw and isinstance(raw["data"], (list, dict)):
            return self._extract_top_level_nodes(raw["data"])

        if raw.get("type"):
            return [raw]

        raise ValueError("Could not find vector scene-graph nodes inside payload.")

    def parse(self, payload: Any, *, options: ImportOptions) -> DesignDocument:
        raw, bounds_by_id, extra_props_by_id, styles_by_id, subtrees_by_id, doc_title = (
            self._load_raw_and_layout(payload, options)
        )
        top_nodes_raw = self._extract_top_level_nodes(raw)
        if not top_nodes_raw:
            raise ValueError("Vector design contains zero top-level nodes.")

        if subtrees_by_id:
            top_nodes_raw = [
                _stitch_truncated_subtrees(item, subtrees_by_id) for item in top_nodes_raw
            ]

        # Build ID -> name index for cross-screen interactions
        id_to_name: dict[str, str] = {}
        for item in top_nodes_raw:
            if item.get("id") and item.get("name"):
                id_to_name[str(item["id"])] = str(item["name"])

        counter = [0]
        unresolved_autolayout: list[tuple[str, str]] = []
        truncated_subtrees: list[tuple[str, str]] = []
        stroke_stats = {"stroked": 0, "with_meta": 0}
        split_stats = {"multiline_text_splits": 0}
        top_nodes: list[DesignNode] = []
        for item in top_nodes_raw:
            top_nodes.extend(
                _normalize_vector_tree(
                    item,
                    parent_abs=None,
                    bounds_by_id=bounds_by_id,
                    id_to_name=id_to_name,
                    order_counter=counter,
                    extra_props_by_id=extra_props_by_id,
                    styles_by_id=styles_by_id,
                    unresolved_autolayout=unresolved_autolayout,
                    truncated_subtrees=truncated_subtrees,
                    stroke_stats=stroke_stats,
                    split_stats=split_stats,
                )
            )

        if truncated_subtrees:
            sample = ", ".join(f"{nid} ({name})" for nid, name in truncated_subtrees[:5])
            more = (
                f" (+{len(truncated_subtrees) - 5} more)"
                if len(truncated_subtrees) > 5
                else ""
            )
            raise ValueError(
                f"Truncated subtrees on {len(truncated_subtrees)} visible node(s): "
                f"{sample}{more} (children='...'). "
                "Re-run batch_read with readDepth=-1 (or fetch those nodeIds separately and pass via extra_props) "
                "so deep widgets and text are not silently dropped."
            )

        if unresolved_autolayout:
            sample = ", ".join(f"{nid} ({name})" for nid, name in unresolved_autolayout[:5])
            more = (
                f" (+{len(unresolved_autolayout) - 5} more)"
                if len(unresolved_autolayout) > 5
                else ""
            )
            raise ValueError(
                f"Unresolved Auto Layout bounds on {len(unresolved_autolayout)} visible node(s): "
                f"{sample}{more} (loaded {len(bounds_by_id)} capture_layout bound(s)). "
                "Pass Ardot capture_layout(problemsOnly=false) JSON/JSONL via --layout / layout "
                "(or place *layout*.json/*.jsonl in the import directory) so coordinates are not silently dropped."
            )

        # Group sibling overlay frames onto their enclosing root screen box
        with_box = [n for n in top_nodes if n.box is not None and n.visible]
        if not with_box:
            raise ValueError("No top-level nodes with valid bounding boxes found.")

        max_area = max(n.box.area for n in with_box if n.box is not None)
        roots: list[DesignNode] = []
        overlays: list[DesignNode] = []
        for n in top_nodes:
            if not n.visible:
                continue
            b = n.box
            enclosed_by_larger = bool(
                b is not None
                and any(
                    other is not n
                    and other.box is not None
                    and other.box.area > b.area + 100.0
                    and other.box.contains(b, tol=6.0)
                    for other in with_box
                )
            )
            is_root = bool(
                b is not None
                and not enclosed_by_larger
                and b.area >= max(200.0 * 150.0, max_area * 0.45)
            )
            if is_root:
                roots.append(n)
            else:
                overlays.append(n)

        if not roots:
            roots = [top_nodes[0]]
            overlays = top_nodes[1:]

        grouped: dict[int, list[DesignNode]] = {idx: [r] for idx, r in enumerate(roots)}
        for ov in overlays:
            ob = ov.box
            placed = False
            if ob is not None:
                ocx = ob.x + ob.width / 2.0
                ocy = ob.y + ob.height / 2.0
                for idx, r in enumerate(roots):
                    rb = r.box
                    if rb is not None and (rb.x - 4 <= ocx <= rb.right + 4 and rb.y - 4 <= ocy <= rb.bottom + 4):
                        grouped[idx].append(ov)
                        placed = True
                        break
            if not placed:
                roots.append(ov)
                grouped[len(roots) - 1] = [ov]

        # Sort screens top-to-bottom / left-to-right only when there are multiple screens
        page_entries: list[tuple[tuple[float, float], DesignPage]] = []
        for idx, r in enumerate(roots):
            group_nodes = sorted(grouped[idx], key=lambda n: n.paint_order)
            rb = r.box or DesignBox(0.0, 0.0, options.target_width, options.target_height)
            inferred_title = _find_title_in_nodes(group_nodes) or r.name or f"Screen_{idx + 1}"
            page = DesignPage(
                page_key=_sanitize_key(inferred_title, f"screen_{idx + 1}"),
                page_name=inferred_title,
                width=rb.width,
                height=rb.height,
                bg_color=r.style.bg_color,
                origin_x=rb.x,
                origin_y=rb.y,
                nodes=group_nodes,
                source_meta={"root_node_id": r.node_id, "grouped_top_nodes": len(group_nodes)},
            )
            page_entries.append(((round(rb.y / 100.0), rb.x), page))

        if len(page_entries) > 1:
            page_entries.sort(key=lambda pair: pair[0])

        pages = [pg for _, pg in page_entries]
        doc_tokens: dict[str, Any] = {
            "multiline_text_splits": split_stats["multiline_text_splits"]
        }
        if stroke_stats["stroked"] > 0 and stroke_stats["with_meta"] == 0:
            doc_tokens["extract_warnings"] = [
                f"All {stroke_stats['stroked']} stroked node(s) lack strokeWeight/dashPattern metadata "
                "(default Ardot batch_read omits them). Pass a supplementary "
                "batch_read(properties=['dashPattern','strokeWeight','strokeTopWeight',"
                "'strokeRightWeight','strokeBottomWeight','strokeLeftWeight']) payload via "
                "--extra-props / extra_props (or *props*.jsonl in directory) to preserve dashed borders and stroke widths."
            ]
        return DesignDocument(source_tool=self.source_id, title=doc_title, pages=pages, tokens=doc_tokens)


class ArdotImporter(VectorTreeImporter):
    """Tencent Ardot importer (handles `batch_read` JSON/JSONL + `capture_layout` + Auto Layout)."""

    source_id: str = "ardot"

    def can_import(self, payload: Any) -> bool:
        if isinstance(payload, (str, Path)):
            s = str(payload)
            p = Path(s)
            if p.exists():
                if p.suffix.lower() == ".jsonl":
                    return True
                if p.is_dir():
                    if any(p.glob("*.jsonl")):
                        return True
                    for jf in sorted(p.glob("*.json"))[:5]:
                        try:
                            txt = jf.read_text(encoding="utf-8")[:4000]
                            if any(tok in txt for tok in ('"fill_container"', '"hug_contents"', '"batch_read"', '"capture_layout"', '"ardot')):
                                return True
                        except Exception:
                            continue
                    return False
                if p.suffix.lower() == ".json":
                    try:
                        txt = p.read_text(encoding="utf-8")[:4000]
                        return any(tok in txt for tok in ('"fill_container"', '"hug_contents"', '"batch_read"', '"capture_layout"', '"ardot'))
                    except Exception:
                        return False
                return False
            return _is_jsonl_text(s) or any(tok in s for tok in ('"fill_container"', '"hug_contents"', '"batch_read"', '"capture_layout"'))
        if isinstance(payload, dict):
            return "batch_read" in payload or "capture_layout" in payload or "ardotSchema" in payload
        if isinstance(payload, list):
            for item in payload[:5]:
                if isinstance(item, dict) and (
                    "_meta" in item
                    or str(item.get("type") or "").upper() == "PAGE"
                    or any(item.get(k) in ("fill_container", "hug_contents", "auto") for k in ("x", "y", "width", "height"))
                ):
                    return True
            return False
        return False


class FigmaImporter(VectorTreeImporter):
    """Figma REST / MCP scene-graph importer."""

    source_id: str = "figma"

    def can_import(self, payload: Any) -> bool:
        if isinstance(payload, dict):
            return "document" in payload or ("schemaVersion" in payload and "nodes" in payload)
        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists() and p.is_file() and p.suffix.lower() == ".json":
                try:
                    txt = p.read_text(encoding="utf-8")[:4000]
                    return '"document"' in txt and '"CANVAS"' in txt
                except Exception:
                    return False
        return False
