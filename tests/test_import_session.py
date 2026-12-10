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


def _page_frame(
    node_id: str,
    name: str,
    width: int,
    height: int,
    texts: list[str],
    *,
    x: int = 0,
    y: int = 0,
) -> dict[str, Any]:
    """Build one Ardot page ``FRAME`` with plain text children."""
    return {
        "id": node_id,
        "name": name,
        "type": "FRAME",
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
        "children": [
            {
                "id": f"{node_id};t{idx}",
                "name": f"text_{idx}",
                "type": "TEXT",
                "x": 40,
                "y": 40 + idx * 40,
                "width": 200,
                "height": 32,
                "characters": text,
                "fontSize": 16,
                "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
            }
            for idx, text in enumerate(texts)
        ],
    }


def _page_tree(page_frames: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": "0:0",
        "name": "整份设计文件",
        "type": "PAGE",
        "children": page_frames,
    }


class TestPageSelectionGate(unittest.TestCase):
    """Multi-page Ardot roots must ask the user to pick one page before importing."""

    @staticmethod
    def _multi_page_tree() -> dict[str, Any]:
        # Real Ardot files lay pages out side by side, so their boxes never overlap.
        return _page_tree(
            [
                _page_frame("3:809", "主画面", 1024, 768, ["产线总览"], x=0, y=0),
                _page_frame("3:900", "参数页", 800, 480, ["参数设置", "报警记录"], x=1200, y=0),
            ]
        )

    @staticmethod
    def _start(mgr: ImportSessionManager, node_id: str = "0%3A0") -> str:
        return mgr.start(
            source="ardot",
            file_url=f"https://ardot.tencent.com/file/693499159567438?node_id={node_id}",
            canvas="1024x768",
        )["session_id"]

    def test_multi_page_root_requires_page_selection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_pagegate_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start(mgr)

            gate = mgr.submit(sid, "tree", data=self._multi_page_tree())

            self.assertFalse(gate["ok"])
            self.assertTrue(gate["needs_user_input"])
            self.assertEqual(gate["error_code"], "PAGE_SELECTION_REQUIRED")
            self.assertEqual(gate["tree_root"], {"id": "0:0", "name": "整份设计文件", "type": "PAGE"})
            self.assertEqual(
                gate["page_candidates"],
                [
                    {"id": "3:809", "name": "主画面", "width": 1024.0, "height": 768.0, "child_count": 1},
                    {"id": "3:900", "name": "参数页", "width": 800.0, "height": 480.0, "child_count": 2},
                ],
            )
            self.assertIn("确认", gate["question"])
            self.assertIn("visible page container", gate["error"])

            answer = gate["how_to_answer"]
            self.assertEqual(answer["tool"], "itp_import_session")
            self.assertEqual(
                answer["arguments"],
                {
                    "action": "start",
                    "source": "ardot",
                    "file_url": "https://ardot.tencent.com/file/693499159567438?node_id=0%3A0",
                    "node_id": "<page_frame_id>",
                    "canvas": "1024x768",
                },
            )
            self.assertTrue(Path(gate["staged_tree_path"]).is_file())

            # The full-file tree must NOT register as the session 'tree' artifact.
            status = mgr.status(sid)
            self.assertNotIn("tree", status["collected_artifacts"])
            self.assertFalse(status["ready_to_compile"])
            self.assertTrue(any(item.startswith("tree") for item in status["missing_requirements"]))

    def test_multi_page_tree_keeps_compile_blocked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_pagegate_compile_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start(mgr)
            mgr.submit(sid, "tree", data=self._multi_page_tree())

            blocked = mgr.compile(sid)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "INCOMPLETE_SESSION")
            self.assertFalse(blocked["ready_to_compile"])
            self.assertEqual(blocked["next_required_call"]["step"], "fetch_tree")

    def test_target_page_node_id_imports_normally(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_pagegate_target_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start(mgr, node_id="3%3A809")
            page = _page_frame("3:809", "主画面", 1024, 768, ["产线总览"])

            submitted = mgr.submit(sid, "tree", data=page)
            self.assertTrue(submitted["ok"])
            self.assertNotEqual(submitted.get("error_code"), "PAGE_SELECTION_REQUIRED")
            self.assertEqual(submitted["submitted"], "tree")

            layout = [
                {"id": "3:809", "x": 0, "y": 0, "width": 1024, "height": 768},
                {"id": "3:809;t0", "x": 40, "y": 40, "width": 200, "height": 32},
            ]
            mgr.submit(sid, "layout", data=layout)
            ready = mgr.submit(sid, "visual_props", data=[])
            self.assertTrue(ready["ready_to_compile"])

            compiled = mgr.compile(sid, accept_defaults=True)
            self.assertTrue(compiled["ok"], compiled.get("error"))

    def test_single_page_page_root_does_not_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_pagegate_single_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start(mgr)
            single = _page_tree([_page_frame("3:809", "主画面", 1024, 768, ["产线总览"])])

            submitted = mgr.submit(sid, "tree", data=single)
            self.assertTrue(submitted["ok"])
            self.assertNotEqual(submitted.get("error_code"), "PAGE_SELECTION_REQUIRED")
            self.assertEqual(submitted["pending_layout_ids"], ["3:809"])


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
                    "_text": f"Large result uploaded: http://127.0.0.1:{port}/tree.jsonl",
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


def _make_synthetic_hmi_png(path: Path, width: int, height: int) -> Path:
    """Create a deterministic synthetic HMI PNG using pure-stdlib PNG writer."""
    from itpeasy.importers.image_blueprint import _write_png_stdlib

    buf = bytearray(width * height * 3)

    def fill_rect(x0: int, y0: int, w: int, h: int, rgb: tuple[int, int, int]) -> None:
        r, g, b = rgb
        x1 = min(width, max(0, x0 + w))
        y1 = min(height, max(0, y0 + h))
        xs = max(0, x0)
        ys = max(0, y0)
        row_bytes = bytes([r, g, b]) * max(0, x1 - xs)
        if not row_bytes:
            return
        for y in range(ys, y1):
            off = (y * width + xs) * 3
            buf[off : off + len(row_bytes)] = row_bytes

    fill_rect(0, 0, width, height, (240, 242, 245))
    fill_rect(0, 0, width, 64, (0, 165, 170))
    fill_rect(20, 12, 40, 40, (255, 136, 0))
    fill_rect(16, 80, width - 32, height - 168, (255, 255, 255))
    fill_rect(40, 120, 200, 48, (255, 243, 196))
    fill_rect(0, height - 72, width, 72, (255, 255, 255))
    fill_rect(0, height - 72, 200, 72, (0, 165, 170))

    _write_png_stdlib(path, width, height, bytes(buf))
    return path


class ImageImportSessionTests(unittest.TestCase):
    def test_image_canvas_gate_requires_user_confirmation_for_nonstandard_size(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_synthetic_hmi_png(root / "photo_1200x900.png", 1200, 900)
            sdir = root / "sessions"

            gate = handle_import_session(
                {"action": "start", "source": "image", "image_path": str(img)},
                sessions_dir=sdir,
            )
            self.assertFalse(gate["ok"])
            self.assertTrue(gate["needs_user_input"])
            self.assertEqual(gate["error_code"], "CANVAS_SIZE_REQUIRED")
            self.assertEqual(gate["source_image_size"], [1200, 900])
            self.assertIn("1024x768", gate["suggested_canvases"])

            # Explicit dict canvas unlocks session start cleanly
            started = handle_import_session(
                {
                    "action": "start",
                    "source": "image",
                    "image_path": str(img),
                    "canvas": {"width": 1024, "height": 768},
                },
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            self.assertEqual(started["canvas"], {"width": 1024.0, "height": 768.0})
            self.assertEqual(started["canvas_source"], "explicit")
            self.assertTrue(Path(started["annotated_ruler_path"]).is_file())
            bp = started["layout_blueprint"]
            self.assertTrue(bp["horizontal_bands"])
            self.assertTrue(bp["palette"])

    def test_image_exact_standard_canvas_auto_proceeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_synthetic_hmi_png(root / "std_800x480.png", 800, 480)
            sdir = root / "sessions"

            started = handle_import_session(
                {"action": "start", "source": "image", "image_path": str(img)},
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            self.assertEqual(started["canvas"], {"width": 800.0, "height": 480.0})
            self.assertEqual(started["canvas_source"], "exact_image_match")
            self.assertFalse(started["ready_to_compile"])
            self.assertEqual(started["next_required_call"]["artifact"], "html")

    def test_image_crops_diff_gate_and_compile_end_to_end(self) -> None:
        from itpeasy.importers.dom_collector import find_browser_executable

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_synthetic_hmi_png(root / "hmi_1024x768.png", 1024, 768)
            sdir = root / "sessions"

            started = handle_import_session(
                {
                    "action": "start",
                    "source": "image",
                    "image_path": str(img),
                    "canvas": "1024x768",
                },
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            sid = started["session_id"]

            # Step 2: Crop logo icon into assets/brand_logo.png
            crop_res = handle_import_session(
                {
                    "action": "submit",
                    "session_id": sid,
                    "artifact": "crops",
                    "data": [{"name": "brand_logo", "x": 20, "y": 12, "width": 40, "height": 40}],
                },
                sessions_dir=sdir,
            )
            self.assertTrue(crop_res["ok"])
            cropped = crop_res["cropped_assets"]
            self.assertEqual(len(cropped), 1)
            self.assertEqual(cropped[0]["html_src"], "assets/brand_logo.png")
            self.assertTrue(Path(cropped[0]["abs_path"]).is_file())

            # Step 3a: Submit intentionally wrong dark HTML -> blocked by pixel diff gate
            if find_browser_executable() is not None:
                bad_html = (
                    "<!doctype html><html><body style='margin:0;width:1024px;height:768px;"
                    "background:#111111;'></body></html>"
                )
                bad_res = handle_import_session(
                    {"action": "submit", "session_id": sid, "artifact": "html", "data": bad_html},
                    sessions_dir=sdir,
                )
                self.assertTrue(bad_res["ok"])
                self.assertFalse(bad_res["diagnostics"]["diff_passed"])
                self.assertFalse(bad_res["ready_to_compile"])
                self.assertTrue(Path(bad_res["diff_image_path"]).is_file())
                self.assertTrue(bad_res["diagnostics"]["worst_regions"])

                # Premature compile MUST be blocked
                blocked = handle_import_session(
                    {"action": "compile", "session_id": sid},
                    sessions_dir=sdir,
                )
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["error_code"], "INCOMPLETE_SESSION")

            # Step 3b: Submit aligned HTML referencing cropped <img src="assets/brand_logo.png">
            good_html = """<!doctype html>
<html><head><meta charset="utf-8"><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { width: 1024px; height: 768px; background: #F0F2F5; position: relative; overflow: hidden; }
.topbar { position: absolute; left: 0; top: 0; width: 1024px; height: 64px; background: #00A5AA; }
.logo { position: absolute; left: 20px; top: 12px; width: 40px; height: 40px; display: block; }
.card { position: absolute; left: 16px; top: 80px; width: 992px; height: 600px; background: #FFFFFF; }
.badge { position: absolute; left: 40px; top: 120px; width: 200px; height: 48px; background: #FFF3C4; }
.nav { position: absolute; left: 0; top: 696px; width: 1024px; height: 72px; background: #FFFFFF; }
.tab1 { position: absolute; left: 0; top: 696px; width: 200px; height: 72px; background: #00A5AA; border: none; }
</style></head><body>
<div class="topbar"></div>
<img class="logo" src="assets/brand_logo.png" alt="logo">
<div class="card"></div>
<div class="badge"></div>
<div class="nav"></div>
<button class="tab1"></button>
</body></html>"""
            ok_res = handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "html", "data": good_html},
                sessions_dir=sdir,
            )
            self.assertTrue(ok_res["ok"])
            self.assertTrue(ok_res["diagnostics"]["diff_passed"])
            self.assertTrue(ok_res["ready_to_compile"])
            if ok_res["diagnostics"]["diff_ratio"] is not None:
                self.assertLess(ok_res["diagnostics"]["diff_ratio"], 0.05)

            # Step 4: Compile (and rebuild .hmiproj when local bridge is ready)
            compile_args: dict[str, Any] = {
                "action": "compile",
                "session_id": sid,
                "include_spec": True,
            }
            out_proj_dir = root / "out_hmiproj"
            if _has_real_bridge():
                compile_args["out_hmiproj_dir"] = str(out_proj_dir)
                compile_args["force"] = True

            compile_args["accept_defaults"] = True
            comp = handle_import_session(compile_args, sessions_dir=sdir)
            self.assertTrue(comp["ok"], comp)
            spec = comp["spec_dict"]
            widgets = spec.get("widgets") or []
            gv = [w for w in widgets if w.get("type") == "graphics_view"]
            self.assertEqual(len(gv), 1)
            self.assertTrue(str(gv[0]["extra"]["pixmapName"]).endswith("brand_logo.png"))

            if _has_real_bridge():
                self.assertTrue(comp["rebuild_result"]["ok"])
                self.assertTrue((out_proj_dir / "images" / "brand_logo.png").is_file())

    def test_mcp_dispatcher_inlines_ruler_image(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img = _make_synthetic_hmi_png(root / "std_800x480.png", 800, 480)
            dispatcher = MCPDispatcher()
            resp = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 77,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_import_session",
                        "arguments": {
                            "action": "start",
                            "source": "image",
                            "image_path": str(img),
                        },
                    },
                }
            )
            self.assertIsNotNone(resp)
            content = resp["result"]["content"]
            types = [c.get("type") for c in content]
            self.assertIn("text", types)
            self.assertIn("image", types)
            payload = json.loads(content[0]["text"])
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["canvas"], {"width": 800.0, "height": 480.0})

    def test_dark_scada_sidebar_dashboard_panel_regions_and_numeric_inputs(self) -> None:
        from itpeasy.importers.image_blueprint import _write_png_stdlib

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            w, h = 1280, 800
            buf = bytearray(w * h * 3)

            def fill(x0: int, y0: int, rw: int, rh: int, rgb: tuple[int, int, int]) -> None:
                r, g, b = rgb
                row_b = bytes([r, g, b]) * rw
                for y in range(y0, y0 + rh):
                    off = (y * w + x0) * 3
                    buf[off : off + len(row_b)] = row_b

            # Dark SCADA canvas #0F172A + topbar #111827 + left sidebar #1E293B
            fill(0, 0, w, h, (15, 23, 42))
            fill(0, 0, w, 60, (17, 24, 39))
            fill(0, 60, 220, h - 60, (30, 41, 59))
            # Active sidebar nav pill (#0EA5E9)
            fill(16, 100, 188, 46, (14, 165, 233))
            # Right main area: 2 stacked rows of KPI cards (#1E293B) with bright accents
            fill(244, 84, 496, 320, (30, 41, 59))
            fill(760, 84, 496, 320, (30, 41, 59))
            fill(268, 120, 180, 40, (16, 185, 129))  # green status pill
            fill(244, 428, 1012, 348, (30, 41, 59))
            fill(268, 460, 200, 44, (245, 158, 11))  # amber KPI badge

            img = _write_png_stdlib(root / "dark_scada_1280x800.png", w, h, bytes(buf))
            sdir = root / "sessions"
            started = handle_import_session(
                {"action": "start", "source": "image", "image_path": str(img)},
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            self.assertEqual(started["canvas"], {"width": 1280.0, "height": 800.0})
            bp = started["layout_blueprint"]

            # Panel-aware segmentation MUST detect left_sidebar + right dashboard panel(s) with sub_bands
            panels = bp["panel_regions"]
            self.assertGreaterEqual(len(panels), 2)
            roles = [p["role_hint"] for p in panels]
            self.assertIn("left_sidebar", roles)
            right_panels = [p for p in panels if p["role_hint"] != "left_sidebar"]
            self.assertTrue(any(len(p["sub_bands"]) >= 2 for p in right_panels))

            # Local backdrop box detector must find sidebar active pill & badges without bleeding
            boxes = bp["detected_boxes"]
            self.assertTrue(any(b["x"] < 40 and 80 <= b["y"] <= 130 for b in boxes))
            self.assertTrue(any(b["x"] >= 240 and 440 <= b["y"] <= 480 for b in boxes))

            # Verify pure numeric <input> becomes number_field while text <input> stays string_field
            html = """<!doctype html>
<html><head><meta charset="utf-8"><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { width: 1280px; height: 800px; background: #0F172A; position: relative; overflow: hidden; font-family: sans-serif; }
.top { position: absolute; left: 0; top: 0; width: 1280px; height: 60px; background: #111827; }
.side { position: absolute; left: 0; top: 60px; width: 220px; height: 740px; background: #1E293B; }
.nav1 { position: absolute; left: 16px; top: 100px; width: 188px; height: 46px; background: #0EA5E9; color: #FFFFFF; border: none; border-radius: 8px; }
.c1 { position: absolute; left: 244px; top: 84px; width: 496px; height: 320px; background: #1E293B; }
.c2 { position: absolute; left: 760px; top: 84px; width: 496px; height: 320px; background: #1E293B; }
.p1 { position: absolute; left: 268px; top: 120px; width: 180px; height: 40px; background: #10B981; }
.c3 { position: absolute; left: 244px; top: 428px; width: 1012px; height: 348px; background: #1E293B; }
.p2 { position: absolute; left: 268px; top: 460px; width: 200px; height: 44px; background: #F59E0B; }
.num1 { position: absolute; left: 780px; top: 120px; width: 120px; height: 36px; background: #0F172A; color: #FFFFFF; border: 1px solid #334155; text-align: center; }
.num2 { position: absolute; left: 920px; top: 120px; width: 120px; height: 36px; background: #0F172A; color: #FFFFFF; border: 1px solid #334155; text-align: center; }
.str1 { position: absolute; left: 780px; top: 180px; width: 160px; height: 36px; background: #0F172A; color: #FFFFFF; border: 1px solid #334155; text-align: left; }
</style></head><body>
<div class="top"></div><div class="side"></div>
<button class="nav1">运行总览</button>
<div class="c1"></div><div class="c2"></div><div class="p1"></div>
<div class="c3"></div><div class="p2"></div>
<input class="num1" value="320.5">
<input class="num2" value="280">
<input class="str1" value="配方A01">
</body></html>"""
            sid = started["session_id"]
            sub = handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "html", "data": html},
                sessions_dir=sdir,
            )
            self.assertTrue(sub["ok"])
            self.assertTrue(sub["diagnostics"]["diff_passed"])
            comp = handle_import_session(
                {"action": "compile", "session_id": sid, "include_spec": True, "accept_defaults": True},
                sessions_dir=sdir,
            )
            self.assertTrue(comp["ok"], comp)
            widgets = comp["spec_dict"]["widgets"]
            nums = [w for w in widgets if w["type"] == "number_field"]
            strs = [w for w in widgets if w["type"] == "string_field"]
            self.assertEqual(len(nums), 2)
            self.assertEqual(sorted(w["text"] for w in nums), ["280", "320.5"])
            self.assertEqual(len(strs), 1)
            self.assertEqual(strs[0]["text"], "配方A01")

    def test_aspect_mismatch_contain_and_outer_letterbox_trim(self) -> None:
        from itpeasy.importers.image_blueprint import _write_png_stdlib

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1280x720 (16:9) HMI wrapped in 60px pure-black top & bottom letterbox bars -> 1280x840
            w, h = 1280, 840
            buf = bytearray(w * h * 3)  # all black (0,0,0)

            def fill(x0: int, y0: int, rw: int, rh: int, rgb: tuple[int, int, int]) -> None:
                r, g, b = rgb
                row_b = bytes([r, g, b]) * rw
                for y in range(y0, y0 + rh):
                    off = (y * w + x0) * 3
                    buf[off : off + len(row_b)] = row_b

            # Actual 16:9 HMI sits at y=60..780 (h=720)
            fill(0, 60, 1280, 720, (240, 244, 248))
            fill(0, 60, 1280, 64, (14, 116, 144))
            fill(40, 150, 500, 480, (255, 255, 255))
            fill(580, 150, 660, 480, (255, 255, 255))

            img = _write_png_stdlib(root / "letterboxed_16x9.png", w, h, bytes(buf))
            sdir = root / "sessions"
            started = handle_import_session(
                {
                    "action": "start",
                    "source": "image",
                    "image_path": str(img),
                    "canvas": "1024x768",
                },
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            bp = started["layout_blueprint"]
            # Must trim the 60px black bars -> effective 1280x720
            self.assertEqual(bp["trimmed_margin_rect"], {"x": 0, "y": 60, "width": 1280, "height": 720})
            self.assertEqual(bp["effective_source_size"], [1280, 720])
            # 16:9 -> 4:3 differs by 25% (> 6%) -> auto switches to 'contain' preserving proportions!
            self.assertEqual(bp["applied_aspect_policy"], "contain")
            self.assertEqual(bp["content_rect"]["width"], 1024)
            self.assertEqual(bp["content_rect"]["height"], 576)
            self.assertEqual(bp["content_rect"]["y"], 96)
            self.assertIn("aspect_ratio_warning", bp)

    def test_pid_large_diagram_crop_with_overlaid_controls_800x480(self) -> None:
        from itpeasy.importers.image_blueprint import _write_png_stdlib

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            w, h = 800, 480
            buf = bytearray(w * h * 3)

            def fill(x0: int, y0: int, rw: int, rh: int, rgb: tuple[int, int, int]) -> None:
                r, g, b = rgb
                row_b = bytes([r, g, b]) * rw
                for y in range(y0, y0 + rh):
                    off = (y * w + x0) * 3
                    buf[off : off + len(row_b)] = row_b

            fill(0, 0, w, h, (238, 242, 246))
            fill(0, 0, w, 52, (15, 118, 110))
            # Left P&ID process diagram area (16, 68, 460, 396) with tank, pipes & valve colors
            fill(16, 68, 460, 396, (255, 255, 255))
            fill(120, 140, 140, 220, (56, 189, 248))  # tank
            fill(260, 230, 160, 24, (100, 116, 139))  # pipe
            fill(310, 210, 60, 64, (234, 179, 8))     # valve
            # Right control panel (492, 68, 292, 396)
            fill(492, 68, 292, 396, (255, 255, 255))
            fill(516, 360, 116, 48, (22, 163, 74))    # Start button
            fill(644, 360, 116, 48, (220, 38, 38))    # Stop button

            img = _write_png_stdlib(root / "pid_800x480.png", w, h, bytes(buf))
            sdir = root / "sessions"
            started = handle_import_session(
                {"action": "start", "source": "image", "image_path": str(img)},
                sessions_dir=sdir,
            )
            self.assertTrue(started["ok"])
            sid = started["session_id"]

            # Crop large P&ID process schematic into assets/pid_schematic.png
            crop_res = handle_import_session(
                {
                    "action": "submit",
                    "session_id": sid,
                    "artifact": "crops",
                    "data": [{"name": "pid_schematic", "x": 16, "y": 68, "width": 460, "height": 396}],
                },
                sessions_dir=sdir,
            )
            self.assertTrue(crop_res["ok"])

            html = """<!doctype html>
<html><head><meta charset="utf-8"><style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { width: 800px; height: 480px; background: #EEF2F6; position: relative; overflow: hidden; font-family: sans-serif; }
.top { position: absolute; left: 0; top: 0; width: 800px; height: 52px; background: #0F766E; }
.pid { position: absolute; left: 16px; top: 68px; width: 460px; height: 396px; display: block; }
.rpanel { position: absolute; left: 492px; top: 68px; width: 292px; height: 396px; background: #FFFFFF; }
.sp { position: absolute; left: 516px; top: 140px; width: 244px; height: 40px; background: #FFFFFF; border: 1px solid #CBD5E1; text-align: center; }
.start { position: absolute; left: 516px; top: 360px; width: 116px; height: 48px; background: #16A34A; color: #FFFFFF; border: none; border-radius: 6px; }
.stop { position: absolute; left: 644px; top: 360px; width: 116px; height: 48px; background: #DC2626; color: #FFFFFF; border: none; border-radius: 6px; }
</style></head><body>
<div class="top"></div>
<img class="pid" src="assets/pid_schematic.png" alt="pid">
<div class="rpanel"></div>
<input class="sp" value="45.0">
<button class="start">启动</button>
<button class="stop">停止</button>
</body></html>"""
            sub = handle_import_session(
                {"action": "submit", "session_id": sid, "artifact": "html", "data": html},
                sessions_dir=sdir,
            )
            self.assertTrue(sub["ok"])
            self.assertTrue(sub["diagnostics"]["diff_passed"])

            comp_args: dict[str, Any] = {
                "action": "compile",
                "session_id": sid,
                "include_spec": True,
            }
            out_dir = root / "pid_proj"
            if _has_real_bridge():
                comp_args["out_hmiproj_dir"] = str(out_dir)
                comp_args["force"] = True
            comp_args["accept_defaults"] = True
            comp = handle_import_session(comp_args, sessions_dir=sdir)
            self.assertTrue(comp["ok"], comp)
            types = {w["type"] for w in comp["spec_dict"]["widgets"]}
            self.assertTrue({"graphics_view", "button", "number_field"}.issubset(types))
            if _has_real_bridge():
                self.assertTrue((out_dir / "images" / "pid_schematic.png").is_file())


class TestWidgetTypeConfirmationGate(unittest.TestCase):
    """Low-confidence widget type judgements must be confirmed by the user before compile."""

    @staticmethod
    def _tree() -> dict[str, Any]:
        return {
            "id": "30:1",
            "name": "主画面",
            "type": "FRAME",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
            "children": [
                {
                    "id": "30:2",
                    "name": "panel_x",
                    "type": "FRAME",
                    "x": 40,
                    "y": 40,
                    "width": 160,
                    "height": 48,
                    "fills": [{"type": "SOLID", "color": {"r": 0.0, "g": 0.47, "b": 0.83}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "30:3",
                            "name": "label_x",
                            "type": "TEXT",
                            "x": 100,
                            "y": 52,
                            "width": 40,
                            "height": 24,
                            "characters": "运行",
                            "fontSize": 15,
                            "textAlignHorizontal": "CENTER",
                            "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                        }
                    ],
                }
            ],
        }

    @staticmethod
    def _layout() -> list[dict[str, Any]]:
        return [
            {"id": "30:1", "x": 0, "y": 0, "width": 1024, "height": 768},
            {"id": "30:2", "x": 40, "y": 40, "width": 160, "height": 48},
            {"id": "30:3", "x": 100, "y": 52, "width": 40, "height": 24},
        ]

    def _start_ready_session(self, mgr: ImportSessionManager) -> str:
        s0 = mgr.start(
            source="ardot",
            file_url="https://ardot.tencent.com/file/693499159567438?node_id=30%3A1",
            canvas="1024x768",
        )
        sid = s0["session_id"]
        mgr.submit(sid, "tree", data=self._tree())
        mgr.submit(sid, "layout", data=self._layout())
        ready = mgr.submit(
            sid,
            "visual_props",
            data=[{"id": "30:2", "cornerRadius": 8, "strokeWeight": 0}],
        )
        self.assertTrue(ready["ready_to_compile"], ready)
        return sid

    def test_compile_blocks_with_question_then_applies_user_decision(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_typegate_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start_ready_session(mgr)

            blocked = mgr.compile(sid)
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["needs_user_input"])
            self.assertEqual(blocked["error_code"], "WIDGET_TYPE_CONFIRMATION_REQUIRED")
            self.assertEqual(blocked["question_count"], 1)
            question = blocked["questions"][0]
            self.assertEqual(question["source_id"], "30:2")
            self.assertEqual(question["candidates"], ["button", "text"])
            self.assertEqual(question["recommended"], "button")
            self.assertTrue(Path(blocked["questions_path"]).is_file())
            self.assertTrue(Path(blocked["draft_spec_path"]).is_file())
            self.assertEqual(blocked["how_to_answer"]["accept_all_recommended"]["arguments"]["accept_defaults"], True)

            status = mgr.status(sid)
            self.assertEqual(status["pending_question_count"], 1)
            self.assertEqual(status["pending_classification_questions"][0]["id"], question["id"])

            answered = mgr.submit(
                sid,
                "decisions",
                data={"decisions": [{"id": question["id"], "hmi_type": "text"}]},
            )
            self.assertEqual(answered["applied_decisions"], {"30:2": "text"})
            self.assertEqual(answered.get("pending_classification_questions", []), [])

            compiled = mgr.compile(sid)
            self.assertTrue(compiled["ok"], compiled.get("error"))
            widget = next(w for w in compiled["spec_dict"]["widgets"] if w["name"] == "panel_x")
            self.assertEqual(widget["type"], "text")
            self.assertEqual(widget["text"], "运行")
            self.assertEqual(mgr.status(sid)["pending_question_count"] if "pending_question_count" in mgr.status(sid) else 0, 0)

    def test_native_widget_type_decision_is_accepted_and_emitted(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_typegate_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start_ready_session(mgr)

            blocked = mgr.compile(sid)
            question = blocked["questions"][0]
            answered = mgr.submit(
                sid,
                "decisions",
                data={"decisions": [{"id": question["id"], "hmi_type": "symbolic_io_field"}]},
            )
            self.assertEqual(answered["applied_decisions"], {"30:2": "symbolic_io_field"})

            compiled = mgr.compile(sid)
            self.assertTrue(compiled["ok"], compiled.get("error"))
            widget = next(w for w in compiled["spec_dict"]["widgets"] if w["name"] == "panel_x")
            self.assertEqual(widget["type"], "symbolic_io_field")
            self.assertEqual(widget["text"], "运行")

    def test_accept_defaults_bypasses_gate_and_keeps_recommendation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="itpeasy_typegate_") as tmp:
            mgr = ImportSessionManager(base_dir=Path(tmp))
            sid = self._start_ready_session(mgr)

            blocked = mgr.compile(sid)
            self.assertEqual(blocked["error_code"], "WIDGET_TYPE_CONFIRMATION_REQUIRED")

            compiled = mgr.compile(sid, accept_defaults=True)
            self.assertTrue(compiled["ok"], compiled.get("error"))
            widget = next(w for w in compiled["spec_dict"]["widgets"] if w["name"] == "panel_x")
            self.assertEqual(widget["type"], "button")
            self.assertEqual(compiled["report"]["classification_questions"][0]["source_id"], "30:2")


if __name__ == "__main__":
    unittest.main()
