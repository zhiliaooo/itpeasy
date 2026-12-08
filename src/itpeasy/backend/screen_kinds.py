"""Protocol values for the five DSL screen kinds (re-exported from :mod:`itpeasy.dsl.kinds`).

The canonical table lives in :mod:`itpeasy.dsl.kinds` so that low-level
``profiles`` modules can read ``SCREEN_TYPE_FLAGS`` without importing
``itpeasy.backend``.  This module re-exports the exact same objects.
"""

from __future__ import annotations

from itpeasy.dsl.kinds import (
    EMPTY_SCREEN_KINDS,
    FOLDER_ID_TO_KIND,
    KIND_TO_FOLDER_ID,
    SCREEN_KIND_SPECS,
    SCREEN_TYPE_FLAGS,
    ScreenKindSpec,
    assert_screen_kind_table_complete,
    screen_kind_spec,
)

__all__ = [
    "EMPTY_SCREEN_KINDS",
    "FOLDER_ID_TO_KIND",
    "KIND_TO_FOLDER_ID",
    "SCREEN_KIND_SPECS",
    "SCREEN_TYPE_FLAGS",
    "ScreenKindSpec",
    "assert_screen_kind_table_complete",
    "screen_kind_spec",
]
