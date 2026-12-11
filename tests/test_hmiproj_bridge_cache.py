"""Tests for the cached 32-bit SQLite bridge (Tier 1 x86 EXE + Tier 2/3 PS fallback)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import contextlib
import io

from itpeasy.app.doctor import run_doctor
from itpeasy.backend.file import bridge_cache
from itpeasy.backend.file.codec import (
    HmiprojCodecError,
    NativeSqliteCodec,
    discover_default_base_project,
)
from itpeasy.paths import ENV_DATA_DIR, get_cache_dir


class TestBridgeCacheUnit(unittest.TestCase):
    def setUp(self) -> None:
        bridge_cache.reset_bridge_cache_state()

    def tearDown(self) -> None:
        bridge_cache.reset_bridge_cache_state()

    def test_get_cache_dir_respects_itp_data_dir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_cache_env_") as tmp:
            with mock.patch.dict(os.environ, {ENV_DATA_DIR: tmp}):
                self.assertEqual(get_cache_dir(), Path(tmp) / "cache")

    def test_hashes_are_deterministic_and_invalidate_on_source_change(self) -> None:
        h_core = bridge_cache.core_csharp_hash()
        h_exe = bridge_cache.exe_csharp_hash()
        self.assertEqual(len(h_core), 16)
        self.assertEqual(len(h_exe), 16)
        self.assertNotEqual(h_core, h_exe)
        self.assertNotEqual(
            bridge_cache.core_csharp_hash(bridge_cache._CSHARP_CORE_SOURCE + "\n// bump"),
            h_core,
        )
        self.assertNotEqual(
            bridge_cache.exe_csharp_hash(bridge_cache._BRIDGE_EXE_CSHARP + "\n// bump"),
            h_exe,
        )

    def test_explicit_powershell_disables_prefer_exe_by_default(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only NativeSqliteCodec constructor check")
        with tempfile.TemporaryDirectory(prefix="itpeasy_codec_init_") as tmp:
            root = Path(tmp)
            (root / "sqlite3.dll").write_bytes(b"dll")
            fake_ps = root / "ps.exe"
            fake_ps.write_bytes(b"ps")

            codec_explicit = NativeSqliteCodec(
                vendor_dir=root, key="k", powershell_path=fake_ps, cache_dir=root / "c"
            )
            self.assertFalse(codec_explicit.prefer_exe)
            self.assertEqual(codec_explicit.cache_dir, root / "c")

            codec_default = NativeSqliteCodec(
                vendor_dir=root, key="k", cache_dir=root / "c"
            )
            self.assertTrue(codec_default.prefer_exe)

    def test_exe_launch_failure_falls_back_to_powershell_with_assembly_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_fallback_unit_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            fake_exe = bridge_cache.cached_exe_path(cache_dir)
            fake_exe.write_bytes(b"blocked")
            fake_ps = root / "powershell.exe"
            fake_ps.write_bytes(b"ps")
            calls: list[list[str]] = []

            def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
                calls.append(list(cmd))
                if cmd[0] == str(fake_exe):
                    raise PermissionError("blocked by AppLocker")
                # PowerShell fallback invocation: write response.json
                resp_idx = cmd.index("-ResponsePath") + 1
                Path(cmd[resp_idx]).write_text(
                    json.dumps({"ok": True, "error": None, "results": [{"rows": [["ok"]]}]}),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with (
                mock.patch.object(
                    bridge_cache,
                    "ensure_cached_exe",
                    return_value=(fake_exe, True),
                ),
                mock.patch.object(bridge_cache.subprocess, "run", side_effect=_fake_run),
            ):
                result = bridge_cache.run_native_bridge(
                    request={"operation": "exec", "statements": ["SELECT 1"]},
                    powershell_path=fake_ps,
                    timeout_s=15.0,
                    cache_dir=cache_dir,
                    prefer_exe=True,
                    use_worker=False,
                )

            self.assertTrue(result["ok"])
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][0], str(fake_exe))
            self.assertEqual(calls[1][0], str(fake_ps))
            self.assertIn("-AssemblyPath", calls[1])
            asm_arg = calls[1][calls[1].index("-AssemblyPath") + 1]
            self.assertEqual(Path(asm_arg), bridge_cache.cached_dll_path(cache_dir))
            self.assertEqual(
                bridge_cache.get_bridge_transport_status()["last_tier"],
                "tier3_powershell",
            )

    def test_timeout_propagates_without_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_timeout_unit_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            fake_exe = bridge_cache.cached_exe_path(cache_dir)
            fake_exe.write_bytes(b"exe")
            fake_ps = root / "powershell.exe"
            fake_ps.write_bytes(b"ps")

            with (
                mock.patch.object(
                    bridge_cache, "ensure_cached_exe", return_value=(fake_exe, False)
                ),
                mock.patch.object(
                    bridge_cache.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(cmd=[str(fake_exe)], timeout=5.0),
                ),
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    bridge_cache.run_native_bridge(
                        request={"operation": "exec", "statements": ["SELECT 1"]},
                        powershell_path=fake_ps,
                        timeout_s=5.0,
                        cache_dir=cache_dir,
                        prefer_exe=True,
                        use_worker=False,
                    )

    def test_worker_timeout_kills_process_and_raises(self) -> None:
        import io
        import threading

        unblock = threading.Event()
        killed = []

        class _HangingStdout:
            def readline(self) -> bytes:
                unblock.wait(timeout=5.0)
                return b""

            def close(self) -> None:
                unblock.set()

        class _FakeProc:
            def __init__(self) -> None:
                self.stdin = io.BytesIO()
                self.stdout = _HangingStdout()
                self.stderr = io.BytesIO()
                self.pid = 99999

            def poll(self) -> int | None:
                return 1 if killed else None

            def kill(self) -> None:
                killed.append(True)
                unblock.set()

            def wait(self, timeout: float | None = None) -> int:
                return 1

        worker = bridge_cache._PersistentBridgeWorker(Path("fake_bridge.exe"))
        with mock.patch.object(worker, "_start_locked", return_value=_FakeProc()):
            with self.assertRaises(subprocess.TimeoutExpired):
                worker.send({"operation": "exec", "statements": ["SELECT 1"]}, timeout_s=0.05)
        self.assertTrue(killed)
        self.assertIsNone(worker._proc)

    def test_explicit_cache_dir_keeps_tier0_worker_enabled(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier0_cachedir_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            fake_exe = bridge_cache.cached_exe_path(cache_dir)
            fake_exe.write_bytes(b"MZ")
            fake_ps = root / "powershell.exe"
            fake_ps.write_bytes(b"ps")
            requests: list[dict[str, object]] = []

            class _FakeWorker:
                def send(self, request, *, timeout_s):
                    requests.append(dict(request))
                    return True, {"ok": True, "error": None, "results": [{"rows": [["1"]]}]}

            with (
                mock.patch.object(
                    bridge_cache, "ensure_cached_exe", return_value=(fake_exe, False)
                ),
                mock.patch.object(
                    bridge_cache, "_get_worker", return_value=_FakeWorker()
                ),
                mock.patch.object(
                    bridge_cache, "_run_exe_once", side_effect=AssertionError("tier1 must not run")
                ),
            ):
                result = bridge_cache.run_native_bridge(
                    request={"operation": "exec", "statements": ["SELECT 1"]},
                    powershell_path=fake_ps,
                    timeout_s=5.0,
                    cache_dir=cache_dir,
                    prefer_exe=True,
                )

            self.assertTrue(result["ok"])
            self.assertEqual(len(requests), 1)
            self.assertEqual(
                bridge_cache.get_bridge_transport_status()["last_tier"],
                "tier0_worker",
            )

    def test_use_worker_false_falls_back_to_tier1_and_warns(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier1_explicit_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            fake_exe = bridge_cache.cached_exe_path(cache_dir)
            fake_exe.write_bytes(b"MZ")
            fake_ps = root / "powershell.exe"
            fake_ps.write_bytes(b"ps")
            stderr = io.StringIO()

            with (
                mock.patch.object(
                    bridge_cache, "ensure_cached_exe", return_value=(fake_exe, False)
                ),
                mock.patch.object(
                    bridge_cache, "_get_worker", side_effect=AssertionError("tier0 must be disabled")
                ),
                mock.patch.object(
                    bridge_cache,
                    "_run_exe_once",
                    return_value=(True, {"ok": True, "error": None, "results": [{"rows": [["1"]]}]}),
                ),
                contextlib.redirect_stderr(stderr),
            ):
                result = bridge_cache.run_native_bridge(
                    request={"operation": "exec", "statements": ["SELECT 1"]},
                    powershell_path=fake_ps,
                    timeout_s=5.0,
                    cache_dir=cache_dir,
                    prefer_exe=True,
                    use_worker=False,
                )

            self.assertTrue(result["ok"])
            status = bridge_cache.get_bridge_transport_status()
            self.assertEqual(status["last_tier"], "tier1_exe")
            self.assertEqual(status["tier_counts"]["tier1_exe"], 1)
            warning = stderr.getvalue()
            self.assertIn("[itpeasy-bridge]", warning)
            self.assertIn("tier1_exe", warning)
            self.assertIn("degraded", warning)

    def test_doctor_reports_cache_fields(self) -> None:
        report = run_doctor(probe_bridge=False)
        self.assertIn("cache_dir", report["paths"])
        self.assertIn("csc_32_found", report["file_backend"])
        self.assertIn("bridge_exe_cached", report["file_backend"])
        transport = report["file_backend"]["bridge_transport"]
        self.assertIn("last_tier", transport)
        self.assertIn("tier_counts", transport)
        self.assertIn("degraded", transport)


class TestBridgeCacheLiveVendor(unittest.TestCase):
    def setUp(self) -> None:
        bridge_cache.reset_bridge_cache_state()
        if sys.platform != "win32":
            self.skipTest("native sqlite3.dll bridge requires Windows")
        self.base = discover_default_base_project()
        if self.base is None:
            self.skipTest("no installed InoTouchPad examples found")
        try:
            NativeSqliteCodec()
        except HmiprojCodecError as exc:
            self.skipTest(f"vendor sqlite3.dll unavailable: {exc}")

    def tearDown(self) -> None:
        bridge_cache.reset_bridge_cache_state()

    def test_tier1_cached_exe_builds_reuses_and_handles_unicode_and_escapes(self) -> None:
        if bridge_cache.resolve_csc32() is None:
            self.skipTest("csc.exe unavailable")
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier1_live_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            unicode_dir = root / "中文目录_测试"
            unicode_dir.mkdir()
            db_copy = unicode_dir / "样例_copy.hmiproj"
            shutil.copy2(self.base, db_copy)

            codec = NativeSqliteCodec(
                cache_dir=cache_dir, prefer_exe=True, use_worker=False
            )
            exe_file = bridge_cache.cached_exe_path(cache_dir)
            self.assertFalse(exe_file.exists())

            # 1st call: compiles and caches 32-bit x86 EXE
            info = codec.read_info(db_copy)
            self.assertTrue(info.encrypted)
            self.assertTrue(info.integrity_ok)
            self.assertTrue(exe_file.is_file())
            first_mtime = exe_file.stat().st_mtime_ns
            # No stray temp build files left in cache_dir
            self.assertEqual([p.name for p in cache_dir.iterdir()], [exe_file.name])

            # 2nd call: reuses cached EXE and exercises tricky JSON/UTF-8 SQL payload
            tricky_sql = (
                "SELECT NULL, '', '中文\"引号\\反斜杠\n换行\t制表', 42"
            )
            rows = codec.query(db_copy, tricky_sql)
            self.assertEqual(rows, [[None, "", '中文"引号\\反斜杠\n换行\t制表', "42"]])
            self.assertEqual(exe_file.stat().st_mtime_ns, first_mtime)

            # Working DB decrypt + encrypt roundtrip via Tier 1
            out_db = unicode_dir / "输出_reenc.hmiproj"
            with codec.open_working_db(db_copy, out=out_db, write=True) as con:
                con.execute("CREATE TABLE __cache_probe (v TEXT)")
                con.execute("INSERT INTO __cache_probe VALUES ('ok_中文')")
            self.assertTrue(codec.verify_encrypted(out_db))
            self.assertEqual(
                codec.query(out_db, "SELECT v FROM __cache_probe"),
                [["ok_中文"]],
            )

    def test_corrupted_cached_exe_self_heals(self) -> None:
        if bridge_cache.resolve_csc32() is None:
            self.skipTest("csc.exe unavailable")
        with tempfile.TemporaryDirectory(prefix="itpeasy_heal_exe_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            exe_file = bridge_cache.cached_exe_path(cache_dir)
            exe_file.write_bytes(b"CORRUPT_NOT_A_PE_BINARY")

            codec = NativeSqliteCodec(
                cache_dir=cache_dir, prefer_exe=True, use_worker=False
            )
            rows = codec.query(self.base, "SELECT 123")
            self.assertEqual(rows, [["123"]])
            # Corrupted binary was replaced with a valid PE executable ("MZ")
            self.assertTrue(exe_file.read_bytes().startswith(b"MZ"))

    def test_tier2_powershell_cached_dll_and_self_heal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier2_live_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            dll_file = bridge_cache.cached_dll_path(cache_dir)
            codec = NativeSqliteCodec(
                cache_dir=cache_dir, prefer_exe=False, use_worker=False
            )

            # 1st call builds cached DLL
            self.assertEqual(codec.query(self.base, "SELECT 'tier2'"), [["tier2"]])
            self.assertTrue(dll_file.is_file())
            first_mtime = dll_file.stat().st_mtime_ns

            # 2nd call reuses cached DLL
            self.assertEqual(codec.query(self.base, "SELECT 'hit'"), [["hit"]])
            self.assertEqual(dll_file.stat().st_mtime_ns, first_mtime)

            # Corrupted cached DLL self-heals on next call
            dll_file.write_bytes(b"CORRUPT_DLL")
            self.assertEqual(codec.query(self.base, "SELECT 'healed'"), [["healed"]])
            self.assertTrue(dll_file.read_bytes().startswith(b"MZ"))

    def test_tier3_in_memory_fallback_when_cache_dir_unwritable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier3_live_") as tmp:
            root = Path(tmp)
            # Placing a regular file where cache_dir is expected prevents mkdir/writes
            blocking_file = root / "not_a_dir"
            blocking_file.write_text("blocker", encoding="utf-8")

            codec = NativeSqliteCodec(
                cache_dir=blocking_file, prefer_exe=True, use_worker=False
            )
            self.assertEqual(codec.query(self.base, "SELECT 'tier3'"), [["tier3"]])

    def test_tier0_persistent_worker_reuses_process_and_recovers_after_crash(self) -> None:
        if bridge_cache.resolve_csc32() is None:
            self.skipTest("csc.exe unavailable")
        with tempfile.TemporaryDirectory(prefix="itpeasy_tier0_worker_") as tmp:
            root = Path(tmp)
            cache_dir = root / "cache"
            codec = NativeSqliteCodec(cache_dir=cache_dir, prefer_exe=True, use_worker=True)
            try:
                # 1st call starts worker
                self.assertEqual(codec.query(self.base, "SELECT 'w1'"), [["w1"]])
                self.assertEqual(len(bridge_cache._WORKER_POOL), 1)
                worker = next(iter(bridge_cache._WORKER_POOL.values()))
                self.assertIsNotNone(worker._proc)
                pid1 = worker._proc.pid

                # 2nd call reuses the exact same worker PID
                self.assertEqual(
                    codec.query(self.base, "SELECT NULL, '', '中文\\n测试'"),
                    [[None, "", "中文\\n测试"]],
                )
                self.assertEqual(worker._proc.pid, pid1)

                # Working DB decrypt/encrypt roundtrip through persistent worker
                out_db = root / "worker_out.hmiproj"
                with codec.open_working_db(self.base, out=out_db, write=True) as con:
                    con.execute("CREATE TABLE __worker_probe (v TEXT)")
                    con.execute("INSERT INTO __worker_probe VALUES ('fast')")
                self.assertEqual(
                    codec.query(out_db, "SELECT v FROM __worker_probe"),
                    [["fast"]],
                )
                self.assertEqual(worker._proc.pid, pid1)

                # Kill worker externally -> next call auto-respawns and succeeds
                worker._proc.kill()
                worker._proc.wait(timeout=3.0)
                self.assertEqual(codec.query(out_db, "SELECT v FROM __worker_probe"), [["fast"]])
                self.assertNotEqual(worker._proc.pid, pid1)
            finally:
                # Must release worker handle before TemporaryDirectory cleanup on Windows
                bridge_cache.shutdown_bridge_workers()
            self.assertEqual(len(bridge_cache._WORKER_POOL), 0)


if __name__ == "__main__":
    unittest.main()
