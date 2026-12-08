"""Screenshot capture and guarded Ctrl+Z undo actions for the desktop controller."""

from __future__ import annotations

from datetime import datetime
import time
from typing import Any

from .inputs import VK_Z
from .models import UndoResult


class CaptureUndoMixin:
    """``capture_screenshot`` and ``undo`` controller actions."""

    def capture_screenshot(
        self,
        *,
        label: str = "canvas",
        project_name: str | None = None,
        ensure_visible: bool = True,
    ) -> tuple[str | None, str | None]:
        with self._lock:
            self._emit_status(
                "working",
                "正在截取 ITP 窗口画面...",
                label,
                0.4,
                kind="screenshot",
                project_name=project_name,
            )
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                self._emit_status(
                    "warning",
                    "截图失败：未找到 ITP 窗口",
                    reason or "",
                    0.0,
                    kind="screenshot",
                    project_name=project_name,
                )
                return None, reason
            if win.is_minimized and ensure_visible:
                self._window_focuser(win.hwnd)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            out_path = self.capture_dir / f"{label}_{ts}.png"
            try:
                self._screenshot_capturer(win.hwnd, out_path)
            except Exception as exc:
                self._emit_status(
                    "error",
                    "截图失败",
                    str(exc),
                    0.0,
                    kind="screenshot",
                    project_name=project_name,
                )
                return None, f"Screenshot capture failed: {exc}"
            self._emit_status(
                "success",
                "已完成 ITP 截图验收",
                out_path.name,
                1.0,
                kind="screenshot",
                project_name=project_name,
            )
            return str(out_path), None

    def undo(
        self,
        *,
        capture_screenshot: bool = False,
        settle_seconds: float = 0.2,
        project_name: str | None = None,
    ) -> UndoResult:
        with self._lock:
            self._emit_status(
                "working",
                "正在撤销上次粘贴 (Ctrl+Z)...",
                project_name or "",
                0.4,
                kind="undo",
                project_name=project_name,
            )
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                self._emit_status(
                    "warning",
                    "撤销失败：未找到 ITP 窗口",
                    reason or "",
                    0.0,
                    kind="undo",
                    project_name=project_name,
                )
                return UndoResult(ok=False, undone=False, message=reason or "No ITP window found.")
            if not self._window_focuser(win.hwnd):
                msg = f"Could not focus InoTouchPad window ({win.title!r})."
                self._emit_status(
                    "warning",
                    "撤销失败：无法聚焦窗口",
                    msg,
                    0.0,
                    kind="undo",
                    project_name=project_name,
                )
                return UndoResult(
                    ok=False,
                    undone=False,
                    message=msg,
                )
            fg = self._foreground_checker()
            if fg is not None and int(fg) != int(win.hwnd):
                msg = f"Foreground window mismatch before Ctrl+Z (hwnd={fg} != {win.hwnd})."
                self._emit_status(
                    "warning",
                    "撤销已中止：前台窗口变化",
                    msg,
                    0.0,
                    kind="undo",
                    project_name=project_name,
                )
                return UndoResult(
                    ok=False,
                    undone=False,
                    message=msg,
                )
            time.sleep(0.08)
            self._key_sender(VK_Z)
            time.sleep(settle_seconds)
            screenshot_path = None
            if capture_screenshot:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
                out_path = self.capture_dir / f"undo_{ts}.png"
                try:
                    self._screenshot_capturer(win.hwnd, out_path)
                    screenshot_path = str(out_path)
                except Exception:
                    pass
            self._emit_status(
                "success",
                "已发送撤销 (Ctrl+Z)",
                win.title,
                1.0,
                kind="undo",
                project_name=project_name,
            )
            return UndoResult(
                ok=True,
                undone=True,
                message=f"Sent Ctrl+Z to {win.title!r}.",
                screenshot_path=screenshot_path,
            )
