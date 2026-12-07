"""P28 — screen-level and raw native/semantic events in clipboard payloads.

Covers the `InoTouchPad/Screen/copy` and `InoTouchPad/ScreenContents/copy`
header event table: `Sender=-1` screen events, unknown-signal fidelity, NULL vs
`()` Args, semantic action assembly, widget-by-widget seeds, and the
zero-widget screen boundary.  No ITP desktop session is required or started.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.clipboard.win32 import load_dump_dir  # noqa: E402
from itpeasy.dsl.compiler import (  # noqa: E402
    compile_project,
    compile_screen,
    compile_widget_steps,
)
from itpeasy.dsl.models import ProjectSpec, ScreenSpec  # noqa: E402
from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter  # noqa: E402
from itpeasy.version.registry import ProfileRegistry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "V1R7C03SPC2"
SCREEN_CONTENTS_COPY = "InoTouchPad/ScreenContents/copy"
SCREEN_COPY = "InoTouchPad/Screen/copy"


def _widget(**overrides: object) -> dict:
    base = {
        "type": "text",
        "name": "Lbl",
        "x": 10,
        "y": 10,
        "width": 160,
        "height": 32,
        "text": "标签",
    }
    base.update(overrides)
    return base


class TestClipboardScreenEvents(unittest.TestCase):
    def setUp(self) -> None:
        res = ProfileRegistry().resolve("V1R7C03SPC2")
        assert isinstance(res.adapter, V1R7C03SPC2Adapter)
        self.adapter = res.adapter

    def _compile(self, raw: dict, **kwargs: object):
        return compile_screen(
            ScreenSpec.from_dict(raw),
            target_version="V1R7C03SPC2",
            **kwargs,
        )

    def _parse_items(
        self, items: list[tuple[str, bytes]], fmt: str = SCREEN_CONTENTS_COPY
    ):
        data = dict(items)[fmt]
        return self.adapter.parse_screen_copy(data), data

    # ------------------------------------------------------------------ formats
    def test_existing_event_headers_roundtrip_byte_identically(self) -> None:
        for label, fmt in (
            ("popup_events", SCREEN_CONTENTS_COPY),
            ("nav_button", SCREEN_COPY),
        ):
            with self.subTest(label=label):
                raw = load_dump_dir(FIXTURES / label)[fmt]
                parsed = self.adapter.parse_screen_copy(raw)
                self.assertTrue(parsed.events)
                self.assertEqual(self.adapter.encode_screen_copy(parsed), raw)

    # ------------------------------------------------------------- raw signals
    def test_unknown_signals_keep_exact_text_and_never_become_pressed(self) -> None:
        compiled = self._compile(
            {
                "widgets": [
                    _widget(
                        events=[
                            {
                                "trigger": "valuechanged()",
                                "signal": "valueChanged()",
                                "actions": [
                                    {
                                        "type": "native",
                                        "slot": "userSelect",
                                        "args": None,
                                        "signal": "valueChanged()",
                                    }
                                ],
                            },
                            {
                                # Event-level raw signal is authoritative when
                                # the action carries no signal text.
                                "trigger": "loaded()",
                                "signal": "loaded()",
                                "actions": [
                                    {"type": "native", "slot": "load_1", "args": "()"}
                                ],
                            },
                            {
                                # Action-level raw signal wins over the event one.
                                "trigger": "custom_signal()",
                                "signal": "event_signal()",
                                "actions": [
                                    {
                                        "type": "native",
                                        "slot": "Script_1",
                                        "args": None,
                                        "signal": "action_signal()",
                                    }
                                ],
                            },
                        ]
                    )
                ]
            }
        )
        parsed, _raw = self._parse_items(compiled.clipboard_items, SCREEN_COPY)
        self.assertEqual(
            [(e.signal, e.function_name, e.args_expr) for e in parsed.events],
            [
                ("valueChanged()", "userSelect", None),
                ("loaded()", "load_1", "()"),
                ("action_signal()", "Script_1", None),
            ],
        )
        self.assertNotIn("pressed()", [e.signal for e in parsed.events])

    def test_unknown_trigger_without_any_raw_signal_fails_loudly(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self._compile(
                {
                    "widgets": [
                        _widget(
                            events=[
                                {
                                    "trigger": "loaded()",
                                    "actions": [
                                        {
                                            "type": "native",
                                            "slot": "load_1",
                                            "args": "()",
                                        }
                                    ],
                                }
                            ]
                        )
                    ]
                }
            )
        self.assertIn("never rewritten to pressed()", str(ctx.exception))

    # --------------------------------------------------------- screen-level events
    def test_screen_events_use_sender_minus_one_after_widget_events(self) -> None:
        raw = {
            "screen_name": "事件画面",
            "widgets": [
                {
                    "type": "button",
                    "name": "BtnGo",
                    "x": 20,
                    "y": 20,
                    "width": 120,
                    "height": 44,
                    "text": "去目标",
                    "navigate_to": "target",
                }
            ],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "load_1",
                            "args": "()",
                            "signal": "loaded()",
                        }
                    ],
                },
                {
                    "trigger": "timeout()",
                    "signal": "timeout()",
                    "actions": [
                        {
                            "type": "random",
                            "slot": "Random",
                            "args": "(D 5#6%1)",
                            "signal": "timeout()",
                            "params": {"tag": "D 5", "tag_id": 6, "namespace": 1},
                        }
                    ],
                },
            ],
        }
        targets = {"target": (2, "目标")}
        compiled = self._compile(
            raw, paste_scope="whole_screen", screen_targets=targets
        )
        parsed, payload = self._parse_items(compiled.clipboard_items)
        self.assertEqual(
            [
                (e.event_id, e.sender_id, e.signal, e.function_name, e.args_expr)
                for e in parsed.events
            ],
            [
                ("1", parsed.widgets[0].item_id, "pressed()", "ActivateScreen", "(目标#2%2)"),
                ("2", -1, "loaded()", "load_1", "()"),
                ("3", -1, "timeout()", "Random", "(D 5#6%1)"),
            ],
        )
        # The compiled model carries the same event rows as the payload.
        self.assertEqual(compiled.events, parsed.events)
        self.assertEqual(self.adapter.encode_screen_copy(parsed), payload)

        # Canvas paste must not carry the screen-object events.
        widgets_compiled = self._compile(
            raw, paste_scope="widgets", screen_targets=targets
        )
        self.assertEqual(len(widgets_compiled.events), 3)
        widgets_parsed, _ = self._parse_items(
            widgets_compiled.clipboard_items, SCREEN_COPY
        )
        self.assertEqual([e.sender_id for e in widgets_parsed.events], [20001])
        self.assertEqual(
            [e.signal for e in widgets_parsed.events], ["pressed()"]
        )

    # -------------------------------------------------------------- NULL vs ()
    def test_null_and_empty_and_paren_args_stay_distinct(self) -> None:
        compiled = self._compile(
            {
                "widgets": [],
                "screen_events": [
                    {
                        "trigger": "loaded()",
                        "signal": "loaded()",
                        "actions": [
                            {
                                "type": "native",
                                "slot": "imagesScan",
                                "args": None,
                                "signal": "loaded()",
                            },
                            {
                                "type": "native",
                                "slot": "Script_1",
                                "args": "()",
                                "signal": "loaded()",
                            },
                            {
                                "type": "native",
                                "slot": "Script_2",
                                "args": "",
                                "signal": "loaded()",
                            },
                        ],
                    }
                ],
            },
            paste_scope="whole_screen",
        )
        parsed, payload = self._parse_items(compiled.clipboard_items)
        self.assertEqual(
            [e.args_expr for e in parsed.events], [None, "()", ""]
        )
        self.assertEqual(
            parsed.events[0].to_string_list()[4], None
        )
        self.assertEqual(self.adapter.encode_screen_copy(parsed), payload)
        # A NULL Args is a null QString (0xFFFFFFFF length), not a zero-length
        # string; the payload must contain that marker.
        self.assertIn(b"\xff\xff\xff\xff", payload)

    # -------------------------------------------------------- semantic actions
    def test_semantic_actions_keep_raw_text_or_assemble_with_warning(self) -> None:
        compiled = self._compile(
            {
                "widgets": [],
                "screen_events": [
                    {
                        "trigger": "loaded()",
                        "signal": "loaded()",
                        "actions": [
                            {
                                "type": "run_script",
                                "slot": "load_1",
                                "args": None,
                                "signal": "loaded()",
                                "params": {"script": "load_1"},
                            },
                            {
                                "type": "set_value",
                                "slot": "SetValue",
                                "args": "(变量_1#1%1,150)",
                                "signal": "loaded()",
                                "params": {
                                    "tag": "变量_1",
                                    "tag_id": 1,
                                    "namespace": 1,
                                    "value": "150",
                                },
                            },
                            {
                                "type": "set_bit_in_tag",
                                "params": {
                                    "tag": "D 0",
                                    "tag_id": 1,
                                    "namespace": 1,
                                    "bit": 1,
                                },
                            },
                            {
                                "type": "random",
                                "params": {"tag": "D 5", "tag_id": 6, "namespace": 1},
                            },
                        ],
                    }
                ],
            },
            paste_scope="whole_screen",
        )
        parsed, _ = self._parse_items(compiled.clipboard_items)
        self.assertEqual(
            [(e.function_name, e.args_expr) for e in parsed.events],
            [
                ("load_1", None),
                ("SetValue", "(变量_1#1%1,150)"),
                ("SetBitInTag", "(D 0#1%1,1)"),
                ("Random", "(D 5#6%1)"),
            ],
        )
        warning_codes = {w.code for w in compiled.validation.warnings}
        self.assertIn("SEMANTIC_ACTION_SLOT_ASSEMBLED", warning_codes)
        self.assertIn("SEMANTIC_ACTION_ARGS_ASSEMBLED", warning_codes)

    # ---------------------------------------------------------- widget-by-widget
    def test_widget_steps_seed_carries_screen_events_steps_do_not(self) -> None:
        raw = {
            "widgets": [
                _widget(name="LblA"),
                _widget(name="LblB", x=10, y=60),
            ],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "load_1",
                            "args": "()",
                            "signal": "loaded()",
                        }
                    ],
                }
            ],
        }
        steps = compile_widget_steps(
            ScreenSpec.from_dict(raw),
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        seed, _ = self._parse_items(steps.whole_screen_seed_items)
        self.assertEqual(len(seed.widgets), 1)
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name) for e in seed.events],
            [(-1, "loaded()", "load_1")],
        )
        self.assertIn(-1, [e.sender_id for e in seed.events])
        for per_widget in steps.per_widget_items:
            parsed, _ = self._parse_items(per_widget, SCREEN_COPY)
            self.assertNotIn(-1, [e.sender_id for e in parsed.events])
        self.assertIn(-1, [e.sender_id for e in steps.events])

        widgets_steps = compile_widget_steps(
            ScreenSpec.from_dict(raw),
            paste_scope="widgets",
            target_version="V1R7C03SPC2",
        )
        batch, _ = self._parse_items(widgets_steps.full_clipboard_items, SCREEN_COPY)
        self.assertNotIn(-1, [e.sender_id for e in batch.events])

    # ---------------------------------------------------------- zero-widget screen
    def test_zero_widget_screen_with_events_uses_empty_whole_screen_payload(self) -> None:
        raw = {
            "screen_name": "只事件画面",
            "widgets": [],
            "screen_events": [
                {
                    "trigger": "loaded()",
                    "signal": "loaded()",
                    "actions": [
                        {
                            "type": "native",
                            "slot": "imagesScan",
                            "args": None,
                            "signal": "loaded()",
                        }
                    ],
                }
            ],
        }
        spec = ScreenSpec.from_dict(raw)
        compiled = compile_screen(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        items = dict(compiled.clipboard_items)
        self.assertIn("InoTouchPad/ScreenTree/copy", items)
        self.assertNotIn(SCREEN_COPY, items)
        parsed, payload = self._parse_items(compiled.clipboard_items)
        self.assertEqual(parsed.widgets, [])
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name, e.args_expr) for e in parsed.events],
            [(-1, "loaded()", "imagesScan", None)],
        )
        self.assertEqual(self.adapter.encode_screen_copy(parsed), payload)

        steps = compile_widget_steps(
            spec,
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
        )
        seed, _ = self._parse_items(steps.whole_screen_seed_items)
        self.assertEqual(seed.widgets, [])
        self.assertEqual([e.sender_id for e in seed.events], [-1])
        self.assertEqual(steps.per_widget_items, [])

        # Canvas Ctrl+V cannot create a screen object, so the widgets scope
        # refuses instead of silently dropping the screen events.
        with self.assertRaises(ValueError):
            compile_screen(
                spec,
                paste_scope="widgets",
                target_version="V1R7C03SPC2",
            )

    # ------------------------------------------------------------- project compile
    def test_project_compile_keeps_screen_events_per_screen(self) -> None:
        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "main",
                        "screen_name": "主画面",
                        "widgets": [_widget()],
                        "screen_events": [
                            {
                                "trigger": "loaded()",
                                "signal": "loaded()",
                                "actions": [
                                    {
                                        "type": "native",
                                        "slot": "load_1",
                                        "args": "()",
                                        "signal": "loaded()",
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "screen_key": "empty",
                        "screen_name": "空事件画面",
                        "widgets": [],
                        "screen_events": [
                            {
                                "trigger": "loaded()",
                                "signal": "loaded()",
                                "actions": [
                                    {
                                        "type": "native",
                                        "slot": "imagesScan",
                                        "args": None,
                                        "signal": "loaded()",
                                    }
                                ],
                            }
                        ],
                    },
                ]
            }
        )
        val, compiled_map = compile_project(
            project, target_version="V1R7C03SPC2"
        )
        self.assertTrue(val.valid, msg=[e.message for e in val.errors])
        for key in ("main", "empty"):
            compiled = compiled_map[key]
            parsed, _ = self._parse_items(compiled.clipboard_items)
            self.assertIn(-1, [e.sender_id for e in parsed.events])
            self.assertEqual(compiled.events, parsed.events)


if __name__ == "__main__":
    unittest.main()