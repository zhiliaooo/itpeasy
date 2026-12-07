"""ITP Desktop Bridge: window discovery, safe auto-paste/undo, capture, and HTTP gateway."""

from .automation import ApplyResult, BridgeController, HistoryEntry, UndoResult
from .capture import capture_window_png, encode_bgra_to_png
from .tree import inspect_project_tree, paste_whole_screen_via_tree
from .window import WindowInfo, click_canvas_center, find_itp_windows, focus_window

__all__ = [
    "ApplyResult",
    "BridgeController",
    "HistoryEntry",
    "UndoResult",
    "WindowInfo",
    "capture_window_png",
    "click_canvas_center",
    "encode_bgra_to_png",
    "find_itp_windows",
    "focus_window",
    "inspect_project_tree",
    "paste_whole_screen_via_tree",
]
