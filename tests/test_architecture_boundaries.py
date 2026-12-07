"""Import-boundary and screen-kind contract tests (P31-0).

The architecture document declares one DSL and two execution backends.  These
tests pin the seams that are enforceable today; the transitional compiler /
validator imports of ``profiles`` and ``qt`` are explicitly allowed until the
clipboard backend move (P31-E).
"""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

import itpeasy
from itpeasy.backend import screen_kinds
from itpeasy.backend.protocols import (
    ClipboardCompiler,
    DesktopRuntime,
    ProjectReadBackend,
    ProjectWriteBackend,
    Transport,
)
from itpeasy.dsl.kinds import EMPTY_SCREEN_KINDS, SPEC_SCREEN_KINDS
from itpeasy.hmiproj import project as hmiproj_project
from itpeasy.profiles.V1R7C03SPC2 import adapter


_SOURCE_ROOT = Path(itpeasy.__file__).resolve().parent

# P31-D: the file backend decodes Qt-serialized widget rows.  It may use the
# pure QDataStream codec, but no other ``itpeasy.qt`` module or backend.
FILE_BACKEND_ALLOWED_IMPORTS = frozenset({"itpeasy.qt.datastream"})


def _is_allowed_backend_import(module: str, target: str) -> bool:
    if not (module == "itpeasy.backend.file" or module.startswith("itpeasy.backend.file.")):
        return False
    return any(
        target == allowed or target.startswith(allowed + ".")
        for allowed in FILE_BACKEND_ALLOWED_IMPORTS
    )


def _module_name(path: Path) -> tuple[str, bool]:
    rel = path.relative_to(_SOURCE_ROOT).with_suffix("")
    parts = list(rel.parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return "itpeasy." + ".".join(parts), is_package


def _source_path(*parts: str) -> Path:
    """Resolve a logical module path to its module file or package __init__.

    P31-G converts several giant modules into packages without changing their
    import surface.  Tests should name the logical module, not the physical
    file, so the same boundary assertion applies before and after the split.
    """
    path = _SOURCE_ROOT.joinpath(*parts)
    if path.suffix == ".py" and not path.exists():
        package_init = path.with_suffix("").joinpath("__init__.py")
        if package_init.exists():
            return package_init
    return path


def _import_targets_file(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module, is_package = _module_name(path)
    package = module if is_package else module.rsplit(".", 1)[0]
    targets: list[str] = []

    class Visitor(ast.NodeVisitor):
        def visit_If(self, node: ast.If) -> None:
            # TYPE_CHECKING imports are type-only and do not create runtime
            # coupling; skip the guarded body but still inspect the else branch.
            if (
                isinstance(node.test, ast.Name)
                and node.test.id == "TYPE_CHECKING"
            ):
                for child in node.orelse:
                    self.visit(child)
                return
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            targets.extend(alias.name for alias in node.names)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.level:
                base = package
                for _ in range(node.level - 1):
                    base = base.rsplit(".", 1)[0]
                target = f"{base}.{node.module}" if node.module else base
            else:
                target = node.module or ""
            if target:
                targets.append(target)

    Visitor().visit(tree)
    return targets


def _import_targets(path: Path) -> list[str]:
    """Return imports for a module file or every module in a package."""
    if path.name == "__init__.py":
        targets: list[str] = []
        for module_path in sorted(path.parent.glob("*.py")):
            targets.extend(_import_targets_file(module_path))
        return targets
    return _import_targets_file(path)


def _forbidden_for(module: str) -> set[str]:
    if module == "itpeasy.backend.clipboard" or module.startswith(
        "itpeasy.backend.clipboard."
    ):
        # The clipboard backend is the one backend that is expected to know
        # about Qt payloads and the version profile adapter.
        return {
            "itpeasy.hmiproj",
            "itpeasy.bridge",
            "itpeasy.importers",
            "itpeasy.runtime",
        }
    if module == "itpeasy.backend" or module.startswith("itpeasy.backend."):
        return {
            "itpeasy.hmiproj",
            "itpeasy.bridge",
            "itpeasy.importers",
            "itpeasy.runtime",
            "itpeasy.profiles",
            "itpeasy.qt",
        }
    if module == "itpeasy.dsl" or module.startswith("itpeasy.dsl."):
        forbidden = {
            "itpeasy.hmiproj",
            "itpeasy.bridge",
            "itpeasy.importers",
            "itpeasy.runtime",
        }
        # P31-E: dsl.__init__ lazily imports the clipboard backend and
        # dsl.compiler is a pure compatibility shim. The rest of the DSL must
        # stay independent of the backend and Qt/profile layers.
        if module not in {"itpeasy.dsl", "itpeasy.dsl.compiler"}:
            forbidden |= {"itpeasy.backend", "itpeasy.profiles", "itpeasy.qt"}
        return forbidden
    if module == "itpeasy.hmiproj" or module.startswith("itpeasy.hmiproj."):
        return {"itpeasy.bridge", "itpeasy.importers", "itpeasy.runtime"}
    if module == "itpeasy.profiles" or module.startswith("itpeasy.profiles."):
        return {
            "itpeasy.backend",
            "itpeasy.hmiproj",
            "itpeasy.bridge",
            "itpeasy.importers",
            "itpeasy.runtime",
        }
    return set()


class TestImportBoundaries(unittest.TestCase):
    def test_source_packages_respect_declared_boundaries(self) -> None:
        violations: list[str] = []
        for path in sorted(_SOURCE_ROOT.rglob("*.py")):
            module, _ = _module_name(path)
            forbidden = _forbidden_for(module)
            if not forbidden:
                continue
            for target in _import_targets(path):
                if _is_allowed_backend_import(module, target):
                    continue
                for banned in forbidden:
                    if target == banned or target.startswith(banned + "."):
                        violations.append(f"{module}: imports {target}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_transitional_allowlist_is_explicit(self) -> None:
        # P31-E moved the Qt/profile coupling into the clipboard backend. The
        # old dsl.compiler path is a shim and must stay free of profiles.
        self.assertTrue(adapter.__name__.startswith("itpeasy.profiles."))
        self.assertTrue(hmiproj_project.__name__.startswith("itpeasy.hmiproj."))
        shim_targets = _import_targets(_SOURCE_ROOT / "dsl" / "compiler.py")
        self.assertIn("itpeasy.backend.clipboard.compiler", shim_targets)
        self.assertNotIn("itpeasy.profiles.base", shim_targets)
        backend_targets = _import_targets(
            _source_path("backend", "clipboard", "compiler.py")
        )
        self.assertIn("itpeasy.profiles.base", backend_targets)

    def test_file_backend_qt_allowlist_is_narrow(self) -> None:
        # P31-D: only the pure datastream codec is allowed for the file
        # backend; the rest of ``itpeasy.qt`` stays forbidden.
        self.assertIn(
            "itpeasy.qt.datastream",
            _import_targets(_source_path("backend", "file", "project.py")),
        )
        self.assertTrue(
            _is_allowed_backend_import("itpeasy.backend.file.project", "itpeasy.qt.datastream")
        )
        self.assertFalse(
            _is_allowed_backend_import("itpeasy.backend.file.project", "itpeasy.qt.metatypes")
        )
        self.assertFalse(
            _is_allowed_backend_import("itpeasy.backend.clipboard.compiler", "itpeasy.qt.datastream")
        )


class TestScreenKindSpec(unittest.TestCase):
    def test_protocol_table_covers_every_dsl_kind(self) -> None:
        self.assertEqual(set(screen_kinds.SCREEN_KIND_SPECS), set(SPEC_SCREEN_KINDS))
        for kind, spec in screen_kinds.SCREEN_KIND_SPECS.items():
            self.assertEqual(spec.kind, kind)
            self.assertEqual(screen_kinds.KIND_TO_FOLDER_ID[kind], spec.folder_id)
            self.assertEqual(screen_kinds.FOLDER_ID_TO_KIND[spec.folder_id], kind)
            self.assertEqual(screen_kinds.SCREEN_TYPE_FLAGS[kind], spec.qt_type_flag)

    def test_empty_screen_kinds_match_protocol_table(self) -> None:
        self.assertEqual(
            set(screen_kinds.EMPTY_SCREEN_KINDS),
            set(EMPTY_SCREEN_KINDS),
        )

    def test_adapter_and_project_maps_are_the_same_table(self) -> None:
        self.assertEqual(dict(adapter.SCREEN_TYPE_FLAGS), dict(screen_kinds.SCREEN_TYPE_FLAGS))
        self.assertEqual(
            dict(hmiproj_project.KIND_TO_FOLDER_ID),
            dict(screen_kinds.KIND_TO_FOLDER_ID),
        )
        self.assertEqual(
            dict(hmiproj_project.FOLDER_ID_TO_KIND),
            dict(screen_kinds.FOLDER_ID_TO_KIND),
        )

    def test_unknown_kind_raises(self) -> None:
        with self.assertRaises(ValueError):
            screen_kinds.screen_kind_spec("unknown")


class TestBackendProtocols(unittest.TestCase):
    def test_protocols_declare_the_expected_seams(self) -> None:
        expected = {
            ProjectReadBackend: {"read_project", "list_screens"},
            ProjectWriteBackend: {"export_project", "rebuild_project"},
            ClipboardCompiler: {"compile_screen", "compile_project"},
            DesktopRuntime: {
                "apply_screen",
                "apply_project",
                "open_screen",
                "list_screens",
                "capture_screenshot",
                "undo",
            },
            Transport: {"handle"},
        }
        for protocol, methods in expected.items():
            for method in methods:
                self.assertTrue(
                    callable(getattr(protocol, method, None)),
                    f"{protocol.__name__}.{method} is missing",
                )

    def test_bridge_controller_conforms_to_desktop_runtime_protocol(self) -> None:
        from itpeasy.runtime.controller import BridgeController

        ctrl = BridgeController(
            clipboard_writer=lambda *a, **kw: None,
            window_finder=lambda: [],
        )
        self.assertIsInstance(ctrl, DesktopRuntime)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()