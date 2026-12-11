"""Architecture tests for the P31-G export reader/projector split.

``itpeasy.backend.file.export`` used to be one 1849-line module.  It is now a
package composed of :mod:`models`, :mod:`variants`, :mod:`mapping`,
:mod:`geometry`, :mod:`widgets`, :mod:`reader`, :mod:`projector` and
:mod:`exporter`.  These tests pin the two compatibility contracts:

* the package root keeps the pre-split public namespace (and the
  ``_json_value``/``_variable_action`` private helpers) identical, so
  :mod:`itpeasy.hmiproj.export` and the file backend keep importing it;
* the split stays acyclic and every module stays below 800 lines.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

PACKAGE = SRC / "itpeasy" / "backend" / "file" / "export"
BACKEND = "itpeasy.backend.file.export"
SHIM = "itpeasy.hmiproj.export"

#: Modules of the package, excluding ``__init__``.
SUBMODULES = (
    "exporter",
    "geometry",
    "mapping",
    "models",
    "projector",
    "reader",
    "variants",
    "widgets",
)

#: ``dir(itpeasy.backend.file.export)`` public names at baseline ``f14bc56``
#: (before the P31-G split).  The historical module star-imported its own
#: imports, so the incidental stdlib/model names are part of the contract.
BASELINE_PUBLIC_NAMES = frozenset(
    {
        "ACTIVATE_SCREEN_BY_NUMBER_ACTION_TYPE",
        "ALARM_VIEW_ACKNOWLEDGE_ACTION_TYPE",
        "ALARM_VIEW_SHOW_OPERATOR_NOTES_ACTION_TYPE",
        "ActionParamsError",
        "ActionSpec",
        "Any",
        "BIT_BUTTON_NAV_MODE",
        "BUILTIN_NAV_PARAM",
        "CANONICAL_CLASS_KIND",
        "CanvasSpec",
        "Counter",
        "DECREASE_VALUE_ACTION_TYPE",
        "DELETE_DATA_RECORD_ACTION_TYPE",
        "DSL_SCHEMA_VERSION",
        "ENVELOPE_PROPERTY_KEYS",
        "EventSpec",
        "ExportIssue",
        "ExportResult",
        "GET_DATA_RECORD_FROM_PLC_ACTION_TYPE",
        "GET_DATA_RECORD_NAME_ACTION_TYPE",
        "GET_DATA_RECORD_TAGS_FROM_PLC_ACTION_TYPE",
        "HmiprojCodecError",
        "HmiprojExportError",
        "HmiprojExporter",
        "HmiprojProject",
        "HmiprojProjectError",
        "INCREASE_VALUE_ACTION_TYPE",
        "INVERT_BIT_IN_TAG_ACTION_TYPE",
        "LOAD_DATA_RECORD_ACTION_TYPE",
        "LOGOFF_ACTION_TYPE",
        "LOGON_ACTION_TYPE",
        "LOG_TAG_GROUP_ACTION_TYPE",
        "LogonArgs",
        "MappedEventRow",
        "NATIVE_ACTION_TYPE",
        "NativeSqliteCodec",
        "OPEN_CONTROL_PANEL_ACTION_TYPE",
        "PUBLISH_TAG_ACTION_TYPE",
        "Path",
        "PlaceholderDeltaFlagArgs",
        "QBitArrayValue",
        "QBrushValue",
        "QColorValue",
        "QFontValue",
        "QPaletteValue",
        "QPenValue",
        "QVariantValue",
        "RANDOM_ACTION_TYPE",
        "RECIPE_ACTION_ITEM_SHAPES",
        "RESET_BIT_ACTION_TYPE",
        "RUN_SCRIPT_ACTION_TYPE",
        "SAVE_DATA_RECORD_ACTION_TYPE",
        "SEMANTIC_ACTION_SLOTS",
        "SET_BIT_ACTION_TYPE",
        "SET_BIT_IN_TAG_ACTION_TYPE",
        "SET_DATA_RECORD_TAGS_TO_PLC_ACTION_TYPE",
        "SET_DATA_RECORD_TO_PLC_ACTION_TYPE",
        "SET_LANGUAGE_ACTION_TYPE",
        "SET_RECIPE_TAGS_ACTION_TYPE",
        "SIGNAL_TO_TRIGGER",
        "SLOT_TO_ACTION",
        "SYSTEM_SCREEN_ID_START",
        "ScreenKind",
        "ScreenRecord",
        "ScreenRefArgs",
        "ScreenSpec",
        "TagDeltaFlagArgs",
        "TagRefArgs",
        "WidgetGeometry",
        "WidgetProperty",
        "WidgetRefArgs",
        "WidgetSpec",
        "annotations",
        "bit_button_nav_target",
        "build_class_kind_map",
        "dataclass",
        "default_widget_catalog",
        "encode_property_stream",
        "extract_widget_geometry",
        "field",
        "get_action_codec_by_slot",
        "is_empty_args",
        "map_function_row",
        "parse_bare_literal_args",
        "parse_data_record_args",
        "parse_group_child_ids",
        "parse_logon_args",
        "parse_placeholder_delta_flag_args",
        "parse_property_stream",
        "parse_publish_ref_args",
        "parse_screen_ref_args",
        "parse_tag_delta_flag_args",
        "parse_tag_list_ref_args",
        "parse_tag_literal_args",
        "parse_tag_ref_args",
        "parse_widget_ref_args",
        "re",
        "sqlite3",
    }
)

#: Private helpers the historical shim imported explicitly.
BASELINE_PRIVATE_NAMES = (
    "_group_event_rows",
    "_json_value",
    "_native_action",
    "_qcolor_json",
    "_qpalette_json",
    "_semantic_action",
    "_variable_action",
    "_variant_envelope",
)


def _public_names(module: object) -> set[str]:
    return {name for name in dir(module) if not name.startswith("_")}


def _module_class_tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _local_imports(path: Path) -> set[str]:
    """Return same-package module names imported by ``path``."""

    tree = _module_class_tree(path)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module and node.module in SUBMODULES:
                found.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(".") and alias.name[1:] in SUBMODULES:
                    found.add(alias.name[1:])
    return found


class TestExportPackageLayout(unittest.TestCase):
    def test_old_module_file_is_gone(self) -> None:
        self.assertFalse((PACKAGE.parent / "export.py").exists())
        self.assertTrue((PACKAGE / "__init__.py").is_file())
        for name in SUBMODULES:
            self.assertTrue((PACKAGE / f"{name}.py").is_file(), name)

    def test_every_module_stays_under_800_lines(self) -> None:
        for path in sorted(PACKAGE.glob("*.py")):
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(line_count, 800, f"{path.name}: {line_count} lines")

    def test_import_graph_is_acyclic(self) -> None:
        graph = {name: _local_imports(PACKAGE / f"{name}.py") for name in SUBMODULES}
        visiting: set[str] = set()
        done: set[str] = set()

        def visit(node: str, trail: tuple[str, ...]) -> None:
            if node in done:
                return
            self.assertNotIn(node, visiting, f"circular import: {' -> '.join(trail + (node,))}")
            visiting.add(node)
            for dependency in sorted(graph[node]):
                visit(dependency, trail + (node,))
            visiting.remove(node)
            done.add(node)

        for name in SUBMODULES:
            visit(name, ())

    def test_each_module_imports_first_in_a_fresh_interpreter(self) -> None:
        script = (
            "import sys\n"
            f"sys.path.insert(0, {str(SRC)!r})\n"
            "import {name}\n"
        )
        for module in SUBMODULES:
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-c", script.format(name=f"{BACKEND}.{module}")],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class TestExportPublicSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import itpeasy.backend.file.export as backend
        import itpeasy.hmiproj.export as shim

        cls.backend = backend
        cls.shim = shim

    def test_package_reexports_baseline_public_names(self) -> None:
        self.assertEqual(set(self.backend.__all__), set(BASELINE_PUBLIC_NAMES))
        self.assertLessEqual(BASELINE_PUBLIC_NAMES, _public_names(self.backend))

    def test_shim_and_package_public_identity(self) -> None:
        # ``install`` belongs to the shim machinery, not the old module surface.
        shim_public = _public_names(self.shim) - {"install"}
        self.assertEqual(shim_public, set(BASELINE_PUBLIC_NAMES))
        for name in sorted(BASELINE_PUBLIC_NAMES):
            with self.subTest(name=name):
                self.assertIs(
                    getattr(self.shim, name),
                    getattr(self.backend, name),
                )

    def test_private_helpers_are_importable_from_package_root(self) -> None:
        for name in BASELINE_PRIVATE_NAMES:
            with self.subTest(name=name):
                self.assertIs(
                    getattr(self.shim, name),
                    getattr(self.backend, name),
                )

    def test_exporter_keeps_its_entry_points(self) -> None:
        exporter = self.backend.HmiprojExporter
        for name in ("export_project", "export_screen"):
            self.assertTrue(callable(getattr(exporter, name)))
        self.assertEqual(
            [base.__name__ for base in exporter.__mro__[1:3]],
            ["_ReaderMixin", "_ProjectorMixin"],
        )

    def test_mixin_method_names_do_not_overlap(self) -> None:
        import itpeasy.backend.file.export.projector as projector_module
        import itpeasy.backend.file.export.reader as reader_module

        def methods(module: object, class_name: str) -> set[str]:
            cls = getattr(module, class_name)
            return {
                name
                for name, value in vars(cls).items()
                if callable(value) and not name.startswith("__")
            }

        reader_methods = methods(reader_module, "_ReaderMixin")
        projector_methods = methods(projector_module, "_ProjectorMixin")
        self.assertEqual(reader_methods & projector_methods, set())
        for name in reader_methods | projector_methods:
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(self.backend.HmiprojExporter, name)))


if __name__ == "__main__":
    unittest.main()