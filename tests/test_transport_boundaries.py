"""P31-F transport boundary tests: CLI, bridge, and MCP use the backend facade.

Transports must not name the historical shims ``itpeasy.hmiproj`` or
``itpeasy.dsl.compiler``.  The shims themselves stay importable, and the facade
must be a pure re-export of the real backend implementations.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import itpeasy  # noqa: E402
from itpeasy.backend import clipboard as backend_clipboard  # noqa: E402
from itpeasy.backend import facade  # noqa: E402
from itpeasy.backend.file import export as file_export  # noqa: E402
from itpeasy.backend.file import project as file_project  # noqa: E402
from itpeasy.dsl import compiler as dsl_compiler  # noqa: E402
from itpeasy.hmiproj import export as hmiproj_export  # noqa: E402
from itpeasy.hmiproj import project as hmiproj_project  # noqa: E402


_SOURCE_ROOT = Path(itpeasy.__file__).resolve().parent

TRANSPORT_FILES = (
    _SOURCE_ROOT / "cli.py",
    _SOURCE_ROOT / "bridge" / "server.py",
    _SOURCE_ROOT / "mcp_server" / "server.py",
)

LEGACY_MODULES = ("itpeasy.hmiproj", "itpeasy.dsl.compiler")

FACADE_EXPORTS = frozenset(
    {
        "CompiledScreen",
        "HmiprojCodecError",
        "HmiprojExportError",
        "HmiprojExporter",
        "HmiprojPatchError",
        "HmiprojProject",
        "HmiprojProjectError",
        "HmiprojRebuildError",
        "HmiprojSafetyError",
        "NativeSqliteCodec",
        "PatchAuditSummary",
        "PatchOpResult",
        "PatchResult",
        "UnsafeWidgetError",
        "apply_hmiproj_patch",
        "compile_project",
        "compile_screen",
        "ensure_write_target_allowed",
        "is_encrypted",
        "rebuild_from_spec",
    }
)


def _module_name(path: Path) -> tuple[str, bool]:
    rel = path.relative_to(_SOURCE_ROOT).with_suffix("")
    parts = list(rel.parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return "itpeasy." + ".".join(parts), is_package


def _import_targets(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module, is_package = _module_name(path)
    package = module if is_package else module.rsplit(".", 1)[0]
    targets: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package
                for _ in range(node.level - 1):
                    base = base.rsplit(".", 1)[0]
                target = f"{base}.{node.module}" if node.module else base
            else:
                target = node.module or ""
            if target:
                targets.append(target)
    return targets


def _is_legacy(target: str) -> bool:
    return any(target == banned or target.startswith(banned + ".") for banned in LEGACY_MODULES)


class TestTransportImportSurface(unittest.TestCase):
    def test_transports_do_not_import_legacy_backend_paths(self) -> None:
        violations: list[str] = []
        for path in TRANSPORT_FILES:
            for target in _import_targets(path):
                if _is_legacy(target):
                    violations.append(f"{path.relative_to(_SOURCE_ROOT)}: imports {target}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_app_file_ops_imports_backend_facade(self) -> None:
        self.assertIn(
            "itpeasy.backend.facade",
            _import_targets(_SOURCE_ROOT / "app" / "file_ops.py"),
        )

    def test_slim_cli_only_orchestrates_mcp_bridge_and_doctor(self) -> None:
        targets = set(_import_targets(_SOURCE_ROOT / "cli.py"))
        self.assertIn("itpeasy.app.doctor", targets)
        self.assertIn("itpeasy.mcp_server.server", targets)
        self.assertIn("itpeasy.bridge.server", targets)
        self.assertNotIn("itpeasy.backend.file", targets)
        self.assertNotIn("itpeasy.backend.clipboard", targets)


class TestBackendFacade(unittest.TestCase):
    def test_facade_public_surface_is_explicit(self) -> None:
        self.assertEqual(set(facade.__all__), set(FACADE_EXPORTS))
        for name in FACADE_EXPORTS:
            self.assertTrue(hasattr(facade, name), f"facade is missing {name}")

    def test_facade_reexports_real_backend_objects(self) -> None:
        self.assertIs(facade.HmiprojProject, file_project.HmiprojProject)
        self.assertIs(facade.HmiprojProjectError, file_project.HmiprojProjectError)
        self.assertIs(facade.HmiprojExporter, file_export.HmiprojExporter)
        self.assertIs(facade.HmiprojExportError, file_export.HmiprojExportError)
        self.assertIs(facade.compile_screen, backend_clipboard.compile_screen)
        self.assertIs(facade.compile_project, backend_clipboard.compile_project)
        self.assertIs(facade.CompiledScreen, backend_clipboard.CompiledScreen)

    def test_facade_does_not_depend_on_legacy_shims(self) -> None:
        targets = _import_targets(_SOURCE_ROOT / "backend" / "facade.py")
        self.assertEqual([target for target in targets if _is_legacy(target)], [])
        self.assertEqual(
            {target for target in targets if target != "__future__"},
            {
                "itpeasy.backend.clipboard",
                "itpeasy.backend.file",
                "itpeasy.backend.file.export",
            },
        )


class TestLegacyShimsStillWork(unittest.TestCase):
    def test_legacy_shims_resolve_to_the_same_backend_objects(self) -> None:
        self.assertIs(hmiproj_project.HmiprojProject, file_project.HmiprojProject)
        self.assertIs(hmiproj_export.HmiprojExporter, file_export.HmiprojExporter)
        self.assertIs(dsl_compiler.compile_screen, backend_clipboard.compile_screen)


if __name__ == "__main__":
    unittest.main()