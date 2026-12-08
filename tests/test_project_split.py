"""Architecture tests for the P31-G file project package split.

``itpeasy.backend.file.project`` used to be one 2306-line module.  It is now a
package composed of :mod:`constants`, :mod:`errors`, :mod:`kinds`,
:mod:`components`, :mod:`model`, :mod:`write_screens`, :mod:`write_widgets`
and :mod:`batch`.  These tests pin the compatibility contracts:

* the package root keeps the pre-split public namespace identical, so
  :mod:`itpeasy.hmiproj.project` and ``itpeasy.backend.file`` keep importing
  the same objects;
* the split stays acyclic, every module stays below 800 lines, and each module
  can be imported first in a fresh interpreter;
* the mixin split keeps every method name unique and reachable on
  :class:`HmiprojProject`, and the constructor/entry-point signatures survive.
"""

from __future__ import annotations

import ast
import inspect
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

PACKAGE = SRC / "itpeasy" / "backend" / "file" / "project"
BACKEND = "itpeasy.backend.file.project"
SHIM = "itpeasy.hmiproj.project"

#: Modules of the package, excluding ``__init__``.
SUBMODULES = (
    "batch",
    "components",
    "constants",
    "errors",
    "kinds",
    "model",
    "write_screens",
    "write_widgets",
)

#: ``dir(itpeasy.backend.file.project)`` public names at the pre-split
#: baseline.  The historical module star-imported its own imports, so the
#: incidental stdlib/model names are part of the contract.
BASELINE_PUBLIC_NAMES = frozenset(
    {
        "ACCEPTANCE_DIR_PREFIX",
        "Any",
        "DEFAULT_MINIMAL_Z_BOUNDS",
        "DuplicateScreenResult",
        "FOLDER_ID_TO_KIND",
        "FOLDER_NAME_TO_KIND",
        "HmiprojProject",
        "HmiprojProjectError",
        "HmiprojWriteBatch",
        "I18N_DEFAULT_LOCALE_COLUMN",
        "I18N_SCREEN_LIST_CLASS",
        "I18N_TABLE",
        "I18N_TITLE_PROP",
        "Iterable",
        "KIND_TO_FOLDER_ID",
        "MINIMAL_Z_BOUNDS",
        "NativeSqliteCodec",
        "PROTECTED_WRITE_DIRS",
        "Path",
        "QT_TYPE_BOOL",
        "QT_TYPE_DOUBLE",
        "QT_TYPE_INT",
        "QT_TYPE_QBRUSH",
        "QT_TYPE_QBYTEARRAY",
        "QT_TYPE_QRECTF",
        "QT_TYPE_QSIZE",
        "QT_TYPE_QSTRING",
        "QT_TYPE_QSTRINGLIST",
        "QT_TYPE_QVARIANTLIST",
        "QVariantValue",
        "SCRATCH_DIR_MARKER",
        "SYSTEM_SCREEN_ID_START",
        "ScreenKind",
        "ScreenRecord",
        "SerializeBridgeError",
        "TEMPLATE_ID_MAX",
        "WIDGET_ID_LIMIT",
        "WidgetProperty",
        "ZValueAlignmentError",
        "annotations",
        "append_group_child_id",
        "binascii",
        "build_group_data",
        "build_minimal_screen_data",
        "classify_folder",
        "encode_property_stream",
        "math",
        "next_positive_screen_list_id",
        "next_template_screen_list_id",
        "parse_group_child_ids",
        "parse_property_stream",
        "register_popup_preinit",
        "rewrite_group_child_ids",
        "rewrite_group_zvalue",
        "rewrite_screen_property",
        "rewrite_widget_position",
        "rewrite_widget_zvalue",
        "screen_is_visible",
    }
)

#: Private helpers the pre-split module root exposed (and still must).
BASELINE_PRIVATE_NAMES = (
    "_GROUP_UNKNOWN",
    "_I18N_LOCALE_COLUMNS",
    "_bind_template_blob",
    "_is_within_dir",
    "_normalize_folder_name",
    "_register_popup_preinit_file",
    "_rewrite_property_blob",
    "_validated_kind",
)

#: Names re-exported by ``itpeasy.backend.file.__init__`` from ``.project``.
BACKEND_FILE_NAMES = (
    "FOLDER_ID_TO_KIND",
    "FOLDER_NAME_TO_KIND",
    "KIND_TO_FOLDER_ID",
    "SYSTEM_SCREEN_ID_START",
    "TEMPLATE_ID_MAX",
    "HmiprojProject",
    "HmiprojProjectError",
    "HmiprojWriteBatch",
    "append_group_child_id",
    "build_minimal_screen_data",
    "classify_folder",
    "next_positive_screen_list_id",
    "next_template_screen_list_id",
    "register_popup_preinit",
    "rewrite_screen_property",
    "rewrite_widget_position",
    "screen_is_visible",
)


def _public_names(module: object) -> set[str]:
    return {name for name in dir(module) if not name.startswith("_")}


def _local_imports(path: Path) -> set[str]:
    """Return same-package module names imported by ``path`` (``""`` = root).

    ``TYPE_CHECKING`` blocks are type-only and do not create a runtime cycle
    (``batch`` imports ``model`` only for annotations).
    """

    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()

    class Visitor(ast.NodeVisitor):
        def visit_If(self, node: ast.If) -> None:
            if isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
                for child in node.orelse:
                    self.visit(child)
                return
            self.generic_visit(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if node.level == 1:
                target = node.module or ""
                if target in SUBMODULES:
                    found.add(target)

    Visitor().visit(tree)
    return found


def _own_callables(cls: type) -> set[str]:
    return {
        name
        for name, value in vars(cls).items()
        if callable(value) and not name.startswith("__")
    }


def _parameter_names(func: object) -> list[str]:
    return list(inspect.signature(func).parameters)


def _keyword_only(func: object) -> set[str]:
    return {
        name
        for name, parameter in inspect.signature(func).parameters.items()
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY
    }


class TestProjectPackageLayout(unittest.TestCase):
    def test_old_module_file_is_gone(self) -> None:
        self.assertFalse((PACKAGE.parent / "project.py").exists())
        self.assertTrue((PACKAGE / "__init__.py").is_file())
        for name in SUBMODULES:
            self.assertTrue((PACKAGE / f"{name}.py").is_file(), name)

    def test_every_module_stays_under_800_lines(self) -> None:
        for path in sorted(PACKAGE.glob("*.py")):
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(line_count, 800, f"{path.name}: {line_count} lines")

    def test_import_graph_is_acyclic(self) -> None:
        graph = {name: _local_imports(PACKAGE / f"{name}.py") for name in SUBMODULES}
        graph[""] = _local_imports(PACKAGE / "__init__.py")
        visiting: set[str] = set()
        done: set[str] = set()

        def visit(node: str, trail: tuple[str, ...]) -> None:
            if node in done:
                return
            self.assertNotIn(
                node, visiting, f"circular import: {' -> '.join(trail + (node,))}"
            )
            visiting.add(node)
            for dependency in sorted(graph[node]):
                visit(dependency, trail + (node,))
            visiting.remove(node)
            done.add(node)

        for name in graph:
            visit(name, ())

    def test_each_module_imports_first_in_a_fresh_interpreter(self) -> None:
        targets = [BACKEND] + [f"{BACKEND}.{name}" for name in SUBMODULES]
        for module in targets:
            script = f"import sys\nsys.path.insert(0, {str(SRC)!r})\nimport {module}\n"
            with self.subTest(module=module):
                result = subprocess.run(
                    [sys.executable, "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class TestProjectPublicSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import itpeasy.backend.file as file_backend
        import itpeasy.backend.file.project as backend
        import itpeasy.hmiproj.project as shim

        cls.file_backend = file_backend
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

    def test_backend_file_reexports_are_identical(self) -> None:
        for name in BACKEND_FILE_NAMES:
            with self.subTest(name=name):
                self.assertIs(
                    getattr(self.file_backend, name),
                    getattr(self.backend, name),
                )

    def test_qt_type_constants_are_preserved(self) -> None:
        expected = {
            "QT_TYPE_BOOL": 1,
            "QT_TYPE_INT": 2,
            "QT_TYPE_DOUBLE": 6,
            "QT_TYPE_QVARIANTLIST": 9,
            "QT_TYPE_QSTRING": 10,
            "QT_TYPE_QSTRINGLIST": 11,
            "QT_TYPE_QBYTEARRAY": 12,
            "QT_TYPE_QRECTF": 20,
            "QT_TYPE_QSIZE": 21,
            "QT_TYPE_QBRUSH": 66,
        }
        for name, value in expected.items():
            with self.subTest(name=name):
                self.assertEqual(getattr(self.backend, name), value)
                self.assertIs(getattr(self.shim, name), getattr(self.backend, name))

    def test_classes_keep_their_historical_module_identity(self) -> None:
        for name in (
            "HmiprojProject",
            "HmiprojWriteBatch",
            "HmiprojProjectError",
            "ZValueAlignmentError",
        ):
            with self.subTest(name=name):
                self.assertEqual(getattr(self.backend, name).__module__, BACKEND)

    def test_package_level_protected_dirs_patch_reaches_the_function(self) -> None:
        # ``test_hmiproj_create_screen`` patches the shim module attribute,
        # which the forwarding shim writes onto the package root.
        from itpeasy.backend.file.project import kinds

        patched = (Path("D:/protected-root"),)
        with mock.patch.object(self.backend, "PROTECTED_WRITE_DIRS", patched):
            self.assertEqual(kinds._protected_write_dirs(), patched)
        self.assertEqual(
            kinds._protected_write_dirs(),
            tuple(self.backend.PROTECTED_WRITE_DIRS),
        )


class TestProjectClassSurfaces(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import itpeasy.backend.file.project.batch as batch_module
        import itpeasy.backend.file.project.model as model_module
        import itpeasy.backend.file.project.write_screens as screens_module
        import itpeasy.backend.file.project.write_widgets as widgets_module

        cls.model_module = model_module
        cls.screens_module = screens_module
        cls.widgets_module = widgets_module
        cls.batch_module = batch_module
        cls.project_cls = model_module.HmiprojProject
        cls.batch_cls = batch_module.HmiprojWriteBatch

    def test_mixin_bases_and_mro(self) -> None:
        self.assertEqual(
            [base.__name__ for base in self.project_cls.__bases__],
            [
                "_ProjectReadMixin",
                "_ProjectScreenWriteMixin",
                "_ProjectWidgetWriteMixin",
            ],
        )

    def test_mixin_method_names_do_not_overlap(self) -> None:
        read_methods = _own_callables(self.model_module._ProjectReadMixin)
        screen_methods = _own_callables(self.screens_module._ProjectScreenWriteMixin)
        widget_methods = _own_callables(self.widgets_module._ProjectWidgetWriteMixin)
        self.assertEqual(read_methods & screen_methods, set())
        self.assertEqual(read_methods & widget_methods, set())
        self.assertEqual(screen_methods & widget_methods, set())
        for name in read_methods | screen_methods | widget_methods:
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(self.project_cls, name)))

    def test_project_constructor_signature(self) -> None:
        init = self.project_cls.__init__
        self.assertEqual(_parameter_names(init), ["self", "codec", "path", "qt_major"])
        self.assertEqual(_keyword_only(init), {"codec", "path", "qt_major"})
        self.assertEqual(inspect.signature(init).parameters["qt_major"].default, 4)

    def test_batch_constructor_signature(self) -> None:
        init = self.batch_cls.__init__
        self.assertEqual(
            _parameter_names(init), ["self", "project", "excluded_screen_list_ids"]
        )
        self.assertEqual(_keyword_only(init), {"excluded_screen_list_ids"})

    def test_project_entry_point_signatures(self) -> None:
        create = self.project_cls.create_screen
        self.assertEqual(
            _parameter_names(create), ["self", "kind", "name", "data", "register_popup_preinit"]
        )
        self.assertEqual(_keyword_only(create), {"data", "register_popup_preinit"})
        self.assertEqual(
            _parameter_names(self.project_cls.add_widget),
            [
                "self",
                "screen_list_id",
                "source_project",
                "source_screen_row_id",
                "name",
                "x",
                "y",
                "align_z_value",
            ],
        )
        self.assertEqual(
            _keyword_only(self.project_cls.add_widget),
            {"source_project", "source_screen_row_id", "name", "x", "y", "align_z_value"},
        )
        self.assertEqual(
            _parameter_names(self.project_cls.begin_batch),
            ["self", "excluded_screen_list_ids"],
        )

    def test_batch_entry_points_mirror_the_project_class(self) -> None:
        public = {
            name
            for name in _own_callables(self.batch_cls)
            if not name.startswith("_")
        }
        for name in (
            "create_screen",
            "set_screen_property",
            "bind_template",
            "add_widget_copy",
            "add_widget_data",
            "add_group_row",
            "add_event",
        ):
            with self.subTest(name=name):
                self.assertIn(name, public)
                self.assertTrue(callable(getattr(self.batch_cls, name)))


if __name__ == "__main__":
    unittest.main()