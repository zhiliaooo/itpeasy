"""P31-G: compiler package split invariants.

The former ``itpeasy.backend.clipboard.compiler`` module became a package.
These tests pin the compatibility surface and the structural rules of the
split; payload byte equality is covered by the existing compiler tests
(``test_dsl_and_compiler.py``, ``test_clipboard_screen_*.py``,
``test_compiler_extra_roundtrip.py``) and by recompiling a fixture through both
facades here.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import itpeasy.backend.clipboard as clipboard_backend  # noqa: E402
import itpeasy.backend.clipboard.compiler as compiler_pkg  # noqa: E402
import itpeasy.dsl.compiler as legacy_shim  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_DIR = REPO_ROOT / "src" / "itpeasy" / "backend" / "clipboard" / "compiler"
PACKAGE_NAME = "itpeasy.backend.clipboard.compiler"
MAX_MODULE_LINES = 800

#: Names callers could reach from the old single-module path (public facade plus
#: the private helpers forwarded by ``itpeasy.dsl.compiler.__getattr__``).
REQUIRED_NAMES = frozenset(
    {
        "ALIGN_MAP",
        "IDENTITY_TRANSFORM",
        "INT_GEOMETRY_QTYPES",
        "NATIVE_ENVELOPE_KEYS",
        "NATIVE_TEXT_INSET_X",
        "ORIENTATION_MAP",
        "PADDED_FRAME_WIDGET_TYPES",
        "PEN_STYLE_MAP",
        "SIGNAL_MAP",
        "CompiledScreen",
        "CompiledWidgetSteps",
        "ExtraFidelityWarning",
        "compile_project",
        "compile_screen",
        "compile_widget_steps",
        "resolve_screen_target",
        "_assemble_semantic_action",
        "_extra_widget_property",
        "_build_group_blocks",
        "_build_scope_payload",
        "_compile_actions_core",
        "_compile_native_widget",
        "_compile_screen_events",
        "_compile_single_widget",
        "_compile_widget_actions",
        "_dedupe_screen_refs",
        "_encode_extra_props",
        "_expand_padded_widget",
        "_extra_declared_qtype",
        "_native_geometry_values",
        "_resolve_and_compile_blocks",
        "_resolve_template_refs",
        "_screen_prop_args",
    }
)


def _package_modules() -> dict[str, Path]:
    modules: dict[str, Path] = {}
    for path in sorted(PACKAGE_DIR.glob("*.py")):
        module = PACKAGE_NAME if path.stem == "__init__" else f"{PACKAGE_NAME}.{path.stem}"
        modules[module] = path
    return modules


def _relative_import_edges(path: Path) -> set[str]:
    """Return package-internal modules imported by ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    current_package = PACKAGE_NAME
    edges: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        parts = current_package.split(".")
        base = ".".join(parts[: len(parts) - (node.level - 1)])
        target = f"{base}.{node.module}" if node.module else base
        edges.add(target)
    return edges


class TestFacadeCompatibility(unittest.TestCase):
    def test_package_reexports_every_required_name(self) -> None:
        missing = sorted(name for name in REQUIRED_NAMES if not hasattr(compiler_pkg, name))
        self.assertEqual(missing, [])

    def test_package_all_names_are_importable(self) -> None:
        missing = sorted(name for name in compiler_pkg.__all__ if not hasattr(compiler_pkg, name))
        self.assertEqual(missing, [])

    def test_legacy_shim_re_exports_package_names_with_identity(self) -> None:
        for name in compiler_pkg.__all__:
            self.assertIs(
                getattr(legacy_shim, name),
                getattr(compiler_pkg, name),
                f"itpeasy.dsl.compiler.{name} is not the package object",
            )

    def test_backend_facade_re_exports_package_names_with_identity(self) -> None:
        for name in clipboard_backend.__all__:
            self.assertIs(
                getattr(clipboard_backend, name),
                getattr(compiler_pkg, name),
                f"itpeasy.backend.clipboard.{name} is not the package object",
            )

    def test_private_helpers_import_from_package_root(self) -> None:
        from itpeasy.backend.clipboard.compiler import (  # noqa: PLC0415
            _assemble_semantic_action,
            _extra_widget_property,
        )

        self.assertIs(_assemble_semantic_action, compiler_pkg._assemble_semantic_action)
        self.assertIs(_extra_widget_property, compiler_pkg._extra_widget_property)

    def test_old_module_file_is_gone(self) -> None:
        self.assertFalse((REPO_ROOT / "src" / "itpeasy" / "backend" / "clipboard" / "compiler.py").exists())


class TestModuleStructure(unittest.TestCase):
    def test_expected_modules_exist(self) -> None:
        modules = _package_modules()
        stems = {"__init__" if name == PACKAGE_NAME else name.rsplit(".", 1)[-1] for name in modules}
        self.assertTrue(
            {"__init__", "models", "extra", "extra_shapes", "widgets", "actions", "blocks", "screen"}
            <= stems,
            stems,
        )

    def test_every_module_is_under_line_limit(self) -> None:
        oversized = {
            path.name: len(path.read_text(encoding="utf-8").splitlines())
            for path in PACKAGE_DIR.glob("*.py")
            if len(path.read_text(encoding="utf-8").splitlines()) >= MAX_MODULE_LINES
        }
        self.assertEqual(oversized, {})

    def test_no_circular_relative_imports(self) -> None:
        modules = _package_modules()
        graph = {
            module: {edge for edge in _relative_import_edges(path) if edge in modules}
            for module, path in modules.items()
        }
        visiting: set[str] = set()
        visited: set[str] = set()
        cycles: list[list[str]] = []

        def visit(node: str, stack: list[str]) -> None:
            if node in visited:
                return
            if node in visiting:
                start = stack.index(node)
                cycles.append(stack[start:] + [node])
                return
            visiting.add(node)
            stack.append(node)
            for neighbour in sorted(graph[node]):
                visit(neighbour, stack)
            stack.pop()
            visiting.remove(node)
            visited.add(node)

        for module in sorted(graph):
            visit(module, [])
        self.assertEqual(cycles, [])


class TestPayloadFacadeEquivalence(unittest.TestCase):
    def test_fixture_compiles_to_identical_payload_through_both_facades(self) -> None:
        raw = json.loads(
            (REPO_ROOT / "examples" / "demo_monitor_screen.json").read_text(encoding="utf-8")
        )
        spec = ScreenSpec.from_dict(raw)
        for scope in ("widgets", "whole_screen"):
            legacy = legacy_shim.compile_screen(
                spec, paste_scope=scope, target_version="V1R7C03SPC2"
            )
            package = compiler_pkg.compile_screen(
                spec, paste_scope=scope, target_version="V1R7C03SPC2"
            )
            self.assertEqual(legacy.clipboard_items, package.clipboard_items)
            self.assertEqual(legacy.events, package.events)
            self.assertEqual(legacy.screen_refs, package.screen_refs)
            self.assertTrue(legacy.clipboard_items)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()