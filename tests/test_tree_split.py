"""P31-G tree split: facade surface, monkeypatch compatibility, and layering.

The flat ``itpeasy.runtime.tree`` module became a facade over
``itpeasy.runtime.tree_parts``.  These tests pin the parts that the rest of
the desktop path depends on:

* every name exported by ``itpeasy.bridge.tree`` is the same object as the
  facade's name (so old imports and the compatibility shim keep working);
* patching the facade's OCR runner still drives ``inspect_project_tree`` --
  this is a hard requirement of the existing bridge tests and of real desktop
  stubbing;
* the package stays under the 800-line-per-module ceiling;
* the import graph stays acyclic.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import itpeasy.runtime.tree as runtime_tree  # noqa: E402
from itpeasy.runtime.tree_parts import inspect as tree_inspect  # noqa: E402
from itpeasy.runtime.tree_parts import input as tree_input  # noqa: E402
from itpeasy.runtime.tree_parts import ocr as tree_ocr  # noqa: E402
from itpeasy.runtime.tree_parts import operations as tree_operations  # noqa: E402


RUNTIME_DIR = REPO_ROOT / "src" / "itpeasy" / "runtime"
TREE_PY = RUNTIME_DIR / "tree.py"
PARTS_DIR = RUNTIME_DIR / "tree_parts"
SHIM_PATH = REPO_ROOT / "src" / "itpeasy" / "bridge" / "tree.py"

MAX_MODULE_LINES = 800

# Facade module -> implementation module for every moved top-level name.
REEXPORT_SOURCES = {
    tree_ocr: (
        "SCREEN_ITEM_RE",
        "TREE_ITEM_CONTROL_TYPES",
        "_OCR_TRANS",
        "_OCR_DIGIT_TRANS",
        "_TREE_STOP_KEYWORDS",
        "_normalize_ocr_text",
        "_normalize_id_prefix",
        "_words_union_rect",
        "parse_project_tree_ocr_lines",
        "find_paste_in_menu_ocr_lines",
    ),
    tree_input: (
        "MOUSEEVENTF_RIGHTDOWN",
        "MOUSEEVENTF_RIGHTUP",
        "VK_RETURN",
        "VK_ESCAPE",
        "VK_RIGHT",
        "VK_UP",
        "VK_DOWN",
        "MOUSEEVENTF_WHEEL",
        "_send_left_click",
        "_send_right_click",
        "_send_double_click",
        "_tap_key",
        "_send_wheel",
        "_rect_to_list",
        "_is_valid_rect",
    ),
    tree_inspect: (
        "_find_screen_tree_items",
        "_find_context_menu_paste",
        "_find_context_menu_paste_ocr",
        "_parse_screen_entry",
        "normalize_tree_screens",
        "_match_screen_in_pool",
        "_summarize_tree",
        "_find_highlight_row",
        "_ocr_highlight_row_text",
        "_row_order_from_inspect",
        "_text_matches",
    ),
    tree_operations: (
        "list_project_screens",
        "open_project_screen",
        "reset_project_tree_view",
        "activate_focused_tree_row",
        "activate_tree_row_by_name",
        "probe_tree_context_menu",
        "paste_whole_screen_via_tree",
    ),
}

MODULE_FILES = {
    "itpeasy.runtime.tree": TREE_PY,
    "itpeasy.runtime.tree_parts.ocr": PARTS_DIR / "ocr.py",
    "itpeasy.runtime.tree_parts.input": PARTS_DIR / "input.py",
    "itpeasy.runtime.tree_parts.inspect": PARTS_DIR / "inspect.py",
    "itpeasy.runtime.tree_parts.operations": PARTS_DIR / "operations.py",
}


def _shim_exported_names() -> list[str]:
    tree = ast.parse(SHIM_PATH.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "itpeasy.runtime.tree":
            names.extend(alias.name for alias in node.names)
    return names


def _module_level_imports(path: Path, module_name: str) -> set[str]:
    """Resolve module-level imports (function-local imports deliberately ignored)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = module_name.rsplit(".", 1)[0]
    targets: set[str] = set()

    def resolve(node: ast.ImportFrom) -> str:
        base = package
        for _ in range(max(0, node.level - 1)):
            base = base.rsplit(".", 1)[0]
        return f"{base}.{node.module}" if node.module else base

    for node in tree.body:
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                targets.add(resolve(node))
            elif node.module:
                targets.add(node.module)
    return targets


class TestTreeFacadeSurface(unittest.TestCase):
    def test_shim_names_are_identical_to_facade(self) -> None:
        from itpeasy.bridge import tree as shim_tree

        shim_names = _shim_exported_names()
        self.assertGreaterEqual(len(shim_names), 40)
        for name in shim_names:
            self.assertTrue(hasattr(runtime_tree, name), f"facade is missing {name}")
            self.assertIs(
                getattr(shim_tree, name),
                getattr(runtime_tree, name),
                f"shim and facade disagree on {name}",
            )

    def test_facade_reexports_every_part_name(self) -> None:
        for module, names in REEXPORT_SOURCES.items():
            for name in names:
                self.assertIs(
                    getattr(runtime_tree, name),
                    getattr(module, name),
                    f"{name} is not the {module.__name__} object",
                )

    def test_ocr_runner_and_inspector_stay_defined_in_facade(self) -> None:
        for name in (
            "_ocr_pil_image",
            "_ocr_pil_image_scaled",
            "inspect_project_tree",
        ):
            self.assertEqual(
                getattr(runtime_tree, name).__module__,
                "itpeasy.runtime.tree",
                f"{name} must stay defined in the facade module",
            )


class TestTreeMonkeypatchCompatibility(unittest.TestCase):
    def test_facade_ocr_patch_drives_inspect_project_tree(self) -> None:
        w, h = 1000, 600
        dummy_bgra = bytes([240, 240, 240, 255] * (w * h))
        calls: list[tuple[int, int]] = []

        def _fake_ocr(pil_img, *, lang="zh-Hans-CN"):
            calls.append(pil_img.size)
            if pil_img.size[0] <= 300:
                return [
                    {"text": "画面(2/512)", "words": [{"text": "画面", "rect": [40, 20, 40, 16]}, {"text": "(2/512)", "rect": [82, 20, 60, 16]}]},
                    {"text": "添加画面", "words": [{"text": "添加画面", "rect": [60, 50, 70, 16]}]},
                    {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [60, 80, 50, 16]}, {"text": ":画面_1", "rect": [112, 80, 60, 16]}]},
                ]
            # 2x coordinates: inspect_project_tree must scale them back by 0.5.
            return [
                {"text": "画面(2/512)", "words": [{"text": "画面", "rect": [80, 40, 80, 32]}, {"text": "(2/512)", "rect": [164, 40, 120, 32]}]},
                {"text": "添加画面", "words": [{"text": "添加画面", "rect": [120, 100, 140, 32]}]},
                {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [120, 160, 100, 32]}, {"text": ":画面_1", "rect": [224, 160, 120, 32]}]},
                {"text": "00010:生产操作", "words": [{"text": "00010", "rect": [120, 210, 100, 32]}, {"text": ":生产操作", "rect": [224, 210, 140, 32]}]},
            ]

        with (
            patch.object(runtime_tree.sys, "platform", "win32"),
            patch.object(
                runtime_tree,
                "capture_window_bgra",
                return_value=(dummy_bgra, (0, 0, w, h)),
            ),
            patch.object(runtime_tree, "_ocr_pil_image", side_effect=_fake_ocr),
        ):
            res = runtime_tree.inspect_project_tree(0x1234)

        # Both the 1x call and the 2x recovery (inside the facade's
        # ``_ocr_pil_image_scaled``) must go through the patched facade hook.
        self.assertEqual(len(calls), 2, calls)
        self.assertEqual(res.get("ocr_scale_used"), 2.0)
        self.assertEqual([s["screen_id"] for s in res["screen_items"]], ["00001", "00010"])
        self.assertEqual(res["screen_items"][1]["rect"], [60, 135, 182, 151])


class TestTreeLayering(unittest.TestCase):
    def test_tree_modules_stay_under_line_limit(self) -> None:
        paths = [TREE_PY, *sorted(PARTS_DIR.glob("*.py"))]
        self.assertGreaterEqual(len(paths), 6)
        for path in paths:
            count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(
                count,
                MAX_MODULE_LINES,
                f"{path.name} has {count} lines (limit {MAX_MODULE_LINES})",
            )

    def test_tree_modules_have_no_module_level_import_cycle(self) -> None:
        edges: dict[str, set[str]] = {}
        for module, path in MODULE_FILES.items():
            imported = _module_level_imports(path, module)
            edges[module] = {target for target in imported if target in MODULE_FILES}

        # Submodules must never import the facade at module scope; the facade
        # is their only consumer.  Runtime lookups (function-local imports)
        # are the sanctioned direction for monkeypatch compatibility.
        for module in MODULE_FILES:
            if module == "itpeasy.runtime.tree":
                continue
            self.assertNotIn(
                "itpeasy.runtime.tree",
                edges[module],
                f"{module} imports the facade at module scope",
            )

        visited: set[str] = set()
        active: set[str] = set()

        def visit(module: str) -> None:
            self.assertNotIn(module, active, f"import cycle via {module}")
            if module in visited:
                return
            active.add(module)
            for target in edges[module]:
                visit(target)
            active.remove(module)
            visited.add(module)

        for module in MODULE_FILES:
            visit(module)

        # The facade must pull the implementations, otherwise re-exports drift.
        self.assertEqual(
            edges["itpeasy.runtime.tree"],
            {
                "itpeasy.runtime.tree_parts.ocr",
                "itpeasy.runtime.tree_parts.input",
                "itpeasy.runtime.tree_parts.inspect",
                "itpeasy.runtime.tree_parts.operations",
            },
        )

    def test_implementation_modules_import_before_facade(self) -> None:
        # A fresh interpreter importing the deepest module first proves the
        # split did not introduce an import-order dependency.
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        script = (
            "import itpeasy.runtime.tree_parts.operations\n"
            "import itpeasy.runtime.tree_parts.ocr\n"
            "import itpeasy.runtime.tree_parts.input\n"
            "import itpeasy.runtime.tree_parts.inspect\n"
            "import itpeasy.runtime.tree\n"
            "print('ok')\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            timeout=180,
        )
        output = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("ok", output)


if __name__ == "__main__":
    unittest.main()