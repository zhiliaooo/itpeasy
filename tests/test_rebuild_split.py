"""P31-G guards for the rebuild stage split.

The mechanical split moved the stage helpers into
``itpeasy.backend.file.rebuild_parts`` while keeping the orchestration and
every historical import name in ``itpeasy.backend.file.rebuild`` (and its
``itpeasy.hmiproj.rebuild`` shim).  These tests pin that surface: name
identity through the shim, the explicit private imports the shim needs,
the file-size budget, and the one-way dependency direction.
"""

from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import itpeasy  # noqa: E402
from itpeasy.backend.file import rebuild as file_rebuild  # noqa: E402
from itpeasy.hmiproj import rebuild as shim_rebuild  # noqa: E402


_SOURCE_ROOT = Path(itpeasy.__file__).resolve().parent
_REBUILD_PY = _SOURCE_ROOT / "backend" / "file" / "rebuild.py"
_PARTS_DIR = _SOURCE_ROOT / "backend" / "file" / "rebuild_parts"

_MAX_FILE_LINES = 800

#: Names the compatibility shim explicitly imports besides ``*``.
SHIM_EXPLICIT_NAMES = (
    "_INVALID_SEMANTIC_ARGS",
    "_apply_screen_level_properties",
    "_build_semantic_args",
    "_rebuild_spec_groups",
    "_remap_event_target",
    "_screen_entries",
    "_write_event_rows",
)

#: Historical public/private surface that must stay resolvable with identical
#: objects on both the implementation module and the shim.
STABLE_NAMES = (
    "HmiprojRebuildError",
    "UnsafeWidgetError",
    "rebuild_from_spec",
    "compare_specs",
    "build_clear_screen_statements",
    "split_clear_screen_ids",
    "format_screen_ref_args",
    "format_tag_ref_args",
    "shifted_pos",
    "screen_background_brush",
    "compile_widget_dict",
    "builtin_action_position",
    "compiler_builtin_action_position",
    "matching_builtin_action_position",
    "remap_builtin_target",
    "remap_native_args",
    "build_event_rows",
    "_find_unsafe_widgets",
    "ACTION_TO_SLOT",
    "TRIGGER_TO_SIGNAL",
    "CLEAR_ID_UPPER_BOUND",
    "SCREEN_BACKGROUND_KEY",
    "SCREEN_TITLE_KEY",
    "PROJECT_SCREEN_SIZE_KEY",
    "PRESERVED_SCREEN_KINDS",
) + SHIM_EXPLICIT_NAMES


def _module_name(path: Path) -> tuple[str, bool]:
    rel = path.relative_to(_SOURCE_ROOT).with_suffix("")
    parts = list(rel.parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return "itpeasy." + ".".join(parts), is_package


def _import_targets(path: Path) -> list[str]:
    """Absolute import targets declared by ``path`` (relative ones resolved)."""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    module, is_package = _module_name(path)
    package = module if is_package else module.rsplit(".", 1)[0]
    targets: list[str] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                targets.extend(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                if child.level:
                    base = package
                    for _ in range(child.level - 1):
                        base = base.rsplit(".", 1)[0]
                    target = f"{base}.{child.module}" if child.module else base
                else:
                    target = child.module or ""
                if target:
                    targets.append(target)
            else:
                visit(child)

    visit(tree)
    return targets


class TestRebuildSplitSurface(unittest.TestCase):
    def test_public_names_are_identical_through_the_shim(self) -> None:
        for name in STABLE_NAMES:
            self.assertTrue(
                hasattr(shim_rebuild, name), f"shim lost name {name}"
            )
            self.assertIs(
                getattr(file_rebuild, name),
                getattr(shim_rebuild, name),
                f"{name} differs between implementation and shim",
            )

    def test_shim_private_imports_exist(self) -> None:
        for name in SHIM_EXPLICIT_NAMES:
            self.assertTrue(
                hasattr(file_rebuild, name),
                f"rebuild.py no longer exports {name}",
            )

    def test_shim_forwards_writes_to_the_implementation(self) -> None:
        self.assertIs(shim_rebuild._impl, file_rebuild)
        self.assertEqual(shim_rebuild.__class__.__name__, "_ForwardingModule")


class TestRebuildSplitLayout(unittest.TestCase):
    def test_rebuild_module_stays_below_the_size_budget(self) -> None:
        line_count = len(_REBUILD_PY.read_text(encoding="utf-8").splitlines())
        self.assertLess(line_count, _MAX_FILE_LINES, f"rebuild.py: {line_count}")

    def test_every_rebuild_part_stays_below_the_size_budget(self) -> None:
        paths = sorted(_PARTS_DIR.glob("*.py"))
        self.assertTrue(paths, "rebuild_parts package is missing")
        for path in paths:
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(
                line_count, _MAX_FILE_LINES, f"{path.name}: {line_count}"
            )

    def test_parts_never_import_the_orchestration_module(self) -> None:
        offenders: list[str] = []
        for path in sorted(_PARTS_DIR.glob("*.py")):
            for target in _import_targets(path):
                if target == "itpeasy.backend.file.rebuild":
                    offenders.append(f"{path.name}: imports {target}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_parts_dependency_order_is_one_way(self) -> None:
        # errors/io -> navigation/events -> widgets/properties -> passes.
        # A cycle would show up as a part importing a module that (directly or
        # indirectly) imports it back; the static check below pins the layer
        # edges the split relies on.
        forbidden = {
            "errors.py": {"io", "navigation", "widgets", "properties", "events"},
            "io.py": {"navigation", "widgets", "properties", "events"},
            "navigation.py": {"widgets", "properties", "events"},
            "events.py": {"widgets", "properties"},
            "widgets.py": {"properties"},
        }
        for filename, banned in forbidden.items():
            path = _PARTS_DIR / filename
            relative_targets = {
                target.rsplit(".", 1)[-1]
                for target in _import_targets(path)
                if target.startswith("itpeasy.backend.file.rebuild_parts.")
            }
            self.assertEqual(
                relative_targets & banned,
                set(),
                f"{filename} imports {sorted(relative_targets & banned)}",
            )


if __name__ == "__main__":
    unittest.main()