"""Compatibility shim for :mod:`itpeasy.backend.file.rebuild`."""

from __future__ import annotations

from itpeasy.backend.file.rebuild import *  # noqa: F401,F403
from itpeasy.backend.file.rebuild import (  # noqa: F401
    _INVALID_SEMANTIC_ARGS,
    _apply_screen_level_properties,
    _build_semantic_args,
    _rebuild_spec_groups,
    _remap_event_target,
    _screen_entries,
    _write_event_rows,
)

from itpeasy.hmiproj._shim import install

install(__name__, "itpeasy.backend.file.rebuild")