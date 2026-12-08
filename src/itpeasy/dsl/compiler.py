"""Compatibility shim for the clipboard compiler (moved in P31-E).

The implementation now lives in :mod:`itpeasy.backend.clipboard.compiler`.
Existing imports of ``itpeasy.dsl.compiler`` keep working; new code should
import from :mod:`itpeasy.backend.clipboard` instead.
"""

from __future__ import annotations

from itpeasy.backend.clipboard.compiler import *  # noqa: F401,F403
from itpeasy.backend.clipboard.compiler import (  # noqa: F401
    _assemble_semantic_action,
    _extra_widget_property,
)


def __getattr__(name: str):
    """Forward older private helper imports to the real implementation."""
    from itpeasy.backend.clipboard import compiler as _compiler

    try:
        return getattr(_compiler, name)
    except AttributeError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
