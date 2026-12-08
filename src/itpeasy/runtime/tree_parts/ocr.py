"""Project Tree OCR parsing helpers (P31-G split).

Verbatim extraction from :mod:`itpeasy.runtime.tree`; the facade module
re-exports every name here so historical imports and monkeypatching keep
working.
"""

from __future__ import annotations

import re
from typing import Any


SCREEN_ITEM_RE = re.compile(r"^\d{5}:")
TREE_ITEM_CONTROL_TYPES = {"TreeItemControl", "DataItemControl", "ListItemControl"}
_OCR_TRANS = str.maketrans({"：": ":", "（": "(", "）": ")", "／": "/"})
_OCR_DIGIT_TRANS = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1"})
_TREE_STOP_KEYWORDS = ("画中画", "弹出画面", "模板画面", "键盘画面", "通信", "数据服务", "报警管理")


def _normalize_ocr_text(text: str) -> str:
    """Strip whitespace and normalize fullwidth punctuation from WinRT OCR text."""
    return re.sub(r"\s+", "", text or "").translate(_OCR_TRANS)


def _normalize_id_prefix(prefix: str) -> str:
    """Normalize common OCR digit confusions (`O/o/D/Q` -> `0`, `I/l/|` -> `1`) when digits exist."""
    if re.search(r"\d", prefix):
        return prefix.translate(_OCR_DIGIT_TRANS)
    return prefix


def _words_union_rect(words: list[dict[str, Any]], *, origin_x: int = 0, origin_y: int = 0) -> list[int]:
    """Compute bounding `[left, top, right, bottom]` in screen pixels across OCR word boxes."""
    if not words:
        return [0, 0, 0, 0]
    lefts = [float(w["rect"][0]) for w in words]
    tops = [float(w["rect"][1]) for w in words]
    rights = [float(w["rect"][0]) + float(w["rect"][2]) for w in words]
    bottoms = [float(w["rect"][1]) + float(w["rect"][3]) for w in words]
    return [
        int(round(origin_x + min(lefts))),
        int(round(origin_y + min(tops))),
        int(round(origin_x + max(rights))),
        int(round(origin_y + max(bottoms))),
    ]


def parse_project_tree_ocr_lines(
    lines: list[dict[str, Any]],
    *,
    origin_x: int = 0,
    origin_y: int = 0,
) -> dict[str, Any]:
    """Extract Project Tree `画面(N/512)`, `添加画面`, and `NNNNN:...` items from WinRT OCR lines."""
    parsed_lines: list[tuple[str, str, list[dict[str, Any]]]] = []
    ocr_lines_summary: list[dict[str, str]] = []
    for line in lines:
        raw_text = str(line.get("text", ""))
        compact = _normalize_ocr_text(raw_text)
        words = list(line.get("words") or [])
        parsed_lines.append((raw_text, compact, words))
        if len(ocr_lines_summary) < 40 and compact:
            ocr_lines_summary.append({"text": raw_text, "compact": compact})

    screens_folder_item: dict[str, Any] | None = None
    screen_count: int | None = None
    max_screens: int | None = None
    add_screen_item: dict[str, Any] | None = None
    anchor_x: int | None = None
    anchor_y: int | None = None

    for _raw, compact, words in parsed_lines:
        if (
            screens_folder_item is None
            and "模板画面" not in compact
            and "键盘画面" not in compact
        ):
            m_folder = re.search(r"画面\((\d+)/(\d+)\)", compact)
            if m_folder and words:
                idx = next(
                    (i for i, w in enumerate(words) if "画" in _normalize_ocr_text(w.get("text", ""))),
                    0,
                )
                rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
                screen_count = int(m_folder.group(1))
                max_screens = int(m_folder.group(2))
                screens_folder_item = {
                    "name": f"画面({screen_count}/{max_screens})",
                    "screen_count": screen_count,
                    "max_screens": max_screens,
                    "rect": rect,
                    "source": "ocr",
                }
                anchor_x, anchor_y = rect[0], rect[1]
        if add_screen_item is None and "添加画面" in compact and "模板" not in compact and words:
            start_idx = next(
                (i for i, w in enumerate(words) if "添" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            end_indices = [
                i for i, w in enumerate(words) if "面" in _normalize_ocr_text(w.get("text", ""))
            ]
            end_idx = end_indices[-1] if end_indices and end_indices[-1] >= start_idx else len(words) - 1
            rect = _words_union_rect(
                words[start_idx : end_idx + 1], origin_x=origin_x, origin_y=origin_y
            )
            add_screen_item = {"name": "添加画面", "rect": rect, "source": "ocr"}

    screen_in_screen_folder_item: dict[str, Any] | None = None
    add_screen_in_screen_item: dict[str, Any] | None = None
    popup_folder_item: dict[str, Any] | None = None
    add_popup_item: dict[str, Any] | None = None
    template_folder_item: dict[str, Any] | None = None
    add_template_item: dict[str, Any] | None = None
    template_count: int | None = None
    max_templates: int | None = None
    keyboard_folder_item: dict[str, Any] | None = None
    add_keyboard_item: dict[str, Any] | None = None
    comm_stop_y: int | None = None

    for _raw, compact, words in parsed_lines:
        if not words:
            continue
        if screen_in_screen_folder_item is None and "画中画" in compact and "添加" not in compact:
            idx = next(
                (i for i, w in enumerate(words) if "画" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            screen_in_screen_folder_item = {
                "name": "画中画",
                "rect": rect,
                "source": "ocr",
            }
        if add_screen_in_screen_item is None and "添加画中画" in compact:
            idx = next(
                (i for i, w in enumerate(words) if "添" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            add_screen_in_screen_item = {
                "name": "添加画中画",
                "rect": rect,
                "source": "ocr",
            }
        if popup_folder_item is None and "弹出画面" in compact and "添加" not in compact:
            idx = next(
                (i for i, w in enumerate(words) if "弹" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            popup_folder_item = {"name": "弹出画面", "rect": rect, "source": "ocr"}
        if add_popup_item is None and "添加弹出画面" in compact:
            idx = next(
                (i for i, w in enumerate(words) if "添" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            add_popup_item = {"name": "添加弹出画面", "rect": rect, "source": "ocr"}
        if template_folder_item is None and "模板画面" in compact and "添加" not in compact:
            idx = next(
                (i for i, w in enumerate(words) if "模" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            m_tpl = re.search(r"模板画面\((\d+)/(\d+)\)", compact)
            if m_tpl:
                template_count = int(m_tpl.group(1))
                max_templates = int(m_tpl.group(2))
            template_folder_item = {
                "name": f"模板画面({template_count}/{max_templates})" if m_tpl else "模板画面",
                "template_count": template_count,
                "max_templates": max_templates,
                "rect": rect,
                "source": "ocr",
            }
        if add_template_item is None and "添加模板画面" in compact:
            idx = next(
                (i for i, w in enumerate(words) if "添" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            add_template_item = {"name": "添加模板画面", "rect": rect, "source": "ocr"}
        if add_keyboard_item is None and "添加键盘画面" in compact:
            idx = next(
                (i for i, w in enumerate(words) if "添" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            add_keyboard_item = {"name": "添加键盘画面", "rect": rect, "source": "ocr"}
        if keyboard_folder_item is None and "键盘画面" in compact and "添加" not in compact:
            idx = next(
                (i for i, w in enumerate(words) if "键" in _normalize_ocr_text(w.get("text", ""))),
                0,
            )
            rect = _words_union_rect(words[idx:], origin_x=origin_x, origin_y=origin_y)
            keyboard_folder_item = {"name": "键盘画面", "rect": rect, "source": "ocr"}
        if any(kw in compact for kw in ("通信", "数据服务", "报警管理")):
            label_idx = next(
                (
                    i
                    for i, w in enumerate(words)
                    if any(ch in _normalize_ocr_text(w.get("text", "")) for ch in ("通", "数", "报"))
                ),
                0,
            )
            wy = _words_union_rect([words[label_idx]], origin_x=origin_x, origin_y=origin_y)[1]
            if comm_stop_y is None or wy < comm_stop_y:
                comm_stop_y = wy

    if anchor_x is None and add_screen_item is not None:
        anchor_x = add_screen_item["rect"][0] - 20
        anchor_y = add_screen_item["rect"][1] - 35

    stop_y: int | None = None
    for _raw, compact, words in parsed_lines:
        if not words or anchor_y is None:
            continue
        if any(kw in compact for kw in _TREE_STOP_KEYWORDS):
            # Locate the first meaningful Chinese label word (skipping leading tree/icon glyphs)
            label_idx = next(
                (
                    i
                    for i, w in enumerate(words)
                    if any(
                        ch in _normalize_ocr_text(w.get("text", ""))
                        for ch in ("画", "弹", "模", "键", "通", "数", "报")
                    )
                ),
                0,
            )
            w_rect = _words_union_rect([words[label_idx]], origin_x=origin_x, origin_y=origin_y)
            wx, wy = w_rect[0], w_rect[1]
            if wy > anchor_y and (anchor_x is None or abs(wx - anchor_x) <= 140):
                if stop_y is None or wy < stop_y:
                    stop_y = wy

    list_top_y = (
        add_screen_item["rect"][1] + 5 if add_screen_item is not None else anchor_y
    )
    text_min_x = (
        add_screen_item["rect"][0] - 8
        if add_screen_item is not None
        else (anchor_x + 12 if anchor_x is not None else None)
    )

    def _collect_section_items(
        sec_top_y: int | None,
        sec_bottom_y: int | None,
        sec_min_x: int | None,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        if sec_top_y is None:
            return collected
        for _raw, compact, words in parsed_lines:
            if not words:
                continue
            if any(
                skip_kw in compact
                for skip_kw in (
                    "添加画面",
                    "添加弹出",
                    "添加模板",
                    "添加画中画",
                    "添加键盘",
                    "模板画面",
                    "键盘画面",
                    "弹出画面",
                    "画中画",
                    "画面(",
                )
            ):
                continue

            if sec_min_x is not None:
                text_words = [
                    w
                    for w in words
                    if _words_union_rect([w], origin_x=origin_x, origin_y=origin_y)[0] >= sec_min_x
                ]
            else:
                text_words = list(words)
            if not text_words:
                continue

            first_rect = _words_union_rect([text_words[0]], origin_x=origin_x, origin_y=origin_y)
            wx, wy = first_rect[0], first_rect[1]
            if wy <= sec_top_y:
                continue
            if sec_bottom_y is not None and wy >= sec_bottom_y:
                continue
            if anchor_x is not None and abs(wx - anchor_x) > 160:
                continue

            line_norm = _normalize_ocr_text("".join(str(w.get("text", "")) for w in text_words))
            if ":" in line_norm:
                p_before, p_after = line_norm.split(":", 1)
                line_norm_id = f"{_normalize_id_prefix(p_before)}:{p_after}"
            else:
                line_norm_id = line_norm
            sid: str | None = None
            after_id = ""
            m_colon = re.match(r"^[^\d]*(\d{1,6}):(.*)$", line_norm_id)
            if m_colon:
                raw_digits = m_colon.group(1)[-5:]
                int_id = int(raw_digits)
                if int_id > 0:
                    sid = f"{int_id:05d}"
                    after_id = m_colon.group(2).lstrip(":")
            else:
                m_plain = re.match(r"^[^\d]*(\d{5})(.*)$", line_norm_id)
                if m_plain:
                    int_id = int(m_plain.group(1))
                    if int_id > 0:
                        sid = f"{int_id:05d}"
                        after_id = m_plain.group(2).lstrip(":")

            if sid is None:
                continue

            digit_idx = next(
                (
                    i
                    for i, w in enumerate(text_words)
                    if re.search(r"\d", _normalize_id_prefix(_normalize_ocr_text(w.get("text", ""))))
                ),
                0,
            )
            span_words = text_words[digit_idx:]
            rect = _words_union_rect(span_words, origin_x=origin_x, origin_y=origin_y)
            display_name = f"{sid}:{after_id}" if after_id else sid
            collected.append(
                {
                    "screen_id": sid,
                    "name": display_name,
                    "rect": rect,
                    "source": "ocr",
                }
            )
        collected.sort(key=lambda item: item["rect"][1])
        return collected

    screen_items = _collect_section_items(list_top_y, stop_y, text_min_x)

    sis_top_y = (
        add_screen_in_screen_item["rect"][1] + 5
        if add_screen_in_screen_item is not None
        else (
            screen_in_screen_folder_item["rect"][1] + 5
            if screen_in_screen_folder_item is not None
            else None
        )
    )
    sis_bottom_y = (
        popup_folder_item["rect"][1]
        if popup_folder_item is not None
        else comm_stop_y
    )
    sis_min_x = (
        add_screen_in_screen_item["rect"][0] - 8
        if add_screen_in_screen_item is not None
        else (
            screen_in_screen_folder_item["rect"][0] + 8
            if screen_in_screen_folder_item is not None
            else text_min_x
        )
    )
    screen_in_screen_items = _collect_section_items(sis_top_y, sis_bottom_y, sis_min_x)

    popup_top_y = (
        add_popup_item["rect"][1] + 5
        if add_popup_item is not None
        else (popup_folder_item["rect"][1] + 5 if popup_folder_item is not None else None)
    )
    popup_bottom_y = (
        template_folder_item["rect"][1]
        if template_folder_item is not None
        else (keyboard_folder_item["rect"][1] if keyboard_folder_item is not None else comm_stop_y)
    )
    popup_min_x = (
        add_popup_item["rect"][0] - 8
        if add_popup_item is not None
        else (popup_folder_item["rect"][0] + 8 if popup_folder_item is not None else text_min_x)
    )
    popup_items = _collect_section_items(popup_top_y, popup_bottom_y, popup_min_x)

    tpl_top_y = (
        add_template_item["rect"][1] + 5
        if add_template_item is not None
        else (template_folder_item["rect"][1] + 5 if template_folder_item is not None else None)
    )
    tpl_bottom_y = keyboard_folder_item["rect"][1] if keyboard_folder_item is not None else comm_stop_y
    tpl_min_x = (
        add_template_item["rect"][0] - 8
        if add_template_item is not None
        else (template_folder_item["rect"][0] + 8 if template_folder_item is not None else text_min_x)
    )
    template_items = _collect_section_items(tpl_top_y, tpl_bottom_y, tpl_min_x)

    keyboard_top_y = (
        add_keyboard_item["rect"][1] + 5
        if add_keyboard_item is not None
        else (keyboard_folder_item["rect"][1] + 5 if keyboard_folder_item is not None else None)
    )
    keyboard_bottom_y = comm_stop_y
    keyboard_min_x = (
        add_keyboard_item["rect"][0] - 8
        if add_keyboard_item is not None
        else (
            keyboard_folder_item["rect"][0] + 8
            if keyboard_folder_item is not None
            else text_min_x
        )
    )
    keyboard_items = _collect_section_items(
        keyboard_top_y, keyboard_bottom_y, keyboard_min_x
    )

    return {
        "screen_items": screen_items,
        "add_screen_item": add_screen_item,
        "screens_folder_item": screens_folder_item,
        "screen_count": screen_count,
        "max_screens": max_screens,
        "screen_in_screen_items": screen_in_screen_items,
        "add_screen_in_screen_item": add_screen_in_screen_item,
        "screen_in_screen_folder_item": screen_in_screen_folder_item,
        "popup_items": popup_items,
        "add_popup_item": add_popup_item,
        "popup_folder_item": popup_folder_item,
        "template_items": template_items,
        "add_template_item": add_template_item,
        "template_folder_item": template_folder_item,
        "template_count": template_count,
        "max_templates": max_templates,
        "keyboard_items": keyboard_items,
        "add_keyboard_item": add_keyboard_item,
        "keyboard_folder_item": keyboard_folder_item,
        "source": "ocr",
        "ocr_lines": ocr_lines_summary,
    }


def find_paste_in_menu_ocr_lines(
    lines: list[dict[str, Any]],
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    click_x: int = 0,
    click_y: int = 0,
) -> dict[str, Any] | None:
    """Locate a context menu `粘贴` row from WinRT OCR lines."""
    candidates: list[tuple[tuple[int, int], dict[str, Any]]] = []
    target_x = click_x + 60
    target_y = click_y + 60

    for line in lines:
        compact = _normalize_ocr_text(str(line.get("text", "")))
        if "粘贴" not in compact:
            continue
        words = list(line.get("words") or [])
        if not words:
            continue
        matching_words = [
            w
            for w in words
            if "粘" in _normalize_ocr_text(w.get("text", ""))
            or "贴" in _normalize_ocr_text(w.get("text", ""))
        ]
        rect = _words_union_rect(
            matching_words if matching_words else words,
            origin_x=origin_x,
            origin_y=origin_y,
        )
        if compact == "粘贴":
            priority = 0
        elif compact.startswith("粘贴"):
            priority = 1
        else:
            priority = 2
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        dist_sq = (cx - target_x) ** 2 + (cy - target_y) ** 2
        candidates.append(
            ((priority, dist_sq), {"name": compact, "rect": rect, "source": "ocr"})
        )

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]
