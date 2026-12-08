"""Cross-tool visual fidelity tests for Ardot, Figma, Google Stitch, and HTML/Tailwind importers."""

from __future__ import annotations

import json
import unittest

from itpeasy.dsl.models import ScreenSpec
from itpeasy.importers import ImportOptions, run_import_workflow
from itpeasy.importers.sources.html_stitch import _page_from_dom_dict
from itpeasy.mcp_server.server import MCPDispatcher


class TestCrossToolImporterFidelity(unittest.TestCase):
    def test_ardot_truncated_subtree_guard_and_stitching(self) -> None:
        truncated_payload = [
            {"_meta": {"nodes": 1}},
            {
                "id": "1:1",
                "type": "FRAME",
                "name": "页面 · 生产操作",
                "x": 0,
                "y": 0,
                "width": 1024,
                "height": 768,
                "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}, "opacity": 1}],
                "children": [
                    {
                        "id": "7:77",
                        "type": "FRAME",
                        "name": "数值行",
                        "x": "auto",
                        "y": "auto",
                        "width": "hug_contents",
                        "height": "hug_contents",
                        "children": "...",
                    }
                ],
            },
        ]
        layout_doc = {
            "id": "1:1",
            "bounds": {"x": 0, "y": 0, "width": 1024, "height": 768},
            "children": [
                {
                    "id": "7:77",
                    "bounds": {"x": 34, "y": 200, "width": 200, "height": 52},
                    "children": [
                        {"id": "3:1048", "bounds": {"x": 34, "y": 202, "width": 115, "height": 48}},
                        {"id": "7:44", "bounds": {"x": 152, "y": 230, "width": 44, "height": 18}},
                    ],
                }
            ],
        }

        # 1) Without stitched subtree, extract_ir MUST fail fast instead of silently dropping 320.0
        wf_fail = run_import_workflow(
            truncated_payload,
            options=ImportOptions(source="ardot", target_width=1024, target_height=768, layout_payload=layout_doc),
        )
        self.assertFalse(wf_fail.ok)
        self.assertEqual(wf_fail.stages[-1]["stage"], "extract_ir")
        self.assertIn("Truncated subtrees", wf_fail.error or "")
        self.assertIn("7:77 (数值行)", wf_fail.error or "")

        # 1b) Stripped properties-only extra_props (lacking name/characters/geometry) must NOT mask truncation
        stripped_props = {
            "id": "7:77",
            "type": "FRAME",
            "strokeWeight": 1,
            "children": [{"id": "3:1048", "type": "TEXT", "strokeWeight": 1, "opacity": 1}],
        }
        wf_fail_stripped = run_import_workflow(
            truncated_payload,
            options=ImportOptions(
                source="ardot",
                target_width=1024,
                target_height=768,
                layout_payload=layout_doc,
                extra_props_payload=stripped_props,
            ),
        )
        self.assertFalse(wf_fail_stripped.ok)
        self.assertIn("Truncated subtrees", wf_fail_stripped.error or "")

        # 2) Passing the fetched subtree via extra_props stitches children automatically
        stitched_sub = {
            "id": "7:77",
            "type": "FRAME",
            "name": "数值行",
            "children": [
                {
                    "id": "3:1048",
                    "type": "TEXT",
                    "name": "数值",
                    "characters": "320.0",
                    "fontSize": 42,
                    "fontName": {"family": "Inter", "style": "SemiBold"},
                    "fills": [{"type": "SOLID", "color": {"r": 0.055, "g": 0.306, "b": 0.478}, "opacity": 1}],
                    "x": "auto",
                    "y": "auto",
                    "width": "hug_contents",
                    "height": "hug_contents",
                },
                {
                    "id": "7:44",
                    "type": "TEXT",
                    "name": "单位",
                    "characters": "m/min",
                    "fontSize": 12,
                    "fontName": {"family": "Inter", "style": "Regular"},
                    "fills": [{"type": "SOLID", "color": {"r": 0.435, "g": 0.506, "b": 0.58}, "opacity": 1}],
                    "x": "auto",
                    "y": "auto",
                    "width": "hug_contents",
                    "height": "hug_contents",
                },
            ],
        }
        wf_ok = run_import_workflow(
            truncated_payload,
            options=ImportOptions(
                source="ardot",
                target_width=1024,
                target_height=768,
                layout_payload=layout_doc,
                extra_props_payload=stitched_sub,
            ),
        )
        self.assertTrue(wf_ok.ok, msg=f"Error: {wf_ok.error}")
        assert wf_ok.spec_dict is not None
        spec = ScreenSpec.from_dict(wf_ok.spec_dict)
        texts = {w.text: w for w in spec.widgets if w.text}
        self.assertIn("320.0", texts)
        self.assertEqual(texts["320.0"].font_size, 42)
        self.assertIn("m/min", texts)
        extract_stage = next(s for s in wf_ok.stages if s["stage"] == "extract_ir")
        fidelity = extract_stage["summary"]["fidelity"]
        self.assertEqual(fidelity["text_nodes"], 2)
        self.assertEqual(fidelity["text_with_font_size"], 2)
        self.assertEqual(fidelity["text_with_color"], 2)

    def test_ardot_use_dev_mode_generate_css_and_shared_styles(self) -> None:
        # Sparse batch_read where fills/cornerRadius/fontSize/border were omitted or style-referenced
        sparse_tree = {
            "id": "10:1",
            "type": "FRAME",
            "name": "主画面",
            "x": 0,
            "y": 0,
            "width": 1024,
            "height": 768,
            "fills": [{"type": "SOLID", "color": {"r": 0.91, "g": 0.93, "b": 0.95}, "opacity": 1}],
            "children": [
                {
                    "id": "10:2",
                    "type": "FRAME",
                    "name": "卡片-状态",
                    "x": 20,
                    "y": 20,
                    "width": 300,
                    "height": 120,
                    "cornerRadius": "mixed",
                    "children": [
                        {
                            "id": "10:3",
                            "type": "TEXT",
                            "name": "状态标题",
                            "characters": "运行中",
                            "x": 36,
                            "y": 36,
                            "width": 120,
                            "height": 28,
                        }
                    ],
                },
                {
                    "id": "10:4",
                    "type": "FRAME",
                    "name": "虚线按钮",
                    "x": 20,
                    "y": 160,
                    "width": 160,
                    "height": 48,
                    "children": [
                        {
                            "id": "10:5",
                            "type": "TEXT",
                            "name": "按钮字",
                            "characters": "点动测试",
                            "textStyleId": "S:title_14",
                            "fillStyleId": "S:accent_fill",
                            "x": 40,
                            "y": 172,
                            "width": 120,
                            "height": 24,
                        }
                    ],
                },
                {
                    "id": "10:6",
                    "type": "RECTANGLE",
                    "name": "独立圆角块",
                    "x": 360,
                    "y": 20,
                    "width": 200,
                    "height": 80,
                    "fillStyleId": "S:card_fill",
                    "cornerRadius": "mixed",
                    "rectangleCornerRadii": [0, 0, 14, 14],
                },
            ],
        }
        dev_css_res = {
            "success": True,
            "data": {
                "action": "generate_css",
                "results": [
                    {
                        "nodeId": "10:2",
                        "css": {
                            "layout": {"padding": "0px 16px"},
                            "style": {
                                "background": "#FFFFFF",
                                "border": "1px solid #D7DEE8",
                                "border-radius": "10px",
                            },
                        },
                    },
                    {
                        "nodeId": "10:3",
                        "css": {
                            "typography": {
                                "color": "#0F6A80",
                                "font-size": "18px",
                                "font-weight": "600",
                                "text-align": "center",
                            }
                        },
                    },
                    {
                        "nodeId": "10:4",
                        "css": {
                            "style": {
                                "background": "#F7FAFC",
                                "border": "2px dashed #9FB4C6",
                                "border-radius": "8px",
                            }
                        },
                    },
                ],
            },
        }
        styles_res = {
            "success": True,
            "data": {
                "styles": [
                    {
                        "styleId": "S:title_14",
                        "styleType": "TEXT",
                        "fontSize": 14,
                        "fontName": {"family": "Noto Sans SC", "style": "SemiBold"},
                    },
                    {
                        "styleId": "S:accent_fill",
                        "styleType": "FILL",
                        "fills": [{"type": "SOLID", "color": {"r": 0.06, "g": 0.42, "b": 0.5}, "opacity": 1}],
                    },
                    {
                        "styleId": "S:card_fill",
                        "styleType": "FILL",
                        "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}, "opacity": 1}],
                    },
                ]
            },
        }

        mcp = MCPDispatcher()
        call_res = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "itp_import_design",
                    "arguments": {
                        "payload": sparse_tree,
                        "dev_css": dev_css_res,
                        "styles": styles_res,
                        "source": "ardot",
                        "canvas": "1024x768",
                        "fit_mode": "strict",
                    },
                },
            }
        )
        assert call_res is not None
        self.assertFalse(call_res["result"]["isError"])
        res = json.loads(call_res["result"]["content"][0]["text"])
        self.assertTrue(res["ok"], msg=f"Error: {res.get('error')}")
        widgets = {w.name: w for w in ScreenSpec.from_dict(res["spec_dict"]).widgets}

        card = widgets["卡片_状态"]
        self.assertEqual(card.bg_color, "#FFFFFF")
        self.assertEqual(card.border_color, "#D7DEE8")
        self.assertEqual(card.border_radius, 10)

        title = widgets["状态标题"]
        self.assertEqual(title.color, "#0F6A80")
        self.assertEqual(title.font_size, 18)
        self.assertTrue(title.bold)
        self.assertEqual(title.align, "center")

        btn = widgets["虚线按钮"]
        self.assertEqual(btn.bg_color, "#F7FAFC")
        self.assertEqual(btn.border_color, "#9FB4C6")
        self.assertEqual(btn.border_width, 2)
        self.assertEqual(btn.border_style, "dashed")
        self.assertEqual(btn.border_radius, 8)
        self.assertEqual(btn.font_size, 14)
        self.assertTrue(btn.bold)

        rect = widgets["独立圆角块"]
        self.assertEqual(rect.bg_color, "#FFFFFF")
        self.assertEqual(rect.border_radius, 14)

    def test_stitch_html_alpha_blend_gradient_ring_and_radius_fidelity(self) -> None:
        # Simulated Stitch/Tailwind computed DOM records (matching headless Edge/Chrome output)
        dom = {
            "title": "Stitch Dashboard",
            "width": 1024,
            "height": 768,
            "bg_color": "rgb(16, 32, 48)",  # #102030 dark HMI backdrop
            "collector": "headless_browser",
            "nodes": [
                {
                    "node_id": "glass_card",
                    "tag": "div",
                    "depth": 1,
                    "paint_order": 0,
                    "rect": {"x": 24, "y": 24, "width": 320, "height": 140},
                    "style": {
                        "bg": "rgba(255, 255, 255, 0.2)",
                        "bgImage": "none",
                        "color": "rgb(255, 255, 255)",
                        "borderColor": "rgba(0, 0, 0, 0)",
                        "borderWidth": 0,
                        "borderStyle": "none",
                        "borderSides": [0, 0, 0, 0],
                        "borderRadius": 12,
                        "paddingLeft": 16,
                        "paddingRight": 16,
                        "fontSize": 14,
                        "fontWeight": "400",
                        "textAlign": "left",
                        "opacity": 1.0,
                        "boxShadow": "rgb(203, 213, 225) 0px 0px 0px 2px",
                        "hasShadow": True,
                        "hasGradient": False,
                    },
                    "direct_text": "",
                    "full_text": "",
                    "child_count": 1,
                },
                {
                    "node_id": "grad_btn",
                    "tag": "button",
                    "depth": 2,
                    "paint_order": 1,
                    "rect": {"x": 40, "y": 90, "width": 160, "height": 44},
                    "style": {
                        "bg": "rgba(0, 0, 0, 0)",
                        "bgImage": "linear-gradient(90deg, rgb(15, 106, 128) 0%, rgb(26, 125, 147) 100%)",
                        "color": "rgb(255, 255, 255)",
                        "borderColor": "rgba(0, 0, 0, 0)",
                        "borderWidth": 0,
                        "borderStyle": "none",
                        "borderSides": [0, 0, 0, 0],
                        "borderRadius": 22,
                        "paddingLeft": 0,
                        "paddingRight": 0,
                        "fontSize": 15,
                        "fontWeight": "600",
                        "textAlign": "center",
                        "opacity": 1.0,
                        "boxShadow": "none",
                        "hasShadow": False,
                        "hasGradient": True,
                    },
                    "direct_text": "启动产线",
                    "full_text": "启动产线",
                    "child_count": 0,
                },
            ],
        }
        page = _page_from_dom_dict(dom, page_key="stitch_dash", page_name="Stitch Dashboard")
        by_id = {n.node_id: n for n in page.nodes}

        # Translucent glass card alpha-blended over #102030 (not solid #FFFFFF!) + ring border recovered
        card = by_id["glass_card"]
        self.assertNotEqual(card.style.bg_color, "#FFFFFF")
        self.assertEqual(card.style.bg_color, "#404D59")
        self.assertEqual(card.style.border_width, 2)
        self.assertEqual(card.style.border_color, "#CBD5E1")
        self.assertEqual(card.style.border_radius, 12)

        # Gradient button recovered first stop #0F6A80 instead of transparent
        btn = by_id["grad_btn"]
        self.assertEqual(btn.style.bg_color, "#0F6A80")
        self.assertTrue(btn.style.has_gradient)
        self.assertEqual(btn.style.border_radius, 22)
        self.assertEqual(btn.style.font_size, 15)
        self.assertTrue(btn.style.bold)

        # Also verify static HTML Stitch get_screen payload with `code` alias, 4-corner radius, pill clamp & gradient
        stitch_payload = {
            "title": "Stitch Static Check",
            "width": 1024,
            "height": 768,
            "designSystem": {"primary": "#0F6A80"},
            "code": (
                "<!doctype html><html><body style='width:1024px;height:768px;background:#102030'>"
                "<div id='bottom_rad' style='position:absolute;left:20px;top:20px;width:240px;height:80px;"
                "background:rgba(255,255,255,0.2);border-bottom-right-radius:14px;"
                "box-shadow:0px 0px 0px 2px #CBD5E1'></div>"
                "<button id='pill_btn' style='position:absolute;left:20px;top:120px;width:160px;height:40px;"
                "background:linear-gradient(90deg, #0F6A80, #1A7D93);color:#FFFFFF;font-size:16px;"
                "font-weight:700;border-radius:9999px'>启动</button>"
                "</body></html>"
            ),
        }
        wf = run_import_workflow(
            stitch_payload,
            options=ImportOptions(source="stitch", target_width=1024, target_height=768, use_browser=False),
        )
        self.assertTrue(wf.ok, msg=f"Error: {wf.error}")
        assert wf.spec_dict is not None
        ws = {w.name: w for w in ScreenSpec.from_dict(wf.spec_dict).widgets}
        self.assertEqual(ws["bottom_rad"].bg_color, "#404D59")
        self.assertEqual(ws["bottom_rad"].border_radius, 14)
        self.assertEqual(ws["bottom_rad"].border_width, 2)
        self.assertEqual(ws["bottom_rad"].border_color, "#CBD5E1")
        self.assertEqual(ws["pill_btn"].bg_color, "#0F6A80")
        self.assertEqual(ws["pill_btn"].border_radius, 20)  # clamped from 9999px to min(160,40)/2
        self.assertEqual(ws["pill_btn"].font_size, 16)
        self.assertTrue(ws["pill_btn"].bold)


if __name__ == "__main__":
    unittest.main()
