"""Contract tests ensuring external AI clients have complete, runnable DSL schemas for all 59 widgets."""

from __future__ import annotations

import json
from pathlib import Path
import unittest

from itpeasy.app.resources import list_mcp_resources, read_mcp_resource
from itpeasy.app.schema import get_widget_schema
from itpeasy.backend.clipboard import compile_screen
from itpeasy.dsl.models import ScreenSpec, WidgetSpec
from itpeasy.dsl.schema import COMMON_FIELD_MISTAKES, DSL_WIDGET_SPECS
from itpeasy.dsl.validator import validate_screen
from itpeasy.mcp_server.server import MCPDispatcher
from itpeasy.version.registry import ProfileRegistry


class TestDslSchemaContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.registry = ProfileRegistry()
        cls.resolution = cls.registry.resolve("V1R7C03SPC2")
        assert cls.resolution.adapter is not None and cls.resolution.manifest is not None
        cls.catalog = cls.resolution.adapter.load_widget_catalog()
        cls.manifest = cls.resolution.manifest

    def test_all_15_core_widget_examples_validate_and_compile(self) -> None:
        self.assertEqual(len(DSL_WIDGET_SPECS), 15)
        for kind, spec_info in DSL_WIDGET_SPECS.items():
            with self.subTest(kind=kind):
                ex = spec_info["example"]
                self.assertEqual(ex["type"], kind)
                screen = ScreenSpec.from_dict(
                    {
                        "screen_name": f"test_{kind}",
                        "canvas": {"width": 1024, "height": 768},
                        "widgets": [ex],
                    }
                )
                val = validate_screen(screen, manifest=self.manifest, catalog=self.catalog)
                self.assertTrue(val.valid, msg=f"{kind} validation errors: {val.errors}")
                compiled = compile_screen(screen, target_version="V1R7C03SPC2")
                self.assertGreaterEqual(len(compiled.clipboard_items), 4)

    def test_all_59_widgets_expose_dsl_contract_and_safe_templates_compile(self) -> None:
        overview = get_widget_schema()
        self.assertEqual(overview["widget_count"], 59)
        self.assertEqual(overview["core_dsl_widget_count"], 15)
        self.assertIn("x", overview["widget_spec_top_level_fields"])
        self.assertIn("y", overview["widget_spec_top_level_fields"])
        self.assertIn("width", overview["widget_spec_top_level_fields"])
        self.assertIn("height", overview["widget_spec_top_level_fields"])

        safe_template_checked = 0
        unsafe_checked = 0
        for item in overview["widgets"]:
            kind = item["kind"]
            detail = get_widget_schema(kind)
            contract = detail["dsl_contract"]
            self.assertEqual(contract["example"]["type"], kind)
            self.assertIn("x", contract["example"])
            self.assertIn("y", contract["example"])
            self.assertIn("native_qt_properties_note", detail)

            if item["context_dependent_crash"]:
                unsafe_checked += 1
                self.assertTrue(contract.get("context_dependent_crash"))
                continue

            if not item["core_dsl"]:
                safe_template_checked += 1
                screen = ScreenSpec.from_dict(
                    {
                        "screen_name": f"tpl_{kind}",
                        "canvas": {"width": 1024, "height": 768},
                        "widgets": [contract["example"]],
                    }
                )
                val = validate_screen(screen, manifest=self.manifest, catalog=self.catalog)
                self.assertTrue(val.valid, msg=f"{kind} validation errors: {val.errors}")
                compiled = compile_screen(screen, target_version="V1R7C03SPC2")
                self.assertGreaterEqual(len(compiled.clipboard_items), 4)

        self.assertEqual(safe_template_checked, 31)
        self.assertEqual(unsafe_checked, 13)

    def test_widget_spec_rejects_common_ai_field_mistakes_with_hints(self) -> None:
        cases = [
            ({"kind": "text", "x": 10, "y": 10}, "use 'type'"),
            ({"type": "text", "left": 10, "top": 20}, "use top-level 'x'"),
            ({"type": "text", "x": 10, "y": 20, "w": 100, "h": 40}, "use top-level 'width'"),
            ({"type": "text", "pos": [10, 20]}, "do NOT nest inside 'pos'"),
            ({"type": "text", "rect": [10, 20, 100, 40]}, "do NOT nest inside 'rect'"),
            ({"type": "text", "geometry": {"x": 10, "y": 20}}, "do NOT put geometry"),
            ({"type": "text", "x": 10, "y": 20, "label": "Hi"}, "use 'text'"),
            ({"type": "card", "x": 10, "y": 20, "background_color": "#FFF"}, "use 'bg_color'"),
            ({"type": "text", "x": 10, "y": 20, "text_color": "#000"}, "use 'color'"),
            ({"type": "card", "x": 10, "y": 20, "radius": 8}, "use 'border_radius'"),
        ]
        for payload, expected_hint in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError) as ctx:
                    WidgetSpec.from_dict(payload)
                self.assertIn(expected_hint, str(ctx.exception))
        self.assertGreaterEqual(len(COMMON_FIELD_MISTAKES), 25)

    def test_mcp_tool_schemas_and_dsl_resource_are_complete(self) -> None:
        mcp = MCPDispatcher()
        tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert tools_resp is not None
        by_name = {t["name"]: t for t in tools_resp["result"]["tools"]}

        for tool_name in ("itp_validate_screen", "itp_apply_screen"):
            screen_prop = by_name[tool_name]["inputSchema"]["properties"]["screen"]
            widget_props = screen_prop["properties"]["widgets"]["items"]["properties"]
            for field_name in ("type", "x", "y", "width", "height", "text", "font_size", "color", "bg_color", "border_radius"):
                self.assertIn(field_name, widget_props, msg=f"Missing {field_name} in {tool_name}")

        for tool_name in ("itp_validate_project", "itp_apply_project"):
            proj_prop = by_name[tool_name]["inputSchema"]["properties"]["project"]
            self.assertIn("screens", proj_prop["properties"])
            self.assertIn("templates", proj_prop["properties"])
            self.assertIn("popups", proj_prop["properties"])

        # Resource check
        uris = {r["uri"] for r in list_mcp_resources()}
        self.assertIn("itpeasy://docs/dsl-schema", uris)
        md = read_mcp_resource("itpeasy://docs/dsl-schema")[0]["text"]
        self.assertIn("`number_field`", md)
        self.assertIn("`progress_bar`", md)
        self.assertIn("`trend_view`", md)
        self.assertIn("`AlarmQueryView`", md)

        # Skill reference file stays in sync with MCP resource
        repo_root = Path(__file__).resolve().parent.parent
        ref_md = (repo_root / "skills" / "itp-hmi-designer" / "references" / "dsl_schema.md").read_text(encoding="utf-8")
        asset_md = (
            repo_root / "src" / "itpeasy" / "assets" / "skills" / "itp-hmi-designer" / "references" / "dsl_schema.md"
        ).read_text(encoding="utf-8")
        self.assertEqual(ref_md, md)
        self.assertEqual(asset_md, md)

        # Also verify MCP itp_widget_schema returns dsl_contract over JSON-RPC
        call_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "itp_widget_schema", "arguments": {"kind": "text"}},
            }
        )
        assert call_resp is not None
        self.assertFalse(call_resp["result"]["isError"])
        data = json.loads(call_resp["result"]["content"][0]["text"])
        self.assertEqual(data["dsl_contract"]["example"]["type"], "text")
        self.assertIn("x", data["dsl_contract"]["example"])


if __name__ == "__main__":
    unittest.main()
