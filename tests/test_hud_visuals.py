"""Pure-function and settings tests for the Win32 bridge HUD visuals."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.bridge.hud import (  # noqa: E402
    STATUS_LABELS_ZH,
    THEMES,
    BridgeHudWindow,
    HudSettings,
    _hit_target,
    _rounded_inset,
    _settings_rects,
    _status_color,
    load_hud_settings,
    save_hud_settings,
)


def _center(rect: tuple[int, int, int, int]) -> tuple[int, int]:
    x, y, w, h = rect
    return x + w // 2, y + h // 2


class TestHudThemes(unittest.TestCase):
    def test_theme_catalog(self) -> None:
        self.assertEqual(set(THEMES), {"navy", "graphite", "teal"})
        self.assertEqual({theme.label for theme in THEMES.values()}, {"海军蓝", "石墨黑", "青绿"})
        self.assertEqual(len({theme.acrylic_tint for theme in THEMES.values()}), 3)

    def test_status_labels_and_colors(self) -> None:
        self.assertEqual(
            STATUS_LABELS_ZH,
            {
                "idle": "就绪",
                "working": "执行中",
                "success": "完成",
                "warning": "降级",
                "error": "异常",
            },
        )
        for theme in THEMES.values():
            self.assertEqual(_status_color(theme, "idle"), theme.accent)
            self.assertEqual(_status_color(theme, "working"), theme.accent)
            self.assertEqual(_status_color(theme, "success"), theme.success)
            self.assertEqual(_status_color(theme, "warning"), theme.warning)
            self.assertEqual(_status_color(theme, "error"), theme.danger)
            self.assertEqual(_status_color(theme, "unknown"), theme.muted)


class TestHudSettings(unittest.TestCase):
    def test_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hud_settings.json"
            expected = HudSettings(theme="teal", density="compact", glass=False)
            save_hud_settings(expected, path)
            self.assertEqual(load_hud_settings(path), expected)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload, {"theme": "teal", "density": "compact", "glass": False})

    def test_invalid_values_fall_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hud_settings.json"
            path.write_text(
                json.dumps({"theme": "missing", "density": "huge", "glass": "off"}),
                encoding="utf-8",
            )
            loaded = load_hud_settings(path)
            self.assertEqual(loaded.theme, "navy")
            self.assertEqual(loaded.density, "dashboard")
            self.assertFalse(loaded.glass)

            path.write_text("not-json", encoding="utf-8")
            self.assertEqual(load_hud_settings(path), HudSettings())

    def test_missing_file_uses_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_hud_settings(Path(tmp) / "missing.json")
            self.assertEqual(loaded, HudSettings())


class TestHudLayout(unittest.TestCase):
    def _assert_layout(self, width: int, height: int) -> dict[str, tuple[int, int, int, int]]:
        rects = _settings_rects(width, height)
        for key, (x, y, w, h) in rects.items():
            self.assertGreaterEqual(x, 0, key)
            self.assertGreaterEqual(y, 0, key)
            self.assertGreater(w, 0, key)
            self.assertGreater(h, 0, key)
            self.assertLessEqual(x + w, width, key)
            self.assertLessEqual(y + h, height, key)

        panel_x, panel_y, panel_w, panel_h = rects["panel"]
        for key in (
            "done",
            "reset",
            "theme:navy",
            "theme:graphite",
            "theme:teal",
            "density:dashboard",
            "density:compact",
            "glass:on",
            "glass:off",
        ):
            x, y, w, h = rects[key]
            self.assertTrue(panel_x <= x and panel_y <= y, key)
            self.assertTrue(x + w <= panel_x + panel_w and y + h <= panel_y + panel_h, key)

        for left, right in (
            ("theme:navy", "theme:graphite"),
            ("theme:graphite", "theme:teal"),
            ("density:dashboard", "density:compact"),
            ("glass:on", "glass:off"),
        ):
            lx, ly, lw, lh = rects[left]
            rx, ry, rw, rh = rects[right]
            self.assertLessEqual(lx + lw, rx, left)
            self.assertEqual(ly, ry, left)
        return rects

    def test_dashboard_layout(self) -> None:
        self._assert_layout(420, 288)

    def test_compact_layout(self) -> None:
        self._assert_layout(420, 232)

    def test_custom_layout(self) -> None:
        self._assert_layout(400, 260)


class TestHudHitTargets(unittest.TestCase):
    def test_gear_and_close_are_always_clickable(self) -> None:
        rects = _settings_rects(420, 288)
        self.assertEqual(_hit_target(420, 288, False, *_center(rects["gear"])), "gear")
        self.assertEqual(_hit_target(420, 288, False, *_center(rects["close"])), "close")

    def test_settings_controls_require_open_sheet(self) -> None:
        rects = _settings_rects(420, 288)
        theme_center = _center(rects["theme:navy"])
        density_center = _center(rects["density:compact"])
        glass_center = _center(rects["glass:off"])
        self.assertEqual(_hit_target(420, 288, False, *theme_center), "")
        self.assertEqual(_hit_target(420, 288, True, *theme_center), "theme:navy")
        self.assertEqual(_hit_target(420, 288, True, *density_center), "density:compact")
        self.assertEqual(_hit_target(420, 288, True, *glass_center), "glass:off")

    def test_panel_background_and_outside_are_not_targets(self) -> None:
        self.assertEqual(_hit_target(420, 288, True, 300, 200), "")
        self.assertEqual(_hit_target(420, 288, True, 419, 287), "")


class TestRoundedGeometry(unittest.TestCase):
    def test_inset_is_symmetric_and_zero_in_the_middle(self) -> None:
        for radius in (4, 8, 16):
            height = 2 * radius + 8
            insets = [_rounded_inset(row, height, radius) for row in range(height)]
            self.assertEqual(insets[0], insets[-1])
            self.assertGreater(insets[0], 0)
            self.assertEqual(insets[height // 2], 0)
            self.assertTrue(all(value >= 0 for value in insets))

    def test_zero_radius_is_square(self) -> None:
        self.assertEqual(_rounded_inset(0, 24, 0), 0)
        self.assertEqual(_rounded_inset(23, 24, 0), 0)


class TestHudWindowDefaults(unittest.TestCase):
    def test_defaults_without_starting_window(self) -> None:
        hud = BridgeHudWindow()
        self.assertEqual(hud.anchor, "top_right")
        self.assertEqual(hud.width, 420)
        self.assertEqual(hud.height, 288)
        self.assertEqual(hud._active_height, 288)
        self.assertEqual(hud._settings.theme, "navy")
        self.assertEqual(hud._settings.density, "dashboard")
        self.assertTrue(hud._settings.glass)
        self.assertEqual(hud._height_for_density("compact"), 232)
        self.assertEqual(hud._height_for_density("dashboard"), 288)


if __name__ == "__main__":
    unittest.main()