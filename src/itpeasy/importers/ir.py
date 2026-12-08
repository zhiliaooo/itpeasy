"""Tool-independent Design Intermediate Representation (IR), options, and workflow reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION

VALID_NODE_KINDS = {
    "frame",
    "group",
    "rect",
    "ellipse",
    "line",
    "text",
    "button",
    "input_number",
    "input_text",
    "progress",
    "datetime",
    "image",
    "vector",
    "unknown",
}

VALID_FIT_MODES = {"strict", "fit", "stretch", "preserve"}
VALID_STAGES = (
    "detect_source",
    "extract_ir",
    "canvas_guard",
    "normalize_ir",
    "map_to_dsl",
    "validate_dsl",
    "apply_to_itp",
)


def _clamp_byte(val: float) -> int:
    return max(0, min(255, int(round(val))))


def extract_color_with_alpha(val: Any) -> tuple[str | None, float]:
    """Return `(hex_rrggbb_or_none, alpha_in_0_1)` from Figma/Ardot RGBA dicts, CSS rgb()/rgba(), or hex."""
    if val is None:
        return None, 0.0
    if isinstance(val, dict):
        if val.get("visible") is False:
            return None, 0.0
        top_opacity = float(val["opacity"]) if val.get("opacity") is not None else None
        if "color" in val and isinstance(val["color"], dict):
            rgba = dict(val["color"])
        else:
            rgba = val
        r = rgba.get("r")
        g = rgba.get("g")
        b = rgba.get("b")
        if r is None or g is None or b is None:
            return None, 0.0
        rf, gf, bf = float(r), float(g), float(b)
        a_chan = float(rgba["a"]) if rgba.get("a") is not None else 1.0
        alpha = a_chan * (top_opacity if top_opacity is not None else 1.0)
        alpha = max(0.0, min(1.0, alpha))
        if alpha <= 0.0:
            return None, 0.0
        if max(rf, gf, bf) <= 1.0:
            return f"#{_clamp_byte(rf * 255):02X}{_clamp_byte(gf * 255):02X}{_clamp_byte(bf * 255):02X}", alpha
        return f"#{_clamp_byte(rf):02X}{_clamp_byte(gf):02X}{_clamp_byte(bf):02X}", alpha

    if not isinstance(val, str):
        return None, 0.0
    s = val.strip()
    if not s or s.lower() in ("none", "transparent", "initial", "inherit"):
        return None, 0.0

    m_hex3 = re.fullmatch(r"#([0-9a-fA-F]{3})", s)
    if m_hex3:
        h = m_hex3.group(1)
        return f"#{h[0]*2}{h[1]*2}{h[2]*2}".upper(), 1.0

    m_hex6 = re.fullmatch(r"#([0-9a-fA-F]{6})", s)
    if m_hex6:
        return f"#{m_hex6.group(1).upper()}", 1.0

    m_hex8 = re.fullmatch(r"#([0-9a-fA-F]{8})", s)
    if m_hex8:
        h = m_hex8.group(1).upper()
        a = int(h[6:8], 16) / 255.0
        if a <= 0.0:
            return None, 0.0
        return f"#{h[:6]}", a

    m_rgb = re.fullmatch(
        r"rgba?\(\s*([0-9.]+)\s*[,\s]\s*([0-9.]+)\s*[,\s]\s*([0-9.]+)"
        r"(?:\s*[,/]\s*([0-9.]+%?))?\s*\)",
        s,
        re.IGNORECASE,
    )
    if m_rgb:
        r, g, b = float(m_rgb.group(1)), float(m_rgb.group(2)), float(m_rgb.group(3))
        alpha_raw = m_rgb.group(4)
        alpha = 1.0
        if alpha_raw is not None:
            if alpha_raw.endswith("%"):
                alpha = float(alpha_raw[:-1]) / 100.0
            else:
                alpha = float(alpha_raw)
            alpha = max(0.0, min(1.0, alpha))
            if alpha <= 0.0:
                return None, 0.0
        return f"#{_clamp_byte(r):02X}{_clamp_byte(g):02X}{_clamp_byte(b):02X}", alpha

    return None, 0.0


def blend_hex_over(fg_hex: str, alpha: float, bg_hex: str) -> str:
    """Alpha-blend `fg_hex` (`#RRGGBB`) with `alpha` in `[0, 1]` over opaque `bg_hex`."""
    if alpha >= 0.995:
        return fg_hex
    if alpha <= 0.0:
        return bg_hex
    fr, fg, fb = int(fg_hex[1:3], 16), int(fg_hex[3:5], 16), int(fg_hex[5:7], 16)
    br, bg, bb = int(bg_hex[1:3], 16), int(bg_hex[3:5], 16), int(bg_hex[5:7], 16)
    r = _clamp_byte(fr * alpha + br * (1.0 - alpha))
    g = _clamp_byte(fg * alpha + bg * (1.0 - alpha))
    b = _clamp_byte(fb * alpha + bb * (1.0 - alpha))
    return f"#{r:02X}{g:02X}{b:02X}"


def normalize_color_to_hex(val: Any) -> str | None:
    """Normalize Figma/Ardot RGBA dicts, CSS rgb()/rgba(), or hex strings into `#RRGGBB` (or None if transparent)."""
    hex_col, _alpha = extract_color_with_alpha(val)
    return hex_col


_CSS_COLOR_TOKEN_RE = re.compile(
    r"rgba?\(\s*[0-9.]+\s*[,\s]\s*[0-9.]+\s*[,\s]\s*[0-9.]+(?:\s*[,/]\s*[0-9.]+%?)?\s*\)|#[0-9a-fA-F]{3,8}\b",
    re.IGNORECASE,
)
_CSS_PX_RE = re.compile(r"(-?\d+(?:\.\d+)?)px\b", re.IGNORECASE)
_CSS_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def extract_first_gradient_color(css_val: Any) -> tuple[str | None, float]:
    """Extract the first valid color stop from a CSS gradient string (`linear-gradient(...)`, etc.)."""
    if not isinstance(css_val, str) or "gradient(" not in css_val.lower():
        return None, 0.0
    for match in _CSS_COLOR_TOKEN_RE.finditer(css_val):
        col, alpha = extract_color_with_alpha(match.group(0))
        if col and alpha > 0.0:
            return col, alpha
    return None, 0.0


def parse_css_radius_px(
    val: Any,
    *,
    box_w: float | None = None,
    box_h: float | None = None,
) -> int | None:
    """Parse 1..4-value CSS `border-radius` (px or %) into a single clamped corner radius."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        r = max(0.0, float(val))
    elif isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in ("none", "initial", "inherit"):
            return None
        # Ignore slash secondary elliptical radii (`10px / 5px`)
        primary = s.split("/", 1)[0].strip()
        vals: list[float] = []
        for tok in primary.split():
            tl = tok.lower()
            if tl.endswith("%"):
                m = _CSS_NUM_RE.search(tl)
                if m and box_w is not None and box_h is not None and min(box_w, box_h) > 0:
                    vals.append(min(box_w, box_h) * float(m.group(0)) / 100.0)
                elif m and float(m.group(0)) >= 50.0:
                    vals.append(9999.0)
            else:
                m = _CSS_NUM_RE.search(tl)
                if m:
                    vals.append(max(0.0, float(m.group(0))))
        if not vals:
            return None
        r = max(vals)
    else:
        return None

    if box_w is not None and box_h is not None and min(box_w, box_h) > 0:
        r = min(r, min(box_w, box_h) / 2.0)
    return max(0, int(round(r)))


def parse_css_border_shorthand(val: Any) -> tuple[int | None, str | None, str | None, float]:
    """Parse CSS border shorthand like `'1px dashed #9FB4C6'` -> `(width_px, style, hex_color, alpha)`."""
    if not isinstance(val, str):
        return None, None, None, 0.0
    s = val.strip()
    if not s or s.lower() in ("none", "0", "0px"):
        return 0, "none", None, 0.0

    col_hex: str | None = None
    col_alpha = 0.0
    m_col = _CSS_COLOR_TOKEN_RE.search(s)
    if m_col:
        col_hex, col_alpha = extract_color_with_alpha(m_col.group(0))
        s_wo_col = s[: m_col.start()] + " " + s[m_col.end() :]
    else:
        s_wo_col = s

    width_px: int | None = None
    m_px = _CSS_PX_RE.search(s_wo_col)
    if m_px:
        width_px = max(0, int(round(float(m_px.group(1)))))

    style: str | None = None
    for tok in s_wo_col.lower().split():
        if tok in ("solid", "dashed", "dotted", "double", "none"):
            style = tok
            break
    return width_px, style, col_hex, col_alpha


def parse_css_box_shadow_ring(val: Any) -> tuple[int | None, str | None, float]:
    """Detect crisp zero-offset, zero-blur spread shadows (Tailwind `ring-*`) as `(width_px, hex, alpha)`."""
    if not isinstance(val, str):
        return None, None, 0.0
    s = val.strip()
    if not s or s.lower() == "none":
        return None, None, 0.0

    # Split multiple comma-separated shadows without breaking inside rgb(...) / rgba(...)
    parts: list[str] = []
    depth = 0
    buf: list[str] = []
    for ch in s:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())

    for part in parts:
        if "inset" in part.lower().split():
            continue
        m_col = _CSS_COLOR_TOKEN_RE.search(part)
        if not m_col:
            continue
        col_hex, alpha = extract_color_with_alpha(m_col.group(0))
        if not col_hex or alpha <= 0.0:
            continue
        rest = (part[: m_col.start()] + " " + part[m_col.end() :]).strip()
        nums = [float(m.group(1)) for m in re.finditer(r"(-?\d+(?:\.\d+)?)(?:px)?\b", rest, re.IGNORECASE)]
        if len(nums) >= 4:
            ox, oy, blur, spread = nums[0], nums[1], nums[2], nums[3]
            if abs(ox) <= 0.5 and abs(oy) <= 0.5 and abs(blur) <= 0.5 and spread >= 0.5:
                return max(1, int(round(spread))), col_hex, alpha
    return None, None, 0.0


def parse_css_padding_horizontal(css_map: dict[str, Any]) -> tuple[int | None, int | None]:
    """Extract `(padding_left, padding_right)` in px from a CSS declaration dict."""
    pad_l: float | None = None
    pad_r: float | None = None
    if css_map.get("padding-left") is not None:
        m = _CSS_NUM_RE.search(str(css_map["padding-left"]))
        if m:
            pad_l = float(m.group(0))
    if css_map.get("padding-right") is not None:
        m = _CSS_NUM_RE.search(str(css_map["padding-right"]))
        if m:
            pad_r = float(m.group(0))
    if (pad_l is None or pad_r is None) and css_map.get("padding") is not None:
        nums = [float(m.group(0)) for m in _CSS_NUM_RE.finditer(str(css_map["padding"]))]
        if len(nums) == 1:
            pad_l = pad_l if pad_l is not None else nums[0]
            pad_r = pad_r if pad_r is not None else nums[0]
        elif len(nums) >= 2:
            pad_r = pad_r if pad_r is not None else nums[1]
            pad_l = pad_l if pad_l is not None else (nums[3] if len(nums) >= 4 else nums[1])
    pl = int(round(pad_l)) if pad_l is not None and pad_l > 0.0 else None
    pr = int(round(pad_r)) if pad_r is not None and pad_r > 0.0 else None
    return pl, pr


@dataclass(slots=True)
class DesignBox:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def contains(self, other: "DesignBox", tol: float = 2.0) -> bool:
        return (
            other.x >= self.x - tol
            and other.y >= self.y - tol
            and other.right <= self.right + tol
            and other.bottom <= self.bottom + tol
        )

    def intersects(self, other: "DesignBox") -> bool:
        return (
            self.x < other.right
            and self.right > other.x
            and self.y < other.bottom
            and self.bottom > other.y
        )


@dataclass(slots=True)
class DesignStyle:
    bg_color: str | None = None
    color: str | None = None
    border_color: str | None = None
    border_width: int | None = None
    border_style: str | None = None
    border_sides: tuple[int, int, int, int] | None = None
    border_radius: int | None = None
    padding_left: int | None = None
    padding_right: int | None = None
    fill_color: str | None = None
    font_size: int | None = None
    bold: bool | None = None
    align: str | None = None
    opacity: float = 1.0
    has_shadow: bool = False
    has_gradient: bool = False
    has_image_fill: bool = False


@dataclass(slots=True)
class DesignInteraction:
    trigger: str = "press"
    action_type: str = "navigate"
    target_page: str | None = None
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DesignNode:
    node_id: str
    name: str
    kind: str
    box: DesignBox | None = None
    style: DesignStyle = field(default_factory=DesignStyle)
    text: str | None = None
    value: str | None = None
    tag_name: str | None = None
    role: str | None = None
    attrs: dict[str, str] = field(default_factory=dict)
    interaction: DesignInteraction | None = None
    children: list["DesignNode"] = field(default_factory=list)
    visible: bool = True
    paint_order: int = 0
    rotation: float = 0.0
    raw_width: float | None = None
    raw_height: float | None = None
    ancestor_ids: tuple[str, ...] = ()


@dataclass(slots=True)
class DesignPage:
    page_key: str
    page_name: str
    width: float
    height: float
    bg_color: str | None = None
    origin_x: float = 0.0
    origin_y: float = 0.0
    nodes: list[DesignNode] = field(default_factory=list)
    source_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DesignDocument:
    source_tool: str
    title: str
    pages: list[DesignPage] = field(default_factory=list)
    tokens: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ImportOptions:
    source: str = "auto"
    target_width: float = 1024.0
    target_height: float = 768.0
    fit_mode: str = "strict"
    canvas_tolerance: float = 1.5
    use_browser: bool = True
    browser_path: str | None = None
    project_name: str = ""
    dsl_version: str = DSL_SCHEMA_VERSION
    theme: str = "industrial_light_blue"
    target_version: str | None = None
    force_profile: str | None = None
    stop_after: str = "validate_dsl"
    auto_apply: bool = False
    apply_mode: str = "auto_paste"
    capture_screenshot: bool = False
    layout_payload: Any = None
    extra_props_payload: Any = None
    dev_css_payload: Any = None
    styles_payload: Any = None
    #: Type decisions from user confirmation: ``{source_node_id: hmi_type}``.
    type_decisions: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class StageResult:
    stage: str
    ok: bool
    duration_ms: float
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ImportReport:
    source_tool: str
    page_count: int
    raw_node_count: int
    emitted_widget_count: int
    pruned_container_count: int
    occluded_node_count: int
    merged_composite_count: int
    warnings: list[str] = field(default_factory=list)
    node_mappings: list[dict[str, Any]] = field(default_factory=list)
    #: Ambiguous widget classifications awaiting user confirmation (low-confidence).
    classification_questions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class WorkflowResult:
    ok: bool
    source_tool: str
    kind: str  # "screen" | "project" | "ir" | "error"
    spec_dict: dict[str, Any] | None = None
    validation: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    apply_result: dict[str, Any] | None = None
    stages: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
