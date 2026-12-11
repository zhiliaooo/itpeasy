"""Public exporter composing the reader and projector mixins."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from ..codec import NativeSqliteCodec
from ..models import ScreenKind
from ..project import HmiprojProject
from .mapping import build_class_kind_map
from .models import ExportIssue, ExportResult, HmiprojExportError
from .projector import _ProjectorMixin
from .reader import _ReaderMixin


def default_widget_catalog() -> dict[str, Any]:
    """Load the merged 59-kind catalog through the baseline profile adapter."""

    from itpeasy.version.registry import ProfileRegistry

    registry = ProfileRegistry()
    version = next(iter(registry.list_versions()), None)
    if version is None:
        raise HmiprojExportError("no profile manifest provides a widget catalog")
    resolution = registry.resolve(version, force_profile=version)
    if resolution.adapter is None:
        raise HmiprojExportError(
            f"profile adapter unavailable for {version!r}: {resolution.error}"
        )
    return resolution.adapter.load_widget_catalog()


class HmiprojExporter(_ReaderMixin, _ProjectorMixin):
    """Read-only exporter from ``.hmiproj`` databases to canonical DSL specs."""

    def __init__(
        self,
        *,
        codec: NativeSqliteCodec,
        catalog: dict[str, Any] | None = None,
        qt_major: int = 4,
    ) -> None:
        self.codec = codec
        self.catalog = catalog if catalog is not None else default_widget_catalog()
        self.class_kind = build_class_kind_map(self.catalog)
        self.qt_major = qt_major

    def read_tag_names(self, path: Path) -> dict[int, str]:
        """Return the read-only ``Tags.Id -> Name`` map (positive ids only).

        Exposed for the app layer, which scopes widget ``tag`` bindings to the
        variables embedded in the same exported spec.  Never writes the file.
        """

        return self._read_tag_names(Path(path))

    def export_project(
        self,
        path: Path,
        *,
        tag_names_by_id: dict[int, str] | None = None,
    ) -> ExportResult:
        """Export every exportable screen of the project into a ``ProjectSpec``.

        ``tag_names_by_id`` optionally resolves each widget's native
        ``tag_id`` to ``WidgetSpec.tag``.  It is supplied by the app layer only
        when the exported spec also embeds ``tags[]`` (engineering data), so a
        standalone ``ProjectSpec`` never references undeclared variables and
        still passes :func:`validate_project`.  Without it every widget keeps
        ``tag=None`` and the raw ``tag_id``.
        """

        path = Path(path)
        project = HmiprojProject(codec=self.codec, path=path, qt_major=self.qt_major)
        row_names = project.screen_row_names()
        issues: list[ExportIssue] = []
        skipped_screens: list[dict[str, Any]] = []
        skipped_widgets: list[dict[str, Any]] = []
        unmapped_events: list[dict[str, Any]] = []
        dropped_props: Counter[str] = Counter()

        meta = self._read_project_metadata(path)
        records = project.list_screens()
        names_by_id = {record.screen_list_id: record.name for record in records}
        script_names = self._read_script_names(path)

        normal: list[ScreenSpec] = []
        templates: list[ScreenSpec] = []
        popups: list[ScreenSpec] = []
        screen_in_screens: list[ScreenSpec] = []
        keyboards: list[ScreenSpec] = []
        exported_ids: set[int] = set()
        widgets_by_row: dict[int, dict[str, Any]] = {}
        screens_by_id: dict[int, ScreenSpec] = {}
        provenance_screens: list[dict[str, Any]] = []

        for record in records:
            reason = self._screen_skip_reason(record)
            if reason is not None:
                skipped_screens.append(
                    {
                        "screen_list_id": record.screen_list_id,
                        "name": record.name,
                        "kind": record.kind,
                        "code": reason[0],
                    }
                )
                if reason[1]:
                    issues.append(
                        ExportIssue(
                            code=reason[0],
                            screen_list_id=record.screen_list_id,
                            widget=None,
                            message=(
                                f"screen {record.name!r} (Id={record.screen_list_id}) "
                                f"skipped: {reason[2]}"
                            ),
                        )
                    )
                continue
            kind = ScreenKind(record.kind)
            group = {
                ScreenKind.NORMAL: normal,
                ScreenKind.SCREEN_IN_SCREEN: screen_in_screens,
                ScreenKind.POPUP: popups,
                ScreenKind.TEMPLATE: templates,
                ScreenKind.KEYBOARD: keyboards,
            }[kind]
            collection = {
                ScreenKind.NORMAL: "screens",
                ScreenKind.SCREEN_IN_SCREEN: "screen_in_screens",
                ScreenKind.POPUP: "popups",
                ScreenKind.TEMPLATE: "templates",
                ScreenKind.KEYBOARD: "keyboards",
            }[kind]
            provenance_entry: dict[str, Any] = {
                "collection": collection,
                "collection_index": len(group),
                "screen_name": record.name,
                "screen_kind": str(kind),
                "source_screen_list_id": record.screen_list_id,
                "kind": str(kind),
                "folder_id": record.folder_id,
                "widgets": [],
                "groups": [],
            }
            provenance_screens.append(provenance_entry)
            screen_obj = self._export_screen_obj(
                project,
                record,
                project_meta=meta,
                names_by_id=names_by_id,
                skipped_widgets=skipped_widgets,
                unmapped_events=unmapped_events,
                dropped_props=dropped_props,
                issues=issues,
                widgets_by_row=widgets_by_row,
                provenance_entry=provenance_entry,
                row_names=row_names,
                tag_names_by_id=tag_names_by_id,
            )
            group.append(screen_obj)
            screens_by_id[record.screen_list_id] = screen_obj
            exported_ids.add(record.screen_list_id)

        self._attach_events(
            path,
            project,
            exported_ids=exported_ids,
            exported_screen_ids=set(exported_ids),
            screens_by_id=screens_by_id,
            names_by_id=names_by_id,
            widgets_by_row=widgets_by_row,
            unmapped_events=unmapped_events,
            issues=issues,
            script_names=script_names,
        )

        canvas = meta.get("canvas") or {"width": 1024.0, "height": 768.0}
        spec = {
            "screens": [s.to_dict() for s in normal],
            "dsl_version": self._dsl_version(),
            "project_name": meta.get("project_name", ""),
            "theme": "industrial_light_blue",
            "canvas": canvas,
            "start_screen": self._resolve_start_screen(meta, names_by_id, exported_ids, issues),
            "templates": [s.to_dict() for s in templates],
            "popups": [s.to_dict() for s in popups],
            "screen_in_screens": [s.to_dict() for s in screen_in_screens],
            "keyboards": [s.to_dict() for s in keyboards],
        }
        if meta.get("device_type") is not None:
            spec["device_type"] = meta["device_type"]
        if meta.get("is_rotate") is not None:
            spec["is_rotate"] = bool(meta["is_rotate"])
        provenance = self._build_provenance(path, "project", provenance_screens)
        return ExportResult(
            source=path,
            mode="project",
            spec=spec,
            skipped_screens=skipped_screens,
            skipped_widgets=skipped_widgets,
            unmapped_events=unmapped_events,
            dropped_screen_properties=dropped_props,
            issues=issues,
            groups_exported=sum(
                len(entry.get("groups") or []) for entry in provenance_screens
            ),
            provenance=provenance,
        )

    def export_screen(self, path: Path, screen_list_id: int) -> ExportResult:
        """Export one screen (and its events) into a ``ScreenSpec``."""

        path = Path(path)
        project = HmiprojProject(codec=self.codec, path=path, qt_major=self.qt_major)
        row_names = project.screen_row_names()
        issues: list[ExportIssue] = []
        skipped_widgets: list[dict[str, Any]] = []
        unmapped_events: list[dict[str, Any]] = []
        dropped_props: Counter[str] = Counter()
        widgets_by_row: dict[int, dict[str, Any]] = {}

        records = {r.screen_list_id: r for r in project.list_screens()}
        record = records.get(int(screen_list_id))
        if record is None:
            raise HmiprojExportError(f"ScreenList.Id={int(screen_list_id)} does not exist")
        names_by_id = {rid: rec.name for rid, rec in records.items()}
        script_names = self._read_script_names(path)
        tag_names_by_id = self._read_tag_names(path)
        reason = self._screen_skip_reason(record)
        if reason is not None:
            raise HmiprojExportError(
                f"ScreenList.Id={int(screen_list_id)} cannot be exported: {reason[2]}"
            )
        meta = self._read_project_metadata(path)
        kind = ScreenKind(record.kind)
        provenance_entry = {
            "collection": "screens",
            "collection_index": 0,
            "screen_name": record.name,
            "screen_kind": str(kind),
            "source_screen_list_id": record.screen_list_id,
            "kind": str(kind),
            "folder_id": record.folder_id,
            "widgets": [],
            "groups": [],
        }
        screen = self._export_screen_obj(
            project,
            record,
            project_meta=meta,
            names_by_id=names_by_id,
            skipped_widgets=skipped_widgets,
            unmapped_events=unmapped_events,
            dropped_props=dropped_props,
            issues=issues,
            widgets_by_row=widgets_by_row,
            provenance_entry=provenance_entry,
            row_names=row_names,
            tag_names_by_id=tag_names_by_id,
        )
        self._attach_events(
            path,
            project,
            exported_ids=None,
            exported_screen_ids={record.screen_list_id},
            screens_by_id={record.screen_list_id: screen},
            names_by_id=names_by_id,
            widgets_by_row=widgets_by_row,
            unmapped_events=unmapped_events,
            issues=issues,
            script_names=script_names,
        )
        return ExportResult(
            source=path,
            mode="screen",
            spec=screen.to_dict(),
            skipped_widgets=skipped_widgets,
            unmapped_events=unmapped_events,
            dropped_screen_properties=dropped_props,
            issues=issues,
            provenance=self._build_provenance(
                path, "screen", [provenance_entry]
            ),
            groups_exported=len(provenance_entry.get("groups") or []),
        )
