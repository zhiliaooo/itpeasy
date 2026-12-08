"""Version-independent Canonical HMI Screen DSL models, validator, and themes.

Clipboard compilation lives in :mod:`itpeasy.backend.clipboard`.  The legacy
``CompiledScreen``/``compile_screen`` names stay importable from this package
through the lazy ``__getattr__`` below, without eagerly importing the compiler
or its Qt/profile dependencies.
"""

from .models import ActionSpec, CanvasSpec, EventSpec, ProjectSpec, ScreenSpec, WidgetSpec
from .themes import THEMES, build_widget_qss
from .validator import ValidationIssue, ValidationResult, validate_project, validate_screen

__all__ = [
    "THEMES",
    "ActionSpec",
    "CanvasSpec",
    "CompiledScreen",
    "EventSpec",
    "ProjectSpec",
    "ScreenSpec",
    "ValidationIssue",
    "ValidationResult",
    "WidgetSpec",
    "build_widget_qss",
    "compile_screen",
    "validate_project",
    "validate_screen",
]

_LAZY_COMPILER_EXPORTS = frozenset(
    {
        "CompiledScreen",
        "CompiledWidgetSteps",
        "ExtraFidelityWarning",
        "compile_project",
        "compile_screen",
        "compile_widget_steps",
        "resolve_screen_target",
    }
)


def __getattr__(name: str):
    """Import clipboard compiler symbols on first use (PEP 562)."""
    if name in _LAZY_COMPILER_EXPORTS:
        from itpeasy.backend import clipboard

        return getattr(clipboard, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
