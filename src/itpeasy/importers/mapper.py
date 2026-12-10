"""Generic Design IR normalizer and deterministic Canonical HMI DSL mapper."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from typing import Any

from itpeasy.dsl.models import (
    ActionSpec,
    CanvasSpec,
    EventSpec,
    ProjectSpec,
    ScreenSpec,
    WidgetSpec,
)

from .base import CanvasSizeMismatchError
from .ir import (
    VALID_FIT_MODES,
    DesignBox,
    DesignDocument,
    DesignInteraction,
    DesignNode,
    DesignPage,
    DesignStyle,
    ImportOptions,
    ImportReport,
)

BUTTON_KEYWORDS = (
    "按钮",
    "页签",
    "选项",
    "选择",
    "开关",
    "切换",
    "加号",
    "减号",
    "步进",
    "button",
    "btn",
    "tab",
    "nav",
    "option",
    "choice",
    "toggle",
    "switch",
    "stepper",
    "plus",
    "minus",
)
INPUT_KEYWORDS = (
    "输入",
    "设定",
    "设置值",
    "数值",
    "读数",
    "显示值",
    "实际值",
    "计算值",
    "计数",
    "input",
    "field",
    "editor",
    "setpoint",
    "readout",
    "numeric",
    "number",
    "value",
)
OUTPUT_READONLY_KEYWORDS = (
    "读数",
    "显示",
    "实际",
    "计算",
    "自动",
    "监控",
    "反馈",
    "ybox",
    "readout",
    "display",
    "actual",
    "calc",
    "monitor",
    "feedback",
    "output",
    "readonly",
)
STATIC_BADGE_KEYWORDS = (
    "状态胶囊",
    "状态标签",
    "角标",
    "徽标",
    "标记",
    "范围标签",
    "代码底",
    "序号",
    "步骤",
    "提示",
    "说明",
    "badge",
    "pill",
    "chip",
    "status",
    "hint",
    "tip",
    "code",
    "step",
    "index",
)
STEPPER_SYMBOLS: frozenset[str] = frozenset(
    {"+", "-", "−", "－", "＋", "×", "÷", "▲", "▼", "◀", "▶", "‹", "›", "«", "»"}
)
CLOCK_KEYWORDS = ("时钟", "日期时间", "clock", "datetime")
PROGRESS_KEYWORDS = ("进度", "progress", "loading", "loadbar", "负载条", "张力条")
INPUT_LIKE_FILLS = {"#FFFFFF", "#FBFDFF", "#F8FBFD", "#F7FBFE", "#F9FCFF"}

ANNOTATION_TYPE_RE = re.compile(r"\[hmi:([a-zA-Z0-9_]+)\]", re.IGNORECASE)
ANNOTATION_NAV_RE = re.compile(r"\[nav:([^\]]+)\]", re.IGNORECASE)
ANNOTATION_POPUP_RE = re.compile(r"\[popup:([^\]]+)\]", re.IGNORECASE)
ANNOTATION_TAG_RE = re.compile(r"\[tag:(\d+)\]", re.IGNORECASE)
NUMERIC_TEXT_RE = re.compile(r"^-?\d+(?:\.\d+)?(?:\s*[a-zA-Z/%°℃³]+)?$")
_STRICT_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_SHORT_BUTTON_NAME_RE = re.compile(r"^(?:加|减|增|降)(?:[_\-\s]*\d+)?$")
_SHORT_VALUE_NAME_RE = re.compile(r"^(?:值|数值|读数)(?:[_\-\s]*\d+)?$")
TIME_TEXT_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b|\b\d{2,4}[-/]\d{1,2}[-/]\d{1,4}\b")
_WEEKDAY_RE = re.compile(
    r"星期[一二三四五六日天]|周[一二三四五六日天]|\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b",
    re.IGNORECASE,
)
_PROGRESS_PCT_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*%\s*$")
_PROGRESS_RATIO_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*$")


def _has_button_name(raw_name: str) -> bool:
    low = (raw_name or "").strip().lower()
    if not low:
        return False
    if any(kw in low for kw in BUTTON_KEYWORDS):
        return True
    return any(_SHORT_BUTTON_NAME_RE.match(tok) for tok in re.split(r"[\s/·]+", low) if tok)


def _has_input_name(raw_name: str) -> bool:
    low = (raw_name or "").strip().lower()
    if not low:
        return False
    if any(kw in low for kw in INPUT_KEYWORDS):
        return True
    return any(_SHORT_VALUE_NAME_RE.match(tok) for tok in re.split(r"[\s/·]+", low) if tok)


def _has_static_badge_name(raw_name: str) -> bool:
    low = (raw_name or "").strip().lower()
    if not low:
        return False
    return any(kw in low for kw in STATIC_BADGE_KEYWORDS)


def _is_warm_yellow_readout_fill(bg_hex: str | None) -> bool:
    if not isinstance(bg_hex, str) or not bg_hex.startswith("#") or len(bg_hex) != 7:
        return False
    try:
        r = int(bg_hex[1:3], 16)
        g = int(bg_hex[3:5], 16)
        b = int(bg_hex[5:7], 16)
    except ValueError:
        return False
    return r >= 245 and g >= 230 and b <= 225 and (r - b) >= 20


def _is_readonly_numeric_style(name: str, bg_hex: str | None, attrs: dict[str, Any]) -> bool:
    explicit_mode = str(attrs.get("data-hmi-edit-mode") or "").strip().lower()
    if explicit_mode == "output":
        return True
    if explicit_mode in ("input", "inoutput"):
        return False
    low = (name or "").strip().lower()
    if any(kw in low for kw in ("输入", "input", "editor", "设定", "setpoint")):
        return False
    if any(kw in low for kw in OUTPUT_READONLY_KEYWORDS):
        return True
    return _is_warm_yellow_readout_fill(bg_hex)


def _mark_uncertain(
    node: DesignNode,
    *,
    reason: str,
    candidates: tuple[str, ...],
    recommended: str,
) -> None:
    """Mark a node as a low-confidence widget classification (internal attrs only).

    :func:`map_document_to_dsl` reads these attrs to build
    ``ImportReport.classification_questions``; they live in the internal
    ``data-hmi-*`` namespace and never reach the emitted DSL widget dicts.
    """
    node.attrs["data-hmi-confidence"] = "low"
    node.attrs["data-hmi-uncertain-reason"] = reason
    node.attrs["data-hmi-candidates"] = ",".join(candidates)
    node.attrs["data-hmi-recommended"] = recommended


def _has_adjacent_stepper(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when ``node`` sits inside a ``+/-`` stepper button cluster."""
    if node.box is None:
        return False
    nb = node.box
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        txt = (other.text or "").strip()
        if txt not in {"+", "-", "−", "－", "＋"}:
            continue
        ob = other.box
        ocy = ob.y + ob.height / 2.0
        if abs(ncy - ocy) > max(12.0, nb.height * 0.4):
            continue
        h_gap = max(nb.x - ob.right, ob.x - nb.right)
        if -2.0 <= h_gap <= 22.0:
            return True
    return False


_UNIT_WORDS: frozenset[str] = frozenset(
    {
        "mm",
        "cm",
        "m",
        "km",
        "s",
        "ms",
        "min",
        "h",
        "kg",
        "g",
        "t",
        "rpm",
        "m/min",
        "mm/s",
        "r/min",
        "%",
        "‰",
        "℃",
        "°c",
        "毫米",
        "厘米",
        "米",
        "千米",
        "秒",
        "毫秒",
        "分",
        "分钟",
        "小时",
        "千克",
        "公斤",
        "克",
        "吨",
        "件",
        "个",
        "台",
        "套",
        "度",
        "转",
        "伏",
        "安",
        "千瓦",
    }
)


def _looks_like_unit_text(text: str) -> bool:
    s = (text or "").strip()
    if not s or len(s) > 12 or any(ch.isdigit() for ch in s):
        return False
    return s.lower() in _UNIT_WORDS


def _is_inside_badge_shape(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when a short text sits centered inside a small filled/bordered shape."""
    nb = node.box
    if nb is None:
        return False
    ncx = nb.x + nb.width / 2.0
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        ob = other.box
        if max(ob.width, ob.height) > 72.0:
            continue
        if not ob.contains(nb, tol=3.0):
            continue
        has_shape = bool(other.style.bg_color) or bool(
            other.style.border_width and other.style.border_color
        )
        if not has_shape:
            continue
        ocx = ob.x + ob.width / 2.0
        ocy = ob.y + ob.height / 2.0
        if abs(ncx - ocx) <= max(4.0, ob.width * 0.2) and abs(ncy - ocy) <= max(
            4.0, ob.height * 0.25
        ):
            return True
    return False


def _is_transparent_numeric_text(node: DesignNode) -> bool:
    """Plain (no fill/border) text whose whole content is a number."""
    if node.kind != "text" or node.box is None:
        return False
    txt = (node.text or "").strip()
    if not _STRICT_NUMERIC_RE.match(txt):
        return False
    if node.style.bg_color and node.style.bg_color != "transparent":
        return False
    if node.style.border_width and node.style.border_width > 0 and node.style.border_color:
        return False
    b = node.box
    if b.width < 28.0 or b.height < 15.0 or b.height > 64.0:
        return False
    return True


def _has_adjacent_unit_label(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when a short unit token (mm/%/℃/...) sits right beside the number."""
    if node.box is None:
        return False
    nb = node.box
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        if not _looks_like_unit_text(other.text or ""):
            continue
        ob = other.box
        ocy = ob.y + ob.height / 2.0
        if abs(ncy - ocy) > max(8.0, min(nb.height, ob.height) * 0.5):
            continue
        gap = ob.x - nb.right
        if -2.0 <= gap <= 30.0:
            return True
    return False


def _has_value_caption(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when the number is paired with a label (left ':' caption or KPI caption above)."""
    if node.box is None:
        return False
    nb = node.box
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        txt = (other.text or "").strip()
        if not txt or len(txt) > 24 or _STRICT_NUMERIC_RE.match(txt):
            continue
        ob = other.box
        same_row = abs((ob.y + ob.height / 2.0) - ncy) <= max(10.0, nb.height * 0.6)
        if (
            same_row
            and ob.right <= nb.x + 2.0
            and nb.x - ob.right <= 240.0
            and txt.endswith((":", "："))
        ):
            return True
        if (
            ob.bottom <= nb.y + 4.0
            and nb.y - ob.bottom <= 48.0
            and min(ob.right, nb.right) - max(ob.x, nb.x) >= nb.width * 0.4
        ):
            return True
    return False


def _is_value_like_transparent_numeric(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Strong spatial evidence that a borderless number is a live value field, not a label."""
    if not _is_transparent_numeric_text(node):
        return False
    if _is_inside_badge_shape(node, nodes):
        return False
    if _has_adjacent_stepper(node, nodes):
        return True
    if (node.style.align or "").lower() == "right":
        return True
    if _has_adjacent_unit_label(node, nodes):
        return True
    if _has_value_caption(node, nodes):
        return True
    return False


def _has_left_text_label(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when a short non-numeric text sits to the left on the same row."""
    if node.box is None:
        return False
    nb = node.box
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        txt = (other.text or "").strip()
        if not txt or _STRICT_NUMERIC_RE.match(txt):
            continue
        ob = other.box
        ocy = ob.y + ob.height / 2.0
        if abs(ncy - ocy) > max(10.0, nb.height * 0.6):
            continue
        gap = nb.x - ob.right
        if -2.0 <= gap <= 260.0:
            return True
    return False


def _is_transparent_plain_text(node: DesignNode) -> bool:
    """Short, single-line, borderless text (no fill / no visible border)."""
    if node.kind != "text" or node.box is None:
        return False
    txt = (node.text or "").strip()
    if not txt or "\n" in txt or len(txt) > 24:
        return False
    if _STRICT_NUMERIC_RE.match(txt) or txt.endswith((":", "：")):
        return False
    if _looks_like_unit_text(txt) or _has_static_badge_name(node.name):
        return False
    if node.style.bg_color and node.style.bg_color != "transparent":
        return False
    if node.style.border_width and node.style.border_width > 0 and node.style.border_color:
        return False
    b = node.box
    if b.width < 24.0 or b.height < 14.0 or b.height > 56.0:
        return False
    return True


def _has_left_colon_caption(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Return True when a ``xxxx：`` label sits directly to the left on the same row."""
    if node.box is None:
        return False
    nb = node.box
    ncy = nb.y + nb.height / 2.0
    for other in nodes:
        if other is node or other.box is None:
            continue
        txt = (other.text or "").strip()
        if not txt or not txt.endswith((":", "：")) or _STRICT_NUMERIC_RE.match(txt):
            continue
        ob = other.box
        ocy = ob.y + ob.height / 2.0
        if abs(ncy - ocy) > max(10.0, nb.height * 0.6):
            continue
        gap = nb.x - ob.right
        if -2.0 <= gap <= 240.0:
            return True
    return False


def _is_value_like_plain_text(node: DesignNode, nodes: list[DesignNode]) -> bool:
    """Borderless non-numeric text in a value position (caption/colon or table-row cell)."""
    if not _is_transparent_plain_text(node):
        return False
    if _is_inside_badge_shape(node, nodes):
        return False
    if _has_left_colon_caption(node, nodes):
        return True
    if (node.style.align or "").lower() == "right" and _has_left_text_label(node, nodes):
        return True
    return False


def _transform_box(
    box: DesignBox | None,
    *,
    ox: float,
    oy: float,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
) -> DesignBox | None:
    if box is None:
        return None
    return DesignBox(
        x=(box.x - ox) * sx + tx,
        y=(box.y - oy) * sy + ty,
        width=max(0.0, box.width * sx),
        height=max(0.0, box.height * sy),
    )


def _transform_node_tree(
    node: DesignNode,
    *,
    ox: float,
    oy: float,
    sx: float,
    sy: float,
    tx: float,
    ty: float,
) -> DesignNode:
    s_uniform = min(sx, sy)
    st = deepcopy(node.style)
    if abs(s_uniform - 1.0) > 1e-4:
        if st.font_size is not None:
            st.font_size = max(8, int(round(st.font_size * s_uniform)))
        if st.border_radius is not None:
            st.border_radius = max(0, int(round(st.border_radius * s_uniform)))
        if st.padding_left is not None:
            st.padding_left = max(0, int(round(st.padding_left * s_uniform)))
        if st.padding_right is not None:
            st.padding_right = max(0, int(round(st.padding_right * s_uniform)))
    return DesignNode(
        node_id=node.node_id,
        name=node.name,
        kind=node.kind,
        box=_transform_box(node.box, ox=ox, oy=oy, sx=sx, sy=sy, tx=tx, ty=ty),
        style=st,
        text=node.text,
        value=node.value,
        tag_name=node.tag_name,
        role=node.role,
        attrs=dict(node.attrs),
        interaction=deepcopy(node.interaction),
        children=[
            _transform_node_tree(ch, ox=ox, oy=oy, sx=sx, sy=sy, tx=tx, ty=ty)
            for ch in node.children
        ],
        visible=node.visible,
        paint_order=node.paint_order,
        rotation=node.rotation,
        raw_width=(node.raw_width * sx) if node.raw_width is not None else None,
        raw_height=(node.raw_height * sy) if node.raw_height is not None else None,
        ancestor_ids=node.ancestor_ids,
    )


def check_and_transform_canvas(
    doc: DesignDocument,
    options: ImportOptions,
) -> tuple[DesignDocument, list[str]]:
    """Stage 3 (`canvas_guard`): enforce strict canvas match (default) or explicit scale/origin zeroing."""
    fit_mode = (options.fit_mode or "strict").strip().lower()
    if fit_mode not in VALID_FIT_MODES:
        raise ValueError(
            f"Unsupported fit_mode={options.fit_mode!r} (expected one of {sorted(VALID_FIT_MODES)})."
        )
    if not doc.pages:
        raise ValueError("DesignDocument contains no pages.")

    warnings: list[str] = []
    out_pages: list[DesignPage] = []
    tw, th = float(options.target_width), float(options.target_height)
    tol = float(options.canvas_tolerance)

    for page in doc.pages:
        pw, ph = float(page.width), float(page.height)
        if pw <= 0 or ph <= 0:
            raise ValueError(f"Page {page.page_name!r} has non-positive dimensions: {pw}x{ph}")

        if fit_mode == "strict":
            if abs(pw - tw) > tol or abs(ph - th) > tol:
                raise CanvasSizeMismatchError(page.page_name, (pw, ph), (tw, th))
            sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
            out_w, out_h = tw, th
        elif fit_mode == "fit":
            scale = min(tw / pw, th / ph)
            sx = sy = scale
            tx = (tw - pw * scale) / 2.0
            ty = (th - ph * scale) / 2.0
            out_w, out_h = tw, th
            if abs(scale - 1.0) > 1e-3:
                warnings.append(
                    f"Page {page.page_name!r} scaled ({pw:g}x{ph:g} -> {tw:g}x{th:g}, factor={scale:.3f})."
                )
        elif fit_mode == "stretch":
            sx, sy = tw / pw, th / ph
            tx, ty = 0.0, 0.0
            out_w, out_h = tw, th
            if abs(sx - 1.0) > 1e-3 or abs(sy - 1.0) > 1e-3:
                warnings.append(
                    f"Page {page.page_name!r} stretched ({pw:g}x{ph:g} -> {tw:g}x{th:g})."
                )
        else:  # preserve
            sx, sy, tx, ty = 1.0, 1.0, 0.0, 0.0
            out_w, out_h = pw, ph

        transformed_nodes = [
            _transform_node_tree(n, ox=page.origin_x, oy=page.origin_y, sx=sx, sy=sy, tx=tx, ty=ty)
            for n in page.nodes
        ]
        out_pages.append(
            DesignPage(
                page_key=page.page_key,
                page_name=page.page_name,
                width=out_w,
                height=out_h,
                bg_color=page.bg_color,
                origin_x=0.0,
                origin_y=0.0,
                nodes=transformed_nodes,
                source_meta=dict(page.source_meta),
            )
        )

    return DesignDocument(source_tool=doc.source_tool, title=doc.title, pages=out_pages, tokens=dict(doc.tokens)), warnings


def _collect_text_leaves(node: DesignNode) -> list[DesignNode]:
    out: list[DesignNode] = []
    if not node.visible:
        return out
    if node.kind == "text" and (node.text or "").strip():
        out.append(node)
    for ch in node.children:
        out.extend(_collect_text_leaves(ch))
    return out


def _collect_non_text_leaves(node: DesignNode) -> list[DesignNode]:
    out: list[DesignNode] = []
    for ch in node.children:
        if not ch.visible:
            continue
        if ch.children:
            out.extend(_collect_non_text_leaves(ch))
        elif ch.kind != "text":
            out.append(ch)
    return out


def _has_styled_descendant_container(node: DesignNode) -> bool:
    """Return True if any visible descendant container (`frame`/`group`/`rect`/`button`) has fill or border."""
    for ch in node.children:
        if not ch.visible or ch.style.opacity <= 0.0:
            continue
        if ch.kind in ("frame", "group", "rect", "button") and (
            bool(ch.style.bg_color) or bool(ch.style.border_width and ch.style.border_color)
        ):
            return True
        if ch.children and _has_styled_descendant_container(ch):
            return True
    return False


def _propagate_interaction_to_styled_child(node: DesignNode, interaction: DesignInteraction) -> bool:
    """Propagate an outer transparent wrapper's interaction onto its first visible styled descendant container."""
    for ch in node.children:
        if not ch.visible or ch.style.opacity <= 0.0:
            continue
        if ch.kind in ("frame", "group", "rect", "button") and (
            bool(ch.style.bg_color) or bool(ch.style.border_width and ch.style.border_color)
        ):
            if ch.interaction is None:
                ch.interaction = interaction
            return True
        if ch.children and _propagate_interaction_to_styled_child(ch, interaction):
            return True
    return False


def _explicit_hmi_type(node: DesignNode) -> str:
    explicit = (node.attrs.get("data-hmi-type") or "").strip().lower()
    if not explicit:
        m = ANNOTATION_TYPE_RE.search(node.name)
        if m:
            explicit = m.group(1).strip().lower()
    return explicit


def _has_hmi_annotation(node: DesignNode) -> bool:
    return bool(
        _explicit_hmi_type(node)
        or node.attrs.get("data-hmi-nav")
        or node.attrs.get("data-hmi-popup")
    )


def _is_circular_dot(node: DesignNode) -> bool:
    """Return True if `node` is a filled small circular status dot (must not be swallowed when folding pills)."""
    if node.box is None or not node.style.bg_color:
        return False
    w, h = node.box.width, node.box.height
    if w <= 0 or h <= 0 or max(w, h) > 24.0:
        return False
    if node.kind == "ellipse":
        return True
    if node.kind in ("frame", "rect") and node.style.border_radius is not None:
        return abs(w - h) <= 2.0 and node.style.border_radius >= min(w, h) / 2.0 - 0.5
    return False


def _infer_inner_align(parent_box: DesignBox, text_node: DesignNode, default_align: str) -> str:
    """Infer horizontal text alignment from `text_node.box` position inside `parent_box`."""
    tb = text_node.box
    if tb is not None and parent_box.width > 0 and tb.width < parent_box.width - 6.0:
        left_gap = tb.x - parent_box.x
        right_gap = parent_box.right - tb.right
        if min(left_gap, right_gap) > 2.0 and abs(left_gap - right_gap) <= max(6.0, parent_box.width * 0.12):
            if text_node.style.align in ("left", "right") and tb.width >= parent_box.width * 0.6 and min(left_gap, right_gap) > 4.0 and abs(left_gap - right_gap) <= 6.0:
                return text_node.style.align
            return "center"
        if right_gap < left_gap * 0.55 and right_gap >= -2.0:
            return "right"
        if left_gap < right_gap * 0.55 and left_gap >= -2.0:
            return "left"
    return text_node.style.align or default_align


def _classify_visual_text_container(
    container: DesignNode,
    box: DesignBox,
    text_leaf: DesignNode,
    *,
    txt: str,
    is_btn_named: bool,
    is_inp_named: bool,
    has_trailing_symbol: bool,
    has_small_icon: bool,
) -> tuple[str | None, str]:
    """Classify a single-text visual container into `(ir_kind_or_None, align)` generically."""
    radius = container.style.border_radius or 0
    has_border = bool(container.style.border_width and container.style.border_color)
    has_fill = bool(container.style.bg_color)
    has_visual_box = has_fill or has_border
    default_align = "center" if (is_btn_named or container.kind == "button") else "left"
    inferred_align = _infer_inner_align(box, text_leaf, default_align)

    explicit = _explicit_hmi_type(container)
    if explicit:
        if explicit == "number_field":
            return ("input_number", _infer_inner_align(box, text_leaf, "right"))
        if explicit == "string_field":
            return ("input_text", _infer_inner_align(box, text_leaf, "left"))
        if explicit in ("button", "bit_button", "word_button"):
            return ("button", inferred_align if inferred_align else "center")
        if explicit == "datetime":
            return ("datetime", _infer_inner_align(box, text_leaf, "right"))
        if explicit == "text":
            return ("text", inferred_align)
        return (None, inferred_align)

    # Rule A: Stepper / action symbol button (+, -, −, ▲, ▼, ‹, ›) even when compact (e.g. 24x26)
    if (
        has_visual_box
        and txt in STEPPER_SYMBOLS
        and 16.0 <= box.width <= 96.0
        and 16.0 <= box.height <= 96.0
    ):
        return ("button", "center")

    # Rule B: Named button / option selector / interactive node (including numeric option buttons like 选项1..8)
    if is_btn_named or container.interaction is not None or container.kind == "button":
        return ("button", inferred_align if inferred_align else "center")

    # Rule C: Static decorative badges/pills/status chips must NEVER be misclassified as buttons or inputs
    is_static_badge = _has_static_badge_name(container.name)
    if is_static_badge and not is_inp_named:
        if radius == 0 and box.width <= 380.0:
            return ("text", inferred_align)
        return (None, inferred_align)

    # Rule D: Named numeric/text input or readout field (fill/border not required:
    # borderless transparent inputs are common in industrial screens).
    if is_inp_named:
        is_num = bool(_STRICT_NUMERIC_RE.match(txt) or NUMERIC_TEXT_RE.match(txt))
        kind = "input_number" if is_num else "input_text"
        return (kind, _infer_inner_align(box, text_leaf, "right" if is_num else "left"))

    if not has_visual_box or box.height < 20.0 or box.height > 76.0:
        return (None, inferred_align)

    is_strict_num = bool(_STRICT_NUMERIC_RE.match(txt))
    is_numeric = bool(NUMERIC_TEXT_RE.match(txt))
    is_short_single_line = len(txt) <= 16 and "\n" not in txt

    # Rule E: Generic boxed pure numeric input / display -> native number_field
    # Exclude tiny borderless square/circle step badges (e.g. 26x26 '#1567A3' badge with '1')
    if is_strict_num:
        is_tiny_borderless_badge = (
            not has_border
            and max(box.width, box.height) <= 32.0
            and abs(box.width - box.height) <= 4.0
        )
        if not is_tiny_borderless_badge and (
            (has_border and 20.0 <= box.height <= 64.0 and 22.0 <= box.width <= 320.0)
            or (
                has_fill
                and 22.0 <= box.height <= 60.0
                and box.width >= 40.0
                and box.width >= box.height * 1.15
            )
        ):
            return ("input_number", inferred_align or "center")
        return (None, inferred_align)

    if radius >= 4 and not is_numeric and is_short_single_line and box.height >= 26.0:
        if inferred_align == "center" or has_trailing_symbol or has_small_icon:
            return ("button", inferred_align)

    if radius == 0 and box.width <= 380.0:
        return ("text", inferred_align)

    return (None, inferred_align)


def _compute_folded_padding(
    container_box: DesignBox,
    container_style: DesignStyle,
    leaf_box: DesignBox | None,
    align: str,
) -> tuple[int | None, int | None]:
    """Compute horizontal padding overrides for Scheme 1 lowering (omitted when centered or <= 5px)."""
    if align == "center":
        return None, None
    pl_raw = round(leaf_box.x - container_box.x) if leaf_box is not None else container_style.padding_left
    pr_raw = round(container_box.right - leaf_box.right) if leaf_box is not None else container_style.padding_right
    if (pl_raw is None or pl_raw <= 0) and container_style.padding_left is not None:
        pl_raw = container_style.padding_left
    if (pr_raw is None or pr_raw <= 0) and container_style.padding_right is not None:
        pr_raw = container_style.padding_right

    if align == "left":
        if pl_raw is not None and 5 < pl_raw < container_box.width - 12:
            pl = int(pl_raw)
            pr = (
                int(pr_raw)
                if (pr_raw is not None and 5 < pr_raw <= pl + 4 and (pl + pr_raw) < container_box.width - 12)
                else None
            )
            return pl, pr
        return None, None

    if align == "right":
        if pr_raw is not None and 5 < pr_raw < container_box.width - 12:
            pr = int(pr_raw)
            pl = (
                int(pl_raw)
                if (pl_raw is not None and 5 < pl_raw <= pr + 4 and (pr + pl_raw) < container_box.width - 12)
                else None
            )
            return pl, pr
        return None, None

    return None, None


def _infer_datetime_display(text: str) -> dict[str, Any]:
    """Infer Qt `DateTimeField` partial display flags and formats from sample text."""
    s = (text or "").strip()
    if not s:
        return {
            "has_date": None,
            "has_time": None,
            "has_weekday": None,
            "date_format": None,
            "time_format": None,
            "est_chars": 19,
        }

    date_fmt: str | None = None
    date_chars = 0
    m = re.search(r"\b(\d{4})([/-])(\d{1,2})\2(\d{1,2})\b", s)
    if m:
        sep = m.group(2)
        date_fmt = f"yyyy{sep}MM{sep}dd"
        date_chars = 10
    else:
        m = re.search(r"\b(\d{2})([/-])(\d{2})\2(\d{4})\b", s)
        if m:
            sep = m.group(2)
            p1 = int(m.group(1))
            date_fmt = f"dd{sep}MM{sep}yyyy" if p1 > 12 else f"MM{sep}dd{sep}yyyy"
            date_chars = 10
        else:
            m = re.search(r"\b(\d{2})([/-])(\d{2})\2(\d{2})\b", s)
            if m:
                sep = m.group(2)
                p1 = int(m.group(1))
                date_fmt = f"yy{sep}MM{sep}dd" if p1 >= 24 else f"MM{sep}dd{sep}yy"
                date_chars = 8

    time_fmt: str | None = None
    time_chars = 0
    if re.search(r"\b\d{1,2}:\d{2}:\d{2}\b", s):
        time_fmt = "hh:mm:ss"
        time_chars = 8
    elif re.search(r"\b\d{1,2}:\d{2}\b", s):
        time_fmt = "hh:mm"
        time_chars = 5

    has_weekday = bool(_WEEKDAY_RE.search(s))
    has_date = date_fmt is not None
    has_time = time_fmt is not None

    if not (has_date or has_time or has_weekday):
        return {
            "has_date": None,
            "has_time": None,
            "has_weekday": None,
            "date_format": None,
            "time_format": None,
            "est_chars": 19,
        }

    parts = [p for p in (date_chars, 3 if has_weekday else 0, time_chars) if p > 0]
    est_chars = sum(parts) + max(0, len(parts) - 1)
    return {
        "has_date": has_date,
        "has_time": has_time,
        "has_weekday": has_weekday,
        "date_format": date_fmt,
        "time_format": time_fmt,
        "est_chars": est_chars,
    }


def _is_preservable_geom_child(node: DesignNode) -> bool:
    """Return True if an embedded non-text child can be preserved as an ITP geometric shape."""
    if node.style.has_image_fill or node.kind == "image":
        return False
    if _is_circular_dot(node) or node.kind in ("ellipse", "line"):
        return True
    if node.box is None:
        return False
    if node.kind == "vector" and not node.style.bg_color:
        short_side = max(1.0, min(node.box.width, node.box.height))
        long_side = max(node.box.width, node.box.height)
        return (long_side / short_side) >= 4.5
    if node.kind in ("rect", "frame") and min(node.box.width, node.box.height) <= 28.0:
        return bool(node.style.bg_color or (node.style.border_width and node.style.border_color))
    return False


def _try_fold_progress_bar(
    node: DesignNode,
    text_leaves: list[DesignNode],
    non_text: list[DesignNode],
) -> tuple[DesignNode, list[str]] | None:
    """Detect track + inner fill bar (+ optional label) and collapse into a `progress` DesignNode."""
    if node.box is None or len(text_leaves) > 1 or len(non_text) > 1:
        return None
    explicit = _explicit_hmi_type(node)
    low_name = node.name.lower()
    is_named_progress = (explicit == "progress_bar") or any(kw in low_name for kw in PROGRESS_KEYWORDS)
    if explicit and explicit != "progress_bar":
        return None

    has_track_box = bool(node.style.bg_color) or bool(node.style.border_width and node.style.border_color)
    nb = node.box
    short_side = min(nb.width, nb.height)
    long_side = max(nb.width, nb.height)

    bar = non_text[0] if len(non_text) == 1 else None
    if bar is not None:
        if bar.kind not in ("rect", "frame") or bar.box is None or not bar.style.bg_color:
            return None
        if _is_circular_dot(bar) or bar.style.bg_color == node.style.bg_color:
            return None

    is_vert = nb.height > nb.width * 1.3
    fill_ratio: float | None = None
    inverted = False
    if bar is not None and bar.box is not None:
        bb = bar.box
        cross_ratio = (bb.width / nb.width if is_vert else bb.height / nb.height) if min(nb.width, nb.height) > 0 else 0.0
        main_ratio = (bb.height / nb.height if is_vert else bb.width / nb.width) if max(nb.width, nb.height) > 0 else 0.0
        if not is_named_progress:
            if not has_track_box or short_side > 48.0 or long_side < 40.0 or (long_side / max(1.0, short_side)) < 2.2:
                return None
            main_px = bb.height if is_vert else bb.width
            if cross_ratio < 0.70 or main_ratio < 0.08 or main_ratio > 0.99 or main_px < 10.0:
                return None
            if is_vert:
                aligned_start = abs(bb.bottom - nb.bottom) <= 5.0
                aligned_end = abs(bb.y - nb.y) <= 5.0
            else:
                aligned_start = abs(bb.x - nb.x) <= 5.0
                aligned_end = abs(bb.right - nb.right) <= 5.0
            if not (aligned_start or aligned_end):
                return None
            inverted = aligned_end and not aligned_start
        else:
            if is_vert:
                inverted = abs(bb.y - nb.y) <= 5.0 and abs(bb.bottom - nb.bottom) > 5.0
            else:
                inverted = abs(bb.right - nb.right) <= 5.0 and abs(bb.x - nb.x) > 5.0
        fill_ratio = max(0.0, min(1.0, main_ratio))
    elif not is_named_progress:
        return None

    leaf = text_leaves[0] if text_leaves else None
    attrs = dict(node.attrs)
    if leaf is not None:
        attrs.update(leaf.attrs)
    attrs["data-hmi-orientation"] = "vertical" if is_vert else "horizontal"
    if inverted:
        attrs["data-hmi-inverted"] = "true"

    val_num: float | None = None
    min_num: float | None = None
    max_num: float | None = None
    fmt_str: str | None = None
    show_dec: bool | None = None
    text_visible: bool = False

    if leaf is not None:
        txt = (leaf.text or "").strip()
        text_visible = bool(txt)
        m_pct = _PROGRESS_PCT_RE.match(txt)
        m_rat = _PROGRESS_RATIO_RE.match(txt)
        if m_pct:
            val_num = float(m_pct.group(1))
            show_dec = "." in m_pct.group(1)
        elif m_rat:
            val_num = float(m_rat.group(1))
            min_num = 0.0
            max_num = float(m_rat.group(2))
            fmt_str = "%v / %m"
            show_dec = ("." in m_rat.group(1)) or ("." in m_rat.group(2))
    if val_num is None and fill_ratio is not None:
        val_num = round(fill_ratio * 100.0, 1)

    if val_num is not None and "data-hmi-value" not in attrs:
        attrs["data-hmi-value"] = str(val_num)
    if min_num is not None and "data-hmi-min" not in attrs:
        attrs["data-hmi-min"] = str(min_num)
    if max_num is not None and "data-hmi-max" not in attrs:
        attrs["data-hmi-max"] = str(max_num)
    if fmt_str and "data-hmi-format" not in attrs:
        attrs["data-hmi-format"] = fmt_str
    if show_dec is not None and "data-hmi-show-decimal" not in attrs:
        attrs["data-hmi-show-decimal"] = "true" if show_dec else "false"
    if "data-hmi-text-visible" not in attrs:
        attrs["data-hmi-text-visible"] = "true" if text_visible else "false"

    pb_node = DesignNode(
        node_id=node.node_id,
        name=node.name,
        kind="progress",
        box=node.box,
        style=DesignStyle(
            bg_color=node.style.bg_color or "#E2E8F0",
            color=(leaf.style.color if leaf is not None else None) or "#16232E",
            border_color=node.style.border_color,
            border_width=node.style.border_width if node.style.border_width is not None else (1 if node.style.border_color else 0),
            border_style=node.style.border_style,
            border_radius=node.style.border_radius,
            fill_color=bar.style.bg_color if bar is not None else "#0078D4",
            font_size=leaf.style.font_size if leaf is not None else None,
            bold=leaf.style.bold if leaf is not None else None,
            align=_infer_inner_align(nb, leaf, "center") if leaf is not None else "center",
            opacity=node.style.opacity,
            has_shadow=node.style.has_shadow,
            has_gradient=node.style.has_gradient or (bar.style.has_gradient if bar is not None else False),
        ),
        value=str(val_num) if val_num is not None else node.value,
        attrs=attrs,
        paint_order=node.paint_order,
        ancestor_ids=node.ancestor_ids,
    )
    return pb_node, []


def _try_fold_parent_composite(node: DesignNode) -> tuple[list[DesignNode], list[str]] | None:
    """Collapse button/input/clock/progress containers + inner text into semantic DesignNode(s)."""
    if not node.visible or node.box is None or not node.children:
        return None
    if node.kind not in ("frame", "group", "rect", "button"):
        return None

    has_visual_box = bool(node.style.bg_color) or bool(node.style.border_width and node.style.border_color)
    if not has_visual_box and not _explicit_hmi_type(node) and _has_styled_descendant_container(node):
        return None

    low_name = node.name.lower()
    text_leaves = _collect_text_leaves(node)
    non_text = _collect_non_text_leaves(node)

    # Progress bar (`[hmi:progress_bar]`, named progress, or track + fill bar geometry)
    pb_res = _try_fold_progress_bar(node, text_leaves, non_text)
    if pb_res is not None:
        pb_node, pb_warns = pb_res
        return [pb_node], pb_warns

    surviving_geom = [nt for nt in non_text if _is_preservable_geom_child(nt)]
    fold_warnings = [
        f"Skipped embedded non-geometric child {nt.name!r} inside folded {node.name!r}."
        for nt in non_text
        if not _is_preservable_geom_child(nt)
    ]

    # Clock container (`时钟` / `clock` / `[hmi:datetime]` — supports stacked 2-line date+time)
    if (any(kw in low_name for kw in CLOCK_KEYWORDS) or _explicit_hmi_type(node) == "datetime") and 1 <= len(text_leaves) <= 2:
        if len(text_leaves) == 2 and all(t.box is not None for t in text_leaves):
            t0, t1 = text_leaves[0], text_leaves[1]
            info0 = _infer_datetime_display(t0.text or "")
            info1 = _infer_datetime_display(t1.text or "")
            assert t0.box is not None and t1.box is not None
            cy0 = t0.box.y + t0.box.height / 2.0
            cy1 = t1.box.y + t1.box.height / 2.0
            is_stacked = abs(cy0 - cy1) >= min(t0.box.height, t1.box.height) * 0.5
            is_date_time_pair = (
                bool(info0["has_date"]) != bool(info1["has_date"])
                or bool(info0["has_time"]) != bool(info1["has_time"])
            ) and (info0["has_date"] or info0["has_time"]) and (info1["has_date"] or info1["has_time"])
            if is_stacked and is_date_time_pair:
                emitted: list[DesignNode] = []
                if has_visual_box:
                    emitted.append(
                        DesignNode(
                            node_id=f"{node.node_id}_frame",
                            name=f"{node.name}_框",
                            kind="rect",
                            box=node.box,
                            style=DesignStyle(
                                bg_color=node.style.bg_color,
                                border_color=node.style.border_color,
                                border_width=node.style.border_width,
                                border_style=node.style.border_style,
                                border_sides=node.style.border_sides,
                                border_radius=node.style.border_radius,
                                opacity=node.style.opacity,
                                has_shadow=node.style.has_shadow,
                                has_gradient=node.style.has_gradient,
                            ),
                            paint_order=node.paint_order,
                            ancestor_ids=node.ancestor_ids,
                        )
                    )
                for leaf_t in (t0, t1):
                    assert leaf_t.box is not None
                    leaf_align = leaf_t.style.align or _infer_inner_align(node.box, leaf_t, "right")
                    emitted.append(
                        DesignNode(
                            node_id=leaf_t.node_id,
                            name=leaf_t.name or node.name,
                            kind="datetime",
                            box=leaf_t.box,
                            style=DesignStyle(
                                color=leaf_t.style.color,
                                font_size=leaf_t.style.font_size,
                                bold=leaf_t.style.bold,
                                align=leaf_align,
                                opacity=leaf_t.style.opacity,
                            ),
                            text=leaf_t.text,
                            attrs={**node.attrs, **leaf_t.attrs},
                            paint_order=leaf_t.paint_order,
                            ancestor_ids=leaf_t.ancestor_ids,
                        )
                    )
                emitted.extend(surviving_geom)
                return emitted, fold_warnings

        t0 = text_leaves[0]
        dt_text = " ".join((t.text or "").strip() for t in text_leaves if (t.text or "").strip()) or t0.text
        dt_align = _infer_inner_align(node.box, t0, t0.style.align or "right")
        pad_l, pad_r = _compute_folded_padding(node.box, node.style, t0.box if len(text_leaves) == 1 else None, dt_align)
        dt_node = DesignNode(
            node_id=node.node_id,
            name=node.name,
            kind="datetime",
            box=node.box,
            style=DesignStyle(
                bg_color=node.style.bg_color,
                color=t0.style.color,
                border_color=node.style.border_color,
                border_width=node.style.border_width,
                border_style=node.style.border_style,
                border_sides=node.style.border_sides,
                border_radius=node.style.border_radius,
                padding_left=pad_l,
                padding_right=pad_r,
                font_size=t0.style.font_size,
                bold=t0.style.bold,
                align=dt_align,
                opacity=node.style.opacity,
                has_shadow=node.style.has_shadow,
                has_gradient=node.style.has_gradient,
            ),
            text=dt_text,
            attrs=dict(node.attrs),
            paint_order=node.paint_order,
            ancestor_ids=node.ancestor_ids,
        )
        return [dt_node, *surviving_geom], fold_warnings

    # Allow 1 text leaf, or 2 text leaves where the 2nd is a short trailing symbol (`›`, `>`, `→`, `▼`)
    trailing_symbol: str | None = None
    if len(text_leaves) == 2:
        s2 = (text_leaves[1].text or "").strip()
        if 0 < len(s2) <= 2 and not s2.isalnum():
            trailing_symbol = s2
        else:
            return None
    elif len(text_leaves) != 1:
        return None

    is_btn_named = _has_button_name(node.name) or node.interaction is not None
    is_inp_named = _has_input_name(node.name)

    if any(nt.box is not None and (nt.box.width > 28 or nt.box.height > 28) for nt in non_text):
        return None
    if not is_btn_named and any(_is_circular_dot(nt) for nt in non_text):
        return None

    leaf = text_leaves[0]
    txt = (leaf.text or "").strip()
    if trailing_symbol:
        txt = f"{txt} {trailing_symbol}"

    new_kind, resolved_align = _classify_visual_text_container(
        node,
        node.box,
        leaf,
        txt=txt,
        is_btn_named=is_btn_named,
        is_inp_named=is_inp_named,
        has_trailing_symbol=trailing_symbol is not None,
        has_small_icon=bool(non_text),
    )
    if new_kind is None:
        return None

    pad_l: int | None = None
    pad_r: int | None = None
    if new_kind in ("text", "input_number", "input_text", "datetime") and not surviving_geom:
        pad_l, pad_r = _compute_folded_padding(node.box, node.style, leaf.box, resolved_align)

    folded = DesignNode(
        node_id=node.node_id,
        name=node.name,
        kind=new_kind,
        box=node.box,
        style=DesignStyle(
            bg_color=node.style.bg_color,
            color=leaf.style.color or "#16232E",
            border_color=node.style.border_color,
            border_width=node.style.border_width,
            border_style=node.style.border_style,
            border_sides=node.style.border_sides,
            border_radius=node.style.border_radius,
            padding_left=pad_l,
            padding_right=pad_r,
            font_size=leaf.style.font_size,
            bold=leaf.style.bold,
            align=resolved_align,
            opacity=node.style.opacity,
            has_shadow=node.style.has_shadow,
            has_gradient=node.style.has_gradient,
        ),
        text=txt,
        attrs={**node.attrs, **leaf.attrs},
        interaction=node.interaction or leaf.interaction,
        paint_order=node.paint_order,
        ancestor_ids=node.ancestor_ids,
    )
    return [folded, *surviving_geom], fold_warnings


def _flatten_page_tree(
    nodes: list[DesignNode],
    *,
    page: DesignPage,
    stats: dict[str, int],
    warnings: list[str],
) -> list[DesignNode]:
    flat: list[DesignNode] = []

    def _visit(node: DesignNode) -> None:
        if not node.visible or node.style.opacity <= 0.0:
            return
        if node.box is None:
            if node.kind not in ("frame", "group") or (node.text or "").strip():
                warnings.append(
                    f"Dropped {node.kind} node {node.name!r} ({node.node_id}) with missing bounding box."
                )
            for ch in node.children:
                _visit(ch)
            return

        is_line_like = node.kind == "line"
        if not is_line_like and (node.box.width < 1.0 or node.box.height < 1.0):
            if node.kind in ("text", "image", "button", "input_number", "input_text", "progress", "datetime"):
                warnings.append(
                    f"Dropped degenerate {node.kind} node {node.name!r} ({round(node.box.width, 1)}x{round(node.box.height, 1)})."
                )
            return
        if (
            node.box.right <= 0.0
            or node.box.bottom <= 0.0
            or node.box.x >= page.width
            or node.box.y >= page.height
        ):
            if node.kind in ("text", "image", "button", "input_number", "input_text", "progress", "datetime"):
                warnings.append(
                    f"Dropped out-of-canvas {node.kind} node {node.name!r} at ({round(node.box.x, 1)}, {round(node.box.y, 1)})."
                )
            return

        folded_res = _try_fold_parent_composite(node)
        if folded_res is not None:
            folded_nodes, fold_warns = folded_res
            stats["merged_composite_count"] += 1
            flat.extend(folded_nodes)
            warnings.extend(fold_warns)
            return

        has_visual = bool(node.style.bg_color or (node.style.border_width and node.style.border_color))
        has_text = bool((node.text or "").strip())

        if node.kind in ("frame", "group"):
            covers_whole_page = (
                abs(node.box.x) <= 2.0
                and abs(node.box.y) <= 2.0
                and abs(node.box.width - page.width) <= 4.0
                and abs(node.box.height - page.height) <= 4.0
                and not node.style.border_color
            )
            if covers_whole_page and node.style.bg_color and not page.bg_color:
                page.bg_color = node.style.bg_color
            if (
                node.interaction is not None
                and not has_visual
                and not has_text
                and not _has_hmi_annotation(node)
                and _has_styled_descendant_container(node)
            ):
                _propagate_interaction_to_styled_child(node, node.interaction)
                stats["pruned_container_count"] += 1
                for ch in node.children:
                    _visit(ch)
                return
            if covers_whole_page or (not has_visual and not has_text and not _has_hmi_annotation(node) and node.interaction is None):
                stats["pruned_container_count"] += 1
                for ch in node.children:
                    _visit(ch)
                return

        flat.append(
            DesignNode(
                node_id=node.node_id,
                name=node.name,
                kind=node.kind,
                box=node.box,
                style=node.style,
                text=node.text,
                value=node.value,
                tag_name=node.tag_name,
                role=node.role,
                attrs=node.attrs,
                interaction=node.interaction,
                children=[],
                visible=node.visible,
                paint_order=node.paint_order,
                rotation=node.rotation,
                raw_width=node.raw_width,
                raw_height=node.raw_height,
                ancestor_ids=node.ancestor_ids,
            )
        )
        for ch in node.children:
            _visit(ch)

    for item in nodes:
        _visit(item)
    flat.sort(key=lambda n: n.paint_order)
    return flat


def _covered_area_ratio(target: DesignBox, coverers: list[DesignBox]) -> float:
    """Compute exact 2D union area fraction of `target` covered by `coverers` via coordinate compression."""
    t_area = target.area
    if t_area <= 0.0 or not coverers:
        return 0.0
    xs_set = {target.x, target.right}
    ys_set = {target.y, target.bottom}
    clipped: list[tuple[float, float, float, float]] = []
    for c in coverers:
        cx1 = max(target.x, c.x)
        cy1 = max(target.y, c.y)
        cx2 = min(target.right, c.right)
        cy2 = min(target.bottom, c.bottom)
        if cx2 > cx1 and cy2 > cy1:
            clipped.append((cx1, cy1, cx2, cy2))
            xs_set.add(cx1)
            xs_set.add(cx2)
            ys_set.add(cy1)
            ys_set.add(cy2)
    if not clipped:
        return 0.0
    xs = sorted(xs_set)
    ys = sorted(ys_set)
    covered = 0.0
    for i in range(len(xs) - 1):
        x0, x1 = xs[i], xs[i + 1]
        dx = x1 - x0
        if dx <= 0.0:
            continue
        mx = (x0 + x1) * 0.5
        for j in range(len(ys) - 1):
            y0, y1 = ys[j], ys[j + 1]
            dy = y1 - y0
            if dy <= 0.0:
                continue
            my = (y0 + y1) * 0.5
            if any(cx1 <= mx <= cx2 and cy1 <= my <= cy2 for cx1, cy1, cx2, cy2 in clipped):
                covered += dx * dy
    return covered / t_area


def _cull_occluded_nodes(nodes: list[DesignNode], stats: dict[str, int]) -> list[DesignNode]:
    """Remove earlier nodes covered by later opaque non-descendant layers (e.g. template placeholders)."""
    surviving: list[DesignNode] = []
    for idx, node in enumerate(nodes):
        nb = node.box
        if nb is None:
            surviving.append(node)
            continue
        occluded = False
        coverers: list[DesignBox] = []
        for later in nodes[idx + 1 :]:
            lb = later.box
            if lb is None or later.kind == "text":
                continue
            if node.node_id in later.ancestor_ids:
                continue
            if later.style.bg_color and later.style.opacity >= 0.99:
                if lb.contains(nb, tol=2.0) and lb.area > nb.area + 4.0:
                    occluded = True
                    break
                if nb.intersects(lb):
                    coverers.append(lb)
        if not occluded and coverers and _covered_area_ratio(nb, coverers) >= 0.98:
            occluded = True
        if occluded:
            stats["occluded_node_count"] += 1
        else:
            surviving.append(node)
    return surviving


def _fold_sibling_composites(nodes: list[DesignNode], stats: dict[str, int]) -> list[DesignNode]:
    """Fold `RECTANGLE/FRAME + contained sibling TEXT` pairs (e.g. DOM <div class=btn><span>Text</span></div> or Ardot rect+text)."""
    consumed: set[int] = set()
    out: list[DesignNode] = []

    for idx, node in enumerate(nodes):
        if idx in consumed:
            continue
        nb = node.box
        if nb is None or node.kind not in ("rect", "frame") or (node.text or "").strip():
            out.append(node)
            continue

        # Find all later non-descendant/sibling nodes inside `nb`
        inside_indices: list[int] = []
        for j in range(idx + 1, len(nodes)):
            if j in consumed:
                continue
            jb = nodes[j].box
            if jb is not None and nb.contains(jb, tol=3.0):
                inside_indices.append(j)

        if len(inside_indices) == 1:
            child = nodes[inside_indices[0]]
            if child.kind == "text" and (child.text or "").strip():
                is_btn = (
                    _has_button_name(node.name)
                    or _has_button_name(child.name)
                    or node.interaction is not None
                    or child.interaction is not None
                )
                is_inp = _has_input_name(node.name) or _has_input_name(child.name)
                txt = (child.text or "").strip()
                new_kind, resolved_align = _classify_visual_text_container(
                    node,
                    nb,
                    child,
                    txt=txt,
                    is_btn_named=is_btn,
                    is_inp_named=is_inp,
                    has_trailing_symbol=False,
                    has_small_icon=False,
                )
                if new_kind is None and nb.height <= 64.0 and nb.width <= 340.0 and (node.style.border_radius or 0) == 0:
                    new_kind = "text"
                    resolved_align = _infer_inner_align(nb, child, "left")
                if new_kind is not None:
                    consumed.add(inside_indices[0])
                    stats["merged_composite_count"] += 1
                    pad_l, pad_r = (
                        _compute_folded_padding(nb, node.style, child.box, resolved_align)
                        if new_kind in ("text", "input_number", "input_text", "datetime")
                        else (None, None)
                    )
                    out.append(
                        DesignNode(
                            node_id=node.node_id,
                            name=node.name or child.name,
                            kind=new_kind,
                            box=nb,
                            style=DesignStyle(
                                bg_color=node.style.bg_color,
                                color=child.style.color or "#16232E",
                                border_color=node.style.border_color,
                                border_width=node.style.border_width,
                                border_style=node.style.border_style,
                                border_sides=node.style.border_sides,
                                border_radius=node.style.border_radius,
                                padding_left=pad_l,
                                padding_right=pad_r,
                                font_size=child.style.font_size,
                                bold=child.style.bold,
                                align=resolved_align,
                                opacity=node.style.opacity,
                                has_shadow=node.style.has_shadow,
                                has_gradient=node.style.has_gradient,
                            ),
                            text=txt,
                            attrs={**node.attrs, **child.attrs},
                            interaction=node.interaction or child.interaction,
                            paint_order=node.paint_order,
                            ancestor_ids=node.ancestor_ids,
                        )
                    )
                    continue
        out.append(node)
    return out


def _promote_leaf_and_spatial_controls(nodes: list[DesignNode]) -> list[DesignNode]:
    """Promote styled leaf boxes and resolve spatial HMI control groups (zero naming dependency).

    1. Single-node styled text boxes (e.g. HTML `<div class="ybox3">108</div>` or `<div class="sbtn">+</div>`)
       follow the same stepper-button / numeric-field / static-badge rules as folded Ardot/Figma containers.
    2. Horizontal stepper trios (`[−] [N] [+]` or `[N] [+] [−]`) ensure the numeric box is an editable
       `input_number` (`InOutput`) and the +/- controls are `button`.
    3. Horizontal consecutive-integer option rows (`>= 3` identical-size boxes like `[1] [2] [3] [4] ...`)
       not attached to a stepper are promoted from `input_number` to `button` (segmented selector).
    4. Read-only numeric displays (warm-yellow readouts or `读数`/`显示`/`实际`/`计算` names) receive
       `data-hmi-edit-mode="Output"` so `NumberIOField` compiles with `EditMode::Output = 2`.
    """
    # Pass 1: Single-node styled leaf text boxes (HTML/CSS divs/spans with bg or border)
    for node in nodes:
        if node.kind != "text" or node.box is None or _explicit_hmi_type(node):
            continue
        txt = (node.text or "").strip()
        if not txt or "\n" in txt:
            continue
        b = node.box
        has_fill = bool(node.style.bg_color and node.style.bg_color != "transparent")
        has_border = bool(node.style.border_width and node.style.border_width > 0 and node.style.border_color)
        if not (has_fill or has_border):
            # Borderless/transparent leaves: named inputs and value-like numerics are
            # real fields even without a drawn box; static labels stay text.
            if _has_input_name(node.name):
                is_num = bool(_STRICT_NUMERIC_RE.match(txt) or NUMERIC_TEXT_RE.match(txt))
                node.kind = "input_number" if is_num else "input_text"
                node.attrs["data-hmi-transparent-field"] = "1"
                if is_num and _is_readonly_numeric_style(node.name, node.style.bg_color, node.attrs):
                    node.attrs["data-hmi-edit-mode"] = "Output"
                continue
            if _is_value_like_transparent_numeric(node, nodes):
                node.kind = "input_number"
                node.attrs["data-hmi-transparent-field"] = "1"
                node.attrs["data-hmi-edit-mode"] = "Output"
                node.attrs["data-hmi-transparent-numeric"] = "1"
            continue
        if _has_static_badge_name(node.name) and not _has_button_name(node.name) and not _has_input_name(node.name):
            continue
        if txt in STEPPER_SYMBOLS and 16.0 <= b.width <= 96.0 and 16.0 <= b.height <= 96.0:
            node.kind = "button"
            node.style.align = "center"
            continue
        if _STRICT_NUMERIC_RE.match(txt):
            is_tiny_badge = not has_border and max(b.width, b.height) <= 32.0 and abs(b.width - b.height) <= 4.0
            if not is_tiny_badge and (
                _has_input_name(node.name)
                or (has_border and 20.0 <= b.height <= 64.0 and 22.0 <= b.width <= 320.0)
                or (has_fill and 22.0 <= b.height <= 60.0 and b.width >= 40.0 and b.width >= b.height * 1.15)
            ):
                node.kind = "input_number"
                if not node.style.align:
                    node.style.align = "center"

    # Pass 2: Identify nodes adjacent to +/- stepper buttons (editable numeric fields)
    stepper_indices: set[int] = set()
    for i, node in enumerate(nodes):
        if node.box is None:
            continue
        txt = (node.text or "").strip()
        if node.kind == "button" and txt in {"+", "-", "−", "－", "＋"}:
            stepper_indices.add(i)

    editable_stepper_nums: set[int] = set()
    for i, node in enumerate(nodes):
        if node.kind != "input_number" or node.box is None:
            continue
        nb = node.box
        ncy = nb.y + nb.height / 2.0
        for si in stepper_indices:
            sb = nodes[si].box
            if sb is None:
                continue
            scy = sb.y + sb.height / 2.0
            if abs(ncy - scy) > max(12.0, nb.height * 0.4):
                continue
            h_gap = max(nb.x - sb.right, sb.x - nb.right)
            if -2.0 <= h_gap <= 22.0:
                editable_stepper_nums.add(i)
                node.attrs["data-hmi-edit-mode"] = "InOutput"
                break

    # Pass 3: Horizontal consecutive-integer option selector rows ([1] [2] [3] ...) -> button
    num_candidates = [
        i
        for i, n in enumerate(nodes)
        if n.kind == "input_number"
        and i not in editable_stepper_nums
        and n.box is not None
        and not _explicit_hmi_type(n)
        and not n.attrs.get("data-hmi-transparent-numeric")
        and re.match(r"^\d{1,2}$", (n.text or "").strip())
    ]
    used_in_row: set[int] = set()
    for i in num_candidates:
        if i in used_in_row:
            continue
        ni = nodes[i]
        bi = ni.box
        assert bi is not None
        # Collect all numeric candidates on the same horizontal row with matching size
        row_group = [
            j
            for j in num_candidates
            if j not in used_in_row
            and nodes[j].box is not None
            and abs(nodes[j].box.y - bi.y) <= 3.5
            and abs(nodes[j].box.width - bi.width) <= 3.0
            and abs(nodes[j].box.height - bi.height) <= 3.0
        ]
        if len(row_group) < 3:
            continue
        row_group.sort(key=lambda idx: nodes[idx].box.x)  # type: ignore[union-attr]
        # Verify compact horizontal chain & consecutive small integers (e.g. 1,2,3,4... or 0,1,2,3...)
        vals = [int((nodes[idx].text or "0").strip()) for idx in row_group]
        gaps = [
            nodes[row_group[k + 1]].box.x - nodes[row_group[k]].box.right  # type: ignore[union-attr]
            for k in range(len(row_group) - 1)
        ]
        if (
            vals[0] in (0, 1)
            and all(vals[k + 1] == vals[k] + 1 for k in range(len(vals) - 1))
            and all(-2.0 <= g <= 28.0 for g in gaps)
        ):
            for idx in row_group:
                nodes[idx].kind = "button"
                nodes[idx].style.align = "center"
                used_in_row.add(idx)

    # Pass 4: Mark read-only numeric displays with EditMode::Output
    for i, node in enumerate(nodes):
        if node.kind != "input_number" or i in editable_stepper_nums:
            continue
        if _is_readonly_numeric_style(node.name, node.style.bg_color, node.attrs):
            node.attrs["data-hmi-edit-mode"] = "Output"

    # Pass 5: Flag low-confidence widget type judgments so the caller can ask the user.
    # High-confidence signals (explicit annotation, naming keywords, interaction, stepper
    # adjacency, segmented option rows) never raise a question.
    for i, node in enumerate(nodes):
        if _explicit_hmi_type(node) or i in used_in_row:
            continue
        if node.kind == "button":
            if (
                _has_button_name(node.name)
                or node.interaction is not None
                or (node.text or "").strip() in STEPPER_SYMBOLS
                or _has_static_badge_name(node.name)
            ):
                continue
            _mark_uncertain(
                node,
                reason="rounded_short_text_without_naming",
                candidates=("button", "text"),
                recommended="button",
            )
        elif node.kind == "input_number":
            if (
                _has_input_name(node.name)
                or node.attrs.get("data-hmi-edit-mode")
                or _has_adjacent_stepper(node, nodes)
            ):
                continue
            _mark_uncertain(
                node,
                reason="numeric_box_without_naming_or_stepper",
                candidates=("number_field", "number_field:output", "text"),
                recommended="number_field",
            )
        elif node.kind == "text":
            # Borderless numerics without strong spatial evidence may be KPI readouts
            # or static labels; let the user confirm instead of silently emitting text.
            if _is_transparent_numeric_text(node) and not _is_inside_badge_shape(node, nodes):
                _mark_uncertain(
                    node,
                    reason="transparent_numeric_text",
                    candidates=("number_field:output", "number_field", "text"),
                    recommended="number_field:output",
                )
            elif _is_value_like_plain_text(node, nodes):
                # Character display/input without a drawn box: could be a StringIOField
                # or a symbolic dropdown; ask the user instead of freezing it as text.
                txt = (node.text or "").strip()
                if TIME_TEXT_RE.search(txt):
                    _mark_uncertain(
                        node,
                        reason="value_like_datetime_text",
                        candidates=("datetime", "string_field", "text"),
                        recommended="datetime",
                    )
                elif NUMERIC_TEXT_RE.match(txt):
                    _mark_uncertain(
                        node,
                        reason="value_like_numeric_text",
                        candidates=("number_field:output", "number_field", "text"),
                        recommended="number_field:output",
                    )
                else:
                    _mark_uncertain(
                        node,
                        reason="value_like_string_text",
                        candidates=("string_field", "symbolic_io_field", "text"),
                        recommended="string_field",
                    )

    return nodes


def normalize_ir(doc: DesignDocument) -> tuple[DesignDocument, dict[str, int], list[str]]:
    """Stage 4 (`normalize_ir`): prune layout wrappers, cull occluded layers, and fold composite widgets."""
    stats = {
        "raw_node_count": 0,
        "pruned_container_count": 0,
        "occluded_node_count": 0,
        "merged_composite_count": 0,
    }
    norm_warnings: list[str] = []

    def _count_raw(items: list[DesignNode]) -> int:
        c = 0
        for item in items:
            c += 1 + _count_raw(item.children)
        return c

    norm_pages: list[DesignPage] = []
    for page in doc.pages:
        stats["raw_node_count"] += _count_raw(page.nodes)
        pg_copy = DesignPage(
            page_key=page.page_key,
            page_name=page.page_name,
            width=page.width,
            height=page.height,
            bg_color=page.bg_color,
            origin_x=page.origin_x,
            origin_y=page.origin_y,
            nodes=[],
            source_meta=dict(page.source_meta),
        )
        flat = _flatten_page_tree(page.nodes, page=pg_copy, stats=stats, warnings=norm_warnings)
        unoccluded = _cull_occluded_nodes(flat, stats)
        folded = _fold_sibling_composites(unoccluded, stats)
        pg_copy.nodes = _promote_leaf_and_spatial_controls(folded)
        norm_pages.append(pg_copy)

    return DesignDocument(source_tool=doc.source_tool, title=doc.title, pages=norm_pages, tokens=dict(doc.tokens)), stats, norm_warnings


def _sanitize_widget_name(raw: str, used: set[str], fallback_idx: int) -> str:
    clean = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "_", (raw or "").strip()).strip("_")
    if not clean:
        clean = f"Widget_{fallback_idx}"
    base = clean
    suffix = 2
    while clean in used:
        clean = f"{base}_{suffix}"
        suffix += 1
    used.add(clean)
    return clean


#: Widget types a user decision may force, plus ``:output``/``:input`` number_field variants.
#: Mirrors the V1R7C03SPC2 profile's ``load_widget_catalog()`` (catalog.json + all
#: native_templates.json entries = 59 types); a unit test locks the two together.
DECISION_TYPES: frozenset[str] = frozenset(
    {
        "alarm_bar",
        "alarm_query_view",
        "alarm_view",
        "array_table_view",
        "bar",
        "bar_code",
        "bezier",
        "bit_button",
        "bit_indicator",
        "button",
        "c_watch_pin",
        "canvas",
        "card",
        "data_view",
        "database_view",
        "datetime",
        "dyn_curve",
        "ellipse",
        "embed_screen_view",
        "file_browser_view",
        "flow_block",
        "gauge",
        "gif_display",
        "graphic_io_field",
        "graphic_switch",
        "graphics_view",
        "group_data_view",
        "ino_meter",
        "io_monitor_view",
        "knob",
        "led_light",
        "line",
        "meter",
        "number_field",
        "operation_record_view",
        "pie_chart",
        "polygon",
        "polyline",
        "progress_bar",
        "qr_code",
        "recipe_view",
        "rect",
        "report_view",
        "round_progress_bar",
        "set_iot_wifi_ip",
        "simple_graphics_view",
        "slider",
        "string_field",
        "symbolic_io_field",
        "table",
        "tag_monitor_view",
        "text",
        "text_switch",
        "timer",
        "trend_view",
        "user_view",
        "word_button",
        "word_indicator",
        "xy_curve",
    }
)


def _describe_classification_question(
    node: DesignNode,
    *,
    recommended: str,
    box: DesignBox,
) -> str:
    """Build a ready-to-ask confirmation sentence for one uncertain widget."""
    label = (node.text or "").strip() or (node.name or "").strip() or node.node_id
    size = f"{round(box.width)}×{round(box.height)}"
    if node.attrs.get("data-hmi-uncertain-reason") == "rounded_short_text_without_naming":
        return f"「{label}」({size}) 是原生按钮 button，还是静态文本 text？推荐 {recommended}。"
    if node.attrs.get("data-hmi-uncertain-reason") == "value_like_string_text":
        return (
            f"「{label}」({size}) 是动态文本域 string_field、符号 IO symbolic_io_field，"
            f"还是静态文本 text？推荐 {recommended}。"
        )
    if node.attrs.get("data-hmi-uncertain-reason") == "value_like_datetime_text":
        return (
            f"「{label}」({size}) 是动态时钟/日期时间 datetime、动态文本 string_field，"
            f"还是静态文本 text？推荐 {recommended}。"
        )
    return (
        f"「{label}」({size}) 是数字输入框 number_field、只读数值显示 number_field:output，"
        f"还是静态文本 text？推荐 {recommended}。"
    )


def _lookup_type_decision(
    node: DesignNode,
    options: ImportOptions,
    widget_name: str,
) -> tuple[str, str] | tuple[None, None]:
    """Resolve a user-confirmed widget type by source node id, source name, or widget name."""
    decisions = options.type_decisions or {}
    for key in (node.node_id, node.name, widget_name):
        if key and str(key) in decisions:
            return str(decisions[str(key)]).strip().lower(), str(key)
    return None, None


def _apply_type_decision_value(node: DesignNode, value: str) -> str | None:
    """Apply a confirmed widget type to ``node``; returns the HMI type or ``None`` if invalid."""
    if value in ("number_field:output", "number_readout", "readout"):
        node.attrs["data-hmi-edit-mode"] = "Output"
        return "number_field"
    if value in ("number_field:input", "number_field:editable"):
        node.attrs["data-hmi-edit-mode"] = "InOutput"
        return "number_field"
    if value == "number_field":
        node.attrs.setdefault("data-hmi-edit-mode", "InOutput")
        return "number_field"
    if value in DECISION_TYPES:
        return value
    return None


def _resolve_widget_type(node: DesignNode) -> str:
    # 1) Explicit HMI annotation (`data-hmi-type` or `[hmi:<type>]`)
    explicit = (node.attrs.get("data-hmi-type") or "").strip().lower()
    if not explicit:
        m = ANNOTATION_TYPE_RE.search(node.name)
        if m:
            explicit = m.group(1).strip().lower()
    if explicit:
        return explicit

    # 2) Explicit normalized kind
    if node.kind == "button":
        return "button"
    if node.kind == "input_number":
        return "number_field"
    if node.kind == "input_text":
        return "string_field"
    if node.kind == "progress":
        return "progress_bar"
    if node.kind == "datetime":
        return "datetime"
    if node.kind == "line":
        return "line"
    if node.kind == "ellipse":
        return "ellipse"
    if node.kind == "image":
        img_src = str(node.attrs.get("data-hmi-image-src") or "").strip()
        if img_src and Path(img_src).is_file():
            return "graphics_view"
        return "_skip_image"
    if node.kind == "vector":
        b = node.box
        if b is not None and not node.style.bg_color:
            short_side = max(1.0, min(b.width, b.height))
            long_side = max(b.width, b.height)
            if long_side / short_side >= 4.5:
                return "line"
        return "_skip_vector"

    # 3) Geometry & text inference
    b = node.box
    if b is not None:
        if node.kind in ("rect", "frame") and (b.width <= 3.5 or b.height <= 3.5) and not (node.text or "").strip():
            return "line"
        if (
            node.kind in ("rect", "frame")
            and node.style.border_radius
            and node.style.border_radius >= min(b.width, b.height) / 2.0 - 0.5
            and abs(b.width - b.height) <= 2.0
            and not (node.text or "").strip()
        ):
            return "ellipse"
    if node.kind == "text":
        txt = (node.text or "").strip()
        if any(kw in node.name.lower() for kw in CLOCK_KEYWORDS) and TIME_TEXT_RE.search(txt):
            return "datetime"
        return "text"
    return "card"


def _extract_node_actions(
    node: DesignNode,
    *,
    wtype: str,
    page_lookup: dict[str, str],
    is_multi_page: bool,
) -> tuple[str | None, str | None, bool, list[EventSpec]]:
    nav_to: str | None = None
    open_popup: str | None = None
    nav_back = False
    events: list[EventSpec] = []

    if node.interaction is not None:
        act = node.interaction
        if act.action_type == "navigate_back":
            nav_back = True
        elif act.action_type == "open_popup" and act.target_page:
            open_popup = page_lookup.get(act.target_page, act.target_page)
        elif act.action_type == "navigate" and act.target_page:
            nav_to = page_lookup.get(act.target_page, act.target_page)

    m_nav = ANNOTATION_NAV_RE.search(node.name)
    if m_nav:
        tgt = m_nav.group(1).strip()
        nav_to = page_lookup.get(tgt, tgt)
    m_pop = ANNOTATION_POPUP_RE.search(node.name)
    if m_pop:
        tgt = m_pop.group(1).strip()
        open_popup = page_lookup.get(tgt, tgt)

    # Multi-page convenience: auto-bind nav buttons whose text matches another page name
    if (
        nav_to is None
        and open_popup is None
        and not nav_back
        and is_multi_page
        and wtype in ("button", "bit_button")
        and (node.text or "").strip()
    ):
        txt = (node.text or "").strip()
        if txt in page_lookup:
            nav_to = page_lookup[txt]

    return nav_to, open_popup, nav_back, events


def _estimate_qt_text_width(text: str, eff_fs: float) -> float:
    """Estimate Qt 5 `TextField` width for single/multi-line labels including QLabel padding."""
    max_line_w = 0.0
    for line in text.split("\n"):
        line_w = sum(eff_fs * (1.06 if ord(ch) > 127 else 0.62) for ch in line)
        if line_w > max_line_w:
            max_line_w = line_w
    return max_line_w + 10.0


def _find_enclosing_centered_badge(
    node: DesignNode,
    box: DesignBox,
    widgets: list[WidgetSpec],
    all_nodes: list[DesignNode],
) -> WidgetSpec | None:
    """Return the smallest directly enclosing badge/chip shape when `node` is its sole centered text.

    Design tools (Ardot/Figma/HTML) often store a tight auto-width text node (with default
    `align='left'`) visually centered inside a circle or rounded-square badge via parent
    Auto-Layout. In InoTouchPad, `TextField` adds a fixed 4px left inset when left-aligned,
    which visibly pushes single digits/icons to the right inside small badges. Promoting such
    sole centered text overlays to `align='center'` symmetrically around the badge center
    cancels the left/right inset identically across all font sizes and badge diameters.
    """
    cx = box.x + box.width / 2.0
    cy = box.y + box.height / 2.0
    best: WidgetSpec | None = None
    best_area = float("inf")

    for bg in widgets:
        if bg.type not in ("ellipse", "card", "rect"):
            continue
        if bg.width is None or bg.height is None:
            continue
        bw = float(bg.width)
        bh = float(bg.height)
        if bw < 12.0 or bh < 12.0 or bw > 320.0 or bh > 96.0:
            continue
        has_fill = isinstance(bg.bg_color, str) and bg.bg_color.startswith("#")
        has_border = bool(bg.border_width and bg.border_width > 0)
        if not (has_fill or has_border):
            continue
        bx = float(bg.x)
        by = float(bg.y)
        if (
            box.x < bx - 3.0
            or box.right > bx + bw + 3.0
            or box.y < by - 4.0
            or box.bottom > by + bh + 4.0
        ):
            continue
        bg_cx = bx + bw / 2.0
        bg_cy = by + bh / 2.0
        if abs(cx - bg_cx) > max(3.5, bw * 0.14):
            continue
        if abs(cy - bg_cy) > max(3.5, bh * 0.18):
            continue
        if (
            node.style.align in ("left", "right")
            and bw >= 60.0
            and box.width >= bw * 0.72
        ):
            continue
        area = bw * bh
        if area < best_area:
            best_area = area
            best = bg

    if best is None:
        return None

    bx = float(best.x)
    by = float(best.y)
    bw = float(best.width)
    bh = float(best.height)
    bg_box = DesignBox(x=bx, y=by, width=bw, height=bh)

    for other in all_nodes:
        if other is node or other.box is None:
            continue
        ob = other.box
        # Skip the badge background node itself or any ancestor container enclosing the badge
        if (
            abs(ob.x - bx) <= 2.5
            and abs(ob.y - by) <= 2.5
            and abs(ob.width - bw) <= 2.5
            and abs(ob.height - bh) <= 2.5
        ):
            continue
        if ob.contains(bg_box, tol=2.5):
            continue
        ocx = ob.x + ob.width / 2.0
        ocy = ob.y + ob.height / 2.0
        if (
            bx - 1.0 <= ocx <= bx + bw + 1.0
            and by - 1.0 <= ocy <= by + bh + 1.0
            and ob.width <= bw + 2.5
            and ob.height <= bh + 2.5
        ):
            return None

    return best


def map_document_to_dsl(
    doc: DesignDocument,
    options: ImportOptions,
    stats: dict[str, int],
) -> tuple[ScreenSpec | ProjectSpec, ImportReport]:
    """Stage 5 (`map_to_dsl`): convert normalized DesignDocument into ScreenSpec / ProjectSpec + ImportReport."""
    warnings: list[str] = []
    node_mappings: list[dict[str, Any]] = []
    total_emitted = 0
    questions: list[dict[str, Any]] = []

    page_lookup: dict[str, str] = {}
    for pg in doc.pages:
        page_lookup[pg.page_key] = pg.page_key
        page_lookup[pg.page_name] = pg.page_key
        if pg.source_meta.get("root_node_id"):
            page_lookup[str(pg.source_meta["root_node_id"])] = pg.page_key

    screens: list[ScreenSpec] = []
    for pg in doc.pages:
        used_names: set[str] = set()
        widgets: list[WidgetSpec] = []

        for idx, node in enumerate(pg.nodes, start=1):
            b = node.box
            if b is None:
                warnings.append(
                    f"Dropped {node.kind} node {node.name!r} ({node.node_id}) with missing bounding box."
                )
                continue
            wname = _sanitize_widget_name(node.name, used_names, idx)
            wtype = _resolve_widget_type(node)
            decision_value, decision_key = _lookup_type_decision(node, options, wname)
            if decision_value is not None:
                decided_type = _apply_type_decision_value(node, decision_value)
                if decided_type is None:
                    warnings.append(
                        f"Ignored unsupported type decision {decision_value!r} for {node.name!r} "
                        f"({decision_key}); keeping inferred type {wtype!r}."
                    )
                else:
                    wtype = decided_type
            elif node.attrs.get("data-hmi-confidence") == "low":
                questions.append(
                    {
                        "id": f"q{len(questions) + 1:02d}",
                        "page": pg.page_key,
                        "source_id": node.node_id,
                        "source_name": node.name,
                        "widget_name": wname,
                        "bbox": [round(b.x, 1), round(b.y, 1), max(1.0, round(b.width, 1)), max(1.0, round(b.height, 1))],
                        "text": (node.text or "").strip()[:60],
                        "current_guess": wtype,
                        "candidates": [
                            c
                            for c in str(node.attrs.get("data-hmi-candidates") or "").split(",")
                            if c
                        ],
                        "recommended": node.attrs.get("data-hmi-recommended") or wtype,
                        "reason": node.attrs.get("data-hmi-uncertain-reason") or "",
                        "ask": _describe_classification_question(
                            node,
                            recommended=str(node.attrs.get("data-hmi-recommended") or wtype),
                            box=b,
                        ),
                    }
                )
            if wtype == "_skip_vector":
                warnings.append(
                    f"Skipped unsupported complex VECTOR path {node.name!r} ({round(b.width, 1)}x{round(b.height, 1)})."
                )
                continue
            if wtype == "_skip_image":
                warnings.append(
                    f"Skipped unsupported IMAGE/SVG node {node.name!r} ({round(b.width, 1)}x{round(b.height, 1)})."
                )
                continue
            st = node.style
            if st.has_shadow:
                warnings.append(f"Dropped box-shadow on {wname!r} (not supported by Qt 5 QSS).")
            if st.has_gradient:
                fallback_col = st.bg_color or st.fill_color or st.border_color or st.color or "none"
                warnings.append(f"Degraded gradient fill on {wname!r} to solid color {fallback_col}.")

            rx = round(b.x, 1)
            ry = round(b.y, 1)
            rw = max(1.0, round(b.width, 1))
            rh = max(1.0, round(b.height, 1))

            nav_to, open_popup, nav_back, events = _extract_node_actions(
                node,
                wtype=wtype,
                page_lookup=page_lookup,
                is_multi_page=len(doc.pages) > 1,
            )

            tag_id = -1
            if node.attrs.get("data-hmi-tag", "").isdigit():
                tag_id = int(node.attrs["data-hmi-tag"])
            else:
                m_tag = ANNOTATION_TAG_RE.search(node.name)
                if m_tag:
                    tag_id = int(m_tag.group(1))

            pad_l = st.padding_left if (st.padding_left and st.padding_left > 5) else None
            pad_r = st.padding_right if (st.padding_right and st.padding_right > 5) else None
            sym_pad_x = pad_l if (pad_l is not None and pad_l == pad_r) else None

            def _emit_mapped_widget(item_w: WidgetSpec, *, item_name: str | None = None) -> None:
                nonlocal total_emitted
                widgets.append(item_w)
                total_emitted += 1
                node_mappings.append(
                    {
                        "page": pg.page_key,
                        "source_id": node.node_id,
                        "source_name": node.name,
                        "source_kind": node.kind,
                        "hmi_type": item_w.type,
                        "widget_name": item_name or item_w.name,
                        "bbox": [rx, ry, rw, rh],
                    }
                )

            if wtype == "line":
                if abs(node.rotation) > 1e-2 and node.raw_width is not None and node.raw_height is not None:
                    import math
                    cx = b.x + b.width / 2.0
                    cy = b.y + b.height / 2.0
                    length = max(node.raw_width, node.raw_height, 1.0)
                    # Unrotated vertical lines (raw_width <= 3) point along -90..+90 from vertical;
                    # horizontal lines point along 0 deg rotated by node.rotation.
                    base_angle = -math.pi / 2.0 if node.raw_width <= 3.0 else 0.0
                    theta = base_angle + math.radians(node.rotation)
                    dx_half = (length / 2.0) * math.cos(theta)
                    dy_half = (length / 2.0) * math.sin(theta)
                    lx1 = round(cx - dx_half, 1)
                    ly1 = round(cy - dy_half, 1)
                    lx2 = round(cx + dx_half, 1)
                    ly2 = round(cy + dy_half, 1)
                elif node.kind == "vector":
                    lx1, ly1, lx2, ly2 = rx, round(ry + rh, 1), round(rx + rw, 1), ry
                else:
                    is_horiz = b.width >= b.height
                    lx1, ly1 = rx, ry
                    lx2 = round(rx + rw, 1) if is_horiz else rx
                    ly2 = ry if is_horiz else round(ry + rh, 1)
                w = WidgetSpec(
                    type="line",
                    name=wname,
                    x=lx1,
                    y=ly1,
                    x2=lx2,
                    y2=ly2,
                    color=st.border_color or st.bg_color or "#CBD5E1",
                    border_width=max(1, int(st.border_width or round(min(b.width, b.height)) or 1)),
                    border_style=st.border_style,
                )
            elif wtype in ("card", "rect", "ellipse"):
                has_fill = bool(st.bg_color)
                if wtype in ("card", "rect") and st.border_sides is not None and st.border_color:
                    if has_fill:
                        _emit_mapped_widget(
                            WidgetSpec(
                                type=wtype,
                                name=wname,
                                x=rx,
                                y=ry,
                                width=rw,
                                height=rh,
                                bg_color=st.bg_color,
                                border_color=st.border_color,
                                border_width=0,
                                border_radius=st.border_radius if st.border_radius is not None else 0,
                            )
                        )
                    side_specs = [
                        ("top", rx, ry, round(rx + rw, 1), ry, st.border_sides[0]),
                        ("bottom", rx, min(round(pg.height - max(1.0, st.border_sides[2] * 0.5), 1), round(ry + rh - max(1.0, st.border_sides[2] * 0.5), 1)), round(rx + rw, 1), min(round(pg.height - max(1.0, st.border_sides[2] * 0.5), 1), round(ry + rh - max(1.0, st.border_sides[2] * 0.5), 1)), st.border_sides[2]),
                        ("left", rx, ry, rx, round(ry + rh, 1), st.border_sides[3]),
                        ("right", min(round(pg.width - max(1.0, st.border_sides[1] * 0.5), 1), round(rx + rw - max(1.0, st.border_sides[1] * 0.5), 1)), ry, min(round(pg.width - max(1.0, st.border_sides[1] * 0.5), 1), round(rx + rw - max(1.0, st.border_sides[1] * 0.5), 1)), round(ry + rh, 1), st.border_sides[1]),
                    ]
                    for side_tag, sx1, sy1, sx2, sy2, side_w in side_specs:
                        if side_w <= 0:
                            continue
                        sname = _sanitize_widget_name(f"{wname}_{side_tag}", used_names, idx)
                        _emit_mapped_widget(
                            WidgetSpec(
                                type="line",
                                name=sname,
                                x=sx1,
                                y=sy1,
                                x2=sx2,
                                y2=sy2,
                                color=st.border_color,
                                border_width=max(1, int(side_w)),
                                border_style=st.border_style,
                            ),
                            item_name=sname,
                        )
                    continue
                w = WidgetSpec(
                    type=wtype,
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    bg_color=st.bg_color if has_fill else "transparent",
                    border_color=st.border_color or st.bg_color or "#CBD5E1",
                    border_width=(
                        max(1, st.border_width)
                        if st.border_width is not None
                        else (1 if st.border_color else 0)
                    ),
                    border_style=st.border_style,
                    border_radius=st.border_radius if st.border_radius is not None else 0,
                )
            elif wtype in ("number_field", "string_field"):
                txt = (node.text or node.value or "").strip()
                decimals = 0
                if wtype == "number_field" and "." in txt:
                    decimals = len(txt.split(".", 1)[1].rstrip("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ% "))
                num_digits = len(re.sub(r"[^0-9.]", "", txt))
                max_len = max(4, min(12, num_digits + 1)) if wtype == "number_field" else None
                has_bd = bool(st.border_width and st.border_width > 0)
                is_transparent_field = bool(node.attrs.get("data-hmi-transparent-field"))
                field_bg = st.bg_color if st.bg_color else (
                    "transparent" if (has_bd or is_transparent_field) else "#FFFFFF"
                )
                field_extra: dict[str, Any] = {}
                if wtype == "number_field":
                    raw_edit_mode = str(node.attrs.get("data-hmi-edit-mode") or "").strip()
                    if raw_edit_mode in ("Input", "InOutput", "Output"):
                        field_extra["editMode"] = raw_edit_mode
                field_border_width = 0 if is_transparent_field else (
                    st.border_width if st.border_width is not None else 1
                )
                field_border_color = st.border_color or (
                    None if is_transparent_field else "#C5D5E2"
                )
                field_border_radius = 0 if is_transparent_field else (
                    st.border_radius if st.border_radius is not None else 6
                )
                w = WidgetSpec(
                    type=wtype,
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    text=txt or ("0" if wtype == "number_field" else ""),
                    decimals=decimals if wtype == "number_field" else None,
                    max_length=max_len,
                    color=st.color or "#16232E",
                    bg_color=field_bg,
                    border_color=field_border_color,
                    border_width=field_border_width,
                    border_style=st.border_style,
                    border_radius=field_border_radius,
                    padding_x=sym_pad_x,
                    padding_left=pad_l if sym_pad_x is None else None,
                    padding_right=pad_r if sym_pad_x is None else None,
                    font_size=st.font_size or 14,
                    bold=st.bold,
                    align=st.align or ("right" if wtype == "number_field" else "left"),
                    tag_id=tag_id,
                    extra=field_extra,
                )
            elif wtype in ("button", "bit_button", "word_button"):
                has_fill = bool(st.bg_color)
                has_bd = bool(st.border_width and st.border_color)
                w = WidgetSpec(
                    type=wtype,
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    text=(node.text or "").strip(),
                    color=st.color or "#16232E",
                    bg_color=st.bg_color if has_fill else "transparent",
                    border_color=st.border_color if has_bd else (st.bg_color or "transparent"),
                    border_width=st.border_width if has_bd else 0,
                    border_style=st.border_style if has_bd else None,
                    border_radius=st.border_radius if st.border_radius is not None else 0,
                    font_size=st.font_size or 13,
                    bold=st.bold,
                    align=st.align or "center",
                    tag_id=tag_id,
                    navigate_to=nav_to,
                    open_popup=open_popup,
                    navigate_back=nav_back,
                    events=events,
                )
            elif wtype == "datetime":
                dt_fs = st.font_size or 13
                dt_align = st.align or "right"
                dt_info = _infer_datetime_display((node.text or "").strip())
                pad_extra = (pad_l or 0) + (pad_r or 0)
                min_dt_w = round(dt_fs * (float(dt_info["est_chars"]) * 0.72 + 1.0) + pad_extra, 1)
                min_dt_h = max(24.0, round(dt_fs * 1.55 + 6.0, 1))
                dtx, dty, dtw, dth = rx, ry, max(rw, min_dt_w), max(rh, min_dt_h)
                if rw < min_dt_w:
                    extra_w = min_dt_w - rw
                    if dt_align == "right":
                        dtx = max(0.0, round(rx + rw - min_dt_w, 1))
                        dtw = round(min(float(pg.width) - dtx, min_dt_w), 1)
                    elif dt_align == "center":
                        dtx = max(0.0, round(rx - extra_w / 2.0, 1))
                        dt_right = min(float(pg.width), round(dtx + min_dt_w, 1))
                        dtx = max(0.0, round(dt_right - min_dt_w, 1))
                        dtw = round(dt_right - dtx, 1)
                    else:
                        dtx = max(0.0, rx)
                        dtw = round(min(float(pg.width) - dtx, min_dt_w), 1)
                if dth > rh:
                    cy = ry + rh / 2.0
                    dty = max(0.0, min(round(float(pg.height) - dth, 1), round(cy - dth / 2.0, 1)))
                    dth = min(dth, round(float(pg.height) - dty, 1))
                has_bd = bool(st.border_width and st.border_width > 0 and st.border_color)
                w = WidgetSpec(
                    type="datetime",
                    name=wname,
                    x=dtx,
                    y=dty,
                    width=dtw,
                    height=dth,
                    color=st.color or "#FFFFFF",
                    bg_color=st.bg_color or "transparent",
                    border_color=st.border_color if has_bd else None,
                    border_width=st.border_width if has_bd else 0,
                    border_style=st.border_style if has_bd else None,
                    border_radius=st.border_radius if st.border_radius is not None else 0,
                    padding_x=sym_pad_x,
                    padding_left=pad_l if sym_pad_x is None else None,
                    padding_right=pad_r if sym_pad_x is None else None,
                    font_size=dt_fs,
                    bold=st.bold,
                    align=dt_align,
                    show_date=dt_info["has_date"],
                    show_time=dt_info["has_time"],
                    show_weekday=dt_info["has_weekday"] if dt_info["has_weekday"] else None,
                    date_format=dt_info["date_format"],
                    time_format=dt_info["time_format"],
                    tag_id=tag_id,
                )
            elif wtype == "progress_bar":
                def _opt_float(key: str, fallback: str | None = None) -> float | None:
                    raw_s = node.attrs.get(key)
                    if raw_s is None:
                        raw_s = fallback
                    if raw_s is None:
                        return None
                    try:
                        return float(str(raw_s).strip())
                    except ValueError:
                        return None

                def _opt_bool(key: str) -> bool | None:
                    raw_s = node.attrs.get(key)
                    if raw_s is None:
                        return None
                    return str(raw_s).strip().lower() in ("1", "true", "yes")

                pb_orient = (node.attrs.get("data-hmi-orientation") or "").strip().lower() or None
                if pb_orient is None and rh > rw * 1.3:
                    pb_orient = "vertical"
                pb_min = _opt_float("data-hmi-min")
                pb_max = _opt_float("data-hmi-max")
                pb_val = _opt_float("data-hmi-value", node.value)
                pb_fmt = node.attrs.get("data-hmi-format") or None
                pb_tvis = _opt_bool("data-hmi-text-visible")
                pb_inv = _opt_bool("data-hmi-inverted")
                pb_dec = _opt_bool("data-hmi-show-decimal")

                w = WidgetSpec(
                    type="progress_bar",
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    color=st.color or "#16232E",
                    bg_color=st.bg_color or "#E2E8F0",
                    fill_color=st.fill_color or "#0078D4",
                    border_color=st.border_color or "#CBD5E1",
                    border_width=st.border_width if st.border_width is not None else 1,
                    border_radius=st.border_radius if st.border_radius is not None else 6,
                    font_size=st.font_size,
                    bold=st.bold,
                    align=st.align,
                    value=pb_val,
                    min_value=pb_min,
                    max_value=pb_max,
                    text_visible=pb_tvis,
                    orientation=pb_orient,
                    inverted=pb_inv,
                    format=pb_fmt,
                    show_decimal=pb_dec,
                    tag_id=tag_id,
                )
            elif wtype == "graphics_view":
                img_src = str(node.attrs.get("data-hmi-image-src") or "").strip()
                w = WidgetSpec(
                    type="graphics_view",
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    extra={"pixmapName": img_src} if img_src else {},
                )
            elif wtype == "text":  # plain text (including solid-background pill/chip text)
                txt = (node.text or "").strip()
                fs = st.font_size or 13
                t_align = st.align or "left"
                is_transparent_plain = (not st.bg_color or st.bg_color == "transparent") and not (
                    st.border_width and st.border_width > 0
                )
                tx, ty, tw, th = rx, ry, rw, rh
                if is_transparent_plain and txt:
                    eff_fs = float(max(fs, 13))
                    desired_w = max(rw, round(_estimate_qt_text_width(txt, eff_fs), 1))
                    if "\n" not in txt:
                        target_h = max(rh, round(max(eff_fs * 1.7, 22.0), 1))
                    else:
                        line_cnt = txt.count("\n") + 1
                        target_h = max(rh, round(line_cnt * max(eff_fs * 1.45, 18.0) + 4.0, 1))

                    enclosing_badge = _find_enclosing_centered_badge(node, b, widgets, pg.nodes)
                    if enclosing_badge is not None:
                        t_align = "center"
                        bg_cx = float(enclosing_badge.x) + float(enclosing_badge.width) / 2.0
                        bg_cy = float(enclosing_badge.y) + float(enclosing_badge.height) / 2.0
                        tw = max(float(enclosing_badge.width), desired_w)
                        tx = max(0.0, min(round(float(pg.width) - tw, 1), round(bg_cx - tw / 2.0, 1)))
                        tw = min(tw, round(float(pg.width) - tx, 1))
                        th = max(float(enclosing_badge.height), target_h)
                        ty = max(0.0, min(round(float(pg.height) - th, 1), round(bg_cy - th / 2.0, 1)))
                        th = min(th, round(float(pg.height) - ty, 1))
                    else:
                        pad_w = max(0.0, round(desired_w - rw, 1))
                        min_x = 0.0
                        max_x = float(pg.width)
                        if pad_w > 0.0:
                            for other in pg.nodes:
                                ob = other.box
                                if other is node or ob is None:
                                    continue
                                if ob.height > 80.0 or ob.contains(b, tol=2.0) or b.contains(ob, tol=2.0):
                                    continue
                                if min(ry + rh - 1.0, ob.bottom) > max(ry + 1.0, ob.y):
                                    if ob.x >= rx + rw - 1.0:
                                        max_x = min(max_x, ob.x - 2.0)
                                    elif ob.right <= rx + 1.0:
                                        min_x = max(min_x, ob.right + 2.0)
                            max_x = max(max_x, rx + rw)
                            min_x = min(min_x, rx)
                            if t_align == "center":
                                new_x = max(min_x, round(rx - pad_w / 2.0, 1))
                                new_right = min(max_x, round(rx + rw + pad_w / 2.0, 1))
                            elif t_align == "right":
                                new_x = max(min_x, round(rx - pad_w, 1))
                                new_right = min(max_x, round(rx + rw, 1))
                            else:
                                new_x = max(min_x, rx)
                                new_right = min(max_x, round(rx + rw + pad_w, 1))
                            tx = min(rx, new_x)
                            right_edge = max(rx + rw, new_right)
                            tw = max(rw, round(right_edge - tx, 1))

                        if target_h > rh:
                            cy = ry + rh / 2.0
                            ty = max(0.0, min(round(float(pg.height) - target_h, 1), round(cy - target_h / 2.0, 1)))
                            th = min(target_h, round(float(pg.height) - ty, 1))
                w = WidgetSpec(
                    type="text",
                    name=wname,
                    x=tx,
                    y=ty,
                    width=tw,
                    height=th,
                    text=txt,
                    color=st.color or "#16232E",
                    bg_color=st.bg_color or "transparent",
                    border_color=st.border_color if (st.border_width and st.border_width > 0) else None,
                    border_width=st.border_width if (st.border_width and st.border_width > 0) else None,
                    border_style=st.border_style if (st.border_width and st.border_width > 0) else None,
                    border_radius=st.border_radius,
                    padding_x=sym_pad_x,
                    padding_left=pad_l if sym_pad_x is None else None,
                    padding_right=pad_r if sym_pad_x is None else None,
                    font_size=fs,
                    bold=st.bold,
                    align=t_align,
                )
            else:
                # Native template widget types (symbolic_io_field, table, trend_view,
                # alarm_bar, ...).  Geometry and common visual/text/tag fields pass
                # through; the clipboard/rebuild compiler materializes the native
                # class from the profile's native_templates entry.
                has_bd = bool(st.border_width and st.border_width > 0 and st.border_color)
                w = WidgetSpec(
                    type=wtype,
                    name=wname,
                    x=rx,
                    y=ry,
                    width=rw,
                    height=rh,
                    text=(node.text or "").strip() or None,
                    color=st.color or "#16232E",
                    bg_color=st.bg_color or "transparent",
                    border_color=st.border_color if has_bd else None,
                    border_width=st.border_width if has_bd else 0,
                    border_style=st.border_style if has_bd else None,
                    border_radius=st.border_radius,
                    font_size=st.font_size,
                    bold=st.bold,
                    align=st.align,
                    tag_id=tag_id,
                )

            _emit_mapped_widget(w)

        screens.append(
            ScreenSpec(
                widgets=widgets,
                dsl_version=options.dsl_version,
                project_name=options.project_name,
                screen_name=pg.page_name,
                bg_color=pg.bg_color or "#EEF4F9",
                theme=options.theme,
                canvas=CanvasSpec(width=float(pg.width), height=float(pg.height)),
                screen_key=pg.page_key,
            )
        )

    report = ImportReport(
        source_tool=doc.source_tool,
        page_count=len(screens),
        raw_node_count=stats["raw_node_count"],
        emitted_widget_count=total_emitted,
        pruned_container_count=stats["pruned_container_count"],
        occluded_node_count=stats["occluded_node_count"],
        merged_composite_count=stats["merged_composite_count"],
        warnings=warnings,
        node_mappings=node_mappings,
        classification_questions=questions,
    )

    if len(screens) == 1:
        return screens[0], report

    proj = ProjectSpec(
        screens=screens,
        dsl_version=options.dsl_version,
        project_name=options.project_name,
        theme=options.theme,
        canvas=screens[0].canvas,
        start_screen=screens[0].resolved_key,
    )
    return proj, report
