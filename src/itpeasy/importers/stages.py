"""Explicit stage implementations for the design-to-HMI import pipeline.

Each function owns exactly one stage; the orchestrator in ``workflow`` owns
timing, fast-fail telemetry, ``stop_after`` decisions and result assembly.  The
stage functions themselves are synchronous and side-effect free apart from the
optional ``apply_to_itp`` controller call, matching the existing contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.dsl.validator import validate_project, validate_screen

from . import mapper
from .ir import ImportOptions
from .protocols import ApplyController, ControllerFactory, default_controller_factory

if TYPE_CHECKING:  # pragma: no cover - typing only
    from itpeasy.version.registry import ProfileRegistry

    from .base import BaseDesignImporter, ImporterRegistry
    from .ir import DesignDocument, ImportReport


@dataclass(slots=True)
class StageContext:
    """Shared collaborators and per-request options for one pipeline run."""

    options: ImportOptions
    importer_registry: "ImporterRegistry"
    profile_registry: "ProfileRegistry"
    controller: ApplyController | None = None
    controller_factory: ControllerFactory = default_controller_factory


@dataclass(slots=True)
class StageOutcome:
    """Stage output before the orchestrator attaches timing and the stage name."""

    value: Any = None
    summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    ok: bool = True
    error: str | None = None


@dataclass(slots=True)
class MappedDesign:
    """The DSL spec plus mapping report produced by ``map_to_dsl``."""

    spec: ScreenSpec | ProjectSpec
    report: "ImportReport"
    kind: str


def detect_source(ctx: StageContext, payload: Any) -> StageOutcome:
    """Stage 1 (`detect_source`): resolve an importer explicitly or by sniffing."""
    importer = ctx.importer_registry.resolve(payload, source=ctx.options.source)
    return StageOutcome(
        value=importer,
        summary={"resolved_source": importer.source_id},
    )


def _audit_ir_fidelity(doc: "DesignDocument") -> tuple[dict[str, Any], list[str]]:
    """Compute tool-agnostic visual property coverage across Ardot/Stitch/Figma/HTML IR."""
    visible_nodes = 0
    nodes_with_box = 0
    nodes_missing_box = 0
    text_nodes = 0
    text_with_font_size = 0
    text_with_color = 0
    nodes_with_radius = 0
    stroked_nodes = 0
    stroked_with_width = 0
    # Vector importers that split explicit-line-height multiline TEXT nodes
    # report the count in the document tokens (see `vector_tree.py`).
    multiline_text_splits = int(doc.tokens.get("multiline_text_splits") or 0)

    def _walk(node: Any) -> None:
        nonlocal visible_nodes, nodes_with_box, nodes_missing_box
        nonlocal text_nodes, text_with_font_size, text_with_color
        nonlocal nodes_with_radius, stroked_nodes, stroked_with_width
        if not node.visible:
            return
        visible_nodes += 1
        if node.box is not None and (node.box.width > 0 or node.box.height > 0 or node.kind == "line"):
            nodes_with_box += 1
        else:
            nodes_missing_box += 1
        st = node.style
        if node.kind == "text" or (node.text and node.kind in ("button", "input_number", "input_text")):
            text_nodes += 1
            if st.font_size is not None and st.font_size > 0:
                text_with_font_size += 1
            if st.color:
                text_with_color += 1
        if st.border_radius is not None and st.border_radius > 0:
            nodes_with_radius += 1
        if st.border_color:
            stroked_nodes += 1
            if st.border_width is not None and st.border_width > 0:
                stroked_with_width += 1
        for ch in node.children:
            _walk(ch)

    for page in doc.pages:
        for root in page.nodes:
            _walk(root)

    warnings: list[str] = []
    if text_nodes > 0 and text_with_font_size < text_nodes:
        missing_fs = text_nodes - text_with_font_size
        warnings.append(
            f"Fidelity audit ({doc.source_tool}): {missing_fs}/{text_nodes} text-bearing node(s) "
            "lack explicit font_size (pass styles/dev_css for vector tools or enable headless browser for HTML/Stitch)."
        )
    if text_nodes > 0 and text_with_color < text_nodes:
        missing_col = text_nodes - text_with_color
        warnings.append(
            f"Fidelity audit ({doc.source_tool}): {missing_col}/{text_nodes} text-bearing node(s) "
            "lack explicit text color."
        )
    if nodes_missing_box > 0:
        warnings.append(
            f"Fidelity audit ({doc.source_tool}): {nodes_missing_box}/{visible_nodes} visible node(s) "
            "lack valid geometry bounds."
        )

    summary = {
        "visible_nodes": visible_nodes,
        "nodes_with_box": nodes_with_box,
        "nodes_missing_box": nodes_missing_box,
        "text_nodes": text_nodes,
        "text_with_font_size": text_with_font_size,
        "text_with_color": text_with_color,
        "nodes_with_radius": nodes_with_radius,
        "stroked_nodes": stroked_nodes,
        "stroked_with_width": stroked_with_width,
        "multiline_text_splits": multiline_text_splits,
    }
    return summary, warnings


def extract_ir(
    ctx: StageContext,
    payload: Any,
    importer: "BaseDesignImporter",
) -> StageOutcome:
    """Stage 2 (`extract_ir`): parse the source into the tool-independent IR."""
    doc = importer.parse(payload, options=ctx.options)
    warnings: list[str] = [str(w) for w in (doc.tokens.get("extract_warnings") or [])]
    for page in doc.pages:
        if page.source_meta.get("collector") == "static_fallback":
            warnings.append(
                f"Page {page.page_name!r} used static HTML parser fallback "
                "(headless browser disabled or unavailable)."
            )
    fidelity, fidelity_warnings = _audit_ir_fidelity(doc)
    warnings.extend(fidelity_warnings)
    return StageOutcome(
        value=doc,
        summary={
            "title": doc.title,
            "pages": [
                {
                    "page_key": page.page_key,
                    "page_name": page.page_name,
                    "width": page.width,
                    "height": page.height,
                }
                for page in doc.pages
            ],
            "fidelity": fidelity,
        },
        warnings=warnings,
    )


def canvas_guard(ctx: StageContext, doc: "DesignDocument") -> StageOutcome:
    """Stage 3 (`canvas_guard`): enforce or apply the target canvas policy."""
    doc_checked, warnings = mapper.check_and_transform_canvas(doc, ctx.options)
    return StageOutcome(
        value=doc_checked,
        summary={
            "fit_mode": ctx.options.fit_mode,
            "target": [ctx.options.target_width, ctx.options.target_height],
        },
        warnings=warnings,
    )


def normalize_ir(ctx: StageContext, doc: "DesignDocument") -> StageOutcome:
    """Stage 4 (`normalize_ir`): prune wrappers, cull occluded layers, fold composites."""
    doc_norm, stats, warnings = mapper.normalize_ir(doc)
    return StageOutcome(
        value=(doc_norm, stats),
        summary=dict(stats),
        warnings=warnings,
    )


def map_to_dsl(
    ctx: StageContext,
    doc: "DesignDocument",
    stats: dict[str, int],
    prior_warnings: list[str],
) -> StageOutcome:
    """Stage 5 (`map_to_dsl`): map normalized IR to a screen/project DSL spec."""
    spec, report = mapper.map_document_to_dsl(doc, ctx.options, stats)
    report.warnings = list(prior_warnings) + list(report.warnings)
    kind = "screen" if isinstance(spec, ScreenSpec) else "project"
    return StageOutcome(
        value=MappedDesign(spec=spec, report=report, kind=kind),
        summary={
            "kind": kind,
            "page_count": report.page_count,
            "emitted_widget_count": report.emitted_widget_count,
        },
        warnings=report.warnings,
    )


def validate_dsl(ctx: StageContext, spec: ScreenSpec | ProjectSpec) -> StageOutcome:
    """Stage 6 (`validate_dsl`): validate the mapped spec against the profile contract."""
    res = ctx.profile_registry.resolve(
        ctx.options.target_version or "V1R7C03SPC2",
        force_profile=ctx.options.force_profile,
    )
    catalog = (
        res.adapter.load_widget_catalog()
        if res.adapter and hasattr(res.adapter, "load_widget_catalog")
        else {}
    )
    val = (
        validate_screen(spec, manifest=res.manifest, catalog=catalog)
        if isinstance(spec, ScreenSpec)
        else validate_project(spec, manifest=res.manifest, catalog=catalog)
    )
    return StageOutcome(
        value=val.to_dict(),
        summary={
            "valid": val.valid,
            "error_count": len(val.errors),
            "warning_count": len(val.warnings),
        },
        ok=val.valid,
        error=None if val.valid else "; ".join(f"[{e.code}] {e.message}" for e in val.errors),
    )


def apply_to_itp(ctx: StageContext, spec: ScreenSpec | ProjectSpec) -> StageOutcome:
    """Stage 7 (`apply_to_itp`): send the spec to the injected desktop controller."""
    controller = ctx.controller or ctx.controller_factory(registry=ctx.profile_registry)
    if isinstance(spec, ScreenSpec):
        app_res = controller.apply_screen(
            spec,
            mode=ctx.options.apply_mode,
            paste_scope="whole_screen",
            capture_screenshot=ctx.options.capture_screenshot,
            target_version=ctx.options.target_version,
            force_profile=ctx.options.force_profile,
        )
    else:
        app_res = controller.apply_project(
            spec,
            mode=ctx.options.apply_mode,
            capture_screenshot=ctx.options.capture_screenshot,
            target_version=ctx.options.target_version,
            force_profile=ctx.options.force_profile,
        )
    return StageOutcome(
        value=app_res.to_dict(),
        summary={
            "pasted": app_res.pasted,
            "mode_executed": app_res.mode_executed,
        },
        warnings=list(app_res.warnings),
        ok=bool(app_res.ok),
    )


__all__ = [
    "MappedDesign",
    "StageContext",
    "StageOutcome",
    "apply_to_itp",
    "canvas_guard",
    "detect_source",
    "extract_ir",
    "map_to_dsl",
    "normalize_ir",
    "validate_dsl",
]
