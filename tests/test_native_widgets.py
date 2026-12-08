"""Tests for widgets compiled from recovered native templates.

The 44 classes below were present in the captured clipboard payloads but had no
handwritten DSL template. Their compiler support is data-driven: the property
stream is copied from a real ITP instance and only the envelope is regenerated.
"""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.dsl.compiler import compile_screen  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.dsl.validator import validate_screen  # noqa: E402
from itpeasy.qt.datastream import encode_property_stream  # noqa: E402
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

PROFILE = "V1R7C03SPC2"
ENVELOPE_KEYS = frozenset(
    {"className", "section", "id", "objectName", "transform", "geometry", "pos", "rect", "line"}
)


class TestNativeWidgetTemplates(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.resolution = ProfileRegistry().resolve(PROFILE)
        cls.adapter = cls.resolution.adapter
        cls.manifest = cls.resolution.manifest
        cls.catalog = cls.adapter.load_widget_catalog()
        cls.templates = cls.adapter.load_native_templates()

    def _compile(self, widgets: list[dict]) -> tuple[object, bytes]:
        spec = ScreenSpec.from_dict(
            {
                "key": "native_templates",
                "canvas": {"width": 1024, "height": 768},
                "widgets": widgets,
            }
        )
        compiled = compile_screen(spec, target_version=PROFILE)
        self.assertTrue(compiled.validation.valid, compiled.validation.errors)
        payload = dict(compiled.clipboard_items)["InoTouchPad/Screen/copy"]
        return compiled, payload

    def test_templates_are_merged_into_the_catalog(self) -> None:
        self.assertGreaterEqual(len(self.templates), 44)
        for kind, meta in self.templates.items():
            self.assertIn(kind, self.catalog, kind)
            entry = self.catalog[kind]
            self.assertEqual(entry["template"], "native")
            self.assertEqual(entry["class_name"], meta["class_name"])
            self.assertTrue(entry.get("properties"), f"{kind} has no merged property schema")
            self.assertEqual(
                base64.b64decode(entry["template_stream_b64"]),
                base64.b64decode(meta["template_stream_b64"]),
            )

    def test_captured_property_streams_survive_compilation(self) -> None:
        kinds = sorted(self.templates)
        _, payload = self._compile([{"type": kind, "x": 10, "y": 20} for kind in kinds])
        parsed = self.adapter.parse_screen_copy(payload)
        self.assertEqual(len(parsed.widgets), len(kinds))

        expected = {
            meta["class_name"]: encode_property_stream(
                [prop for prop in self._template_props(kind) if prop.key not in ENVELOPE_KEYS],
                qt_major=4,
            )
            for kind, meta in self.templates.items()
        }
        for widget in parsed.widgets:
            stream = encode_property_stream(
                [prop for prop in widget.props if prop.key not in ENVELOPE_KEYS],
                qt_major=4,
            )
            self.assertEqual(stream, expected[widget.class_name], widget.class_name)

    def test_section_markers_keep_captured_positions_and_values(self) -> None:
        """ITP keys off the leading section marker; it must stay the base class."""
        kinds = sorted(self.templates)
        _, payload = self._compile([{"type": kind, "x": 10, "y": 20} for kind in kinds])
        parsed = self.adapter.parse_screen_copy(payload)
        for widget in parsed.widgets:
            template = self._template_props(
                next(kind for kind, meta in self.templates.items() if meta["class_name"] == widget.class_name)
            )
            from_template = [(i, prop.value) for i, prop in enumerate(template) if prop.key == "section"]
            from_compiled = [(i, prop.value) for i, prop in enumerate(widget.props) if prop.key == "section"]
            self.assertEqual(from_compiled, from_template, widget.class_name)
            self.assertNotEqual(from_compiled[0][1], from_compiled[-1][1], widget.class_name)

    def test_envelope_matches_requested_geometry(self) -> None:
        kind = next(
            name
            for name, meta in self.templates.items()
            if meta["geometry_mode"] == "top_left_geometry"
        )
        default_w, default_h = self.templates[kind]["default_size"]
        _, payload = self._compile(
            [{"type": kind, "x": 123, "y": 45, "width": 210, "height": 130}]
        )
        widget = self.adapter.parse_screen_copy(payload).widgets[0]
        props = widget.prop_map()
        self.assertEqual(props["pos"], (123.0, 45.0))
        self.assertEqual(props["geometry"], (0.0, 0.0, 210.0, 130.0))
        self.assertNotEqual((default_w, default_h), (210.0, 130.0))

    def test_overrides_replace_captured_values_in_place(self) -> None:
        template = self.templates["gauge"]
        declared = self.catalog["gauge"]["properties"]
        self.assertIn("maxWidth", declared)
        _, payload = self._compile(
            [
                {
                    "type": "gauge",
                    "x": 5,
                    "y": 6,
                    "extra": {"maxWidth": 12.5, "styleSheet": "Gauge{}"},
                }
            ]
        )
        widget = self.adapter.parse_screen_copy(payload).widgets[0]
        props = widget.prop_map()
        self.assertEqual(props["maxWidth"], 12.5)
        self.assertEqual(props["styleSheet"], "Gauge{}")
        untouched = [
            prop for prop in widget.props if prop.key not in ENVELOPE_KEYS | {"maxWidth", "styleSheet"}
        ]
        expected = encode_property_stream(
            [
                prop
                for prop in self._template_props("gauge")
                if prop.key not in {"maxWidth", "styleSheet"} | ENVELOPE_KEYS
            ],
            qt_major=4,
        )
        self.assertEqual(encode_property_stream(untouched, qt_major=4), expected)
        self.assertGreater(len(untouched), 10)

    def test_event_actions_compile_for_native_templates(self) -> None:
        spec = ScreenSpec.from_dict(
            {
                "key": "native_events",
                "canvas": {"width": 800, "height": 600},
                "widgets": [
                    {
                        "type": "gauge",
                        "x": 10,
                        "y": 10,
                        "width": 200,
                        "height": 150,
                        "navigate_to": "2",
                        "target_screen_name": "画面_2",
                    }
                ],
            }
        )
        result = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(result.valid, result.errors)
        self.assertNotIn(
            "NATIVE_WIDGET_EVENTS_IGNORED", {issue.code for issue in result.warnings}
        )

        compiled = compile_screen(spec, target_version=PROFILE)
        self.assertTrue(compiled.validation.valid, compiled.validation.errors)
        self.assertEqual(len(compiled.events), 1)
        event = compiled.events[0]
        self.assertEqual(event.function_name, "ActivateScreen")
        self.assertEqual(event.signal, "pressed()")
        self.assertEqual(event.args_expr, "(画面_2#2%2)")
        self.assertEqual(event.event_id, "1")
        # The template property stream itself must stay event-free.
        self.assertNotIn(
            "writeTagMode",
            [prop.key for prop in compiled.widgets[0].props],
        )

    def test_extra_on_a_non_last_widget_still_validates(self) -> None:
        """`extra` checks must not rebind the screen spec (regression)."""
        spec = ScreenSpec.from_dict(
            {
                "key": "native_extra_first",
                "canvas": {"width": 800, "height": 600},
                "widgets": [
                    {"type": "gauge", "x": 10, "y": 10, "extra": {"maxWidth": 12.5}},
                    {"type": "text", "x": 10, "y": 300, "text": "after gauge"},
                ],
            }
        )
        result = validate_screen(spec, manifest=self.manifest, catalog=self.catalog)
        self.assertTrue(result.valid, result.errors)
        self.assertEqual(len(result.errors), 0)
        self.assertEqual(len(result.warnings), 0)

    def _template_props(self, kind: str):
        from itpeasy.qt.datastream import parse_property_stream

        return parse_property_stream(
            base64.b64decode(self.templates[kind]["template_stream_b64"]), qt_major=4
        )


if __name__ == "__main__":
    unittest.main()