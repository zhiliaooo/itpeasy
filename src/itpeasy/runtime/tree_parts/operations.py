"""Project Tree navigation and whole-screen paste operations (P31-G split).

Verbatim extraction from :mod:`itpeasy.runtime.tree`; the facade module
re-exports every name here so historical imports and monkeypatching keep
working.

``inspect_project_tree`` and ``capture_window_bgra`` are imported lazily from
the facade inside the functions below so that patching the facade binding is
still honoured, exactly like the pre-split flat module.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import time
from ctypes import wintypes
from typing import Any

from ..capture import capture_screen_region_bgra
from ..window import (
    GA_ROOT,
    HWND_NOTOPMOST,
    HWND_TOPMOST,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    SWP_SHOWWINDOW,
    _get_user32,
)
from .input import (
    VK_DOWN,
    VK_ESCAPE,
    VK_RIGHT,
    VK_UP,
    _rect_to_list,
    _send_double_click,
    _send_left_click,
    _send_right_click,
    _send_wheel,
    _tap_key,
)
from .inspect import (
    _find_context_menu_paste,
    _find_context_menu_paste_ocr,
    _find_highlight_row,
    _match_screen_in_pool,
    _ocr_highlight_row_text,
    _parse_screen_entry,
    _row_order_from_inspect,
    _summarize_tree,
    _text_matches,
    normalize_tree_screens,
)


def list_project_screens(hwnd: int) -> dict[str, Any]:
    """List existing screens, screen-in-screens, popups, templates, and keyboards."""
    from ..tree import inspect_project_tree

    raw_tree = inspect_project_tree(hwnd)
    screens = normalize_tree_screens(raw_tree, items_key="screen_items")
    screen_in_screens = normalize_tree_screens(raw_tree, items_key="screen_in_screen_items")
    popups = normalize_tree_screens(raw_tree, items_key="popup_items")
    templates = normalize_tree_screens(raw_tree, items_key="template_items")
    keyboards = normalize_tree_screens(raw_tree, items_key="keyboard_items")
    return {
        "ok": True,
        "screens": screens,
        "screen_in_screens": screen_in_screens,
        "popups": popups,
        "templates": templates,
        "keyboards": keyboards,
        "screen_count": raw_tree.get("screen_count"),
        "max_screens": raw_tree.get("max_screens"),
        "template_count": raw_tree.get("template_count"),
        "max_templates": raw_tree.get("max_templates"),
        "source": raw_tree.get("source"),
        "raw_tree": raw_tree,
    }


def open_project_screen(
    hwnd: int,
    target: int | str,
    *,
    screen_kind: str = "normal",
    settle_seconds: float = 0.65,
) -> dict[str, Any]:
    """Locate a screen/popup/template in the ITP Project Tree by ID or name and double-click to open it."""
    if sys.platform != "win32":
        raise RuntimeError("Opening a Project Tree screen is only available on Windows.")

    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)
    time.sleep(0.1)
    try:
        info = list_project_screens(hwnd)

        def _pool_for_kind(cur: dict[str, Any]) -> list[dict[str, Any]]:
            if screen_kind == "popup":
                return list(cur.get("popups") or [])
            if screen_kind == "template":
                return list(cur.get("templates") or [])
            if screen_kind == "screen_in_screen":
                return list(cur.get("screen_in_screens") or [])
            if screen_kind == "keyboard":
                return list(cur.get("keyboards") or [])
            if screen_kind == "any":
                return sum(
                    (list(cur.get(key) or []) for key in (
                        "screens",
                        "screen_in_screens",
                        "popups",
                        "templates",
                        "keyboards",
                    )),
                    [],
                )
            return list(cur.get("screens") or [])

        pool = _pool_for_kind(info)
        match = _match_screen_in_pool(pool, target)

        if match is None and screen_kind in (
            "screen_in_screen",
            "popup",
            "template",
            "keyboard",
        ):
            raw_tree = info.get("raw_tree") or {}
            folder = raw_tree.get(
                {
                    "screen_in_screen": "screen_in_screen_folder_item",
                    "popup": "popup_folder_item",
                    "template": "template_folder_item",
                    "keyboard": "keyboard_folder_item",
                }[screen_kind]
            )
            if folder is not None:
                fl, ft, fr, fb = folder["rect"]
                _send_double_click(user32, (fl + fr) // 2, (ft + fb) // 2)
                time.sleep(0.45)
                info = list_project_screens(hwnd)
                pool = _pool_for_kind(info)
                match = _match_screen_in_pool(pool, target)

        if match is None:
            return {
                "ok": False,
                "opened": False,
                "reason": f"Screen {target!r} (kind={screen_kind}) not found in ITP Project Tree.",
                "screens": pool,
            }

        l, t, r, b = match["rect"]
        cx, cy = (l + r) // 2, (t + b) // 2
        hit = user32.WindowFromPoint(wintypes.POINT(cx, cy))
        root_hit = int(user32.GetAncestor(hit, GA_ROOT) or 0) if hit else 0
        if root_hit != int(hwnd):
            return {
                "ok": False,
                "opened": False,
                "reason": f"Project Tree screen point ({cx}, {cy}) is covered by hwnd={root_hit}.",
                "screen": match,
            }

        _send_double_click(user32, cx, cy)
        time.sleep(settle_seconds)
        return {"ok": True, "opened": True, "screen": match}
    finally:
        user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_NOTOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )


def reset_project_tree_view(
    hwnd: int,
    *,
    kinds: tuple[str, ...] = ("normal", "popup", "template"),
) -> dict[str, Any]:
    """Scroll the Project Tree back to the top and make sure the requested
    group rows (screens / popups / templates) are visible and expanded.

    The tree is a dynamic view: adding screens shifts every folder row down and
    scrolling can push later folders out of the visible area, so an OCR lookup
    then silently misses them. Restoring a canonical view before any tree
    interaction removes that drift.
    """
    if sys.platform != "win32":
        raise RuntimeError("Project Tree reset is only available on Windows.")
    for kind in kinds:
        if kind not in ("normal", "screen_in_screen", "popup", "template", "keyboard"):
            raise ValueError(f"Unsupported screen_kind={kind!r}")

    from ..tree import inspect_project_tree

    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)

    window_rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window_rect))
    tree_x = int(window_rect.left) + 140
    tree_y = int(window_rect.top) + 230

    _send_wheel(user32, tree_x, tree_y, 120, steps=18)
    time.sleep(0.35)
    info = inspect_project_tree(hwnd)

    expansions: list[dict[str, Any]] = []
    for kind in kinds:
        folder_key = {
            "normal": "screens_folder_item",
            "screen_in_screen": "screen_in_screen_folder_item",
            "popup": "popup_folder_item",
            "template": "template_folder_item",
            "keyboard": "keyboard_folder_item",
        }[kind]
        add_key = {
            "normal": "add_screen_item",
            "screen_in_screen": "add_screen_in_screen_item",
            "popup": "add_popup_item",
            "template": "add_template_item",
            "keyboard": "add_keyboard_item",
        }[kind]
        items_key = {
            "normal": "screen_items",
            "screen_in_screen": "screen_in_screen_items",
            "popup": "popup_items",
            "template": "template_items",
            "keyboard": "keyboard_items",
        }[kind]
        for attempt in range(3):
            folder = info.get(folder_key)
            if folder is None:
                break  # 分组行仍不可见（OCR 失败等），由调用方决定后续
            if info.get(add_key) is not None or info.get(items_key):
                break  # 已展开
            l, t, r, b = folder["rect"]
            # ITP 的树对合成双击不响应；单击选中后用 Qt 树控件的标准
            # 「Right 方向键 = 展开节点」最可靠。
            _send_left_click(user32, (l + r) // 2, (t + b) // 2)
            time.sleep(0.2)
            _tap_key(user32, VK_RIGHT)
            time.sleep(0.5)
            info = inspect_project_tree(hwnd)
            expansions.append(
                {
                    "kind": kind,
                    "attempt": attempt + 1,
                    "expanded": info.get(add_key) is not None or bool(info.get(items_key)),
                }
            )
    return {"tree": _summarize_tree(info), "expansions": expansions}


def activate_focused_tree_row(hwnd: int) -> dict[str, Any]:
    """Double-click the currently highlighted Project Tree row.

    The row position comes from pixel-scanning the selection highlight, so the
    double-click always lands on the focused row even when OCR text boxes
    drift by a line. Used to trigger the built-in "添加…画面" rows, which only
    react to a real double-click (Enter/Space do nothing there).
    """
    if sys.platform != "win32":
        raise RuntimeError("Project Tree activation is only available on Windows.")
    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)
    time.sleep(0.15)

    from ..tree import capture_window_bgra

    bgra, (wl, wt, wr, wb) = capture_window_bgra(hwnd)
    found = _find_highlight_row(bgra, wr - wl, wb - wt)
    if found is None:
        return {"ok": False, "reason": "No selection highlight bar found in the tree area."}

    window_rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window_rect))
    sx = int(window_rect.left) + 160
    sy = int(window_rect.top) + found + 10
    _send_double_click(user32, sx, sy)
    time.sleep(0.9)
    return {
        "ok": True,
        "highlight_row_window_y": found,
        "double_clicked": [sx, sy],
    }


def activate_tree_row_by_name(hwnd: int, target_text: str, *, max_steps: int = 16) -> dict[str, Any]:
    """Move the tree selection onto the row matching `target_text` with
    keyboard navigation (each step verified by single-line OCR of the
    pixel-located highlight bar) and double-click it.

    This closes the loop around OCR line drift: the pixel scan gives the exact
    highlight position, the one-row OCR gives the exact row identity, and the
    keyboard moves the selection deterministically -- no blind clicks.
    """
    if sys.platform != "win32":
        raise RuntimeError("Project Tree activation is only available on Windows.")
    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)
    time.sleep(0.15)

    window_rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window_rect))
    tree_x = int(window_rect.left) + 160

    from ..tree import capture_window_bgra, inspect_project_tree

    history: list[dict[str, Any]] = []
    for _step in range(max_steps):
        bgra, (wl, wt, wr, wb) = capture_window_bgra(hwnd)
        found = _find_highlight_row(bgra, wr - wl, wb - wt)
        if found is None:
            return {"ok": False, "reason": "No selection highlight bar found.", "history": history}
        seen_text = _ocr_highlight_row_text(hwnd, found)
        history.append({"row_y": found, "text": seen_text})
        if _text_matches(target_text, seen_text):
            _send_double_click(user32, tree_x, int(window_rect.top) + found + 10)
            time.sleep(0.9)
            return {
                "ok": True,
                "activated_text": seen_text,
                "row_window_y": found,
                "history": history,
            }
        # 行序里判断当前高亮行与目标的相对位置，决定键盘方向
        info = inspect_project_tree(hwnd)
        order = _row_order_from_inspect(info)
        target_y: int | None = None
        current_y: int | None = None
        for y, name in order:
            if target_y is None and _text_matches(target_text, name):
                target_y = y
            if current_y is None and _text_matches(seen_text, name):
                current_y = y
        if target_y is None or current_y is None:
            return {
                "ok": False,
                "reason": f"Cannot locate rows in tree order (target={target_text!r}, seen={seen_text!r}).",
                "history": history,
            }
        step_key = "down" if target_y > current_y else "up"
        _tap_key(user32, VK_DOWN if step_key == "down" else VK_UP)
        time.sleep(0.25)
    return {"ok": False, "reason": "max_steps exceeded", "history": history}


def probe_tree_context_menu(hwnd: int, *, screen_kind: str = "template") -> dict[str, Any]:
    """Right-click each candidate row of a Project Tree group and OCR the
    context menu without clicking any item.

    Diagnostic for which menu entries ITP offers on an empty group (folder
    header vs the built-in "添加…画面" row vs the last existing item) before
    trusting the paste flow on it.
    """
    if sys.platform != "win32":
        raise RuntimeError("Project Tree context-menu probe is only available on Windows.")
    if screen_kind not in (
        "normal",
        "screen_in_screen",
        "popup",
        "template",
        "keyboard",
    ):
        raise ValueError(f"Unsupported screen_kind={screen_kind!r}")

    items_key = {
        "normal": "screen_items",
        "screen_in_screen": "screen_in_screen_items",
        "popup": "popup_items",
        "template": "template_items",
        "keyboard": "keyboard_items",
    }[screen_kind]
    folder_key = {
        "normal": "screens_folder_item",
        "screen_in_screen": "screen_in_screen_folder_item",
        "popup": "popup_folder_item",
        "template": "template_folder_item",
        "keyboard": "keyboard_folder_item",
    }[screen_kind]
    add_key = {
        "normal": "add_screen_item",
        "screen_in_screen": "add_screen_in_screen_item",
        "popup": "add_popup_item",
        "template": "add_template_item",
        "keyboard": "add_keyboard_item",
    }[screen_kind]

    from ..tree import inspect_project_tree

    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)
    time.sleep(0.2)
    info = inspect_project_tree(hwnd)

    candidates: list[tuple[str, dict[str, Any]]] = []
    for key in (folder_key, add_key):
        item = info.get(key)
        if item:
            candidates.append((key, item))
    items = info.get(items_key) or []
    if items:
        candidates.append(("last_item", items[-1]))

    targets: list[dict[str, Any]] = []
    for key, item in candidates:
        l, t, r, b = item["rect"]
        cx, cy = (l + r) // 2, (t + b) // 2
        _send_left_click(user32, cx, cy)
        time.sleep(0.15)
        _send_right_click(user32, cx, cy)
        time.sleep(0.45)
        try:
            paste_item, lines = _find_context_menu_paste_ocr(user32, cx, cy)
        except Exception as exc:
            paste_item, lines = None, [f"ocr_error:{exc}"]
        # 留下菜单区域的视觉证据（OCR 对小字号菜单经常误读）
        shot_path: str | None = None
        try:
            from PIL import Image

            menu_l, menu_t = max(0, cx - 20), max(0, cy - 40)
            mw, mh = 420, 560
            bgra = capture_screen_region_bgra(menu_l, menu_t, mw, mh)
            img = Image.frombytes("RGB", (mw, mh), bgra, "raw", "BGRX")
            # P31-G: this module sits one level deeper than the old tree.py;
            # parents[3] keeps the pre-split <src>/dumps/bridge_captures path.
            dump_dir = Path(__file__).resolve().parents[3] / "dumps" / "bridge_captures"
            dump_dir.mkdir(parents=True, exist_ok=True)
            shot_path = str(dump_dir / f"menu_probe_{screen_kind}_{key}.png")
            img.save(shot_path)
        except Exception:
            shot_path = None
        targets.append(
            {
                "target_key": key,
                "target_name": item.get("name"),
                "rect": item["rect"],
                "paste_item": paste_item,
                "menu_ocr_lines": lines,
                "menu_screenshot": shot_path,
            }
        )
        _tap_key(user32, VK_ESCAPE)
        time.sleep(0.35)
    return {"screen_kind": screen_kind, "targets": targets}


def paste_whole_screen_via_tree(
    hwnd: int,
    *,
    screen_kind: str = "normal",
    settle_seconds: float = 0.85,
) -> dict[str, Any]:
    """Create a new screen/popup/template in ITP by right-clicking the Project Tree and pasting, then open it."""
    if sys.platform != "win32":
        raise RuntimeError("Whole-screen tree paste is only available on Windows.")

    if screen_kind not in (
        "normal",
        "screen_in_screen",
        "popup",
        "template",
        "keyboard",
    ):
        raise ValueError(f"Unsupported screen_kind={screen_kind!r}")

    items_key = {
        "normal": "screen_items",
        "screen_in_screen": "screen_in_screen_items",
        "popup": "popup_items",
        "template": "template_items",
        "keyboard": "keyboard_items",
    }[screen_kind]
    folder_key = {
        "normal": "screens_folder_item",
        "screen_in_screen": "screen_in_screen_folder_item",
        "popup": "popup_folder_item",
        "template": "template_folder_item",
        "keyboard": "keyboard_folder_item",
    }[screen_kind]
    add_key = {
        "normal": "add_screen_item",
        "screen_in_screen": "add_screen_in_screen_item",
        "popup": "add_popup_item",
        "template": "add_template_item",
        "keyboard": "add_keyboard_item",
    }[screen_kind]
    count_key = "template_count" if screen_kind == "template" else ("screen_count" if screen_kind == "normal" else None)

    from ..tree import inspect_project_tree

    user32 = _get_user32()
    swp_top = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, swp_top)
    time.sleep(0.12)
    try:
        before_info = inspect_project_tree(hwnd)
        if (
            not before_info.get(items_key)
            and before_info.get(add_key) is None
            and before_info.get(folder_key) is not None
        ):
            fl, ft, fr, fb = before_info[folder_key]["rect"]
            _send_double_click(user32, (fl + fr) // 2, (ft + fb) // 2)
            time.sleep(0.45)
            before_info = inspect_project_tree(hwnd)

        before_items = before_info.get(items_key, [])
        before_count = before_info.get(count_key) if count_key else None
        target = before_items[-1] if before_items else before_info.get(folder_key)
        if target is None:
            return {
                "ok": False,
                "pasted": False,
                "reason": f"No items or folder header found in Project Tree for screen_kind={screen_kind!r}.",
                "tree_debug": before_info,
            }

        l, t, r, b = target["rect"]
        cx, cy = (l + r) // 2, (t + b) // 2

        hit = user32.WindowFromPoint(wintypes.POINT(cx, cy))
        root_hit = int(user32.GetAncestor(hit, GA_ROOT) or 0) if hit else 0
        if root_hit != int(hwnd):
            return {
                "ok": False,
                "pasted": False,
                "reason": f"Project Tree item point ({cx}, {cy}) is covered by hwnd={root_hit}.",
                "tree_debug": before_info,
            }

        # Select item, then open its context menu
        _send_left_click(user32, cx, cy)
        time.sleep(0.12)
        _send_right_click(user32, cx, cy)
        time.sleep(0.32)

        paste_menu_item: dict[str, Any] | None = None
        menu_ocr_lines: list[str] = []
        menu_via = ""

        try:
            paste_menu_item, menu_ocr_lines = _find_context_menu_paste_ocr(user32, cx, cy)
        except Exception as exc:
            menu_ocr_lines = [f"ocr_error:{exc}"]

        if paste_menu_item is not None:
            pl, pt, pr, pb = paste_menu_item["rect"]
            px, py = (pl + pr) // 2, (pt + pb) // 2
            _send_left_click(user32, px, py)
            menu_via = "ocr_menu_click"
        else:
            uia_ctrl = None
            try:
                import uiautomation as auto

                with auto.UIAutomationInitializerInThread():
                    uia_ctrl, _has_menu = _find_context_menu_paste(hwnd)
            except ImportError:
                uia_ctrl = None
            if uia_ctrl is not None and bool(uia_ctrl.IsEnabled):
                prect = uia_ctrl.BoundingRectangle
                urect = _rect_to_list(prect)
                px, py = (urect[0] + urect[2]) // 2, (urect[1] + urect[3]) // 2
                _send_left_click(user32, px, py)
                paste_menu_item = {"name": "粘贴", "rect": urect, "source": "uia"}
                menu_via = "uia_menu_click"
            else:
                _tap_key(user32, VK_ESCAPE)
                return {
                    "ok": False,
                    "pasted": False,
                    "reason": "Could not locate enabled '粘贴' context menu item via OCR or UIA.",
                    "menu_ocr_lines": menu_ocr_lines,
                    "tree_debug": before_info,
                }

        time.sleep(settle_seconds)
        after_info = inspect_project_tree(hwnd)
        after_items = after_info.get(items_key, [])
        after_count = after_info.get(count_key) if count_key else None

        before_ids = {item.get("screen_id") or item["name"] for item in before_items}
        new_candidates = [
            item for item in after_items if (item.get("screen_id") or item["name"]) not in before_ids
        ]
        count_increased = (
            after_count is not None and before_count is not None and after_count > before_count
        )

        if not new_candidates and not count_increased:
            time.sleep(0.6)
            after_info = inspect_project_tree(hwnd)
            if (
                not before_items
                and after_info.get(add_key) is None
                and after_info.get(folder_key) is not None
            ):
                fl, ft, fr, fb = after_info[folder_key]["rect"]
                _send_double_click(user32, (fl + fr) // 2, (ft + fb) // 2)
                time.sleep(0.45)
                after_info = inspect_project_tree(hwnd)
            after_items = after_info.get(items_key, [])
            after_count = after_info.get(count_key) if count_key else None
            new_candidates = [
                item
                for item in after_items
                if (item.get("screen_id") or item["name"]) not in before_ids
            ]
            count_increased = (
                after_count is not None and before_count is not None and after_count > before_count
            )

        if not new_candidates and not count_increased:
            _tap_key(user32, VK_ESCAPE)
            return {
                "ok": False,
                "pasted": False,
                "reason": (
                    "Clicked '粘贴' in Project Tree context menu, but no new screen item appeared "
                    "(item may be disabled or Project Tree did not refresh)."
                ),
                "before_screens": [item["name"] for item in before_items],
                "after_screens": [item["name"] for item in after_items],
                "before_screen_count": before_count,
                "after_screen_count": after_count,
                "menu_ocr_lines": menu_ocr_lines,
                "paste_menu_item": paste_menu_item,
            }

        new_screen = new_candidates[-1] if new_candidates else None
        opened_new_screen = False
        if new_screen is not None:
            nl, nt, nr, nb = new_screen["rect"]
            nx, ny = (nl + nr) // 2, (nt + nb) // 2
            nhit = user32.WindowFromPoint(wintypes.POINT(nx, ny))
            nroot = int(user32.GetAncestor(nhit, GA_ROOT) or 0) if nhit else 0
            if nroot == int(hwnd):
                _send_double_click(user32, nx, ny)
                time.sleep(0.65)
                opened_new_screen = True

        parsed_new = _parse_screen_entry(new_screen) if new_screen is not None else None
        return {
            "ok": True,
            "pasted": True,
            "menu_via": menu_via,
            "target_item": target,
            "paste_menu_item": paste_menu_item,
            "before_screens": [item["name"] for item in before_items],
            "after_screens": [item["name"] for item in after_items],
            "before_screen_count": before_count,
            "after_screen_count": after_count,
            "new_screen": new_screen,
            "new_screen_id": parsed_new.get("screen_id") if parsed_new else None,
            "new_screen_name": parsed_new.get("name") if parsed_new else None,
            "opened_new_screen": opened_new_screen,
            "menu_ocr_lines": menu_ocr_lines,
        }
    finally:
        user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_NOTOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
