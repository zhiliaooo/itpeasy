"""Project-Tree navigation, OCR inspection, and whole-screen paste (compatibility shim).

Implementation moved to :mod:`itpeasy.runtime.tree` in P31-B;
this module is a compatibility shim so historical imports keep working.

Patches should target ``itpeasy.runtime.tree``; patching this shim only rebinds names here.
"""

from __future__ import annotations

from itpeasy.runtime.tree import (  # noqa: F401
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    VK_RETURN,
    VK_ESCAPE,
    VK_RIGHT,
    VK_UP,
    VK_DOWN,
    SCREEN_ITEM_RE,
    TREE_ITEM_CONTROL_TYPES,
    _OCR_TRANS,
    _OCR_DIGIT_TRANS,
    _TREE_STOP_KEYWORDS,
    _normalize_ocr_text,
    _normalize_id_prefix,
    _words_union_rect,
    parse_project_tree_ocr_lines,
    find_paste_in_menu_ocr_lines,
    _ocr_pil_image,
    _send_left_click,
    _send_right_click,
    _send_double_click,
    _tap_key,
    _rect_to_list,
    _is_valid_rect,
    _find_screen_tree_items,
    _ocr_pil_image_scaled,
    inspect_project_tree,
    _find_context_menu_paste,
    _find_context_menu_paste_ocr,
    _parse_screen_entry,
    normalize_tree_screens,
    list_project_screens,
    _match_screen_in_pool,
    open_project_screen,
    MOUSEEVENTF_WHEEL,
    _send_wheel,
    _summarize_tree,
    reset_project_tree_view,
    _find_highlight_row,
    activate_focused_tree_row,
    _ocr_highlight_row_text,
    _row_order_from_inspect,
    _text_matches,
    activate_tree_row_by_name,
    probe_tree_context_menu,
    paste_whole_screen_via_tree,
)
