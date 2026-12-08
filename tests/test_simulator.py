"""Tests for the offline launch pipeline and hidden-desktop simulator verifier."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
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


def _write_nonempty(path: Path, payload: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _prepare_compiled_project(root: Path) -> Path:
    """Create a project directory with a complete vendor compile output."""
    _write_nonempty(root / "obj" / "screen.sr", b"sr")
    _write_nonempty(root / "obj" / "runtime.db", b"obj-db")
    _write_nonempty(root / "runtime.ini", b"ini")
    _write_nonempty(root / "runtime.db", b"runtime-db")
    _write_nonempty(root / "runtime.bin", b"runtime-bin")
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
            )
            self.assertEqual(res.status, "compiled", msg=res.error)
            self.assertEqual(res.dismissed_dialogs, 1)
            self.assertIn((2002, VK_RETURN), sent_keys)
            self.assertIn((1001, VK_F5), sent_keys)
            self.assertEqual(len(sent_clicks), 1)
            self.assertTrue(desktop.exited)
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


if __name__ == "__main__":  # pragma: no cover
    unittest.main()