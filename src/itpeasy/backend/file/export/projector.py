"""Projector mixin: native rows into DSL widgets, events and screens."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from itpeasy import DSL_SCHEMA_VERSION
from itpeasy.dsl.models import ActionSpec, CanvasSpec, ScreenSpec, WidgetSpec
from itpeasy.qt.datastream import (
    QBrushValue,
    QColorValue,
    WidgetProperty,
    encode_property_stream,
)

from ..models import ScreenKind
from ..project import HmiprojProject, HmiprojProjectError, parse_group_child_ids
from ..serialize import BUILTIN_NAV_PARAM
from .geometry import extract_widget_geometry
from .mapping import SLOT_TO_ACTION, _group_event_rows, map_function_row, parse_screen_ref_args
from .models import ExportIssue, MappedEventRow, WidgetGeometry
from .variants import _json_value


#: Envelope/preamble property keys shared by every widget stream.  They are
#: produced by the compiler (or ITP itself), carry no user-facing value, and
#: are excluded from ``WidgetSpec.extra``.  ``geometry``/``pos``/``rect``/
#: ``line`` are consumed by the geometry recovery instead.
ENVELOPE_PROPERTY_KEYS = frozenset(
    {
        "className",
        "section",
        "id",
        "objectName",
        "transform",
        "sceneBoundingRect",
        "zValue",
        "childIds",
        "geometry",
        "pos",
        "rect",
        "line",
    }
)


class _ProjectorMixin:
    """Build DSL specs from continued native rows."""

    def _dsl_version(self) -> str:
        return DSL_SCHEMA_VERSION

    def _build_provenance(
        self, path: Path, mode: str, provenance_screens: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Assemble the side-car provenance payload for one export run."""

        return {
            "version": 1,
            "mode": mode,
            "source_project": str(path),
            "screens": provenance_screens,
        }

    def _resolve_start_screen(
        self,
        meta: dict[str, Any],
        names_by_id: dict[int, str],
        exported_ids: set[int],
        issues: list[ExportIssue],
    ) -> str | None:
        start_id = meta.get("start_screen_id")
        if start_id is None:
            return None
        if start_id in exported_ids:
            return names_by_id.get(start_id) or str(start_id)
        issues.append(
            ExportIssue(
                code="START_SCREEN_SKIPPED",
                screen_list_id=int(start_id),
                widget=None,
                message=(
                    f"start_screen Id={start_id} is not part of the exported set; "
                    "ProjectSpec.start_screen left empty"
                ),
            )
        )
        return None

    def _export_screen_obj(
        self,
        project: HmiprojProject,
        record: ScreenRecord,
        *,
        project_meta: dict[str, Any],
        names_by_id: dict[int, str],
        skipped_widgets: list[dict[str, Any]],
        unmapped_events: list[dict[str, Any]],
        dropped_props: Counter[str],
        issues: list[ExportIssue],
        widgets_by_row: dict[int, dict[str, Any]],
        provenance_entry: dict[str, Any] | None = None, row_names: dict[int, str] | None = None,
    ) -> ScreenSpec:
        """Build one screen; events are attached later, then to_dict serialises."""

        list_props = project.screen_properties(record.screen_list_id)
        if (
            record.kind in (ScreenKind.POPUP, ScreenKind.TEMPLATE)
            and int(record.widget_count) == 1
        ):
            # ``screen_properties`` merges a popup/template's single Screen row
            # (system alarm-popup shape), but a user popup with exactly one
            # widget is indistinguishable from that.  Read the raw ScreenList
            # stream so widget properties (notably a widget-level i18nFonts)
            # never masquerade as screen-level carriers.  Test doubles without
            # the raw reader keep the merged view.
            raw_reader = getattr(project, "screen_list_properties", None)
            if raw_reader is not None:
                list_props = raw_reader(record.screen_list_id)
        canvas = self._screen_canvas(
            record, list_props, project_meta.get("canvas") or {"width": 1024.0, "height": 768.0}
        )

        bg_color: str | None = None
        title_enabled: bool | None = None
        show_template: bool | None = None
        popup_title: str | None = None
        z_max_value: float | None = None
        z_min_value: float | None = None
        is_modal: bool | None = None
        screen_animation: int | None = None
        i18n_fonts_hex: str | None = None
        template_refs: list[str] = []
        is_popup = record.kind == ScreenKind.POPUP
        for prop in list_props:
            if prop.key == "backgroundBrush" and isinstance(prop.value, QBrushValue):
                bg_color = prop.value.color.to_hex_rgba()
            elif prop.key == "backgroundBrush" and isinstance(prop.value, QColorValue):
                # screen_in_screen uses a bare QColor (qtype 67), not a QBrush.
                bg_color = prop.value.to_hex_rgba()
            elif prop.key == "isTitleEnabled" and isinstance(prop.value, bool):
                title_enabled = prop.value
            elif prop.key == "templateIds":
                template_refs = self._template_names(prop.value, names_by_id, record, issues)
            elif prop.key == "sceneRect":
                # Consumed by _screen_canvas; no separate carrier needed.
                continue
            elif prop.key == "showTemplate":
                # Only an explicit ``False`` needs a carrier: ``True`` and a
                # missing key both mean "show" in ITP (P18), so they stay
                # ``None`` and a rebuild writes nothing for them.
                if isinstance(prop.value, bool):
                    if prop.value is False:
                        show_template = False
                    continue
                dropped_props[prop.key] += 1
                issues.append(
                    ExportIssue(
                        code="UNSUPPORTED_SHOW_TEMPLATE_VALUE",
                        screen_list_id=record.screen_list_id,
                        widget=None,
                        message=(
                            f"screen {record.name!r}: showTemplate value "
                            f"{prop.value!r} ({type(prop.value).__name__}) is not a "
                            "bool; kept the original row value and dropped it from "
                            "the DSL export"
                        ),
                    )
                )
            elif prop.key == "title" and is_popup:
                # The popup title defaults to the screen name; only a different
                # string needs a carrier.  Non-string values cannot be guessed.
                if prop.value is None:
                    continue
                if isinstance(prop.value, str):
                    if prop.value != record.name:
                        popup_title = prop.value
                    continue
                dropped_props[prop.key] += 1
                issues.append(
                    ExportIssue(
                        code="UNSUPPORTED_POPUP_TITLE_VALUE",
                        screen_list_id=record.screen_list_id,
                        widget=None,
                        message=(
                            f"screen {record.name!r}: popup title value "
                            f"{prop.value!r} ({type(prop.value).__name__}) is not a "
                            "string; kept the original row value and dropped it "
                            "from the DSL export"
                        ),
                    )
                )
            elif prop.key == "zMaxValue":
                if isinstance(prop.value, bool) or not isinstance(
                    prop.value, (int, float)
                ):
                    dropped_props[prop.key] += 1
                    issues.append(
                        ExportIssue(
                            code="UNSUPPORTED_SCREEN_Z_BOUND_VALUE",
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r}: zMaxValue value "
                                f"{prop.value!r} ({type(prop.value).__name__}) is "
                                "not a number; kept the original row value and "
                                "dropped it from the DSL export"
                            ),
                        )
                    )
                else:
                    z_max_value = float(prop.value)
            elif prop.key == "zMinValue":
                if isinstance(prop.value, bool) or not isinstance(
                    prop.value, (int, float)
                ):
                    dropped_props[prop.key] += 1
                    issues.append(
                        ExportIssue(
                            code="UNSUPPORTED_SCREEN_Z_BOUND_VALUE",
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r}: zMinValue value "
                                f"{prop.value!r} ({type(prop.value).__name__}) is "
                                "not a number; kept the original row value and "
                                "dropped it from the DSL export"
                            ),
                        )
                    )
                else:
                    z_min_value = float(prop.value)
            elif prop.key == "isModal":
                # Popup-only: normal/template streams never carry it, so a
                # non-popup occurrence stays in the dropped accounting exactly
                # as before this carrier existed.
                if is_popup and isinstance(prop.value, bool):
                    is_modal = prop.value
                elif is_popup:
                    dropped_props[prop.key] += 1
                    issues.append(
                        ExportIssue(
                            code="UNSUPPORTED_IS_MODAL_VALUE",
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r}: isModal value "
                                f"{prop.value!r} ({type(prop.value).__name__}) is "
                                "not a bool; kept the original row value and "
                                "dropped it from the DSL export"
                            ),
                        )
                    )
                else:
                    dropped_props[prop.key] += 1
            elif prop.key == "ScreenAnimation":
                if isinstance(prop.value, bool) or not isinstance(prop.value, int):
                    dropped_props[prop.key] += 1
                    issues.append(
                        ExportIssue(
                            code="UNSUPPORTED_SCREEN_ANIMATION_VALUE",
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r}: ScreenAnimation value "
                                f"{prop.value!r} ({type(prop.value).__name__}) is "
                                "not an int; kept the original row value and "
                                "dropped it from the DSL export"
                            ),
                        )
                    )
                else:
                    screen_animation = int(prop.value)
            elif prop.key == "i18nFonts":
                # Raw QByteArray (QMap<QString, QFont>); carried as hex so the
                # opaque payload round-trips byte-for-byte.
                if isinstance(prop.value, bytes):
                    i18n_fonts_hex = prop.value.hex()
                else:
                    dropped_props[prop.key] += 1
                    issues.append(
                        ExportIssue(
                            code="UNSUPPORTED_I18N_FONTS_VALUE",
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r}: i18nFonts value "
                                f"({type(prop.value).__name__}) is not a byte "
                                "array; kept the original row value and dropped "
                                "it from the DSL export"
                            ),
                        )
                    )
            else:
                # isTransparent and unobserved native keys stay dropped: no
                # sample carries them at screen level, and guessing a carrier
                # would invent semantics.  (alarmClasses/autoDisplay and the
                # popup Screen.Data tail are widget properties of the single
                # AlarmView row, already carried through WidgetSpec.extra.)
                dropped_props[prop.key] += 1

        widgets: list[WidgetSpec] = []
        occurrence_counter: Counter[str] = Counter()
        for row_id, class_name, props in project.widget_properties(record.screen_list_id):
            if class_name == "Group":
                if provenance_entry is None:
                    skipped_widgets.append(
                        {
                            "screen_list_id": record.screen_list_id,
                            "row_id": row_id,
                            "class_name": class_name,
                            "code": "GROUP_REQUIRES_PROVENANCE",
                        }
                    )
                    issues.append(
                        ExportIssue(
                            code="GROUP_REQUIRES_PROVENANCE",
                            screen_list_id=record.screen_list_id,
                            widget=self._widget_label(props, row_id, project, row_names),
                            message=(
                                f"Group row {row_id} needs the provenance side-car "
                                "to be restored; skipped without it"
                            ),
                        )
                    )
                    continue
                child_prop = next(
                    (prop for prop in props if prop.key == "childIds"), None
                )
                parse_error: str | None = None
                try:
                    child_ids = parse_group_child_ids(
                        child_prop.value if child_prop is not None else None
                    )
                except HmiprojProjectError as exc:
                    child_ids = []
                    parse_error = str(exc)
                    issues.append(
                        ExportIssue(
                            code="GROUP_CHILD_IDS_UNPARSED",
                            screen_list_id=record.screen_list_id,
                            widget=self._widget_label(props, row_id, project, row_names),
                            message=(
                                f"Group row {row_id}: {exc}; child relationships "
                                "are not recorded"
                            ),
                        )
                    )
                group_entry: dict[str, Any] = {
                    "role": "group",
                    "source_screen_row_id": row_id,
                    "source_name": self._screen_row_name(project, row_id, row_names),
                    "child_ids": child_ids,
                    "property_keys": [prop.key for prop in props],
                    "data_len": len(
                        encode_property_stream(props, qt_major=self.qt_major)
                    ),
                }
                if parse_error is not None:
                    group_entry["parse_error"] = parse_error
                provenance_entry["groups"].append(group_entry)
                continue
            label = self._widget_label(props, row_id, project, row_names)
            kind = self.class_kind.get(class_name or "")
            if kind is None:
                skipped_widgets.append(
                    {
                        "screen_list_id": record.screen_list_id,
                        "row_id": row_id,
                        "class_name": class_name,
                        "code": "UNMAPPED_WIDGET_CLASS",
                    }
                )
                issues.append(
                    ExportIssue(
                        code="UNMAPPED_WIDGET_CLASS",
                        screen_list_id=record.screen_list_id,
                        widget=label,
                        message=(
                            f"native class {class_name!r} (row {row_id}) has no DSL kind; "
                            "widget skipped"
                        ),
                    )
                )
                continue
            label = self._dedupe_widget_name(label, widgets)
            widget, geom_issues = self._build_widget(
                row_id,
                class_name or "",
                kind,
                label,
                props,
                record.screen_list_id,
            )
            widgets.append(widget)
            widgets_by_row[row_id] = {
                "widget": widget,
                "screen_list_id": record.screen_list_id,
                "class_name": class_name,
                "builtin_nav": self._bit_button_nav_target(props),
            }
            if provenance_entry is not None:
                occurrence_counter[class_name or ""] += 1
                provenance_entry["widgets"].append(
                    {
                        "widget_index": len(widgets) - 1,
                        "widget_name": label,
                        "source_screen_row_id": row_id,
                        "class_name": class_name,
                        "occurrence": occurrence_counter[class_name or ""],
                    }
                )
            issues.extend(geom_issues)

        screen = ScreenSpec(
            widgets=widgets,
            dsl_version=self._dsl_version(),
            project_name=project_meta.get("project_name", ""),
            screen_name=record.name,
            bg_color=bg_color,
            theme="industrial_light_blue",
            canvas=CanvasSpec(width=float(canvas["width"]), height=float(canvas["height"])),
            screen_id=record.screen_list_id,
            screen_kind=str(ScreenKind(record.kind)),
            templates=template_refs,
            title_enabled=True if title_enabled is None else title_enabled,
            show_template=show_template,
            title=popup_title,
            z_max_value=z_max_value,
            z_min_value=z_min_value,
            is_modal=is_modal,
            screen_animation=screen_animation,
            i18n_fonts_hex=i18n_fonts_hex,
        )
        return screen

    def _build_widget(
        self,
        row_id: int,
        class_name: str,
        kind: str,
        label: str,
        props: list[WidgetProperty],
        screen_list_id: int,
    ) -> tuple["WidgetSpec", list[ExportIssue]]:
        from itpeasy.dsl.models import WidgetSpec

        issues: list[ExportIssue] = []
        geometry, reason = extract_widget_geometry(props)
        if geometry is None:
            issues.append(
                ExportIssue(
                    code="GEOMETRY_MISSING",
                    screen_list_id=screen_list_id,
                    widget=label,
                    message=f"widget {label!r} geometry unavailable ({reason}); defaults to 0",
                )
            )
            geometry = WidgetGeometry(x=0.0, y=0.0, width=None, height=None)

        text: str | None = None
        tag_id = -1
        extra: dict[str, Any] = {}
        for prop in props:
            if prop.key in ENVELOPE_PROPERTY_KEYS or prop.value is None:
                # Envelope keys belong to the compiler preamble; NULL payloads
                # (unset QStrings) would fail the DSL schema type check.
                continue
            if prop.key == "text" and isinstance(prop.value, str):
                text = prop.value
                continue
            if prop.key == "tagId":
                try:
                    tag_id = int(prop.value)
                except (TypeError, ValueError):
                    extra[prop.key] = _json_value(
                        prop.value, qtype=prop.qtype, is_null=prop.is_null
                    )
                continue
            extra[prop.key] = _json_value(
                prop.value, qtype=prop.qtype, is_null=prop.is_null
            )

        widget = WidgetSpec(
            type=kind,
            x=round(float(geometry.x)),
            y=round(float(geometry.y)),
            width=round(float(geometry.width)) if geometry.width is not None else None,
            height=round(float(geometry.height)) if geometry.height is not None else None,
            x2=round(float(geometry.x2)) if geometry.x2 is not None else None,
            y2=round(float(geometry.y2)) if geometry.y2 is not None else None,
            name=label,
            text=text,
            tag_id=tag_id,
            extra=extra,
        )
        return widget, issues

    def _attach_events(
        self,
        path: Path,
        project: HmiprojProject,
        *,
        exported_ids: set[int] | None,
        exported_screen_ids: set[int] | None = None,
        screens_by_id: dict[int, ScreenSpec] | None = None,
        names_by_id: dict[int, str],
        widgets_by_row: dict[int, dict[str, Any]],
        unmapped_events: list[dict[str, Any]],
        issues: list[ExportIssue],
        script_names: set[str] | None = None,
    ) -> None:
        """Map ``function`` rows (and BitButton built-ins) onto DSL events.

        Widget rows land on ``widget.events`` and ``Sender=-1`` rows land on
        the owning screen's ``screen_events``.  Every *exported* screen is
        inspected — including zero-widget screens — so screen-level rows can no
        longer disappear from the report when a screen has no exported widget.
        Rows the five-action projection cannot represent survive as semantic
        script/variable actions when their shape is verified, or as ``native``
        actions carrying their exact slot/args/signal text otherwise.
        """

        events_by_table: dict[int, list[dict[str, Any]]] = {}
        for row in self._read_function_rows(path):
            events_by_table.setdefault(row["table_id"], []).append(row)

        for row_id, entry in widgets_by_row.items():
            widget = entry["widget"]
            screen_list_id = entry["screen_list_id"]
            pending: list[MappedEventRow] = []
            builtin_target = entry.get("builtin_nav")
            builtin_exported = False
            if builtin_target is not None:
                target_name = names_by_id.get(builtin_target)
                if target_name and (exported_ids is None or builtin_target in exported_ids):
                    pending.append(
                        MappedEventRow(
                            trigger="press",
                            signal=None,
                            action=ActionSpec(
                                type="navigate",
                                target_screen=target_name,
                                screen_id=builtin_target,
                                screen_name=target_name,
                                params={BUILTIN_NAV_PARAM: True},
                            ),
                        )
                    )
                    builtin_exported = True
                else:
                    self._record_unmapped(
                        unmapped_events,
                        issues,
                        function_id="builtin",
                        row=None,
                        screen_list_id=screen_list_id,
                        widget=widget.name,
                        code="NAV_TARGET_MISSING",
                        message=(
                            f"BitButton built-in target ScreenList.Id={builtin_target} "
                            "is not part of the exported set"
                        ),
                    )

            for row in events_by_table.get(screen_list_id, []):
                if row["sender"] != row_id:
                    continue
                if builtin_exported and self._is_duplicate_builtin_row(
                    row, builtin_target
                ):
                    # The built-in switch is the single carrier; the same
                    # navigation additionally stored as a function row (the
                    # pre-fix rebuild wrote both) is projected once.
                    self._record_unmapped(
                        unmapped_events,
                        issues,
                        function_id=row["id"],
                        row=row,
                        screen_list_id=screen_list_id,
                        widget=widget.name,
                        code="DUPLICATE_BUILTIN_EVENT",
                        message=(
                            "BitButton built-in navigation is also stored as a "
                            f"pressed() ActivateScreen row (target "
                            f"ScreenList.Id={builtin_target}); exported once via "
                            "the built-in carrier"
                        ),
                    )
                    continue
                mapped = map_function_row(
                    row,
                    names_by_id=names_by_id,
                    exported_ids=exported_ids,
                    script_names=script_names,
                )
                if mapped.code is not None:
                    self._record_unmapped(
                        unmapped_events,
                        issues,
                        function_id=row["id"],
                        row=row,
                        screen_list_id=screen_list_id,
                        widget=widget.name,
                        code=mapped.code,
                        message=(
                            f"target {mapped.target_name!r} "
                            f"(ScreenList.Id={mapped.target_id}) is not part of "
                            "the exported set"
                        ),
                    )
                    continue
                if mapped.action is not None:
                    pending.append(mapped)

            widget.events = _group_event_rows(pending)

        # Screen-level (-1) and orphan events on every exported screen, even
        # when that screen exported zero widgets.
        screen_ids = (
            set(exported_screen_ids)
            if exported_screen_ids is not None
            else set(exported_ids or ())
        )
        screens = screens_by_id or {}
        for table_id in sorted(screen_ids):
            screen = screens.get(table_id)
            if screen is None:
                continue
            known_rows = {
                candidate
                for candidate, entry in widgets_by_row.items()
                if entry["screen_list_id"] == table_id
            }
            pending = []
            for row in events_by_table.get(table_id, []):
                if row["sender"] == -1:
                    mapped = map_function_row(
                        row,
                        names_by_id=names_by_id,
                        exported_ids=exported_ids,
                        script_names=script_names,
                    )
                    if mapped.code is not None:
                        self._record_unmapped(
                            unmapped_events,
                            issues,
                            function_id=row["id"],
                            row=row,
                            screen_list_id=table_id,
                            widget=None,
                            code=mapped.code,
                            message=(
                                f"screen-level target {mapped.target_name!r} "
                                f"(ScreenList.Id={mapped.target_id}) is not part "
                                "of the exported set"
                            ),
                        )
                        continue
                    if mapped.action is not None:
                        pending.append(mapped)
                elif row["sender"] not in known_rows:
                    self._record_unmapped(
                        unmapped_events,
                        issues,
                        function_id=row["id"],
                        row=row,
                        screen_list_id=table_id,
                        widget=None,
                        code="ORPHAN_SENDER",
                        message=(
                            f"Sender={row['sender']} matches no exported widget row of "
                            f"screen {table_id}"
                        ),
                    )
            screen.screen_events = _group_event_rows(pending)

    @staticmethod
    def _is_duplicate_builtin_row(
        row: dict[str, Any], builtin_target: int | None
    ) -> bool:
        """True when a ``function`` row repeats the exported built-in switch."""

        if builtin_target is None:
            return False
        if row["signal"] != "pressed()" or row["slot"] != "ActivateScreen":
            return False
        parsed = parse_screen_ref_args(row["args"])
        return parsed is not None and parsed.screen_id == int(builtin_target)

    def _slot_to_action(
        self,
        row: dict[str, Any],
        *,
        names_by_id: dict[int, str],
        exported_ids: set[int] | None,
        unmapped_events: list[dict[str, Any]],
        issues: list[ExportIssue],
        screen_list_id: int,
        widget_name: str | None,
    ) -> "ActionSpec | None":
        action_type = SLOT_TO_ACTION.get(row["slot"])
        if action_type is None:
            self._record_unmapped(
                unmapped_events,
                issues,
                function_id=row["id"],
                row=row,
                screen_list_id=screen_list_id,
                widget=widget_name,
                code="UNMAPPED_SLOT",
                message=f"slot {row['slot']!r} has no DSL action mapping",
            )
            return None
        if action_type == "navigate_back" or action_type == "close_all_popups":
            return ActionSpec(type=action_type)
        parsed = parse_screen_ref_args(row["args"])
        if parsed is None:
            self._record_unmapped(
                unmapped_events,
                issues,
                function_id=row["id"],
                row=row,
                screen_list_id=screen_list_id,
                widget=widget_name,
                code="UNPARSED_ARGS",
                message=f"args {row['args']!r} is not a (name#ScreenList.Id%2[,x,y]) expression",
            )
            return None
        if exported_ids is not None and parsed.screen_id not in exported_ids:
            self._record_unmapped(
                unmapped_events,
                issues,
                function_id=row["id"],
                row=row,
                screen_list_id=screen_list_id,
                widget=widget_name,
                code="NAV_TARGET_MISSING",
                message=(
                    f"target {parsed.name!r} (ScreenList.Id={parsed.screen_id}) is not "
                    "part of the exported set"
                ),
            )
            return None
        if action_type == "navigate":
            return ActionSpec(
                type="navigate",
                target_screen=parsed.name,
                screen_id=parsed.screen_id,
                screen_name=names_by_id.get(parsed.screen_id) or parsed.name,
            )
        if action_type == "open_popup":
            return ActionSpec(
                type="open_popup",
                target_screen=parsed.name,
                screen_id=parsed.screen_id,
                screen_name=names_by_id.get(parsed.screen_id) or parsed.name,
                params={"x": parsed.x, "y": parsed.y},
            )
        return ActionSpec(
            type="close_popup",
            target_screen=parsed.name,
            screen_id=parsed.screen_id,
            screen_name=names_by_id.get(parsed.screen_id) or parsed.name,
        )

    @staticmethod
    def _record_unmapped(
        unmapped_events: list[dict[str, Any]],
        issues: list[ExportIssue],
        *,
        function_id: Any,
        row: dict[str, Any] | None,
        screen_list_id: int | None,
        widget: str | None,
        code: str,
        message: str,
    ) -> None:
        unmapped_events.append(
            {
                "function_id": function_id,
                "table_id": row["table_id"] if row else screen_list_id,
                "sender": row["sender"] if row else None,
                "signal": row["signal"] if row else None,
                "slot": row["slot"] if row else None,
                "args": row["args"] if row else None,
                "code": code,
            }
        )
        issues.append(
            ExportIssue(
                code=code,
                screen_list_id=screen_list_id,
                widget=widget,
                message=message,
            )
        )
