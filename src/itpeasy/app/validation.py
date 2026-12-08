"""Shared validation + backend capability checking for all transports."""

from __future__ import annotations

from typing import Any

from itpeasy.backend.capabilities import (
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    BackendCapabilities,
    check_capabilities,
)
from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.dsl.validator import validate_project, validate_screen
from itpeasy.version.registry import ProfileRegistry

VALIDATE_BACKENDS: dict[str, BackendCapabilities] = {
    FILE_BACKEND.name: FILE_BACKEND,
    CLIPBOARD_BACKEND.name: CLIPBOARD_BACKEND,
}


def resolve_validate_backend(name: Any) -> BackendCapabilities | None:
    """Map an optional ``backend`` selector to its :class:`BackendCapabilities`."""
    if name in (None, ""):
        return None
    caps = VALIDATE_BACKENDS.get(str(name))
    if caps is None:
        raise ValueError(
            f"Unknown backend {name!r}; expected one of: "
            f"{', '.join(sorted(VALIDATE_BACKENDS))}"
        )
    return caps


def _load_profile_context(
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    registry: ProfileRegistry | None = None,
) -> tuple[Any, dict[str, Any]]:
    reg = registry or ProfileRegistry()
    res = reg.resolve(
        target_version or "V1R7C03SPC2",
        force_profile=force_profile,
    )
    catalog = (
        res.adapter.load_widget_catalog()
        if res.adapter and hasattr(res.adapter, "load_widget_catalog")
        else {}
    )
    return res.manifest, catalog


def validate_screen_plan(
    screen: ScreenSpec | dict[str, Any],
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    backend: Any = None,
    include_backend_name: bool = False,
    registry: ProfileRegistry | None = None,
) -> dict[str, Any]:
    """Validate one ScreenSpec and optionally append backend capability issues."""
    caps = resolve_validate_backend(backend)
    spec = screen if isinstance(screen, ScreenSpec) else ScreenSpec.from_dict(screen)
    manifest, catalog = _load_profile_context(
        target_version=target_version,
        force_profile=force_profile,
        registry=registry,
    )
    val = validate_screen(spec, manifest=manifest, catalog=catalog)
    payload = val.to_dict()
    if caps is not None:
        if include_backend_name:
            payload["backend"] = caps.name
        payload["capability_issues"] = [
            issue.to_dict()
            for issue in check_capabilities(ProjectSpec(screens=[spec]), caps)
        ]
    return payload


def validate_project_plan(
    project: ProjectSpec | dict[str, Any],
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    backend: Any = None,
    include_backend_name: bool = False,
    registry: ProfileRegistry | None = None,
) -> dict[str, Any]:
    """Validate one ProjectSpec and optionally append backend capability issues."""
    caps = resolve_validate_backend(backend)
    proj = project if isinstance(project, ProjectSpec) else ProjectSpec.from_dict(project)
    manifest, catalog = _load_profile_context(
        target_version=target_version,
        force_profile=force_profile,
        registry=registry,
    )
    val = validate_project(proj, manifest=manifest, catalog=catalog)
    payload = val.to_dict()
    if caps is not None:
        if include_backend_name:
            payload["backend"] = caps.name
        payload["capability_issues"] = [
            issue.to_dict() for issue in check_capabilities(proj, caps)
        ]
    return payload


__all__ = [
    "VALIDATE_BACKENDS",
    "resolve_validate_backend",
    "validate_project_plan",
    "validate_screen_plan",
]
