"""Project Tree UIA/OCR inspection helpers (P31-G split).

Verbatim extraction from :mod:`itpeasy.runtime.tree`; the facade module
re-exports every name here so historical imports and monkeypatching keep
working.

The OCR runner hooks (``_ocr_pil_image`` / ``_ocr_pil_image_scaled``) stay
defined in the facade.  They are imported lazily inside the functions below so
that patching the facade binding is still honoured, exactly like the
pre-split flat module.
"""

from __future__ import annotations

import ctypes
from collections import deque
from ctypes import wintypes
import re
from typing import Any

from ..capture import capture_screen_region_bgra
from ..window import _get_user32
from .input import _is_valid_rect, _rect_to_list
from .ocr import (
    SCREEN_ITEM_RE,
    TREE_ITEM_CONTROL_TYPES,
    _normalize_ocr_text,
    find_paste_in_menu_ocr_lines,
)


def _find_screen_tree_items(hwnd: int, *, max_depth: int = 12, max_nodes: int = 800) -> dict[str, Any]:
    """Scan an InoTouchPad window via UIA for Project Tree screen nodes (`00001:...`, `添加画面`)."""
    try:
        import uiautomation as auto
    except ImportError:
        return {
            "screen_items": [],
            "add_screen_item": None,
            "sample_tree_items": [],
            "visited_nodes": 0,
            "controls": [],
            "uia_error": "optional package 'uiautomation' is not installed",
        }

    _get_user32()  # Ensure DPI awareness is initialized on this process
    root = auto.ControlFromHandle(int(hwnd))
    if root is None:
        return {
            "screen_items": [],
            "add_screen_item": None,
            "sample_tree_items": [],
            "visited_nodes": 0,
            "controls": [],
        }

    screen_items: list[dict[str, Any]] = []
    add_screen_item: dict[str, Any] | None = None
    sample_tree_items: list[dict[str, Any]] = []
    controls: list[dict[str, Any]] = []
    container_types = (
        "TreeControl",
        "ListControl",
        "TableControl",
        "TabControl",
        "TabItemControl",
        "MenuBarControl",
        "MenuControl",
    )

    queue = deque([(root, 0)])
    visited = 0
    while queue and visited < max_nodes:
        ctrl, depth = queue.popleft()
        visited += 1
        ctype = getattr(ctrl, "ControlTypeName", "")
        name = (getattr(ctrl, "Name", "") or "").strip()

        is_tree_item = ctype in TREE_ITEM_CONTROL_TYPES
        want_control = len(controls) < 120 and (bool(name) or ctype in container_types)
        if is_tree_item or want_control:
            try:
                rect = ctrl.BoundingRectangle
            except Exception:
                rect = None
            valid_rect = _is_valid_rect(rect)
            rlist = _rect_to_list(rect) if rect is not None else [0, 0, 0, 0]
            if want_control and valid_rect:
                controls.append(
                    {
                        "depth": depth,
                        "control_type": ctype,
                        "class_name": getattr(ctrl, "ClassName", "") or "",
                        "name": name,
                        "rect": rlist,
                    }
                )
            if is_tree_item:
                if len(sample_tree_items) < 25 and name:
                    sample_tree_items.append(
                        {"name": name, "rect": rlist, "control_type": ctype, "visible": valid_rect}
                    )
                if valid_rect:
                    if name == "添加画面" and add_screen_item is None:
                        add_screen_item = {"name": name, "rect": rlist, "control_type": ctype}
                    elif SCREEN_ITEM_RE.match(name):
                        screen_items.append({"name": name, "rect": rlist, "control_type": ctype})

        if depth < max_depth:
            try:
                children = ctrl.GetChildren()
            except Exception:
                children = []
            for child in children:
                queue.append((child, depth + 1))

    return {
        "screen_items": screen_items,
        "add_screen_item": add_screen_item,
        "sample_tree_items": sample_tree_items,
        "visited_nodes": visited,
        "controls": controls,
    }


def _find_context_menu_paste(hwnd: int) -> tuple[Any | None, bool]:
    """Locate a popup context menu's `粘贴` MenuItemControl and check if any MenuControl is open."""
    try:
        import uiautomation as auto
    except ImportError:
        return None, False

    desktop = auto.GetRootControl()
    itp_root = auto.ControlFromHandle(int(hwnd))
    search_roots = [r for r in (desktop, itp_root) if r is not None]

    has_menu = False
    for sroot in search_roots:
        queue = deque([(sroot, 0)])
        visited = 0
        while queue and visited < 300:
            ctrl, depth = queue.popleft()
            visited += 1
            ctype = getattr(ctrl, "ControlTypeName", "")
            name = (getattr(ctrl, "Name", "") or "").strip()
            if ctype == "MenuControl":
                rect = ctrl.BoundingRectangle
                if _is_valid_rect(rect):
                    has_menu = True
            if ctype == "MenuItemControl" and name == "粘贴":
                rect = ctrl.BoundingRectangle
                if _is_valid_rect(rect):
                    return ctrl, True
            if depth < 4:
                try:
                    children = ctrl.GetChildren()
                except Exception:
                    children = []
                for child in children:
                    queue.append((child, depth + 1))
    return None, has_menu


def _find_context_menu_paste_ocr(
    user32,
    cx: int,
    cy: int,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Capture virtual-screen region around right-click `(cx, cy)` and find `粘贴` via OCR."""
    from PIL import Image
    from ..tree import _ocr_pil_image

    v_l = int(user32.GetSystemMetrics(76))
    v_t = int(user32.GetSystemMetrics(77))
    v_w = int(user32.GetSystemMetrics(78))
    v_h = int(user32.GetSystemMetrics(79))
    if v_w <= 0 or v_h <= 0:
        v_l, v_t = 0, 0
        v_w = int(user32.GetSystemMetrics(0) or 1920)
        v_h = int(user32.GetSystemMetrics(1) or 1080)
    v_r, v_b = v_l + v_w, v_t + v_h

    menu_l = max(v_l, cx - 20)
    menu_t = max(v_t, cy - 240)
    menu_r = min(v_r, cx + 340)
    menu_b = min(v_b, cy + 480)
    mw, mh = menu_r - menu_l, menu_b - menu_t
    if mw <= 0 or mh <= 0:
        return None, []

    menu_bgra = capture_screen_region_bgra(menu_l, menu_t, mw, mh)
    menu_img = Image.frombytes("RGB", (mw, mh), menu_bgra, "raw", "BGRX")

    lines_1x = _ocr_pil_image(menu_img)
    menu_ocr_lines = [
        _normalize_ocr_text(l["text"]) for l in lines_1x if _normalize_ocr_text(l["text"])
    ]
    match = find_paste_in_menu_ocr_lines(
        lines_1x, origin_x=menu_l, origin_y=menu_t, click_x=cx, click_y=cy
    )
    if match is not None:
        return match, menu_ocr_lines

    # Retry once at 2x bicubic scale for small popup fonts
    upscaled = menu_img.resize((mw * 2, mh * 2), Image.Resampling.BICUBIC)
    lines_2x = _ocr_pil_image(upscaled)
    scaled_lines: list[dict[str, Any]] = []
    for l in lines_2x:
        scaled_words = [
            {"text": w["text"], "rect": [coord / 2.0 for coord in w["rect"]]}
            for w in l["words"]
        ]
        scaled_lines.append({"text": l["text"], "words": scaled_words})
    for l in scaled_lines:
        comp = _normalize_ocr_text(l["text"])
        if comp and comp not in menu_ocr_lines:
            menu_ocr_lines.append(comp)
    match_2x = find_paste_in_menu_ocr_lines(
        scaled_lines, origin_x=menu_l, origin_y=menu_t, click_x=cx, click_y=cy
    )
    return match_2x, menu_ocr_lines


def _parse_screen_entry(item: dict[str, Any]) -> dict[str, Any]:
    raw_name = str(item.get("name") or "")
    raw_sid = item.get("screen_id")
    if raw_sid is None:
        m = re.match(r"^(\d{1,6})(?::(.*))?$", raw_name)
        if m:
            raw_sid = m.group(1)
    int_id: int | None = None
    sid_str: str | None = None
    if raw_sid is not None and str(raw_sid).strip().isdigit():
        int_id = int(str(raw_sid).strip())
        sid_str = f"{int_id:05d}"
    short_name = raw_name.split(":", 1)[1] if ":" in raw_name else raw_name
    return {
        "screen_id": int_id,
        "screen_id_str": sid_str,
        "name": short_name,
        "display_name": raw_name,
        "rect": list(item.get("rect") or [0, 0, 0, 0]),
        "source": item.get("source", "ocr"),
    }


def normalize_tree_screens(
    tree_info: dict[str, Any],
    *,
    items_key: str = "screen_items",
) -> list[dict[str, Any]]:
    """Normalize raw `inspect_project_tree` section items into structured ID + name entries."""
    return [_parse_screen_entry(item) for item in (tree_info.get(items_key) or [])]


def _match_screen_in_pool(pool: list[dict[str, Any]], target: int | str) -> dict[str, Any] | None:
    target_str = str(target).strip()
    target_int = int(target_str) if target_str.isdigit() else None
    for scr in pool:
        if target_int is not None and scr.get("screen_id") == target_int:
            return scr
        if target_str in (
            scr.get("screen_id_str"),
            scr.get("name"),
            scr.get("display_name"),
        ):
            return scr
    return None


def _summarize_tree(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "screens_folder": (info.get("screens_folder_item") or {}).get("name"),
        "screen_items": [i.get("name") for i in info.get("screen_items", [])],
        "screen_in_screen_folder": (info.get("screen_in_screen_folder_item") or {}).get("name"),
        "screen_in_screen_items": [i.get("name") for i in info.get("screen_in_screen_items", [])],
        "popup_folder": (info.get("popup_folder_item") or {}).get("name"),
        "popup_items": [i.get("name") for i in info.get("popup_items", [])],
        "template_folder": (info.get("template_folder_item") or {}).get("name"),
        "template_items": [i.get("name") for i in info.get("template_items", [])],
        "keyboard_folder": (info.get("keyboard_folder_item") or {}).get("name"),
        "keyboard_items": [i.get("name") for i in info.get("keyboard_items", [])],
    }


def _find_highlight_row(bgra: bytes, width: int, height: int) -> tuple[int, int] | None:
    """Pixel-scan the Project Tree area for the selection highlight bar.

    The selection highlight is a solid color band clearly different from the
    flat background, so comparing each scanned row against the dominant
    background color locates the focused row deterministically -- no OCR text
    guessing, no line-attribution drift.
    """
    from collections import Counter

    x_samples = (110, 200, 300)
    y0, y1 = 120, min(height - 60, 1100)
    rows: dict[int, list[tuple[int, int, int]]] = {}
    histogram: Counter = Counter()
    for y in range(y0, y1):
        row_colors = []
        for x in x_samples:
            off = (y * width + x) * 4
            b, g, r = bgra[off], bgra[off + 1], bgra[off + 2]
            row_colors.append((r, g, b))
        rows[y] = row_colors
        histogram.update(row_colors)
    if not histogram:
        return None
    bg_color, _ = histogram.most_common(1)[0]
    for y in range(y0, y1):
        diff = sum(
            1
            for c in rows[y]
            if sum(abs(a - b) for a, b in zip(c, bg_color)) > 90
        )
        if diff >= 3:
            return y
    return None


def _ocr_highlight_row_text(
    hwnd: int, row_window_y: int
) -> str:
    """OCR just the highlighted tree row's text band (single-line OCR is far
    more reliable than parsing the whole tree)."""
    from PIL import Image
    from ..tree import _ocr_pil_image_scaled

    user32 = _get_user32()
    window_rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window_rect))
    band_l = int(window_rect.left) + 60
    band_t = int(window_rect.top) + row_window_y
    band_w, band_h = 360, 24
    bgra = capture_screen_region_bgra(band_l, band_t, band_w, band_h)
    img = Image.frombytes("RGB", (band_w, band_h), bgra, "raw", "BGRX")
    lines = _ocr_pil_image_scaled(img, scale=2.0)
    texts = [(_normalize_ocr_text(l.get("text") or "") or "") for l in lines]
    return "".join(texts).strip()


def _row_order_from_inspect(info: dict[str, Any]) -> list[tuple[int, str]]:
    """All known tree rows as `(y, name)` sorted top-to-bottom."""
    rows: list[tuple[int, str]] = []
    for key in (
        "screens_folder_item",
        "add_screen_item",
        "screen_in_screen_folder_item",
        "add_screen_in_screen_item",
        "popup_folder_item",
        "add_popup_item",
        "template_folder_item",
        "add_template_item",
        "keyboard_folder_item",
        "add_keyboard_item",
    ):
        item = info.get(key)
        if item and item.get("rect"):
            rows.append((item["rect"][1], item.get("name") or key))
    for items_key in (
        "screen_items",
        "screen_in_screen_items",
        "popup_items",
        "template_items",
        "keyboard_items",
    ):
        for item in info.get(items_key) or []:
            if item.get("rect"):
                rows.append((item["rect"][1], item.get("name") or ""))
    rows.sort(key=lambda pair: pair[0])
    return rows


def _text_matches(target: str, seen: str) -> bool:
    """Fuzzy row-text match: OCR often drops or garbles the leading 「添加」."""
    t = _normalize_ocr_text(target)
    s = _normalize_ocr_text(seen)
    if not t or not s:
        return False
    if t == s or t in s or s in t:
        return True
    tail = t[-4:] if len(t) >= 4 else t
    return bool(tail) and tail in s
