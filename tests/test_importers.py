"""Unit & headless browser integration tests for generic external design importers."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib import request as urlrequest
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from itpeasy.bridge.server import create_bridge_server
from itpeasy.dsl.compiler import compile_project, compile_screen
from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.importers import ImportOptions, run_import_workflow
from itpeasy.importers.dom_collector import find_browser_executable
from itpeasy.mcp_server.server import MCPDispatcher
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
from itpeasy.version.registry import ProfileRegistry

ARDOT_BUNDLE_PATH = REPO_ROOT / "tests" / "fixtures" / "importers" / "ardot_sample" / "sample_bundle.json"


class TestImportersWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        self.adapter = adapter

    def test_ardot_real_schema_bundle_workflow_and_strict_canvas_guard(self) -> None:
        wf_ok = run_import_workflow(
            str(ARDOT_BUNDLE_PATH),
            options=ImportOptions(source="auto", target_width=1024, target_height=768, fit_mode="strict"),
        )
        self.assertTrue(wf_ok.ok, msg=f"Workflow error: {wf_ok.error}")
        self.assertEqual(wf_ok.source_tool, "ardot")
        self.assertEqual(wf_ok.kind, "screen")
        self.assertEqual([s["stage"] for s in wf_ok.stages], [
            "detect_source",
            "extract_ir",
            "canvas_guard",
            "normalize_ir",
            "map_to_dsl",
            "validate_dsl",
        ])
        assert wf_ok.validation is not None and wf_ok.spec_dict is not None and wf_ok.report is not None
        self.assertTrue(wf_ok.validation["valid"], msg=f"Errors: {wf_ok.validation}")
        self.assertEqual(wf_ok.report["page_count"], 1)
        self.assertGreaterEqual(wf_ok.report["occluded_node_count"], 1)  # 占位标题 occluded by 内容区
        self.assertGreaterEqual(wf_ok.report["merged_composite_count"], 3)  # tab + input + sibling btn

        spec = ScreenSpec.from_dict(wf_ok.spec_dict)
        self.assertEqual(spec.screen_name, "生产监控")
        by_name = {w.name: w for w in spec.widgets}
        self.assertNotIn("占位标题", by_name)

        # Verify Auto Layout + capture_layout bounds normalized cleanly from (-2192, -384) to (0, 0)
        self.assertIn("顶栏", by_name)
        self.assertEqual((by_name["顶栏"].x, by_name["顶栏"].y, by_name["顶栏"].width, by_name["顶栏"].height), (0.0, 0.0, 1024.0, 66.0))
        self.assertEqual(by_name["顶栏"].bg_color, "#0F6A80")

        # Parent-child input folded into number_field with decimals=1 and symmetric 10px padding_x
        inp_widget = next(w for w in spec.widgets if w.type == "number_field")
        self.assertEqual(inp_widget.text, "320.5")
        self.assertEqual(inp_widget.decimals, 1)
        self.assertEqual(inp_widget.padding_x, 10)

        # Sibling RECTANGLE+TEXT folded into single Button
        btn_enable = by_name["按钮_一键使能"]
        self.assertEqual(btn_enable.type, "button")
        self.assertEqual(btn_enable.text, "一键使能")
        self.assertEqual(btn_enable.x, 36.0)
        self.assertEqual(btn_enable.y, 140.0 + 16.0 + 126.0 - 0.0)  # relative to -384: (-2156 - -2192 = 36, -102 - -384 = 282)
        self.assertEqual(btn_enable.y, 282.0)

        # Vector zero-height/width line and ellipse converted properly
        self.assertEqual(by_name["分隔线"].type, "line")
        self.assertEqual(by_name["指示点"].type, "ellipse")

        # Compiles cleanly to V1R7C03SPC2 clipboard payloads (+1 extra RectItem frame for padded number_field)
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        reparsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(len(reparsed.widgets), len(spec.widgets) + 1)

        # Strict canvas mismatch guard must fail fast at stage 3 (`canvas_guard`)
        wf_bad = run_import_workflow(
            str(ARDOT_BUNDLE_PATH),
            options=ImportOptions(source="ardot", target_width=800, target_height=480, fit_mode="strict"),
        )
        self.assertFalse(wf_bad.ok)
        self.assertEqual(wf_bad.stages[-1]["stage"], "canvas_guard")
        self.assertFalse(wf_bad.stages[-1]["ok"])
        self.assertIn("1024x768", wf_bad.error or "")

    def test_ardot_jsonl_and_multi_screen_project_import(self) -> None:
        jsonl_lines = [
            json.dumps({"_meta": {"version": "1.0"}}, ensure_ascii=False),
            json.dumps(
                {
                    "id": "10:1",
                    "type": "FRAME",
                    "name": "主控台",
                    "x": 0,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.92, "g": 0.95, "b": 0.98}}],
                    "children": [
                        {"id": "10:2", "type": "TEXT", "name": "页名文字", "x": 360, "y": 14, "width": 300, "height": 36, "characters": "主控台", "fontSize": 20},
                        {
                            "id": "10:3",
                            "type": "FRAME",
                            "name": "页签-参数",
                            "x": 40,
                            "y": 700,
                            "width": 160,
                            "height": 52,
                            "cornerRadius": 6,
                            "fills": [{"type": "SOLID", "color": {"r": 0.05, "g": 0.35, "b": 0.55}}],
                            "reactions": [{"trigger": {"type": "ON_CLICK"}, "action": {"navigation": "NAVIGATE", "destinationId": "20:1"}}],
                            "children": [
                                {"id": "10:4", "type": "TEXT", "name": "标签", "x": 10, "y": 12, "width": 140, "height": 28, "characters": "参数设定", "fontSize": 14, "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}]}
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "id": "20:1",
                    "type": "FRAME",
                    "name": "参数设定",
                    "x": 1200,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.92, "g": 0.95, "b": 0.98}}],
                    "children": [
                        {"id": "20:2", "type": "TEXT", "name": "页名文字", "x": 360, "y": 14, "width": 300, "height": 36, "characters": "参数设定", "fontSize": 20},
                        {
                            "id": "20:3",
                            "type": "FRAME",
                            "name": "按钮-返回",
                            "x": 40,
                            "y": 700,
                            "width": 160,
                            "height": 52,
                            "cornerRadius": 6,
                            "fills": [{"type": "SOLID", "color": {"r": 0.85, "g": 0.9, "b": 0.95}}],
                            "reactions": [{"trigger": {"type": "ON_CLICK"}, "action": {"navigation": "NAVIGATE", "destinationId": "10:1"}}],
                            "children": [
                                {"id": "20:4", "type": "TEXT", "name": "标签", "x": 10, "y": 12, "width": 140, "height": 28, "characters": "返回主控", "fontSize": 14, "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.15, "b": 0.2}}]}
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
        ]
        wf = run_import_workflow("\n".join(jsonl_lines), options=ImportOptions(source="ardot"))
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        self.assertEqual(wf.kind, "project")
        assert wf.spec_dict is not None
        proj = ProjectSpec.from_dict(wf.spec_dict)
        self.assertEqual(len(proj.screens), 2)
        self.assertEqual(proj.screens[0].widgets[1].navigate_to, "参数设定")
        self.assertEqual(proj.screens[1].widgets[1].navigate_to, "主控台")
        val, cmap = compile_project(proj, target_version="V1R7C03SPC2")
        self.assertTrue(val.valid)
        self.assertEqual(len(cmap), 2)

    def test_stitch_html_and_zip_real_headless_edge_dom_collection(self) -> None:
        if find_browser_executable() is None:
            self.skipTest("No Edge/Chrome installed for headless browser DOM test.")

        page1_html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>生产操作</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { width: 1024px; height: 768px; background: #EBF1F6; font-family: sans-serif; display: flex; flex-direction: column; }
  .hdr { height: 64px; background: #116578; color: #FFFFFF; display: flex; align-items: center; justify-content: space-between; padding: 0 24px; }
  .hdr h1 { font-size: 20px; font-weight: 700; }
  .main { flex: 1; display: flex; gap: 16px; padding: 16px; }
  .card { flex: 1; background: #FFFFFF; border: 1px solid #D2DEE8; border-radius: 10px; padding: 20px; display: flex; flex-direction: column; gap: 14px; }
  .row { display: flex; align-items: center; justify-content: space-between; }
  input[type=number] { width: 160px; height: 42px; border: 1px solid #C5D5E2; border-radius: 6px; padding: 0 10px; font-size: 16px; text-align: right; background: #F8FBFD; color: #16232E; }
  progress { width: 100%; height: 28px; }
  .nav { height: 76px; background: #FFFFFF; border-top: 1px solid #DCE6EE; padding: 10px 16px; display: flex; gap: 12px; }
  button.tab { width: 140px; height: 52px; border-radius: 8px; font-size: 14px; font-weight: 700; border: 1px solid #C5D5E2; background: #FFFFFF; color: #243646; }
  button.primary { background: #116578; color: #FFFFFF; border-color: #0E5363; }
</style>
</head>
<body>
  <header class="hdr"><h1>高速分切机 · 生产操作</h1><span>运行中</span></header>
  <main class="main">
    <section class="card">
      <div class="row"><span>线速度设定</span><input type="number" value="320.5" data-hmi-tag="101"></div>
      <progress value="65" max="100"></progress>
    </section>
  </main>
  <footer class="nav">
    <button class="tab primary" data-hmi-nav="生产操作">生产操作</button>
    <button class="tab" data-hmi-nav="参数设定">参数设定</button>
  </footer>
</body>
</html>"""

        page2_html = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>参数设定</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { width: 1024px; height: 768px; background: #EBF1F6; font-family: sans-serif; display: flex; flex-direction: column; }
  .hdr { height: 64px; background: #116578; color: #FFFFFF; display: flex; align-items: center; padding: 0 24px; font-size: 20px; font-weight: 700; }
  .body { flex: 1; padding: 20px; }
  button { width: 160px; height: 52px; background: #116578; color: #FFFFFF; border: 1px solid #0E5363; border-radius: 8px; font-size: 14px; font-weight: 700; }
</style>
</head>
<body>
  <header class="hdr">参数设定</header>
  <div class="body"><button data-hmi-nav="生产操作">返回生产操作</button></div>
</body>
</html>"""

        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "stitch_export.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("01_prod.html", page1_html)
                zf.writestr("02_params.html", page2_html)

            wf = run_import_workflow(str(zip_path), options=ImportOptions(source="stitch", use_browser=True))
            self.assertTrue(wf.ok, msg=f"Stitch workflow failed: {wf.error}")
            self.assertEqual(wf.source_tool, "stitch")
            self.assertEqual(wf.kind, "project")
            assert wf.spec_dict is not None and wf.validation is not None
            self.assertTrue(wf.validation["valid"], msg=f"Validation errors: {wf.validation}")

            proj = ProjectSpec.from_dict(wf.spec_dict)
            self.assertEqual(len(proj.screens), 2)
            # Confirm flexbox computed exact coordinates rather than 0,0
            s1 = proj.screens[0]
            types1 = {w.type for w in s1.widgets}
            self.assertTrue({"card", "text", "number_field", "progress_bar", "button"}.issubset(types1))
            nav_btns = [w for w in s1.widgets if w.type == "button"]
            self.assertEqual([b.navigate_to for b in nav_btns], ["01_prod", "02_params"])
            # Buttons inside bottom flex container sit around y=702..710
            self.assertGreater(nav_btns[0].y, 680.0)
            self.assertGreater(nav_btns[1].x, nav_btns[0].x + 120.0)
            # Pure flexbox wrappers (.main, .row) must have been pruned
            assert wf.report is not None
            self.assertGreaterEqual(wf.report["pruned_container_count"], 2)

            val, compiled_map = compile_project(proj, target_version="V1R7C03SPC2")
            self.assertTrue(val.valid)
            self.assertEqual(len(compiled_map), 2)

    def test_html_static_fallback_without_browser(self) -> None:
        static_html = """<!doctype html>
<html><head><title>静态页面</title></head>
<body style="width: 1024px; height: 768px; background-color: #EEF4F9;">
  <div style="left: 20px; top: 20px; width: 400px; height: 180px; background-color: #FFFFFF; border: 1px solid #CFE0EC; border-radius: 8px;"></div>
  <button style="left: 40px; top: 80px; width: 140px; height: 48px; background-color: #0078D4; color: #FFFFFF;">启动</button>
</body></html>"""
        wf = run_import_workflow(
            static_html,
            options=ImportOptions(source="html", use_browser=False),
        )
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        self.assertEqual(wf.source_tool, "html")
        assert wf.report is not None and wf.spec_dict is not None
        self.assertTrue(any("static HTML parser fallback" in w for w in wf.report["warnings"]))
        spec = ScreenSpec.from_dict(wf.spec_dict)
        self.assertEqual([w.type for w in spec.widgets], ["card", "button"])
        self.assertEqual((spec.widgets[1].x, spec.widgets[1].y), (40.0, 80.0))

    def test_cli_http_and_mcp_import_workflow_end_to_end(self) -> None:
        # 1) Direct workflow API
        wf = run_import_workflow(
            str(ARDOT_BUNDLE_PATH),
            options=ImportOptions(source="ardot"),
        )
        self.assertTrue(wf.ok, wf.error)
        self.assertIsNotNone(wf.spec_dict)

        # 2) HTTP POST /api/import + MCP `itp_import_design`
        server = create_bridge_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        import threading

        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
            req = urlrequest.Request(
                f"http://127.0.0.1:{port}/api/import",
                data=json.dumps({"path": str(ARDOT_BUNDLE_PATH), "source": "ardot"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=15) as resp:
                http_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(http_res["ok"])
            self.assertEqual(http_res["source_tool"], "ardot")

            mcp = MCPDispatcher(controller=server.bridge_controller)  # type: ignore[attr-defined]
            tools_res = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert tools_res is not None
            self.assertIn("itp_import_design", {x["name"] for x in tools_res["result"]["tools"]})

            call_res = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_import_design",
                        "arguments": {
                            "path": str(ARDOT_BUNDLE_PATH),
                            "source": "ardot",
                            "canvas": "1024x768",
                            "fit_mode": "strict",
                        },
                    },
                }
            )
            assert call_res is not None
            self.assertFalse(call_res["result"]["isError"])
            mcp_payload = json.loads(call_res["result"]["content"][0]["text"])
            self.assertTrue(mcp_payload["ok"])
            self.assertEqual(mcp_payload["validation"]["valid"], True)
        finally:
            server.shutdown()
            server.server_close()

    def test_ardot_multi_layout_directory_and_jsonl_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scene_lines = [
                json.dumps({"_meta": {"version": "1.0"}}, ensure_ascii=False),
                json.dumps(
                    {
                        "id": "1:1",
                        "type": "FRAME",
                        "name": "主画面",
                        "x": 0,
                        "y": 0,
                        "width": 1024,
                        "height": 768,
                        "fills": [{"type": "SOLID", "color": {"r": 0.92, "g": 0.94, "b": 0.96}}],
                        "children": [
                            {
                                "id": "1:2",
                                "type": "FRAME",
                                "name": "顶栏",
                                "x": "auto",
                                "y": "auto",
                                "width": "fill_container",
                                "height": 64,
                                "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.5}}],
                                "children": [
                                    {
                                        "id": "1:3",
                                        "type": "TEXT",
                                        "name": "页名文字",
                                        "x": "auto",
                                        "y": "auto",
                                        "width": "hug_contents",
                                        "height": "hug_contents",
                                        "characters": "主页",
                                        "fontSize": 20,
                                        "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                        "textAlignHorizontal": "LEFT",
                                    }
                                ],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
            ]
            (root / "scene.jsonl").write_text("\n".join(scene_lines), encoding="utf-8")
            layout_jsonl = [
                json.dumps({"_meta": {"layout": True}}),
                json.dumps({"id": "1:2", "bounds": {"x": 0, "y": 0, "width": 1024, "height": 64}}),
            ]
            (root / "layout_part1.jsonl").write_text("\n".join(layout_jsonl), encoding="utf-8")
            layout_json = {
                "data": [{"id": "1:3", "bounds": {"x": 450, "y": 18, "width": 124, "height": 28}}]
            }
            (root / "layout_part2.json").write_text(json.dumps(layout_json), encoding="utf-8")

            wf = run_import_workflow(str(root), options=ImportOptions(source="auto"))
            self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
            self.assertEqual(wf.source_tool, "ardot")
            assert wf.spec_dict is not None
            spec = ScreenSpec.from_dict(wf.spec_dict)
            self.assertEqual(spec.screen_name, "主页")
            by_name = {w.name: w for w in spec.widgets}
            self.assertIn("顶栏", by_name)
            self.assertEqual((by_name["顶栏"].x, by_name["顶栏"].y, by_name["顶栏"].width), (0.0, 0.0, 1024.0))
            self.assertIn("页名文字", by_name)
            self.assertGreater(by_name["页名文字"].x, 400.0)

    def test_ardot_2d_occlusion_nav_alignment_dots_and_vectors(self) -> None:
        doc_lines = [
            json.dumps({"_meta": {"version": "1.0"}}, ensure_ascii=False),
            # Page 1: has placeholder covered by two stacked opaque bands, pill dot, inactive nav tab,
            # centered hug text, sharp rect, transparent bordered rect, rotated line vector, complex vector.
            json.dumps(
                {
                    "id": "100:1",
                    "type": "INSTANCE",
                    "name": "主框架",
                    "x": 0,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}}],
                    "children": [
                        {
                            "id": "100:2",
                            "type": "FRAME",
                            "name": "内容区占位",
                            "x": 12,
                            "y": 80,
                            "width": 1000,
                            "height": 540,
                            "strokes": [{"type": "SOLID", "color": {"r": 0.7, "g": 0.75, "b": 0.8}}],
                            "children": [
                                {
                                    "id": "100:3",
                                    "type": "TEXT",
                                    "name": "占位标题",
                                    "x": 420,
                                    "y": 240,
                                    "width": 160,
                                    "height": 24,
                                    "characters": "占位文本",
                                    "fontSize": 14,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.4, "g": 0.4, "b": 0.4}}],
                                }
                            ],
                        },
                        {
                            "id": "100:4",
                            "type": "FRAME",
                            "name": "状态胶囊",
                            "cornerRadius": 15,
                            "x": 700,
                            "y": 16,
                            "width": 110,
                            "height": 30,
                            "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.48, "b": 0.57}}],
                            "children": [
                                {
                                    "id": "100:5",
                                    "type": "FRAME",
                                    "name": "状态点",
                                    "cornerRadius": 4,
                                    "x": 10,
                                    "y": 11,
                                    "width": 7,
                                    "height": 7,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.2, "g": 0.83, "b": 0.6}}],
                                },
                                {
                                    "id": "100:6",
                                    "type": "TEXT",
                                    "name": "状态文字",
                                    "x": 24,
                                    "y": 6,
                                    "width": 60,
                                    "height": 18,
                                    "characters": "运行中",
                                    "fontSize": 12,
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                },
                            ],
                        },
                        {
                            "id": "100:7",
                            "type": "FRAME",
                            "name": "页签-主页",
                            "cornerRadius": 6,
                            "x": 20,
                            "y": 700,
                            "width": 120,
                            "height": 52,
                            "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.5}}],
                            "children": [
                                {
                                    "id": "100:8",
                                    "type": "TEXT",
                                    "name": "页签名",
                                    "x": 36,
                                    "y": 16,
                                    "width": 48,
                                    "height": 20,
                                    "characters": "主页",
                                    "fontSize": 13,
                                    "textAlignHorizontal": "LEFT",
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                }
                            ],
                        },
                        {
                            "id": "100:9",
                            "type": "FRAME",
                            "name": "页签-第二页",
                            "cornerRadius": 6,
                            "x": 150,
                            "y": 700,
                            "width": 120,
                            "height": 52,
                            "children": [
                                {
                                    "id": "100:10",
                                    "type": "TEXT",
                                    "name": "页签名",
                                    "x": 32,
                                    "y": 16,
                                    "width": 56,
                                    "height": 20,
                                    "characters": "第二页",
                                    "fontSize": 13,
                                    "textAlignHorizontal": "LEFT",
                                    "fills": [{"type": "SOLID", "color": {"r": 0.3, "g": 0.4, "b": 0.5}}],
                                }
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            # Overlay Band A covering top half of 100:2
            json.dumps(
                {
                    "id": "100:20",
                    "type": "FRAME",
                    "name": "上条带",
                    "x": 0,
                    "y": 66,
                    "width": 1024,
                    "height": 120,
                    "fills": [{"type": "SOLID", "color": {"r": 0.95, "g": 0.79, "b": 0.3}}],
                    "children": [],
                },
                ensure_ascii=False,
            ),
            # Overlay Band B covering bottom half of 100:2, with cards, sharp rect, vectors
            json.dumps(
                {
                    "id": "100:30",
                    "type": "FRAME",
                    "name": "内容区",
                    "x": 0,
                    "y": 186,
                    "width": 1024,
                    "height": 502,
                    "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}}],
                    "children": [
                        {
                            "id": "100:31",
                            "type": "RECTANGLE",
                            "name": "直角框",
                            "x": 20,
                            "y": 20,
                            "width": 200,
                            "height": 80,
                            "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                        },
                        {
                            "id": "100:32",
                            "type": "RECTANGLE",
                            "name": "透明框",
                            "x": 240,
                            "y": 20,
                            "width": 120,
                            "height": 40,
                            "strokes": [{"type": "SOLID", "color": {"r": 0.4, "g": 0.5, "b": 0.6}}],
                        },
                        {
                            "id": "100:33",
                            "type": "VECTOR",
                            "name": "旋转刻度",
                            "x": 400,
                            "y": 40,
                            "width": 0,
                            "height": 10,
                            "rotation": 45,
                            "strokes": [{"type": "SOLID", "color": {"r": 0.2, "g": 0.3, "b": 0.4}}],
                        },
                        {
                            "id": "100:34",
                            "type": "VECTOR",
                            "name": "弧线矢量",
                            "x": 450,
                            "y": 40,
                            "width": 160,
                            "height": 80,
                            "strokes": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.5}}],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            # Page 2
            json.dumps(
                {
                    "id": "200:1",
                    "type": "FRAME",
                    "name": "第二页",
                    "x": 1200,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}}],
                    "children": [
                        {
                            "id": "200:2",
                            "type": "FRAME",
                            "name": "页签-主页",
                            "cornerRadius": 6,
                            "x": 20,
                            "y": 700,
                            "width": 120,
                            "height": 52,
                            "children": [
                                {
                                    "id": "200:3",
                                    "type": "TEXT",
                                    "name": "页签名",
                                    "x": 36,
                                    "y": 16,
                                    "width": 48,
                                    "height": 20,
                                    "characters": "主页",
                                    "fontSize": 13,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.3, "g": 0.4, "b": 0.5}}],
                                }
                            ],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
        ]
        wf = run_import_workflow("\n".join(doc_lines), options=ImportOptions(source="ardot"))
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        self.assertEqual(wf.kind, "project")
        assert wf.validation is not None and wf.spec_dict is not None and wf.report is not None
        self.assertTrue(wf.validation["valid"])
        warn_codes = {w["code"] for w in wf.validation["warnings"]}
        self.assertNotIn("UNREACHABLE_SCREEN", warn_codes)

        proj = ProjectSpec.from_dict(wf.spec_dict)
        p1 = {w.name: w for w in proj.screens[0].widgets}
        # Two stacked opaque bands culled placeholder frame and its inner text
        self.assertNotIn("内容区占位", p1)
        self.assertNotIn("占位标题", p1)
        # Status pill dot survived as ellipse
        self.assertEqual(p1["状态点"].type, "ellipse")
        self.assertEqual(p1["状态点"].bg_color, "#33D499")
        # Inactive nav tab folded to transparent button with geometric center align and auto-bound navigation
        self.assertEqual(p1["页签_第二页"].type, "button")
        self.assertEqual(p1["页签_第二页"].bg_color, "transparent")
        self.assertEqual(p1["页签_第二页"].align, "center")
        self.assertEqual(p1["页签_第二页"].navigate_to, "第二页")
        self.assertEqual(p1["页签_主页"].align, "center")
        # Sharp rect preserves border_radius == 0; transparent bordered rect preserves bg_color == "transparent"
        self.assertEqual(p1["直角框"].border_radius, 0)
        self.assertEqual(p1["透明框"].bg_color, "transparent")
        # Rotated vector line keeps diagonal endpoints; complex arc vector skipped with warning
        self.assertEqual(p1["旋转刻度"].type, "line")
        self.assertNotEqual(p1["旋转刻度"].x, p1["旋转刻度"].x2)
        self.assertNotIn("弧线矢量", p1)
        self.assertTrue(any("弧线矢量" in w for w in wf.report["warnings"]))

    def test_ardot_transparent_wrapper_and_qt_label_datetime_sizing(self) -> None:
        doc_lines = [
            json.dumps({"_meta": {"version": "1.0"}}, ensure_ascii=False),
            json.dumps(
                {
                    "id": "300:1",
                    "type": "FRAME",
                    "name": "主屏幕",
                    "x": 0,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.92, "g": 0.94, "b": 0.96}}],
                    "children": [
                        # Transparent wrapper ("操作按钮") containing a styled button child ("一键使能")
                        {
                            "id": "300:2",
                            "type": "FRAME",
                            "name": "操作按钮",
                            "x": 20,
                            "y": 20,
                            "width": 140,
                            "height": 48,
                            "children": [
                                {
                                    "id": "300:3",
                                    "type": "FRAME",
                                    "name": "一键使能",
                                    "cornerRadius": 8,
                                    "x": 0,
                                    "y": 0,
                                    "width": 140,
                                    "height": 48,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.0588, "g": 0.4157, "b": 0.5020}}],
                                    "children": [
                                        {
                                            "id": "300:4",
                                            "type": "TEXT",
                                            "name": "按钮文字",
                                            "x": 36,
                                            "y": 14,
                                            "width": 68,
                                            "height": 20,
                                            "characters": "一键使能",
                                            "fontSize": 14,
                                            "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                        }
                                    ],
                                }
                            ],
                        },
                        # Tight single-line label followed by a nearby same-row value field
                        {
                            "id": "300:5",
                            "type": "TEXT",
                            "name": "线速度标签",
                            "x": 24,
                            "y": 100,
                            "width": 52,
                            "height": 15,
                            "characters": "线速度设定",
                            "fontSize": 12,
                            "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.15, "b": 0.2}}],
                        },
                        {
                            "id": "300:6",
                            "type": "FRAME",
                            "name": "输入框_速度",
                            "cornerRadius": 6,
                            "x": 110,
                            "y": 92,
                            "width": 90,
                            "height": 32,
                            "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.78, "g": 0.84, "b": 0.88}}],
                            "children": [
                                {
                                    "id": "300:7",
                                    "type": "TEXT",
                                    "name": "值",
                                    "x": 20,
                                    "y": 7,
                                    "width": 60,
                                    "height": 18,
                                    "characters": "320.0",
                                    "fontSize": 13,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.15, "b": 0.2}}],
                                }
                            ],
                        },
                        # Compact 2-line clock box that must widen leftwards for single-line DateTimeField
                        {
                            "id": "300:8",
                            "type": "FRAME",
                            "name": "日期时间",
                            "x": 880,
                            "y": 12,
                            "width": 128,
                            "height": 40,
                            "children": [
                                {
                                    "id": "300:9",
                                    "type": "TEXT",
                                    "name": "时间文字",
                                    "x": 10,
                                    "y": 10,
                                    "width": 118,
                                    "height": 20,
                                    "characters": "2026-11-26 20:27:32",
                                    "fontSize": 13,
                                    "textAlignHorizontal": "RIGHT",
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                }
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
        ]
        wf = run_import_workflow("\n".join(doc_lines), options=ImportOptions(source="ardot"))
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        assert wf.spec_dict is not None
        spec = ScreenSpec.from_dict(wf.spec_dict)
        by_name = {w.name: w for w in spec.widgets}

        # Transparent wrapper let styled child button emit with solid fill and border radius
        self.assertIn("一键使能", by_name)
        btn = by_name["一键使能"]
        self.assertEqual(btn.type, "button")
        self.assertEqual(btn.bg_color, "#0F6A80")
        self.assertEqual(btn.border_radius, 8)
        self.assertEqual(btn.color, "#FFFFFF")

        # Tight plain label expanded without overlapping the adjacent same-row sibling at x=110
        lbl = by_name["线速度标签"]
        self.assertGreater(lbl.width, 52.0)
        self.assertLessEqual(lbl.x + lbl.width, 108.0)
        self.assertGreaterEqual(lbl.height, 22.0)

        # Datetime expanded leftwards preserving right edge (~1008)
        dt = by_name["日期时间"]
        self.assertEqual(dt.type, "datetime")
        self.assertGreaterEqual(dt.width, 170.0)
        self.assertAlmostEqual(dt.x + dt.width, 1008.0, places=1)

    def test_step7_ardot_padding_clock_progress_dashed_borders_and_no_silent_drops(self) -> None:
        doc_lines = [
            json.dumps({"_meta": {"version": "1.0"}}, ensure_ascii=False),
            json.dumps(
                {
                    "id": "700:1",
                    "type": "FRAME",
                    "name": "Step7综合页面",
                    "x": 0,
                    "y": 0,
                    "width": 1024,
                    "height": 768,
                    "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.09, "b": 0.16}}],
                    "children": [
                        # 1) Header bar with single-side bottom border
                        {
                            "id": "700:2",
                            "type": "FRAME",
                            "name": "顶栏",
                            "x": 0,
                            "y": 0,
                            "width": 1024,
                            "height": 64,
                            "fills": [{"type": "SOLID", "color": {"r": 0.12, "g": 0.16, "b": 0.23}}],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.22, "g": 0.74, "b": 0.97}}],
                            "strokeBottomWeight": 2,
                            "strokeTopWeight": 0,
                            "strokeLeftWeight": 0,
                            "strokeRightWeight": 0,
                            "children": [],
                        },
                        # 2) Stacked 2-line clock with explicit 18px + 13px fonts (NOT capped at 12px)
                        {
                            "id": "700:3",
                            "type": "FRAME",
                            "name": "系统时钟",
                            "x": 800,
                            "y": 6,
                            "width": 200,
                            "height": 52,
                            "children": [
                                {
                                    "id": "700:4",
                                    "type": "TEXT",
                                    "name": "时间主行",
                                    "x": 40,
                                    "y": 4,
                                    "width": 156,
                                    "height": 24,
                                    "characters": "09:30:00",
                                    "fontSize": 18,
                                    "fontWeight": 700,
                                    "textAlignHorizontal": "RIGHT",
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                },
                                {
                                    "id": "700:5",
                                    "type": "TEXT",
                                    "name": "日期副行",
                                    "x": 50,
                                    "y": 30,
                                    "width": 146,
                                    "height": 18,
                                    "characters": "2026-11-28",
                                    "fontSize": 13,
                                    "textAlignHorizontal": "RIGHT",
                                    "fills": [{"type": "SOLID", "color": {"r": 0.58, "g": 0.64, "b": 0.72}}],
                                },
                            ],
                        },
                        # 3) Rounded text pill badge (`[hmi:text]`, border_radius=12 -> lowers to RectItem + TextField)
                        {
                            "id": "700:6",
                            "type": "FRAME",
                            "name": "状态条 [hmi:text]",
                            "cornerRadius": 12,
                            "x": 24,
                            "y": 18,
                            "width": 110,
                            "height": 28,
                            "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.49, "b": 0.06}}],
                            "children": [
                                {
                                    "id": "700:7",
                                    "type": "TEXT",
                                    "name": "标签",
                                    "x": 25,
                                    "y": 5,
                                    "width": 60,
                                    "height": 18,
                                    "characters": "运行中",
                                    "fontSize": 13,
                                    "textAlignHorizontal": "CENTER",
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                }
                            ],
                        },
                        # 4) Left-padded string input (padding_left=16) and right-padded transparent number input
                        {
                            "id": "700:8",
                            "type": "FRAME",
                            "name": "输入框_配方",
                            "cornerRadius": 6,
                            "x": 30,
                            "y": 90,
                            "width": 220,
                            "height": 42,
                            "fills": [{"type": "SOLID", "color": {"r": 0.97, "g": 0.98, "b": 0.99}}],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.8, "g": 0.84, "b": 0.88}}],
                            "children": [
                                {
                                    "id": "700:9",
                                    "type": "TEXT",
                                    "name": "值",
                                    "x": 16,
                                    "y": 10,
                                    "width": 100,
                                    "height": 22,
                                    "characters": "RECIPE-A",
                                    "fontSize": 15,
                                    "textAlignHorizontal": "LEFT",
                                    "fills": [{"type": "SOLID", "color": {"r": 0.09, "g": 0.14, "b": 0.18}}],
                                }
                            ],
                        },
                        {
                            "id": "700:10",
                            "type": "FRAME",
                            "name": "输入框_透明数值",
                            "cornerRadius": 6,
                            "x": 270,
                            "y": 90,
                            "width": 180,
                            "height": 42,
                            "strokes": [{"type": "SOLID", "color": {"r": 0.22, "g": 0.74, "b": 0.97}}],
                            "children": [
                                {
                                    "id": "700:11",
                                    "type": "TEXT",
                                    "name": "值",
                                    "x": 84,
                                    "y": 10,
                                    "width": 80,
                                    "height": 22,
                                    "characters": "120.5",
                                    "fontSize": 16,
                                    "textAlignHorizontal": "RIGHT",
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                }
                            ],
                        },
                        # 5) Auto-detected horizontal progress bar (track + fill + text) and vertical progress bar
                        {
                            "id": "700:12",
                            "type": "FRAME",
                            "name": "张力负载",
                            "cornerRadius": 8,
                            "x": 30,
                            "y": 160,
                            "width": 300,
                            "height": 32,
                            "fills": [{"type": "SOLID", "color": {"r": 0.12, "g": 0.16, "b": 0.23}}],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.28, "g": 0.33, "b": 0.41}}],
                            "children": [
                                {
                                    "id": "700:13",
                                    "type": "RECTANGLE",
                                    "name": "填充",
                                    "x": 0,
                                    "y": 0,
                                    "width": 195,
                                    "height": 32,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.13, "g": 0.77, "b": 0.37}}],
                                },
                                {
                                    "id": "700:14",
                                    "type": "TEXT",
                                    "name": "数值",
                                    "x": 120,
                                    "y": 6,
                                    "width": 60,
                                    "height": 20,
                                    "characters": "65%",
                                    "fontSize": 13,
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                },
                            ],
                        },
                        {
                            "id": "700:15",
                            "type": "FRAME",
                            "name": "垂直液位",
                            "cornerRadius": 6,
                            "x": 360,
                            "y": 160,
                            "width": 24,
                            "height": 180,
                            "fills": [{"type": "SOLID", "color": {"r": 0.2, "g": 0.25, "b": 0.33}}],
                            "children": [
                                {
                                    "id": "700:16",
                                    "type": "RECTANGLE",
                                    "name": "液位条",
                                    "x": 0,
                                    "y": 54,
                                    "width": 24,
                                    "height": 126,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.05, "g": 0.65, "b": 0.91}}],
                                }
                            ],
                        },
                        # 6) Button preserving circular status dot AND warning about non-geometric vector icon
                        {
                            "id": "700:17",
                            "type": "FRAME",
                            "name": "按钮_启动",
                            "cornerRadius": 8,
                            "x": 30,
                            "y": 220,
                            "width": 180,
                            "height": 48,
                            "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.50}}],
                            "children": [
                                {
                                    "id": "700:18",
                                    "type": "ELLIPSE",
                                    "name": "运行点",
                                    "x": 14,
                                    "y": 18,
                                    "width": 12,
                                    "height": 12,
                                    "fills": [{"type": "SOLID", "color": {"r": 0.13, "g": 0.85, "b": 0.45}}],
                                },
                                {
                                    "id": "700:19",
                                    "type": "VECTOR",
                                    "name": "复杂图标",
                                    "x": 146,
                                    "y": 15,
                                    "width": 18,
                                    "height": 18,
                                    "strokes": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                },
                                {
                                    "id": "700:20",
                                    "type": "TEXT",
                                    "name": "标题",
                                    "x": 45,
                                    "y": 12,
                                    "width": 90,
                                    "height": 24,
                                    "characters": "启动",
                                    "fontSize": 15,
                                    "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                },
                            ],
                        },
                        # 7) Dashed divider line + dotted bordered card + gradient warning + unsupported IMAGE warning
                        {
                            "id": "700:21",
                            "type": "LINE",
                            "name": "虚线分隔",
                            "x": 30,
                            "y": 290,
                            "width": 400,
                            "height": 0,
                            "dashPattern": [6, 4],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.39, "g": 0.45, "b": 0.55}}],
                            "strokeWeight": 2,
                        },
                        {
                            "id": "700:22",
                            "type": "RECTANGLE",
                            "name": "渐变点框",
                            "cornerRadius": 6,
                            "x": 30,
                            "y": 310,
                            "width": 160,
                            "height": 60,
                            "dashPattern": [2, 3],
                            "strokes": [{"type": "SOLID", "color": {"r": 0.96, "g": 0.62, "b": 0.04}}],
                            "strokeWeight": 2,
                            "fills": [
                                {
                                    "type": "GRADIENT_LINEAR",
                                    "gradientStops": [
                                        {"position": 0, "color": {"r": 0.12, "g": 0.16, "b": 0.23, "a": 1}},
                                        {"position": 1, "color": {"r": 0.06, "g": 0.09, "b": 0.16, "a": 1}},
                                    ],
                                }
                            ],
                        },
                        {
                            "id": "700:23",
                            "type": "RECTANGLE",
                            "name": "设备图片",
                            "x": 210,
                            "y": 310,
                            "width": 120,
                            "height": 60,
                            "fills": [{"type": "IMAGE", "imageRef": "img_123"}],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
        ]

        wf = run_import_workflow("\n".join(doc_lines), options=ImportOptions(source="ardot"))
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        assert wf.spec_dict is not None and wf.report is not None and wf.validation is not None
        self.assertTrue(wf.validation["valid"], msg=f"Validation errors: {wf.validation}")

        spec = ScreenSpec.from_dict(wf.spec_dict)
        by_name = {w.name: w for w in spec.widgets}

        # Single-side bottom border emitted as borderless header + bottom line
        self.assertEqual(by_name["顶栏"].border_width, 0)
        self.assertIn("顶栏_bottom", by_name)
        self.assertEqual(by_name["顶栏_bottom"].type, "line")
        self.assertEqual(by_name["顶栏_bottom"].border_width, 2)

        # Stacked 2-line clock split into partial time + date with 18px & 13px preserved
        dt_t = by_name["时间主行"]
        dt_d = by_name["日期副行"]
        self.assertEqual(dt_t.type, "datetime")
        self.assertEqual(dt_t.font_size, 18)
        self.assertTrue(dt_t.bold)
        self.assertIs(dt_t.show_time, True)
        self.assertIs(dt_t.show_date, False)
        self.assertEqual(dt_t.time_format, "hh:mm:ss")
        self.assertEqual(dt_d.type, "datetime")
        self.assertEqual(dt_d.font_size, 13)
        self.assertIs(dt_d.show_date, True)
        self.assertIs(dt_d.show_time, False)
        self.assertEqual(dt_d.date_format, "yyyy-MM-dd")

        # Padded inputs and transparent bordered input background preserved
        str_inp = by_name["输入框_配方"]
        self.assertEqual(str_inp.type, "string_field")
        self.assertEqual(str_inp.padding_left, 16)
        num_inp = by_name["输入框_透明数值"]
        self.assertEqual(num_inp.type, "number_field")
        self.assertEqual(num_inp.bg_color, "transparent")
        self.assertEqual(num_inp.padding_right, 16)

        # Auto-detected horizontal & vertical progress bars with fill_color / bg_color / value
        pb_h = by_name["张力负载"]
        self.assertEqual(pb_h.type, "progress_bar")
        self.assertEqual(pb_h.bg_color, "#1F293B")
        self.assertEqual(pb_h.fill_color, "#21C45E")
        self.assertEqual(pb_h.color, "#FFFFFF")
        self.assertEqual(pb_h.value, 65.0)
        self.assertIs(pb_h.text_visible, True)
        pb_v = by_name["垂直液位"]
        self.assertEqual(pb_v.type, "progress_bar")
        self.assertEqual(pb_v.orientation, "vertical")
        self.assertEqual(pb_v.value, 70.0)
        self.assertIs(pb_v.text_visible, False)

        # Button folded + circular dot preserved (no silent drop!), non-geometric icon warned
        self.assertEqual(by_name["按钮_启动"].type, "button")
        self.assertIn("运行点", by_name)
        self.assertEqual(by_name["运行点"].type, "ellipse")

        # Dashed line & dotted gradient rect + explicit warnings (icon, gradient, image)
        self.assertEqual(by_name["虚线分隔"].border_style, "dashed")
        self.assertEqual(by_name["渐变点框"].border_style, "dotted")
        self.assertNotIn("设备图片", by_name)

        warns_joined = "\n".join(wf.report["warnings"])
        self.assertIn("复杂图标", warns_joined)
        self.assertIn("gradient", warns_joined.lower())
        self.assertIn("设备图片", warns_joined)

        # Full compilation & lossless roundtrip
        compiled = compile_screen(spec, target_version="V1R7C03SPC2")
        raw = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        parsed = self.adapter.parse_screen_copy(raw)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)
        # Badge pill + 2 padded inputs all lowered cleanly
        pnames = [w.object_name for w in parsed.widgets]
        self.assertIn("状态条_hmi_text_Frame", pnames)
        self.assertIn("输入框_配方_Frame", pnames)
        self.assertIn("输入框_透明数值_Frame", pnames)

    def test_p0_ardot_page_wrapped_jsonl_autolayout_guard_padding_dict_and_extra_props(self) -> None:
        page_doc = [
            {"_meta": {"version": "1.0"}},
            {
                "id": "0:1",
                "type": "PAGE",
                "name": "Page 1",
                "children": [
                    {
                        "id": "1:1",
                        "type": "FRAME",
                        "name": "测试页",
                        "x": 0,
                        "y": 0,
                        "width": 1024,
                        "height": 768,
                        "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}}],
                        "children": [
                            {
                                "id": "1:2",
                                "type": "TEXT",
                                "name": "页名文字",
                                "x": 400,
                                "y": 14,
                                "width": 200,
                                "height": 34,
                                "characters": "生产测试页",
                                "fontSize": 22,
                                "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.15, "b": 0.2}}],
                            },
                            {
                                "id": "1:3",
                                "type": "FRAME",
                                "name": "手动慢速",
                                "cornerRadius": 6,
                                "x": "auto",
                                "y": "auto",
                                "width": 140,
                                "height": 48,
                                "fills": [{"type": "SOLID", "color": {"r": 0.97, "g": 0.98, "b": 0.99}}],
                                "strokes": [{"type": "SOLID", "color": {"r": 0.62, "g": 0.71, "b": 0.78}}],
                                "children": [
                                    {
                                        "id": "1:4",
                                        "type": "TEXT",
                                        "name": "文字",
                                        "x": "auto",
                                        "y": "auto",
                                        "width": "hug_contents",
                                        "height": "hug_contents",
                                        "characters": "手动慢速",
                                        "fontSize": 13,
                                        "fills": [{"type": "SOLID", "color": {"r": 0.2, "g": 0.3, "b": 0.4}}],
                                    }
                                ],
                            },
                            {
                                "id": "1:5",
                                "type": "FRAME",
                                "name": "输入框-张力 [hmi:number_field]",
                                "cornerRadius": 6,
                                "padding": {"left": 12, "right": 10, "top": 0, "bottom": 0},
                                "x": 40,
                                "y": 180,
                                "width": 160,
                                "height": 42,
                                "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}}],
                                "strokes": [{"type": "SOLID", "color": {"r": 0.78, "g": 0.84, "b": 0.88}}],
                                "children": [
                                    {
                                        "id": "1:6",
                                        "type": "TEXT",
                                        "name": "值",
                                        "x": 0,
                                        "y": 10,
                                        "width": 160,
                                        "height": 22,
                                        "characters": "240.0",
                                        "fontSize": 14,
                                        "textAlignHorizontal": "RIGHT",
                                        "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.15, "b": 0.2}}],
                                    }
                                ],
                            },
                            {
                                "id": "1:7",
                                "type": "VECTOR",
                                "name": "指针",
                                "x": 300,
                                "y": 200,
                                "width": 8,
                                "height": 80,
                                "strokes": [{"type": "SOLID", "color": {"r": 0.09, "g": 0.16, "b": 0.24}}],
                            },
                            {
                                "id": "1:8",
                                "type": "FRAME",
                                "name": "隐藏自动布局层",
                                "visible": False,
                                "x": "auto",
                                "y": "auto",
                                "width": "fill_container",
                                "height": 40,
                                "children": [
                                    {
                                        "id": "1:9",
                                        "type": "TEXT",
                                        "name": "隐藏文字",
                                        "x": "auto",
                                        "y": "auto",
                                        "width": "hug_contents",
                                        "height": "hug_contents",
                                        "characters": "隐藏",
                                    }
                                ],
                            },
                        ],
                    }
                ],
            },
        ]
        layout_doc = {
            "id": "1:1",
            "bounds": {"x": 0, "y": 0, "width": 1024, "height": 768},
            "children": [
                {
                    "id": "1:3",
                    "bounds": {"x": 40, "y": 100, "width": 140, "height": 48},
                    "children": [
                        {"id": "1:4", "bounds": {"x": 80, "y": 116, "width": 60, "height": 16}}
                    ],
                }
            ],
        }
        extra_props_doc = [
            {"_meta": {"nodes": 1}},
            {
                "id": "0:1",
                "type": "PAGE",
                "children": [
                    {
                        "id": "1:1",
                        "children": [
                            {
                                "id": "1:3",
                                "type": "FRAME",
                                "dashPattern": [4, 3],
                                "strokeWeight": 1,
                                "strokeTopWeight": 0,
                                "strokeRightWeight": 0,
                                "strokeBottomWeight": 0,
                                "strokeLeftWeight": 0,
                                "children": "...",
                            },
                            {
                                "id": "1:7",
                                "type": "VECTOR",
                                "dashPattern": [],
                                "strokeWeight": 4,
                            },
                        ],
                    }
                ],
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch_path = root / "batch_read_0_1.jsonl"
            layout_path = root / "capture_layout_1_1.json"
            props_path = root / "batch_read_props_0_1.jsonl"
            batch_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in page_doc), encoding="utf-8")
            layout_path.write_text(json.dumps(layout_doc, ensure_ascii=False), encoding="utf-8")
            props_path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in extra_props_doc), encoding="utf-8")

            # 1) Missing capture_layout on visible Auto Layout must fail fast at extract_ir
            wf_missing_layout = run_import_workflow(
                str(batch_path),
                options=ImportOptions(source="auto", target_width=1024, target_height=768, fit_mode="strict"),
            )
            self.assertFalse(wf_missing_layout.ok)
            self.assertEqual(wf_missing_layout.stages[-1]["stage"], "extract_ir")
            self.assertIn("Unresolved Auto Layout bounds on 2 visible node(s)", wf_missing_layout.error or "")
            self.assertIn("capture_layout", wf_missing_layout.error or "")

            # 2) File + layout WITHOUT extra_props succeeds (hidden auto-layout 1:8/1:9 ignored) and emits stroke meta warning
            wf_no_props = run_import_workflow(
                str(batch_path),
                options=ImportOptions(
                    source="auto",
                    target_width=1024,
                    target_height=768,
                    fit_mode="strict",
                    layout_payload=str(layout_path),
                ),
            )
            self.assertTrue(wf_no_props.ok, msg=f"Error: {wf_no_props.error}")
            self.assertEqual(wf_no_props.source_tool, "ardot")
            assert wf_no_props.report is not None and wf_no_props.spec_dict is not None
            self.assertTrue(
                any("lack strokeWeight/dashPattern metadata" in w for w in wf_no_props.report["warnings"]),
                msg=f"Expected missing stroke meta warning in {wf_no_props.report['warnings']}",
            )
            no_props_by_name = {w.name: w for w in ScreenSpec.from_dict(wf_no_props.spec_dict).widgets}
            # Ardot dict padding {"left": 12, "right": 10} survives into right-aligned number_field padding_right=10
            self.assertEqual(no_props_by_name["输入框_张力_hmi_number_field"].padding_right, 10)
            self.assertIsNone(no_props_by_name["手动慢速"].border_style)

            # 3) Directory auto-discovery picks up batch_read_0_1.jsonl + capture_layout + props, merges dashPattern & strokeWeight
            wf_dir = run_import_workflow(
                str(root),
                options=ImportOptions(source="auto", target_width=1024, target_height=768, fit_mode="strict"),
            )
            self.assertTrue(wf_dir.ok, msg=f"Dir error: {wf_dir.error}")
            assert wf_dir.report is not None and wf_dir.spec_dict is not None
            self.assertFalse(any("lack strokeWeight/dashPattern metadata" in w for w in wf_dir.report["warnings"]))
            dir_spec = ScreenSpec.from_dict(wf_dir.spec_dict)
            dir_by_name = {w.name: w for w in dir_spec.widgets}
            self.assertEqual(dir_by_name["手动慢速"].type, "button")
            self.assertEqual(dir_by_name["手动慢速"].border_style, "dashed")
            self.assertEqual(dir_by_name["指针"].type, "line")
            self.assertEqual(dir_by_name["指针"].border_width, 4)

            compiled = compile_screen(dir_spec, target_version="V1R7C03SPC2")
            raw_copy = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
            parsed = self.adapter.parse_screen_copy(raw_copy)
            btn_parsed = next(w for w in parsed.widgets if w.object_name == "手动慢速")
            qss_prop = next(p.value for p in btn_parsed.props if p.key == "styleSheet")
            self.assertIn("dashed", str(qss_prop))

            # 4) MCP `itp_import_design` with `layout` and `extra_props`
            mcp = MCPDispatcher()
            call_res = mcp.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_import_design",
                        "arguments": {
                            "path": str(batch_path),
                            "layout": str(layout_path),
                            "extra_props": str(props_path),
                            "canvas": "1024x768",
                            "fit_mode": "strict",
                        },
                    },
                }
            )
            assert call_res is not None
            self.assertFalse(call_res["result"]["isError"])
            mcp_payload = json.loads(call_res["result"]["content"][0]["text"])
            self.assertTrue(mcp_payload["ok"])
            mcp_by_name = {w.name: w for w in ScreenSpec.from_dict(mcp_payload["spec_dict"]).widgets}
            self.assertEqual(mcp_by_name["手动慢速"].border_style, "dashed")

    def test_html_mixed_text_flex_centering_and_button_semantics(self) -> None:
        from itpeasy.importers.dom_collector import find_browser_executable
        from itpeasy.importers.workflow import execute_import_request

        if find_browser_executable() is None:
            self.skipTest("Headless Edge/Chrome not available")

        html = """<!doctype html>
<html><head><meta charset="utf-8"><style>
* { margin:0; padding:0; box-sizing:border-box; }
html, body { width:1024px; height:768px; background:#E9EDF3; font-family:"Microsoft YaHei",sans-serif; }
.pill { position:absolute; left:650px; top:18px; width:90px; height:30px; display:flex; align-items:center; gap:6px; padding:0 10px; background:#317F92; color:#fff; border-radius:15px; font-size:12px; }
.dot { width:7px; height:7px; border-radius:50%; background:#4ADE80; }
.lab { position:absolute; left:16px; top:120px; width:200px; height:64px; background:#DCE9F0; color:#0F4C5C; display:flex; flex-direction:column; align-items:center; justify-content:center; font-size:13px; }
.lab .unit { font-size:11px; color:#3D6B7A; }
.mbtn { position:absolute; left:240px; top:130px; width:80px; height:36px; background:#FBFDFF; border:1px solid #D5E3EE; border-radius:8px; color:#1F2937; font-size:15px; display:flex; align-items:center; justify-content:center; }
.yinp { position:absolute; left:340px; top:130px; width:110px; height:36px; background:#FFF7D6; border-radius:8px; color:#8A5A00; font-size:16px; display:flex; align-items:center; justify-content:center; }
</style></head>
<body>
  <div class="pill"><span class="dot"></span>运行中</div>
  <div class="lab">基础张力<div class="unit">N/m</div></div>
  <div class="mbtn">M05</div>
  <div class="yinp">108</div>
</body></html>"""
        with tempfile.TemporaryDirectory(prefix="itpeasy_html_mix_") as tmp:
            hp = Path(tmp) / "page.html"
            hp.write_text(html, encoding="utf-8")
            res = execute_import_request(
                {"source": "html", "path": str(hp), "canvas": "1024x768", "fit_mode": "fit"}
            ).to_dict()
            self.assertTrue(res["ok"], res)
            ws = res["spec_dict"]["widgets"]
            by_text = {w.get("text"): w for w in ws if w.get("text")}
            self.assertIn("运行中", by_text)
            self.assertIn("基础张力", by_text)
            self.assertIn("N/m", by_text)
            self.assertEqual(by_text["基础张力"]["align"], "center")
            self.assertEqual(by_text["M05"]["type"], "button")
            self.assertEqual(by_text["M05"]["align"], "center")
            self.assertEqual(by_text["108"]["align"], "center")

    def test_ardot_small_tree_data_nodes_wrapper_unwraps_cleanly(self) -> None:
        from itpeasy.importers.workflow import execute_import_request

        wrapped = {
            "success": True,
            "data": {
                "nodes": [
                    {
                        "id": "3:7",
                        "type": "FRAME",
                        "name": "画面5",
                        "x": 0,
                        "y": 0,
                        "width": 1024,
                        "height": 768,
                        "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
                        "children": [
                            {
                                "id": "3:8",
                                "type": "TEXT",
                                "name": "标题",
                                "x": 40,
                                "y": 24,
                                "width": 200,
                                "height": 32,
                                "characters": "机型配置已保存",
                                "fontSize": 22,
                                "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.14, "b": 0.2}, "opacity": 1.0}],
                            }
                        ],
                    }
                ]
            },
        }
        res = execute_import_request(
            {"source": "ardot", "payload": wrapped, "canvas": "1024x768", "fit_mode": "strict"}
        ).to_dict()
        self.assertTrue(res["ok"], res)
        texts = [w.get("text") for w in res["spec_dict"]["widgets"] if w.get("text")]
        self.assertIn("机型配置已保存", texts)

    def test_centered_badge_text_promotes_to_symmetric_center_align(self) -> None:
        from itpeasy.importers.workflow import execute_import_request

        tree = {
            "id": "1:1",
            "type": "FRAME",
            "name": "画面1 · 收卷配置",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
            "children": [
                # Case 1: 29x29 circle step badge with default left-aligned auto-width digit "1"
                {
                    "id": "1:10",
                    "type": "ELLIPSE",
                    "name": "序号1",
                    "x": 40,
                    "y": 86.5,
                    "width": 29,
                    "height": 29,
                    "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.40, "b": 0.64}, "opacity": 1.0}],
                },
                {
                    "id": "1:11",
                    "type": "TEXT",
                    "name": "step_num_1",
                    "x": 50.5,
                    "y": 92,
                    "width": 8,
                    "height": 18,
                    "characters": "1",
                    "fontSize": 13,
                    "textAlignHorizontal": "LEFT",
                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                },
                # Case 2: 26x26 rounded-square badge with numeric "1"
                {
                    "id": "1:20",
                    "type": "FRAME",
                    "name": "序号徽标",
                    "x": 40,
                    "y": 154,
                    "width": 26,
                    "height": 26,
                    "cornerRadius": 7,
                    "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.40, "b": 0.64}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "1:21",
                            "type": "TEXT",
                            "name": "sq_num_1",
                            "x": 49,
                            "y": 158,
                            "width": 8,
                            "height": 18,
                            "characters": "1",
                            "fontSize": 13,
                            "textAlignHorizontal": "LEFT",
                            "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                        }
                    ],
                },
                # Case 3: tiny 18x18 circle badge with fs=10 digit "1"
                {
                    "id": "1:30",
                    "type": "ELLIPSE",
                    "name": "序号徽标_2",
                    "x": 48,
                    "y": 484,
                    "width": 18,
                    "height": 18,
                    "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.40, "b": 0.64}, "opacity": 1.0}],
                },
                {
                    "id": "1:31",
                    "type": "TEXT",
                    "name": "tiny_num_1",
                    "x": 54,
                    "y": 486,
                    "width": 6,
                    "height": 14,
                    "characters": "1",
                    "fontSize": 10,
                    "textAlignHorizontal": "LEFT",
                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                },
                # Negative guard: status pill with leading green dot + text must NOT center text over dot
                {
                    "id": "1:40",
                    "type": "FRAME",
                    "name": "状态胶囊",
                    "x": 650,
                    "y": 18,
                    "width": 84,
                    "height": 30,
                    "cornerRadius": 15,
                    "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.5, "b": 0.58}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "1:41",
                            "type": "ELLIPSE",
                            "name": "绿点",
                            "x": 662,
                            "y": 29,
                            "width": 8,
                            "height": 8,
                            "fills": [{"type": "SOLID", "color": {"r": 0.2, "g": 0.85, "b": 0.4}, "opacity": 1.0}],
                        },
                        {
                            "id": "1:42",
                            "type": "TEXT",
                            "name": "状态文案",
                            "x": 676,
                            "y": 24,
                            "width": 44,
                            "height": 18,
                            "characters": "运行中",
                            "fontSize": 12,
                            "textAlignHorizontal": "LEFT",
                            "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                        },
                    ],
                },
            ],
        }
        res = execute_import_request(
            {"source": "ardot", "payload": tree, "canvas": "1024x768", "fit_mode": "strict"}
        ).to_dict()
        self.assertTrue(res["ok"], res)
        by_name = {w["name"]: w for w in res["spec_dict"]["widgets"]}

        # Case 1: exact 29x29 circle center (54.5, 101.0)
        w1 = by_name["step_num_1"]
        self.assertEqual(w1["align"], "center")
        self.assertAlmostEqual(w1["x"] + w1["width"] / 2.0, 54.5, delta=0.2)
        self.assertAlmostEqual(w1["y"] + w1["height"] / 2.0, 101.0, delta=0.2)

        # Case 2: exact 26x26 square badge center (53.0, 167.0)
        w2 = by_name["sq_num_1"]
        self.assertEqual(w2["align"], "center")
        self.assertAlmostEqual(w2["x"] + w2["width"] / 2.0, 53.0, delta=0.2)
        self.assertAlmostEqual(w2["y"] + w2["height"] / 2.0, 167.0, delta=0.2)

        # Case 3: exact 18x18 tiny circle center (57.0, 493.0)
        w3 = by_name["tiny_num_1"]
        self.assertEqual(w3["align"], "center")
        self.assertAlmostEqual(w3["x"] + w3["width"] / 2.0, 57.0, delta=0.2)
        self.assertAlmostEqual(w3["y"] + w3["height"] / 2.0, 493.0, delta=0.2)

        # Negative guard: pill with leading dot preserves left align
        w_pill = by_name["状态文案"]
        self.assertEqual(w_pill["align"], "left")

    def test_semantic_controls_steppers_option_rows_number_fields_and_static_badges(self) -> None:
        from itpeasy.importers.workflow import execute_import_request

        # Intentionally mix Chinese names AND completely anonymous Frame/Rect names
        tree = {
            "id": "2:0",
            "type": "FRAME",
            "name": "控件语义测试",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
            "children": [
                # 1. Static status pill (must NOT become button!)
                {
                    "id": "2:1",
                    "type": "FRAME",
                    "name": "状态胶囊",
                    "x": 880,
                    "y": 20,
                    "width": 110,
                    "height": 30,
                    "cornerRadius": 6,
                    "fills": [{"type": "SOLID", "color": {"r": 0.14, "g": 0.28, "b": 0.42}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "2:2",
                            "type": "TEXT",
                            "name": "t_status",
                            "x": 900,
                            "y": 26,
                            "width": 70,
                            "height": 18,
                            "characters": "机型未配置",
                            "fontSize": 12,
                            "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}, "opacity": 1.0}],
                        }
                    ],
                },
                # 2. Compact 24x26 anonymous stepper trio: [-] [1] [+] (zero semantic names!)
                {
                    "id": "2:10",
                    "type": "FRAME",
                    "name": "Frame_A",
                    "x": 152,
                    "y": 510,
                    "width": 24,
                    "height": 26,
                    "cornerRadius": 5,
                    "fills": [{"type": "SOLID", "color": {"r": 0.97, "g": 0.98, "b": 0.99}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.84, "g": 0.87, "b": 0.91}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "2:11",
                            "type": "TEXT",
                            "name": "t_minus",
                            "x": 160,
                            "y": 514,
                            "width": 8,
                            "height": 18,
                            "characters": "−",
                            "fontSize": 14,
                            "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.2, "b": 0.3}, "opacity": 1.0}],
                        }
                    ],
                },
                {
                    "id": "2:12",
                    "type": "FRAME",
                    "name": "Frame_B",
                    "x": 179,
                    "y": 510,
                    "width": 28,
                    "height": 26,
                    "cornerRadius": 5,
                    "fills": [{"type": "SOLID", "color": {"r": 0.92, "g": 0.95, "b": 0.98}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.71, "g": 0.82, "b": 0.91}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "2:13",
                            "type": "TEXT",
                            "name": "t_val",
                            "x": 189,
                            "y": 514,
                            "width": 8,
                            "height": 18,
                            "characters": "1",
                            "fontSize": 13,
                            "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.4, "b": 0.64}, "opacity": 1.0}],
                        }
                    ],
                },
                {
                    "id": "2:14",
                    "type": "FRAME",
                    "name": "Frame_C",
                    "x": 210,
                    "y": 510,
                    "width": 24,
                    "height": 26,
                    "cornerRadius": 5,
                    "fills": [{"type": "SOLID", "color": {"r": 0.97, "g": 0.98, "b": 0.99}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.84, "g": 0.87, "b": 0.91}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "2:15",
                            "type": "TEXT",
                            "name": "t_plus",
                            "x": 218,
                            "y": 514,
                            "width": 8,
                            "height": 18,
                            "characters": "+",
                            "fontSize": 14,
                            "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.2, "b": 0.3}, "opacity": 1.0}],
                        }
                    ],
                },
                # 3. Anonymous horizontal consecutive numeric option buttons: [1] [2] [3] [4]
                *[
                    {
                        "id": f"2:{30 + k}",
                        "type": "FRAME",
                        "name": f"Box_{k}",
                        "x": 58 + (k - 1) * 82,
                        "y": 258,
                        "width": 74,
                        "height": 40,
                        "cornerRadius": 8,
                        "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                        "strokes": [{"type": "SOLID", "color": {"r": 0.84, "g": 0.87, "b": 0.91}, "opacity": 1.0}],
                        "strokeWeight": 1,
                        "children": [
                            {
                                "id": f"2:{40 + k}",
                                "type": "TEXT",
                                "name": f"opt_{k}",
                                "x": 91 + (k - 1) * 82,
                                "y": 269,
                                "width": 8,
                                "height": 18,
                                "characters": str(k),
                                "fontSize": 15,
                                "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.2, "b": 0.3}, "opacity": 1.0}],
                            }
                        ],
                    }
                    for k in range(1, 5)
                ],
                # 4. Warm-yellow read-only numeric display (0.31) -> number_field + editMode=Output
                {
                    "id": "2:60",
                    "type": "FRAME",
                    "name": "Frame_Readout",
                    "x": 400,
                    "y": 400,
                    "width": 120,
                    "height": 34,
                    "cornerRadius": 6,
                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 0.973, "b": 0.847}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.94, "g": 0.88, "b": 0.62}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "2:61",
                            "type": "TEXT",
                            "name": "t_ro",
                            "x": 445,
                            "y": 408,
                            "width": 30,
                            "height": 18,
                            "characters": "0.31",
                            "fontSize": 14,
                            "fills": [{"type": "SOLID", "color": {"r": 0.48, "g": 0.33, "b": 0.0}, "opacity": 1.0}],
                        }
                    ],
                },
                # 5. Tiny borderless 26x26 step badge "1" -> stays card + centered text (NOT number_field!)
                {
                    "id": "2:70",
                    "type": "FRAME",
                    "name": "序号徽标",
                    "x": 40,
                    "y": 154,
                    "width": 26,
                    "height": 26,
                    "cornerRadius": 7,
                    "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.40, "b": 0.64}, "opacity": 1.0}],
                    "children": [
                        {
                            "id": "2:71",
                            "type": "TEXT",
                            "name": "badge_one",
                            "x": 49,
                            "y": 158,
                            "width": 8,
                            "height": 18,
                            "characters": "1",
                            "fontSize": 13,
                            "fills": [{"type": "SOLID", "color": {"r": 1, "g": 1, "b": 1}, "opacity": 1.0}],
                        }
                    ],
                },
            ],
        }
        res = execute_import_request(
            {"source": "ardot", "payload": tree, "canvas": "1024x768", "fit_mode": "strict"}
        ).to_dict()
        self.assertTrue(res["ok"], res)
        by_name = {w["name"]: w for w in res["spec_dict"]["widgets"]}

        # Static pill is NOT a button
        self.assertNotEqual(by_name["状态胶囊"]["type"], "button")

        # Anonymous 24x26 stepper trio -> button, number_field (InOutput), button
        self.assertEqual(by_name["Frame_A"]["type"], "button")
        self.assertEqual(by_name["Frame_A"]["text"], "−")
        self.assertEqual(by_name["Frame_B"]["type"], "number_field")
        self.assertEqual(by_name["Frame_B"]["decimals"], 0)
        self.assertEqual(by_name["Frame_B"]["extra"].get("editMode"), "InOutput")
        self.assertEqual(by_name["Frame_C"]["type"], "button")
        self.assertEqual(by_name["Frame_C"]["text"], "+")

        # Anonymous consecutive option boxes 1..4 -> button
        for k in range(1, 5):
            self.assertEqual(by_name[f"Box_{k}"]["type"], "button")
            self.assertEqual(by_name[f"Box_{k}"]["align"], "center")

        # Warm-yellow readout -> number_field with editMode=Output & decimals=2
        ro = by_name["Frame_Readout"]
        self.assertEqual(ro["type"], "number_field")
        self.assertEqual(ro["decimals"], 2)
        self.assertEqual(ro["extra"].get("editMode"), "Output")

        # Tiny borderless 26x26 badge -> stays card + centered text, NOT number_field
        self.assertEqual(by_name["序号徽标"]["type"], "card")
        self.assertEqual(by_name["badge_one"]["type"], "text")
        self.assertEqual(by_name["badge_one"]["align"], "center")

    def test_ambiguous_widget_types_emit_questions_and_honor_user_decisions(self) -> None:
        tree = {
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
                    "cornerRadius": 8,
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
                },
                {
                    "id": "30:4",
                    "name": "panel_y",
                    "type": "FRAME",
                    "x": 240,
                    "y": 40,
                    "width": 200,
                    "height": 48,
                    "cornerRadius": 4,
                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.81, "g": 0.88, "b": 0.93}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "30:5",
                            "name": "label_y",
                            "type": "TEXT",
                            "x": 300,
                            "y": 52,
                            "width": 80,
                            "height": 24,
                            "characters": "85.0",
                            "fontSize": 15,
                            "textAlignHorizontal": "CENTER",
                            "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
                        }
                    ],
                },
                {
                    "id": "30:6",
                    "name": "panel_z",
                    "type": "FRAME",
                    "x": 40,
                    "y": 120,
                    "width": 200,
                    "height": 48,
                    "cornerRadius": 6,
                    "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}],
                    "strokes": [{"type": "SOLID", "color": {"r": 0.81, "g": 0.88, "b": 0.93}, "opacity": 1.0}],
                    "strokeWeight": 1,
                    "children": [
                        {
                            "id": "30:7",
                            "name": "label_z",
                            "type": "TEXT",
                            "x": 90,
                            "y": 132,
                            "width": 100,
                            "height": 24,
                            "characters": "材料类型",
                            "fontSize": 15,
                            "textAlignHorizontal": "CENTER",
                            "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.16, "b": 0.24}, "opacity": 1.0}],
                        }
                    ],
                },
            ],
        }

        auto = run_import_workflow(
            tree,
            options=ImportOptions(source="ardot", stop_after="map_to_dsl"),
        )
        self.assertTrue(auto.ok, auto.error)
        questions = auto.report["classification_questions"]
        by_source = {q["source_id"]: q for q in questions}
        self.assertIn("30:2", by_source)
        self.assertIn("30:4", by_source)
        self.assertIn("30:6", by_source)
        self.assertEqual(by_source["30:2"]["candidates"], ["button", "text"])
        self.assertEqual(by_source["30:2"]["recommended"], "button")
        self.assertEqual(by_source["30:4"]["current_guess"], "number_field")
        self.assertEqual(by_source["30:4"]["recommended"], "number_field")
        auto_widgets = {w["name"]: w for w in auto.spec_dict["widgets"]}
        self.assertEqual(auto_widgets["panel_x"]["type"], "button")
        self.assertEqual(auto_widgets["panel_y"]["type"], "number_field")
        self.assertEqual(auto_widgets["panel_z"]["type"], "button")

        decided = run_import_workflow(
            tree,
            options=ImportOptions(
                source="ardot",
                stop_after="map_to_dsl",
                type_decisions={
                    "30:2": "text",
                    "30:4": "number_field:output",
                    "30:6": "symbolic_io_field",
                },
            ),
        )
        self.assertTrue(decided.ok, decided.error)
        self.assertEqual(decided.report["classification_questions"], [])
        widgets = {w["name"]: w for w in decided.spec_dict["widgets"]}
        self.assertEqual(widgets["panel_x"]["type"], "text")
        self.assertEqual(widgets["panel_x"]["text"], "运行")
        self.assertEqual(widgets["panel_y"]["type"], "number_field")
        self.assertEqual(widgets["panel_y"]["extra"].get("editMode"), "Output")
        self.assertEqual(widgets["panel_z"]["type"], "symbolic_io_field")
        self.assertEqual(widgets["panel_z"]["text"], "材料类型")

    def test_transparent_numeric_displays_and_inputs_are_not_static_text(self) -> None:
        tree = {
            "id": "40:1",
            "name": "主画面",
            "type": "FRAME",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": [{"type": "SOLID", "color": {"r": 0.93, "g": 0.95, "b": 0.97}, "opacity": 1.0}],
            "children": [
                # KPI: caption above + transparent centered number -> read-only display
                {"id": "40:10", "name": "cap", "type": "TEXT", "x": 100, "y": 90, "width": 80, "height": 18,
                 "characters": "实际长度", "fontSize": 12,
                 "fills": [{"type": "SOLID", "color": {"r": 0.3, "g": 0.3, "b": 0.3}, "opacity": 1.0}]},
                {"id": "40:11", "name": "val_kpi", "type": "TEXT", "x": 100, "y": 112, "width": 80, "height": 28,
                 "characters": "320.5", "fontSize": 22, "textAlignHorizontal": "CENTER",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.2, "b": 0.3}, "opacity": 1.0}]},
                # Table row: "长度：" caption + right-aligned transparent number
                {"id": "40:20", "name": "lbl_row", "type": "TEXT", "x": 300, "y": 220, "width": 80, "height": 24,
                 "characters": "长度：", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:21", "name": "val_row", "type": "TEXT", "x": 420, "y": 220, "width": 90, "height": 24,
                 "characters": "280", "fontSize": 14, "textAlignHorizontal": "RIGHT",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Unit-suffixed transparent number
                {"id": "40:22", "name": "val_unit", "type": "TEXT", "x": 420, "y": 260, "width": 60, "height": 24,
                 "characters": "15.0", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:23", "name": "unit_mm", "type": "TEXT", "x": 484, "y": 260, "width": 24, "height": 24,
                 "characters": "mm", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Step badge must stay static text and must NOT raise a question
                {"id": "40:30", "name": "序号1", "type": "ELLIPSE", "x": 600, "y": 300, "width": 29, "height": 29,
                 "fills": [{"type": "SOLID", "color": {"r": 0.08, "g": 0.4, "b": 0.64}, "opacity": 1.0}]},
                {"id": "40:31", "name": "badge_num", "type": "TEXT", "x": 610.5, "y": 305, "width": 8, "height": 18,
                 "characters": "1", "fontSize": 13, "textAlignHorizontal": "CENTER",
                 "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1.0}]},
                # Weak centered number with no label -> text + user confirmation question
                {"id": "40:40", "name": "weak_num", "type": "TEXT", "x": 700, "y": 400, "width": 50, "height": 24,
                 "characters": "2024", "fontSize": 14, "textAlignHorizontal": "CENTER",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Named transparent inputs (no border/fill) must still be fields
                {"id": "40:50", "name": "输入_1", "type": "TEXT", "x": 700, "y": 500, "width": 90, "height": 24,
                 "characters": "85.0", "fontSize": 14, "textAlignHorizontal": "RIGHT",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:51", "name": "输入名称", "type": "TEXT", "x": 700, "y": 540, "width": 120, "height": 24,
                 "characters": "配方A", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Borderless character value with a colon caption -> ask string_field/text
                {"id": "40:60", "name": "lbl_cpp", "type": "TEXT", "x": 700, "y": 620, "width": 90, "height": 24,
                 "characters": "配方名称：", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:61", "name": "val_cpp", "type": "TEXT", "x": 800, "y": 620, "width": 60, "height": 24,
                 "characters": "CPP", "fontSize": 14, "textAlignHorizontal": "RIGHT",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Right-aligned character value in a table row (label on the left, no colon)
                {"id": "40:62", "name": "lbl_state", "type": "TEXT", "x": 700, "y": 660, "width": 40, "height": 24,
                 "characters": "状态", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:63", "name": "val_state", "type": "TEXT", "x": 800, "y": 660, "width": 80, "height": 24,
                 "characters": "运行中", "fontSize": 14, "textAlignHorizontal": "RIGHT",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                # Borderless time display -> ask datetime / string_field / text
                {"id": "40:70", "name": "lbl_time", "type": "TEXT", "x": 700, "y": 700, "width": 60, "height": 24,
                 "characters": "时间：", "fontSize": 14,
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
                {"id": "40:71", "name": "val_time", "type": "TEXT", "x": 820, "y": 700, "width": 80, "height": 24,
                 "characters": "16:42", "fontSize": 14, "textAlignHorizontal": "RIGHT",
                 "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}, "opacity": 1.0}]},
            ],
        }

        res = run_import_workflow(
            tree, options=ImportOptions(source="ardot", stop_after="map_to_dsl")
        )
        self.assertTrue(res.ok, res.error)
        by_name = {w["name"]: w for w in res.spec_dict["widgets"]}

        kpi = by_name["val_kpi"]
        self.assertEqual(kpi["type"], "number_field")
        self.assertEqual(kpi["extra"].get("editMode"), "Output")
        self.assertEqual(kpi["bg_color"], "transparent")
        self.assertEqual(kpi["border_width"], 0)
        self.assertEqual(kpi["border_radius"], 0)

        row = by_name["val_row"]
        self.assertEqual(row["type"], "number_field")
        self.assertEqual(row["extra"].get("editMode"), "Output")
        self.assertEqual(row["align"], "right")

        self.assertEqual(by_name["val_unit"]["type"], "number_field")
        self.assertEqual(by_name["cap"]["type"], "text")
        self.assertEqual(by_name["lbl_row"]["type"], "text")
        self.assertEqual(by_name["unit_mm"]["type"], "text")

        self.assertEqual(by_name["badge_num"]["type"], "text")
        self.assertEqual(by_name["weak_num"]["type"], "text")
        questions = {q["source_id"]: q for q in res.report["classification_questions"]}
        self.assertNotIn("40:31", questions)
        self.assertIn("40:40", questions)
        self.assertEqual(questions["40:40"]["candidates"], ["number_field:output", "number_field", "text"])
        self.assertEqual(questions["40:40"]["recommended"], "number_field:output")

        self.assertEqual(by_name["输入_1"]["type"], "number_field")
        self.assertEqual(by_name["输入名称"]["type"], "string_field")

        # Borderless character values are not frozen as text: they raise a question.
        self.assertEqual(by_name["val_cpp"]["type"], "text")
        self.assertEqual(by_name["val_state"]["type"], "text")
        self.assertIn("40:61", questions)
        self.assertEqual(questions["40:61"]["reason"], "value_like_string_text")
        self.assertEqual(
            questions["40:61"]["candidates"], ["string_field", "symbolic_io_field", "text"]
        )
        self.assertEqual(questions["40:61"]["recommended"], "string_field")
        self.assertIn("40:63", questions)
        self.assertEqual(questions["40:63"]["reason"], "value_like_string_text")
        self.assertIn("40:71", questions)
        self.assertEqual(questions["40:71"]["reason"], "value_like_datetime_text")
        self.assertEqual(
            questions["40:71"]["candidates"], ["datetime", "string_field", "text"]
        )
        self.assertEqual(questions["40:71"]["recommended"], "datetime")
        # Plain labels/captions must not raise questions.
        self.assertNotIn("40:10", questions)
        self.assertNotIn("40:20", questions)
        self.assertNotIn("40:60", questions)
        self.assertNotIn("40:62", questions)

    def test_decision_types_cover_full_profile_widget_catalog(self) -> None:
        from itpeasy.importers.mapper import DECISION_TYPES
        from itpeasy.version.registry import ProfileRegistry

        resolution = ProfileRegistry().resolve("V1R7C03SPC2")
        self.assertIsNotNone(resolution.adapter)
        catalog = set(resolution.adapter.load_widget_catalog())
        self.assertEqual(len(catalog), 59)
        self.assertEqual(catalog - set(DECISION_TYPES), set())
        self.assertIn("symbolic_io_field", DECISION_TYPES)


if __name__ == "__main__":
    unittest.main()
