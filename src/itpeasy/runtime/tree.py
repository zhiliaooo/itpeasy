"""Windows UI Automation (UIA) Project Tree inspector & whole-screen auto-paster for InoTouchPad.

P31-G split the former flat module into :mod:`itpeasy.runtime.tree_parts`.
This facade keeps ``inspect_project_tree`` here -- together with the OCR
runner hooks it resolves at module-global scope -- and re-exports every
historical name.  Patches must target this module, not the implementation
submodules.
"""

from __future__ import annotations

import asyncio
import ctypes
from collections import deque
from ctypes import wintypes
import re
import sys
import time
from pathlib import Path
from typing import Any

from .capture import capture_screen_region_bgra, capture_window_bgra
from .tree_parts.inspect import (
    _find_context_menu_paste,
    _find_context_menu_paste_ocr,
    _find_highlight_row,
    _find_screen_tree_items,
    _match_screen_in_pool,
    _ocr_highlight_row_text,
    _parse_screen_entry,
    _row_order_from_inspect,
    _summarize_tree,
    _text_matches,
    normalize_tree_screens,
)
from .tree_parts.input import (
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    VK_DOWN,
    VK_ESCAPE,
    VK_RETURN,
    VK_RIGHT,
    VK_UP,
    _is_valid_rect,
    _rect_to_list,
    _send_double_click,
    _send_left_click,
    _send_right_click,
    _send_wheel,
    _tap_key,
)
from .tree_parts.ocr import (
    SCREEN_ITEM_RE,
    TREE_ITEM_CONTROL_TYPES,
    _OCR_DIGIT_TRANS,
    _OCR_TRANS,
    _TREE_STOP_KEYWORDS,
    _normalize_id_prefix,
    _normalize_ocr_text,
    _words_union_rect,
    find_paste_in_menu_ocr_lines,
    parse_project_tree_ocr_lines,
)
from .tree_parts.operations import (
    activate_focused_tree_row,
    activate_tree_row_by_name,
    list_project_screens,
    open_project_screen,
    paste_whole_screen_via_tree,
    probe_tree_context_menu,
    reset_project_tree_view,
)
from .window import (
    GA_ROOT,
    HWND_NOTOPMOST,
    HWND_TOPMOST,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    SWP_SHOWWINDOW,
    _get_user32,
)


def _ocr_pil_image(pil_img: Any, *, lang: str = "zh-Hans-CN") -> list[dict[str, Any]]:
    """Run Windows WinRT OCR on a PIL image inside any worker thread safely."""
    import winocr

    async def _run():
        return await winocr.recognize_pil(pil_img, lang)

    res = asyncio.run(_run())
    out: list[dict[str, Any]] = []
    for line in res.lines:
        words_out: list[dict[str, Any]] = []
        for w in line.words:
            br = w.bounding_rect
            words_out.append(
                {
                    "text": str(w.text),
                    "rect": [float(br.x), float(br.y), float(br.width), float(br.height)],
                }
            )
        out.append({"text": str(line.text), "words": words_out})
    return out


def _ocr_pil_image_scaled(
    pil_img: Any,
    *,
    scale: float = 2.0,
    lang: str = "zh-Hans-CN",
) -> list[dict[str, Any]]:
    """Upscale `pil_img` with bicubic resampling, run WinRT OCR, and scale rects back to 1x."""
    if abs(scale - 1.0) < 1e-6:
        return _ocr_pil_image(pil_img, lang=lang)
    from PIL import Image

    w, h = pil_img.size
    upscaled = pil_img.resize(
        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
        Image.Resampling.BICUBIC,
    )
    raw_lines = _ocr_pil_image(upscaled, lang=lang)
    inv = 1.0 / float(scale)
    scaled_lines: list[dict[str, Any]] = []
    for line in raw_lines:
        scaled_words = [
            {"text": w_item["text"], "rect": [float(coord) * inv for coord in w_item["rect"]]}
            for w_item in (line.get("words") or [])
        ]
        scaled_lines.append({"text": line.get("text", ""), "words": scaled_words})
    return scaled_lines


def inspect_project_tree(hwnd: int) -> dict[str, Any]:
    """Inspect an InoTouchPad window's Project Tree via WinRT OCR (with 2x bicubic recovery & UIA fallback)."""
    if sys.platform != "win32":
        raise RuntimeError("Project Tree inspection is only available on Windows.")

    try:
        from PIL import Image

        bgra, (wl, wt, wr, wb) = capture_window_bgra(hwnd)
        width, height = wr - wl, wb - wt
        full_img = Image.frombytes("RGB", (width, height), bgra, "raw", "BGRX")
        crop_top = int(height * 0.05)
        crop_right = min(int(width * 0.25), 520)
        crop_bottom = int(height * 0.65)
        crop = full_img.crop((0, crop_top, crop_right, crop_bottom))
        lines_1x = _ocr_pil_image(crop)
        parsed_1x = parse_project_tree_ocr_lines(lines_1x, origin_x=wl, origin_y=wt + crop_top)

        sc_1x = parsed_1x.get("screen_count")
        tc_1x = parsed_1x.get("template_count")
        need_2x = (
            (sc_1x is None)
            or (len(parsed_1x.get("screen_items") or []) < int(sc_1x))
            or (tc_1x is not None and len(parsed_1x.get("template_items") or []) < int(tc_1x))
            or (not parsed_1x.get("screen_items"))
        )
        parsed = parsed_1x
        if need_2x:
            lines_2x = _ocr_pil_image_scaled(crop, scale=2.0)
            parsed_2x = parse_project_tree_ocr_lines(lines_2x, origin_x=wl, origin_y=wt + crop_top)

            def _total_items(p: dict[str, Any]) -> int:
                return sum(
                    len(p.get(key) or [])
                    for key in (
                        "screen_items",
                        "screen_in_screen_items",
                        "popup_items",
                        "template_items",
                        "keyboard_items",
                    )
                )

            primary, secondary = (
                (parsed_2x, parsed_1x)
                if _total_items(parsed_2x) >= _total_items(parsed_1x)
                else (parsed_1x, parsed_2x)
            )
            contributed_2x = primary is parsed_2x
            for sec_key in (
                "screen_items",
                "screen_in_screen_items",
                "popup_items",
                "template_items",
                "keyboard_items",
            ):
                prim_list = list(primary.get(sec_key) or [])
                seen_sids = {item.get("screen_id") or item.get("name") for item in prim_list}
                for item in secondary.get(sec_key) or []:
                    key = item.get("screen_id") or item.get("name")
                    if key not in seen_sids:
                        prim_list.append(item)
                        seen_sids.add(key)
                        if secondary is parsed_2x:
                            contributed_2x = True
                prim_list.sort(key=lambda it: it["rect"][1])
                primary[sec_key] = prim_list

            for meta_key in (
                "add_screen_item",
                "screens_folder_item",
                "screen_count",
                "max_screens",
                "add_screen_in_screen_item",
                "screen_in_screen_folder_item",
                "add_popup_item",
                "popup_folder_item",
                "add_template_item",
                "template_folder_item",
                "template_count",
                "max_templates",
                "add_keyboard_item",
                "keyboard_folder_item",
            ):
                if primary.get(meta_key) is None and secondary.get(meta_key) is not None:
                    primary[meta_key] = secondary[meta_key]

            if contributed_2x:
                primary["ocr_scale_used"] = 2.0
            parsed = primary

        parsed["window_rect"] = [wl, wt, wr, wb]
        return parsed
    except Exception as exc:
        try:
            import uiautomation as auto
        except ImportError:
            return {
                "screen_items": [],
                "popup_items": [],
                "template_items": [],
                "screen_in_screen_items": [],
                "keyboard_items": [],
                "add_screen_item": None,
                "source": "unavailable",
                "ocr_error": str(exc),
                "uia_error": "optional package 'uiautomation' is not installed",
            }

        with auto.UIAutomationInitializerInThread():
            uia_info = _find_screen_tree_items(hwnd)
        uia_info["source"] = "uia_fallback"
        uia_info["ocr_error"] = str(exc)
        return uia_info
