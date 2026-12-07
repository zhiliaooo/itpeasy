"""Tests for multi-source version detection, strict profile routing, and compatibility probe."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.clipboard.win32 import load_dump_dir  # noqa: E402
from itpeasy.version import detector as detector_mod  # noqa: E402
from itpeasy.version.detector import ProcessInfo, detect_environment  # noqa: E402
from itpeasy.version.probe import ProbeLevel, probe_payloads  # noqa: E402
from itpeasy.version.registry import ProfileRegistry, ResolutionStatus  # noqa: E402

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "V1R7C03SPC2" / "number_io_field"


class TestVersionManagement(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ProfileRegistry()
        self.formats = load_dump_dir(FIXTURE_DIR)

    def test_profile_resolution_strict_rules(self) -> None:
        exact = self.registry.resolve("V1R7C03SPC2")
        self.assertEqual(exact.status, ResolutionStatus.EXACT)
        self.assertTrue(exact.is_usable)
        self.assertIsNone(exact.warning)

        family = self.registry.resolve("V1R7C03SPC9")
        self.assertEqual(family.status, ResolutionStatus.FAMILY_FALLBACK)
        self.assertTrue(family.is_usable)
        self.assertIsNotNone(family.warning)

        unknown = self.registry.resolve("V2R0C01SPC1")
        self.assertEqual(unknown.status, ResolutionStatus.UNSUPPORTED)
        self.assertFalse(unknown.is_usable)
        self.assertIsNotNone(unknown.error)

        forced = self.registry.resolve("V2R0C01SPC1", force_profile="V1R7C03SPC2")
        self.assertEqual(forced.status, ResolutionStatus.FORCED)
        self.assertTrue(forced.is_usable)
        self.assertIsNotNone(forced.warning)

    def test_detector_precedence(self) -> None:
        env_clip = detect_environment(
            clipboard_payloads=self.formats,
            read_live_clipboard=False,
        )
        self.assertEqual(env_clip.detected_version, "V1R7C03SPC2")
        self.assertEqual(env_clip.version_source, "clipboard_xml")
        self.assertEqual(env_clip.clipboard_project, "华创分切机屏幕V0R2")

        env_explicit = detect_environment(
            explicit_version="V1R8C01SPC1",
            clipboard_payloads=self.formats,
            read_live_clipboard=False,
        )
        self.assertEqual(env_explicit.detected_version, "V1R8C01SPC1")
        self.assertEqual(env_explicit.version_source, "explicit")

    def test_probe_exact_level_a_and_level_c(self) -> None:
        rep_exact = probe_payloads(self.formats)
        self.assertEqual(rep_exact.level, ProbeLevel.MATCH_EXACT)
        self.assertTrue(rep_exact.roundtrip_ok)
        self.assertEqual(rep_exact.widget_class_name, "NumberIOField")

        # Simulate a minor version upgrade where only XML Version changes (same byte length!)
        mutated_formats = dict(self.formats)
        mutated_formats["InoTouchPad/Screen/copy"] = self.formats[
            "InoTouchPad/Screen/copy"
        ].replace(b"V1R7C03SPC2", b"V1R7C03SPC9")
        rep_a = probe_payloads(mutated_formats)
        self.assertEqual(rep_a.level, ProbeLevel.LEVEL_A_VERSION_ONLY)
        self.assertEqual(rep_a.detected_version, "V1R7C03SPC9")
        self.assertTrue(rep_a.roundtrip_ok)

        # Simulate a breaking header/framing change
        broken_formats = dict(self.formats)
        broken_formats["InoTouchPad/Screen/copy"] = b"\x00\x01\x02\x03" + self.formats[
            "InoTouchPad/Screen/copy"
        ][4:]
        rep_c = probe_payloads(broken_formats)
        self.assertEqual(rep_c.level, ProbeLevel.LEVEL_C_FRAMING_BREAKING)
        self.assertFalse(rep_c.magic_prefix_matched)

    def test_detector_uiaccess_grants_uipi_ready(self) -> None:
        fake_procs = [
            ProcessInfo(pid=1234, name="InoTouchPad.exe", can_query=True, integrity_rid=0x3000),
        ]
        with (
            patch.object(detector_mod, "detect_registry_versions", return_value=[]),
            patch.object(detector_mod, "detect_running_itp_processes", return_value=fake_procs),
            patch.object(detector_mod, "is_current_process_admin", return_value=False),
            patch.object(detector_mod, "is_current_process_uiaccess", return_value=True),
        ):
            env = detect_environment(clipboard_payloads=self.formats, read_live_clipboard=False)
        self.assertTrue(env.is_current_process_uiaccess)
        self.assertTrue(env.uipi_ok)
        self.assertIsNone(env.uipi_warning)


if __name__ == "__main__":
    unittest.main()
