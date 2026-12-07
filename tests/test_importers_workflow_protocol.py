"""P31-C tests for explicit import stages and the controller protocol seam."""

from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from itpeasy.importers import (
    ApplyController,
    DesignImportWorkflow,
    ImportOptions,
    WorkflowResult,
    default_controller_factory,
    run_import_workflow,
)
from itpeasy.importers.workflow import (
    DesignImportWorkflow as WorkflowFromModule,
    WorkflowResult as ResultFromModule,
)
from itpeasy.version.registry import ProfileRegistry

ARDOT_BUNDLE_PATH = REPO_ROOT / "tests" / "fixtures" / "importers" / "ardot_sample" / "sample_bundle.json"
IMPORTERS_ROOT = SRC_ROOT / "itpeasy" / "importers"

VALIDATION_STAGES = [
    "detect_source",
    "extract_ir",
    "canvas_guard",
    "normalize_ir",
    "map_to_dsl",
    "validate_dsl",
]
APPLY_STAGES = [*VALIDATION_STAGES, "apply_to_itp"]
FORBIDDEN_EAGER_PREFIXES = (
    "itpeasy.bridge",
    "itpeasy.hmiproj",
    "itpeasy.mcp_server",
)


def _module_level_import_targets(path: Path) -> list[str]:
    """Return absolute imports executed at module load, excluding function bodies."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    targets: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            targets.append(node.module or "")
    return targets


class _FakeApplyResult:
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.pasted = True
        self.mode_executed = "clipboard_only"
        self.warnings = ["fake controller warning"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "pasted": self.pasted,
            "mode_executed": self.mode_executed,
            "warnings": list(self.warnings),
        }


class _FakeController:
    def __init__(self, registry: ProfileRegistry, *, ok: bool = True) -> None:
        self.registry = registry
        self.ok = ok
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    def apply_screen(self, spec: Any, **kwargs: Any) -> _FakeApplyResult:
        self.calls.append(("screen", spec, kwargs))
        return _FakeApplyResult(ok=self.ok)

    def apply_project(self, spec: Any, **kwargs: Any) -> _FakeApplyResult:
        self.calls.append(("project", spec, kwargs))
        return _FakeApplyResult(ok=self.ok)


class TestWorkflowStageSeams(unittest.TestCase):
    def test_public_workflow_imports_and_default_stop_after_validation(self) -> None:
        self.assertIs(WorkflowFromModule, DesignImportWorkflow)
        self.assertIs(ResultFromModule, WorkflowResult)

        result = run_import_workflow(str(ARDOT_BUNDLE_PATH), options=ImportOptions(source="auto"))
        self.assertTrue(result.ok, msg=f"Workflow error: {result.error}")
        self.assertEqual([stage["stage"] for stage in result.stages], VALIDATION_STAGES)
        self.assertEqual(result.kind, "screen")
        self.assertIsNone(result.apply_result)
        self.assertIsNotNone(result.spec_dict)
        self.assertIsNotNone(result.validation)
        self.assertTrue(result.validation["valid"])

    def test_stop_after_returns_the_requested_stage_prefix(self) -> None:
        detected = run_import_workflow(
            str(ARDOT_BUNDLE_PATH),
            options=ImportOptions(source="auto", stop_after="detect_source"),
        )
        self.assertTrue(detected.ok, msg=f"Workflow error: {detected.error}")
        self.assertEqual(detected.kind, "ir")
        self.assertEqual([stage["stage"] for stage in detected.stages], ["detect_source"])
        self.assertEqual(detected.stages[0]["summary"], {"resolved_source": "ardot"})
        self.assertIsNone(detected.spec_dict)

        mapped = run_import_workflow(
            str(ARDOT_BUNDLE_PATH),
            options=ImportOptions(source="auto", stop_after="map_to_dsl"),
        )
        self.assertTrue(mapped.ok, msg=f"Workflow error: {mapped.error}")
        self.assertEqual([stage["stage"] for stage in mapped.stages], VALIDATION_STAGES[:-1])
        self.assertEqual(mapped.kind, "screen")
        self.assertIsNotNone(mapped.spec_dict)
        self.assertIsNotNone(mapped.report)
        self.assertIsNone(mapped.validation)
        self.assertEqual(mapped.stages[-1]["summary"]["kind"], "screen")

    def test_injected_controller_is_used_only_by_the_apply_stage(self) -> None:
        registry = ProfileRegistry()
        controller = _FakeController(registry)

        def _unexpected_factory(*, registry: ProfileRegistry) -> Any:
            raise AssertionError("controller_factory must not run when a controller is injected")

        workflow = DesignImportWorkflow(controller=controller, controller_factory=_unexpected_factory)
        validated = workflow.run(str(ARDOT_BUNDLE_PATH))
        self.assertTrue(validated.ok, msg=f"Workflow error: {validated.error}")
        self.assertEqual(controller.calls, [])

        applied = workflow.run(str(ARDOT_BUNDLE_PATH), options=ImportOptions(auto_apply=True))
        self.assertTrue(applied.ok, msg=f"Workflow error: {applied.error}")
        self.assertEqual([stage["stage"] for stage in applied.stages], APPLY_STAGES)
        self.assertIsNotNone(applied.apply_result)
        self.assertEqual(applied.apply_result["mode_executed"], "clipboard_only")
        self.assertEqual(applied.stages[-1]["summary"], {"pasted": True, "mode_executed": "clipboard_only"})
        self.assertEqual(applied.stages[-1]["warnings"], ["fake controller warning"])
        self.assertEqual(len(controller.calls), 1)
        call_kind, _spec, call_kwargs = controller.calls[0]
        self.assertEqual(call_kind, "screen")
        self.assertEqual(call_kwargs["mode"], "auto_paste")
        self.assertEqual(call_kwargs["paste_scope"], "whole_screen")
        self.assertFalse(call_kwargs["capture_screenshot"])
        self.assertIsNone(call_kwargs["target_version"])
        self.assertIsNone(call_kwargs["force_profile"])

    def test_controller_factory_is_lazy_until_apply_runs(self) -> None:
        created: list[_FakeController] = []

        def factory(*, registry: ProfileRegistry) -> _FakeController:
            controller = _FakeController(registry)
            created.append(controller)
            return controller

        workflow = DesignImportWorkflow(controller_factory=factory)
        validated = workflow.run(str(ARDOT_BUNDLE_PATH))
        self.assertTrue(validated.ok, msg=f"Workflow error: {validated.error}")
        self.assertEqual(created, [])

        applied = workflow.run(str(ARDOT_BUNDLE_PATH), options=ImportOptions(auto_apply=True))
        self.assertTrue(applied.ok, msg=f"Workflow error: {applied.error}")
        self.assertEqual(len(created), 1)
        self.assertIs(created[0].registry, workflow.profile_registry)
        self.assertEqual(created[0].calls[0][0], "screen")


class TestImporterProtocolBoundary(unittest.TestCase):
    def test_fake_and_bridge_controllers_satisfy_the_protocol(self) -> None:
        self.assertIsInstance(_FakeController(ProfileRegistry()), ApplyController)
        controller = default_controller_factory(registry=ProfileRegistry())
        self.assertEqual(type(controller).__name__, "BridgeController")
        self.assertIsInstance(controller, ApplyController)

    def test_importer_package_has_no_eager_transport_or_backend_imports(self) -> None:
        violations: list[str] = []
        for path in sorted(IMPORTERS_ROOT.rglob("*.py")):
            for target in _module_level_import_targets(path):
                for banned in FORBIDDEN_EAGER_PREFIXES:
                    if target == banned or target.startswith(banned + "."):
                        violations.append(f"{path.relative_to(IMPORTERS_ROOT)} imports {target}")
        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
