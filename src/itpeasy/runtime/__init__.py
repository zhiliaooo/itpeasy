"""ITP desktop automation runtime.

The transport layer (``itpeasy.bridge``) keeps compatibility shims that
re-export these names; REST, MCP, CLI, and importers keep importing from the
old paths.
"""

from .controller import BridgeController
from .launcher import (
    CompileArtifactsStatus,
    find_simulator_executable,
    inspect_compile_artifacts,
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
    "SimulatorError",
    "SimulatorStep",
    "SimulatorStepResult",
    "SimulatorVerifyResult",
    "UndoResult",
    "audit_compiled_user_scripts",
    "capture_window_rgb",
    "compile_project_hidden",
    "compute_frame_diff_ratio",
    "compute_viewport_offset",
    "encode_rgb_png",
    "enum_desktop_windows",
    "find_simulator_executable",
    "inspect_compile_artifacts",
    "launch_itp_non_elevated",
    "post_click",
    "post_key",
    "run_simulator_verification",
    "save_rgb_png",
]