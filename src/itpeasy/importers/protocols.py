"""Narrow dependency seams between the import pipeline and the ITP desktop bridge.

The pipeline only needs two behaviours from the final stage: apply a screen and
apply a project.  Declaring them here keeps ``stages`` and ``workflow`` free of
a module-level ``itpeasy.bridge`` import; the default factory imports the
Windows controller lazily, only when ``apply_to_itp`` actually runs and no
controller was injected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from itpeasy.dsl.models import ProjectSpec, ScreenSpec
    from itpeasy.version.registry import ProfileRegistry


@runtime_checkable
class ApplyController(Protocol):
    """Minimal controller surface consumed by the ``apply_to_itp`` stage."""

    registry: "ProfileRegistry"

    def apply_screen(
        self,
        spec: "ScreenSpec",
        *,
        mode: str,
        paste_scope: str,
        capture_screenshot: bool,
        target_version: str | None,
        force_profile: str | None,
    ) -> Any: ...

    def apply_project(
        self,
        spec: "ProjectSpec",
        *,
        mode: str,
        capture_screenshot: bool,
        target_version: str | None,
        force_profile: str | None,
    ) -> Any: ...


@runtime_checkable
class ControllerFactory(Protocol):
    """Callable seam used to build the default bridge controller on demand."""

    def __call__(self, *, registry: "ProfileRegistry") -> ApplyController: ...


def default_controller_factory(*, registry: "ProfileRegistry") -> ApplyController:
    """Return the Windows bridge controller without importing it at module load."""
    from itpeasy.bridge.automation import BridgeController

    return BridgeController(registry=registry)


__all__ = ["ApplyController", "ControllerFactory", "default_controller_factory"]
