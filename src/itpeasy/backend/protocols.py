"""Structural protocols between the DSL, the backends, and the transports.

These are deliberately high-level.  They describe *what* a transport or a
runtime may ask for, not the concrete signature of today's helper functions.
The concrete implementations still live in ``hmiproj``, ``dsl.compiler`` and
``bridge`` until the P31 migration moves them behind these seams.

Import rule: this module may import the DSL for typing only; it must not import
``hmiproj``, ``bridge``, ``profiles``, ``qt`` or ``runtime`` at runtime.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, Sequence, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover - typing only
    from itpeasy.dsl.models import ProjectSpec, ScreenSpec


@runtime_checkable
class ProjectReadBackend(Protocol):
    """Read an existing project without changing it."""

    def read_project(self, project_path: Path) -> "ProjectSpec": ...

    def list_screens(self, project_path: Path) -> Sequence[Any]: ...


@runtime_checkable
class ProjectWriteBackend(Protocol):
    """Create or update a project on a byte-level storage backend."""

    def export_project(self, project_path: Path, **options: Any) -> "ProjectSpec": ...

    def rebuild_project(
        self,
        source_path: Path,
        spec: "ProjectSpec",
        output_path: Path,
        **options: Any,
    ) -> Any: ...


@runtime_checkable
class ClipboardCompiler(Protocol):
    """Build Qt clipboard payloads for a screen or project."""

    def compile_screen(self, spec: "ScreenSpec", **options: Any) -> Any: ...

    def compile_project(self, spec: "ProjectSpec", **options: Any) -> Any: ...


@runtime_checkable
class DesktopRuntime(Protocol):
    """Mutate the live ITP desktop and capture evidence.

    Implementations must serialise every mutating call behind the controller
    lock; callers do not coordinate focus, modal dialogs or UIPI themselves.
    """

    def apply_screen(self, spec: "ScreenSpec", **options: Any) -> Any: ...

    def apply_project(self, spec: "ProjectSpec", **options: Any) -> Any: ...

    def open_screen(self, target: Any, **options: Any) -> Any: ...

    def list_screens(self, **options: Any) -> Any: ...

    def capture_screenshot(self, **options: Any) -> Any: ...

    def undo(self, **options: Any) -> Any: ...


@runtime_checkable
class Transport(Protocol):
    """Convert an external request into one backend/runtime operation."""

    def handle(self, request: Any) -> Any: ...


__all__ = [
    "ClipboardCompiler",
    "DesktopRuntime",
    "ProjectReadBackend",
    "ProjectWriteBackend",
    "Transport",
]