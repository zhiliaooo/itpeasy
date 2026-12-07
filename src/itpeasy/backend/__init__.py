"""Execution backends for the same DSL.

``file`` writes a ``.hmiproj`` project; ``clipboard`` builds Qt payloads and
lets the desktop bridge paste them.  See ``docs/ARCHITECTURE.md``.
"""

from .capabilities import (
    CLIPBOARD_BACKEND,
    FILE_BACKEND,
    BackendCapabilities,
    CapabilityIssue,
    GroupSupport,
    IdMode,
    check_capabilities,
)
from .protocols import (
    ClipboardCompiler,
    DesktopRuntime,
    ProjectReadBackend,
    ProjectWriteBackend,
    Transport,
)
from .screen_kinds import (
    EMPTY_SCREEN_KINDS as PROTOCOL_EMPTY_SCREEN_KINDS,
    FOLDER_ID_TO_KIND,
    KIND_TO_FOLDER_ID,
    SCREEN_KIND_SPECS,
    SCREEN_TYPE_FLAGS,
    ScreenKindSpec,
    screen_kind_spec,
)

__all__ = [
    "CLIPBOARD_BACKEND",
    "FILE_BACKEND",
    "BackendCapabilities",
    "CapabilityIssue",
    "GroupSupport",
    "IdMode",
    "check_capabilities",
    "ClipboardCompiler",
    "DesktopRuntime",
    "FOLDER_ID_TO_KIND",
    "KIND_TO_FOLDER_ID",
    "ProjectReadBackend",
    "ProjectWriteBackend",
    "SCREEN_KIND_SPECS",
    "SCREEN_TYPE_FLAGS",
    "ScreenKindSpec",
    "Transport",
    "screen_kind_spec",
]