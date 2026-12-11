"""编译产物资源完整性与 ``runtime.db`` 占用门禁的回归测试。

缺陷 A：``inspect_compile_artifacts`` 过去只判文件存在且非空，257KB 的
残缺 ``runtime.bin``（缺 ``.qm``/``.css``）仍被当成 ``complete=True``，
导致模拟器在「非起始页文字全空」的状态下启动并截图。

缺陷 B：编译/模拟前不检测 ``runtime.db`` 是否被外部进程独占，ITP 会
静默跳过资源打包。这里用 mock 覆盖 ``codec.ensure_not_locked``。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
import unittest
from unittest import mock

from itpeasy.runtime.launcher import inspect_compile_artifacts
from itpeasy.runtime.simulator import (
    compile_project_hidden,
    run_simulator_verification,
)

from tests._runtime_artifacts import (
    build_qres,
    prepare_compiled_project,
    write_nonempty,
)


def _must_not_launch(*_args: object) -> object:
    raise AssertionError("runtime.db 被占用或资源残缺时禁止启动编译器/模拟器")


class TestResourcePackIntegrity(unittest.TestCase):
    def test_stale_bin_missing_qm_and_css_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr",),
                obj_images=("zh_CN.qm", "style1.css"),
            )
            status = inspect_compile_artifacts(root)

            self.assertFalse(status.complete)
            self.assertEqual(status.stage, "resource-pack-incomplete")
            self.assertFalse(status.resource_pack_ok)
            self.assertEqual(status.runtime_bin_entries, 1)
            self.assertEqual(status.resource_missing, ("style1.css", "zh_CN.qm"))
            # 结构层面并不缺文件，缺的是资源配置完整性。
            self.assertEqual(status.missing, ())
            self.assertTrue(status.compile_objects)
            self.assertTrue(status.runtime_bundle)

    def test_complete_bin_with_resources_is_complete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr", "zh_CN.qm", "style1.css"),
                obj_images=("zh_CN.qm", "style1.css"),
            )
            status = inspect_compile_artifacts(root)

            self.assertTrue(status.complete)
            self.assertEqual(status.stage, "runtime-bundle")
            self.assertTrue(status.resource_pack_ok)
            self.assertEqual(status.runtime_bin_entries, 3)
            self.assertEqual(status.resource_missing, ())
            self.assertIsNone(status.runtime_bin_parse_error)

    def test_valid_bin_without_expected_resources_is_complete(self) -> None:
        # 工程没有 qss/i18n 时 obj/images 为空，不应误判为资源缺失。
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr",),
                obj_images=(),
            )
            status = inspect_compile_artifacts(root)
            self.assertTrue(status.complete)
            self.assertTrue(status.resource_pack_ok)
            self.assertEqual(status.resource_missing, ())

    def test_unparsable_bin_is_conservatively_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(Path(tmp) / "project")
            (root / "runtime.bin").write_bytes(b"NOT-A-QRES-CONTAINER")
            status = inspect_compile_artifacts(root)

            self.assertFalse(status.complete)
            self.assertEqual(status.stage, "resource-pack-incomplete")
            self.assertFalse(status.resource_pack_ok)
            self.assertEqual(status.runtime_bin_entries, 0)
            self.assertIsNotNone(status.runtime_bin_parse_error)

    def test_simulator_blocks_stale_bin_without_launching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr",),
                obj_images=("zh_CN.qm", "style1.css"),
            )
            result = run_simulator_verification(root, process_launcher=_must_not_launch)

            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.artifacts["stage"], "resource-pack-incomplete")
            self.assertFalse(result.artifacts["resource_pack_ok"])
            self.assertIn("zh_CN.qm", result.error or "")


class TestRuntimeDbLockGuard(unittest.TestCase):
    def _lock_error(self) -> Exception:
        from itpeasy.backend.file.codec import HmiprojCodecError

        return HmiprojCodecError("runtime.db locked by another process")

    def test_check_runtime_db_locks_reports_both_paths(self) -> None:
        from itpeasy.runtime.launcher import RUNTIME_DB_LOCKED, check_runtime_db_locks

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_nonempty(root / "runtime.db", b"db")
            write_nonempty(root / "obj" / "runtime.db", b"db")
            with mock.patch(
                "itpeasy.backend.file.codec.ensure_not_locked",
                side_effect=self._lock_error(),
            ) as probe:
                status = check_runtime_db_locks(root)

            self.assertEqual(probe.call_count, 2)
            self.assertTrue(status.locked)
            self.assertEqual(status.error_code, RUNTIME_DB_LOCKED)
            self.assertEqual(
                status.paths,
                (str(root / "runtime.db"), str(root / "obj" / "runtime.db")),
            )
            self.assertIn("runtime.db", status.error or "")
            self.assertIn("关闭占用进程", status.error or "")

    def test_compile_is_blocked_before_cleaning_when_locked(self) -> None:
        from itpeasy.runtime.launcher import RUNTIME_DB_LOCKED

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            write_nonempty(root / "demo.hmiproj", b"SQLite format 3\x00")
            write_nonempty(root / "obj" / "old.sr", b"old")
            write_nonempty(root / "runtime.db", b"db")
            write_nonempty(root / "obj" / "runtime.db", b"db")

            with mock.patch(
                "itpeasy.backend.file.codec.ensure_not_locked",
                side_effect=self._lock_error(),
            ):
                result = compile_project_hidden(root)

            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.error_code, RUNTIME_DB_LOCKED)
            self.assertIn(str(root / "runtime.db"), result.error or "")
            # 占用时必须在 clean 之前返回，旧编译产物保持原样。
            self.assertTrue((root / "obj" / "old.sr").is_file())

    def test_simulator_verification_is_blocked_when_locked(self) -> None:
        from itpeasy.runtime.launcher import RUNTIME_DB_LOCKED

        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr", "zh_CN.qm"),
                obj_images=("zh_CN.qm",),
            )
            with mock.patch(
                "itpeasy.backend.file.codec.ensure_not_locked",
                side_effect=self._lock_error(),
            ):
                result = run_simulator_verification(root, process_launcher=_must_not_launch)

            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.error_code, RUNTIME_DB_LOCKED)
            self.assertIn("关闭占用进程", result.error or "")

    def test_verify_entry_reports_lock_even_without_simulator(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator
        from itpeasy.runtime.launcher import RUNTIME_DB_LOCKED

        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(Path(tmp) / "project")
            with mock.patch(
                "itpeasy.backend.file.codec.ensure_not_locked",
                side_effect=self._lock_error(),
            ):
                payload = verify_hmiproj_simulator(root, run_simulator=False)

            self.assertFalse(payload["ok"])
            self.assertEqual(payload["status"], "blocked")
            self.assertEqual(payload["error_code"], RUNTIME_DB_LOCKED)

    def test_verify_entry_reports_resource_incomplete(self) -> None:
        from itpeasy.app.file_ops import verify_hmiproj_simulator

        with tempfile.TemporaryDirectory() as tmp:
            root = prepare_compiled_project(
                Path(tmp) / "project",
                runtime_bin_entries=("1.sr",),
                obj_images=("zh_CN.qm",),
            )
            payload = verify_hmiproj_simulator(root, run_simulator=False)

            self.assertFalse(payload["ok"])
            self.assertEqual(payload["status"], "blocked")
            self.assertEqual(payload["artifacts"]["stage"], "resource-pack-incomplete")
            self.assertEqual(payload["artifacts"]["resource_missing"], ("zh_CN.qm",))


class TestQresStubSanity(unittest.TestCase):
    def test_builder_produces_expected_name_table(self) -> None:
        data = build_qres(["a.sr", "zh_CN.qm"])
        self.assertEqual(data[:4], b"qres")
        self.assertIn("zh_CN.qm".encode("utf-16-be"), data)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()