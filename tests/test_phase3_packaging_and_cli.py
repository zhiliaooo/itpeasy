"""Phase 3 (P32-3) tests: slim Option-A CLI, packaged asset parity, and release metadata."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy import __version__  # noqa: E402
from itpeasy.bridge.service import get_uiaccess_assets_dir  # noqa: E402
from itpeasy.cli import build_parser, main as cli_main  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSlimCliSurface(unittest.TestCase):
    def test_cli_only_exposes_mcp_bridge_and_doctor(self) -> None:
        parser = build_parser()
        subparsers_action = next(
            action for action in parser._actions if hasattr(action, "choices") and isinstance(action.choices, dict)
        )
        self.assertEqual(set(subparsers_action.choices.keys()), {"mcp", "bridge", "doctor"})

    def test_cli_doctor_json_runs_cleanly(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["doctor", "--no-bridge", "--json"])
        self.assertIn(rc, (0, 1))
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["itpeasy_version"], __version__)
        self.assertIn("file_backend", payload)
        self.assertIn("desktop_bridge", payload)

    def test_cli_bridge_parses_default_run_and_lifecycle_actions(self) -> None:
        parser = build_parser()
        default_args = parser.parse_args(["bridge"])
        self.assertEqual(default_args.action, "run")
        self.assertFalse(default_args.enable_debug_input)

        debug_args = parser.parse_args(["bridge", "run", "--enable-debug-input", "--no-hud"])
        self.assertEqual(debug_args.action, "run")
        self.assertTrue(debug_args.enable_debug_input)
        self.assertTrue(debug_args.no_hud)

        for action in ("install", "uninstall", "status", "start", "stop"):
            parsed = parser.parse_args(["bridge", action])
            self.assertEqual(parsed.action, action)


class TestPackagedAssetsAndMetadata(unittest.TestCase):
    def test_packaged_skill_assets_match_root_skills_directory(self) -> None:
        root_skill = REPO_ROOT / "skills" / "itp-hmi-designer"
        pkg_skill = REPO_ROOT / "src" / "itpeasy" / "assets" / "skills" / "itp-hmi-designer"
        for rel in (
            "SKILL.md",
            "references/hmi_design_system.md",
            "references/qss_cookbook.md",
        ):
            self.assertTrue((root_skill / rel).is_file(), f"missing root {rel}")
            self.assertTrue((pkg_skill / rel).is_file(), f"missing packaged {rel}")
            self.assertEqual(
                (root_skill / rel).read_bytes(),
                (pkg_skill / rel).read_bytes(),
                f"packaged skill asset drifted from root: {rel}",
            )

    def test_packaged_uiaccess_assets_present_and_synced(self) -> None:
        tools_dir = REPO_ROOT / "tools" / "uiaccess"
        pkg_dir = get_uiaccess_assets_dir()
        for name in (
            "ItpEasyBridgeHost.cs",
            "uiaccess.manifest",
            "install_uiaccess_bridge.ps1",
            "uninstall_uiaccess_bridge.ps1",
        ):
            self.assertTrue((pkg_dir / name).is_file(), f"missing packaged {name}")
            if (tools_dir / name).is_file():
                self.assertEqual(
                    (tools_dir / name).read_bytes(),
                    (pkg_dir / name).read_bytes(),
                    f"packaged uiaccess asset drifted from tools/: {name}",
                )

    def test_release_files_and_pyproject_configuration(self) -> None:
        self.assertTrue((REPO_ROOT / "LICENSE").is_file())
        self.assertTrue((REPO_ROOT / "CHANGELOG.md").is_file())
        self.assertTrue((REPO_ROOT / "MANIFEST.in").is_file())

        pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["project"]["version"], __version__)
        extras = pyproject["project"]["optional-dependencies"]
        self.assertNotIn("mcp", extras)
        self.assertIn("ocr", extras)
        self.assertIn("dev", extras)
        pkg_data = pyproject["tool"]["setuptools"]["package-data"]["itpeasy"]
        self.assertIn("profiles/**/*.json", pkg_data)
        self.assertIn("assets/skills/**/*", pkg_data)
        self.assertIn("assets/uiaccess/*", pkg_data)

        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("D:/workspace", readme)
        self.assertNotIn("D:\\workspace", readme)


if __name__ == "__main__":
    unittest.main()
