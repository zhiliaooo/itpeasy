"""7-stage deterministic design-to-HMI import workflow orchestration.

Stage bodies live in :mod:`itpeasy.importers.stages`; this module owns stage
ordering, timing telemetry, fast-fail result assembly, ``stop_after`` gates and
the shared request/CLI convenience entry points.  The final stage talks to an
injected :class:`~itpeasy.importers.protocols.ApplyController`, so importing
this module does not import the Windows bridge.
"""

from __future__ import annotations

import time
from typing import Any

from itpeasy.version.registry import ProfileRegistry

from . import stages as pipeline
from .base import ImporterRegistry
from .ir import VALID_STAGES, ImportOptions, StageResult, WorkflowResult
from .protocols import ApplyController, ControllerFactory, default_controller_factory
from .sources import default_importer_registry
from .stages import StageContext, StageOutcome


class DesignImportWorkflow:
    """Executes the 7-stage design import pipeline with stage telemetry and fast failure."""

    def __init__(
        self,
        *,
        importer_registry: ImporterRegistry | None = None,
        profile_registry: ProfileRegistry | None = None,
        controller: ApplyController | None = None,
        controller_factory: ControllerFactory | None = None,
    ) -> None:
        self.importer_registry = importer_registry or default_importer_registry()
        self.profile_registry = profile_registry or ProfileRegistry()
        self.controller = controller
        self.controller_factory = controller_factory or default_controller_factory

    def run(self, payload: Any, *, options: ImportOptions | None = None) -> WorkflowResult:
        opts = options or ImportOptions()
        stop_after = (opts.stop_after or "validate_dsl").strip().lower()
        if opts.auto_apply:
            stop_after = "apply_to_itp"
        if stop_after not in VALID_STAGES:
            raise ValueError(f"Unsupported stop_after={opts.stop_after!r} (expected one of {VALID_STAGES}).")

        stages: list[dict[str, Any]] = []
        source_tool = opts.source
        ctx = StageContext(
            options=opts,
            importer_registry=self.importer_registry,
            profile_registry=self.profile_registry,
            controller=self.controller,
            controller_factory=self.controller_factory,
        )

        def _fail(stage: str, started: float, exc: Exception) -> WorkflowResult:
            stages.append(
                StageResult(
                    stage=stage,
                    ok=False,
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                    error=str(exc),
                ).to_dict()
            )
            return WorkflowResult(
                ok=False,
                source_tool=source_tool,
                kind="error",
                stages=stages,
                error=f"[{stage}] {exc}",
            )

        def _record(stage: str, outcome: StageOutcome, started: float) -> None:
            stages.append(
                StageResult(
                    stage=stage,
                    ok=outcome.ok,
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                    summary=outcome.summary,
                    warnings=outcome.warnings,
                    error=outcome.error,
                ).to_dict()
            )

        def _ir_result() -> WorkflowResult:
            return WorkflowResult(ok=True, source_tool=source_tool, kind="ir", stages=stages)

        # Stage 1: detect_source
        started = time.perf_counter()
        try:
            detected = pipeline.detect_source(ctx, payload)
        except Exception as exc:
            return _fail("detect_source", started, exc)
        importer = detected.value
        source_tool = importer.source_id
        _record("detect_source", detected, started)
        if stop_after == "detect_source":
            return _ir_result()

        # Stage 2: extract_ir
        started = time.perf_counter()
        try:
            extracted = pipeline.extract_ir(ctx, payload, importer)
        except Exception as exc:
            return _fail("extract_ir", started, exc)
        doc = extracted.value
        source_tool = doc.source_tool
        _record("extract_ir", extracted, started)
        extract_warnings = list(extracted.warnings)
        if stop_after == "extract_ir":
            return _ir_result()

        # Stage 3: canvas_guard
        started = time.perf_counter()
        try:
            guarded = pipeline.canvas_guard(ctx, doc)
        except Exception as exc:
            return _fail("canvas_guard", started, exc)
        doc_checked = guarded.value
        _record("canvas_guard", guarded, started)
        guard_warnings = list(guarded.warnings)
        if stop_after == "canvas_guard":
            return _ir_result()

        # Stage 4: normalize_ir
        started = time.perf_counter()
        try:
            normalized = pipeline.normalize_ir(ctx, doc_checked)
        except Exception as exc:
            return _fail("normalize_ir", started, exc)
        doc_norm, norm_stats = normalized.value
        _record("normalize_ir", normalized, started)
        norm_warnings = list(normalized.warnings)
        if stop_after == "normalize_ir":
            return _ir_result()

        # Stage 5: map_to_dsl
        started = time.perf_counter()
        try:
            mapped_outcome = pipeline.map_to_dsl(
                ctx,
                doc_norm,
                norm_stats,
                [*extract_warnings, *guard_warnings, *norm_warnings],
            )
        except Exception as exc:
            return _fail("map_to_dsl", started, exc)
        mapped = mapped_outcome.value
        _record("map_to_dsl", mapped_outcome, started)
        if stop_after == "map_to_dsl":
            return WorkflowResult(
                ok=True,
                source_tool=source_tool,
                kind=mapped.kind,
                spec_dict=mapped.spec.to_dict(),
                report=mapped.report.to_dict(),
                stages=stages,
            )

        # Stage 6: validate_dsl
        started = time.perf_counter()
        try:
            validated = pipeline.validate_dsl(ctx, mapped.spec)
        except Exception as exc:
            return _fail("validate_dsl", started, exc)
        _record("validate_dsl", validated, started)
        val_dict = validated.value
        if not validated.ok:
            return WorkflowResult(
                ok=False,
                source_tool=source_tool,
                kind=mapped.kind,
                spec_dict=mapped.spec.to_dict(),
                validation=val_dict,
                report=mapped.report.to_dict(),
                stages=stages,
                error=f"[validate_dsl] {validated.error}",
            )

        if stop_after == "validate_dsl" and not opts.auto_apply:
            return WorkflowResult(
                ok=True,
                source_tool=source_tool,
                kind=mapped.kind,
                spec_dict=mapped.spec.to_dict(),
                validation=val_dict,
                report=mapped.report.to_dict(),
                stages=stages,
            )

        # Stage 7: apply_to_itp
        started = time.perf_counter()
        try:
            applied = pipeline.apply_to_itp(ctx, mapped.spec)
        except Exception as exc:
            return _fail("apply_to_itp", started, exc)
        _record("apply_to_itp", applied, started)
        return WorkflowResult(
            ok=True,
            source_tool=source_tool,
            kind=mapped.kind,
            spec_dict=mapped.spec.to_dict(),
            validation=val_dict,
            report=mapped.report.to_dict(),
            apply_result=applied.value,
            stages=stages,
        )


def run_import_workflow(
    payload: Any,
    *,
    options: ImportOptions | None = None,
    profile_registry: "ProfileRegistry | None" = None,
    controller: ApplyController | None = None,
    controller_factory: ControllerFactory | None = None,
) -> WorkflowResult:
    """Convenience entry point to run the 7-stage external design import workflow."""
    wf = DesignImportWorkflow(
        profile_registry=profile_registry,
        controller=controller,
        controller_factory=controller_factory,
    )
    return wf.run(payload, options=options)


def parse_canvas_spec(raw_canvas: Any) -> tuple[float, float]:
    """Parse canvas dimensions from `'1024x768'` string or `{'width': ..., 'height': ...}` dict."""
    if raw_canvas is None:
        return 1024.0, 768.0
    if isinstance(raw_canvas, dict):
        return float(raw_canvas.get("width", 1024.0)), float(raw_canvas.get("height", 768.0))
    if isinstance(raw_canvas, (list, tuple)) and len(raw_canvas) >= 2:
        return float(raw_canvas[0]), float(raw_canvas[1])
    s = str(raw_canvas).strip().lower().replace("*", "x")
    if "x" not in s:
        raise ValueError(f"Invalid canvas specification {raw_canvas!r}; expected 'WxH' (e.g. '1024x768').")
    w_str, h_str = s.split("x", 1)
    return float(w_str.strip()), float(h_str.strip())


def execute_import_request(
    body: dict[str, Any],
    *,
    controller: ApplyController | None = None,
) -> WorkflowResult:
    """Shared request adapter for HTTP `/api/import`, MCP `itp_import_design`, and CLI."""
    if "payload" in body and body["payload"] is not None:
        payload: Any = body["payload"]
    elif body.get("path"):
        payload = str(body["path"])
    else:
        raise ValueError("Import request requires 'payload' (JSON/HTML/ZIP path) or 'path'.")

    tw, th = parse_canvas_spec(body.get("canvas"))
    opts = ImportOptions(
        source=str(body.get("source", "auto")),
        target_width=tw,
        target_height=th,
        fit_mode=str(body.get("fit_mode", "strict")),
        use_browser=bool(body.get("use_browser", True)),
        browser_path=body.get("browser_path"),
        project_name=str(body.get("project_name") or ""),
        theme=str(body.get("theme", "industrial_light_blue")),
        target_version=body.get("target_version"),
        force_profile=body.get("force_profile"),
        stop_after=str(body.get("stop_after", "validate_dsl")),
        auto_apply=bool(body.get("auto_apply", False)),
        apply_mode=str(body.get("mode", "auto_paste")),
        capture_screenshot=bool(body.get("capture_screenshot", False)),
        layout_payload=body.get("layout"),
        extra_props_payload=body.get("extra_props"),
        dev_css_payload=body.get("dev_css"),
        styles_payload=body.get("styles"),
    )
    return run_import_workflow(
        payload,
        options=opts,
        profile_registry=controller.registry if controller is not None else None,
        controller=controller,
    )


__all__ = [
    "DesignImportWorkflow",
    "default_importer_registry",
    "execute_import_request",
    "parse_canvas_spec",
    "run_import_workflow",
]
