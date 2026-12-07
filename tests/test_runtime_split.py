"""P31-B runtime split: compatibility-shim and layering contract tests."""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

from itpeasy.bridge import automation as shim_automation
from itpeasy.bridge.automation import BridgeController as ShimBridgeController
from itpeasy.bridge.capture import encode_bgra_to_png as shim_encode_bgra_to_png
from itpeasy.bridge.tree import inspect_project_tree as shim_inspect_project_tree
from itpeasy.bridge.window import focus_window as shim_focus_window
from itpeasy.runtime import capture as runtime_capture
from itpeasy.runtime import models as runtime_models
from itpeasy.runtime import tree as runtime_tree
from itpeasy.runtime import window as runtime_window
from itpeasy.runtime.controller import BridgeController as RuntimeBridgeController

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = REPO_ROOT / "src" / "itpeasy" / "runtime"
TRANSPORT_PREFIXES = ("itpeasy.bridge", "itpeasy.mcp_server")


class TestRuntimeSplitShims(unittest.TestCase):
    def test_old_import_path_resolves_to_runtime_controller(self) -> None:
        self.assertIs(ShimBridgeController, RuntimeBridgeController)
        for name in (
            "apply_screen",
            "apply_project",
            "capture_screenshot",
            "undo",
            "list_screens",
            "open_screen",
            "focus_itp",
        ):
            self.assertTrue(callable(getattr(ShimBridgeController, name, None)), name)

    def test_result_dataclasses_are_shared_with_shim(self) -> None:
        self.assertIs(shim_automation.ApplyResult, runtime_models.ApplyResult)
        self.assertIs(shim_automation.HistoryEntry, runtime_models.HistoryEntry)
        self.assertIs(shim_automation.ProjectApplyResult, runtime_models.ProjectApplyResult)
        self.assertIs(shim_automation.UndoResult, runtime_models.UndoResult)
        fields = runtime_models.ProjectApplyResult.__dataclass_fields__
        for name in ("ok", "screen_targets", "templates", "popups", "warnings", "downgrade_reason"):
            self.assertIn(name, fields)

    def test_tree_window_capture_shims_reexport_runtime_objects(self) -> None:
        self.assertIs(shim_inspect_project_tree, runtime_tree.inspect_project_tree)
        self.assertIs(shim_focus_window, runtime_window.focus_window)
        self.assertIs(shim_encode_bgra_to_png, runtime_capture.encode_bgra_to_png)

    def test_runtime_modules_do_not_import_transport_layers(self) -> None:
        offenders: list[str] = []
        for path in sorted(RUNTIME_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:  # module-level imports only; HUD proxy is function-local
                modules: list[str] = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                for module in modules:
                    if module.startswith(TRANSPORT_PREFIXES):
                        offenders.append(f"{path.name}: {module}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()