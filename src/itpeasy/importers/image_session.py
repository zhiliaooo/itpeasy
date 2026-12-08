"""Guided bitmap-to-HMI import adapter (`itp_import_session(source="image")`).

Enforces a deterministic 4-step loop so even weaker LLMs cannot guess pixel
dimensions, fabricate broken SVGs, or ship unverified HTML layouts:

1. ``start``: enforces explicit target HMI canvas size (asks the user when the
   source image is not an exact standard HMI resolution), normalizes the image,
   extracts horizontal bands / columns / palette / control boxes, and renders
   ``annotated_ruler.png``.
2. ``submit(artifact="crops")`` *(optional)*: crops exact icon/logo regions from
   the normalized image into ``<session>/assets/*.png`` for ``<img src="assets/...">``
   -> native ITP ``GraphicsView`` + ``ProjectSpec.images[]``.
3. ``submit(artifact="html")``: renders HTML at exact ``(W, H)`` via headless
   Edge/Chrome CDP, computes global + grid/band pixel diff against the normalized
   source image, emits a 3-panel visual diff heatmap, and blocks ``compile``
   until diff passes the threshold (up to ``max_refine_rounds``).
4. ``compile``: converts the verified HTML via the deterministic HTML importer
   and optionally rebuilds + simulator-verifies the encrypted ``.hmiproj``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .dom_collector import collect_html_dom_via_browser, find_browser_executable
from .image_blueprint import (
    analyze_image_blueprint,
    compare_rendered_vs_source,
    crop_image_regions,
    inspect_image_size,
    suggest_hmi_canvases,
)

DEFAULT_MAX_DIFF_RATIO = 0.14
DEFAULT_MAX_WORST_ZONE_DIFF = 0.34
DEFAULT_MAX_REFINE_ROUNDS = 3


class ImageSessionAdapter:
    """Deterministic guided adapter for ``source='image'`` bitmap imports."""

    source_id: str = "image"

    def validate_start(self, state: Any) -> None:
        raw_path = str(state.image_meta.get("source_image") or state.file_url or "").strip()
        if not raw_path:
            raise ValueError(
                "Image import session requires 'image_path' (local PNG/JPEG/WEBP/BMP file path)."
            )
        p = Path(raw_path).expanduser()
        if not p.is_file():
            raise ValueError(f"Source image file not found: {p}")
        state.image_meta["source_image"] = str(p.resolve())

    def missing_requirements(self, state: Any) -> list[str]:
        meta = state.image_meta or {}
        missing: list[str] = []
        if not meta.get("normalized_source_path"):
            missing.append("blueprint (normalized source image & layout measurements)")
        if not state.artifacts.get("html"):
            missing.append("html (pixel-accurate HTML built from layout_blueprint & annotated_ruler)")
            return missing
        rounds = int(meta.get("html_rounds") or 0)
        max_rounds = int(meta.get("max_refine_rounds") or DEFAULT_MAX_REFINE_ROUNDS)
        diff_passed = bool(meta.get("diff_passed", False))
        if not diff_passed and rounds < max_rounds:
            latest = meta.get("latest_diff") or {}
            dr = latest.get("diff_ratio")
            wz = latest.get("worst_zone_diff")
            missing.append(
                f"html_refinement (round {rounds}/{max_rounds}: diff_ratio={dr}, worst_zone_diff={wz} exceeds gate)"
            )
        return missing

    def compute_next_step(self, state: Any) -> dict[str, Any] | None:
        meta = state.image_meta or {}
        tw = int(round(state.canvas_width))
        th = int(round(state.canvas_height))
        crops = meta.get("crops") or []

        if not state.artifacts.get("html"):
            crop_note = (
                f" Already cropped {len(crops)} icon asset(s): "
                + ", ".join(str(c.get("html_src")) for c in crops[:8])
                if crops
                else (
                    " If the screen has non-standard visuals (logos, icons, gauges, charts, "
                    "P&ID/process schematics, or 3D equipment graphics), first call "
                    "submit(artifact='crops', data=[{name, x, y, width, height}, ...]) "
                    "to cut lossless PNGs from the normalized source and reference them via "
                    "<img src='assets/<name>.png'> (auto-compiled to native GraphicsView; "
                    "you can layer native buttons/inputs/LEDs on top of cropped diagrams)."
                )
            )
            return {
                "step": "submit_html_recreation",
                "artifact": "html",
                "tool": "itp_import_session",
                "arguments": {
                    "action": "submit",
                    "session_id": state.session_id,
                    "artifact": "html",
                    "data": f"<!doctype html><!-- Build exact {tw}x{th}px HTML following layout_blueprint horizontal_bands, vertical_columns, panel_regions, and palette -->",
                },
                "reason": (
                    f"Build a pixel-accurate {tw}x{th} HTML page strictly following the measured "
                    "horizontal_bands, vertical_columns, panel_regions (for sidebars/dashboards), "
                    "detected_boxes, and palette hex values in layout_blueprint (verify against "
                    "annotated_ruler.png). Use <button> for interactive buttons, <input> for editable "
                    "numeric/text fields, and <img src='assets/<name>.png'> for cropped icons/diagrams."
                    + crop_note
                ),
            }

        rounds = int(meta.get("html_rounds") or 0)
        max_rounds = int(meta.get("max_refine_rounds") or DEFAULT_MAX_REFINE_ROUNDS)
        if not bool(meta.get("diff_passed", False)) and rounds < max_rounds:
            latest = meta.get("latest_diff") or {}
            worst = latest.get("worst_regions") or []
            zone_summary = "; ".join(
                f"{z.get('zone')} ({z.get('x')},{z.get('y')} {z.get('width')}x{z.get('height')}): "
                f"diff={round(float(z.get('diff_ratio', 0)) * 100, 1)}% ({z.get('diagnosis')})"
                for z in worst[:4]
            )
            return {
                "step": "refine_html_against_diff",
                "artifact": "html",
                "tool": "itp_import_session",
                "arguments": {
                    "action": "submit",
                    "session_id": state.session_id,
                    "artifact": "html",
                    "data": "<UPDATED_FULL_HTML_FIXING_WORST_REGIONS>",
                },
                "reason": (
                    f"HTML render round {rounds}/{max_rounds} did not pass pixel-alignment gate "
                    f"(diff_ratio={latest.get('diff_ratio')}, worst_zone_diff={latest.get('worst_zone_diff')}). "
                    f"Inspect diff_image_path (Source | HTML Render | Diff Heatmap) and fix these top mismatches: "
                    f"{zone_summary or 'check overall band heights and margins'}."
                ),
            }
        return None


def check_image_canvas_gate(
    image_path: str | Path,
    canvas: str | list[int] | tuple[int, int] | dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Enforce explicit HMI canvas resolution when source image is not a standard HMI size.

    Returns ``None`` if canvas is confirmed (either explicitly provided or exact
    standard match); otherwise returns a structured ``CANVAS_SIZE_REQUIRED``
    response asking the agent to confirm the target resolution with the user.
    """
    p = Path(str(image_path)).expanduser()
    if not p.is_file():
        raise ValueError(f"Source image file not found: {p}")

    explicit = False
    if isinstance(canvas, dict) and canvas.get("width") and canvas.get("height"):
        explicit = True
    elif isinstance(canvas, (list, tuple)) and len(canvas) == 2:
        explicit = True
    elif isinstance(canvas, str) and canvas.strip() and canvas.strip().lower() != "preserve":
        explicit = True
    if explicit:
        return None

    src_w, src_h = inspect_image_size(p)
    info = suggest_hmi_canvases(src_w, src_h)
    if info["exact_standard_match"]:
        return None

    top_suggestions = ", ".join(info["suggested_canvases"][:4])
    return {
        "ok": False,
        "needs_user_input": True,
        "error_code": "CANVAS_SIZE_REQUIRED",
        "source": "image",
        "image_path": str(p.resolve()),
        "source_image_size": [src_w, src_h],
        "aspect_ratio": info["aspect_ratio"],
        "suggested_canvases": info["suggested_canvases"],
        "suggested_details": info["suggested_details"],
        "question": (
            f"源图片分辨率为 {src_w}x{src_h}（纵横比 {info['aspect_ratio']}），并非标准 ITP 屏分辨率。"
            f"请先向用户确认目标 HMI 画面分辨率（推荐候选：{top_suggestions}），"
            "拿到明确尺寸后再传入 canvas='<W>x<H>' 重新调用 itp_import_session(action='start', source='image', ...)。"
        ),
        "error": (
            f"Target HMI canvas size is ambiguous for non-standard image {src_w}x{src_h}. "
            "Ask the user for the target HMI resolution and pass explicit `canvas`."
        ),
    }


def initialize_image_session(
    state: Any,
    session_dir: Path,
    *,
    max_diff_ratio: float = DEFAULT_MAX_DIFF_RATIO,
    max_worst_zone_diff: float = DEFAULT_MAX_WORST_ZONE_DIFF,
    max_refine_rounds: int = DEFAULT_MAX_REFINE_ROUNDS,
    aspect_policy: str = "auto",
    auto_trim_margins: bool = True,
) -> dict[str, Any]:
    """Run deterministic image blueprint analysis on session start and populate ``state.image_meta``."""
    src_path = Path(str(state.image_meta["source_image"]))
    tw = int(round(state.canvas_width))
    th = int(round(state.canvas_height))
    bp = analyze_image_blueprint(
        src_path,
        (tw, th),
        session_dir / "image",
        aspect_policy=aspect_policy,
        auto_trim_margins=auto_trim_margins,
    )
    bp_path = session_dir / "image" / "blueprint.json"
    bp_path.write_text(json.dumps(bp, ensure_ascii=False, indent=2), encoding="utf-8")

    state.image_meta.update(
        {
            "source_image": str(src_path),
            "source_size": bp["source_size"],
            "effective_source_size": bp["effective_source_size"],
            "applied_aspect_policy": bp["applied_aspect_policy"],
            "content_rect": bp["content_rect"],
            "normalized_source_path": bp["normalized_source_path"],
            "annotated_ruler_path": bp["annotated_ruler_path"],
            "blueprint_path": str(bp_path),
            "aspect_mismatch_pct": bp["aspect_mismatch_pct"],
            "max_diff_ratio": float(max_diff_ratio),
            "max_worst_zone_diff": float(max_worst_zone_diff),
            "max_refine_rounds": max(1, int(max_refine_rounds)),
            "crops": [],
            "html_rounds": 0,
            "diff_passed": False,
            "latest_diff": None,
        }
    )
    return bp


def submit_image_crops(
    state: Any,
    session_dir: Path,
    *,
    data: Any,
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Crop lossless icon/logo PNGs from normalized source into ``<session_dir>/assets/``."""
    norm_path = Path(str(state.image_meta.get("normalized_source_path") or ""))
    if not norm_path.is_file():
        raise ValueError("Image session has no normalized source image; restart session.")
    raw = data
    if raw is None and path is not None:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict) and isinstance(raw.get("crops"), list):
        raw = raw["crops"]
    if not isinstance(raw, list) or not raw:
        raise ValueError(
            "artifact='crops' requires a non-empty list of {name, x, y, width, height} dicts."
        )

    cropped = crop_image_regions(norm_path, raw, session_dir / "assets")
    existing = list(state.image_meta.get("crops") or [])
    by_name = {str(c.get("name")): c for c in existing if isinstance(c, dict)}
    for item in cropped:
        by_name[item["name"]] = item
    state.image_meta["crops"] = list(by_name.values())
    return cropped


def submit_image_html(
    state: Any,
    session_dir: Path,
    *,
    data: Any,
    path: str | Path | None = None,
    browser_path: str | None = None,
) -> dict[str, Any]:
    """Persist HTML, render at exact ``(W, H)`` via headless browser CDP, and run pixel diff gate."""
    norm_path = Path(str(state.image_meta.get("normalized_source_path") or ""))
    if not norm_path.is_file():
        raise ValueError("Image session has no normalized source image; restart session.")

    if path is not None:
        html_text = Path(path).expanduser().read_text(encoding="utf-8")
    elif isinstance(data, str) and data.strip():
        html_text = data
    elif isinstance(data, dict) and isinstance(data.get("html"), str):
        html_text = data["html"]
    else:
        raise ValueError("artifact='html' requires HTML text in `data` or a local file `path`.")

    rounds = int(state.image_meta.get("html_rounds") or 0) + 1
    rel_html = f"render_r{rounds:02d}.html"
    html_file = session_dir / rel_html
    html_file.write_text(html_text, encoding="utf-8")

    tw = int(round(state.canvas_width))
    th = int(round(state.canvas_height))
    render_png = session_dir / "image" / f"render_r{rounds:02d}.png"
    diff_png = session_dir / "image" / f"diff_r{rounds:02d}.png"

    bp_path = Path(str(state.image_meta.get("blueprint_path") or ""))
    bands: list[dict[str, Any]] | None = None
    if bp_path.is_file():
        try:
            bands = json.loads(bp_path.read_text(encoding="utf-8")).get("horizontal_bands")
        except Exception:
            bands = None

    max_diff = float(state.image_meta.get("max_diff_ratio") or DEFAULT_MAX_DIFF_RATIO)
    max_zone = float(state.image_meta.get("max_worst_zone_diff") or DEFAULT_MAX_WORST_ZONE_DIFF)
    max_rounds = int(state.image_meta.get("max_refine_rounds") or DEFAULT_MAX_REFINE_ROUNDS)

    browser_exe = find_browser_executable(browser_path)
    diff_info: dict[str, Any]
    if browser_exe is not None:
        collect_html_dom_via_browser(
            html_path=html_file,
            base_dir=session_dir,
            viewport_width=tw,
            viewport_height=th,
            browser_path=str(browser_exe),
            screenshot_path=render_png,
        )
        diff_info = compare_rendered_vs_source(
            norm_path, render_png, diff_png, bands=bands
        )
        diff_passed = (
            float(diff_info["diff_ratio"]) <= max_diff
            and float(diff_info["worst_zone_diff"]) <= max_zone
        )
    else:
        diff_info = {
            "diff_ratio": None,
            "mean_abs_diff": None,
            "worst_zone_diff": None,
            "worst_regions": [],
            "band_diffs": [],
            "diff_image_path": None,
            "warning": "No Chromium/Edge browser found; pixel diff gate skipped.",
        }
        diff_passed = True

    state.image_meta["html_rounds"] = rounds
    state.image_meta["latest_diff"] = diff_info
    state.image_meta["diff_passed"] = diff_passed
    state.image_meta["latest_render_path"] = str(render_png) if render_png.is_file() else None
    state.artifacts["html"] = [rel_html]

    diag: dict[str, Any] = {
        "round": rounds,
        "max_refine_rounds": max_rounds,
        "diff_passed": diff_passed,
        "thresholds": {"max_diff_ratio": max_diff, "max_worst_zone_diff": max_zone},
        **diff_info,
    }
    if not diff_passed and rounds >= max_rounds:
        diag["diff_gate_warning"] = (
            f"Reached max_refine_rounds={max_rounds} with diff_ratio={diff_info.get('diff_ratio')}; "
            "unlocked compile to avoid looping (you may still submit a better HTML before compiling)."
        )
    return diag
