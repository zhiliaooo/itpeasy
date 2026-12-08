"""Backend capability matrix for the shared DSL.

The DSL describes intent; the file and clipboard backends do not implement the
same subset.  This module is the single place where those differences are
declared and checked.  It is deliberately protocol-light: mappings to Qt type
flags and SQLite folder ids remain in their protocol modules and are covered by
consistency tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Iterable

from itpeasy.dsl.kinds import EMPTY_SCREEN_KINDS, SPEC_SCREEN_KINDS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from itpeasy.dsl.models import ProjectSpec, ScreenSpec


class GroupSupport(StrEnum):
    """How far a backend can carry native ``Group`` rows."""

    FULL = "full"
    #: Group rows only when the screen itself is being created in one payload.
    NEW_SCREEN_ONLY = "new_screen"
    #: Only a whole-screen payload can carry a Group; no in-place append.
    WHOLE_SCREEN_ONLY = "whole_screen"
    NONE = "none"


class IdMode(StrEnum):
    """Who owns screen ids on the backend."""

    ASSIGNED = "assigned"
    PREDICTED = "predicted"


@dataclass(slots=True, frozen=True)
class BackendCapabilities:
    """Declarative capability set for one execution backend.

    The values are intentionally coarse: they answer "can this backend do it at
    all?" rather than "which code path implements it?".  Callers should treat
    :func:`check_capabilities` issues as warnings until the P30 migration wires
    them into validation.
    """

    name: str
    offline: bool
    screen_kinds: frozenset[str]
    empty_screen_kinds: frozenset[str]
    group_support: GroupSupport
    update_existing_screen: bool
    id_mode: IdMode
    remapped_refs: frozenset[str]
    render_surfaces: frozenset[str] = field(default_factory=frozenset)
    #: M1: the backend can persist ``Connections``/``Tags``/``Alarms`` and
    #: resolve DSL variable names/widget ``tag`` bindings to native ids.  The
    #: clipboard backend cannot (it only pastes screen payloads).
    engineering_data: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("backend name must be non-empty")
        kinds = frozenset(str(kind) for kind in self.screen_kinds)
        empty = frozenset(str(kind) for kind in self.empty_screen_kinds)
        refs = frozenset(str(ref) for ref in self.remapped_refs)
        surfaces = frozenset(str(surface) for surface in self.render_surfaces)
        unknown = kinds - SPEC_SCREEN_KINDS
        if unknown:
            raise ValueError(
                f"{self.name}: unsupported screen kinds {sorted(unknown)}"
            )
        if not empty <= kinds:
            raise ValueError(
                f"{self.name}: empty_screen_kinds must be a subset of screen_kinds"
            )
        object.__setattr__(self, "screen_kinds", kinds)
        object.__setattr__(self, "empty_screen_kinds", empty)
        object.__setattr__(self, "remapped_refs", refs)
        object.__setattr__(self, "render_surfaces", surfaces)

    def supports_kind(self, kind: str) -> bool:
        return str(kind) in self.screen_kinds

    def supports_empty(self, kind: str) -> bool:
        return str(kind) in self.empty_screen_kinds

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "offline": self.offline,
            "screen_kinds": sorted(self.screen_kinds),
            "empty_screen_kinds": sorted(self.empty_screen_kinds),
            "group_support": str(self.group_support),
            "update_existing_screen": self.update_existing_screen,
            "id_mode": str(self.id_mode),
            "remapped_refs": sorted(self.remapped_refs),
            "render_surfaces": sorted(self.render_surfaces),
            "engineering_data": self.engineering_data,
        }


@dataclass(slots=True, frozen=True)
class CapabilityIssue:
    """A structured "this backend cannot do that" diagnostic."""

    code: str
    severity: str  # "error" | "warning" | "info"
    message: str
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.severity not in {"error", "warning", "info"}:
            raise ValueError(f"invalid severity: {self.severity!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "context": dict(self.context),
        }


FILE_BACKEND = BackendCapabilities(
    name="file",
    offline=True,
    screen_kinds=SPEC_SCREEN_KINDS,
    empty_screen_kinds=EMPTY_SCREEN_KINDS,
    group_support=GroupSupport.FULL,
    update_existing_screen=True,
    id_mode=IdMode.ASSIGNED,
    remapped_refs=frozenset({"%2", "%6"}),
    render_surfaces=frozenset({"db"}),
    engineering_data=True,
)

CLIPBOARD_BACKEND = BackendCapabilities(
    name="clipboard",
    offline=False,
    screen_kinds=SPEC_SCREEN_KINDS,
    empty_screen_kinds=EMPTY_SCREEN_KINDS,
    group_support=GroupSupport.NEW_SCREEN_ONLY,
    update_existing_screen=False,
    id_mode=IdMode.PREDICTED,
    remapped_refs=frozenset({"%2", "%6"}),
    render_surfaces=frozenset({"editor", "simulator"}),
    engineering_data=False,
)


def _iter_screens(spec: "ProjectSpec") -> Iterable["ScreenSpec"]:
    for collection in (
        "templates",
        "popups",
        "screen_in_screens",
        "keyboards",
        "screens",
    ):
        for screen in getattr(spec, collection, ()) or ():
            yield screen


def check_capabilities(
    spec: "ProjectSpec",
    caps: BackendCapabilities,
    *,
    existing_screen_ids: Iterable[int] = (),
) -> list[CapabilityIssue]:
    """Return issues for a project against one backend.

    This is a pure check: it does not mutate the spec or choose a fallback.
    ``existing_screen_ids`` lets a caller flag Group appends to screens that
    already exist (the clipboard backend cannot do that).
    """

    existing = {int(value) for value in existing_screen_ids}
    issues: list[CapabilityIssue] = []

    # M1 engineering data: only the offline file backend persists Connections /
    # Tags / Alarms and resolves variable-name bindings to native tag ids.
    if not caps.engineering_data:
        connection_count = len(getattr(spec, "connections", ()) or ())
        tag_count = len(getattr(spec, "tags", ()) or ())
        alarm_class_count = len(getattr(spec, "alarm_classes", ()) or ())
        alarm_count = len(getattr(spec, "alarms", ()) or ())
        tagged_widgets = [
            f"{getattr(screen, 'resolved_key', None) or getattr(screen, 'screen_name', '<screen>')}"
            f".{getattr(widget, 'name', None) or str(index)}"
            for screen in _iter_screens(spec)
            for index, widget in enumerate(getattr(screen, "widgets", ()) or ())
            if getattr(widget, "tag", None)
        ]
        if connection_count or tag_count or alarm_class_count or alarm_count or tagged_widgets:
            issues.append(
                CapabilityIssue(
                    code="engineering_data_unsupported",
                    severity="error",
                    message=(
                        f"{caps.name} backend cannot persist engineering data "
                        "(Connections/Tags/Alarms) or resolve widget tag bindings; "
                        "use the offline file backend (itp_hmiproj_rebuild) for "
                        "PLC connections, variables, and alarms."
                    ),
                    context={
                        "connections": connection_count,
                        "tags": tag_count,
                        "alarm_classes": alarm_class_count,
                        "alarms": alarm_count,
                        "tagged_widgets": tagged_widgets,
                    },
                )
            )

    for screen in _iter_screens(spec):
        kind = str(getattr(screen, "screen_kind", "normal") or "normal")
        name = str(getattr(screen, "screen_name", "<unnamed>"))
        if not caps.supports_kind(kind):
            issues.append(
                CapabilityIssue(
                    code="UNSUPPORTED_SCREEN_KIND",
                    severity="error",
                    message=f"{caps.name} backend does not support screen kind {kind!r}",
                    context={"screen": name, "kind": kind},
                )
            )
        if (
            not getattr(screen, "widgets", ())
            and not getattr(screen, "screen_events", ())
            and not caps.supports_empty(kind)
        ):
            issues.append(
                CapabilityIssue(
                    code="EMPTY_SCREEN_UNSUPPORTED",
                    severity="error",
                    message=f"{caps.name} backend requires content for {kind!r}",
                    context={"screen": name, "kind": kind},
                )
            )

        groups = list(getattr(screen, "groups", ()) or ())
        if not groups:
            continue
        if caps.group_support is GroupSupport.NONE:
            issues.append(
                CapabilityIssue(
                    code="GROUP_UNSUPPORTED",
                    severity="error",
                    message=f"{caps.name} backend cannot carry Group rows",
                    context={"screen": name, "groups": [g.name for g in groups]},
                )
            )
            continue
        if (
            caps.group_support is not GroupSupport.FULL
            and getattr(screen, "screen_id", None) in existing
        ):
            issues.append(
                CapabilityIssue(
                    code="GROUP_UPDATE_UNSUPPORTED",
                    severity="warning",
                    message=(
                        f"{caps.name} backend can only create Group rows with a new "
                        "screen; existing screen append is unsupported"
                    ),
                    context={"screen": name, "screen_id": screen.screen_id},
                )
            )

    return issues