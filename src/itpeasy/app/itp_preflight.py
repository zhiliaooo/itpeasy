"""Preflight guard for ``.hmiproj`` writes while InoTouchPad has the project open.

Windows does not keep a handle on the project while the editor is idle, so the
codec's sharing/lock check cannot see "ITP has this project open".  This module
matches the requested project against live InoTouchPad window titles and returns
either a non-blocking warning (the source is open but the output is a different
file) or a hard ``ITP_PROJECT_OPEN`` block (the output itself is open in ITP).

Every response carries a ready-to-call ``save_and_close_itp`` recommendation so
the caller can hand the whole save+close cycle back to ``itp_close_itp``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from itpeasy.runtime.window import WindowInfo, find_itp_windows, find_project_windows

CLOSE_TOOL = "itp_close_itp"
ACK_FLAG = "acknowledge_itp_open"


def close_recommendation(project_path: str | Path) -> dict[str, Any]:
    return {
        "action": "save_and_close_itp",
        "tool": CLOSE_TOOL,
        "arguments": {"project_path": str(project_path), "save": True, "close": True},
        "note": (
            "由 itpeasy 自动保存并关闭 InoTouchPad，然后重试当前操作"
            "（需要 UIAccess Desktop Bridge 在线）。"
        ),
    }


def continue_recommendation() -> dict[str, Any]:
    return {
        "action": "continue_anyway",
        "flag": ACK_FLAG,
        "note": "不关闭 ITP，继续写入；风险：ITP 下次保存会覆盖本次修改。",
    }


def open_warning(
    project_path: str | Path,
    windows: list[WindowInfo] | None = None,
) -> dict[str, Any] | None:
    wins = windows if windows is not None else find_project_windows(project_path)
    if not wins:
        return None
    pids = ", ".join(str(w.pid) for w in wins)
    return {
        "open": True,
        "project": str(project_path),
        "windows": [w.to_dict() for w in wins],
        "message": (
            f"目标工程当前在 InoTouchPad 中打开（PID {pids}）。"
            "写入/覆盖后，ITP 下次保存可能覆盖本次修改；建议先保存并关闭 ITP。"
        ),
        "recommendations": [close_recommendation(project_path), continue_recommendation()],
    }


def find_windows_under_dir(directory: str | Path) -> list[WindowInfo]:
    """Return open ITP windows whose title path lies under ``directory``."""
    root = str(Path(directory)).replace("\\", "/").casefold().rstrip("/")
    if not root:
        return []
    matches: list[WindowInfo] = []
    for win in find_itp_windows():
        title = win.title.replace("\\", "/").casefold()
        if root in title:
            matches.append(win)
    return matches


def check_itp_open(
    project_path: str | Path,
    *,
    output_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    acknowledge: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(hard_error, warning)`` for one write operation.

    ``hard_error`` is set when the exact output file (or anything under the
    output directory) is open in ITP and ``acknowledge`` is false.  The source
    project being open only produces a warning because the tool never modifies
    the source.
    """
    project = Path(str(project_path))
    base_windows = find_project_windows(project)
    out_windows: list[WindowInfo] = []
    if output_path is not None:
        out_path = Path(str(output_path))
        if out_path.resolve() == project.resolve():
            # In-place overwrite of the project that is already open: same risk.
            out_windows = list(base_windows)
        else:
            out_windows = find_project_windows(out_path)
    if output_dir is not None:
        out_windows.extend(find_windows_under_dir(output_dir))
    # De-duplicate by hwnd.
    seen: set[int] = set()
    unique_out: list[WindowInfo] = []
    for win in out_windows:
        if win.hwnd not in seen:
            seen.add(win.hwnd)
            unique_out.append(win)
    out_windows = unique_out

    if out_windows and not acknowledge:
        return (
            {
                "ok": False,
                "needs_user_input": True,
                "error_code": "ITP_PROJECT_OPEN",
                "error": (
                    f"目标输出 {output_path or output_dir!s} 当前正在 InoTouchPad 中打开；"
                    "请先保存并关闭 ITP，或显式传 acknowledge_itp_open=true 继续。"
                ),
                "project": str(project),
                "output": str(output_path or output_dir or ""),
                "itp_open": {
                    "open": True,
                    "windows": [w.to_dict() for w in out_windows],
                    "recommendations": [
                        close_recommendation(project),
                        continue_recommendation(),
                    ],
                },
            },
            None,
        )

    warning = open_warning(project, base_windows)
    if warning is None and out_windows:
        warning = {
            "open": True,
            "project": str(output_path or output_dir),
            "windows": [w.to_dict() for w in out_windows],
            "message": "输出工程当前在 InoTouchPad 中打开；写入会覆盖它。",
            "recommendations": [close_recommendation(project), continue_recommendation()],
        }
    return None, warning


def attach_warning(result: dict[str, Any], warning: dict[str, Any] | None) -> dict[str, Any]:
    if warning is not None:
        result.setdefault("itp_open_warning", warning)
        result.setdefault(
            "warnings",
            [],
        )
        message = str(warning.get("message") or "")
        if message and isinstance(result["warnings"], list) and message not in result["warnings"]:
            result["warnings"].append(message)
    return result


__all__ = [
    "ACK_FLAG",
    "attach_warning",
    "check_itp_open",
    "close_recommendation",
    "continue_recommendation",
    "find_windows_under_dir",
    "open_warning",
]