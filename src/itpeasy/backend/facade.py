"""Stable backend facade for transports (CLI, HTTP bridge, MCP servers).

Transports import their backend entry points here instead of reaching into the
implementation packages (``itpeasy.backend.file`` / ``itpeasy.backend.clipboard``)
or the historical compatibility shims (``itpeasy.hmiproj`` /
``itpeasy.dsl.compiler``).  Every name below is a plain re-export: the facade
adds no behaviour, copies no implementation, and changes no signature.

Public surface::

    HmiprojCodecError, HmiprojProject, HmiprojProjectError,
    HmiprojRebuildError, HmiprojSafetyError, NativeSqliteCodec,
    UnsafeWidgetError, ensure_write_target_allowed, is_encrypted,
    rebuild_from_spec                      - file backend
    HmiprojExportError, HmiprojExporter    - file backend export
    CompiledScreen, compile_project, compile_screen  - clipboard backend
"""

from __future__ import annotations

from itpeasy.backend.clipboard import (
    CompiledScreen,
    compile_project,
    compile_screen,
)
from itpeasy.backend.file import (
    HmiprojCodecError,
    HmiprojPatchError,
    HmiprojProject,
    HmiprojProjectError,
    HmiprojRebuildError,
    HmiprojSafetyError,
    NativeSqliteCodec,
    PatchAuditSummary,
    PatchOpResult,
    PatchResult,
    UnsafeWidgetError,
    apply_hmiproj_patch,
    ensure_write_target_allowed,
    is_encrypted,
    rebuild_from_spec,
)
from itpeasy.backend.file.export import HmiprojExportError, HmiprojExporter

__all__ = [
    "CompiledScreen",
    "HmiprojCodecError",
    "HmiprojExportError",
    "HmiprojExporter",
    "HmiprojPatchError",
    "HmiprojProject",
    "HmiprojProjectError",
    "HmiprojRebuildError",
    "HmiprojSafetyError",
    "NativeSqliteCodec",
    "PatchAuditSummary",
    "PatchOpResult",
    "PatchResult",
    "UnsafeWidgetError",
    "apply_hmiproj_patch",
    "compile_project",
    "compile_screen",
    "ensure_write_target_allowed",
    "is_encrypted",
    "rebuild_from_spec",
]
