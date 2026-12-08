"""Project apply plan: seed every screen via the Project Tree, then paste remaining widgets."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import time
from typing import Any

from itpeasy.backend.capabilities import CLIPBOARD_BACKEND, check_capabilities
from itpeasy.backend.clipboard import CompiledScreen, compile_project, compile_screen
from itpeasy.dsl.models import ProjectSpec, ScreenSpec, WidgetSpec
from itpeasy.dsl.validator import iter_widget_actions, validate_project

from .inputs import VK_V
from .models import ProjectApplyResult
from .targets import (
    _call_screen_opener,
    _call_tree_paster,
    _extract_project_name_from_title,
    _first_free_screen_id,
    _group_payload_is_complete,
    _group_payload_warning,
    _project_screen_ids_from_window,
)
from .tree import _parse_screen_entry


class ProjectApplyMixin:
    """``apply_project`` two-phase orchestration (templates -> popups -> sis -> keyboards -> screens)."""

    def apply_project(
        self,
        project: ProjectSpec,
        *,
        mode: str = "auto_paste",
        capture_screenshot: bool = False,
        target_version: str | None = None,
        force_profile: str | None = None,
        paste_delay_seconds: float = 0.5,
    ) -> ProjectApplyResult:
        """Orchestrate a five-kind HMI project (templates, popups, sis, keyboards, screens) in ITP."""
        if mode not in ("auto_paste", "clipboard_only"):
            raise ValueError(f"Unsupported mode={mode!r} (expected 'auto_paste' or 'clipboard_only').")

        with self._lock:
            res = self.registry.resolve(
                target_version or "V1R7C03SPC2",
                force_profile=force_profile,
            )
            if not res.is_usable or res.adapter is None or res.manifest is None:
                raise RuntimeError(res.error or f"No usable profile for version {target_version!r}")
            catalog = (
                res.adapter.load_widget_catalog()
                if hasattr(res.adapter, "load_widget_catalog")
                else {}
            )

            win: WindowInfo | None = None
            downgrade_reason: str | None = None
            window_title: str | None = None
            existing_screens: dict[str, tuple[int, str]] = {}
            existing_popups: dict[str, tuple[int, str]] = {}
            existing_templates: dict[str, tuple[int, str]] = {}
            existing_sis: dict[str, tuple[int, str]] = {}
            existing_keyboards: dict[str, tuple[int, str]] = {}
            max_existing_id = 0
            max_existing_tpl_id = 40000

            effective_project_name = project.project_name.strip()
            if mode == "auto_paste":
                win, reason = self._select_safe_window(project_name=effective_project_name or None)
                if win is None:
                    downgrade_reason = reason
                else:
                    window_title = win.title
                    if not effective_project_name:
                        effective_project_name = _extract_project_name_from_title(win.title) or ""
                    if not self._window_focuser(win.hwnd):
                        downgrade_reason = (
                            f"Could not bring InoTouchPad window ({win.title!r}) to foreground; "
                            "falling back to clipboard_only."
                        )
                        win = None
                    else:
                        try:
                            (
                                existing_screens,
                                existing_popups,
                                existing_templates,
                                existing_sis,
                                existing_keyboards,
                            ) = self._discover_all_targets_unlocked(win)
                            all_std = [
                                sid
                                for sid, _ in (
                                    *existing_screens.values(),
                                    *existing_popups.values(),
                                    *existing_sis.values(),
                                    *existing_keyboards.values(),
                                )
                            ]
                            if all_std:
                                max_existing_id = max(all_std)
                            if existing_templates:
                                max_existing_tpl_id = max(
                                    40000, *(sid for sid, _ in existing_templates.values())
                                )
                        except Exception:
                            existing_screens, existing_popups, existing_templates = {}, {}, {}
                            existing_sis, existing_keyboards = {}, {}

            val = validate_project(
                project,
                manifest=res.manifest,
                catalog=catalog,
                existing_screens={k: True for k in existing_screens} if existing_screens else None,
                existing_popups={k: True for k in existing_popups} if existing_popups else None,
                existing_templates={k: True for k in existing_templates} if existing_templates else None,
                existing_screen_in_screens={k: True for k in existing_sis} if existing_sis else None,
                existing_keyboards={k: True for k in existing_keyboards} if existing_keyboards else None,
            )
            if not val.valid:
                msgs = "; ".join(f"[{e.code}] {e.message}" for e in val.errors)
                raise ValueError(f"ProjectSpec validation failed: {msgs}")

            existing_ids = {
                int(sid)
                for mapping in (
                    existing_screens,
                    existing_popups,
                    existing_templates,
                    existing_sis,
                    existing_keyboards,
                )
                for sid, _ in mapping.values()
            }
            cap_issues = check_capabilities(
                project,
                CLIPBOARD_BACKEND,
                existing_screen_ids=existing_ids,
            )
            cap_errors = [issue for issue in cap_issues if issue.severity == "error"]
            if cap_errors:
                msgs = "; ".join(f"[{e.code}] {e.message}" for e in cap_errors)
                raise ValueError(f"Clipboard backend capability check failed: {msgs}")

            warnings = [w.message for w in val.warnings]
            for issue in cap_issues:
                if issue.severity != "error" and issue.message not in warnings:
                    warnings.append(issue.message)
            if res.warning:
                warnings.insert(0, res.warning)
            grouped_specs = [
                scr
                for scr in (
                    *project.templates,
                    *project.popups,
                    *project.screen_in_screens,
                    *project.keyboards,
                    *project.screens,
                )
                if scr.groups
            ]

            # Auto-paste two-phase orchestration
            # (templates -> popups -> sis -> keyboards -> normal screens)
            if mode == "auto_paste" and win is not None:
                screen_targets: dict[str, tuple[int, str]] = dict(existing_screens)
                popup_targets: dict[str, tuple[int, str]] = dict(existing_popups)
                template_targets: dict[str, tuple[int, str]] = dict(existing_templates)
                sis_targets: dict[str, tuple[int, str]] = dict(existing_sis)
                keyboard_targets: dict[str, tuple[int, str]] = dict(existing_keyboards)
                staged: list[tuple[ScreenSpec, int, str, bool, bool, str, bool]] = []
                handled_group_keys: set[str] = set()
                group_fallback_reasons: dict[str, str] = {}
                next_std_id = max_existing_id + 1
                next_tpl_id = max_existing_tpl_id + 1
                stage1_failed = False
                reserved_ids = _project_screen_ids_from_window(win.title)
                if reserved_ids is None:
                    reserved_ids = {
                        int(sid)
                        for sid, _ in (
                            *existing_screens.values(),
                            *existing_popups.values(),
                            *existing_templates.values(),
                            *existing_sis.values(),
                            *existing_keyboards.values(),
                        )
                    }
                else:
                    reserved_ids |= {
                        int(sid)
                        for sid, _ in (
                            *existing_screens.values(),
                            *existing_popups.values(),
                            *existing_templates.values(),
                            *existing_sis.values(),
                            *existing_keyboards.values(),
                        )
                    }
                next_free_id = _first_free_screen_id(reserved_ids)

                seed_sequence: list[tuple[str, ScreenSpec]] = (
                    [("template", t) for t in project.templates]
                    + [("popup", p) for p in project.popups]
                    + [("screen_in_screen", e) for e in project.screen_in_screens]
                    + [("keyboard", k) for k in project.keyboards]
                    + [("normal", s) for s in project.screens]
                )

                for idx, (kind, scr) in enumerate(seed_sequence):
                    first_has_nav = bool(scr.widgets) and bool(iter_widget_actions(scr.widgets[0]))
                    seed_placeholder = False
                    if scr.widgets and not first_has_nav:
                        seed_widgets = [scr.widgets[0]]
                        seeded_first = True
                    elif scr.widgets:
                        # First widget carries actions/navigation that may target a
                        # screen not created yet, so it cannot be compiled at seed
                        # time. Seed a throwaway placeholder to create the screen
                        # object now; stage 2 clears it before pasting every widget.
                        seed_widgets = [
                            WidgetSpec(
                                type="text",
                                name="__itpeasy_seed__",
                                x=0,
                                y=0,
                                width=10,
                                height=10,
                                text="",
                            )
                        ]
                        seeded_first = False
                        seed_placeholder = True
                    else:
                        # Only screen-level events (Sender=-1): the whole-screen
                        # payload carries an empty Block #1 so the screen object
                        # and its events are created without a fabricated widget.
                        seed_widgets = []
                        seeded_first = False

                    predicted_sid = scr.screen_id
                    if predicted_sid is None and kind != "template":
                        predicted_sid = next_free_id

                    seed_spec = ScreenSpec(
                        widgets=seed_widgets,
                        dsl_version=scr.dsl_version,
                        project_name=effective_project_name or scr.project_name,
                        screen_name=scr.screen_name,
                        bg_color=scr.bg_color,
                        theme=scr.theme,
                        canvas=scr.canvas,
                        screen_key=scr.screen_key,
                        screen_id=scr.screen_id
                        or (next_tpl_id if kind == "template" else predicted_sid),
                        screen_kind=kind,
                        templates=scr.templates if kind == "normal" else [],
                        title_enabled=scr.title_enabled,
                        show_template=scr.show_template,
                        title=scr.title,
                        z_max_value=scr.z_max_value,
                        z_min_value=scr.z_min_value,
                        is_modal=scr.is_modal,
                        screen_animation=scr.screen_animation,
                        i18n_fonts_hex=scr.i18n_fonts_hex,
                        device_canvas=scr.device_canvas,
                        screen_events=list(scr.screen_events),
                    )
                    full_paste = False
                    full_compiled: CompiledScreen | None = None
                    if scr.groups and scr.widgets and self._tree_paster is not None:
                        # The whole-screen payload is the only clipboard shape
                        # that carries native Group rows. Attempt it once with
                        # every widget so a compilable Group screen needs no
                        # stage-2 per-widget paste and cannot duplicate rows.
                        full_spec = replace(
                            seed_spec,
                            widgets=list(scr.widgets),
                            groups=list(scr.groups),
                        )
                        try:
                            full_compiled = compile_screen(
                                full_spec,
                                paste_scope="whole_screen",
                                target_version=res.manifest.version_id,
                                force_profile=force_profile,
                                registry=self.registry,
                                screen_targets=screen_targets,
                                popup_targets=popup_targets,
                                template_targets=template_targets if kind == "normal" else None,
                            )
                        except ValueError as exc:
                            full_compiled = None
                            if "resolve navigation target" in str(exc):
                                reason = "navigation target not created yet"
                            elif "validation failed" in str(exc):
                                reason = "payload validation failed"
                            else:
                                reason = "payload compile failed"
                            group_fallback_reasons[scr.resolved_key] = reason
                        except RuntimeError:
                            full_compiled = None
                            group_fallback_reasons[scr.resolved_key] = "payload compile failed"
                        if full_compiled is not None:
                            if _group_payload_is_complete(
                                res.adapter, full_compiled.clipboard_items, scr.groups
                            ):
                                full_paste = True
                            else:
                                full_compiled = None
                                group_fallback_reasons[scr.resolved_key] = (
                                    "Group rows incomplete in compiled payload"
                                )
                    if full_paste and full_compiled is not None:
                        seed_compiled = full_compiled
                    else:
                        seed_compiled = compile_screen(
                            seed_spec,
                            paste_scope="whole_screen",
                            target_version=res.manifest.version_id,
                            force_profile=force_profile,
                            registry=self.registry,
                            screen_targets=screen_targets,
                            popup_targets=popup_targets,
                            template_targets=template_targets if kind == "normal" else None,
                        )
                    self._clipboard_writer(seed_compiled.clipboard_items)
                    tree_info = (
                        _call_tree_paster(self._tree_paster, win.hwnd, kind)
                        if self._tree_paster is not None
                        else None
                    )
                    if isinstance(tree_info, dict) and not tree_info.get("pasted", False):
                        downgrade_reason = (
                            tree_info.get("reason")
                            or f"Failed to seed {kind} {scr.resolved_key!r} via Project Tree."
                        )
                        if idx == 0:
                            stage1_failed = True
                            break
                        group_warning = _group_payload_warning(
                            grouped_specs,
                            handled_group_keys,
                            group_fallback_reasons,
                            mode="auto_paste",
                        )
                        if group_warning:
                            warnings.append(group_warning)
                        return ProjectApplyResult(
                            ok=False,
                            project_name=effective_project_name or "itpeasy_project",
                            mode_requested=mode,
                            mode_executed="auto_paste",
                            pasted=False,
                            profile_version=res.manifest.version_id,
                            screen_count=len(project.screens),
                            screen_targets={k: [v[0], v[1]] for k, v in screen_targets.items()},
                            template_targets={k: [v[0], v[1]] for k, v in template_targets.items()},
                            popup_targets={k: [v[0], v[1]] for k, v in popup_targets.items()},
                            warnings=warnings,
                            downgrade_reason=downgrade_reason,
                            window_title=window_title,
                        )

                    if full_paste:
                        handled_group_keys.add(scr.resolved_key)

                    real_sid: int | None = None
                    ocr_name: str | None = None
                    if isinstance(tree_info, dict):
                        if tree_info.get("new_screen_id") is not None:
                            real_sid = int(tree_info["new_screen_id"])
                        elif isinstance(tree_info.get("new_screen"), dict):
                            parsed_ns = _parse_screen_entry(tree_info["new_screen"])
                            if parsed_ns.get("screen_id") is not None:
                                real_sid = int(parsed_ns["screen_id"])
                            if parsed_ns.get("name"):
                                ocr_name = str(parsed_ns["name"])
                        if tree_info.get("new_screen_name"):
                            ocr_name = str(tree_info["new_screen_name"])

                    if real_sid is None:
                        if kind == "template":
                            real_sid = scr.screen_id or next_tpl_id
                        else:
                            real_sid = scr.screen_id or next_std_id

                    if kind == "template":
                        next_tpl_id = max(next_tpl_id, int(real_sid) + 1)
                        # Templates share the ScreenList id space; reserve the
                        # real id so the next popup/normal prediction does not
                        # collide with it.
                        reserved_ids.add(int(real_sid))
                    else:
                        next_std_id = max(next_std_id, int(real_sid) + 1)
                    if predicted_sid is not None:
                        reserved_ids.add(int(predicted_sid))
                    reserved_ids.add(int(real_sid))
                    next_free_id = _first_free_screen_id(reserved_ids)

                    real_name = scr.screen_name or ocr_name or f"画面_{real_sid}"
                    pair = (int(real_sid), real_name)
                    target_bucket = {
                        "template": template_targets,
                        "popup": popup_targets,
                        "screen_in_screen": sis_targets,
                        "keyboard": keyboard_targets,
                    }.get(kind, screen_targets)
                    aliases = [
                        scr.resolved_key,
                        scr.screen_name,
                        real_name,
                        str(real_sid),
                        f"{int(real_sid):05d}",
                    ]
                    if ocr_name:
                        aliases.append(ocr_name)
                    for alias in aliases:
                        if alias:
                            target_bucket[alias] = pair
                    staged.append(
                        (
                            scr,
                            int(real_sid),
                            real_name,
                            seeded_first,
                            seed_placeholder,
                            kind,
                            full_paste,
                        )
                    )

                if not stage1_failed:
                    templates_summary: list[dict[str, Any]] = []
                    popups_summary: list[dict[str, Any]] = []
                    sis_summary: list[dict[str, Any]] = []
                    keyboard_summary: list[dict[str, Any]] = []
                    screens_summary: list[dict[str, Any]] = []

                    any_paste_failed = False
                    for scr, real_sid, real_name, seeded_first, seed_placeholder, kind, full_paste in staged:
                        rem_widgets = (
                            []
                            if full_paste
                            else (scr.widgets[1:] if seeded_first else scr.widgets)
                        )
                        pasted_ok = True
                        open_error: str | None = None
                        if rem_widgets:
                            open_res = _call_screen_opener(self._screen_opener, win.hwnd, real_sid, kind)
                            if isinstance(open_res, dict) and open_res.get("ok") is False:
                                time.sleep(0.25)
                                open_res = _call_screen_opener(self._screen_opener, win.hwnd, real_sid, kind)
                            if isinstance(open_res, dict) and open_res.get("ok") is False and real_name:
                                open_res = _call_screen_opener(self._screen_opener, win.hwnd, real_name, kind)

                            if isinstance(open_res, dict) and open_res.get("ok") is False:
                                pasted_ok = False
                                any_paste_failed = True
                                open_error = str(open_res.get("reason") or "Failed to open target screen")
                                warnings.append(
                                    f"Skipped pasting remaining widgets for {kind} {real_sid:05d}:{real_name} "
                                    f"because target screen could not be opened: {open_error}"
                                )
                            else:
                                rem_spec = ScreenSpec(
                                    widgets=rem_widgets,
                                    dsl_version=scr.dsl_version,
                                    project_name=effective_project_name or scr.project_name,
                                    screen_name=scr.screen_name,
                                    bg_color=scr.bg_color,
                                    theme=scr.theme,
                                    canvas=scr.canvas,
                                    screen_key=scr.screen_key,
                                    screen_id=real_sid,
                                    screen_kind=kind,
                                )
                                rem_compiled = compile_screen(
                                    rem_spec,
                                    paste_scope="widgets",
                                    target_version=res.manifest.version_id,
                                    force_profile=force_profile,
                                    registry=self.registry,
                                    screen_targets=screen_targets,
                                    popup_targets=popup_targets,
                                    template_targets=template_targets,
                                )
                                self._clipboard_writer(rem_compiled.clipboard_items)
                                if self._canvas_clicker is not None:
                                    self._canvas_clicker(win.hwnd)
                                if seed_placeholder and self._key_sequence_sender is not None:
                                    # Canvas is focused: select every widget on the
                                    # freshly seeded screen and delete the throwaway
                                    # placeholder so only the real widgets remain.
                                    self._key_sequence_sender(["ctrl+a", "wait:80", "delete"])
                                    time.sleep(0.06)
                                time.sleep(0.06)
                                self._key_sender(VK_V)
                                if paste_delay_seconds > 0:
                                    time.sleep(paste_delay_seconds)
                        elif capture_screenshot and (len(staged) > 1 or full_paste):
                            _call_screen_opener(self._screen_opener, win.hwnd, real_sid, kind)

                        shot_path: str | None = None
                        if capture_screenshot:
                            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
                            out_path = self.capture_dir / f"project_{kind}_{scr.resolved_key}_{ts}.png"
                            try:
                                self._screenshot_capturer(win.hwnd, out_path)
                                shot_path = str(out_path)
                            except Exception as exc:
                                warnings.append(f"Screenshot failed for {scr.resolved_key!r}: {exc}")

                        entry: dict[str, Any] = {
                            "screen_key": scr.resolved_key,
                            "screen_name": real_name,
                            "screen_id": real_sid,
                            "screen_kind": kind,
                            "widget_count": len(scr.widgets),
                            "pasted": pasted_ok,
                            "screenshot_path": shot_path,
                        }
                        if open_error is not None:
                            entry["error"] = open_error
                        if kind == "template":
                            templates_summary.append(entry)
                        elif kind == "popup":
                            popups_summary.append(entry)
                        elif kind == "screen_in_screen":
                            sis_summary.append(entry)
                        elif kind == "keyboard":
                            keyboard_summary.append(entry)
                        else:
                            screens_summary.append(entry)

                    group_warning = _group_payload_warning(
                        grouped_specs,
                        handled_group_keys,
                        group_fallback_reasons,
                        mode="auto_paste",
                    )
                    if group_warning:
                        warnings.append(group_warning)

                    return ProjectApplyResult(
                        ok=not any_paste_failed,
                        project_name=effective_project_name or "itpeasy_project",
                        mode_requested=mode,
                        mode_executed="auto_paste",
                        pasted=not any_paste_failed,
                        profile_version=res.manifest.version_id,
                        screen_count=len(project.screens),
                        screen_targets={k: [v[0], v[1]] for k, v in screen_targets.items()},
                        screens=screens_summary,
                        templates=templates_summary,
                        popups=popups_summary,
                        screen_in_screens=sis_summary,
                        keyboards=keyboard_summary,
                        template_targets={k: [v[0], v[1]] for k, v in template_targets.items()},
                        popup_targets={k: [v[0], v[1]] for k, v in popup_targets.items()},
                        screen_in_screen_targets={k: [v[0], v[1]] for k, v in sis_targets.items()},
                        keyboard_targets={k: [v[0], v[1]] for k, v in keyboard_targets.items()},
                        warnings=warnings,
                        downgrade_reason=(
                            "One or more screens could not be opened for Stage-2 widget paste."
                            if any_paste_failed
                            else None
                        ),
                        window_title=window_title,
                    )

            # Fallback / clipboard_only mode: deterministic preview IDs + write first whole_screen payload
            _, compiled_map = compile_project(
                project,
                target_version=res.manifest.version_id,
                force_profile=force_profile,
                registry=self.registry,
                screen_targets=existing_screens or None,
                popup_targets=existing_popups or None,
                template_targets=existing_templates or None,
                screen_in_screen_targets=existing_sis or None,
                keyboard_targets=existing_keyboards or None,
            )
            first_screen = (
                project.templates[0]
                if project.templates
                else project.popups[0]
                if project.popups
                else project.screen_in_screens[0]
                if project.screen_in_screens
                else project.keyboards[0]
                if project.keyboards
                else project.screens[0]
            )
            first_key = first_screen.resolved_key
            self._clipboard_writer(compiled_map[first_key].clipboard_items)
            group_warning = _group_payload_warning(
                grouped_specs,
                set(),
                {},
                mode="clipboard_only",
            )
            if group_warning:
                warnings.append(group_warning)

            preview_templates: dict[str, list[Any]] = {}
            templates_summary = []
            for idx, tpl in enumerate(project.templates, start=1):
                tid = int(tpl.screen_id or (40000 + idx))
                preview_templates[tpl.resolved_key] = [tid, tpl.screen_name]
                templates_summary.append(
                    {
                        "screen_key": tpl.resolved_key,
                        "screen_name": tpl.screen_name,
                        "screen_id": tid,
                        "screen_kind": "template",
                        "widget_count": len(tpl.widgets),
                        "pasted": False,
                        "screenshot_path": None,
                    }
                )

            preview_popups: dict[str, list[Any]] = {}
            popups_summary = []
            for idx, pop in enumerate(project.popups, start=1):
                pid_num = int(pop.screen_id or idx)
                preview_popups[pop.resolved_key] = [pid_num, pop.screen_name]
                popups_summary.append(
                    {
                        "screen_key": pop.resolved_key,
                        "screen_name": pop.screen_name,
                        "screen_id": pid_num,
                        "screen_kind": "popup",
                        "widget_count": len(pop.widgets),
                        "pasted": False,
                        "screenshot_path": None,
                    }
                )

            preview_sis: dict[str, list[Any]] = {}
            sis_summary = []
            for idx, sis in enumerate(project.screen_in_screens, start=1):
                sid = int(sis.screen_id or idx)
                preview_sis[sis.resolved_key] = [sid, sis.screen_name]
                sis_summary.append(
                    {
                        "screen_key": sis.resolved_key,
                        "screen_name": sis.screen_name,
                        "screen_id": sid,
                        "screen_kind": "screen_in_screen",
                        "widget_count": len(sis.widgets),
                        "pasted": False,
                        "screenshot_path": None,
                    }
                )

            preview_keyboards: dict[str, list[Any]] = {}
            keyboard_summary = []
            for idx, keyboard in enumerate(project.keyboards, start=1):
                kid = int(keyboard.screen_id or idx)
                preview_keyboards[keyboard.resolved_key] = [kid, keyboard.screen_name]
                keyboard_summary.append(
                    {
                        "screen_key": keyboard.resolved_key,
                        "screen_name": keyboard.screen_name,
                        "screen_id": kid,
                        "screen_kind": "keyboard",
                        "widget_count": len(keyboard.widgets),
                        "pasted": False,
                        "screenshot_path": None,
                    }
                )

            preview_targets: dict[str, list[Any]] = {}
            screens_summary = []
            for idx, scr in enumerate(project.screens, start=1):
                sid = int(scr.screen_id or idx)
                preview_targets[scr.resolved_key] = [sid, scr.screen_name]
                screens_summary.append(
                    {
                        "screen_key": scr.resolved_key,
                        "screen_name": scr.screen_name,
                        "screen_id": sid,
                        "screen_kind": "normal",
                        "widget_count": len(scr.widgets),
                        "pasted": False,
                        "screenshot_path": None,
                    }
                )

            return ProjectApplyResult(
                ok=True,
                project_name=effective_project_name or "itpeasy_project",
                mode_requested=mode,
                mode_executed="clipboard_only",
                pasted=False,
                profile_version=res.manifest.version_id,
                screen_count=len(project.screens),
                screen_targets=preview_targets,
                screens=screens_summary,
                templates=templates_summary,
                popups=popups_summary,
                screen_in_screens=sis_summary,
                keyboards=keyboard_summary,
                template_targets=preview_templates,
                popup_targets=preview_popups,
                screen_in_screen_targets=preview_sis,
                keyboard_targets=preview_keyboards,
                warnings=warnings,
                downgrade_reason=downgrade_reason,
                window_title=window_title,
            )
