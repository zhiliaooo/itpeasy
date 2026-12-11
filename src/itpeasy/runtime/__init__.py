"""ITP desktop automation runtime.

The transport layer (``itpeasy.bridge``) keeps compatibility shims that
re-export these names; REST, MCP, CLI, and importers keep importing from the
old paths.
"""

from .controller import BridgeController
from .launcher import (
    RUNTIME_DB_LOCKED,
    CompileArtifactsStatus,
    RuntimeDbLockStatus,
    check_runtime_db_locks,
    find_simulator_executable,
    inspect_compile_artifacts,
    inspect_project_resources,
    is_bare_project_output,
    launch_itp_non_elevated,
)
from .models import ApplyResult, HistoryEntry, ProjectApplyResult, UndoResult
from .simulator import (
    CompiledScriptAuditResult,
    CompileVerifyResult,
    HiddenDesktop,
    SimulatorError,
    SimulatorStep,
    SimulatorStepResult,
    SimulatorVerifyResult,
    audit_compiled_user_scripts,
    capture_window_rgb,
    compile_project_hidden,
    compute_frame_diff_ratio,
    compute_viewport_offset,
    encode_rgb_png,
    enum_desktop_windows,
    post_click,
    post_key,
    run_simulator_verification,
    save_rgb_png,
)

__all__ = [
    "ApplyResult",
    "BridgeController",
    "CompileArtifactsStatus",
    "CompiledScriptAuditResult",
    "CompileVerifyResult",
    "HistoryEntry",
    "HiddenDesktop",
    "ProjectApplyResult",
    "RUNTIME_DB_LOCKED",
    "RuntimeDbLockStatus",
    "SimulatorError",
    "SimulatorStep",
    "SimulatorStepResult",
    "SimulatorVerifyResult",
    "UndoResult",
    "audit_compiled_user_scripts",
    "capture_window_rgb",
    "check_runtime_db_locks",
    "compile_project_hidden",
    "compute_frame_diff_ratio",
    "compute_viewport_offset",
    "encode_rgb_png",
    "enum_desktop_windows",
    "find_simulator_executable",
    "inspect_compile_artifacts",
    "inspect_project_resources",
    "is_bare_project_output",
    "launch_itp_non_elevated",
    "post_click",
    "post_key",
    "run_simulator_verification",
    "save_rgb_png",
]