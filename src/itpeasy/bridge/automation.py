"""Desktop controller facade (compatibility shim).

Implementation moved to :mod:`itpeasy.runtime` in P31-B. ``BridgeController``,
its mixins, result dataclasses, keyboard primitives, and internal paste helpers
are re-exported here so CLI/REST/MCP/tests keep importing the historical path.

Tests that monkeypatch paste/project helpers must patch ``itpeasy.runtime``
(the module that executes them); rebinding a name on this shim does not change
the runtime globals. ``BridgeController`` itself is still safe to substitute.
"""

from __future__ import annotations

from itpeasy.runtime.capture_undo import CaptureUndoMixin  # noqa: F401
from itpeasy.runtime.controller import BridgeController  # noqa: F401
from itpeasy.runtime.inputs import (  # noqa: F401
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    VK_CONTROL,
    VK_V,
    VK_Z,
    _INPUT,
    _INPUT_UNION,
    _KEYBDINPUT,
    _MOUSEINPUT,
    send_ctrl_key,
    send_key_sequence,
)
from itpeasy.runtime.models import (  # noqa: F401
    ApplyResult,
    HistoryEntry,
    ProjectApplyResult,
    UndoResult,
)
from itpeasy.runtime.project import ProjectApplyMixin  # noqa: F401
from itpeasy.runtime.screen import (  # noqa: F401
    ScreenPasteMixin,
    format_widget_step_zh,
    summarize_widgets_zh,
)
from itpeasy.runtime.targets import (  # noqa: F401
    SCREEN_CONTENTS_COPY,
    _call_screen_opener,
    _call_tree_paster,
    _extract_project_name_from_title,
    _extract_project_path_from_title,
    _first_free_screen_id,
    _group_payload_is_complete,
    _group_payload_warning,
    _normalize_screen_targets,
    _project_screen_ids_from_window,
)
