"""HTML / CSS / Tailwind & Google Stitch importer backed by headless Edge/Chrome DOM extraction."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
from typing import Any
import zipfile

from ..base import BaseDesignImporter
from ..dom_collector import (
    collect_html_dom_static,
    collect_html_dom_via_browser,
    find_browser_executable,
)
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
    normalize_color_to_hex,
    parse_css_box_shadow_ring,
)


_BUTTON_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:[a-z]{0,4}btn|button)(?:$|[\s_-])", re.I)
_PURE_NUMERIC_INPUT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def _looks_like_html(text: str) -> bool:
    low = (text or "").lstrip().lower()
    return low.startswith("<!doctype") or low.startswith("<html") or "<body" in low or "<div" in low


def _parse_font_weight_bold(val: Any) -> bool | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return val >= 600
    s = str(val).strip().lower()
    if s in ("bold", "bolder"):
        return True
    if s in ("normal", "lighter"):
        return False
    if s.isdigit():
        return int(s) >= 600
    return None


def _parse_align(val: Any) -> str | None:
    if not val:
        return None
    s = str(val).strip().lower()
    if s in ("left", "start"):
        return "left"
    if s in ("center",):
        return "center"
    if s in ("right", "end"):
        return "right"
    return None


def _resolve_blended_color(val: Any, backdrop_hex: str | None) -> str | None:
    col, alpha = extract_color_with_alpha(val)
    if not col or alpha <= 0.0:
        return None
    if alpha < 0.99 and backdrop_hex:
        return blend_hex_over(col, alpha, backdrop_hex)
    return col


_LOCAL_IMG_EXTS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".gif", ".svg"})


def _resolve_local_image_src(raw_src: str, base_dir: Path | None) -> str | None:
    s = (raw_src or "").strip()
    if not s or s.startswith(("http://", "https://", "data:", "//")):
        return None
    clean = s.split("?", 1)[0].split("#", 1)[0]
    p = Path(clean)
    if not p.is_absolute() and base_dir is not None:
        p = (base_dir / p).resolve()
    else:
        p = p.resolve()
    if p.is_file() and p.suffix.lower() in _LOCAL_IMG_EXTS:
        return str(p)
    return None


def _dom_record_to_node(
    rec: dict[str, Any],
    *,
    backdrop_hex: str | None = None,
    base_dir: Path | None = None,
) -> tuple[DesignNode, str | None]:
    tag = str(rec.get("tag") or "div").lower()
    role = str(rec.get("role") or "").lower()
    input_type = str(rec.get("input_type") or "").lower()
    attrs = dict(rec.get("attrs") or {})
    r = rec.get("rect") or {}
    box = DesignBox(
        float(r.get("x", 0.0)),
        float(r.get("y", 0.0)),
        float(r.get("width", 0.0)),
        float(r.get("height", 0.0)),
    )
    st = rec.get("style") or {}
    bg_hex = _resolve_blended_color(st.get("bg"), backdrop_hex)
    has_gradient = bool(st.get("hasGradient", False))
    if bg_hex is None:
        grad_src = st.get("bgImage") or st.get("bg")
        grad_col, grad_alpha = extract_first_gradient_color(grad_src)
        if grad_col and grad_alpha > 0.0:
            has_gradient = True
            bg_hex = blend_hex_over(grad_col, grad_alpha, backdrop_hex) if (grad_alpha < 0.99 and backdrop_hex) else grad_col
    effective_bg = bg_hex or backdrop_hex

    fg_hex = _resolve_blended_color(st.get("color"), effective_bg)
    border_hex = _resolve_blended_color(st.get("borderColor"), effective_bg)
    border_w = int(st.get("borderWidth") or 0)
    raw_sides = st.get("borderSides")
    border_sides: tuple[int, int, int, int] | None = None
    if isinstance(raw_sides, (list, tuple)) and len(raw_sides) == 4:
        s4 = tuple(max(0, int(v)) for v in raw_sides)
        if max(s4) > 0 and len(set(s4)) > 1:
            border_sides = (s4[0], s4[1], s4[2], s4[3])
            border_w = max(s4)
    if border_hex is None or border_w <= 0:
        border_w = 0
        border_hex = None
        border_sides = None
    if border_w == 0 and st.get("boxShadow"):
        ring_w, ring_col, ring_alpha = parse_css_box_shadow_ring(st.get("boxShadow"))
        if ring_w and ring_col and ring_alpha > 0.0:
            border_w = ring_w
            border_hex = (
                blend_hex_over(ring_col, ring_alpha, effective_bg)
                if (ring_alpha < 0.99 and effective_bg)
                else ring_col
            )
    raw_bstyle = str(st.get("borderStyle") or "").strip().lower()
    border_style = raw_bstyle if raw_bstyle in ("dashed", "dotted") else None
    pad_l_val = int(st.get("paddingLeft") or 0)
    pad_r_val = int(st.get("paddingRight") or 0)

    hmi_type = (attrs.get("data-hmi-type") or "").strip().lower()
    text_val: str | None = rec.get("direct_text") or None
    val_attr: str | None = rec.get("value") or rec.get("placeholder") or None
    fill_color_hex: str | None = None

    if hmi_type in ("button", "bit_button", "word_button") or tag == "button" or role == "button":
        kind = "button"
        if not text_val:
            text_val = rec.get("full_text") or val_attr or None
    elif tag == "a" and rec.get("href"):
        kind = "button"
        if not text_val:
            text_val = rec.get("full_text") or None
    elif tag == "input":
        text_val = val_attr or text_val
        is_num_val = bool(text_val and _PURE_NUMERIC_INPUT_RE.match(str(text_val).strip()))
        kind = (
            "input_number"
            if (
                input_type in ("number", "range")
                or hmi_type == "number_field"
                or (
                    is_num_val
                    and hmi_type != "string_field"
                    and input_type not in ("password", "email", "url", "search")
                )
            )
            else "input_text"
        )
    elif tag == "progress" or role == "progressbar" or hmi_type in ("progress_bar", "bar"):
        kind = "progress"
        fill_color_hex = normalize_color_to_hex(st.get("accentColor"))
        for attr_k, dst_k in (("value", "data-hmi-value"), ("min", "data-hmi-min"), ("max", "data-hmi-max")):
            raw_v = val_attr if attr_k == "value" else attrs.get(attr_k)
            if raw_v and dst_k not in attrs:
                try:
                    float(str(raw_v).strip())
                    attrs[dst_k] = str(raw_v).strip()
                except ValueError:
                    pass
    elif tag == "hr":
        kind = "line"
        if border_w <= 0:
            border_w = 1
    elif tag == "img" or tag == "svg":
        kind = "image"
        if tag == "img" and attrs.get("src"):
            resolved_img = _resolve_local_image_src(str(attrs["src"]), base_dir)
            if resolved_img is not None:
                attrs["data-hmi-image-src"] = resolved_img
    elif tag in ("span", "p", "h1", "h2", "h3", "h4", "h5", "h6", "label", "strong", "b", "small") and not bg_hex and border_w == 0:
        kind = "text"
        if not text_val:
            text_val = rec.get("full_text") or None
    elif int(rec.get("child_count", 0)) == 0 and (rec.get("full_text") or text_val):
        resolved_txt = text_val or rec.get("full_text") or ""
        class_str = str(rec.get("class_name") or "")
        cursor_str = str(st.get("cursor") or "").strip().lower()
        is_styled_box = bool(bg_hex or border_w > 0)
        if (
            is_styled_box
            and len(resolved_txt) <= 24
            and (cursor_str == "pointer" or bool(_BUTTON_CLASS_RE.search(class_str)))
        ):
            kind = "button"
        else:
            kind = "text"
        if not text_val:
            text_val = rec.get("full_text") or None
    else:
        kind = "frame"

    interaction: DesignInteraction | None = None
    nav_target = attrs.get("data-hmi-nav") or ""
    popup_target = attrs.get("data-hmi-popup") or ""
    href = str(rec.get("href") or attrs.get("href") or "").strip()
    if popup_target:
        interaction = DesignInteraction(trigger="press", action_type="open_popup", target_page=popup_target)
    elif nav_target:
        if nav_target.lower() in ("back", "__back__", "prev", "previous"):
            interaction = DesignInteraction(trigger="press", action_type="navigate_back")
        else:
            interaction = DesignInteraction(trigger="press", action_type="navigate", target_page=nav_target)
    elif href and not href.startswith("http"):
        cleaned_href = href.lstrip("#").removesuffix(".html").removesuffix(".htm")
        if cleaned_href:
            interaction = DesignInteraction(trigger="press", action_type="navigate", target_page=cleaned_href)

    node_name = (
        rec.get("id_attr")
        or rec.get("name")
        or (text_val[:24] if text_val else "")
        or rec.get("node_id")
        or tag
    )

    return DesignNode(
        node_id=str(rec.get("node_id") or f"dom_{rec.get('paint_order', 0)}"),
        name=str(node_name),
        kind=kind,
        box=box,
        style=DesignStyle(
            bg_color=bg_hex,
            color=fg_hex,
            border_color=border_hex,
            border_width=border_w if border_w > 0 else (0 if bg_hex else None),
            border_style=border_style,
            border_sides=border_sides,
            border_radius=int(st.get("borderRadius") or 0),
            padding_left=pad_l_val if pad_l_val > 0 else None,
            padding_right=pad_r_val if pad_r_val > 0 else None,
            fill_color=fill_color_hex,
            font_size=int(st.get("fontSize")) if st.get("fontSize") else None,
            bold=_parse_font_weight_bold(st.get("fontWeight")),
            align=_parse_align(st.get("textAlign")),
            opacity=float(st.get("opacity", 1.0)),
            has_shadow=bool(st.get("hasShadow", False)),
            has_gradient=has_gradient,
        ),
        text=text_val,
        value=val_attr,
        tag_name=tag,
        role=role or None,
        attrs=attrs,
        interaction=interaction,
        children=[],
        visible=True,
        paint_order=int(rec.get("paint_order", 0)),
    ), effective_bg


def _page_from_dom_dict(
    dom: dict[str, Any],
    *,
    page_key: str,
    page_name: str | None = None,
    base_dir: Path | None = None,
) -> DesignPage:
    bg = normalize_color_to_hex(dom.get("bg_color"))
    root_backdrop = bg or "#FFFFFF"
    backdrop_stack: list[tuple[int, str]] = [(0, root_backdrop)]
    nodes: list[DesignNode] = []
    for rec in dom.get("nodes") or []:
        depth = int(rec.get("depth") or 1)
        while len(backdrop_stack) > 1 and backdrop_stack[-1][0] >= depth:
            backdrop_stack.pop()
        parent_bg = backdrop_stack[-1][1]
        node, eff_bg = _dom_record_to_node(rec, backdrop_hex=parent_bg, base_dir=base_dir)
        nodes.append(node)
        backdrop_stack.append((depth, eff_bg or parent_bg))
    w = float(dom.get("width") or 1024.0)
    h = float(dom.get("height") or 768.0)

    # If the root HTML wrapper defines an explicit fixed canvas container, adopt its exact box
    if nodes and nodes[0].tag_name in ("main", "section", "div") and nodes[0].box is not None:
        nb = nodes[0].box
        if nb.x == 0 and nb.y == 0 and nb.width >= 300 and nb.height >= 200:
            if abs(nb.width - w) > 2 or abs(nb.height - h) > 2:
                # Only treat as explicit canvas if HTML explicitly wrapped a fixed-size frame smaller/different than viewport
                if nb.width < w or nb.height < h:
                    w, h = nb.width, nb.height

    return DesignPage(
        page_key=re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "_", page_key).strip("_") or "html_screen",
        page_name=page_name or str(dom.get("title") or page_key),
        width=w,
        height=h,
        bg_color=bg,
        origin_x=0.0,
        origin_y=0.0,
        nodes=nodes,
        source_meta={"collector": dom.get("collector", "unknown")},
    )


class HtmlDomImporter(BaseDesignImporter):
    """Generic HTML/CSS importer using Headless Edge/Chrome (with stdlib static fallback)."""

    source_id: str = "html"

    def can_import(self, payload: Any) -> bool:
        if isinstance(payload, (str, Path)):
            s = str(payload)
            p = Path(s)
            if p.exists():
                if p.is_file() and p.suffix.lower() in (".html", ".htm"):
                    return True
                if p.is_dir() and (any(p.glob("*.html")) or any(p.glob("*.htm"))):
                    return True
                return False
            return _looks_like_html(s)
        return False

    def _collect_single_html(
        self,
        *,
        html_content: str | None = None,
        html_path: Path | None = None,
        base_dir: Path | None = None,
        options: ImportOptions,
    ) -> dict[str, Any]:
        vw = int(round(options.target_width))
        vh = int(round(options.target_height))
        if options.use_browser and find_browser_executable(options.browser_path) is not None:
            return collect_html_dom_via_browser(
                html_content,
                html_path=html_path,
                base_dir=base_dir,
                viewport_width=vw,
                viewport_height=vh,
                browser_path=options.browser_path,
            )
        raw_html = html_content if html_content is not None else html_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
        return collect_html_dom_static(raw_html, viewport_width=vw, viewport_height=vh)

    def parse(self, payload: Any, *, options: ImportOptions) -> DesignDocument:
        pages: list[DesignPage] = []
        doc_title = "HTML Design"

        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists() and p.is_dir():
                html_files = sorted(list(p.glob("*.html")) + list(p.glob("*.htm")))
                if not html_files:
                    raise FileNotFoundError(f"No .html files found in {p}")
                doc_title = p.name
                for idx, hf in enumerate(html_files, start=1):
                    dom = self._collect_single_html(html_path=hf, base_dir=p, options=options)
                    pages.append(_page_from_dom_dict(dom, page_key=hf.stem or f"page_{idx}", page_name=str(dom.get("title") or hf.stem), base_dir=p))
            elif p.exists() and p.is_file():
                doc_title = p.stem
                dom = self._collect_single_html(html_path=p, base_dir=p.parent, options=options)
                pages.append(_page_from_dom_dict(dom, page_key=p.stem, page_name=str(dom.get("title") or p.stem), base_dir=p.parent))
            else:
                dom = self._collect_single_html(html_content=str(payload), options=options)
                doc_title = str(dom.get("title") or doc_title)
                pages.append(_page_from_dom_dict(dom, page_key="screen_1", page_name=doc_title))
        else:
            raise ValueError(f"Unsupported HTML payload type: {type(payload).__name__}")

        return DesignDocument(source_tool=self.source_id, title=doc_title, pages=pages)


class StitchHtmlImporter(HtmlDomImporter):
    """Google Stitch importer supporting HTML/Tailwind bundles, `.zip` exports, and `get_screen` JSON."""

    source_id: str = "stitch"

    def can_import(self, payload: Any) -> bool:
        if isinstance(payload, dict):
            return any(k in payload for k in ("htmlCode", "html", "screens"))
        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists() and p.is_file() and p.suffix.lower() == ".zip":
                return True
            if isinstance(payload, str) and payload.lstrip().startswith("{"):
                return '"htmlCode"' in payload or '"screens"' in payload
        return False

    def parse(self, payload: Any, *, options: ImportOptions) -> DesignDocument:
        if isinstance(payload, str) and payload.lstrip().startswith("{"):
            payload = json.loads(payload)

        if isinstance(payload, dict):
            # Stitch MCP `get_screen` payload or `{screens: [...]}` bundle
            raw_screens = payload.get("screens") if isinstance(payload.get("screens"), list) else [payload]
            pages: list[DesignPage] = []
            for idx, item in enumerate(raw_screens, start=1):
                if not isinstance(item, dict):
                    continue
                sw = float(item.get("width") or options.target_width)
                sh = float(item.get("height") or options.target_height)
                sub_opts = ImportOptions(
                    source=options.source,
                    target_width=sw,
                    target_height=sh,
                    fit_mode=options.fit_mode,
                    use_browser=options.use_browser,
                    browser_path=options.browser_path,
                )
                html_code = item.get("html") or item.get("html_content") or item.get("code")
                html_path: Path | None = None
                if html_code is None and isinstance(item.get("htmlCode"), str):
                    cand = Path(item["htmlCode"])
                    if cand.exists():
                        html_path = cand
                    else:
                        html_code = item["htmlCode"]
                elif html_code is None and isinstance(item.get("htmlCode"), dict):
                    hc = item["htmlCode"]
                    if hc.get("content"):
                        html_code = str(hc["content"])
                    elif hc.get("localPath"):
                        html_path = Path(str(hc["localPath"]))
                    elif hc.get("downloadUrl"):
                        raise ValueError(
                            "Stitch payload contains a remote `htmlCode.downloadUrl` without local content; "
                            "download the HTML first or pass `html` / local path."
                        )
                if html_code is None and html_path is None:
                    raise ValueError(f"Stitch screen entry #{idx} does not contain HTML content.")
                dom = self._collect_single_html(html_content=html_code, html_path=html_path, options=sub_opts)
                dom["width"] = sw
                dom["height"] = sh
                pname = str(item.get("title") or item.get("name") or dom.get("title") or f"stitch_{idx}")
                pkey = str(item.get("screen_key") or item.get("id") or f"stitch_{idx}")
                pages.append(_page_from_dom_dict(dom, page_key=pkey, page_name=pname))
            doc_tokens: dict[str, Any] = {}
            for tk in ("designSystem", "theme", "tokens"):
                if isinstance(payload.get(tk), dict):
                    doc_tokens[tk] = payload[tk]
            return DesignDocument(
                source_tool=self.source_id,
                title=str(payload.get("title") or "Stitch Project"),
                pages=pages,
                tokens=doc_tokens,
            )

        if isinstance(payload, (str, Path)):
            p = Path(str(payload))
            if p.exists() and p.is_file() and p.suffix.lower() == ".zip":
                with tempfile.TemporaryDirectory(prefix="itpeasy_stitch_zip_") as tmp:
                    tmp_path = Path(tmp)
                    with zipfile.ZipFile(p, "r") as zf:
                        zf.extractall(tmp_path)
                    html_files = sorted(list(tmp_path.rglob("*.html")) + list(tmp_path.rglob("*.htm")))
                    if not html_files:
                        raise FileNotFoundError(f"No .html files found inside Stitch ZIP archive {p}")
                    pages = []
                    for idx, hf in enumerate(html_files, start=1):
                        dom = self._collect_single_html(html_path=hf, base_dir=hf.parent, options=options)
                        pages.append(
                            _page_from_dom_dict(
                                dom,
                                page_key=hf.stem or f"stitch_{idx}",
                                page_name=str(dom.get("title") or hf.stem),
                            )
                        )
                    return DesignDocument(source_tool=self.source_id, title=p.stem, pages=pages)

        doc = super().parse(payload, options=options)
        doc.source_tool = self.source_id
        return doc
