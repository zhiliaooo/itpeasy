"""Phase 1 (P32-1) release-readiness tests:
- per-user paths & local config precedence
- decoupled .hmiproj key/vendor resolution & dynamic protected dirs
- bridge raw-input 403 default gate & serialized controller lock
- cycle-free cold-start imports across core packages
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib import error as urlerror
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.backend.file.codec import (  # noqa: E402
    ENV_PROTECTED_DIRS,
    ENV_VENDOR_DIR,
    HmiprojCodecError,
    HmiprojKeyMissingError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    ensure_write_target_allowed,
    get_effective_protected_dirs,
    has_sqlite_key,
)
from itpeasy.bridge.server import create_bridge_server  # noqa: E402
from itpeasy.config import (  # noqa: E402
    load_config,
    mask_secret,
    resolve_setting,
    set_config_value,
    unset_config_value,
)
from itpeasy.paths import (  # noqa: E402
    ENV_CONFIG_PATH,
    ENV_DATA_DIR,
    get_capture_dir,
    get_config_path,
    get_data_dir,
    get_default_bridge_log_path,
)
from itpeasy.runtime.controller import BridgeController  # noqa: E402
from itpeasy.runtime.window import WindowInfo  # noqa: E402


def _http_post_json(url: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urlrequest.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urlerror.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class TestPathsAndConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_data_dir_and_config_env_overrides(self) -> None:
        custom_data = self.tmp / "data_home"
        custom_cfg = self.tmp / "custom_config.json"
        with mock.patch.dict(
            os.environ,
            {ENV_DATA_DIR: str(custom_data), ENV_CONFIG_PATH: str(custom_cfg)},
            clear=False,
        ):
            self.assertEqual(get_data_dir(), custom_data)
            self.assertEqual(get_capture_dir(), custom_data / "captures")
            self.assertEqual(get_default_bridge_log_path(), custom_data / "logs" / "bridge.log")
            self.assertEqual(get_config_path(), custom_cfg)

    def test_config_roundtrip_and_setting_precedence(self) -> None:
        cfg_path = self.tmp / "cfg.json"
        self.assertEqual(load_config(cfg_path), {})
        set_config_value("vendor_dir", r"C:\CfgVendor", path=cfg_path)
        self.assertEqual(load_config(cfg_path)["vendor_dir"], r"C:\CfgVendor")

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_VENDOR_DIR, None)
            self.assertEqual(
                resolve_setting(None, env_var=ENV_VENDOR_DIR, config_key="vendor_dir", config_path=cfg_path),
                r"C:\CfgVendor",
            )
            os.environ[ENV_VENDOR_DIR] = r"C:\EnvVendor"
            self.assertEqual(
                resolve_setting(None, env_var=ENV_VENDOR_DIR, config_key="vendor_dir", config_path=cfg_path),
                r"C:\EnvVendor",
            )
            self.assertEqual(
                resolve_setting(r"C:\ArgVendor", env_var=ENV_VENDOR_DIR, config_key="vendor_dir", config_path=cfg_path),
                r"C:\ArgVendor",
            )

        unset_config_value("vendor_dir", path=cfg_path)
        self.assertNotIn("vendor_dir", load_config(cfg_path))
        self.assertEqual(mask_secret("abcdefghijkl"), "abcd...ijkl")
        self.assertEqual(mask_secret("short"), "*****")

    def test_controller_default_capture_dir_uses_data_dir_not_cwd(self) -> None:
        custom_data = self.tmp / "app_data"
        with mock.patch.dict(os.environ, {ENV_DATA_DIR: str(custom_data)}, clear=False):
            ctrl = BridgeController(
                clipboard_writer=lambda *a, **kw: None,
                window_finder=lambda: [],
            )
            self.assertEqual(ctrl.capture_dir, custom_data / "captures")


class TestCodecDecoupling(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.vendor_dir = self.tmp / "vendor"
        self.vendor_dir.mkdir()
        (self.vendor_dir / "sqlite3.dll").write_bytes(b"fake-dll")
        self.cfg_path = self.tmp / "config.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_codec_uses_internal_baseline_key_and_resolves_vendor_from_config(self) -> None:
        from itpeasy.backend.file import codec as codec_mod

        set_config_value("vendor_dir", str(self.vendor_dir), path=self.cfg_path)
        env = {ENV_CONFIG_PATH: str(self.cfg_path)}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop(ENV_VENDOR_DIR, None)
            self.assertTrue(has_sqlite_key())
            if os.name == "nt":
                codec = NativeSqliteCodec()
                self.assertEqual(codec.key, codec_mod.DEFAULT_SQLITE_KEY)
                self.assertEqual(codec.vendor_dir, self.vendor_dir)

            with mock.patch.object(codec_mod, "DEFAULT_SQLITE_KEY", ""):
                self.assertFalse(has_sqlite_key())
                with self.assertRaises(HmiprojKeyMissingError):
                    NativeSqliteCodec(vendor_dir=self.vendor_dir)

    def test_protected_dirs_include_env_config_and_vendor(self) -> None:
        env_dir = self.tmp / "env_protected"
        cfg_dir = self.tmp / "cfg_protected"
        env_dir.mkdir()
        cfg_dir.mkdir()
        set_config_value("protected_dirs", [str(cfg_dir)], path=self.cfg_path)
        env = {
            ENV_CONFIG_PATH: str(self.cfg_path),
            ENV_VENDOR_DIR: str(self.vendor_dir),
            ENV_PROTECTED_DIRS: str(env_dir),
        }
        with mock.patch.dict(os.environ, env, clear=False):
            roots = get_effective_protected_dirs()
            self.assertIn(env_dir, roots)
            self.assertIn(cfg_dir, roots)
            self.assertIn(self.vendor_dir, roots)
            with self.assertRaises(HmiprojSafetyError):
                ensure_write_target_allowed(
                    src=self.tmp / "src.hmiproj",
                    out=env_dir / "out.hmiproj",
                )
            with self.assertRaises(HmiprojSafetyError):
                ensure_write_target_allowed(
                    src=self.tmp / "src.hmiproj",
                    out=cfg_dir / "out.hmiproj",
                )

    def test_missing_vendor_dll_raises_codec_error(self) -> None:
        empty_dir = self.tmp / "empty_vendor"
        empty_dir.mkdir()
        with self.assertRaises(HmiprojCodecError):
            NativeSqliteCodec(vendor_dir=empty_dir, key="k")


class TestBridgeSecurityAndSerialization(unittest.TestCase):
    def _make_controller(self) -> tuple[BridgeController, list[tuple]]:
        calls: list[tuple] = []
        fake_win = WindowInfo(
            hwnd=12345,
            pid=999,
            title="InoTouchPad - demo",
            class_name="QWidget",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def fake_clicker(hwnd, x, y, *, button="left", double=False):
            calls.append(("click", hwnd, x, y, button, double))

        def fake_keys(steps):
            calls.append(("keys", list(steps)))

        def fake_tree(hwnd):
            calls.append(("tree", hwnd))
            return {"screen_items": [], "popup_items": [], "template_items": []}

        ctrl = BridgeController(
            clipboard_writer=lambda *a, **kw: None,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            tree_inspector=fake_tree,
            key_sequence_sender=fake_keys,
            raw_clicker=fake_clicker,
        )
        return ctrl, calls

    def test_raw_input_routes_return_403_by_default(self) -> None:
        ctrl, calls = self._make_controller()
        server = create_bridge_server(host="127.0.0.1", port=0, controller=ctrl)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            code_click, body_click = _http_post_json(
                f"http://127.0.0.1:{port}/api/click", {"x": 10, "y": 20}
            )
            code_keys, body_keys = _http_post_json(
                f"http://127.0.0.1:{port}/api/keys", {"keys": ["ctrl+s"]}
            )
            self.assertEqual(code_click, 403)
            self.assertFalse(body_click["ok"])
            self.assertEqual(code_keys, 403)
            self.assertFalse(body_keys["ok"])
            self.assertEqual(calls, [])
        finally:
            server.shutdown()
            server.server_close()

    def test_raw_input_routes_succeed_when_explicitly_enabled(self) -> None:
        ctrl, calls = self._make_controller()
        server = create_bridge_server(
            host="127.0.0.1",
            port=0,
            controller=ctrl,
            enable_debug_input=True,
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            code_click, body_click = _http_post_json(
                f"http://127.0.0.1:{port}/api/click", {"x": 100, "y": 200, "double": True}
            )
            code_keys, body_keys = _http_post_json(
                f"http://127.0.0.1:{port}/api/keys", {"keys": ["ctrl+s"]}
            )
            self.assertEqual(code_click, 200)
            self.assertTrue(body_click["ok"])
            self.assertEqual(code_keys, 200)
            self.assertTrue(body_keys["ok"])
            self.assertEqual(calls[0], ("click", 12345, 100, 200, "left", True))
            self.assertEqual(calls[1], ("keys", ["ctrl+s"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_inspect_tree_and_raw_keys_serialize_on_controller_lock(self) -> None:
        ctrl, _ = self._make_controller()
        events: list[str] = []
        entered = threading.Event()

        def slow_tree(hwnd):
            events.append("tree_start")
            entered.set()
            time.sleep(0.12)
            events.append("tree_end")
            return {}

        def record_keys(steps):
            events.append("keys")

        ctrl._tree_inspector = slow_tree
        ctrl._key_sequence_sender = record_keys

        t1 = threading.Thread(target=ctrl.inspect_tree)
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))
        t2 = threading.Thread(target=lambda: ctrl.send_raw_keys(["enter"]))
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertEqual(events, ["tree_start", "tree_end", "keys"])


class TestColdStartImportsNoCycle(unittest.TestCase):
    def test_core_modules_import_cleanly_in_isolation(self) -> None:
        src_dir = str(Path(__file__).resolve().parent.parent / "src")
        env = dict(os.environ)
        env["PYTHONPATH"] = src_dir
        modules = [
            "itpeasy.version.registry",
            "itpeasy.profiles.V1R7C03SPC2.adapter",
            "itpeasy.runtime.controller",
            "itpeasy.importers.workflow",
            "itpeasy.backend.file.codec",
            "itpeasy.backend.clipboard.compiler",
            "itpeasy.mcp_server.server",
            "itpeasy.bridge.server",
        ]
        for mod in modules:
            with self.subTest(module=mod):
                proc = subprocess.run(
                    [sys.executable, "-c", f"import {mod}"],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=15,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Failed cold import of {mod}: {proc.stderr}",
                )


if __name__ == "__main__":
    unittest.main()
