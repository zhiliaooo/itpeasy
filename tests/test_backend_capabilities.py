"""Contracts for the P30 backend capability matrix."""

from __future__ import annotations

import unittest

from itpeasy.backend.capabilities import (
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    BackendCapabilities,
    CapabilityIssue,
    GroupSupport,
    IdMode,
    check_capabilities,
)
from itpeasy.dsl.kinds import EMPTY_SCREEN_KINDS, SPEC_SCREEN_KINDS, ScreenKind, VALID_SCREEN_KINDS
from itpeasy.dsl.models import GroupSpec, ProjectSpec, ScreenSpec
from itpeasy.hmiproj.project import FOLDER_ID_TO_KIND, KIND_TO_FOLDER_ID
from itpeasy.profiles.V1R7C03SPC2.adapter import SCREEN_TYPE_FLAGS


class TestScreenKindVocabulary(unittest.TestCase):
    def test_spec_kinds_exclude_unknown(self) -> None:
        self.assertEqual(
            {kind.value for kind in ScreenKind},
            {*SPEC_SCREEN_KINDS, "unknown"},
        )
        self.assertNotIn("unknown", SPEC_SCREEN_KINDS)
        self.assertEqual(VALID_SCREEN_KINDS, SPEC_SCREEN_KINDS)

    def test_protocol_maps_cover_every_spec_kind(self) -> None:
        self.assertEqual(set(SCREEN_TYPE_FLAGS), set(SPEC_SCREEN_KINDS))
        self.assertEqual(set(KIND_TO_FOLDER_ID), set(SPEC_SCREEN_KINDS))
        self.assertEqual(set(FOLDER_ID_TO_KIND.values()), set(SPEC_SCREEN_KINDS))

    def test_initial_capabilities_share_the_same_kind_set(self) -> None:
        self.assertEqual(FILE_BACKEND.screen_kinds, SPEC_SCREEN_KINDS)
        self.assertEqual(CLIPBOARD_BACKEND.screen_kinds, SPEC_SCREEN_KINDS)
        self.assertEqual(
            FILE_BACKEND.empty_screen_kinds,
            EMPTY_SCREEN_KINDS,
        )
        self.assertIs(FILE_BACKEND.group_support, GroupSupport.FULL)
        self.assertIs(CLIPBOARD_BACKEND.group_support, GroupSupport.NEW_SCREEN_ONLY)
        self.assertIs(FILE_BACKEND.id_mode, IdMode.ASSIGNED)
        self.assertIs(CLIPBOARD_BACKEND.id_mode, IdMode.PREDICTED)
        self.assertFalse(CLIPBOARD_BACKEND.offline)
        self.assertTrue(FILE_BACKEND.offline)


class TestCapabilityChecks(unittest.TestCase):
    def test_unknown_kind_is_an_error(self) -> None:
        spec = ProjectSpec(screens=[ScreenSpec(widgets=[], screen_kind="bogus")])
        issues = check_capabilities(spec, CLIPBOARD_BACKEND)
        self.assertIn("UNSUPPORTED_SCREEN_KIND", {issue.code for issue in issues})

    def test_empty_normal_is_rejected_but_empty_keyboard_is_allowed(self) -> None:
        normal = ProjectSpec(screens=[ScreenSpec(widgets=[], screen_kind="normal")])
        normal_issues = check_capabilities(normal, CLIPBOARD_BACKEND)
        self.assertIn("EMPTY_SCREEN_UNSUPPORTED", {i.code for i in normal_issues})

        keyboard = ProjectSpec(
            screens=[],
            keyboards=[ScreenSpec(widgets=[], screen_kind="keyboard")],
        )
        keyboard_issues = check_capabilities(keyboard, CLIPBOARD_BACKEND)
        self.assertEqual(keyboard_issues, [])

    def test_group_on_existing_screen_warns_for_clipboard_only(self) -> None:
        spec = ProjectSpec(
            screens=[],
            keyboards=[
                ScreenSpec(
                    widgets=[],
                    screen_kind="keyboard",
                    screen_id=7,
                    groups=[GroupSpec(name="G", children=[])],
                )
            ],
        )
        clipboard_issues = check_capabilities(
            spec, CLIPBOARD_BACKEND, existing_screen_ids={7}
        )
        self.assertIn("GROUP_UPDATE_UNSUPPORTED", {i.code for i in clipboard_issues})
        self.assertEqual(
            check_capabilities(spec, FILE_BACKEND, existing_screen_ids={7}),
            [],
        )

    def test_issue_and_capabilities_serialize(self) -> None:
        issue = CapabilityIssue(
            code="X", severity="warning", message="m", context={"a": 1}
        )
        self.assertEqual(issue.to_dict()["context"], {"a": 1})
        with self.assertRaises(ValueError):
            CapabilityIssue(code="X", severity="fatal", message="m")

        payload = FILE_BACKEND.to_dict()
        self.assertEqual(payload["group_support"], "full")
        self.assertIn("normal", payload["screen_kinds"])
        with self.assertRaises(ValueError):
            BackendCapabilities(
                name="bad",
                offline=True,
                screen_kinds=frozenset({"bogus"}),
                empty_screen_kinds=frozenset(),
                group_support=GroupSupport.NONE,
                update_existing_screen=False,
                id_mode=IdMode.PREDICTED,
                remapped_refs=frozenset(),
            )


if __name__ == "__main__":
    unittest.main()