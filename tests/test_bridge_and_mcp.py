"""Tests for ITP Desktop Bridge (auto-paste, UIPI safety downgrade, undo, PNG, HTTP & MCP)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib import error as urlerror
from urllib import request as urlrequest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from itpeasy.bridge.automation import BridgeController, VK_V, VK_Z  # noqa: E402
from itpeasy.bridge.capture import compare_bgra_frames, encode_bgra_to_png  # noqa: E402
from itpeasy.bridge.hud import (  # noqa: E402
    BridgeHudWindow,
    format_widget_step_zh,
    summarize_widgets_zh,
    widget_type_label_zh,
)
from itpeasy.bridge.server import create_bridge_server  # noqa: E402
from itpeasy.bridge.service import ensure_bridge_running, resolve_bridge_url  # noqa: E402
from itpeasy.bridge.tree import (  # noqa: E402
    find_paste_in_menu_ocr_lines,
    parse_project_tree_ocr_lines,
)
from itpeasy.bridge.window import WindowInfo  # noqa: E402
from itpeasy.dsl.models import ScreenSpec  # noqa: E402
from itpeasy.mcp_server.server import MCPDispatcher  # noqa: E402


def _sample_spec_dict() -> dict:
    return {
        "dsl_version": "1.0",
        "project_name": "itpeasy_test1",
        "canvas": {"width": 1024, "height": 768},
        "widgets": [
            {"type": "card", "name": "Card1", "x": 20, "y": 20, "width": 300, "height": 120, "text": ""},
            {"type": "text", "name": "Lbl1", "x": 36, "y": 36, "width": 160, "height": 32, "text": "测试标签"},
            {"type": "button", "name": "Btn1", "x": 36, "y": 80, "width": 110, "height": 44, "variant": "primary", "text": "启动"},
        ],
    }


class TestBridgeAndMCP(unittest.TestCase):
    def test_png_encoder_produces_valid_png(self) -> None:
        # 2x2 solid blue-ish BGRA image
        bgra = bytes([255, 128, 0, 255] * 4)
        png = encode_bgra_to_png(bgra, 2, 2)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn(b"IHDR", png)
        self.assertIn(b"IDAT", png)
        self.assertTrue(png.endswith(b"IEND\xaeB`\x82"))

    def test_controller_auto_paste_undo_and_capture(self) -> None:
        written: list[list[tuple[str, bytes]]] = []
        sent_keys: list[int] = []

        fake_win = WindowInfo(
            hwnd=0x1234,
            pid=51136,
            title="InoTouchPad - itpeasy_test1",
            class_name="Qt5QWindowIcon",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def fake_capture(hwnd: int, out_path: Path | None = None) -> bytes:
            png = encode_bgra_to_png(bytes([0, 255, 0, 255] * 4), 2, 2)
            if out_path is not None:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(png)
            return png

        with tempfile.TemporaryDirectory() as tmp:
            ctrl = BridgeController(
                capture_dir=Path(tmp),
                clipboard_writer=lambda items: written.append(list(items)),
                window_finder=lambda: [fake_win],
                window_focuser=lambda hwnd: True,
                canvas_clicker=lambda hwnd: None,
                tree_paster=lambda hwnd: {"ok": True, "pasted": True},
                key_sender=lambda vk: sent_keys.append(vk),
                screenshot_capturer=fake_capture,
            )

            spec = ScreenSpec.from_dict(_sample_spec_dict())
            res = ctrl.apply_screen(
                spec,
                mode="auto_paste",
                capture_screenshot=True,
                target_version="V1R7C03SPC2",
                paste_delay_seconds=0.0,
            )
            self.assertTrue(res.ok)
            self.assertTrue(res.clipboard_written)
            self.assertTrue(res.pasted)
            self.assertEqual(res.mode_executed, "auto_paste")
            self.assertEqual(sent_keys, [VK_V])
            self.assertEqual(len(written), 1)
            self.assertIsNotNone(res.screenshot_path)
            assert res.screenshot_path is not None
            self.assertTrue(Path(res.screenshot_path).exists())

            undo_res = ctrl.undo(settle_seconds=0.0)
            self.assertTrue(undo_res.ok)
            self.assertTrue(undo_res.undone)
            self.assertEqual(sent_keys, [VK_V, VK_Z])

    def test_controller_downgrades_safely_on_uipi_mismatch(self) -> None:
        written = []
        sent_keys = []
        elevated_win = WindowInfo(
            hwnd=0x9999,
            pid=999,
            title="InoTouchPad - itpeasy_test1 (Admin)",
            class_name="Qt5QWindowIcon",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=False,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(items),
            window_finder=lambda: [elevated_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: None,
            tree_paster=lambda hwnd: {"ok": True, "pasted": True},
            key_sender=lambda vk: sent_keys.append(vk),
        )
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.clipboard_written)
        self.assertFalse(res.pasted)
        self.assertEqual(res.mode_executed, "clipboard_only")
        self.assertEqual(sent_keys, [])
        self.assertIn("UIPI", res.downgrade_reason or "")

    def test_controller_targets_matching_project_window(self) -> None:
        written = []
        focused_hwnds: list[int] = []
        clicked_hwnds: list[int] = []
        sent_keys: list[int] = []

        other_win = WindowInfo(
            hwnd=0x1111,
            pid=51136,
            title="D:/InoWork/HMI/HMI.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        target_win = WindowInfo(
            hwnd=0x2222,
            pid=38064,
            title="D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _focus(hwnd: int) -> bool:
            focused_hwnds.append(hwnd)
            return True

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(items),
            window_finder=lambda: [other_win, target_win],
            window_focuser=_focus,
            canvas_clicker=clicked_hwnds.append,
            tree_paster=lambda hwnd: {"ok": True, "pasted": True},
            key_sender=lambda vk: sent_keys.append(vk),
        )

        # Should focus target_win (0x2222) rather than other_win (0x1111)
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(focused_hwnds, [0x2222])
        self.assertEqual(clicked_hwnds, [0x2222])
        self.assertEqual(sent_keys, [VK_V])
        self.assertEqual(res.window_title, target_win.title)

        # Missing project should downgrade safely to clipboard_only instead of pasting into wrong project
        missing_dict = _sample_spec_dict()
        missing_dict["project_name"] = "nonexistent_proj"
        res_missing = ctrl.apply_screen(
            ScreenSpec.from_dict(missing_dict),
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res_missing.ok)
        self.assertTrue(res_missing.clipboard_written)
        self.assertFalse(res_missing.pasted)
        self.assertEqual(res_missing.mode_executed, "clipboard_only")
        self.assertEqual(focused_hwnds, [0x2222])
        self.assertEqual(clicked_hwnds, [0x2222])
        self.assertEqual(sent_keys, [VK_V])
        self.assertIn("nonexistent_proj", res_missing.downgrade_reason or "")

    def test_controller_whole_screen_auto_paste_uses_tree_paster(self) -> None:
        written: list[list[tuple[str, bytes]]] = []
        clicked_hwnds: list[int] = []
        tree_hwnds: list[int] = []
        sent_keys: list[int] = []

        fake_win = WindowInfo(
            hwnd=0x3333,
            pid=38064,
            title="D:/workspace/hmieasy/itpeasy/itpeasy_test1/itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_paster(hwnd: int) -> dict:
            tree_hwnds.append(hwnd)
            return {
                "ok": True,
                "pasted": True,
                "before_count": 1,
                "after_count": 2,
                "new_screen": {"name": "00002:AI_暗色集控大屏", "rect": [50, 200, 200, 224]},
                "menu_via": "uia_menu_click",
                "opened_new_screen": True,
            }

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(list(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=clicked_hwnds.append,
            tree_paster=_fake_tree_paster,
            key_sender=lambda vk: sent_keys.append(vk),
        )

        spec_dict = _sample_spec_dict()
        spec_dict["screen_name"] = "AI_暗色集控大屏"
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(spec_dict),
            mode="auto_paste",
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.clipboard_written)
        self.assertTrue(res.pasted)
        self.assertEqual(res.mode_executed, "auto_paste")
        self.assertEqual(tree_hwnds, [0x3333])
        self.assertEqual(clicked_hwnds, [])
        self.assertEqual(sent_keys, [])
        self.assertIn("tree", res.debug)
        self.assertEqual(res.debug["tree"]["new_screen"]["name"], "00002:AI_暗色集控大屏")
        self.assertIn("InoTouchPad/ScreenTree/copy", dict(written[0]))

    def test_parse_project_tree_ocr_lines_filters_canvas_tab_and_template_nodes(self) -> None:
        # Note: crop-relative coordinates (matching actual WinRT OCR capture with top=100, origin_y=89)
        lines = [
            {
                "text": "× 00001 ： 画 t",
                "words": [
                    {"text": "×", "rect": [283, 32, 8, 8]},
                    {"text": "00001", "rect": [331, 29, 55, 15]},
                    {"text": "：", "rect": [391, 33, 3, 11]},
                    {"text": "画", "rect": [395, 29, 20, 17]},
                    {"text": "t", "rect": [416, 29, 4, 17]},
                ],
            },
            {
                "text": "臨 囗 画 面 （ 1 / 512 ）",
                "words": [
                    {"text": "臨", "rect": [17, 69, 19, 17]},
                    {"text": "囗", "rect": [46, 65, 10, 11]},
                    {"text": "画", "rect": [85, 63, 20, 17]},
                    {"text": "面", "rect": [106, 63, 19, 17]},
                    {"text": "（", "rect": [126, 63, 6, 19]},
                    {"text": "1", "rect": [134, 63, 6, 15]},
                    {"text": "/", "rect": [144, 63, 9, 18]},
                    {"text": "512", "rect": [155, 63, 33, 15]},
                    {"text": "）", "rect": [189, 63, 6, 19]},
                ],
            },
            {
                "text": "添 加 画 面",
                "words": [
                    {"text": "添", "rect": [105, 99, 19, 18]},
                    {"text": "加", "rect": [125, 99, 19, 18]},
                    {"text": "画", "rect": [145, 100, 20, 17]},
                    {"text": "面", "rect": [166, 100, 19, 17]},
                ],
            },
            {
                "text": "0 00001 ： 画 面 1",
                "words": [
                    {"text": "0", "rect": [84, 139, 14, 10]},
                    {"text": "00001", "rect": [106, 136, 56, 16]},
                    {"text": "：", "rect": [166, 141, 4, 11]},
                    {"text": "画", "rect": [171, 136, 20, 19]},
                    {"text": "面", "rect": [192, 136, 19, 19]},
                    {"text": "1", "rect": [221, 136, 8, 16]},
                ],
            },
            {
                "text": "后 画 中 画",
                "words": [
                    {"text": "后", "rect": [83, 174, 16, 15]},
                    {"text": "画", "rect": [105, 174, 20, 17]},
                    {"text": "中", "rect": [126, 173, 18, 18]},
                    {"text": "画", "rect": [145, 174, 20, 17]},
                ],
            },
            {
                "text": "添 加 模 板 画 面",
                "words": [
                    {"text": "添", "rect": [125, 284, 19, 18]},
                    {"text": "加", "rect": [145, 284, 19, 18]},
                    {"text": "模", "rect": [165, 284, 20, 19]},
                    {"text": "板", "rect": [185, 284, 20, 19]},
                    {"text": "画", "rect": [206, 285, 19, 17]},
                    {"text": "面", "rect": [226, 285, 19, 17]},
                ],
            },
        ]
        parsed = parse_project_tree_ocr_lines(lines, origin_x=-11, origin_y=89)
        self.assertEqual(parsed["screen_count"], 1)
        self.assertEqual(parsed["max_screens"], 512)
        self.assertIsNotNone(parsed["add_screen_item"])
        self.assertEqual(parsed["add_screen_item"]["name"], "添加画面")
        self.assertEqual(len(parsed["screen_items"]), 1)
        self.assertEqual(parsed["screen_items"][0]["screen_id"], "00001")
        self.assertEqual(parsed["screen_items"][0]["name"], "00001:画面1")
        # word span [106,136]..[229,155] translated by (-11, 89) -> [95, 225, 218, 244]
        self.assertEqual(parsed["screen_items"][0]["rect"], [95, 225, 218, 244])

    def test_find_paste_in_menu_ocr_lines_prefers_exact_paste(self) -> None:
        menu_lines = [
            {"text": "打开编辑器", "words": [{"text": "打开编辑器", "rect": [20, 10, 90, 20]}]},
            {"text": "粘贴到此处", "words": [{"text": "粘贴到此处", "rect": [20, 120, 90, 20]}]},
            {"text": "复制", "words": [{"text": "复制", "rect": [20, 40, 40, 20]}]},
            {"text": "粘 贴", "words": [{"text": "粘", "rect": [20, 70, 18, 20]}, {"text": "贴", "rect": [40, 70, 18, 20]}]},
            {"text": "删除", "words": [{"text": "删除", "rect": [20, 100, 40, 20]}]},
        ]
        match = find_paste_in_menu_ocr_lines(
            menu_lines, origin_x=100, origin_y=200, click_x=150, click_y=230
        )
        self.assertIsNotNone(match)
        self.assertEqual(match["name"], "粘贴")
        self.assertEqual(match["rect"], [120, 270, 158, 290])

    def test_parse_project_tree_ocr_lines_recovers_split_and_truncated_screen_ids(self) -> None:
        base_lines = [
            {
                "text": "囗 画 面 （ 2 / 512 ）",
                "words": [
                    {"text": "囗", "rect": [46, 65, 10, 11]},
                    {"text": "画", "rect": [85, 63, 20, 17]},
                    {"text": "面", "rect": [106, 63, 19, 17]},
                    {"text": "（", "rect": [126, 63, 6, 19]},
                    {"text": "2", "rect": [133, 63, 10, 15]},
                    {"text": "/", "rect": [144, 63, 9, 18]},
                    {"text": "512", "rect": [155, 63, 33, 15]},
                    {"text": "）", "rect": [189, 63, 6, 19]},
                ],
            },
            {
                "text": "添 加 画 面",
                "words": [
                    {"text": "添", "rect": [105, 99, 19, 18]},
                    {"text": "加", "rect": [125, 99, 19, 18]},
                    {"text": "画", "rect": [145, 100, 20, 17]},
                    {"text": "面", "rect": [166, 100, 19, 17]},
                ],
            },
            {
                "text": "0 00001 ： 画 面 1",
                "words": [
                    {"text": "0", "rect": [84, 139, 14, 10]},
                    {"text": "00001", "rect": [106, 136, 56, 16]},
                    {"text": "：", "rect": [166, 141, 4, 11]},
                    {"text": "画", "rect": [171, 136, 20, 19]},
                    {"text": "面", "rect": [192, 136, 19, 19]},
                    {"text": "1", "rect": [221, 136, 8, 16]},
                ],
            },
        ]
        stop_line = {
            "text": "后 画 中 画",
            "words": [
                {"text": "后", "rect": [83, 224, 16, 15]},
                {"text": "画", "rect": [105, 224, 20, 17]},
                {"text": "中", "rect": [126, 223, 18, 18]},
                {"text": "画", "rect": [145, 224, 20, 17]},
            ],
        }
        variant_split = {
            "text": "囗 0 1 3 ： 参 数 设 定",
            "words": [
                {"text": "囗", "rect": [84, 189, 14, 10]},
                {"text": "0", "rect": [106, 187, 10, 15]},
                {"text": "1", "rect": [143, 187, 6, 15]},
                {"text": "3", "rect": [154, 187, 10, 15]},
                {"text": "：", "rect": [166, 191, 3, 11]},
                {"text": "参", "rect": [170, 186, 19, 18]},
                {"text": "数", "rect": [188, 185, 22, 20]},
                {"text": "设", "rect": [211, 187, 19, 18]},
                {"text": "定", "rect": [231, 186, 19, 18]},
            ],
        }
        variant_truncated = {
            "text": "。 013 ： 参 数 设 定",
            "words": [
                {"text": "。", "rect": [84, 189, 14, 10]},
                {"text": "013", "rect": [106, 187, 58, 15]},
                {"text": "：", "rect": [166, 191, 3, 11]},
                {"text": "参", "rect": [170, 186, 19, 18]},
                {"text": "数", "rect": [188, 185, 22, 20]},
                {"text": "设", "rect": [211, 187, 19, 18]},
                {"text": "定", "rect": [231, 186, 19, 18]},
            ],
        }

        origin_x, origin_y = -11, 89
        for variant in (variant_split, variant_truncated):
            parsed = parse_project_tree_ocr_lines(
                base_lines + [variant, stop_line],
                origin_x=origin_x,
                origin_y=origin_y,
            )
            self.assertEqual(parsed["screen_count"], 2)
            self.assertEqual(len(parsed["screen_items"]), 2)
            item_13 = parsed["screen_items"][1]
            self.assertEqual(item_13["screen_id"], "00013")
            self.assertEqual(item_13["name"], "00013:参数设定")
            self.assertEqual(item_13["rect"][0], 106 + origin_x)
            self.assertEqual(item_13["rect"][2], 250 + origin_x)

    def test_controller_widget_by_widget_on_current_canvas(self) -> None:
        written = []
        clicked = []
        sent_keys = []
        fake_win = WindowInfo(
            hwnd=0x1111,
            pid=999,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: clicked.append(hwnd) or {"clicked": True, "point": [500, 300]},
            key_sender=lambda vk: sent_keys.append(vk),
            foreground_checker=lambda: 0x1111,
        )
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="auto_paste",
            paste_scope="widgets",
            paste_strategy="widget_by_widget",
            step_delay_seconds=0.0,
            paste_delay_seconds=0.0,
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(res.strategy_executed, "widget_by_widget")
        self.assertEqual(len(written), 3)
        self.assertEqual(clicked, [0x1111])
        self.assertEqual(sent_keys, [VK_V, VK_V, VK_V])
        self.assertEqual(res.debug["steps"]["pasted_widgets"], 3)
        self.assertIsNone(res.debug["steps"]["aborted_reason"])

    def test_controller_widget_by_widget_whole_screen_seeds_tree_then_steps(self) -> None:
        written = []
        tree_calls = []
        clicked = []
        sent_keys = []
        fake_win = WindowInfo(
            hwnd=0x2222,
            pid=999,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            tree_paster=lambda hwnd: tree_calls.append(hwnd) or {"ok": True, "pasted": True, "new_screen": {"name": "00015:AI"}},
            canvas_clicker=lambda hwnd: clicked.append(hwnd) or {"clicked": True, "point": [500, 300]},
            key_sender=lambda vk: sent_keys.append(vk),
            foreground_checker=lambda: 0x2222,
        )
        spec_dict = _sample_spec_dict()
        spec_dict["screen_name"] = "AI_分步页面"
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(spec_dict),
            mode="auto_paste",
            paste_scope="whole_screen",
            paste_strategy="widget_by_widget",
            step_delay_seconds=0.0,
            paste_delay_seconds=0.0,
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(res.strategy_executed, "widget_by_widget")
        self.assertEqual(tree_calls, [0x2222])
        self.assertEqual(clicked, [0x2222])
        self.assertEqual(len(written), 3)
        self.assertIn("InoTouchPad/ScreenTree/copy", written[0])
        self.assertIn("InoTouchPad/Screen/copy", written[1])
        self.assertIn("InoTouchPad/Screen/copy", written[2])
        self.assertEqual(sent_keys, [VK_V, VK_V])
        self.assertTrue(res.debug["steps"]["seeded_via_tree"])
        self.assertEqual(res.debug["steps"]["pasted_widgets"], 3)

    def test_controller_widget_by_widget_aborts_safely_on_foreground_loss(self) -> None:
        fg_sequence = iter([0x1111, 0x9999])
        sent_keys = []
        fake_win = WindowInfo(
            hwnd=0x1111,
            pid=999,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [500, 300]},
            key_sender=lambda vk: sent_keys.append(vk),
            foreground_checker=lambda: next(fg_sequence, 0x9999),
        )
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="auto_paste",
            paste_scope="widgets",
            paste_strategy="widget_by_widget",
            step_delay_seconds=0.0,
            paste_delay_seconds=0.0,
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        self.assertEqual(sent_keys, [VK_V])
        self.assertEqual(res.debug["steps"]["pasted_widgets"], 1)
        self.assertIsNotNone(res.debug["steps"]["aborted_reason"])
        self.assertIsNotNone(res.downgrade_reason)

    def test_controller_widget_by_widget_clipboard_only_falls_back_to_batch(self) -> None:
        written = []
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [],
        )
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="clipboard_only",
            paste_scope="widgets",
            paste_strategy="widget_by_widget",
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.clipboard_written)
        self.assertFalse(res.pasted)
        self.assertEqual(res.strategy_requested, "widget_by_widget")
        self.assertEqual(res.strategy_executed, "batch")
        self.assertEqual(len(written), 1)
        self.assertTrue(res.warnings)

    def test_apply_widgets_scope_omits_screen_events(self) -> None:
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        written: list[dict[str, bytes]] = []
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [],
        )
        spec_dict = _sample_spec_dict()
        spec_dict["screen_events"] = [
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
        ]
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(spec_dict),
            mode="clipboard_only",
            paste_scope="widgets",
            target_version="V1R7C03SPC2",
        )
        self.assertTrue(res.ok)
        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        parsed = adapter.parse_screen_copy(written[0]["InoTouchPad/Screen/copy"])
        self.assertEqual(parsed.events, [])

    def test_apply_whole_screen_scope_carries_screen_events(self) -> None:
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        written: list[dict[str, bytes]] = []
        tree_calls: list[int] = []
        fake_win = WindowInfo(
            hwnd=0x5555,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            tree_paster=lambda hwnd: tree_calls.append(hwnd)
            or {"ok": True, "pasted": True, "new_screen": {"name": "00002:AI事件画面"}},
        )
        spec_dict = _sample_spec_dict()
        spec_dict["screen_name"] = "AI事件画面"
        spec_dict["screen_events"] = [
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
        ]
        res = ctrl.apply_screen(
            ScreenSpec.from_dict(spec_dict),
            mode="auto_paste",
            paste_scope="whole_screen",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertEqual(tree_calls, [0x5555])
        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        parsed = adapter.parse_screen_copy(
            written[0]["InoTouchPad/ScreenContents/copy"]
        )
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name, e.args_expr) for e in parsed.events],
            [(-1, "loaded()", "load_1", "()")],
        )

    def test_apply_project_seeds_screen_events_without_fabricated_widgets(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        written: list[dict[str, bytes]] = []
        opened_targets: list[int | str] = []
        tree_kinds: list[str] = []
        next_sid = {"val": 2}

        fake_win = WindowInfo(
            hwnd=0x6666,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_inspector(hwnd: int) -> dict:
            return {
                "screen_items": [
                    {"screen_id": "00001", "name": "00001:画面_1", "rect": [40, 180, 180, 200]}
                ],
                "screen_count": 1,
                "max_screens": 512,
            }

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            tree_kinds.append(screen_kind)
            sid = next_sid["val"]
            next_sid["val"] += 1
            return {
                "ok": True,
                "pasted": True,
                "new_screen_id": sid,
                "new_screen_name": f"OCR_{sid}",
            }

        def _fake_opener(
            hwnd: int, target: int | str, *, screen_kind: str = "normal"
        ) -> dict:
            opened_targets.append(target)
            return {"ok": True, "opened": True, "screen": {"screen_id": target}}

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=_fake_tree_inspector,
            screen_opener=_fake_opener,
            key_sender=lambda vk: None,
        )

        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "with_widgets",
                        "screen_name": "有控件",
                        "widgets": [
                            {"type": "text", "name": "A", "x": 10, "y": 10, "width": 100, "height": 30, "text": "A"},
                            {"type": "text", "name": "B", "x": 10, "y": 60, "width": 100, "height": 30, "text": "B"},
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
                    },
                    {
                        "screen_key": "only_events",
                        "screen_name": "只事件",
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
        res = ctrl.apply_project(
            project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        # Stage 1 seeds both screens; stage 2 only pastes the remaining widget
        # of the first screen (the second screen has none by design).
        self.assertEqual(len(written), 3)
        self.assertEqual(tree_kinds, ["normal", "normal"])
        self.assertEqual(opened_targets, [2])

        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        seed_with_widgets = adapter.parse_screen_copy(
            written[0]["InoTouchPad/ScreenContents/copy"]
        )
        self.assertEqual(len(seed_with_widgets.widgets), 1)
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name) for e in seed_with_widgets.events],
            [(-1, "loaded()", "load_1")],
        )
        seed_only_events = adapter.parse_screen_copy(
            written[1]["InoTouchPad/ScreenContents/copy"]
        )
        self.assertEqual(seed_only_events.widgets, [])
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name, e.args_expr) for e in seed_only_events.events],
            [(-1, "loaded()", "imagesScan", None)],
        )
        remaining = adapter.parse_screen_copy(
            written[2]["InoTouchPad/Screen/copy"]
        )
        self.assertNotIn(-1, [e.sender_id for e in remaining.events])

    def test_apply_project_clears_seed_placeholder_for_first_widget_with_nav(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)

        written: list[dict[str, bytes]] = []
        order: list[tuple] = []
        next_sid = {"val": 10}
        current = {"sid": None}
        # Simulated per-screen widget name list, mutated by seed / clear / paste.
        screen_widgets: dict[int, list[str]] = {}
        seed_order: list[int] = []

        fake_win = WindowInfo(
            hwnd=0x7777,
            pid=38100,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_inspector(hwnd: int) -> dict:
            return {"screen_items": [], "screen_count": 0, "max_screens": 512}

        def _writer(items) -> None:
            written.append(dict(items))

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            sid = next_sid["val"]
            next_sid["val"] += 1
            seed = adapter.parse_screen_copy(written[-1]["InoTouchPad/ScreenContents/copy"])
            screen_widgets[sid] = [w.object_name for w in seed.widgets]
            seed_order.append(sid)
            order.append(("seed", sid))
            return {"ok": True, "pasted": True, "new_screen_id": sid, "new_screen_name": f"OCR_{sid}"}

        def _fake_opener(hwnd: int, target: int | str, *, screen_kind: str = "normal") -> dict:
            current["sid"] = int(target)
            order.append(("open", int(target)))
            return {"ok": True, "opened": True}

        def _fake_canvas(hwnd: int) -> dict:
            order.append(("canvas", current["sid"]))
            return {"clicked": True}

        def _fake_key_sender(vk: int) -> None:
            if vk == VK_V:
                pasted = adapter.parse_screen_copy(written[-1]["InoTouchPad/Screen/copy"])
                screen_widgets[current["sid"]].extend(w.object_name for w in pasted.widgets)
                order.append(("paste", current["sid"]))

        def _fake_key_sequence(steps: list[str]) -> None:
            order.append(("seq", current["sid"], list(steps)))
            if any(str(s).strip().lower() == "delete" for s in steps):
                screen_widgets[current["sid"]] = []

        ctrl = BridgeController(
            clipboard_writer=_writer,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=_fake_canvas,
            tree_paster=_fake_tree_paster,
            tree_inspector=_fake_tree_inspector,
            screen_opener=_fake_opener,
            key_sender=_fake_key_sender,
            key_sequence_sender=_fake_key_sequence,
        )

        project = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "nav_first",
                        "screen_name": "首控件导航",
                        "widgets": [
                            {
                                "type": "button",
                                "name": "NavBtn",
                                "x": 10,
                                "y": 10,
                                "width": 100,
                                "height": 40,
                                "text": "跳转",
                                "navigate_to": "plain_first",
                            },
                            {"type": "text", "name": "Lbl", "x": 10, "y": 60, "width": 100, "height": 30, "text": "L"},
                        ],
                        "screen_events": [
                            {
                                "trigger": "loaded()",
                                "signal": "loaded()",
                                "actions": [
                                    {"type": "native", "slot": "load_1", "args": "()", "signal": "loaded()"}
                                ],
                            }
                        ],
                    },
                    {
                        "screen_key": "plain_first",
                        "screen_name": "首控件无动作",
                        "widgets": [
                            {"type": "text", "name": "A", "x": 10, "y": 10, "width": 100, "height": 30, "text": "A"},
                            {"type": "text", "name": "B", "x": 10, "y": 60, "width": 100, "height": 30, "text": "B"},
                        ],
                    },
                    {
                        "screen_key": "only_events",
                        "screen_name": "只事件",
                        "widgets": [],
                        "screen_events": [
                            {
                                "trigger": "loaded()",
                                "signal": "loaded()",
                                "actions": [
                                    {"type": "native", "slot": "imagesScan", "args": None, "signal": "loaded()"}
                                ],
                            }
                        ],
                    },
                ]
            }
        )
        res = ctrl.apply_project(
            project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)

        nav_sid, plain_sid, events_sid = seed_order
        # Stage 1 seeds three screens in order; stage 2 only touches the two
        # screens that still have widgets to paste.
        self.assertEqual([s for s in seed_order], [nav_sid, plain_sid, events_sid])
        self.assertEqual([o[0] for o in order].count("seed"), 3)

        # First-widget-with-nav screen: placeholder cleared, real widgets intact,
        # the nav widget appears exactly once.
        self.assertEqual(screen_widgets[nav_sid], ["NavBtn", "Lbl"])
        self.assertNotIn("__itpeasy_seed__", screen_widgets[nav_sid])
        self.assertEqual(screen_widgets[nav_sid].count("NavBtn"), 1)

        # First-widget-without-nav screen: unchanged behaviour (seed first, paste rest).
        self.assertEqual(screen_widgets[plain_sid], ["A", "B"])

        # Zero-widget screen: no seed widget, no stage-2 paste.
        self.assertEqual(screen_widgets[events_sid], [])

        # The clear action fires exactly once, on the nav screen only, after its
        # seed and before its widget paste.
        seq_calls = [o for o in order if o[0] == "seq"]
        self.assertEqual(len(seq_calls), 1)
        self.assertEqual(seq_calls[0][1], nav_sid)
        self.assertEqual(seq_calls[0][2], ["ctrl+a", "wait:80", "delete"])
        nav_seed_idx = order.index(("seed", nav_sid))
        nav_seq_idx = order.index(seq_calls[0])
        nav_paste_idx = order.index(("paste", nav_sid))
        self.assertLess(nav_seed_idx, nav_seq_idx)
        self.assertLess(nav_seq_idx, nav_paste_idx)

        # The nav screen's seed still carries the placeholder + screen events;
        # the plain screen's seed carries its first widget; the events-only
        # screen's seed is empty but keeps its screen events.
        nav_seed = adapter.parse_screen_copy(written[0]["InoTouchPad/ScreenContents/copy"])
        self.assertEqual([w.object_name for w in nav_seed.widgets], ["__itpeasy_seed__"])
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name) for e in nav_seed.events],
            [(-1, "loaded()", "load_1")],
        )
        plain_seed = adapter.parse_screen_copy(written[1]["InoTouchPad/ScreenContents/copy"])
        self.assertEqual([w.object_name for w in plain_seed.widgets], ["A"])
        events_seed = adapter.parse_screen_copy(written[2]["InoTouchPad/ScreenContents/copy"])
        self.assertEqual(events_seed.widgets, [])
        self.assertEqual(
            [(e.sender_id, e.signal, e.function_name, e.args_expr) for e in events_seed.events],
            [(-1, "loaded()", "imagesScan", None)],
        )

        # screen_targets / stage order unchanged: every screen registered once.
        self.assertEqual(res.screen_count, 3)
        self.assertEqual(len(res.screens), 3)

    def test_non_loopback_requires_token(self) -> None:
        with self.assertRaises(ValueError):
            create_bridge_server(host="0.0.0.0", port=0, token=None)

    def test_http_bridge_and_mcp_endpoints(self) -> None:
        written = []
        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(items),
            window_finder=lambda: [],
            canvas_clicker=lambda hwnd: None,
        )
        server = create_bridge_server(host="127.0.0.1", port=0, token="secret123", controller=ctrl)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"

            # Unauthorized request should be rejected
            with self.assertRaises(urlerror.HTTPError) as ctx:
                urlrequest.urlopen(f"{base}/api/health", timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            headers = {"Authorization": "Bearer secret123", "Content-Type": "application/json"}

            # Authorized health check
            req = urlrequest.Request(f"{base}/api/health", headers=headers)
            with urlrequest.urlopen(req, timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["ok"])

            # Streamable HTTP /mcp initialize + tools/list + tools/call
            mcp_init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            req = urlrequest.Request(
                f"{base}/mcp", data=json.dumps(mcp_init).encode("utf-8"), headers=headers, method="POST"
            )
            with urlrequest.urlopen(req, timeout=5) as resp:
                r = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(r["result"]["serverInfo"]["name"], "itpeasy")

            # Test MCPDispatcher proxy mode pointing to this HTTP Bridge!
            proxy = MCPDispatcher(bridge_url=base, bridge_token="secret123")
            tools_resp = proxy.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            assert tools_resp is not None
            tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
            self.assertIn("itp_apply_screen", tool_names)
            self.assertIn("itp_undo", tool_names)

            call_resp = proxy.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "itp_apply_screen",
                        "arguments": {
                            "screen": _sample_spec_dict(),
                            "mode": "clipboard_only",
                            "target_version": "V1R7C03SPC2",
                        },
                    },
                }
            )
            assert call_resp is not None
            self.assertFalse(call_resp["result"]["isError"])
            result_payload = json.loads(call_resp["result"]["content"][0]["text"])
            self.assertTrue(result_payload["clipboard_written"])
            self.assertEqual(result_payload["widget_count"], 3)
            self.assertEqual(len(written), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_controller_and_mcp_multi_screen_project_orchestration(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        written: list[dict[str, bytes]] = []
        opened_targets: list[int | str] = []
        clicked_hwnds: list[int] = []
        sent_keys: list[int] = []
        next_sid = {"val": 2}

        fake_win = WindowInfo(
            hwnd=0x4444,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_inspector(hwnd: int) -> dict:
            return {
                "screen_items": [
                    {"screen_id": "00001", "name": "00001:画面_1", "rect": [40, 180, 180, 200]}
                ],
                "screen_count": 1,
                "max_screens": 512,
            }

        def _fake_tree_paster(hwnd: int) -> dict:
            sid = next_sid["val"]
            next_sid["val"] += 1
            return {
                "ok": True,
                "pasted": True,
                "new_screen": {"screen_id": f"{sid:05d}", "name": f"{sid:05d}:OCR_Garbled_{sid}"},
                "new_screen_id": sid,
                "new_screen_name": f"OCR_Garbled_{sid}",
            }

        def _fake_opener(hwnd: int, target: int | str) -> dict:
            opened_targets.append(target)
            return {"ok": True, "opened": True, "screen": {"screen_id": target}}

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: clicked_hwnds.append(hwnd) or {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=_fake_tree_inspector,
            screen_opener=_fake_opener,
            key_sender=lambda vk: sent_keys.append(vk),
            key_sequence_sender=lambda steps: None,
        )

        # List & open screen via controller
        listed = ctrl.list_screens()
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["screens"][0]["screen_id"], 1)
        opened = ctrl.open_screen(1)
        self.assertTrue(opened["ok"])
        self.assertEqual(opened_targets, [1])

        # Cyclic A <-> B project: first widget on both screens is a navigation button
        cyclic_project = ProjectSpec.from_dict(
            {
                "project_name": "itpeasy_test1",
                "screens": [
                    {
                        "screen_key": "page_a",
                        "screen_name": "页面A",
                        "widgets": [
                            {
                                "type": "button",
                                "name": "BtnAtoB",
                                "x": 40,
                                "y": 40,
                                "width": 140,
                                "height": 44,
                                "text": "去页面B",
                                "navigate_to": "page_b",
                            }
                        ],
                    },
                    {
                        "screen_key": "page_b",
                        "screen_name": "页面B",
                        "widgets": [
                            {
                                "type": "bit_button",
                                "name": "BitBtoA",
                                "x": 40,
                                "y": 40,
                                "width": 80,
                                "height": 44,
                                "navigate_to": "page_a",
                            }
                        ],
                    },
                ],
            }
        )

        res = ctrl.apply_project(
            cyclic_project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(res.screen_count, 2)
        self.assertEqual(res.screen_targets["page_a"], [2, "页面A"])
        self.assertEqual(res.screen_targets["page_b"], [3, "页面B"])
        # Stage 1 seeds 2 screens + Stage 2 opens & pastes widgets into screen 2 & 3
        self.assertEqual(len(written), 4)
        self.assertEqual(opened_targets, [1, 2, 3])
        self.assertEqual(sent_keys, [VK_V, VK_V])

        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        page_a_widgets = adapter.parse_screen_copy(written[2]["InoTouchPad/Screen/copy"])
        self.assertEqual(len(page_a_widgets.events), 1)
        self.assertEqual(page_a_widgets.events[0].args_expr, "(页面B#3%2)")
        page_b_widgets = adapter.parse_screen_copy(written[3]["InoTouchPad/Screen/copy"])
        self.assertEqual(page_b_widgets.widgets[0].prop_map()["activeScreenId"], 2)

        # Verify MCP dispatcher tools
        mcp = MCPDispatcher(controller=ctrl)
        tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 10, "method": "tools/list"})
        assert tools_resp is not None
        names = {t["name"] for t in tools_resp["result"]["tools"]}
        for expected in ("itp_list_screens", "itp_open_screen", "itp_validate_project", "itp_apply_project"):
            self.assertIn(expected, names)

        val_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "itp_validate_project", "arguments": {"project": cyclic_project.to_dict()}},
            }
        )
        assert val_resp is not None
        self.assertFalse(val_resp["result"]["isError"])
        self.assertTrue(json.loads(val_resp["result"]["content"][0]["text"])["valid"])

        app_resp = mcp.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "itp_apply_project",
                    "arguments": {
                        "project": cyclic_project.to_dict(),
                        "mode": "clipboard_only",
                        "target_version": "V1R7C03SPC2",
                    },
                },
            }
        )
        assert app_resp is not None
        self.assertFalse(app_resp["result"]["isError"])
        app_payload = json.loads(app_resp["result"]["content"][0]["text"])
        self.assertEqual(app_payload["mode_executed"], "clipboard_only")
        self.assertEqual(app_payload["screen_count"], 2)

    def test_tree_ocr_parses_popups_templates_and_controller_orchestrates_all_sections(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.qt.datastream import parse_property_stream
        from itpeasy.version.registry import ProfileRegistry

        # 1) OCR parsing across 画面 / 弹出画面 / 模板画面 sections
        ocr_lines = [
            {"text": "画面(1/512)", "words": [{"text": "画面", "rect": [40, 20, 40, 16]}, {"text": "(1/512)", "rect": [82, 20, 60, 16]}]},
            {"text": "添加画面", "words": [{"text": "添加画面", "rect": [60, 50, 70, 16]}]},
            {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [60, 80, 50, 16]}, {"text": ":画面_1", "rect": [112, 80, 60, 16]}]},
            {"text": "弹出画面", "words": [{"text": "弹出画面", "rect": [40, 120, 70, 16]}]},
            {"text": "添加弹出画面", "words": [{"text": "添加弹出画面", "rect": [60, 150, 90, 16]}]},
            {"text": "00003:确认弹窗", "words": [{"text": "00003", "rect": [60, 180, 50, 16]}, {"text": ":确认弹窗", "rect": [112, 180, 70, 16]}]},
            {"text": "模板画面(1/64)", "words": [{"text": "模板画面", "rect": [40, 220, 70, 16]}, {"text": "(1/64)", "rect": [112, 220, 50, 16]}]},
            {"text": "添加模板画面", "words": [{"text": "添加模板画面", "rect": [60, 250, 90, 16]}]},
            {"text": "40001:模板_1", "words": [{"text": "40001", "rect": [60, 280, 50, 16]}, {"text": ":模板_1", "rect": [112, 280, 60, 16]}]},
            {"text": "键盘画面(0/32)", "words": [{"text": "键盘画面", "rect": [40, 320, 70, 16]}]},
        ]
        parsed_tree = parse_project_tree_ocr_lines(ocr_lines)
        self.assertEqual(len(parsed_tree["screen_items"]), 1)
        self.assertEqual(parsed_tree["screen_items"][0]["screen_id"], "00001")
        self.assertEqual(len(parsed_tree["popup_items"]), 1)
        self.assertEqual(parsed_tree["popup_items"][0]["screen_id"], "00003")
        self.assertEqual(parsed_tree["template_count"], 1)
        self.assertEqual(len(parsed_tree["template_items"]), 1)
        self.assertEqual(parsed_tree["template_items"][0]["screen_id"], "40001")

        # 2) Orchestrate template + popup + normal screen project
        written: list[dict[str, bytes]] = []
        paste_calls: list[str] = []
        open_calls: list[tuple[int | str, str]] = []
        counters = {"normal": 10, "popup": 20, "template": 40001}

        fake_win = WindowInfo(
            hwnd=0x5555,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            paste_calls.append(screen_kind)
            sid = counters[screen_kind]
            counters[screen_kind] += 1
            return {
                "ok": True,
                "pasted": True,
                "new_screen_id": sid,
                "new_screen_name": f"OCR_{screen_kind}_{sid}",
            }

        def _fake_opener(hwnd: int, target: int | str, *, screen_kind: str = "normal") -> dict:
            open_calls.append((target, screen_kind))
            return {"ok": True, "opened": True}

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=lambda hwnd: parsed_tree,
            screen_opener=_fake_opener,
            key_sender=lambda vk: None,
        )

        listed = ctrl.list_screens()
        self.assertEqual(len(listed["popups"]), 1)
        self.assertEqual(len(listed["templates"]), 1)

        demo_tpl_path = Path(__file__).resolve().parent.parent / "examples" / "demo_template_and_popup_project.json"
        proj = ProjectSpec.from_dict(json.loads(demo_tpl_path.read_text(encoding="utf-8")))
        res = ctrl.apply_project(
            proj,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.pasted)
        self.assertEqual(paste_calls, ["template", "popup", "normal", "normal"])
        self.assertEqual(res.template_targets["main_chrome"], [40001, "公共框架模板"])
        self.assertEqual(res.popup_targets["confirm_reset"], [20, "清零确认弹窗"])
        self.assertEqual(res.screen_targets["main_monitor"], [10, "模板主监控"])
        self.assertEqual(res.screen_targets["param_setting"], [11, "模板工艺设定"])

        # Normal screen seed (written[2]) must already embed templateIds=['-40001']
        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        main_ci = adapter.parse_copy_info(written[2]["InoTouchPad/ScreenContents/copyInfo"])
        main_spd = {p.key: p.value for p in parse_property_stream(main_ci["screenPropertyData"].value)}
        self.assertEqual(main_spd["templateIds"], ["-40001"])

        # Stage 2 template widgets (written[4]) must point ActivateScreen to 10/11 & ShowPopup to 20
        tpl_widgets = adapter.parse_screen_copy(written[4]["InoTouchPad/Screen/copy"])
        self.assertIn("#10%2)", tpl_widgets.events[0].args_expr)
        self.assertIn("#11%2)", tpl_widgets.events[1].args_expr)
        self.assertEqual(tpl_widgets.events[2].function_name, "ActivatePreviousScreen")
        self.assertEqual(tpl_widgets.events[3].args_expr, "(清零确认弹窗#20%2,-1,-1)")

    def test_tree_ocr_and_apply_project_cover_sis_and_keyboard(self) -> None:
        from itpeasy.dsl.models import ProjectSpec

        ocr_lines = [
            {"text": "画面(1/512)", "words": [{"text": "画面", "rect": [40, 20, 40, 16]}, {"text": "(1/512)", "rect": [82, 20, 60, 16]}]},
            {"text": "添加画面", "words": [{"text": "添加画面", "rect": [60, 50, 70, 16]}]},
            {"text": "00001:主画面", "words": [{"text": "00001", "rect": [60, 80, 50, 16]}, {"text": ":主画面", "rect": [112, 80, 60, 16]}]},
            {"text": "画中画", "words": [{"text": "画中画", "rect": [40, 120, 60, 16]}]},
            {"text": "添加画中画", "words": [{"text": "添加画中画", "rect": [60, 150, 90, 16]}]},
            {"text": "00002:内嵌画面", "words": [{"text": "00002", "rect": [60, 180, 50, 16]}, {"text": ":内嵌画面", "rect": [112, 180, 70, 16]}]},
            {"text": "弹出画面", "words": [{"text": "弹出画面", "rect": [40, 220, 70, 16]}]},
            {"text": "模板画面", "words": [{"text": "模板画面", "rect": [40, 260, 70, 16]}]},
            {"text": "键盘画面(1/32)", "words": [{"text": "键盘画面", "rect": [40, 300, 70, 16]}, {"text": "(1/32)", "rect": [112, 300, 50, 16]}]},
            {"text": "添加键盘画面", "words": [{"text": "添加键盘画面", "rect": [60, 330, 100, 16]}]},
            {"text": "00003:键盘_1", "words": [{"text": "00003", "rect": [60, 360, 50, 16]}, {"text": ":键盘_1", "rect": [112, 360, 60, 16]}]},
        ]
        parsed_tree = parse_project_tree_ocr_lines(ocr_lines)
        self.assertEqual([i["screen_id"] for i in parsed_tree["screen_in_screen_items"]], ["00002"])
        self.assertEqual([i["screen_id"] for i in parsed_tree["keyboard_items"]], ["00003"])
        self.assertIsNotNone(parsed_tree["screen_in_screen_folder_item"])
        self.assertIsNotNone(parsed_tree["add_screen_in_screen_item"])
        self.assertIsNotNone(parsed_tree["add_keyboard_item"])

        written: list[dict[str, bytes]] = []
        paste_calls: list[str] = []
        counters = {"screen_in_screen": 20, "keyboard": 30, "normal": 10}

        fake_win = WindowInfo(
            hwnd=0x6666,
            pid=38065,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            paste_calls.append(screen_kind)
            sid = counters[screen_kind]
            counters[screen_kind] += 1
            return {
                "ok": True,
                "pasted": True,
                "new_screen_id": sid,
                "new_screen_name": f"OCR_{screen_kind}_{sid}",
            }

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=lambda hwnd: parsed_tree,
            screen_opener=lambda hwnd, target, *, screen_kind="normal": {
                "ok": True,
                "opened": True,
            },
            key_sender=lambda vk: None,
        )

        project = ProjectSpec.from_dict(
            {
                "project_name": "itpeasy_test1",
                "screens": [
                    {
                        "screen_name": "主画面",
                        "widgets": [
                            {"type": "button", "name": "main_btn", "x": 10, "y": 10}
                        ],
                    }
                ],
                "screen_in_screens": [
                    {
                        "screen_name": "内嵌画面",
                        "canvas": {"width": 400, "height": 480},
                        "widgets": [],
                    }
                ],
                "keyboards": [{"screen_name": "键盘_1", "widgets": []}],
            }
        )
        res = ctrl.apply_project(
            project,
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res.ok, res.downgrade_reason)
        self.assertEqual(paste_calls, ["screen_in_screen", "keyboard", "normal"])
        self.assertEqual(res.screen_in_screens[0]["screen_id"], 20)
        self.assertEqual(res.keyboards[0]["screen_id"], 30)
        self.assertEqual(res.screen_targets["主画面"], [10, "主画面"])
        self.assertEqual(res.screen_in_screen_targets["内嵌画面"], [20, "内嵌画面"])
        self.assertEqual(res.keyboard_targets["键盘_1"], [30, "键盘_1"])

    def test_auto_detect_project_name_from_active_window_when_omitted(self) -> None:
        from itpeasy.dsl.models import ProjectSpec
        from itpeasy.profiles.V1R7C03SPC2.adapter import V1R7C03SPC2Adapter
        from itpeasy.version.registry import ProfileRegistry

        written: list[dict[str, bytes]] = []
        fake_win = WindowInfo(
            hwnd=0x6666,
            pid=38064,
            title="D:/machines/SlitterPro/SlitterPro.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            return {"ok": True, "pasted": True, "new_screen_id": 2, "new_screen_name": "主画面"}

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=lambda hwnd: {"screen_items": [], "popup_items": [], "template_items": []},
            screen_opener=lambda hwnd, target, *, screen_kind="normal": {"ok": True, "opened": True},
            key_sender=lambda vk: None,
        )

        # Single screen with omitted project_name auto-detects "SlitterPro" from window title
        scr = ScreenSpec.from_dict(
            {
                "widgets": [
                    {"type": "text", "name": "Lbl", "x": 10, "y": 10, "width": 120, "height": 36, "text": "Hi"}
                ]
            }
        )
        res_scr = ctrl.apply_screen(scr, mode="auto_paste", target_version="V1R7C03SPC2", paste_delay_seconds=0.0)
        self.assertTrue(res_scr.ok)
        self.assertEqual(written[0]["InoTouchPad/Screen/projectName"], b"SlitterPro")

        # ProjectSpec with omitted project_name also picks up "SlitterPro"
        written.clear()
        proj = ProjectSpec.from_dict(
            {
                "screens": [
                    {
                        "screen_key": "home",
                        "screen_name": "主页",
                        "widgets": [
                            {"type": "card", "name": "Bg", "x": 0, "y": 0, "width": 200, "height": 100},
                            {"type": "text", "name": "Title", "x": 20, "y": 20, "width": 120, "height": 36, "text": "Home"},
                        ],
                    }
                ]
            }
        )
        res_proj = ctrl.apply_project(proj, mode="auto_paste", target_version="V1R7C03SPC2", paste_delay_seconds=0.0)
        self.assertTrue(res_proj.ok)
        self.assertEqual(res_proj.project_name, "SlitterPro")
        adapter = ProfileRegistry().resolve("V1R7C03SPC2").adapter
        assert isinstance(adapter, V1R7C03SPC2Adapter)
        parsed = adapter.parse_screen_copy(written[1]["InoTouchPad/Screen/copy"])
        assert parsed.xml_meta is not None
        self.assertEqual(parsed.xml_meta.project, "SlitterPro")

    def test_project_tree_ocr_digit_normalization_and_2x_fallback(self) -> None:
        from unittest.mock import patch
        # P31-B: the implementation lives in ``itpeasy.runtime.tree``; patch the
        # module that executes ``inspect_project_tree`` (the bridge path is a shim).
        from itpeasy.runtime import tree as tree_mod

        # 1) Direct OCR digit-confusion normalization (`00O10:` -> `00010`)
        lines_confused = [
            {"text": "画面(2/512)", "words": [{"text": "画面", "rect": [40, 20, 40, 16]}, {"text": "(2/512)", "rect": [82, 20, 60, 16]}]},
            {"text": "添加画面", "words": [{"text": "添加画面", "rect": [60, 50, 70, 16]}]},
            {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [60, 80, 50, 16]}, {"text": ":画面_1", "rect": [112, 80, 60, 16]}]},
            {"text": "00O10:生产操作", "words": [{"text": "00O10", "rect": [60, 105, 50, 16]}, {"text": ":生产操作", "rect": [112, 105, 70, 16]}]},
        ]
        parsed_norm = parse_project_tree_ocr_lines(lines_confused)
        self.assertEqual([s["screen_id"] for s in parsed_norm["screen_items"]], ["00001", "00010"])

        # 2) inspect_project_tree triggers 2x bicubic retry when 1x detects fewer items than screen_count
        w, h = 1000, 600
        dummy_bgra = bytes([240, 240, 240, 255] * (w * h))

        def _fake_ocr(pil_img, *, lang="zh-Hans-CN"):
            if pil_img.size[0] <= 300:
                return [
                    {"text": "画面(2/512)", "words": [{"text": "画面", "rect": [40, 20, 40, 16]}, {"text": "(2/512)", "rect": [82, 20, 60, 16]}]},
                    {"text": "添加画面", "words": [{"text": "添加画面", "rect": [60, 50, 70, 16]}]},
                    {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [60, 80, 50, 16]}, {"text": ":画面_1", "rect": [112, 80, 60, 16]}]},
                    {"text": "0 佣 10 : 生产操作", "words": [{"text": "0", "rect": [60, 105, 8, 16]}, {"text": "佣", "rect": [70, 105, 16, 16]}, {"text": "10", "rect": [88, 105, 18, 16]}, {"text": ":生产操作", "rect": [112, 105, 70, 16]}]},
                ]
            # 2x scaled coordinates -> inspect_project_tree must scale back by 0.5
            return [
                {"text": "画面(2/512)", "words": [{"text": "画面", "rect": [80, 40, 80, 32]}, {"text": "(2/512)", "rect": [164, 40, 120, 32]}]},
                {"text": "添加画面", "words": [{"text": "添加画面", "rect": [120, 100, 140, 32]}]},
                {"text": "00001:画面_1", "words": [{"text": "00001", "rect": [120, 160, 100, 32]}, {"text": ":画面_1", "rect": [224, 160, 120, 32]}]},
                {"text": "00010:生产操作", "words": [{"text": "00010", "rect": [120, 210, 100, 32]}, {"text": ":生产操作", "rect": [224, 210, 140, 32]}]},
            ]

        with (
            patch.object(tree_mod.sys, "platform", "win32"),
            patch.object(tree_mod, "capture_window_bgra", return_value=(dummy_bgra, (0, 0, w, h))),
            patch.object(tree_mod, "_ocr_pil_image", side_effect=_fake_ocr),
        ):
            res = tree_mod.inspect_project_tree(0x1234)
        self.assertEqual(res.get("ocr_scale_used"), 2.0)
        self.assertEqual([s["screen_id"] for s in res["screen_items"]], ["00001", "00010"])
        self.assertEqual(res["screen_items"][1]["rect"], [60, 135, 182, 151])  # crop_top=30 + 210/2=135

    def test_apply_project_skips_stage2_paste_when_screen_open_fails(self) -> None:
        from itpeasy.dsl.models import ProjectSpec

        written: list[dict[str, bytes]] = []
        sent_keys: list[int] = []
        open_calls: list[int | str] = []
        next_sid = {"val": 10}

        fake_win = WindowInfo(
            hwnd=0x7777,
            pid=38064,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1920, 1080),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        def _fake_tree_paster(hwnd: int, *, screen_kind: str = "normal") -> dict:
            sid = next_sid["val"]
            next_sid["val"] += 1
            return {"ok": True, "pasted": True, "new_screen_id": sid, "new_screen_name": f"Scr_{sid}"}

        def _fake_opener(hwnd: int, target: int | str) -> dict:
            open_calls.append(target)
            if target in (10, "页A"):
                return {"ok": False, "opened": False, "reason": "not found in tree"}
            return {"ok": True, "opened": True}

        ctrl = BridgeController(
            clipboard_writer=lambda items: written.append(dict(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True},
            tree_paster=_fake_tree_paster,
            tree_inspector=lambda hwnd: {"screen_items": [], "popup_items": [], "template_items": []},
            screen_opener=_fake_opener,
            key_sender=lambda vk: sent_keys.append(vk),
        )

        proj = ProjectSpec.from_dict(
            {
                "project_name": "itpeasy_test1",
                "screens": [
                    {
                        "screen_key": "a",
                        "screen_name": "页A",
                        "widgets": [
                            {"type": "card", "name": "BgA", "x": 0, "y": 0, "width": 200, "height": 100},
                            {"type": "text", "name": "LblA", "x": 10, "y": 10, "width": 100, "height": 30, "text": "A"},
                        ],
                    },
                    {
                        "screen_key": "b",
                        "screen_name": "页B",
                        "widgets": [
                            {"type": "card", "name": "BgB", "x": 0, "y": 0, "width": 200, "height": 100},
                            {"type": "text", "name": "LblB", "x": 10, "y": 10, "width": 100, "height": 30, "text": "B"},
                        ],
                    },
                ],
            }
        )

        res = ctrl.apply_project(
            proj, mode="auto_paste", target_version="V1R7C03SPC2", paste_delay_seconds=0.0
        )
        self.assertFalse(res.ok)
        self.assertFalse(res.pasted)
        self.assertEqual(open_calls, [10, 10, "页A", 11])
        # Only screen 11 ("页B") should receive Stage-2 Ctrl+V
        self.assertEqual(sent_keys, [VK_V])
        self.assertFalse(res.screens[0]["pasted"])
        self.assertIn("error", res.screens[0])
        self.assertTrue(res.screens[1]["pasted"])

    def test_compare_bgra_frames(self) -> None:
        frame_a = bytes([10, 20, 30, 255] * 64)
        diff_same = compare_bgra_frames(frame_a, bytes(frame_a), 8, 8)
        self.assertFalse(diff_same["changed"])
        self.assertFalse(diff_same["size_changed"])
        self.assertEqual(diff_same["changed_samples"], 0)

        frame_b = bytearray(frame_a)
        frame_b[0] = 200
        diff_changed = compare_bgra_frames(frame_a, bytes(frame_b), 8, 8)
        self.assertTrue(diff_changed["changed"])
        self.assertGreater(diff_changed["changed_samples"], 0)

        diff_mismatch = compare_bgra_frames(frame_a, frame_a[:16], 8, 8)
        self.assertTrue(diff_mismatch["changed"])
        self.assertTrue(diff_mismatch["size_changed"])

    def test_controller_foreground_guard_focus_capture_and_visual_diff(self) -> None:
        sent_keys: list[int] = []
        focused: list[int] = []
        written: list[list[tuple[str, bytes]]] = []

        fake_win = WindowInfo(
            hwnd=0x8888,
            pid=1234,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 8, 8),
            is_minimized=True,
            can_control=True,
            has_modal_dialog=False,
        )

        # 1) Batch mode downgrades safely if foreground never reaches win.hwnd
        ctrl_mismatch = BridgeController(
            clipboard_writer=lambda items: written.append(list(items)),
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: focused.append(hwnd) or True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [100, 100]},
            key_sender=lambda vk: sent_keys.append(vk),
            foreground_checker=lambda: 0x9999,
        )
        res_mismatch = ctrl_mismatch.apply_screen(
            ScreenSpec.from_dict(_sample_spec_dict()),
            mode="auto_paste",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        self.assertTrue(res_mismatch.ok)
        self.assertFalse(res_mismatch.pasted)
        self.assertEqual(res_mismatch.mode_executed, "clipboard_only")
        self.assertEqual(sent_keys, [])
        self.assertIn("not foreground", res_mismatch.downgrade_reason or "")

        # 2) Undo refuses to send Ctrl+Z on foreground mismatch
        undo_mismatch = ctrl_mismatch.undo(settle_seconds=0.0)
        self.assertFalse(undo_mismatch.ok)
        self.assertFalse(undo_mismatch.undone)
        self.assertEqual(sent_keys, [])

        # 3) focus_itp + capture_screenshot restores minimized window
        shots: list[Path] = []
        frames = iter([
            (bytes([50, 50, 50, 255] * 64), (0, 0, 8, 8)),
            (bytes([50, 50, 50, 255] * 64), (0, 0, 8, 8)),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            ctrl_ok = BridgeController(
                capture_dir=Path(tmp),
                clipboard_writer=lambda items: written.append(list(items)),
                window_finder=lambda: [fake_win],
                window_focuser=lambda hwnd: focused.append(hwnd) or True,
                canvas_clicker=lambda hwnd: {"clicked": True, "point": [100, 100]},
                key_sender=lambda vk: sent_keys.append(vk),
                screenshot_capturer=lambda hwnd, p: shots.append(p) or p.write_bytes(b"PNG"),
                frame_capturer=lambda hwnd: next(frames),
                foreground_checker=lambda: 0x8888,
            )
            focus_res = ctrl_ok.focus_itp(click_canvas=True)
            self.assertTrue(focus_res["ok"])
            self.assertTrue(focus_res["focused"])

            focused.clear()
            shot_path, err = ctrl_ok.capture_screenshot(label="min_restore", ensure_visible=True)
            self.assertIsNone(err)
            self.assertIsNotNone(shot_path)
            self.assertEqual(focused, [0x8888])

            # 4) Visual diff reports unchanged + warning when before/after pixels are identical
            res_unchanged = ctrl_ok.apply_screen(
                ScreenSpec.from_dict(_sample_spec_dict()),
                mode="auto_paste",
                capture_screenshot=True,
                target_version="V1R7C03SPC2",
                paste_delay_seconds=0.0,
            )
            self.assertTrue(res_unchanged.pasted)
            self.assertEqual(sent_keys, [VK_V])
            self.assertIn("visual_diff", res_unchanged.debug)
            self.assertFalse(res_unchanged.debug["visual_diff"]["changed"])
            self.assertTrue(any("No visual change" in w for w in res_unchanged.warnings))

            # 5) Visual diff reports changed=True when pixels change
            frames = iter([
                (bytes([10, 10, 10, 255] * 64), (0, 0, 8, 8)),
                (bytes([220, 220, 220, 255] * 64), (0, 0, 8, 8)),
            ])
            res_changed = ctrl_ok.apply_screen(
                ScreenSpec.from_dict(_sample_spec_dict()),
                mode="auto_paste",
                capture_screenshot=True,
                target_version="V1R7C03SPC2",
                paste_delay_seconds=0.0,
            )
            self.assertTrue(res_changed.debug["visual_diff"]["changed"])
            self.assertFalse(any("No visual change" in w for w in res_changed.warnings))

    def test_http_endpoints_focus_restart_health_and_resolve_bridge_url(self) -> None:
        undo_projects: list[str | None] = []
        shot_projects: list[str | None] = []
        sent_keys: list[int] = []
        fake_win = WindowInfo(
            hwnd=0xABCD,
            pid=4321,
            title="demo_proj.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 800, 600),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )

        with tempfile.TemporaryDirectory() as tmp:
            def _fake_shot(hwnd: int, out_path: Path | None = None) -> bytes:
                shot_projects.append("captured")
                png = encode_bgra_to_png(bytes([0, 255, 0, 255] * 4), 2, 2)
                if out_path is not None:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(png)
                return png

            ctrl = BridgeController(
                capture_dir=Path(tmp),
                clipboard_writer=lambda items: None,
                window_finder=lambda: [fake_win],
                window_focuser=lambda hwnd: True,
                canvas_clicker=lambda hwnd: {"clicked": True, "point": [200, 200]},
                key_sender=lambda vk: sent_keys.append(vk),
                screenshot_capturer=_fake_shot,
                foreground_checker=lambda: 0xABCD,
            )
            orig_undo = ctrl.undo

            def _tracked_undo(*, capture_screenshot: bool = False, settle_seconds: float = 0.2, project_name: str | None = None):
                undo_projects.append(project_name)
                return orig_undo(capture_screenshot=capture_screenshot, settle_seconds=0.0, project_name=project_name)

            ctrl.undo = _tracked_undo  # type: ignore[method-assign]

            server = create_bridge_server(
                host="127.0.0.1",
                port=0,
                token="tok999",
                controller=ctrl,
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                headers = {"Authorization": "Bearer tok999", "Content-Type": "application/json"}

                # GET / returns headless JSON service status (no HTML Dashboard UI)
                req = urlrequest.Request(f"{base}/", headers=headers)
                with urlrequest.urlopen(req, timeout=5) as resp:
                    root_body = resp.read().decode("utf-8")
                    self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                    root_info = json.loads(root_body)
                self.assertTrue(root_info["ok"])
                self.assertEqual(root_info["service"], "itpeasy-bridge")
                self.assertIn("/mcp", root_info["endpoints"])

                # /api/health reports pid, is_admin, uiaccess, desktop
                req = urlrequest.Request(f"{base}/api/health", headers=headers)
                with urlrequest.urlopen(req, timeout=5) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertIsInstance(health["pid"], int)
                self.assertIsInstance(health["is_admin"], bool)
                self.assertIn("uiaccess", health)
                self.assertIn("desktop", health)

                # resolve_bridge_url discovery & opt-out
                url_found, h_found = resolve_bridge_url(None, token="tok999", auto_discover=True, default_url=base)
                self.assertEqual(url_found, base)
                self.assertIsNotNone(h_found)
                self.assertEqual(resolve_bridge_url(None, token="tok999", auto_discover=False, default_url=base), (None, None))
                self.assertEqual(resolve_bridge_url("local", token="tok999", auto_discover=True, default_url=base), (None, None))

                # ensure_bridge_running skips launcher when already running or auto_start_uiaccess=False
                launches: list[tuple[str, int]] = []

                def _fake_launcher(*, host: str, port: int, token: str | None = None) -> dict:
                    launches.append((host, port))
                    return {"ok": True, "url": f"http://{host}:{port}", "health": {"ok": True, "uiaccess": True}}

                u1, h1, e1 = ensure_bridge_running(
                    token="tok999",
                    default_url=base,
                    uiaccess_launcher=_fake_launcher,
                    uiaccess_installed_checker=lambda: True,
                )
                self.assertEqual((u1, e1, launches), (base, None, []))
                self.assertIsNotNone(h1)

                dead_base = "http://127.0.0.1:1"
                u2, h2, e2 = ensure_bridge_running(
                    auto_start_uiaccess=False,
                    default_url=dead_base,
                    uiaccess_launcher=_fake_launcher,
                    uiaccess_installed_checker=lambda: True,
                )
                self.assertEqual((u2, h2, e2, launches), (None, None, None, []))

                u3, h3, e3 = ensure_bridge_running(
                    auto_start_uiaccess=True,
                    default_url=dead_base,
                    uiaccess_launcher=_fake_launcher,
                    uiaccess_installed_checker=lambda: True,
                )
                self.assertEqual((u3, e3), (dead_base, None))
                self.assertEqual(launches, [("127.0.0.1", 1)])
                self.assertTrue((h3 or {}).get("uiaccess"))

                # /api/focus
                req = urlrequest.Request(
                    f"{base}/api/focus",
                    data=json.dumps({"project_name": "demo_proj", "click_canvas": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urlrequest.urlopen(req, timeout=5) as resp:
                    focus_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(focus_res["ok"])
                self.assertEqual(focus_res["hwnd"], 0xABCD)

                # /api/screenshot & /api/undo forward project_name
                req = urlrequest.Request(
                    f"{base}/api/screenshot",
                    data=json.dumps({"label": "proj_shot", "project_name": "demo_proj"}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urlrequest.urlopen(req, timeout=5) as resp:
                    shot_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(shot_res["ok"])
                self.assertEqual(len(shot_projects), 1)

                req = urlrequest.Request(
                    f"{base}/api/undo",
                    data=json.dumps({"project_name": "demo_proj"}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urlrequest.urlopen(req, timeout=5) as resp:
                    undo_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(undo_res["ok"])
                self.assertEqual(undo_projects, ["demo_proj"])

                # MCP itp_focus_window
                mcp = MCPDispatcher(controller=ctrl)
                mcp_res = mcp.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": "itp_focus_window", "arguments": {"project_name": "demo_proj", "click_canvas": True}},
                    }
                )
                assert mcp_res is not None
                self.assertFalse(mcp_res["result"]["isError"])
                self.assertTrue(json.loads(mcp_res["result"]["content"][0]["text"])["ok"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_hud_chinese_labels_and_controller_status_events(self) -> None:
        self.assertEqual(widget_type_label_zh("button"), "按钮")
        self.assertEqual(widget_type_label_zh("text"), "文本")
        self.assertEqual(widget_type_label_zh("gauge"), "仪表盘")

        spec = ScreenSpec.from_dict(_sample_spec_dict())
        summary = summarize_widgets_zh(spec.widgets)
        self.assertEqual(summary, "卡片×1、文本×1、按钮×1")
        step_msg = format_widget_step_zh(spec.widgets[2], 3, 3)
        self.assertEqual(step_msg, "正在粘贴 [3/3] 按钮「启动」")

        events: list[dict] = []
        fake_win = WindowInfo(
            hwnd=0xABCD,
            pid=4321,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 800, 600),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        ctrl = BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [100, 100]},
            key_sender=lambda vk: None,
            foreground_checker=lambda: 0xABCD,
            status_callback=events.append,
        )
        ctrl.focus_itp(click_canvas=True)
        self.assertTrue(any("聚焦" in e["headline"] for e in events))

        events.clear()
        ctrl.apply_screen(
            spec,
            mode="auto_paste",
            paste_strategy="batch",
            target_version="V1R7C03SPC2",
            paste_delay_seconds=0.0,
        )
        headlines = [e["headline"] for e in events]
        details = [e["detail"] for e in events]
        self.assertTrue(any("正在批量粘贴 3 个控件" in h for h in headlines))
        self.assertTrue(any("已完成粘贴" in h for h in headlines))
        self.assertTrue(any("卡片×1、文本×1、按钮×1" in d for d in details))

        events.clear()
        ctrl.apply_screen(
            spec,
            mode="auto_paste",
            paste_strategy="widget_by_widget",
            step_delay_seconds=0.0,
            paste_delay_seconds=0.0,
            target_version="V1R7C03SPC2",
        )
        headlines = [e["headline"] for e in events]
        self.assertIn("正在粘贴 [1/3] 卡片「Card1」", headlines)
        self.assertIn("正在粘贴 [2/3] 文本「测试标签」", headlines)
        self.assertIn("正在粘贴 [3/3] 按钮「启动」", headlines)

        events.clear()
        ctrl.undo(settle_seconds=0.0)
        self.assertTrue(any("撤销" in e["headline"] for e in events))
        self.assertTrue(any(item["kind"] == "undo" for item in ctrl.list_activity()))

        hud = BridgeHudWindow()
        self.assertEqual(hud.anchor, "top_right")
        for ev in events:
            hud.update_from_event(ev)
        hud.update_from_event(
            {
                "status": "success",
                "headline": "已完成粘贴 · 3 个控件",
                "detail": "卡片×1、文本×1、按钮×1",
                "progress": 1.0,
                "kind": "paste",
                "widget_count": 3,
                "project_name": "itpeasy_test1",
            }
        )
        with hud._lock:
            self.assertEqual(hud._state.paste_count, 1)
            self.assertEqual(hud._state.widget_total, 3)
            self.assertEqual(hud._state.undo_count, 1)
            self.assertEqual(hud._state.project_name, "itpeasy_test1")
        records = hud.list_records()
        self.assertEqual(len(records), 2)
        self.assertIn("已完成粘贴", records[0]["summary"])
        self.assertIn("撤销", records[1]["summary"])

        srv = create_bridge_server(host="127.0.0.1", port=0, token="acttok", controller=ctrl)
        act_port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urlrequest.Request(
                f"http://127.0.0.1:{act_port}/api/history",
                headers={"Authorization": "Bearer acttok"},
            )
            with urlrequest.urlopen(req, timeout=5) as resp:
                hist_data = json.loads(resp.read().decode("utf-8"))
            self.assertIn("history", hist_data)
            self.assertIn("activity", hist_data)
            self.assertGreaterEqual(len(hist_data["activity"]), 3)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_mcp_dispatcher_auto_start_bridge_lazy_proxy_and_retry(self) -> None:
        fake_win = WindowInfo(
            hwnd=0xBEEF,
            pid=5555,
            title="demo_mcp.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1024, 768),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        remote_focused: list[int] = []
        local_focused: list[int] = []

        remote_ctrl = BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: remote_focused.append(hwnd) or True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [100, 100]},
            foreground_checker=lambda: 0xBEEF,
        )
        local_ctrl = BridgeController(
            clipboard_writer=lambda items: None,
            window_finder=lambda: [fake_win],
            window_focuser=lambda hwnd: local_focused.append(hwnd) or True,
            canvas_clicker=lambda hwnd: {"clicked": True, "point": [100, 100]},
            foreground_checker=lambda: 0xBEEF,
        )

        server = create_bridge_server(host="127.0.0.1", port=0, token="mcptok", controller=remote_ctrl)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            live_base = f"http://127.0.0.1:{port}"
            ensurer_calls: list[dict] = []
            plan = [
                (live_base, {"ok": True}, None),
                ("http://127.0.0.1:1", {"ok": True}, None),
                (live_base, {"ok": True}, None),
                (None, None, "UIAccess Bridge not installed"),
            ]

            def _fake_ensurer(**kwargs):
                ensurer_calls.append(dict(kwargs))
                return plan.pop(0)

            dispatcher = MCPDispatcher(
                controller=local_ctrl,
                bridge_token="mcptok",
                auto_start_bridge=True,
                auto_bridge_url=live_base,
                bridge_ensurer=_fake_ensurer,
            )

            # 1) initialize, ping, tools/list, and itp_validate_screen stay local without calling ensurer
            init_resp = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26"},
                }
            )
            assert init_resp is not None
            self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")

            ping_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": 2, "result": {}})

            list_resp = dispatcher.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            assert list_resp is not None
            self.assertGreater(len(list_resp["result"]["tools"]), 0)

            val_resp = dispatcher.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "itp_validate_screen", "arguments": {"screen": _sample_spec_dict()}},
                }
            )
            assert val_resp is not None
            self.assertFalse(val_resp["result"]["isError"])
            self.assertEqual(ensurer_calls, [])

            # 2) itp_focus_window triggers ensurer and proxies to remote bridge controller
            focus_req = {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "itp_focus_window", "arguments": {"click_canvas": True}},
            }
            focus_resp = dispatcher.handle_request(focus_req)
            assert focus_resp is not None
            self.assertFalse(focus_resp["result"]["isError"])
            self.assertEqual(len(ensurer_calls), 1)
            self.assertTrue(ensurer_calls[0]["auto_start_uiaccess"])
            self.assertEqual(remote_focused, [0xBEEF])
            self.assertEqual(local_focused, [])

            # 3) Transient dead URL retries ensurer once and succeeds on live bridge
            retry_resp = dispatcher.handle_request(focus_req)
            assert retry_resp is not None
            self.assertFalse(retry_resp["result"]["isError"])
            self.assertEqual(len(ensurer_calls), 3)
            self.assertEqual(remote_focused, [0xBEEF, 0xBEEF])

            # 4) Unavailable bridge falls back cleanly to local controller
            fallback_resp = dispatcher.handle_request(focus_req)
            assert fallback_resp is not None
            self.assertFalse(fallback_resp["result"]["isError"])
            self.assertEqual(len(ensurer_calls), 4)
            self.assertEqual(local_focused, [0xBEEF])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_apply_screen_deselects_before_capture(self) -> None:
        order: list[str] = []
        fake_win = WindowInfo(
            hwnd=0x7777,
            pid=999,
            title="itpeasy_test1.hmiproj-IT7150E(1024x768)",
            class_name="QWidget",
            rect=(0, 0, 1280, 800),
            is_minimized=False,
            can_control=True,
            has_modal_dialog=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            def _deselect(hwnd: int) -> dict:
                order.append("deselect")
                return {"deselected": True, "via": "empty_margin_click", "point": [900, 500]}

            def _shot(hwnd: int, out_path: Path | None = None) -> bytes:
                order.append("capture")
                png = encode_bgra_to_png(bytes([0, 255, 0, 255] * 4), 2, 2)
                if out_path is not None:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_bytes(png)
                return png

            ctrl = BridgeController(
                capture_dir=Path(tmp),
                clipboard_writer=lambda items: None,
                window_finder=lambda: [fake_win],
                window_focuser=lambda hwnd: True,
                canvas_clicker=lambda hwnd: {"clicked": True, "point": [500, 300]},
                canvas_deselector=_deselect,
                key_sender=lambda vk: order.append("paste"),
                screenshot_capturer=_shot,
                foreground_checker=lambda: 0x7777,
            )

            spec = ScreenSpec.from_dict(_sample_spec_dict())
            res = ctrl.apply_screen(
                spec,
                mode="auto_paste",
                capture_screenshot=True,
                target_version="V1R7C03SPC2",
                paste_delay_seconds=0.0,
            )
            self.assertTrue(res.pasted)
            self.assertEqual(order, ["paste", "deselect", "capture"])
            self.assertEqual(res.debug["deselect"]["via"], "empty_margin_click")

            order.clear()
            ctrl.apply_screen(
                spec,
                mode="auto_paste",
                capture_screenshot=True,
                deselect_before_capture=False,
                target_version="V1R7C03SPC2",
                paste_delay_seconds=0.0,
            )
            self.assertEqual(order, ["paste", "capture"])


if __name__ == "__main__":
    unittest.main()
