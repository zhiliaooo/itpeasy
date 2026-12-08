"""Public compilation entry points for screens, widget steps and projects."""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.dsl.validator import ValidationResult, validate_project
from itpeasy.profiles.base import BaseProfileAdapter
from itpeasy.version.registry import ProfileRegistry

from .blocks import (
    _build_known_screen_keys,
    _build_scope_payload,
    _dedupe_screen_refs,
    _resolve_and_compile_blocks,
    _screen_prop_args,
)
from .models import CompiledScreen, CompiledWidgetSteps


def compile_screen(
    spec: ScreenSpec,
    *,
    paste_scope: str = "widgets",
    target_version: str | None = None,
    force_profile: str | None = None,
    pid: int | None = None,
    uid: int = 1000,
    start_id: int = 20001,
    registry: ProfileRegistry | None = None,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    template_targets: dict[str, tuple[int, str]] | None = None,
    known_screens: set[str] | dict[str, Any] | None = None,
    known_popups: set[str] | dict[str, Any] | None = None,
    known_templates: set[str] | dict[str, Any] | None = None,
) -> CompiledScreen:
    """Validate and compile a Canonical ScreenSpec into version-specific ITP clipboard payloads.

    `paste_scope`:
      - `"widgets"`: formats for Ctrl+V inside an open screen canvas (`InoTouchPad/Screen/*`).
        Screen-level events (`Sender=-1`) are deliberately not carried here; they
        belong to the screen object and only whole-screen payloads can recreate it.
      - `"whole_screen"`: formats for right-click Paste in the Project Tree (`InoTouchPad/ScreenTree/copy`
        + `InoTouchPad/ScreenContents/*`), including screen name & canvas `backgroundBrush` color,
        widget events, and screen-level events.
    """
    if paste_scope not in ("widgets", "whole_screen"):
        raise ValueError(f"Unsupported paste_scope={paste_scope!r}")

    (
        res,
        validation,
        blocks,
        per_widget_events,
        per_widget_refs,
        screen_events,
        screen_event_refs,
        resolved_pid,
    ) = _resolve_and_compile_blocks(
        spec,
        target_version=target_version,
        force_profile=force_profile,
        pid=pid,
        start_id=start_id,
        registry=registry,
        screen_targets=screen_targets,
        popup_targets=popup_targets,
        template_targets=template_targets,
        known_screens=known_screens,
        known_popups=known_popups,
        known_templates=known_templates,
    )
    assert isinstance(res.adapter, BaseProfileAdapter)
    if paste_scope == "widgets" and not blocks:
        raise ValueError(
            "paste_scope='widgets' requires at least one widget; screen-level "
            "events can only be carried by whole-screen payloads "
            "(paste_scope='whole_screen')."
        )
    if paste_scope == "whole_screen":
        validation.warnings.extend(_screen_prop_args(spec)[1])
    widget_events = [ev for sub in per_widget_events for ev in sub]
    widget_refs = _dedupe_screen_refs([ref for sub in per_widget_refs for ref in sub])
    all_events = widget_events + screen_events
    all_refs = _dedupe_screen_refs([*widget_refs, *screen_event_refs])
    payload_events = all_events if paste_scope == "whole_screen" else widget_events
    payload_refs = all_refs if paste_scope == "whole_screen" else widget_refs
    clipboard_items = _build_scope_payload(
        res.adapter,
        spec,
        blocks,
        paste_scope=paste_scope,
        pid=resolved_pid,
        uid=uid,
        events=payload_events,
        screen_refs=payload_refs,
        template_targets=template_targets,
    )
    return CompiledScreen(
        resolution=res,
        validation=validation,
        widgets=blocks,
        clipboard_items=clipboard_items,
        events=all_events,
        screen_refs=[(sid, sname) for sid, sname, _ in all_refs],
    )


def compile_widget_steps(
    spec: ScreenSpec,
    *,
    paste_scope: str = "widgets",
    target_version: str | None = None,
    force_profile: str | None = None,
    pid: int | None = None,
    uid: int = 1000,
    start_id: int = 20001,
    registry: ProfileRegistry | None = None,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    template_targets: dict[str, tuple[int, str]] | None = None,
    known_screens: set[str] | dict[str, Any] | None = None,
    known_popups: set[str] | dict[str, Any] | None = None,
    known_templates: set[str] | dict[str, Any] | None = None,
) -> CompiledWidgetSteps:
    """Compile a ScreenSpec into per-widget clipboard payloads plus a whole-screen seed and full batch fallback.

    The whole-screen seed carries the screen-level events so the Project Tree
    paste creates the screen object with its `Sender=-1` events in one step.
    Per-widget payloads (canvas Ctrl+V) never repeat screen-level events.
    """
    if paste_scope not in ("widgets", "whole_screen"):
        raise ValueError(f"Unsupported paste_scope={paste_scope!r}")

    (
        res,
        validation,
        blocks,
        per_widget_events,
        per_widget_refs,
        screen_events,
        screen_event_refs,
        resolved_pid,
    ) = _resolve_and_compile_blocks(
        spec,
        target_version=target_version,
        force_profile=force_profile,
        pid=pid,
        start_id=start_id,
        registry=registry,
        screen_targets=screen_targets,
        popup_targets=popup_targets,
        template_targets=template_targets,
        known_screens=known_screens,
        known_popups=known_popups,
        known_templates=known_templates,
    )
    assert isinstance(res.adapter, BaseProfileAdapter)
    adapter = res.adapter
    if paste_scope == "widgets" and not blocks:
        raise ValueError(
            "paste_scope='widgets' requires at least one widget; screen-level "
            "events can only be carried by whole-screen payloads "
            "(paste_scope='whole_screen')."
        )
    if paste_scope == "whole_screen":
        validation.warnings.extend(_screen_prop_args(spec)[1])

    per_widget_items = [
        adapter.build_pure_ui_clipboard(
            [blk],
            project_name=spec.project_name,
            canvas_width=spec.canvas.width,
            canvas_height=spec.canvas.height,
            pid=resolved_pid,
            uid=uid,
            events=per_widget_events[idx],
            screen_refs=per_widget_refs[idx],
        )
        for idx, blk in enumerate(blocks)
    ]
    seed_events = (
        (per_widget_events[0] if per_widget_events else []) + screen_events
    )
    seed_refs = _dedupe_screen_refs(
        (per_widget_refs[0] if per_widget_refs else []) + screen_event_refs
    )
    whole_screen_seed_items = _build_scope_payload(
        adapter,
        spec,
        blocks[:1],
        paste_scope="whole_screen",
        pid=resolved_pid,
        uid=uid,
        events=seed_events,
        screen_refs=seed_refs,
        template_targets=template_targets,
    )
    widget_events = [ev for sub in per_widget_events for ev in sub]
    widget_refs = _dedupe_screen_refs([ref for sub in per_widget_refs for ref in sub])
    all_events = widget_events + screen_events
    all_refs = _dedupe_screen_refs([*widget_refs, *screen_event_refs])
    full_events = all_events if paste_scope == "whole_screen" else widget_events
    full_refs = all_refs if paste_scope == "whole_screen" else widget_refs
    full_clipboard_items = _build_scope_payload(
        adapter,
        spec,
        blocks,
        paste_scope=paste_scope,
        pid=resolved_pid,
        uid=uid,
        events=full_events,
        screen_refs=full_refs,
        template_targets=template_targets,
    )
    return CompiledWidgetSteps(
        resolution=res,
        validation=validation,
        widgets=blocks,
        whole_screen_seed_items=whole_screen_seed_items,
        per_widget_items=per_widget_items,
        full_clipboard_items=full_clipboard_items,
        events=all_events,
        screen_refs=[(sid, sname) for sid, sname, _ in all_refs],
    )


def compile_project(
    project: ProjectSpec,
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    registry: ProfileRegistry | None = None,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    template_targets: dict[str, tuple[int, str]] | None = None,
    screen_in_screen_targets: dict[str, tuple[int, str]] | None = None,
    keyboard_targets: dict[str, tuple[int, str]] | None = None,
) -> tuple[ValidationResult, dict[str, CompiledScreen]]:
    """Validate a ProjectSpec and compile all five screen kinds as `whole_screen`."""
    registry = registry or ProfileRegistry()
    res = registry.resolve(target_version or "V1R7C03SPC2", force_profile=force_profile)
    if not res.is_usable or res.adapter is None or res.manifest is None:
        raise RuntimeError(res.error or f"No usable profile for version {target_version!r}")
    catalog = res.adapter.load_widget_catalog() if hasattr(res.adapter, "load_widget_catalog") else {}

    ex_screens = _build_known_screen_keys(screen_targets)
    ex_popups = _build_known_screen_keys(popup_targets)
    ex_templates = _build_known_screen_keys(template_targets)
    ex_sis = _build_known_screen_keys(screen_in_screen_targets)
    ex_keyboards = _build_known_screen_keys(keyboard_targets)
    val = validate_project(
        project,
        manifest=res.manifest,
        catalog=catalog,
        existing_screens={k: True for k in ex_screens} if ex_screens else None,
        existing_popups={k: True for k in ex_popups} if ex_popups else None,
        existing_templates={k: True for k in ex_templates} if ex_templates else None,
        existing_screen_in_screens={k: True for k in ex_sis} if ex_sis else None,
        existing_keyboards={k: True for k in ex_keyboards} if ex_keyboards else None,
    )
    if not val.valid:
        msgs = "; ".join(f"[{e.code}] {e.message}" for e in val.errors)
        raise ValueError(f"ProjectSpec validation failed: {msgs}")

    eff_templates: dict[str, tuple[int, str]] = dict(template_targets or {})
    for idx, tpl in enumerate(project.templates, start=1):
        tid = int(tpl.screen_id or (40000 + idx))
        pair = (tid, tpl.screen_name)
        for alias in (tpl.resolved_key, tpl.screen_name, str(tid), f"{tid:05d}"):
            eff_templates.setdefault(alias, pair)

    eff_popups: dict[str, tuple[int, str]] = dict(popup_targets or {})
    for idx, pop in enumerate(project.popups, start=1):
        pid_num = int(pop.screen_id or idx)
        pair = (pid_num, pop.screen_name)
        for alias in (pop.resolved_key, pop.screen_name, str(pid_num), f"{pid_num:05d}"):
            eff_popups.setdefault(alias, pair)

    eff_screens: dict[str, tuple[int, str]] = dict(screen_targets or {})
    for idx, scr in enumerate(project.screens, start=1):
        sid = int(scr.screen_id or idx)
        pair = (sid, scr.screen_name)
        for alias in (scr.resolved_key, scr.screen_name, str(sid), f"{sid:05d}"):
            eff_screens.setdefault(alias, pair)

    eff_sis: dict[str, tuple[int, str]] = dict(screen_in_screen_targets or {})
    for idx, sis in enumerate(project.screen_in_screens, start=1):
        sid = int(sis.screen_id or idx)
        pair = (sid, sis.screen_name)
        for alias in (sis.resolved_key, sis.screen_name, str(sid), f"{sid:05d}"):
            eff_sis.setdefault(alias, pair)

    eff_keyboards: dict[str, tuple[int, str]] = dict(keyboard_targets or {})
    for idx, keyboard in enumerate(project.keyboards, start=1):
        kid = int(keyboard.screen_id or idx)
        pair = (kid, keyboard.screen_name)
        for alias in (keyboard.resolved_key, keyboard.screen_name, str(kid), f"{kid:05d}"):
            eff_keyboards.setdefault(alias, pair)

    known_s = _build_known_screen_keys(eff_screens)
    known_p = _build_known_screen_keys(eff_popups)
    known_t = _build_known_screen_keys(eff_templates)

    compiled_map: dict[str, CompiledScreen] = {}
    for group in (
        project.templates,
        project.popups,
        project.screen_in_screens,
        project.keyboards,
        project.screens,
    ):
        for scr in group:
            compiled_map[scr.resolved_key] = compile_screen(
                scr,
                paste_scope="whole_screen",
                target_version=res.manifest.version_id,
                force_profile=force_profile,
                registry=registry,
                screen_targets=eff_screens,
                popup_targets=eff_popups,
                template_targets=eff_templates,
                known_screens=known_s,
                known_popups=known_p,
                known_templates=known_t,
            )
    return val, compiled_map
