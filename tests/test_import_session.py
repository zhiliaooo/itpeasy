"""Tests for stateful, guided design-import sessions (`itp_import_session`)."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.app.import_session import handle_import_session
from itpeasy.backend.file.codec import (
    NativeSqliteCodec,
    discover_default_base_project,
    discover_vendor_dirs,
    has_sqlite_key,
)
from itpeasy.importers.session import (
    ARDOT_VISUAL_PROPERTIES,
    ImportSessionError,
    ImportSessionManager,
)
from itpeasy.mcp_server.server import MCPDispatcher, _tool_needs_desktop_bridge
from itpeasy.qt.datastream import parse_property_stream


def _has_real_bridge() -> bool:
    return bool(has_sqlite_key() and discover_vendor_dirs() and discover_default_base_project())


def _sample_ardot_tree(*, truncated: bool = True, with_style_ref: bool = True) -> dict[str, Any]:
    card_node: dict[str, Any] = {
        "id": "10:2",
        "name": "card_panel",
        "type": "FRAME",
        "x": "auto",
        "y": "auto",
        "width": "fill_container",
        "height": "hug_contents",
        "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
        "children": "..." if truncated else [
            {
                "id": "10:3",
                "name": "lbl_heading",
                "type": "TEXT",
                "characters": "产线总览",
                "fontSize": 20,
                "fontName": {"family": "Inter", "style": "Bold"},
                "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
            }
        ],
    }
    if with_style_ref:
        card_node["fillStyleId"] = "S:card_bg"
    return {
        "id": "10:1",
        "name": "主控画布",
        "type": "FRAME",
        "x": 0,
        "y": 0,
        "width": 1024,
        "height": 768,
        "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
        "children": [
            card_node,
            {
                "id": "10:4",
                "name": "btn_start [hmi:button]",
                "type": "FRAME",
                "x": 40,
                "y": 240,
                "width": 140,
                "height": 48,
                "fills": [{"type": "SOLID", "color": {"r": 0.0, "g": 0.47, "b": 0.83}, "opacity": 1.0}],
                "children": [
                    {
                        "id": "10:5",
                        "name": "btn_label",
                        "type": "TEXT",
                        "characters": "启动运行",
                        "fontSize": 15,
                        "fontName": {"family": "Inter", "style": "Bold"},
                        "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                    }
                ],
            },
        ],
    }


def _sample_ardot_subtree() -> dict[str, Any]:
    return {
        "id": "10:2",
        "name": "card_panel",
        "type": "FRAME",
        "children": [
            {
                "id": "10:3",
                "name": "lbl_heading",
                "type": "TEXT",
                "characters": "产线总览",
                "fontSize": 20,
                "fontName": {"family": "Inter", "style": "Bold"},
                "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
            }
        ],
    }


def _sample_ardot_layout() -> list[dict[str, Any]]:
    return [
        {"id": "10:1", "x": 0, "y": 0, "width": 1024, "height": 768},
        {"id": "10:2", "x": 24, "y": 24, "width": 460, "height": 180},
        {"id": "10:3", "x": 44, "y": 44, "width": 200, "height": 32},
        {"id": "10:4", "x": 40, "y": 240, "width": 140, "height": 48},
        {"id": "10:5", "x": 60, "y": 252, "width": 100, "height": 24},
    ]


def _sample_ardot_visual_props() -> list[dict[str, Any]]:
    return [
        {
            "id": "10:2",
            "cornerRadius": 10,
            "strokeWeight": 1,
            "strokes": [{"type": "SOLID", "color": {"r": 0.81, "g": 0.88, "b": 0.93}, "opacity": 1.0}],
            "opacity": 1.0,
        },
        {
            "id": "10:4",
            "cornerRadius": 8,
            "strokeWeight": 0,
            "opacity": 1.0,
        },
    ]


def _sample_ardot_styles() -> list[dict[str, Any]]:
    return [
        {
            "styleId": "S:card_bg",
            "name": "Surface/Card",
            "fills": [{"type": "SOLID", "color": "#FFFFFF", "opacity": 1.0}],
        }
    ]


class TestImportSessionStateMachine(unittest.TestCase):
    def test_ardot_guided_loop_with_truncation_and_styles(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))

            # Step 0: start auto-extracts URL-encoded node_id
            s0 = mgr.start(
                source="ardot",
                file_url="https://ardot.tencent.com/file/693499159567438?node_id=10%3A1",
                canvas="1024x768",
            )
            self.assertTrue(s0["ok"])
            self.assertEqual(s0["node_id"], "10:1")
            self.assertFalse(s0["ready_to_compile"])
            self.assertEqual(s0["next_required_call"]["step"], "fetch_tree")
            self.assertEqual(s0["next_required_call"]["tool"], "batch_read")
            self.assertEqual(s0["next_required_call"]["arguments"]["nodeIds"], ["10:1"])
            self.assertEqual(s0["next_required_call"]["arguments"]["readDepth"], -1)
            sid = s0["session_id"]

            # Premature compile MUST be blocked by completeness gate
            blocked = mgr.compile(sid)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "INCOMPLETE_SESSION")
            self.assertEqual(blocked["next_required_call"]["step"], "fetch_tree")

            # Step 1: submit truncated tree -> next call asks for truncated node 10:2
            s1 = mgr.submit(sid, "tree", data=_sample_ardot_tree(truncated=True, with_style_ref=True))
            self.assertFalse(s1["ready_to_compile"])
            self.assertEqual(s1["pending_truncated_ids"], ["10:2"])
            self.assertEqual(s1["referenced_style_ids"], ["S:card_bg"])
            self.assertEqual(s1["next_required_call"]["step"], "fetch_truncated_subtrees")
            self.assertEqual(s1["next_required_call"]["arguments"]["nodeIds"], ["10:2"])

            # Premature compile still blocked due to pending_truncated_ids
            blocked2 = mgr.compile(sid)
            self.assertFalse(blocked2["ok"])
            self.assertEqual(blocked2["error_code"], "INCOMPLETE_SESSION")

            # Step 2: submit subtree -> resolves 10:2, next asks for capture_layout
            s2 = mgr.submit(sid, "subtree", data=_sample_ardot_subtree())
            self.assertEqual(s2["pending_truncated_ids"], [])
            self.assertEqual(s2["next_required_call"]["step"], "fetch_layout")
            self.assertEqual(s2["next_required_call"]["tool"], "capture_layout")
            self.assertEqual(s2["next_required_call"]["arguments"]["parentId"], "10:1")
            self.assertFalse(s2["next_required_call"]["arguments"]["problemsOnly"])

            # Invalid empty layout is rejected cleanly
            with self.assertRaises(ImportSessionError):
                mgr.submit(sid, "layout", data={"empty": True})

            # Step 3: submit layout -> next asks for visual_props
            s3 = mgr.submit(sid, "layout", data=_sample_ardot_layout())
            self.assertEqual(s3["diagnostics"]["layout_boxes"], 5)
            self.assertEqual(s3["next_required_call"]["step"], "fetch_visual_props")
            self.assertEqual(
                s3["next_required_call"]["arguments"]["properties"],
                list(ARDOT_VISUAL_PROPERTIES),
            )

            # Step 4: submit visual_props -> next asks for fetch_styles (because S:card_bg was referenced)
            s4 = mgr.submit(sid, "visual_props", data=_sample_ardot_visual_props())
            self.assertEqual(s4["next_required_call"]["step"], "fetch_styles")
            self.assertEqual(s4["next_required_call"]["tool"], "fetch_styles")
            self.assertEqual(s4["next_required_call"]["arguments"]["styleIds"], ["S:card_bg"])

            # Step 5: submit styles -> ready_to_compile == True!
            s5 = mgr.submit(sid, "styles", data=_sample_ardot_styles())
            self.assertTrue(s5["ready_to_compile"])
            self.assertIsNone(s5["next_required_call"])
            self.assertEqual(s5["compile_hint"]["arguments"]["action"], "compile")

            # Step 6: compile -> produces validated spec.json on disk
            comp = mgr.compile(sid)
            self.assertTrue(comp["ok"], comp.get("error"))
            self.assertIsNotNone(comp["spec_path"])
            self.assertTrue(Path(comp["spec_path"]).is_file())
            self.assertEqual(comp["fidelity"]["nodes_missing_box"], 0)
            widgets = comp["spec_dict"]["widgets"]
            texts = [w.get("text") for w in widgets]
            self.assertIn("产线总览", texts)
            self.assertIn("启动运行", texts)
            card = next(w for w in widgets if w["type"] == "card")
            self.assertEqual(card["border_radius"], 10)
            self.assertEqual(card["x"], 24.0)
            self.assertEqual(card["width"], 460.0)

    def test_skips_fetch_styles_when_no_style_ids_referenced(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_nostyle_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = mgr.start(
                source="ardot",
                file_url="https://ardot.tencent.com/file/123?node_id=10%3A1",
            )["session_id"]
            mgr.submit(sid, "tree", data=_sample_ardot_tree(truncated=False, with_style_ref=False))
            mgr.submit(sid, "layout", data=_sample_ardot_layout())
            s4 = mgr.submit(sid, "visual_props", data=_sample_ardot_visual_props())
            self.assertTrue(s4["ready_to_compile"])
            self.assertIsNone(s4["next_required_call"])

    def test_auto_downloads_http_jsonl_url_and_summary_wrapper(self) -> None:
        tree_jsonl = json.dumps(_sample_ardot_tree(truncated=True, with_style_ref=False), ensure_ascii=False)
        layout_jsonl = "\n".join(json.dumps(item, ensure_ascii=False) for item in _sample_ardot_layout())
        routes = {
            "/tree.jsonl": tree_jsonl.encode("utf-8"),
            "/layout.jsonl": layout_jsonl.encode("utf-8"),
        }

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                body = routes.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_http_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = mgr.start(
                source="ardot",
                file_url="https://ardot.tencent.com/file/999?node_id=10%3A1",
            )["session_id"]

            # Submit Ardot large-result summary wrapper containing JSONL download URL + omitted list
            s1 = mgr.submit(
                sid,
                "tree",
                data={
                    "summary": "Large result uploaded to JSONL",
                    "url": f"http://127.0.0.1:{port}/tree.jsonl",
                    "omitted": ["10:2"],
                },
            )
            self.assertEqual(s1["diagnostics"]["downloaded_from_url"], f"http://127.0.0.1:{port}/tree.jsonl")
            self.assertEqual(s1["pending_truncated_ids"], ["10:2"])

            mgr.submit(sid, "subtree", data=_sample_ardot_subtree())

            # Submit layout via direct `url` parameter
            s3 = mgr.submit(sid, "layout", url=f"http://127.0.0.1:{port}/layout.jsonl")
            self.assertEqual(s3["diagnostics"]["layout_boxes"], 5)
            self.assertEqual(s3["diagnostics"]["downloaded_from_url"], f"http://127.0.0.1:{port}/layout.jsonl")

            mgr.submit(sid, "visual_props", data=_sample_ardot_visual_props())
            comp = mgr.compile(sid)
            self.assertTrue(comp["ok"], comp.get("error"))
            self.assertEqual(comp["fidelity"]["nodes_missing_box"], 0)

    def test_page_root_expands_into_multi_container_layout_queue(self) -> None:
        """Ardot capture_layout rejects PAGE nodes; adapter must queue visible child containers."""
        page_tree = {
            "id": "0:1",
            "name": "Page 1",
            "type": "PAGE",
            "children": [
                {
                    "id": "2:1",
                    "name": "主框架组件 · 1024×768",
                    "type": "INSTANCE",
                    "x": 0,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "2:1;3:1",
                            "name": "页名文字",
                            "type": "TEXT",
                            "characters": "生产操作",
                            "fontSize": 22,
                            "fontName": {"family": "Inter", "style": "Bold"},
                            "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
                        }
                    ],
                },
                {
                    "id": "2:2",
                    "name": "内容区",
                    "type": "FRAME",
                    "x": 0,
                    "y": 80,
                    "width": 1024,
                    "height": 600,
                    "children": [
                        {
                            "id": "2:3",
                            "name": "启动按钮",
                            "type": "FRAME",
                            "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.5}, "opacity": 1.0}],
                            "children": [
                                {
                                    "id": "2:4",
                                    "name": "按钮文字",
                                    "type": "TEXT",
                                    "characters": "一键使能",
                                    "fontSize": 16,
                                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                                }
                            ],
                        }
                    ],
                },
            ],
        }
        layout_2_1 = {
            "success": True,
            "data": [
                {
                    "id": "2:1",
                    "type": "INSTANCE",
                    "bounds": {"x": 0, "y": 0, "width": 1024, "height": 768},
                    "children": [
                        {"id": "2:1;3:1", "type": "TEXT", "bounds": {"x": 450, "y": 16, "width": 124, "height": 34}},
                    ],
                }
            ],
        }
        layout_2_2 = {
            "success": True,
            "data": [
                {
                    "id": "2:2",
                    "type": "FRAME",
                    "bounds": {"x": 0, "y": 80, "width": 1024, "height": 600},
                    "children": [
                        {
                            "id": "2:3",
                            "type": "FRAME",
                            "bounds": {"x": 40, "y": 140, "width": 200, "height": 52},
                            "children": [
                                {"id": "2:4", "type": "TEXT", "bounds": {"x": 100, "y": 154, "width": 80, "height": 24}},
                            ],
                        }
                    ],
                }
            ],
        }
        vprops = [
            {"id": "2:3", "cornerRadius": 8},
        ]

        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_page_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = mgr.start(
                source="ardot",
                file_url="https://ardot.tencent.com/file/751?node_id=0%3A1",
                canvas="1024x768",
            )["session_id"]

            s1 = mgr.submit(sid, "tree", data=page_tree)
            self.assertEqual(s1["pending_layout_ids"], ["2:1", "2:2"])
            self.assertEqual(s1["next_required_call"]["step"], "fetch_layout")
            self.assertEqual(s1["next_required_call"]["arguments"]["parentId"], "2:1")

            # Submitting first container shrinks pending_layout_ids to ["2:2"]
            s2 = mgr.submit(sid, "layout", data=layout_2_1)
            self.assertEqual(s2["pending_layout_ids"], ["2:2"])
            self.assertEqual(s2["next_required_call"]["arguments"]["parentId"], "2:2")

            # Premature compile while 2:2 layout is still pending must be rejected
            blocked = mgr.compile(sid)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "INCOMPLETE_SESSION")
            self.assertEqual(blocked["next_required_call"]["arguments"]["parentId"], "2:2")

            # Submitting second container clears pending_layout_ids and advances to visual_props
            s3 = mgr.submit(sid, "layout", data=layout_2_2)
            self.assertEqual(s3["pending_layout_ids"], [])
            self.assertEqual(s3["next_required_call"]["step"], "fetch_visual_props")

            s4 = mgr.submit(sid, "visual_props", data=vprops)
            self.assertTrue(s4["ready_to_compile"])

            comp = mgr.compile(sid)
            self.assertTrue(comp["ok"], comp.get("error"))
            self.assertEqual(comp["fidelity"]["nodes_missing_box"], 0)
            spec = comp["spec_dict"]
            widgets = spec["widgets"]
            texts = [w.get("text") for w in widgets if w.get("text")]
            self.assertIn("生产操作", texts)
            self.assertIn("一键使能", texts)


class TestImportSessionMcpAndAppIntegration(unittest.TestCase):
    def test_mcp_tool_registered_and_routing_policy(self) -> None:
        mcp = MCPDispatcher()
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert resp is not None
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertIn("itp_import_session", names)

        self.assertFalse(_tool_needs_desktop_bridge("itp_import_session", {"action": "start"}))
        self.assertFalse(_tool_needs_desktop_bridge("itp_import_session", {"action": "submit"}))
        self.assertFalse(
            _tool_needs_desktop_bridge("itp_import_session", {"action": "compile", "auto_apply": False})
        )
        self.assertTrue(
            _tool_needs_desktop_bridge("itp_import_session", {"action": "compile", "auto_apply": True})
        )

    def test_app_handler_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_app_") as tmp:
            sdir = Path(tmp) / "sessions"
            r0 = handle_import_session(
                {
                    "action": "start",
                    "source": "ardot",
                    "file_url": "https://ardot.tencent.com/file/42?node_id=10%3A1",
                },
                sessions_dir=sdir,
            )
            sid = r0["session_id"]
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "tree", "data": _sample_ardot_tree(truncated=False, with_style_ref=False)},
                sessions_dir=sdir,
            )
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "layout", "data": _sample_ardot_layout()},
                sessions_dir=sdir,
            )
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "visual_props", "data": _sample_ardot_visual_props()},
                sessions_dir=sdir,
            )
            st = handle_import_session({"action": "status", "session_id": sid}, sessions_dir=sdir)
            self.assertTrue(st["ready_to_compile"])
            comp = handle_import_session({"action": "compile", "session_id": sid}, sessions_dir=sdir)
            self.assertTrue(comp["ok"])
            self.assertIn("spec_dict", comp)

    @unittest.skipUnless(_has_real_bridge(), "Real 32-bit ITP sqlite3.dll bridge not available")
    def test_compile_directly_rebuilds_encrypted_hmiproj(self) -> None:
        base = discover_default_base_project()
        assert base is not None
        codec = NativeSqliteCodec()
        with tempfile.TemporaryDirectory(prefix="itpeasy_impsess_e2e_") as tmp:
            sdir = Path(tmp) / "sessions"
            out_dir = Path(tmp) / "hmiproj_out"
            sid = handle_import_session(
                {
                    "action": "start",
                    "source": "ardot",
                    "file_url": "https://ardot.tencent.com/file/42?node_id=10%3A1",
                    "canvas": "1024x768",
                    "project_name": "ArdotDirectDemo",
                },
                sessions_dir=sdir,
            )["session_id"]
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "tree", "data": _sample_ardot_tree(truncated=False, with_style_ref=False)},
                sessions_dir=sdir,
            )
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "layout", "data": _sample_ardot_layout()},
                sessions_dir=sdir,
            )
            handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "visual_props", "data": _sample_ardot_visual_props()},
                sessions_dir=sdir,
            )
            comp = handle_import_session(
                {
                    "action": "compile",
                    "session_id": sid,
                    "out_hmiproj_dir": str(out_dir),
                    "base_project": str(base),
                },
                sessions_dir=sdir,
                codec=codec,
            )
            self.assertTrue(comp["ok"], comp.get("error"))
            # Raw spec_dict omitted by default when out_hmiproj_dir is set (keeps weak-model context clean)
            self.assertNotIn("spec_dict", comp)
            self.assertTrue(Path(comp["project_spec_path"]).is_file())
            rb = comp["rebuild_result"]
            self.assertTrue(rb["ok"])
            out_proj = Path(rb["out_project"])
            self.assertTrue(out_proj.is_file())

            with codec.open_working_db(out_proj, write=False) as con:
                meta_blob = con.execute('SELECT Data FROM "ScreenList" WHERE Id = -1').fetchone()[0]
                meta_props = {p.key: p.value for p in parse_property_stream(meta_blob)}
                self.assertEqual(meta_props["ScreenSize"], (1024, 768))
                self.assertEqual(meta_props["DeviceType"], 10)
                # Widget texts must be synced to i18n (ScreenScene) so non-start
                # screens render text after silent F5 compile in HMISimulator.
                i18n_texts = {
                    row[0]
                    for row in con.execute(
                        "SELECT i18n_2 FROM i18n WHERE ClassName='ScreenScene' AND propName='text'"
                    ).fetchall()
                }
                self.assertIn("产线总览", i18n_texts)
                self.assertIn("启动运行", i18n_texts)

    @unittest.skipUnless(_has_real_bridge(), "Real 32-bit ITP sqlite3.dll bridge not available")
    def test_multiscreen_rebuild_syncs_widget_i18n_across_all_screens(self) -> None:
        from itpeasy.app.file_ops import rebuild_hmiproj_spec

        base = discover_default_base_project()
        assert base is not None
        codec = NativeSqliteCodec()
        spec = {
            "project_name": "MultiI18n",
            "canvas": {"width": 1024, "height": 768},
            "start_screen": "主画面",
            "screens": [
                {
                    "screen_name": "主画面",
                    "screen_key": "main",
                    "bg_color": "#F0F4F8",
                    "widgets": [
                        {"type": "text", "name": "t1", "x": 40, "y": 40, "width": 200, "height": 40, "text": "第一页标题"},
                        {"type": "button", "name": "b1", "x": 40, "y": 100, "width": 140, "height": 48, "text": "去参数页", "navigate_to": "params"},
                    ],
                },
                {
                    "screen_name": "参数页",
                    "screen_key": "params",
                    "bg_color": "#F0F4F8",
                    "widgets": [
                        {"type": "text", "name": "t2", "x": 40, "y": 40, "width": 200, "height": 40, "text": "第二页参数标题"},
                        {"type": "button", "name": "b2", "x": 40, "y": 100, "width": 140, "height": 48, "text": "返回主画面", "navigate_to": "main"},
                        {"type": "number_field", "name": "nf2", "x": 40, "y": 170, "width": 120, "height": 40, "decimals": 1},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory(prefix="itpeasy_multi_i18n_") as tmp:
            out_dir = Path(tmp) / "out"
            res = rebuild_hmiproj_spec(spec=spec, out_dir=out_dir, base_project=base, codec=codec)
            self.assertTrue(res["ok"], res)
            out_proj = Path(res["out_project"])
            with codec.open_working_db(out_proj, write=False) as con:
                rows = con.execute(
                    "SELECT s.ScreenId, i.propName, i.i18n_2 "
                    "FROM i18n i JOIN Screen s ON CAST(i.RefId AS INTEGER)=s.Id "
                    "WHERE i.ClassName='ScreenScene'"
                ).fetchall()
                by_screen: dict[int, set[str]] = {}
                for sid, prop, txt in rows:
                    if prop == "text" and txt:
                        by_screen.setdefault(int(sid), set()).add(str(txt))
                self.assertIn("第一页标题", by_screen.get(1, set()))
                self.assertIn("去参数页", by_screen.get(1, set()))
                self.assertIn("第二页参数标题", by_screen.get(2, set()))
                self.assertIn("返回主画面", by_screen.get(2, set()))


if __name__ == "__main__":
    unittest.main()
