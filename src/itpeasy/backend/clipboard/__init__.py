"""Clipboard backend: compile DSL screens and projects into ITP Qt payloads.

The implementation used to live in ``itpeasy.dsl.compiler``; that module is now
a compatibility shim.  New code should import from this package, while
transports can depend on the ``itpeasy.backend.protocols.ClipboardCompiler``
protocol instead of the concrete functions.
"""

from .compiler import (
    ALIGN_MAP,
    IDENTITY_TRANSFORM,
    INT_GEOMETRY_QTYPES,
    NATIVE_ENVELOPE_KEYS,
    NATIVE_TEXT_INSET_X,
    ORIENTATION_MAP,
    PADDED_FRAME_WIDGET_TYPES,
    PEN_STYLE_MAP,
    SIGNAL_MAP,
    CompiledScreen,
    CompiledWidgetSteps,
    ExtraFidelityWarning,
    compile_project,
    compile_screen,
    compile_widget_steps,
    resolve_screen_target,
)

__all__ = [
    "ALIGN_MAP",
    "IDENTITY_TRANSFORM",
    "INT_GEOMETRY_QTYPES",
    "NATIVE_ENVELOPE_KEYS",
    "NATIVE_TEXT_INSET_X",
    "ORIENTATION_MAP",
    "PADDED_FRAME_WIDGET_TYPES",
    "PEN_STYLE_MAP",
    "SIGNAL_MAP",
    "CompiledScreen",
    "CompiledWidgetSteps",
    "ExtraFidelityWarning",
    "compile_project",
    "compile_screen",
    "compile_widget_steps",
    "resolve_screen_target",
]
