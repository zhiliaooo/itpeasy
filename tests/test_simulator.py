"""Tests for the offline launch pipeline and hidden-desktop simulator verifier."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock
import zlib

from itpeasy.runtime import launcher as launcher_module
from itpeasy.runtime.launcher import (
    find_simulator_executable,
    inspect_compile_artifacts,
    launch_itp_non_elevated,
)
from itpeasy.runtime.simulator import (
    SimulatorStep,
    WA_ACTIVE,
    WM_ACTIVATE,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEMOVE,
    compute_frame_diff_ratio,
    compute_viewport_offset,
    encode_rgb_png,
    post_click,
    run_simulator_verification,
    save_rgb_png,
)

from tests._runtime_artifacts import build_qres


def _write_nonempty(path: Path, payload: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _prepare_compiled_project(root: Path) -> Path:
    """Create a project directory with a complete vendor compile output."""
    _write_nonempty(root / "obj" / "screen.sr", b"sr")
    _write_nonempty(root / "obj" / "runtime.db", b"obj-db")
    _write_nonempty(root / "runtime.ini", b"ini")
    _write_nonempty(root / "runtime.db", b"runtime-db")
    _write_nonempty(root / "runtime.bin", build_qres(("screen.sr",)))
    _write_nonempty(root / "demo.hmiproj", b"SQLite format 3\x00")
    return root


def _decode_png_rgb(data: bytes) -> tuple[int, int, bytes]:
    """Parse our own PNG output, verifying signature, CRC32 and filter bytes."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("bad PNG signature")
    pos = 8
    chunk_types: list[bytes] = []
    width = height = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])[0]
        if crc != zlib.crc32(chunk_type + payload) & 0xFFFFFFFF:
            raise AssertionError(f"bad CRC32 for {chunk_type!r}")
        chunk_types.append(chunk_type)
        if chunk_type == b"IHDR":
            width, height, depth, color, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            if (depth, color, comp, filt, interlace) != (8, 2, 0, 0, 0):
                raise AssertionError("unexpected IHDR fields")
        elif chunk_type == b"IDAT":
            idat.extend(payload)
        pos += 12 + length
    if not chunk_types or chunk_types[0] != b"IHDR" or chunk_types[-1] != b"IEND":
        raise AssertionError(f"unexpected chunk order: {chunk_types}")
    if width <= 0 or height <= 0:
        raise AssertionError("missing IHDR dimensions")
    raw = zlib.decompress(bytes(idat))
    stride = width * 3 + 1
    if len(raw) != stride * height:
        raise AssertionError("decompressed scanline size mismatch")
    pixels = bytearray()
    for y in range(height):
        row = raw[y * stride : (y + 1) * stride]
        if row[0] != 0:
            raise AssertionError(f"unexpected PNG filter type {row[0]}")
        pixels.extend(row[1:])
    return width, height, bytes(pixels)


class _FakeProcess:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return 0 if (self.terminated or self.killed) else None

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        return 0


class _FakeDesktop:
    name = "itpeasy_test"
    qualified_name = "WinSta0\\itpeasy_test"

    def __init__(self) -> None:
        self.hdesk = 0x1234
        self.entered = False
        self.exited = False

    def __enter__(self) -> "_FakeDesktop":
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.exited = True
        return False


def _frame(width: int, height: int, channel: int) -> tuple[int, int, bytes]:
    return width, height, bytes([channel]) * (width * height * 3)


class TestInspectCompileArtifacts(unittest.TestCase):
    def test_empty_project_reports_no_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            status = inspect_compile_artifacts(Path(tmp))
            self.assertFalse(status.complete)
            self.assertEqual(status.stage, "no-output")
            self.assertEqual(status.sr_count, 0)
            self.assertFalse(status.obj_dir)
            self.assertEqual(
                status.missing,
                (
                    "obj/*.sr",
                    "obj/runtime.db",
                    "runtime.ini",
                    "runtime.db",
                    "runtime.bin",
                ),
            )
            self.assertEqual(status.to_dict()["stage"], "no-output")
            json.dumps(status.to_dict(), ensure_ascii=False)

    def test_zero_byte_files_are_treated_as_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("obj/screen.sr", "obj/runtime.db", "runtime.ini", "runtime.db", "runtime.bin"):
                _write_nonempty(root / name, b"")
            status = inspect_compile_artifacts(root)
            self.assertEqual(status.stage, "no-output")
            self.assertEqual(status.sr_count, 0)
            self.assertFalse(status.obj_runtime_db)
            self.assertFalse(status.runtime_bundle)
            self.assertFalse(status.complete)
            self.assertEqual(len(status.missing), 5)

    def test_partial_output_when_only_one_artifact_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_nonempty(root / "obj" / "screen.sr", b"sr")
            status = inspect_compile_artifacts(root)
            self.assertEqual(status.stage, "partial-output")
            self.assertTrue(status.obj_dir)
            self.assertEqual(status.sr_count, 1)
            self.assertFalse(status.compile_objects)
            self.assertIn("obj/runtime.db", status.missing)

    def test_compiled_objects_only_without_runtime_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_nonempty(root / "obj" / "screen.sr", b"sr")
            _write_nonempty(root / "obj" / "runtime.db", b"obj-db")
            _write_nonempty(root / "runtime.ini", b"ini")
            _write_nonempty(root / "runtime.db", b"runtime-db")
            _write_nonempty(root / "runtime.bin", b"")
            status = inspect_compile_artifacts(root)
            self.assertEqual(status.stage, "compiled-objects-only")
            self.assertTrue(status.compile_objects)
            self.assertFalse(status.runtime_bundle)
            self.assertFalse(status.complete)
            self.assertEqual(status.missing, ("runtime.bin",))

    def test_complete_runtime_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp))
            status = inspect_compile_artifacts(root)
            self.assertEqual(status.stage, "runtime-bundle")
            self.assertTrue(status.compile_objects)
            self.assertTrue(status.runtime_bundle)
            self.assertTrue(status.complete)
            self.assertEqual(status.missing, ())


class TestFindSimulatorExecutable(unittest.TestCase):
    def test_explicit_vendor_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            simulator = Path(tmp) / "HMISimulator.exe"
            simulator.write_bytes(b"MZ")
            with mock.patch(
                "itpeasy.backend.file.codec.discover_vendor_dirs", return_value=[]
            ):
                self.assertEqual(find_simulator_executable(Path(tmp)), simulator)

    def test_vendor_dir_may_be_the_executable_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            simulator = Path(tmp) / "HMISimulator.exe"
            simulator.write_bytes(b"MZ")
            with mock.patch(
                "itpeasy.backend.file.codec.discover_vendor_dirs", return_value=[]
            ):
                self.assertEqual(find_simulator_executable(simulator), simulator)

    def test_sibling_of_discovered_editor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            editor = Path(tmp) / "InoTouchPad.exe"
            editor.write_bytes(b"MZ")
            simulator = Path(tmp) / "HMISimulator.exe"
            simulator.write_bytes(b"MZ")
            with (
                mock.patch.object(
                    launcher_module, "find_itp_executable", return_value=editor
                ),
                mock.patch(
                    "itpeasy.backend.file.codec.discover_vendor_dirs", return_value=[]
                ),
            ):
                self.assertEqual(find_simulator_executable(), simulator)

    def test_returns_none_when_everywhere_missing(self) -> None:
        with (
            mock.patch.object(launcher_module, "find_itp_executable", return_value=None),
            mock.patch(
                "itpeasy.backend.file.codec.discover_vendor_dirs", return_value=[]
            ),
        ):
            self.assertIsNone(find_simulator_executable())


@unittest.skipUnless(sys.platform == "win32", "Windows-only launcher")
class TestLaunchItpNonElevated(unittest.TestCase):
    def test_popen_receives_compat_layer_cwd_and_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "InoTouchPad.exe"
            exe.write_bytes(b"MZ")
            project = Path(tmp) / "demo.hmiproj"
            project.write_bytes(b"SQLite format 3\x00")
            fake_process = mock.Mock(pid=4321)
            with mock.patch.object(
                launcher_module.subprocess, "Popen", return_value=fake_process
            ) as popen:
                result = launch_itp_non_elevated(
                    exe,
                    project_path=project,
                    desktop_name="WinSta0\\itpeasy_test",
                )

            self.assertTrue(result["ok"])
            self.assertEqual(result["pid"], 4321)
            self.assertEqual(result["executable"], str(exe))
            self.assertEqual(result["project_path"], str(project.resolve()))
            self.assertTrue(result["non_elevated"])
            self.assertEqual(result["desktop_name"], "WinSta0\\itpeasy_test")

            args, kwargs = popen.call_args
            self.assertEqual(args[0], [str(exe), str(project.resolve())])
            self.assertEqual(kwargs["env"]["__COMPAT_LAYER"], "RunAsInvoker")
            self.assertEqual(kwargs["cwd"], str(exe.parent))
            self.assertEqual(kwargs["startupinfo"].lpDesktop, "WinSta0\\itpeasy_test")

    def test_missing_executable_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = launch_itp_non_elevated(Path(tmp) / "missing.exe")
            self.assertFalse(result["ok"])
            self.assertIn("not found", result["error"])

    def test_missing_project_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "InoTouchPad.exe"
            exe.write_bytes(b"MZ")
            result = launch_itp_non_elevated(
                exe, project_path=Path(tmp) / "missing.hmiproj"
            )
            self.assertFalse(result["ok"])
            self.assertIn("Project file not found", result["error"])


class TestPngEncoding(unittest.TestCase):
    def test_encode_rgb_png_roundtrip_with_crc(self) -> None:
        width, height = 5, 3
        pixels = bytes((index * 7) % 256 for index in range(width * height * 3))
        png = encode_rgb_png(width, height, pixels)
        decoded_width, decoded_height, decoded = _decode_png_rgb(png)
        self.assertEqual((decoded_width, decoded_height), (width, height))
        self.assertEqual(decoded, pixels)

    def test_save_rgb_png_creates_parent_and_file(self) -> None:
        width, height = 2, 2
        pixels = bytes([1, 2, 3] * (width * height))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "shot.png"
            returned = save_rgb_png(target, width, height, pixels)
            self.assertEqual(returned, target)
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_bytes(), encode_rgb_png(width, height, pixels))
            self.assertEqual(_decode_png_rgb(target.read_bytes())[2], pixels)

    def test_invalid_dimensions_and_short_buffers_raise(self) -> None:
        with self.assertRaises(ValueError):
            encode_rgb_png(0, 4, b"")
        with self.assertRaises(ValueError):
            encode_rgb_png(4, 0, b"")
        with self.assertRaises(ValueError):
            encode_rgb_png(4, 4, b"\x00" * 10)


class TestFrameDiffRatio(unittest.TestCase):
    def test_identical_frames_return_zero(self) -> None:
        frame = bytes([10, 20, 30] * 4)
        self.assertEqual(compute_frame_diff_ratio(frame, frame), 0.0)

    def test_fully_changed_frames_return_one(self) -> None:
        before = bytes(4 * 3)
        after = bytes([200, 200, 200] * 4)
        self.assertEqual(compute_frame_diff_ratio(before, after), 1.0)

    def test_partial_change_returns_exact_fraction(self) -> None:
        before = bytes(2 * 2 * 3)
        after = bytearray(before)
        after[0:3] = bytes([100, 100, 100])
        self.assertEqual(compute_frame_diff_ratio(bytes(before), bytes(after)), 0.25)

    def test_threshold_is_strictly_greater_than(self) -> None:
        before = bytes(4 * 3)
        at_threshold = bytes([12, 0, 0] * 4)
        above_threshold = bytes([13, 0, 0] * 4)
        self.assertEqual(
            compute_frame_diff_ratio(before, at_threshold, channel_threshold=12), 0.0
        )
        self.assertEqual(
            compute_frame_diff_ratio(before, above_threshold, channel_threshold=12), 1.0
        )

    def test_size_mismatch_raises_clear_error(self) -> None:
        with self.assertRaises(ValueError):
            compute_frame_diff_ratio(bytes(3), bytes(6))
        with self.assertRaises(ValueError):
            compute_frame_diff_ratio(b"", b"")


class TestViewportOffset(unittest.TestCase):
    def test_explicit_offset_wins(self) -> None:
        self.assertEqual(
            compute_viewport_offset((1044, 788), (800, 480), explicit_offset=(7, 9)),
            (7, 9),
        )

    def test_centered_offset_from_screen_size(self) -> None:
        self.assertEqual(
            compute_viewport_offset((1044, 788), screen_size=(800, 480)), (122, 154)
        )

    def test_default_offset_without_screen_size(self) -> None:
        self.assertEqual(compute_viewport_offset((1044, 788)), (115, 206))

    def test_screen_larger_than_window_clamps_to_zero(self) -> None:
        self.assertEqual(
            compute_viewport_offset((400, 300), screen_size=(800, 480)), (0, 0)
        )


class TestRunSimulatorVerification(unittest.TestCase):
    def test_incomplete_artifacts_block_without_launching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launch_calls: list[object] = []

            def _launcher(*args: object) -> object:
                launch_calls.append(args)
                raise AssertionError("must not launch without compile artifacts")

            result = run_simulator_verification(
                Path(tmp), process_launcher=_launcher, desktop_factory=_FakeDesktop
            )
            self.assertEqual(result.status, "blocked")
            self.assertEqual(launch_calls, [])
            self.assertEqual(result.steps, ())
            self.assertIsNone(result.initial_screenshot)
            self.assertIn("obj/*.sr", result.error or "")
            self.assertEqual(result.artifacts["stage"], "no-output")

    def _run_mocked(
        self,
        root: Path,
        *,
        steps: tuple[SimulatorStep, ...],
        frames: list[tuple[int, int, bytes]],
        exe_dir: Path,
        click_sender=None,
        out_name: str = "shots",
        capturer=None,
        launcher=None,
    ):
        desktop = _FakeDesktop()
        process = _FakeProcess()
        exe = exe_dir / "HMISimulator.exe"
        exe.write_bytes(b"MZ")
        iterator = iter(frames)
        calls: list[tuple[int, int, int]] = []

        def _default_click(hwnd: int, x: int, y: int) -> bool:
            calls.append((hwnd, x, y))
            return True

        result = run_simulator_verification(
            root,
            steps=steps,
            output_dir=root.parent / out_name,
            simulator_exe=exe,
            desktop_factory=lambda: desktop,
            process_launcher=launcher or (lambda *_args: process),
            window_finder=lambda _desktop, _pid: 0xBEEF,
            window_capturer=capturer or (lambda _hwnd: next(iterator)),
            click_sender=click_sender or _default_click,
            settle_seconds=0.0,
            explicit_offset=(0, 0),
            window_timeout_s=1.0,
            sleep_fn=lambda _seconds: None,
        )
        return result, desktop, process, calls

    def test_full_mocked_flow_passes_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            exe_dir = Path(tmp) / "vendor"
            exe_dir.mkdir()
            steps = (
                SimulatorStep(name="tap", action="click", x=3, y=4, wait_s=0.0),
                SimulatorStep(name="snap", action="capture"),
            )
            result, desktop, process, calls = self._run_mocked(
                root,
                steps=steps,
                frames=[_frame(8, 4, 0), _frame(8, 4, 200), _frame(8, 4, 200)],
                exe_dir=exe_dir,
            )

            self.assertEqual(result.status, "passed")
            self.assertIsNone(result.error)
            self.assertEqual(result.reacted_count, 1)
            self.assertEqual(len(result.steps), 2)
            self.assertEqual(calls, [(0xBEEF, 3, 4)])
            self.assertTrue(result.steps[0].reacted)
            self.assertEqual(result.steps[0].diff_ratio, 1.0)
            self.assertFalse(result.steps[1].reacted)
            self.assertEqual(result.steps[1].diff_ratio, 0.0)
            self.assertTrue(desktop.entered)
            self.assertTrue(desktop.exited)
            self.assertTrue(process.terminated)
            self.assertFalse(process.killed)

            self.assertIsNotNone(result.initial_screenshot)
            initial = Path(result.initial_screenshot or "")
            self.assertTrue(initial.is_file())
            width, height, pixels = _decode_png_rgb(initial.read_bytes())
            self.assertEqual((width, height), (8, 4))
            self.assertEqual(pixels, bytes(8 * 4 * 3))

            for row in result.steps:
                shot = Path(row.screenshot_path or "")
                self.assertTrue(shot.is_file(), row.screenshot_path)
                _decode_png_rgb(shot.read_bytes())

            payload = json.dumps(result.to_dict(), ensure_ascii=False)
            self.assertIn('"status": "passed"', payload)

    def test_click_without_pixel_change_is_no_reaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            exe_dir = Path(tmp) / "vendor"
            exe_dir.mkdir()
            result, desktop, process, _calls = self._run_mocked(
                root,
                steps=(SimulatorStep(name="tap", action="click", x=1, y=1, wait_s=0.0),),
                frames=[_frame(6, 4, 0), _frame(6, 4, 0)],
                exe_dir=exe_dir,
            )
            self.assertEqual(result.status, "no_reaction")
            self.assertEqual(result.reacted_count, 0)
            self.assertIn("no visible pixel change", result.error or "")
            self.assertFalse(result.steps[0].reacted)
            self.assertTrue(desktop.exited)
            self.assertTrue(process.terminated)

    def test_exception_still_reaps_process_and_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            exe_dir = Path(tmp) / "vendor"
            exe_dir.mkdir()
            calls = {"count": 0}

            def _exploding_capturer(_hwnd: int) -> tuple[int, int, bytes]:
                calls["count"] += 1
                if calls["count"] == 1:
                    return _frame(4, 2, 10)
                raise RuntimeError("capture exploded")

            result, desktop, process, _ = self._run_mocked(
                root,
                steps=(SimulatorStep(name="tap", action="click", x=1, y=1, wait_s=0.0),),
                frames=[],
                exe_dir=exe_dir,
                capturer=_exploding_capturer,
            )
            self.assertEqual(result.status, "failed")
            self.assertIn("capture exploded", result.error or "")
            self.assertTrue(desktop.exited)
            self.assertTrue(process.terminated or process.killed)

    def test_undeliverable_click_fails_honestly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            exe_dir = Path(tmp) / "vendor"
            exe_dir.mkdir()
            result, desktop, process, _ = self._run_mocked(
                root,
                steps=(SimulatorStep(name="tap", action="click", x=1, y=1, wait_s=0.0),),
                frames=[_frame(4, 2, 0), _frame(4, 2, 0)],
                exe_dir=exe_dir,
                click_sender=lambda _hwnd, _x, _y: False,
            )
            self.assertEqual(result.status, "failed")
            self.assertIn("could not be delivered", result.error or "")
            self.assertTrue(desktop.exited)
            self.assertTrue(process.terminated)


class _FakeClock:
    """Deterministic monotonic clock advanced by ``sleep``."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.01, float(seconds))


class TestVerifyResourcePreflight(unittest.TestCase):
    """``auto_compile`` must reject bare patch output without launching ITP."""

    def test_auto_compile_rejects_bare_output_without_starting_itp(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bare"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"SQLite format 3\x00")

            with mock.patch(
                "itpeasy.app.file_ops.compile_project_hidden"
            ) as compiler:
                result = verify_hmiproj_simulator(
                    root,
                    run_simulator=False,
                    auto_compile=True,
                    force_compile=True,
                )

            compiler.assert_not_called()
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["error_code"], "PROJECT_RESOURCES_MISSING")
            self.assertIn("copy_project_dir=true", result["error"])
            self.assertEqual(
                set(result["missing_resources"]), {"fonts", "images", "plugins", "logo.*"}
            )

    def test_partial_resource_layout_with_project_payload_reaches_compile(self) -> None:
        """Official examples may omit fonts/plugins; a real payload must compile."""

        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.runtime.simulator import CompileVerifyResult

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "example"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"SQLite format 3\x00")
            (root / "projectInfo.xml").write_text("<context/>", encoding="utf-8")
            (root / "default_logo.png").write_bytes(b"png")
            (root / "images").mkdir()
            (root / "images" / "icon.png").write_bytes(b"png")

            calls: list[Path] = []

            def _fake_compile(project_dir, **_kwargs):
                calls.append(Path(project_dir))
                _prepare_compiled_project(Path(project_dir))
                return CompileVerifyResult(
                    status="compiled",
                    project_path=str(Path(project_dir) / "demo.hmiproj"),
                    project_dir=str(project_dir),
                    artifacts={},
                )

            with mock.patch(
                "itpeasy.app.file_ops.compile_project_hidden",
                side_effect=_fake_compile,
            ):
                result = verify_hmiproj_simulator(
                    root,
                    run_simulator=False,
                    auto_compile=True,
                    force_compile=True,
                )

            self.assertEqual(len(calls), 1)
            self.assertTrue(result["ok"], msg=result)
            self.assertNotIn("error_code", result)

    def test_resource_complete_dir_reaches_hidden_compile(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.runtime.simulator import CompileVerifyResult

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "full"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"SQLite format 3\x00")
            for name in ("fonts", "images", "plugins"):
                (root / name).mkdir()
            (root / "logo.png").write_bytes(b"png")

            calls: list[Path] = []

            def _fake_compile(project_dir, **_kwargs):
                calls.append(Path(project_dir))
                _prepare_compiled_project(Path(project_dir))
                return CompileVerifyResult(
                    status="compiled",
                    project_path=str(Path(project_dir) / "demo.hmiproj"),
                    project_dir=str(project_dir),
                    artifacts={},
                )

            with mock.patch(
                "itpeasy.app.file_ops.compile_project_hidden",
                side_effect=_fake_compile,
            ):
                result = verify_hmiproj_simulator(
                    root,
                    run_simulator=False,
                    auto_compile=True,
                    force_compile=True,
                )

            self.assertEqual(len(calls), 1)
            self.assertTrue(result["ok"], msg=result)
            self.assertEqual(result["status"], "ready")


class TestCompileProjectHidden(unittest.TestCase):
    def test_blocked_when_no_hmiproj_or_inside_vendor_dir(self) -> None:
        from itpeasy.runtime.simulator import compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            res = compile_project_hidden(empty_dir)
            self.assertEqual(res.status, "blocked")
            self.assertIn("expected exactly one .hmiproj", res.error or "")

            vendor_dir = Path(tmp) / "vendor"
            vendor_dir.mkdir()
            fake_exe = vendor_dir / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")
            nested = vendor_dir / "examples" / "demo"
            nested.mkdir(parents=True)
            (nested / "demo.hmiproj").write_bytes(b"stub")
            res2 = compile_project_hidden(nested, editor_exe=fake_exe)
            self.assertEqual(res2.status, "blocked")
            self.assertIn("protected vendor directory", res2.error or "")

    def test_refuses_when_same_project_file_is_open(self) -> None:
        from itpeasy.runtime.simulator import compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            project = root / "demo.hmiproj"
            project.write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")
            launched: list[object] = []

            class _DetectedWindow:
                pid = 4321
                title = f"{project}-IT7150E(1024x768)"
                hwnd = 1001

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=False,
                project_window_finder=lambda _project: [_DetectedWindow()],
                process_launcher=lambda *_args: launched.append(True),
                desktop_factory=_FakeDesktop,
                sleep_fn=lambda _s: None,
            )

            self.assertEqual(res.status, "blocked")
            self.assertEqual(launched, [])
            self.assertIn("同一工程文件", res.error or "")
            self.assertIn("itp_close_itp", res.error or "")
            self.assertIn("4321", res.error or "")
            self.assertEqual(res.itp_open["detected"][0]["pid"], 4321)

    def test_different_project_file_does_not_block_compile(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            # The matcher only returns windows that own the exact target file.
            # A different project's window must not appear here, so compile is
            # allowed to launch even though another ITP instance is running.
            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=5.0,
                stable_seconds=0.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=0.0,
                poll_interval_s=0.25,
                project_window_finder=lambda _project: [],
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=4242),
                window_enumerator=lambda _desk, _pid: [
                    (
                        1001,
                        "C:/proj/demo.hmiproj-IT7070E(800x480)",
                        True,
                        (0, 0, 1200, 800),
                    )
                ],
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                sleep_fn=lambda _s: None,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertIsNone(res.itp_open)

    def test_no_itp_window_allows_compile(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=5.0,
                stable_seconds=0.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=0.0,
                poll_interval_s=0.25,
                project_window_finder=lambda _project: [],
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=4242),
                window_enumerator=lambda _desk, _pid: [
                    (
                        1001,
                        "C:/proj/demo.hmiproj-IT7070E(800x480)",
                        True,
                        (0, 0, 1200, 800),
                    )
                ],
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                sleep_fn=lambda _s: None,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertIsNone(res.itp_open)

    def test_modal_upgrade_dialog_auto_dismiss_and_f5_compile_succeeds(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, VK_RETURN, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            desktop = _FakeDesktop()
            process = _FakeProcess(pid=4242)
            sent_keys: list[tuple[int, int]] = []
            sent_clicks: list[tuple[int, int, int]] = []
            poll_state = {"calls": 0}

            def _enum(_desk: object, _pid: int):
                poll_state["calls"] += 1
                if poll_state["calls"] == 1:
                    return [
                        (1001, "InoTouchPad", False, (0, 0, 1200, 800)),
                        (2002, "", True, (400, 300, 812, 566)),
                    ]
                return [(1001, "C:/proj/demo.hmiproj-IT7070E(800x480)", True, (0, 0, 1200, 800))]

            def _send_key(hwnd: int, vk: int) -> bool:
                sent_keys.append((hwnd, vk))
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            def _send_click(hwnd: int, x: int, y: int) -> bool:
                sent_clicks.append((hwnd, x, y))
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=5.0,
                stable_seconds=0.0,
                poll_interval_s=0.01,
                desktop_factory=lambda: desktop,
                process_launcher=lambda _e, _a, _d: process,
                window_enumerator=_enum,
                key_sender=_send_key,
                click_sender=_send_click,
                sleep_fn=lambda _s: None,
                project_window_finder=lambda _project: [],
            )
            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertEqual(res.dismissed_dialogs, 1)
            self.assertIn((2002, VK_RETURN), sent_keys)
            self.assertIn((1001, VK_F5), sent_keys)
            self.assertEqual(len(sent_clicks), 1)
            self.assertTrue(desktop.exited)
            self.assertTrue(process.terminated)

    def test_partial_output_fast_fails_before_timeout(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bare"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            clock = _FakeClock()
            desktop = _FakeDesktop()
            process = _FakeProcess(pid=4242)

            def _enum(_desk: object, _pid: int):
                return [
                    (1001, "C:/proj/demo.hmiproj-IT7070E(800x480)", True, (0, 0, 1200, 800))
                ]

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    # Vendor writes objects but never the runtime bundle.
                    _write_nonempty(root / "obj" / "screen.sr", b"sr")
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=90.0,
                stable_seconds=0.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=20.0,
                poll_interval_s=1.0,
                desktop_factory=lambda: desktop,
                process_launcher=lambda _e, _a, _d: process,
                window_enumerator=_enum,
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _project: [],
                sleep_fn=clock.sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "failed", msg=res.error)
            self.assertIn("partial-output", res.error or "")
            self.assertIn("quiet", res.error or "")
            self.assertLess(res.elapsed_s, 30.0)
            self.assertTrue(process.terminated)

    def test_slow_but_progressing_compile_is_not_fast_failed(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "slow"
            root.mkdir()
            (root / "demo.hmiproj").write_bytes(b"stub")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            fake_exe = vendor / "InoTouchPad.exe"
            fake_exe.write_bytes(b"MZ")

            clock = _FakeClock()
            desktop = _FakeDesktop()
            process = _FakeProcess(pid=4242)
            state = {"f5": False, "ticks": 0, "complete": False}

            def _enum(_desk: object, _pid: int):
                return [
                    (1001, "C:/proj/demo.hmiproj-IT7070E(800x480)", True, (0, 0, 1200, 800))
                ]

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    state["f5"] = True
                return True

            def _sleep(seconds: float) -> None:
                clock.sleep(seconds)
                if not state["f5"] or state["complete"]:
                    return
                state["ticks"] += 1
                tick = int(state["ticks"])
                if tick <= 60:
                    # A slow machine keeps writing objects for 60s; a quiet-gap
                    # abort must not treat steady progress as a dead compile.
                    _write_nonempty(root / "obj" / f"part_{tick:03d}.sr", b"x" * tick)
                else:
                    _prepare_compiled_project(root)
                    state["complete"] = True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=90.0,
                stable_seconds=0.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=20.0,
                poll_interval_s=1.0,
                desktop_factory=lambda: desktop,
                process_launcher=lambda _e, _a, _d: process,
                window_enumerator=_enum,
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _project: [],
                sleep_fn=_sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertGreater(res.elapsed_s, 40.0)
            self.assertTrue(process.terminated)

    def test_post_click_activates_hidden_window_before_mouse_messages(self) -> None:
        posted: list[tuple[int, int, int, int]] = []

        class _FakeUser32:
            def PostMessageW(self, hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
                posted.append((hwnd, msg, wparam, lparam))
                return True

        with mock.patch("itpeasy.runtime.simulator._user32", return_value=_FakeUser32()), mock.patch(
            "itpeasy.runtime.simulator.time.sleep", return_value=None
        ):
            self.assertTrue(post_click(0x1234, 162, 728))

        self.assertEqual(
            [m for (_h, m, _w, _l) in posted],
            [WM_ACTIVATE, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP],
        )
        self.assertEqual(posted[0][2], WA_ACTIVE)

    def test_window_finder_skips_hmisimulator_monitor_regardless_of_hmi_size(self) -> None:
        from itpeasy.runtime.simulator import _default_window_finder

        class _Desk:
            hdesk = 1

        # Even for a small 480x272 HMI (bezel ~650x450, smaller in area than the
        # 1022x406 HMISimulator variable monitor window), finder must skip
        # 'HMISimulator' and select 'HMIRuntime' without relying on fixed sizes.
        fake_windows = [
            (101, "HMISimulator", 777),
            (202, "HMIRuntime", 777),
        ]
        rects = {
            101: (0, 0, 1022, 406),   # auxiliary variable monitor table
            202: (0, 0, 650, 450),    # small 480x272 HMI bezel window
        }
        with mock.patch("itpeasy.runtime.simulator.enum_desktop_windows", return_value=fake_windows), mock.patch(
            "itpeasy.runtime.simulator._query_window_rect", side_effect=lambda h: rects[h]
        ):
            self.assertEqual(_default_window_finder(_Desk(), 777), 202)
            self.assertEqual(_default_window_finder(_Desk(), 777, min_size=(480, 272)), 202)
            # When only the 'HMISimulator' monitor window has appeared so far,
            # finder returns 0 so _wait_for_window waits for 'HMIRuntime'.
            with mock.patch("itpeasy.runtime.simulator.enum_desktop_windows", return_value=[fake_windows[0]]):
                self.assertEqual(_default_window_finder(_Desk(), 777), 0)


class TestExactProjectWindowMatcher(unittest.TestCase):
    """同工程判定必须按文件路径，不能按文件名兜底。"""

    def _window(self, title: str, pid: int = 1):
        from itpeasy.runtime.window import WindowInfo

        return WindowInfo(
            hwnd=1001,
            pid=pid,
            title=title,
            class_name="Qt5QWindowIcon",
            rect=(0, 0, 1200, 800),
            is_minimized=False,
            can_control=True,
        )

    def test_same_file_matches(self) -> None:
        from itpeasy.runtime.window import find_exact_project_windows

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "copy" / "HMI.hmiproj"
            target.parent.mkdir()
            target.write_bytes(b"x")
            window = self._window(f"{target}-IT7150E(1024x768)", pid=11)
            with (
                mock.patch(
                    "itpeasy.runtime.window.find_itp_windows",
                    return_value=[window],
                ),
                mock.patch(
                    "itpeasy.runtime.window.detect_running_itp_processes",
                    return_value=[SimpleNamespace(pid=11)],
                ),
            ):
                matches = find_exact_project_windows(target)

        self.assertEqual([win.pid for win in matches], [11])

    def test_same_name_in_another_directory_does_not_match(self) -> None:
        from itpeasy.runtime.window import (
            find_exact_project_windows,
            find_project_windows,
        )

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "copy" / "HMI.hmiproj"
            target.parent.mkdir()
            target.write_bytes(b"x")
            other = Path(tmp) / "other-site" / "HMI.hmiproj"
            other.parent.mkdir()
            other.write_bytes(b"y")
            window = self._window(f"{other}-IT7150E(1024x768)", pid=48264)
            with (
                mock.patch(
                    "itpeasy.runtime.window.find_itp_windows",
                    return_value=[window],
                ),
                mock.patch(
                    "itpeasy.runtime.window.detect_running_itp_processes",
                    return_value=[SimpleNamespace(pid=48264)],
                ),
            ):
                exact = find_exact_project_windows(target)
                # 旧的名字兜底会把同名不同目录误判为同工程；保留对照说明。
                fuzzy = find_project_windows(target)

        self.assertEqual(exact, [])
        self.assertEqual([win.pid for win in fuzzy], [48264])

    def test_backslash_and_case_variants_match(self) -> None:
        from itpeasy.runtime.window import find_exact_project_windows

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "copy" / "HMI.hmiproj"
            target.parent.mkdir()
            target.write_bytes(b"x")
            title = str(target).replace("/", "\\").upper() + "-IT7150E(1024x768)"
            window = self._window(title, pid=12)
            with (
                mock.patch(
                    "itpeasy.runtime.window.find_itp_windows",
                    return_value=[window],
                ),
                mock.patch(
                    "itpeasy.runtime.window.detect_running_itp_processes",
                    return_value=[SimpleNamespace(pid=12)],
                ),
            ):
                matches = find_exact_project_windows(target)

        self.assertEqual([win.pid for win in matches], [12])

    def test_title_only_non_itp_window_does_not_match(self) -> None:
        from itpeasy.runtime.window import find_exact_project_windows

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "copy" / "HMI.hmiproj"
            target.parent.mkdir()
            target.write_bytes(b"x")
            # 编辑器/终端窗口标题也可能包含同样的工程路径；它不是 ITP 进程，
            # 不能因此阻断隐藏编译。
            window = self._window(f"{target}-IT7150E(1024x768)", pid=5212)
            with (
                mock.patch(
                    "itpeasy.runtime.window.find_itp_windows",
                    return_value=[window],
                ),
                mock.patch(
                    "itpeasy.runtime.window.detect_running_itp_processes",
                    return_value=[SimpleNamespace(pid=48264)],
                ),
            ):
                matches = find_exact_project_windows(target)

        self.assertEqual(matches, [])

    def test_no_itp_windows_matches_nothing(self) -> None:
        from itpeasy.runtime.window import find_exact_project_windows

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "copy" / "HMI.hmiproj"
            target.parent.mkdir()
            target.write_bytes(b"x")
            with (
                mock.patch(
                    "itpeasy.runtime.window.find_itp_windows",
                    return_value=[],
                ),
                mock.patch(
                    "itpeasy.runtime.window.detect_running_itp_processes",
                    return_value=[],
                ),
            ):
                self.assertEqual(find_exact_project_windows(target), [])


class TestCompileWaitTuning(unittest.TestCase):
    """固定等待缩短后的回归：既要更快，也不能抢跑/误判/截空图。"""

    def _workspace(self, tmp: str) -> tuple[Path, Path]:
        root = Path(tmp) / "proj"
        root.mkdir()
        (root / "demo.hmiproj").write_bytes(b"stub")
        vendor = Path(tmp) / "vendor"
        vendor.mkdir()
        fake_exe = vendor / "InoTouchPad.exe"
        fake_exe.write_bytes(b"MZ")
        return root, fake_exe

    def _ready_enum(self):
        return lambda _desk, _pid: [
            (
                1001,
                "C:/proj/demo.hmiproj-IT7070E(800x480)",
                True,
                (0, 0, 1200, 800),
            )
        ]

    def test_f5_is_sent_within_half_second_of_window_ready(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            clock = _FakeClock()
            sleeps: list[float] = []
            keys: list[tuple[int, int]] = []

            def _sleep(seconds: float) -> None:
                sleeps.append(float(seconds))
                clock.sleep(seconds)

            def _send_key(hwnd: int, vk: int) -> bool:
                keys.append((hwnd, vk))
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=5.0,
                stable_seconds=0.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=0.0,
                poll_interval_s=0.25,
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=4242),
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _project: [],
                sleep_fn=_sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertIn((1001, VK_F5), keys)
            # 窗口就绪后的第一个等待就是 F5 前的固定门限；缩短后不得超过 0.5s。
            self.assertTrue(sleeps)
            self.assertLessEqual(sleeps[0], 0.5 + 1e-9)

    def test_artifacts_still_writing_are_not_declared_stable(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            clock = _FakeClock()
            state = {
                "f5_at": None,
                "last_change": None,
                "writes": 0,
                "writing": False,
            }

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                    state["f5_at"] = clock.now
                    state["last_change"] = clock.now
                    state["writing"] = True
                return True

            def _sleep(seconds: float) -> None:
                clock.sleep(seconds)
                # 产物先判为 complete，但仍持续写入 1.1s；稳定窗口必须被每次
                # 变更重置，不能提前宣布编译成功。
                if state["writing"]:
                    if clock.now < state["f5_at"] + 1.1:
                        state["writes"] += 1
                        _write_nonempty(
                            root / "obj" / "screen.sr",
                            b"x" * (state["writes"] + 1),
                        )
                        state["last_change"] = clock.now
                    else:
                        state["writing"] = False

            # 不显式传 stable_seconds：使用新的默认值 0.8s。
            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=5.0,
                compile_timeout_s=30.0,
                stale_script_check_seconds=0.0,
                partial_output_stale_seconds=0.0,
                poll_interval_s=0.25,
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=4242),
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _project: [],
                sleep_fn=_sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertGreater(state["writes"], 0)
            quiet = res.elapsed_s - state["last_change"]
            self.assertGreaterEqual(quiet, 0.8 - 1e-6)
            # 旧默认 1.6s 会在这里多等近 1s；新默认应在 0.8s + 一个轮询粒度内返回。
            self.assertLessEqual(quiet, 0.8 + 0.25 + 0.2)

    def test_verify_applies_shortened_default_settle(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.runtime.simulator import SimulatorVerifyResult

        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            captured: dict[str, object] = {}

            def _fake_run(project_dir: Path, **kwargs: object) -> SimulatorVerifyResult:
                captured.update(kwargs)
                return SimulatorVerifyResult(
                    status="passed",
                    project_dir=str(project_dir),
                    artifacts={},
                    initial_screenshot=None,
                    steps=(),
                    reacted_count=0,
                )

            with mock.patch(
                "itpeasy.app.file_ops.run_simulator_verification",
                side_effect=_fake_run,
            ):
                payload = verify_hmiproj_simulator(root, run_simulator=True)

            self.assertTrue(payload["ok"], msg=payload)
            self.assertLessEqual(float(captured["settle_seconds"]), 2.0)

    def test_default_settle_values_are_shortened(self) -> None:
        import inspect

        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.mcp_server.server import TOOL_DEFINITIONS
        from itpeasy.runtime.simulator import run_simulator_verification

        for func in (run_simulator_verification, verify_hmiproj_simulator):
            default = inspect.signature(func).parameters["settle_seconds"].default
            self.assertLessEqual(float(default), 2.0, msg=f"{func.__name__} settle default")

        # MCP schema / dispatch defaults must stay in sync with the app layer.
        tool = next(
            item
            for item in TOOL_DEFINITIONS
            if item["name"] == "itp_hmiproj_verify"
        )
        self.assertLessEqual(
            float(tool["inputSchema"]["properties"]["settle_seconds"]["default"]),
            2.0,
        )

    def test_short_settle_still_captures_nonempty_screenshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _prepare_compiled_project(Path(tmp) / "project")
            vendor = Path(tmp) / "vendor"
            vendor.mkdir()
            exe = vendor / "HMISimulator.exe"
            exe.write_bytes(b"MZ")
            clock = _FakeClock()
            sleeps: list[float] = []
            frames = iter([_frame(8, 4, 7)])

            def _sleep(seconds: float) -> None:
                sleeps.append(float(seconds))
                clock.sleep(seconds)

            result = run_simulator_verification(
                root,
                output_dir=Path(tmp) / "shots",
                simulator_exe=exe,
                desktop_factory=_FakeDesktop,
                process_launcher=lambda *_args: _FakeProcess(),
                window_finder=lambda _desk, _pid: 0xBEEF,
                window_capturer=lambda _hwnd: next(frames),
                settle_seconds=1.5,
                explicit_offset=(0, 0),
                window_timeout_s=1.0,
                sleep_fn=_sleep,
            )

            self.assertEqual(result.status, "passed", msg=result.error)
            self.assertEqual(sleeps[0], 1.5)
            self.assertIsNotNone(result.initial_screenshot)
            width, height, pixels = _decode_png_rgb(
                Path(result.initial_screenshot or "").read_bytes()
            )
            self.assertEqual((width, height), (8, 4))
            self.assertTrue(any(pixels), "short settle must not produce an empty screenshot")


class TestVerifyItpSingleInstance(unittest.TestCase):
    def test_blocked_compile_propagates_itp_open_recommendation(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.runtime.simulator import CompileVerifyResult

        with tempfile.TemporaryDirectory(prefix="itpeasy_verify_guard_") as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            # 非裸目录：含工程载荷，资源预检不拦截，走到 compile 分支验证 itp_open 传播
            (root / "images").mkdir()
            project = root / "demo.hmiproj"
            project.write_bytes(b"stub")
            blocked = CompileVerifyResult(
                status="blocked",
                project_path=str(project),
                project_dir=str(root),
                artifacts={},
                error="检测到已在运行的 InoTouchPad 进程；请先调用 itp_close_itp",
                itp_open={
                    "detected": [{"pid": 4321, "name": "InoTouchPad.exe"}],
                    "recommendation": {
                        "action": "save_and_close_itp",
                        "tool": "itp_close_itp",
                    },
                },
            )
            with mock.patch(
                "itpeasy.app.file_ops.compile_project_hidden",
                return_value=blocked,
            ):
                result = verify_hmiproj_simulator(
                    root,
                    auto_compile=True,
                    force_compile=True,
                    run_simulator=False,
                )

            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "blocked")
            self.assertIn("itp_close_itp", result["error"])
            self.assertEqual(
                result["itp_open"]["recommendation"]["tool"], "itp_close_itp"
            )


class TestCompileAffinityAndCrashRetry(unittest.TestCase):
    """Single-core affinity & premature-crash auto-retry in hidden compile."""

    def _workspace(self, tmp: str) -> tuple[Path, Path]:
        root = Path(tmp) / "proj"
        root.mkdir()
        (root / "demo.hmiproj").write_bytes(b"stub")
        vendor = Path(tmp) / "vendor"
        vendor.mkdir()
        fake_exe = vendor / "InoTouchPad.exe"
        fake_exe.write_bytes(b"MZ")
        return root, fake_exe

    def _ready_enum(self):
        return lambda _desk, _pid: [
            (
                1001,
                "C:/proj/demo.hmiproj-IT7070E(800x480)",
                True,
                (0, 0, 1200, 800),
            )
        ]

    def test_single_core_affinity_applied_by_default_and_opt_out(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            applied: list[tuple[int, int]] = []

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            res_default = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                stable_seconds=0.0,
                poll_interval_s=0.1,
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=1111),
                affinity_setter=lambda proc, mask: (applied.append((proc.pid, mask)) or True),
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _p: [],
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(res_default.status, "compiled", msg=res_default.error)
            self.assertEqual(applied, [(1111, 1)])
            self.assertEqual(res_default.attempts, 1)
            self.assertEqual(res_default.crash_retries, 0)

            applied.clear()
            res_disabled = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                stable_seconds=0.0,
                poll_interval_s=0.1,
                single_core_affinity=False,
                desktop_factory=_FakeDesktop,
                process_launcher=lambda _e, _a, _d: _FakeProcess(pid=2222),
                affinity_setter=lambda proc, mask: (applied.append((proc.pid, mask)) or True),
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _p: [],
                sleep_fn=lambda _s: None,
            )
            self.assertEqual(res_disabled.status, "compiled", msg=res_disabled.error)
            self.assertEqual(applied, [])

    def test_mid_compile_crash_retries_immediately_and_preserves_partial_sr(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        class _CrashingProcess(_FakeProcess):
            def __init__(self, pid: int) -> None:
                super().__init__(pid=pid)
                self.exit_code: int | None = None

            def poll(self) -> int | None:
                if self.exit_code is not None:
                    return self.exit_code
                return super().poll()

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            clock = _FakeClock()
            desktops: list[_FakeDesktop] = []
            procs: list[_CrashingProcess] = []
            partial_seen_on_retry = {"kept": False}

            def _make_desktop() -> _FakeDesktop:
                desk = _FakeDesktop()
                desktops.append(desk)
                return desk

            def _launch(_exe: Path, _argv: list[str], _desk: str | None) -> _CrashingProcess:
                proc = _CrashingProcess(pid=5000 + len(procs))
                procs.append(proc)
                return proc

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk != VK_F5:
                    return True
                if len(procs) == 1:
                    # 首次编译写出部分 .sr 后即刻以 0xC0000005 闪退
                    _write_nonempty(root / "obj" / "partial_before_crash.sr", b"sr1")
                    procs[-1].exit_code = 0xC0000005
                else:
                    # 重试不得清空前一次已落盘的 .sr
                    partial_seen_on_retry["kept"] = (
                        root / "obj" / "partial_before_crash.sr"
                    ).is_file()
                    _prepare_compiled_project(root)
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=45.0,
                compile_timeout_s=90.0,
                stable_seconds=0.0,
                stale_script_check_seconds=12.0,
                partial_output_stale_seconds=20.0,
                poll_interval_s=0.25,
                max_crash_retries=2,
                desktop_factory=_make_desktop,
                process_launcher=_launch,
                affinity_setter=lambda _p, _m: True,
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _p: [],
                sleep_fn=clock.sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertEqual(res.attempts, 2)
            self.assertEqual(res.crash_retries, 1)
            self.assertEqual(len(procs), 2)
            self.assertTrue(partial_seen_on_retry["kept"])
            self.assertTrue(all(d.exited for d in desktops))
            # 必须秒级检测崩溃并重试，而不是等满 20s partial-output 静止门限
            self.assertLess(res.elapsed_s, 5.0)
            payload = res.to_dict()
            self.assertEqual(payload["attempts"], 2)
            self.assertEqual(payload["crash_retries"], 1)

    def test_exhausted_crash_retries_reports_hex_exit_code_fast(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        class _AlwaysCrashProcess(_FakeProcess):
            def __init__(self, pid: int) -> None:
                super().__init__(pid=pid)
                self.exit_code: int | None = None

            def poll(self) -> int | None:
                if self.exit_code is not None:
                    return self.exit_code
                return super().poll()

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            clock = _FakeClock()
            procs: list[_AlwaysCrashProcess] = []

            def _launch(_exe: Path, _argv: list[str], _desk: str | None):
                proc = _AlwaysCrashProcess(pid=6000 + len(procs))
                procs.append(proc)
                return proc

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _write_nonempty(root / "obj" / "s1.sr", b"sr")
                    procs[-1].exit_code = 0xC0000005
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=45.0,
                compile_timeout_s=90.0,
                stable_seconds=0.0,
                partial_output_stale_seconds=20.0,
                poll_interval_s=0.25,
                max_crash_retries=1,
                desktop_factory=_FakeDesktop,
                process_launcher=_launch,
                affinity_setter=lambda _p, _m: True,
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _p: [],
                sleep_fn=clock.sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "failed")
            self.assertEqual(res.attempts, 2)
            self.assertEqual(res.crash_retries, 1)
            self.assertIn("0xC0000005", res.error or "")
            self.assertIn("2 attempt(s)", res.error or "")
            self.assertLess(res.elapsed_s, 5.0)

    def test_crash_before_window_ready_retries_without_burning_window_timeout(self) -> None:
        from itpeasy.runtime.simulator import VK_F5, compile_project_hidden

        class _StartupCrashProcess(_FakeProcess):
            def __init__(self, pid: int, immediate_exit: int | None) -> None:
                super().__init__(pid=pid)
                self._immediate = immediate_exit

            def poll(self) -> int | None:
                if self._immediate is not None:
                    return self._immediate
                return super().poll()

        with tempfile.TemporaryDirectory() as tmp:
            root, fake_exe = self._workspace(tmp)
            clock = _FakeClock()
            launches = {"count": 0}

            def _launch(_exe: Path, _argv: list[str], _desk: str | None):
                launches["count"] += 1
                code = 0xC0000005 if launches["count"] == 1 else None
                return _StartupCrashProcess(pid=7000 + launches["count"], immediate_exit=code)

            def _send_key(_hwnd: int, vk: int) -> bool:
                if vk == VK_F5:
                    _prepare_compiled_project(root)
                return True

            res = compile_project_hidden(
                root,
                editor_exe=fake_exe,
                clean_existing=True,
                window_timeout_s=45.0,
                compile_timeout_s=90.0,
                stable_seconds=0.0,
                poll_interval_s=0.25,
                max_crash_retries=2,
                desktop_factory=_FakeDesktop,
                process_launcher=_launch,
                affinity_setter=lambda _p, _m: True,
                window_enumerator=self._ready_enum(),
                key_sender=_send_key,
                click_sender=lambda *_args: True,
                project_window_finder=lambda _p: [],
                sleep_fn=clock.sleep,
                monotonic_fn=clock,
            )

            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertEqual(res.attempts, 2)
            self.assertEqual(res.crash_retries, 1)
            self.assertLess(res.elapsed_s, 5.0)

    def test_win32_process_set_affinity_mask_calls_kernel32(self) -> None:
        from itpeasy.runtime.simulator import _Win32Process

        fake_kernel = SimpleNamespace(
            SetProcessAffinityMask=mock.Mock(return_value=1),
        )
        proc = _Win32Process(pid=1234, handle=0x1234, argv=["InoTouchPad.exe"])
        with mock.patch("itpeasy.runtime.simulator._kernel32", return_value=fake_kernel):
            self.assertTrue(proc.set_affinity_mask(1))
            self.assertFalse(proc.set_affinity_mask(0))
        fake_kernel.SetProcessAffinityMask.assert_called_once_with(0x1234, 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()