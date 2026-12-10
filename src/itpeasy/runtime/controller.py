"""Serialized desktop controller: lock, history, window safety, discovery, and focus."""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any

from itpeasy.clipboard.win32 import read_itp_formats, write_formats
from itpeasy.paths import get_capture_dir
from itpeasy.version.detector import detect_environment, is_current_process_uiaccess
from itpeasy.version.registry import ProfileRegistry

from .capture import capture_window_bgra, capture_window_png
from .capture_undo import CaptureUndoMixin
from .inputs import send_ctrl_key, send_key_sequence, send_raw_mouse_click
from .launcher import (
    UIPI_PRIVILEGE_MISMATCH_MESSAGE,
    find_itp_executable,
    launch_itp_process,
    uipi_recovery_guidance,
)
from .models import HistoryEntry
from .project import ProjectApplyMixin
from .screen import ScreenPasteMixin
from .targets import _call_screen_opener
from .tree import (
    _find_screen_tree_items,
    activate_tree_row_by_name,
    inspect_project_tree,
    normalize_tree_screens,
    open_project_screen,
    paste_whole_screen_via_tree,
    probe_tree_context_menu,
    reset_project_tree_view,
)
from .window import (
    WindowInfo,
    click_canvas_center,
    deselect_canvas,
    find_itp_windows,
    find_process_dialogs,
    find_project_windows,
    focus_window,
    get_current_desktop_name,
    get_foreground_info,
    is_pid_alive,
)


class WindowSelection(tuple):
    """``(window, reason)`` pair that may also carry a structured diagnostic.

    Subclassing ``tuple`` keeps every historical ``win, reason = ...`` caller
    working unchanged, while new callers can read ``selection.diagnostic``
    (e.g. the UIPI recovery payload) without a second window lookup.
    """

    diagnostic: dict[str, Any] | None

    def __new__(
        cls,
        window: WindowInfo | None,
        reason: str | None,
        diagnostic: dict[str, Any] | None = None,
    ) -> "WindowSelection":
        selection = super().__new__(cls, (window, reason))
        selection.diagnostic = diagnostic
        return selection

    @property
    def window(self) -> WindowInfo | None:
        return self[0]

    @property
    def reason(self) -> str | None:
        return self[1]


class BridgeController(ScreenPasteMixin, ProjectApplyMixin, CaptureUndoMixin):
    """Coordinates compilation, clipboard writes, guarded Ctrl+V/Ctrl+Z, and screenshots."""

    def __init__(
        self,
        *,
        capture_dir: Path | None = None,
        registry: ProfileRegistry | None = None,
        max_history: int = 30,
        clipboard_writer=write_formats,
        clipboard_reader=None,
        window_finder=find_itp_windows,
        window_focuser=focus_window,
        canvas_clicker=click_canvas_center,
        canvas_deselector=None,
        tree_paster=paste_whole_screen_via_tree,
        tree_inspector=inspect_project_tree,
        screen_opener=open_project_screen,
        key_sender=send_ctrl_key,
        key_sequence_sender=send_key_sequence,
        raw_clicker=send_raw_mouse_click,
        screenshot_capturer=capture_window_png,
        frame_capturer=None,
        foreground_checker=None,
        process_launcher=launch_itp_process,
        exe_finder=find_itp_executable,
        status_callback=None,
    ) -> None:
        self.capture_dir = Path(capture_dir) if capture_dir is not None else get_capture_dir()
        self.registry = registry or ProfileRegistry()
        self._lock = threading.Lock()
        self._history: deque[HistoryEntry] = deque(maxlen=max_history)
        self._activity_log: deque[dict[str, Any]] = deque(maxlen=max_history)
        self._last_window_diagnostic: dict[str, Any] | None = None
        self._status_callback = status_callback
        self._clipboard_writer = clipboard_writer
        if clipboard_reader is not None:
            self._clipboard_reader = clipboard_reader
        elif clipboard_writer is write_formats:
            self._clipboard_reader = read_itp_formats
        else:
            self._clipboard_reader = None
        self._window_finder = window_finder
        self._window_focuser = window_focuser
        self._canvas_clicker = canvas_clicker
        if canvas_deselector is not None:
            self._canvas_deselector = canvas_deselector
        elif key_sender is send_ctrl_key:
            self._canvas_deselector = deselect_canvas
        else:
            self._canvas_deselector = None
        self._tree_paster = tree_paster
        self._tree_inspector = tree_inspector
        self._screen_opener = screen_opener
        self._key_sender = key_sender
        self._key_sequence_sender = key_sequence_sender
        self._raw_clicker = raw_clicker
        self._process_launcher = process_launcher
        self._exe_finder = exe_finder
        self._screenshot_capturer = screenshot_capturer
        if frame_capturer is not None:
            self._frame_capturer = frame_capturer
        elif screenshot_capturer is capture_window_png:
            self._frame_capturer = capture_window_bgra
        else:
            self._frame_capturer = None
        if foreground_checker is not None:
            self._foreground_checker = foreground_checker
        elif key_sender is send_ctrl_key:
            self._foreground_checker = lambda: int(get_foreground_info().get("hwnd", 0))
        else:
            self._foreground_checker = lambda: None

    def _emit_status(
        self,
        status: str,
        headline: str,
        detail: str = "",
        progress: float = 0.0,
        *,
        kind: str | None = None,
        widget_count: int | None = None,
        project_name: str | None = None,
        record: bool | None = None,
    ) -> None:
        event: dict[str, Any] = {
            "status": status,
            "headline": headline,
            "detail": detail,
            "progress": progress,
            "kind": kind,
            "widget_count": widget_count,
            "project_name": project_name,
            "record": record,
            "time": datetime.now().strftime("%H:%M:%S"),
        }
        should_record = record if record is not None else (status in ("success", "warning", "error"))
        if should_record and headline:
            self._activity_log.appendleft(
                {
                    "time": event["time"],
                    "status": status,
                    "kind": kind or "action",
                    "headline": headline,
                    "detail": detail,
                    "project_name": project_name or "",
                    "widget_count": widget_count,
                }
            )
        if self._status_callback is None:
            return
        try:
            self._status_callback(event)
        except Exception:
            pass

    def list_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return [h.to_summary() for h in reversed(self._history)]

    def list_activity(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._activity_log)

    def get_history_entry(self, entry_id: str) -> HistoryEntry | None:
        for h in self._history:
            if h.entry_id == entry_id:
                return h
        return None

    def get_environment_status(
        self,
        *,
        explicit_version: str | None = None,
        force_profile: str | None = None,
    ) -> dict[str, Any]:
        env = detect_environment(explicit_version=explicit_version, read_live_clipboard=True)
        res = self.registry.resolve(env.detected_version, force_profile=force_profile)
        windows = self._window_finder()
        return {
            "environment": env.to_dict(),
            "profile": {
                "status": res.status.value,
                "version_id": res.manifest.version_id if res.manifest else None,
                "qt_major": res.manifest.qt_major if res.manifest else None,
                "supported_widgets": res.manifest.supported_widgets if res.manifest else [],
                "warning": res.warning,
                "error": res.error,
            },
            "windows": [w.to_dict() for w in windows],
            "desktop": get_current_desktop_name(),
            "uiaccess": is_current_process_uiaccess(),
            "auto_paste_ready": bool(
                windows and windows[0].can_control and not windows[0].has_modal_dialog
            ),
        }

    def _select_safe_window(
        self,
        *,
        project_name: str | None = None,
        allow_modal: bool = False,
    ) -> WindowSelection:
        self._last_window_diagnostic = None
        windows = self._window_finder()
        if not windows:
            return WindowSelection(
                None,
                "No visible InoTouchPad window found in this desktop session. "
                "Ensure InoTouchPad is open and Bridge is running in your interactive Windows session.",
            )
        if project_name:
            needle = project_name.strip().lower()
            if needle:
                matched = [w for w in windows if needle in w.title.lower()]
                if not matched:
                    return WindowSelection(
                        None,
                        f"No open InoTouchPad window matches project {project_name!r} "
                        f"(open windows: {[w.title for w in windows]}).",
                    )
                windows = matched
        win = windows[0]
        if not win.can_control:
            diagnostic = uipi_recovery_guidance(win)
            self._last_window_diagnostic = diagnostic
            return WindowSelection(None, UIPI_PRIVILEGE_MISMATCH_MESSAGE, diagnostic)
        if win.has_modal_dialog and not allow_modal:
            return WindowSelection(
                None,
                "InoTouchPad currently has a modal dialog open; aborting automated Ctrl+V.",
            )
        return WindowSelection(win, None)

    def last_window_diagnostic(self) -> dict[str, Any] | None:
        """Return the structured diagnostic from the most recent window selection.

        Paste/apply flows keep their existing ``(window, reason)`` contract, so
        callers that need the machine-readable UIPI payload read it here after
        the action returns.  ``None`` means the last selection was not a UIPI
        privilege mismatch.
        """
        with self._lock:
            return dict(self._last_window_diagnostic) if self._last_window_diagnostic else None

    def focus_itp(
        self,
        *,
        project_name: str | None = None,
        click_canvas: bool = False,
    ) -> dict[str, Any]:
        """Bring the target InoTouchPad window to the foreground (and optionally focus canvas)."""
        with self._lock:
            self._emit_status(
                "working",
                "正在聚焦 InoTouchPad 窗口...",
                project_name or "",
                0.3,
                kind="focus",
                project_name=project_name,
            )
            selection = self._select_safe_window(project_name=project_name)
            win, reason = selection.window, selection.reason
            if win is None:
                self._emit_status(
                    "warning",
                    "未找到可用的 ITP 窗口",
                    reason or "",
                    0.0,
                    kind="focus",
                    project_name=project_name,
                )
                result: dict[str, Any] = {
                    "ok": False,
                    "focused": False,
                    "hwnd": None,
                    "title": None,
                    "foreground_hwnd": None,
                    "click": None,
                    "error": reason,
                }
                if selection.diagnostic is not None:
                    result["error_code"] = selection.diagnostic["error_code"]
                    result["recommendations"] = selection.diagnostic["recommendations"]
                return result
            focused = bool(self._window_focuser(win.hwnd))
            click_info: dict[str, Any] | None = None
            if focused and click_canvas and self._canvas_clicker is not None:
                raw_click = self._canvas_clicker(win.hwnd)
                if isinstance(raw_click, dict):
                    click_info = raw_click
            fg = self._foreground_checker()
            error: str | None = None
            if not focused:
                error = f"Could not bring InoTouchPad window ({win.title!r}) to foreground."
            elif fg is not None and int(fg) != int(win.hwnd):
                focused = False
                error = f"Foreground window mismatch after focus (hwnd={fg} != {win.hwnd})."
            elif isinstance(click_info, dict) and click_info.get("clicked") is False:
                error = (
                    f"Canvas click point {click_info.get('point')} is covered by window "
                    f"{click_info.get('root_title_at_point')!r}."
                )
            ok = bool(focused and (not isinstance(click_info, dict) or click_info.get("clicked") is not False))
            if ok:
                self._emit_status(
                    "success",
                    "已聚焦 InoTouchPad 画布",
                    win.title,
                    1.0,
                    kind="focus",
                    project_name=project_name,
                )
            else:
                self._emit_status(
                    "warning",
                    "聚焦 ITP 未完成",
                    error or "",
                    0.0,
                    kind="focus",
                    project_name=project_name,
                )
            return {
                "ok": ok,
                "focused": focused,
                "hwnd": win.hwnd,
                "title": win.title,
                "foreground_hwnd": fg,
                "click": click_info,
                "error": error,
            }

    def launch_itp(
        self,
        *,
        project_path: str | None = None,
        exe_path: str | None = None,
        wait_seconds: float = 30.0,
        focus_if_running: bool = True,
    ) -> dict[str, Any]:
        """Launch InoTouchPad on the Bridge's interactive desktop and wait until ready."""
        with self._lock:
            proj_needle: str | None = None
            resolved_proj: str | None = None
            if project_path is not None and str(project_path).strip():
                proj_p = Path(str(project_path)).expanduser().resolve()
                if not proj_p.is_file():
                    return {
                        "ok": False,
                        "launched": False,
                        "already_running": False,
                        "error": f"Project file not found: {proj_p}",
                    }
                resolved_proj = str(proj_p)
                proj_needle = proj_p.stem.lower()

            existing = self._window_finder()
            matched_existing: WindowInfo | None = None
            if existing:
                if proj_needle:
                    for w in existing:
                        if proj_needle in w.title.lower():
                            matched_existing = w
                            break
                else:
                    matched_existing = existing[0]

            if matched_existing is not None:
                focused = False
                if focus_if_running:
                    focused = bool(self._window_focuser(matched_existing.hwnd))
                ready = bool(matched_existing.can_control and not matched_existing.has_modal_dialog)
                self._emit_status(
                    "success",
                    "InoTouchPad 已在运行",
                    matched_existing.title,
                    1.0,
                    kind="launch",
                    project_name=proj_needle,
                )
                return {
                    "ok": True,
                    "launched": False,
                    "already_running": True,
                    "focused": focused,
                    "project_path": resolved_proj,
                    "desktop": get_current_desktop_name(),
                    "window": matched_existing.to_dict(),
                    "auto_paste_ready": ready,
                    "error": None,
                }

            exe = self._exe_finder(exe_path)
            if exe is None:
                err = (
                    "Could not locate InoTouchPad.exe automatically. "
                    "Pass `exe_path` explicitly or set `ITP_VENDOR_DIR`."
                )
                self._emit_status("error", "未找到 InoTouchPad.exe", err, 0.0, kind="launch")
                return {
                    "ok": False,
                    "launched": False,
                    "already_running": False,
                    "error": err,
                }

            self._emit_status(
                "working",
                "正在启动 InoTouchPad...",
                Path(resolved_proj).name if resolved_proj else str(exe.name),
                0.25,
                kind="launch",
                project_name=proj_needle,
            )
            launch_res = self._process_launcher(exe, project_path=resolved_proj)
            if not launch_res.get("ok"):
                err = str(launch_res.get("error") or "Failed to launch InoTouchPad.")
                self._emit_status("error", "启动 InoTouchPad 失败", err, 0.0, kind="launch")
                return {
                    "ok": False,
                    "launched": False,
                    "already_running": False,
                    "exe_path": str(exe),
                    "project_path": resolved_proj,
                    "desktop": get_current_desktop_name(),
                    "error": err,
                }

            timeout = max(0.0, float(wait_seconds))
            started = time.monotonic()
            deadline = started + timeout
            ready_win: WindowInfo | None = None
            last_windows: list[WindowInfo] = []
            while True:
                last_windows = self._window_finder()
                if last_windows:
                    if proj_needle:
                        for w in last_windows:
                            if proj_needle in w.title.lower():
                                ready_win = w
                                break
                    else:
                        ready_win = last_windows[0]
                    if ready_win is not None and ready_win.can_control and not ready_win.has_modal_dialog:
                        break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.5)

            elapsed = round(time.monotonic() - started, 2)
            # If project_path was specified and title didn't include stem yet, accept any ready ITP window
            if ready_win is None and last_windows:
                ready_win = last_windows[0]

            auto_ready = bool(
                ready_win is not None and ready_win.can_control and not ready_win.has_modal_dialog
            )
            if ready_win is not None:
                self._emit_status(
                    "success",
                    "InoTouchPad 已启动就绪" if auto_ready else "InoTouchPad 窗口已打开",
                    ready_win.title,
                    1.0 if auto_ready else 0.7,
                    kind="launch",
                    project_name=proj_needle,
                )
                return {
                    "ok": True,
                    "launched": True,
                    "already_running": False,
                    "exe_path": str(exe),
                    "project_path": resolved_proj,
                    "desktop": get_current_desktop_name(),
                    "elapsed_seconds": elapsed,
                    "window": ready_win.to_dict(),
                    "auto_paste_ready": auto_ready,
                    "error": None,
                }

            err = (
                f"Launched {exe} on desktop {get_current_desktop_name()!r}, but no InoTouchPad "
                f"main window appeared within {timeout:.1f}s."
            )
            self._emit_status("warning", "等待 InoTouchPad 窗口超时", err, 0.5, kind="launch")
            return {
                "ok": False,
                "launched": True,
                "already_running": False,
                "exe_path": str(exe),
                "project_path": resolved_proj,
                "desktop": get_current_desktop_name(),
                "elapsed_seconds": elapsed,
                "window": None,
                "auto_paste_ready": False,
                "error": err,
            }

    def close_itp_project(
        self,
        project_path: str | Path,
        *,
        save: bool = True,
        hwnd: int | None = None,
        pid: int | None = None,
        save_timeout_s: float = 8.0,
        close_timeout_s: float = 15.0,
    ) -> dict[str, Any]:
        """Save (unless ``save=False``) and close the ITP window owning ``project_path``.

        Safety: only a visible ``InoTouchPad`` window whose title names the
        requested project is touched.  Multiple matches or a UIPI mismatch are
        refused instead of guessed.  Requires the UIAccess Desktop Bridge when
        ITP runs elevated.
        """
        with self._lock:
            return self._close_itp_project_unlocked(
                Path(str(project_path)).expanduser(),
                save=save,
                hwnd=hwnd,
                pid=pid,
                save_timeout_s=save_timeout_s,
                close_timeout_s=close_timeout_s,
            )

    def _close_itp_project_unlocked(
        self,
        target: Path,
        *,
        save: bool,
        hwnd: int | None,
        pid: int | None,
        save_timeout_s: float,
        close_timeout_s: float,
    ) -> dict[str, Any]:
        started = time.monotonic()
        windows = find_project_windows(target)
        if hwnd is not None:
            windows = [w for w in windows if w.hwnd == int(hwnd)]
        if pid is not None:
            windows = [w for w in windows if w.pid == int(pid)]
        if not windows:
            return {
                "ok": True,
                "closed": False,
                "saved": False,
                "already_closed": True,
                "project": str(target),
                "message": "目标工程当前没有在 InoTouchPad 中打开。",
                "elapsed_s": round(time.monotonic() - started, 3),
            }
        if len(windows) > 1:
            return {
                "ok": False,
                "error_code": "ITP_MULTIPLE_WINDOWS",
                "error": (
                    f"找到 {len(windows)} 个标题匹配 {target.name!r} 的 InoTouchPad 窗口；"
                    "请传 hwnd 或 pid 指定要关闭的窗口。"
                ),
                "project": str(target),
                "windows": [w.to_dict() for w in windows],
                "elapsed_s": round(time.monotonic() - started, 3),
            }

        window = windows[0]
        if not window.can_control:
            diagnostic = uipi_recovery_guidance(window, project_path=target)
            diagnostic.update(
                {
                    "action": "close_itp_project",
                    "project": str(target),
                    "window": window.to_dict(),
                    "elapsed_s": round(time.monotonic() - started, 3),
                }
            )
            return diagnostic

        mtime_before = target.stat().st_mtime_ns if target.is_file() else None
        dialogs_handled = 0
        handled_hwnds: set[int] = set()
        saved = False

        def _handle_dialogs() -> int:
            nonlocal dialogs_handled
            count = 0
            for dialog in find_process_dialogs(window.pid, main_hwnd=window.hwnd):
                dhwnd = int(dialog["hwnd"])
                if dhwnd in handled_hwnds:
                    continue
                handled_hwnds.add(dhwnd)
                focus_window(dhwnd, maximize=False)
                # Yes/Save is the default; Alt+Y covers Qt buttons with &Yes mnemonics.
                try:
                    self._key_sequence_sender(["alt+y"])
                except (OSError, RuntimeError):
                    pass
                time.sleep(0.25)
                if any(
                    int(d["hwnd"]) == dhwnd
                    for d in find_process_dialogs(window.pid, main_hwnd=window.hwnd)
                ):
                    focus_window(dhwnd, maximize=False)
                    self._key_sequence_sender(["enter"])
                dialogs_handled += 1
                count += 1
            return count

        try:
            if window.has_modal_dialog:
                # A first-run/upgrade dialog disables the main window; clear it first.
                _handle_dialogs()
                time.sleep(0.3)

            if not focus_window(window.hwnd, maximize=False):
                return {
                    "ok": False,
                    "error_code": "ITP_FOCUS_FAILED",
                    "error": f"无法将 InoTouchPad 窗口 {window.hwnd} 置前。",
                    "project": str(target),
                    "window": window.to_dict(),
                    "elapsed_s": round(time.monotonic() - started, 3),
                }

            if save:
                self._key_sequence_sender(["ctrl+s"])
                save_deadline = time.monotonic() + max(0.5, float(save_timeout_s))
                while time.monotonic() < save_deadline:
                    if _handle_dialogs():
                        continue
                    if mtime_before is not None and target.is_file():
                        if target.stat().st_mtime_ns != mtime_before:
                            saved = True
                            break
                    time.sleep(0.2)
                # Give a slow save a short settle window before closing.
                time.sleep(0.4)

            self._key_sequence_sender(["alt+f4"])
            close_deadline = time.monotonic() + max(1.0, float(close_timeout_s))
            closed = False
            while time.monotonic() < close_deadline:
                if not is_pid_alive(window.pid):
                    closed = True
                    break
                _handle_dialogs()
                time.sleep(0.3)

            if closed and save and not saved and mtime_before is not None and target.is_file():
                saved = target.stat().st_mtime_ns != mtime_before

            if not closed:
                return {
                    "ok": False,
                    "error_code": "ITP_CLOSE_TIMEOUT",
                    "error": (
                        f"已发送 Ctrl+S/Alt+F4，但 InoTouchPad 未在 {close_timeout_s:g}s 内退出；"
                        "可能有未处理的模态对话框。"
                    ),
                    "saved": saved,
                    "closed": False,
                    "dialogs_handled": dialogs_handled,
                    "project": str(target),
                    "window": window.to_dict(),
                    "elapsed_s": round(time.monotonic() - started, 3),
                }

            self._emit_status(
                "success" if save else "warning",
                "已保存并关闭 InoTouchPad" if save else "已关闭 InoTouchPad（未保存）",
                str(target),
                0.6,
                kind="close",
            )
            return {
                "ok": True,
                "saved": bool(save and saved),
                "closed": True,
                "dialogs_handled": dialogs_handled,
                "project": str(target),
                "window": window.to_dict(),
                "elapsed_s": round(time.monotonic() - started, 3),
            }
        except (OSError, RuntimeError) as exc:
            return {
                "ok": False,
                "error_code": "ITP_INPUT_FAILED",
                "error": f"向 InoTouchPad 发送按键失败：{exc}",
                "saved": saved,
                "closed": False,
                "dialogs_handled": dialogs_handled,
                "project": str(target),
                "window": window.to_dict(),
                "elapsed_s": round(time.monotonic() - started, 3),
            }

    def _discover_all_targets_unlocked(
        self, win: WindowInfo
    ) -> tuple[
        dict[str, tuple[int, str]],
        dict[str, tuple[int, str]],
        dict[str, tuple[int, str]],
        dict[str, tuple[int, str]],
        dict[str, tuple[int, str]],
    ]:
        raw_tree = self._tree_inspector(win.hwnd)

        def _map_items(items: list[dict[str, Any]], prefix: str) -> dict[str, tuple[int, str]]:
            out: dict[str, tuple[int, str]] = {}
            for item in items:
                sid = item.get("screen_id")
                if sid is None:
                    continue
                sid_int = int(sid)
                sname = str(item.get("name") or f"{prefix}_{sid_int}")
                pair = (sid_int, sname)
                out[str(sid_int)] = pair
                out[f"{sid_int:05d}"] = pair
                if item.get("name"):
                    out[str(item["name"])] = pair
                if item.get("display_name"):
                    out[str(item["display_name"])] = pair
            return out

        screens_map = _map_items(normalize_tree_screens(raw_tree, items_key="screen_items"), "画面")
        popups_map = _map_items(normalize_tree_screens(raw_tree, items_key="popup_items"), "弹出")
        templates_map = _map_items(normalize_tree_screens(raw_tree, items_key="template_items"), "模板")
        sis_map = _map_items(normalize_tree_screens(raw_tree, items_key="screen_in_screen_items"), "画中画")
        keyboard_map = _map_items(normalize_tree_screens(raw_tree, items_key="keyboard_items"), "键盘")
        return screens_map, popups_map, templates_map, sis_map, keyboard_map

    def _discover_screen_targets_unlocked(self, win: WindowInfo) -> dict[str, tuple[int, str]]:
        return self._discover_all_targets_unlocked(win)[0]

    def list_screens(self, *, project_name: str | None = None) -> dict[str, Any]:
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "error": reason, "screens": [], "popups": [], "templates": []}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            raw_tree = self._tree_inspector(win.hwnd)
            return {
                "ok": True,
                "hwnd": win.hwnd,
                "title": win.title,
                "screens": normalize_tree_screens(raw_tree, items_key="screen_items"),
                "popups": normalize_tree_screens(raw_tree, items_key="popup_items"),
                "templates": normalize_tree_screens(raw_tree, items_key="template_items"),
                "screen_count": raw_tree.get("screen_count"),
                "max_screens": raw_tree.get("max_screens"),
                "template_count": raw_tree.get("template_count"),
                "max_templates": raw_tree.get("max_templates"),
            }

    def open_screen(
        self,
        target: int | str,
        *,
        screen_kind: str = "normal",
        project_name: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "opened": False, "error": reason}
            if not self._window_focuser(win.hwnd):
                return {
                    "ok": False,
                    "opened": False,
                    "error": f"Could not bring InoTouchPad window ({win.title!r}) to foreground.",
                }
            return _call_screen_opener(self._screen_opener, win.hwnd, target, screen_kind)

    def inspect_tree(self, *, project_name: str | None = None) -> dict[str, Any]:
        """Inspect the active ITP project tree under the controller serial lock."""
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            tree = self._tree_inspector(win.hwnd)
            return {"ok": True, "hwnd": win.hwnd, "title": win.title, "tree": tree}

    def activate_tree_row(
        self,
        target_text: str,
        *,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Activate a project-tree row by display text under the controller serial lock."""
        if not target_text:
            return {"ok": False, "error": "target_text is required"}
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            result = activate_tree_row_by_name(win.hwnd, target_text)
            return {"ok": True, "hwnd": win.hwnd, **result}

    def inspect_tree_uia(
        self,
        *,
        max_depth: int = 14,
        max_nodes: int = 900,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Inspect UIA tree items under the controller serial lock."""
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            result = _find_screen_tree_items(
                win.hwnd,
                max_depth=int(max_depth),
                max_nodes=int(max_nodes),
            )
            return {"ok": True, "hwnd": win.hwnd, **result}

    def reset_tree_view(
        self,
        *,
        kinds: tuple[str, ...] = ("normal", "popup", "template"),
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Collapse/re-expand project-tree folders under the controller serial lock."""
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            result = reset_project_tree_view(win.hwnd, kinds=tuple(kinds))
            return {"ok": True, "hwnd": win.hwnd, **result}

    def paste_tree_screen(
        self,
        *,
        screen_kind: str = "normal",
        probe: bool = False,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Paste a whole-screen payload (or probe context menu) via project tree under lock."""
        with self._lock:
            win, reason = self._select_safe_window(project_name=project_name)
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            if win.is_minimized:
                self._window_focuser(win.hwnd)
            if probe:
                result = probe_tree_context_menu(win.hwnd, screen_kind=screen_kind)
            else:
                result = self._tree_paster(win.hwnd, screen_kind=screen_kind)
            return {"ok": True, "hwnd": win.hwnd, "title": win.title, **result}

    def send_raw_click(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        double: bool = False,
        allow_modal: bool = False,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Send a raw mouse click to the target ITP window under the controller serial lock."""
        with self._lock:
            win, reason = self._select_safe_window(
                project_name=project_name,
                allow_modal=allow_modal,
            )
            if win is None:
                return {"ok": False, "conflict": True, "error": reason}
            self._raw_clicker(
                win.hwnd,
                int(x),
                int(y),
                button=str(button),
                double=bool(double),
            )
            return {
                "ok": True,
                "clicked": [int(x), int(y)],
                "button": str(button),
                "double": bool(double),
            }

    def send_raw_keys(
        self,
        keys: list[str],
        *,
        hwnd: int | None = None,
        allow_modal: bool = False,
        project_name: str | None = None,
    ) -> dict[str, Any]:
        """Send a raw keyboard sequence to ITP (or explicit hwnd) under the controller serial lock."""
        with self._lock:
            if hwnd is not None:
                target_hwnd = int(hwnd)
                focused = bool(focus_window(target_hwnd, maximize=False))
            else:
                win, reason = self._select_safe_window(
                    project_name=project_name,
                    allow_modal=allow_modal,
                )
                if win is None:
                    return {"ok": False, "conflict": True, "error": reason}
                target_hwnd = win.hwnd
                focused = (not win.is_minimized) and bool(self._window_focuser(win.hwnd))
            if not focused and not allow_modal:
                raise RuntimeError(f"Could not bring window {target_hwnd} to foreground")
            sent_keys = [str(s) for s in keys]
            self._key_sequence_sender(sent_keys)
            return {"ok": True, "sent": sent_keys, "focused": bool(focused)}
