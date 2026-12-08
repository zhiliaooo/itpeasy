"""Assemble whole-screen payloads and run the screen compilation pipeline.

Screen property arguments, group rows, template resolution and the
widget-by-widget event table assembly live here; public entry points are in
:mod:`.screen`.
"""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.models import ScreenSpec
from itpeasy.dsl.themes import get_theme
from itpeasy.dsl.validator import (
    ValidationIssue,
    ValidationResult,
    validate_screen,
)
from itpeasy.profiles.base import BaseProfileAdapter, ScreenEvent, WidgetBlock
from itpeasy.qt.datastream import WidgetProperty
from itpeasy.version.detector import detect_environment
from itpeasy.version.registry import ProfileRegistry, ProfileResolution

from .actions import _compile_screen_events
from .models import resolve_screen_target
from .widgets import _compile_single_widget, _expand_padded_widget


def _dedupe_screen_refs(
    refs: list[tuple[int, str] | tuple[int, str, int]],
) -> list[tuple[int, str, int]]:
    seen: set[tuple[int, str, int]] = set()
    out: list[tuple[int, str, int]] = []
    for ref in refs:
        if len(ref) == 2:
            sid, sname = ref
            stype = -1
        else:
            sid, sname, stype = ref
        key = (int(sid), str(sname), int(stype))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _build_known_screen_keys(screen_targets: dict[str, tuple[int, str]] | None) -> set[str] | None:
    if screen_targets is None:
        return None
    keys: set[str] = set(screen_targets.keys())
    for sid, sname in screen_targets.values():
        keys.add(str(int(sid)))
        keys.add(f"{int(sid):05d}")
        if sname:
            keys.add(str(sname))
    return keys


def _resolve_template_refs(
    templates: list[str],
    template_targets: dict[str, tuple[int, str]] | None,
) -> list[tuple[int, str]]:
    refs: list[tuple[int, str]] = []
    for tref in templates:
        tid, tname = resolve_screen_target(
            tref,
            None,
            None,
            screen_targets=template_targets,
        )
        refs.append((tid, tname))
    return refs


def _resolve_and_compile_blocks(
    spec: ScreenSpec,
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    pid: int | None = None,
    start_id: int = 20001,
    registry: ProfileRegistry | None = None,
    screen_targets: dict[str, tuple[int, str]] | None = None,
    popup_targets: dict[str, tuple[int, str]] | None = None,
    template_targets: dict[str, tuple[int, str]] | None = None,
    known_screens: set[str] | dict[str, Any] | None = None,
    known_popups: set[str] | dict[str, Any] | None = None,
    known_templates: set[str] | dict[str, Any] | None = None,
) -> tuple[
    ProfileResolution,
    ValidationResult,
    list[WidgetBlock],
    list[list[ScreenEvent]],
    list[list[tuple[int, str, int]]],
    list[ScreenEvent],
    list[tuple[int, str, int]],
    int,
]:
    registry = registry or ProfileRegistry()
    if target_version is None and force_profile is None:
        env = detect_environment(read_live_clipboard=False)
        target_version = env.detected_version
        if pid is None and env.running_processes:
            pid = env.running_processes[0].pid

    res = registry.resolve(target_version, force_profile=force_profile)
    if not res.is_usable or res.adapter is None or res.manifest is None:
        raise RuntimeError(res.error or f"No usable profile for version {target_version!r}")

    if not isinstance(res.adapter, BaseProfileAdapter):
        raise RuntimeError(f"Unsupported adapter type: {type(res.adapter).__name__}")

    catalog = res.adapter.load_widget_catalog()
    effective_known = known_screens if known_screens is not None else _build_known_screen_keys(screen_targets)
    effective_popups = known_popups if known_popups is not None else _build_known_screen_keys(popup_targets)
    effective_templates = (
        known_templates if known_templates is not None else _build_known_screen_keys(template_targets)
    )
    validation = validate_screen(
        spec,
        manifest=res.manifest,
        catalog=catalog,
        known_screens=effective_known,
        known_popups=effective_popups,
        known_templates=effective_templates,
    )
    if not validation.valid:
        msgs = "; ".join(f"[{e.code}] {e.message}" for e in validation.errors)
        raise ValueError(f"ScreenSpec validation failed: {msgs}")

    if spec.screen_id is not None:
        self_screen = (int(spec.screen_id), spec.screen_name)
    elif spec.screen_kind == "popup" and popup_targets:
        self_screen = popup_targets.get(spec.resolved_key) or popup_targets.get(spec.screen_name)
    else:
        self_screen = None

    blocks: list[WidgetBlock] = []
    per_widget_events: list[list[ScreenEvent]] = []
    per_widget_refs: list[list[tuple[int, str, int]]] = []
    next_event_id = 1
    next_item_id = start_id
    for i, w in enumerate(spec.widgets):
        for sub_w in _expand_padded_widget(
            w, index=i + 1, theme_name=spec.theme, catalog=catalog
        ):
            (
                blk,
                w_events,
                w_refs,
                next_event_id,
                w_warnings,
            ) = _compile_single_widget(
                sub_w,
                item_id=next_item_id,
                index=i + 1,
                theme_name=spec.theme,
                catalog=catalog,
                next_event_id=next_event_id,
                screen_targets=screen_targets,
                popup_targets=popup_targets,
                self_screen=self_screen,
            )
            next_item_id += 1
            blocks.append(blk)
            per_widget_events.append(w_events)
            per_widget_refs.append(_dedupe_screen_refs(w_refs))
            validation.warnings.extend(w_warnings)

    screen_events, screen_event_refs, next_event_id, screen_warnings = (
        _compile_screen_events(
            spec.screen_events,
            next_event_id=next_event_id,
            screen_targets=screen_targets,
            popup_targets=popup_targets,
            self_screen=self_screen,
        )
    )
    validation.warnings.extend(screen_warnings)

    return (
        res,
        validation,
        blocks,
        per_widget_events,
        per_widget_refs,
        screen_events,
        screen_event_refs,
        (pid or 10000),
    )


def _is_valid_hex(value: str) -> bool:
    """Return ``True`` when ``value`` is a non-empty, even-length hex string."""
    text = value.strip()
    if not text or len(text) % 2 != 0:
        return False
    try:
        bytes.fromhex(text)
    except ValueError:
        return False
    return True


def _screen_prop_args(spec: ScreenSpec) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Collect whole-screen property kwargs and any skip/warning issues for ``spec``.

    Returns ``(kwargs, warnings)``.  ``kwargs`` feeds
    ``build_whole_screen_clipboard``; ``warnings`` is emitted once per compile
    (not per payload build) so widget-by-widget seeds do not duplicate them.
    """
    warnings: list[ValidationIssue] = []
    kwargs: dict[str, Any] = {}

    # show_template: only an explicit ``False`` is carried (P22 semantics); the
    # adapter itself drops ``True``/``None`` so no warning is needed for them.
    kwargs["show_template"] = spec.show_template

    if spec.is_modal is not None:
        if spec.screen_kind == "popup":
            kwargs["is_modal"] = spec.is_modal
        else:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="SCREEN_IS_MODAL_SKIPPED",
                    widget=spec.screen_name,
                    message=(
                        f"is_modal is popup-only; skipped on {spec.screen_kind!r} "
                        f"screen {spec.screen_name!r}."
                    ),
                )
            )

    if spec.screen_animation is not None:
        kwargs["screen_animation"] = spec.screen_animation

    if spec.z_max_value is not None:
        kwargs["z_max_value"] = spec.z_max_value
    if spec.z_min_value is not None:
        kwargs["z_min_value"] = spec.z_min_value

    if spec.i18n_fonts_hex is not None:
        if _is_valid_hex(spec.i18n_fonts_hex):
            kwargs["i18n_fonts_hex"] = spec.i18n_fonts_hex
        else:
            warnings.append(
                ValidationIssue(
                    severity="warning",
                    code="SCREEN_I18N_FONTS_INVALID_HEX",
                    widget=spec.screen_name,
                    message=(
                        f"i18n_fonts_hex on {spec.screen_name!r} is not valid hex; "
                        "the screen-level i18nFonts was not carried."
                    ),
                )
            )

    # Popup title is carried as the single-language ``screenPropertyData``
    # ``title`` key, matching the project-tree popup copy sample
    # (dumps/p29d_popup_manual).  The sibling ``screenI18n`` item is written
    # with the same refId as the payload screen id; bridge callers predict the
    # id ITP will assign before pasting, otherwise ITP normalises title to
    # null (see Phase 29-d).
    if spec.screen_kind == "popup" and spec.title:
        from xml.sax.saxutils import quoteattr

        ref_id = int(spec.screen_id or 100)
        title_attr = quoteattr(spec.title, {'"': "&quot;"})
        kwargs["popup_title"] = spec.title
        kwargs["screen_i18n"] = (
            '<screenI18n Ver="0.0.1">\n'
            f" <item zh_CN={title_attr} propName=\"title\" refId=\"{ref_id}\" "
            'ClassName="ScreenList" zh_TW="" en_US=""/>\n'
            "</screenI18n>\n"
        ).encode("utf-8")

    return kwargs, warnings


def _build_group_blocks(
    spec: ScreenSpec, blocks: list[WidgetBlock]
) -> list[WidgetBlock]:
    """Build clipboard ``Group`` rows for a whole-screen payload.

    A Group row is not a widget: it carries identity, objectName, childIds and
    the animation section only (no geometry/pos/z).  Children are resolved by
    widget name against the blocks already compiled for this payload, and a
    group is skipped when any child is missing (for example the one-widget
    seed used by widget-by-widget pasting).  Group ids follow the highest
    widget id in the payload, matching the vendor sample where the Group id was
    the largest id and the payload header item id.
    """
    if not spec.groups:
        return []
    name_to_id: dict[str, int] = {}
    for block in blocks:
        if block.class_name == "Group":
            continue
        item_id = block.item_id
        name = block.object_name
        if item_id is not None and name and name not in name_to_id:
            name_to_id[name] = int(item_id)

    next_id = max((block.item_id or 0) for block in blocks) + 1
    group_blocks: list[WidgetBlock] = []
    for group in spec.groups:
        if not group.children:
            continue
        if any(child not in name_to_id for child in group.children):
            continue
        child_ids = "".join(f"{name_to_id[child]}," for child in group.children)
        group_blocks.append(
            WidgetBlock(
                props=[
                    WidgetProperty("className", 10, 0, "Group"),
                    WidgetProperty("section", 10, 0, "AbstractItem"),
                    WidgetProperty("id", 2, 0, next_id),
                    WidgetProperty("objectName", 10, 0, group.name),
                    WidgetProperty("childIds", 10, 0, child_ids),
                    WidgetProperty("controlName", 10, 0, None),
                    WidgetProperty("childRroperty", 12, 0, None),
                    WidgetProperty("section", 10, 0, "WidgetItemAnimation"),
                ]
            )
        )
        next_id += 1
    return group_blocks


def _build_scope_payload(
    adapter: BaseProfileAdapter,
    spec: ScreenSpec,
    blocks: list[WidgetBlock],
    *,
    paste_scope: str,
    pid: int,
    uid: int,
    events: list[ScreenEvent] | None = None,
    screen_refs: list[tuple[int, str, int]] | None = None,
    template_targets: dict[str, tuple[int, str]] | None = None,
) -> list[tuple[str, bytes]]:
    if paste_scope == "whole_screen":
        palette = get_theme(spec.theme)
        canvas_bg = spec.bg_color or palette["bg_canvas"]
        template_refs = _resolve_template_refs(spec.templates, template_targets) if spec.templates else None
        default_sid = 40001 if spec.screen_kind == "template" else 100
        dev_w = spec.device_canvas.width if spec.device_canvas else spec.canvas.width
        dev_h = spec.device_canvas.height if spec.device_canvas else spec.canvas.height
        screen_kwargs, _ = _screen_prop_args(spec)
        payload_blocks = blocks + _build_group_blocks(spec, blocks)
        return adapter.build_whole_screen_clipboard(
            payload_blocks,
            screen_name=spec.screen_name,
            screen_id=int(spec.screen_id or default_sid),
            bg_color=canvas_bg,
            project_name=spec.project_name,
            canvas_width=spec.canvas.width,
            canvas_height=spec.canvas.height,
            pid=pid,
            uid=uid,
            events=events,
            screen_refs=screen_refs,
            screen_kind=spec.screen_kind,
            template_refs=template_refs,
            title_enabled=spec.title_enabled,
            device_width=dev_w,
            device_height=dev_h,
            **screen_kwargs,
        )
    return adapter.build_pure_ui_clipboard(
        blocks,
        project_name=spec.project_name,
        canvas_width=spec.canvas.width,
        canvas_height=spec.canvas.height,
        pid=pid,
        uid=uid,
        events=events,
        screen_refs=screen_refs,
    )
