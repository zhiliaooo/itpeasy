"""Deterministic dual-backend execution router (file vs. clipboard with automatic downgrade).

Routing policy:
1. If the target project is ALREADY open in InoTouchPad:
   - Default to the **clipboard** backend (WYSIWYG auto-paste, screenshot verification, Ctrl+Z undo).
   - Exception: if ``intent == "edit_existing_screen"`` (in-place modification of existing widgets,
     which clipboard cannot perform), prefer the **file** backend to emit a modified copy when ready;
     otherwise downgrade to **clipboard** with replacement-screen guidance.
2. If the target project is NOT open in InoTouchPad, or ``intent == "new_project"``:
   - Default to the **file** backend (offline ``.hmiproj`` rebuild, auto-discovering a read-only
     donor ``base_project`` from ``<vendor_dir>/examples/`` when creating a new project).
3. Mandatory fallback:
   - Whenever the **file** backend is selected but its prerequisites are not satisfied (missing
     ``sqlite3.dll``, non-Windows, or no available ``base_project`` for a new project),
     **automatically downgrade to the clipboard backend** with a structured ``downgrade_reason``
     and concrete ``next_steps``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from itpeasy.app.doctor import run_doctor
from itpeasy.backend.capabilities import (
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    check_capabilities,
)
from itpeasy.dsl.models import ProjectSpec, ScreenSpec

VALID_ROUTING_INTENTS: frozenset[str] = frozenset(
    {
        "auto",
        "new_project",
        "new_screens",
        "append_widgets",
        "edit_existing_screen",
        "visual_iterate",
    }
)


def _match_open_window(
    windows: list[dict[str, Any]],
    *,
    project_path: str | None,
    project_name: str | None,
    intent: str,
) -> dict[str, Any] | None:
    """Return the matching open ITP window dict if the target project is currently open."""
    if not windows or intent == "new_project":
        return None

    needles: list[str] = []
    if project_path:
        p = Path(project_path)
        needles.append(str(p).replace("\\", "/").lower())
        needles.append(p.name.lower())
        needles.append(p.stem.lower())
    if project_name and project_name.strip():
        needles.append(project_name.strip().lower())

    if not needles:
        return windows[0]

    for win in windows:
        title = str(win.get("title") or "").replace("\\", "/").lower()
        if any(needle and needle in title for needle in needles):
            return win
    return None


def _build_spec_for_capability_check(raw_spec: dict[str, Any] | None) -> ProjectSpec | None:
    if not isinstance(raw_spec, dict):
        return None
    if any(
        k in raw_spec
        for k in ("screens", "templates", "popups", "screen_in_screens", "keyboards")
    ):
        return ProjectSpec.from_dict(raw_spec)
    if "widgets" in raw_spec or "screen_name" in raw_spec:
        return ProjectSpec(screens=[ScreenSpec.from_dict(raw_spec)])
    return None


def plan_execution_backend(
    *,
    intent: str = "auto",
    project_path: str | None = None,
    project_name: str | None = None,
    base_project: str | None = None,
    spec: dict[str, Any] | None = None,
    doctor_report: dict[str, Any] | None = None,
    open_windows: list[dict[str, Any]] | None = None,
    auto_paste_ready: bool | None = None,
) -> dict[str, Any]:
    """Deterministically choose between ``file`` and ``clipboard`` backends with safe fallback."""
    norm_intent = (intent or "auto").strip().lower()
    if norm_intent not in VALID_ROUTING_INTENTS:
        raise ValueError(
            f"Unknown intent {intent!r}; expected one of: {', '.join(sorted(VALID_ROUTING_INTENTS))}"
        )

    doc = doctor_report if doctor_report is not None else run_doctor(probe_bridge=True)
    fb = doc.get("file_backend") or {}
    db = doc.get("desktop_bridge") or {}

    if open_windows is None:
        try:
            from itpeasy.runtime.window import find_itp_windows

            windows = [w.to_dict() for w in find_itp_windows()]
        except Exception:
            windows = []
    else:
        windows = list(open_windows)

    matched_win = _match_open_window(
        windows,
        project_path=project_path,
        project_name=project_name,
        intent=norm_intent,
    )
    project_is_open = matched_win is not None

    if auto_paste_ready is None:
        if matched_win is not None:
            can_auto_paste = bool(
                matched_win.get("can_control") and not matched_win.get("has_modal_dialog")
            )
        elif windows:
            can_auto_paste = bool(
                windows[0].get("can_control") and not windows[0].get("has_modal_dialog")
            )
        else:
            can_auto_paste = bool(db.get("uiaccess_installed") or db.get("running"))
    else:
        can_auto_paste = bool(auto_paste_ready)

    file_ready = bool(fb.get("ready"))
    file_issues = list(fb.get("issues") or [])
    effective_base = base_project or fb.get("default_base_project")
    needs_base = (norm_intent == "new_project") or (not project_path)

    # UIPI diagnostics are built by the runtime helper so routing, focus, and
    # paste all describe the same remediation steps (no auto-launch here).
    uipi_guidance: dict[str, Any] | None = None
    guidance_window = matched_win if matched_win is not None else (windows[0] if windows else None)
    if guidance_window is not None and not bool(guidance_window.get("can_control", True)):
        from itpeasy.runtime.launcher import uipi_recovery_guidance

        uipi_guidance = uipi_recovery_guidance(guidance_window, project_path=project_path)

    file_blockers = list(file_issues)
    if needs_base and not effective_base:
        file_blockers.append(
            "No base_project .hmiproj provided and no official sample .hmiproj found under <vendor_dir>/examples/."
        )
    file_usable = file_ready and (not needs_base or bool(effective_base))

    recommended = "clipboard"
    preferred = "clipboard"
    downgraded_from: str | None = None
    downgrade_reason: str | None = None
    reasons: list[str] = []
    next_steps: list[str] = []

    if project_is_open and norm_intent != "new_project":
        if norm_intent == "edit_existing_screen":
            preferred = "file"
            if file_usable and project_path:
                recommended = "file"
                reasons.append(
                    "Target project is open, but in-place editing of existing widgets is not supported by the clipboard backend; using file backend to produce a safe modified copy."
                )
                next_steps.append(
                    "Run itp_hmiproj_export -> edit DSL -> itp_hmiproj_rebuild to a new output directory, then ask the user to open the rebuilt copy in InoTouchPad."
                )
            else:
                recommended = "clipboard"
                downgraded_from = "file"
                missing = list(file_blockers)
                if not project_path:
                    missing.append("On-disk project_path (.hmiproj) was not supplied.")
                downgrade_reason = "; ".join(missing) or "File backend prerequisites not met."
                reasons.append(
                    "In-place widget editing normally requires the file backend, but file prerequisites are missing; downgraded to clipboard backend."
                )
                next_steps.append(
                    "Use itp_apply_screen(paste_scope='whole_screen') to create a new replacement screen in the open ITP project, or ensure InoTouchPad is installed and provide project_path to edit via file backend."
                )
        else:
            preferred = "clipboard"
            recommended = "clipboard"
            reasons.append(
                f"Target project is already open in InoTouchPad ({matched_win.get('title')!r}); using clipboard backend for immediate WYSIWYG paste and visual verification."
            )
    else:
        preferred = "file"
        if file_usable:
            recommended = "file"
            if norm_intent == "new_project":
                reasons.append(
                    "New project requested; defaulting to offline .hmiproj file backend."
                )
                if not base_project and effective_base:
                    reasons.append(
                        f"Auto-discovered read-only donor base_project: {effective_base}"
                    )
            else:
                reasons.append(
                    "Target project is not open in InoTouchPad; defaulting to offline .hmiproj file backend."
                )
            next_steps.append(
                "Use itp_hmiproj_export (if editing existing) -> itp_validate_project(backend='file') -> itp_hmiproj_rebuild to a new output directory."
            )
            next_steps.append(
                "Remind the user to open the rebuilt .hmiproj copy in InoTouchPad and save/build before simulation or HMI download."
            )
        else:
            recommended = "clipboard"
            downgraded_from = "file"
            downgrade_reason = "; ".join(file_blockers) or "File backend is not ready."
            reasons.append(
                "File backend is preferred for closed/new projects, but its prerequisites are not satisfied; automatically downgraded to clipboard backend."
            )
            if not windows:
                next_steps.append(
                    "Ask the user to open (or create) the target project in InoTouchPad, then apply via itp_apply_screen / itp_apply_project."
                )
            else:
                next_steps.append(
                    "Apply directly to the open InoTouchPad window via itp_apply_screen / itp_apply_project."
                )

    clipboard_mode: str | None = None
    if recommended == "clipboard":
        if can_auto_paste and windows:
            clipboard_mode = "auto_paste"
            next_steps.append(
                "Call itp_validate_screen / itp_validate_project(backend='clipboard'), then itp_apply_screen / itp_apply_project with mode='auto_paste' and capture_screenshot=true."
            )
        else:
            clipboard_mode = "clipboard_only"
            if not windows:
                next_steps.append(
                    "No open InoTouchPad window detected yet; use mode='clipboard_only' (user presses Ctrl+V after opening ITP) or ask user to open ITP first."
                )
            elif uipi_guidance is not None:
                notes = "; ".join(
                    str(rec.get("note") or "")
                    for rec in uipi_guidance.get("recommendations") or []
                )
                next_steps.append(
                    "Auto-paste is blocked by a UIPI privilege mismatch; use mode='clipboard_only' so the user can press Ctrl+V, or: "
                    f"{notes}."
                )
            else:
                next_steps.append(
                    "Auto-paste is not ready (UIPI or modal dialog); use mode='clipboard_only' so the user can press Ctrl+V in InoTouchPad (or run `itpeasy bridge install`)."
                )

    chosen_caps = FILE_BACKEND if recommended == "file" else CLIPBOARD_BACKEND
    cap_issues: list[dict[str, Any]] = []
    parsed_spec = _build_spec_for_capability_check(spec)
    if parsed_spec is not None:
        cap_issues = [issue.to_dict() for issue in check_capabilities(parsed_spec, chosen_caps)]

    return {
        "ok": True,
        "intent": norm_intent,
        "preferred_backend": preferred,
        "recommended_backend": recommended,
        "downgraded_from": downgraded_from,
        "downgrade_reason": downgrade_reason,
        "clipboard_mode": clipboard_mode,
        "project_is_open": project_is_open,
        "matched_window": matched_win,
        "file_backend_ready": file_ready,
        "default_base_project": effective_base,
        "auto_paste_ready": can_auto_paste,
        "uipi_guidance": uipi_guidance,
        "reasons": reasons,
        "next_steps": next_steps,
        "capability_issues": cap_issues,
    }


__all__ = ["VALID_ROUTING_INTENTS", "plan_execution_backend"]
