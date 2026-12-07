"""Screen pasting primitives: compile one screen, write clipboard formats, guarded Ctrl+V."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import hashlib
import time
from typing import Any
import uuid

from itpeasy.backend.capabilities import CLIPBOARD_BACKEND, check_capabilities
from itpeasy.backend.clipboard import CompiledScreen, compile_screen, compile_widget_steps
from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.dsl.validator import iter_widget_actions

from .capture import compare_bgra_frames, encode_bgra_to_png
from .inputs import VK_V
from .models import ApplyResult, HistoryEntry
from .targets import (
    _call_tree_paster,
    _extract_project_name_from_title,
    _first_free_screen_id,
    _normalize_screen_targets,
    _project_screen_ids_from_window,
)


def summarize_widgets_zh(*args: Any, **kwargs: Any) -> str:
    """Lazy HUD formatting proxy (keeps bridge transport out of runtime import time)."""
    from itpeasy.bridge.hud import summarize_widgets_zh as _impl

    return _impl(*args, **kwargs)


def format_widget_step_zh(*args: Any, **kwargs: Any) -> str:
    """Lazy HUD formatting proxy (keeps bridge transport out of runtime import time)."""
    from itpeasy.bridge.hud import format_widget_step_zh as _impl

    return _impl(*args, **kwargs)


class ScreenPasteMixin:
    """``apply_screen`` and the shared whole-screen Project-Tree paste helper."""

    def _paste_whole_screen_tree(
        self,
        hwnd: int,
        screen_kind: str,
        warnings: list[str],
    ) -> Any:
        """Paste through the Project Tree, passing ``screen_kind``; warn when a legacy hook drops it."""
        if self._tree_paster is None:
            return None
        return _call_tree_paster(
            self._tree_paster,
            hwnd,
            screen_kind,
            on_kind_dropped=lambda kind: warnings.append(
                f"Tree paster does not accept screen_kind; used the legacy normal-screen menu route "
                f"instead of {kind!r}."
            ),
        )

    def apply_screen(
        self,
        spec: ScreenSpec,
        *,
        mode: str = "auto_paste",
        paste_scope: str = "widgets",
        paste_strategy: str = "batch",
        step_delay_seconds: float = 0.18,
        capture_screenshot: bool = False,
        deselect_before_capture: bool = True,
        target_version: str | None = None,
        force_profile: str | None = None,
        paste_delay_seconds: float = 0.6,
        screen_targets: dict[str, Any] | None = None,
        popup_targets: dict[str, Any] | None = None,
        template_targets: dict[str, Any] | None = None,
    ) -> ApplyResult:
        if mode not in ("auto_paste", "clipboard_only"):
            raise ValueError(f"Unsupported mode={mode!r} (expected 'auto_paste' or 'clipboard_only').")
        if paste_strategy not in ("batch", "widget_by_widget"):
            raise ValueError(
                f"Unsupported paste_strategy={paste_strategy!r} (expected 'batch' or 'widget_by_widget')."
            )
        if step_delay_seconds < 0.0:
            raise ValueError("step_delay_seconds must be non-negative.")

        with self._lock:
            pasted = False
            mode_executed = "clipboard_only"
            strategy_executed = "batch"
            downgrade_reason: str | None = None
            screenshot_path: str | None = None
            window_title: str | None = None
            debug: dict[str, Any] = {}
            before_frame: tuple[bytes, tuple[int, int, int, int]] | None = None

            resolved_targets = _normalize_screen_targets(screen_targets)
            resolved_popups = _normalize_screen_targets(popup_targets)
            resolved_templates = _normalize_screen_targets(template_targets)
            win_probe: WindowInfo | None = None
            effective_spec = spec
            needs_discovery = (
                (resolved_targets is None or resolved_popups is None or resolved_templates is None)
                and (
                    bool(spec.templates)
                    or any(iter_widget_actions(w) for w in spec.widgets)
                    or any(ev.actions for ev in spec.screen_events)
                )
            )
            if needs_discovery or (mode == "auto_paste" and not spec.project_name.strip()):
                win_probe, _ = self._select_safe_window(project_name=spec.project_name or None)
            if not spec.project_name.strip() and win_probe is not None:
                detected_proj = _extract_project_name_from_title(win_probe.title)
                if detected_proj:
                    effective_spec = replace(spec, project_name=detected_proj)
            if needs_discovery and win_probe is not None:
                try:
                    d_scr, d_pop, d_tpl, _d_sis, _d_kb = self._discover_all_targets_unlocked(win_probe)
                    if resolved_targets is None and d_scr:
                        resolved_targets = d_scr
                    if resolved_popups is None and d_pop:
                        resolved_popups = d_pop
                    if resolved_templates is None and d_tpl:
                        resolved_templates = d_tpl
                except Exception:
                    pass

            title_id_unresolved = False
            if (
                effective_spec.screen_kind == "popup"
                and effective_spec.title
                and effective_spec.screen_id is None
                and paste_scope == "whole_screen"
                and mode == "auto_paste"
            ):
                if win_probe is None:
                    win_probe, _ = self._select_safe_window(
                        project_name=effective_spec.project_name or None
                    )
                title_id = (
                    _first_free_screen_id(
                        _project_screen_ids_from_window(win_probe.title)
                    )
                    if win_probe is not None
                    else None
                )
                if title_id is not None:
                    effective_spec = replace(effective_spec, screen_id=title_id)
                else:
                    title_id_unresolved = True

            cap_issues = check_capabilities(
                ProjectSpec(screens=[effective_spec]),
                CLIPBOARD_BACKEND,
            )
            cap_errors = [issue for issue in cap_issues if issue.severity == "error"]
            if cap_errors:
                msgs = "; ".join(f"[{e.code}] {e.message}" for e in cap_errors)
                raise ValueError(f"Clipboard backend capability check failed: {msgs}")

            if paste_strategy == "batch":
                widget_summary = summarize_widgets_zh(effective_spec.widgets)
                self._emit_status(
                    "working",
                    f"正在编译 {len(effective_spec.widgets)} 个控件...",
                    widget_summary,
                    0.2,
                    kind="paste",
                    project_name=effective_spec.project_name,
                )
                compiled: CompiledScreen = compile_screen(
                    effective_spec,
                    paste_scope=paste_scope,
                    target_version=target_version,
                    force_profile=force_profile,
                    registry=self.registry,
                    screen_targets=resolved_targets,
                    popup_targets=resolved_popups,
                    template_targets=resolved_templates,
                )
                warnings = [w.message for w in compiled.validation.warnings]
                if compiled.resolution.warning:
                    warnings.insert(0, compiled.resolution.warning)
                if title_id_unresolved:
                    warnings.append(
                        "Popup title was not carried because the next free screen id "
                        "could not be resolved from the on-disk project; ITP would "
                        "normalise the title i18n refId to null."
                    )

                # 1) Always write compiled formats to Windows clipboard first
                self._clipboard_writer(compiled.clipboard_items)
                if mode == "clipboard_only" and self._clipboard_reader is not None:
                    try:
                        expected_copy = dict(compiled.clipboard_items).get("InoTouchPad/Screen/copy", b"")
                        live_formats = self._clipboard_reader()
                        live_copy = live_formats.get("InoTouchPad/Screen/copy", b"")
                        verified = (live_copy == expected_copy) and bool(expected_copy)
                        debug["clipboard_verify"] = {
                            "verified": verified,
                            "screen_copy_bytes": len(live_copy),
                            "expected_bytes": len(expected_copy),
                            "sha256_prefix": hashlib.sha256(live_copy).hexdigest()[:16],
                        }
                        if not verified:
                            warnings.append(
                                f"Clipboard readback mismatch (expected {len(expected_copy)} B, got {len(live_copy)} B)."
                            )
                    except Exception as exc:
                        warnings.append(f"Clipboard readback verification skipped: {exc}")

                # 2) If auto_paste requested, perform safety checks -> focus -> paste
                if mode == "auto_paste":
                    self._emit_status(
                        "working",
                        "正在聚焦 ITP 窗口...",
                        widget_summary,
                        0.45,
                        kind="paste",
                        project_name=effective_spec.project_name,
                    )
                    win, reason = self._select_safe_window(project_name=spec.project_name)
                    if win is None:
                        downgrade_reason = reason
                    else:
                        window_title = win.title
                        focused = self._window_focuser(win.hwnd)
                        if not focused:
                            downgrade_reason = (
                                f"Could not bring InoTouchPad window ({win.title!r}) to foreground; "
                                "clipboard is ready for manual Ctrl+V."
                            )
                        else:
                            if paste_scope == "whole_screen":
                                tree_info = self._paste_whole_screen_tree(
                                    win.hwnd, effective_spec.screen_kind, warnings
                                )
                                if isinstance(tree_info, dict):
                                    debug["tree"] = tree_info
                                if isinstance(tree_info, dict) and not tree_info.get("pasted", False):
                                    downgrade_reason = (
                                        tree_info.get("reason")
                                        or "Whole-screen tree paste failed; clipboard is ready for manual right-click Paste."
                                    )
                                else:
                                    pasted = True
                                    mode_executed = "auto_paste"
                            else:
                                click_info = (
                                    self._canvas_clicker(win.hwnd)
                                    if self._canvas_clicker is not None
                                    else None
                                )
                                if isinstance(click_info, dict):
                                    debug["click"] = click_info
                                if isinstance(click_info, dict) and click_info.get("clicked") is False:
                                    downgrade_reason = (
                                        f"Canvas click point {click_info.get('point')} is covered by window "
                                        f"{click_info.get('root_title_at_point')!r} "
                                        f"(hwnd={click_info.get('root_hwnd_at_point')}); "
                                        "clipboard is ready for manual Ctrl+V."
                                    )
                                else:
                                    fg = self._foreground_checker()
                                    if fg is not None and int(fg) != int(win.hwnd):
                                        self._window_focuser(win.hwnd)
                                        if self._canvas_clicker is not None:
                                            self._canvas_clicker(win.hwnd)
                                        fg = self._foreground_checker()
                                    if fg is not None and int(fg) != int(win.hwnd):
                                        downgrade_reason = (
                                            f"InoTouchPad window ({win.title!r}) is not foreground before Ctrl+V "
                                            f"(fg_hwnd={fg} != {win.hwnd}); clipboard is ready for manual Ctrl+V."
                                        )
                                    else:
                                        if self._clipboard_reader is not None:
                                            try:
                                                live_formats = self._clipboard_reader()
                                                live_copy = live_formats.get("InoTouchPad/Screen/copy", b"")
                                                if len(live_copy) <= 1:
                                                    self._clipboard_writer(compiled.clipboard_items)
                                                    debug["clipboard_rewritten"] = True
                                            except Exception:
                                                pass
                                        if capture_screenshot and self._frame_capturer is not None:
                                            try:
                                                before_frame = self._frame_capturer(win.hwnd)
                                            except Exception:
                                                before_frame = None
                                        self._emit_status(
                                            "working",
                                            f"正在批量粘贴 {len(effective_spec.widgets)} 个控件",
                                            widget_summary,
                                            0.72,
                                            kind="paste",
                                            project_name=effective_spec.project_name,
                                        )
                                        time.sleep(0.08)
                                        self._key_sender(VK_V)
                                        time.sleep(paste_delay_seconds)
                                        pasted = True
                                        mode_executed = "auto_paste"

                resolution = compiled.resolution
                widget_blocks = compiled.widgets
            else:
                steps_compiled = compile_widget_steps(
                    effective_spec,
                    paste_scope=paste_scope,
                    target_version=target_version,
                    force_profile=force_profile,
                    registry=self.registry,
                    screen_targets=resolved_targets,
                    popup_targets=resolved_popups,
                    template_targets=resolved_templates,
                )
                warnings = [w.message for w in steps_compiled.validation.warnings]
                if steps_compiled.resolution.warning:
                    warnings.insert(0, steps_compiled.resolution.warning)

                if mode == "clipboard_only":
                    self._clipboard_writer(steps_compiled.full_clipboard_items)
                    warnings.append(
                        "paste_strategy='widget_by_widget' requires mode='auto_paste'; wrote full batch clipboard instead."
                    )
                    strategy_executed = "batch"
                    win = None
                else:
                    win, reason = self._select_safe_window(project_name=spec.project_name)
                    if win is None:
                        self._clipboard_writer(steps_compiled.full_clipboard_items)
                        downgrade_reason = reason
                        strategy_executed = "batch"
                    else:
                        window_title = win.title
                        focused = self._window_focuser(win.hwnd)
                        if not focused:
                            self._clipboard_writer(steps_compiled.full_clipboard_items)
                            downgrade_reason = (
                                f"Could not bring InoTouchPad window ({win.title!r}) to foreground; "
                                "clipboard is ready for manual Ctrl+V."
                            )
                            strategy_executed = "batch"
                        else:
                            start_idx = 0
                            pasted_widgets = 0
                            aborted_reason: str | None = None
                            seeded_via_tree = False
                            tree_failed = False

                            if paste_scope == "whole_screen":
                                self._clipboard_writer(steps_compiled.whole_screen_seed_items)
                                tree_info = self._paste_whole_screen_tree(
                                    win.hwnd, effective_spec.screen_kind, warnings
                                )
                                if isinstance(tree_info, dict):
                                    debug["tree"] = tree_info
                                if isinstance(tree_info, dict) and not tree_info.get("pasted", False):
                                    self._clipboard_writer(steps_compiled.full_clipboard_items)
                                    downgrade_reason = (
                                        tree_info.get("reason")
                                        or "Whole-screen tree paste failed; clipboard is ready for manual right-click Paste."
                                    )
                                    strategy_executed = "batch"
                                    tree_failed = True
                                else:
                                    # The seed payload creates the screen.  A
                                    # zero-widget screen (screen events only)
                                    # has no widget to count as pasted.
                                    pasted_widgets = 1 if steps_compiled.widgets else 0
                                    start_idx = 1
                                    seeded_via_tree = True
                                    pasted = True
                                    mode_executed = "auto_paste"
                                    strategy_executed = "widget_by_widget"

                            if not tree_failed and start_idx < len(steps_compiled.per_widget_items):
                                click_info = (
                                    self._canvas_clicker(win.hwnd)
                                    if self._canvas_clicker is not None
                                    else None
                                )
                                if isinstance(click_info, dict):
                                    debug["click"] = click_info
                                if isinstance(click_info, dict) and click_info.get("clicked") is False:
                                    if pasted_widgets == 0:
                                        self._clipboard_writer(steps_compiled.full_clipboard_items)
                                        strategy_executed = "batch"
                                    downgrade_reason = (
                                        f"Canvas click point {click_info.get('point')} is covered by window "
                                        f"{click_info.get('root_title_at_point')!r} "
                                        f"(hwnd={click_info.get('root_hwnd_at_point')}); "
                                        "clipboard is ready for manual Ctrl+V."
                                    )
                                else:
                                    mode_executed = "auto_paste"
                                    strategy_executed = "widget_by_widget"
                                    clip_settle = (
                                        min(0.04, step_delay_seconds)
                                        if step_delay_seconds > 0
                                        else 0.0
                                    )
                                    total = len(steps_compiled.per_widget_items)
                                    for idx in range(start_idx, total):
                                        fg = self._foreground_checker()
                                        if fg is not None and int(fg) != int(win.hwnd):
                                            aborted_reason = (
                                                f"Foreground window changed (hwnd={fg} != {win.hwnd}) "
                                                f"before widget {idx + 1}/{total}; stopped safely."
                                            )
                                            warnings.append(aborted_reason)
                                            downgrade_reason = aborted_reason
                                            break
                                        self._emit_status(
                                            "working",
                                            format_widget_step_zh(effective_spec.widgets[idx], idx + 1, total),
                                            effective_spec.project_name or effective_spec.screen_name,
                                            0.2 + 0.7 * ((idx + 1) / max(1, total)),
                                            kind="paste",
                                            project_name=effective_spec.project_name,
                                        )
                                        self._clipboard_writer(steps_compiled.per_widget_items[idx])
                                        if clip_settle > 0:
                                            time.sleep(clip_settle)
                                        self._key_sender(VK_V)
                                        pasted_widgets += 1
                                        pasted = True
                                        if step_delay_seconds > 0:
                                            time.sleep(step_delay_seconds)
                                    if pasted and paste_delay_seconds > 0:
                                        time.sleep(min(paste_delay_seconds, 0.35))

                            debug["steps"] = {
                                "strategy": "widget_by_widget",
                                "total_widgets": len(steps_compiled.per_widget_items),
                                "pasted_widgets": pasted_widgets,
                                "seeded_via_tree": seeded_via_tree,
                                "step_delay_seconds": step_delay_seconds,
                                "aborted_reason": aborted_reason,
                            }

                resolution = steps_compiled.resolution
                widget_blocks = steps_compiled.widgets

            if pasted and capture_screenshot and win is not None:
                self._emit_status(
                    "working",
                    "正在截图验收...",
                    f"{len(widget_blocks)} 个控件",
                    0.9,
                    kind="paste",
                    project_name=effective_spec.project_name,
                )
                if deselect_before_capture and self._canvas_deselector is not None:
                    try:
                        debug["deselect"] = self._canvas_deselector(win.hwnd)
                    except Exception as exc:
                        debug["deselect"] = {"deselected": False, "error": str(exc)}
                ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
                out_path = self.capture_dir / f"apply_{ts}.png"
                try:
                    if self._frame_capturer is not None and before_frame is not None:
                        after_bgra, after_bounds = self._frame_capturer(win.hwnd)
                        after_w = after_bounds[2] - after_bounds[0]
                        after_h = after_bounds[3] - after_bounds[1]
                        png_bytes = encode_bgra_to_png(after_bgra, after_w, after_h)
                        out_path.parent.mkdir(parents=True, exist_ok=True)
                        out_path.write_bytes(png_bytes)
                        screenshot_path = str(out_path)
                        before_bgra, before_bounds = before_frame
                        before_w = before_bounds[2] - before_bounds[0]
                        before_h = before_bounds[3] - before_bounds[1]
                        if (before_w, before_h) == (after_w, after_h):
                            visual_diff = compare_bgra_frames(before_bgra, after_bgra, after_w, after_h)
                        else:
                            visual_diff = {
                                "changed": True,
                                "size_changed": True,
                                "changed_samples": 0,
                                "total_samples": 0,
                                "changed_ratio": 1.0,
                            }
                        debug["visual_diff"] = visual_diff
                        if not visual_diff["changed"]:
                            warnings.append(
                                "No visual change detected on InoTouchPad window after Ctrl+V; "
                                "check canvas focus or screen state."
                            )
                    else:
                        self._screenshot_capturer(win.hwnd, out_path)
                        screenshot_path = str(out_path)
                except Exception as exc:
                    warnings.append(f"Screenshot capture failed: {exc}")

            entry_id = uuid.uuid4().hex[:10]
            assert resolution.manifest is not None
            profile_ver = resolution.manifest.version_id
            self._history.append(
                HistoryEntry(
                    entry_id=entry_id,
                    created_at=datetime.now().isoformat(timespec="seconds"),
                    project_name=effective_spec.project_name or "itpeasy_project",
                    profile_version=profile_ver,
                    widget_count=len(widget_blocks),
                    mode=mode_executed,
                    pasted=pasted,
                    spec_dict=effective_spec.to_dict(),
                    screenshot_path=screenshot_path,
                    paste_scope=paste_scope,
                    paste_strategy=paste_strategy,
                )
            )
            summary_text = summarize_widgets_zh(effective_spec.widgets)
            if pasted:
                vdiff = debug.get("visual_diff")
                diff_note = ""
                if isinstance(vdiff, dict) and vdiff.get("changed"):
                    diff_note = f" · 画面变化 {vdiff.get('changed_ratio', 0.0) * 100:.1f}%"
                self._emit_status(
                    "success",
                    f"已完成粘贴 · {len(widget_blocks)} 个控件{diff_note}",
                    summary_text,
                    1.0,
                    kind="paste",
                    widget_count=len(widget_blocks),
                    project_name=effective_spec.project_name,
                )
            else:
                self._emit_status(
                    "warning" if downgrade_reason else "success",
                    "已写入剪贴板（待手动 Ctrl+V）" if downgrade_reason else f"已写入剪贴板 · {len(widget_blocks)} 个控件",
                    downgrade_reason or summary_text,
                    1.0 if not downgrade_reason else 0.0,
                    kind="paste",
                    widget_count=len(widget_blocks),
                    project_name=effective_spec.project_name,
                )
            return ApplyResult(
                ok=True,
                entry_id=entry_id,
                mode_requested=mode,
                mode_executed=mode_executed,
                clipboard_written=True,
                pasted=pasted,
                profile_version=profile_ver,
                widget_count=len(widget_blocks),
                warnings=warnings,
                downgrade_reason=downgrade_reason,
                screenshot_path=screenshot_path,
                window_title=window_title,
                debug=debug,
                paste_scope=paste_scope,
                strategy_requested=paste_strategy,
                strategy_executed=strategy_executed,
            )
