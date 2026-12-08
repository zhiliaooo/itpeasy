"""Compatibility shim for :mod:`itpeasy.backend.file.export`."""

from __future__ import annotations

from itpeasy.backend.file.export import *  # noqa: F401,F403
from itpeasy.backend.file.export import (  # noqa: F401
    _json_value,
    _variable_action,
)

from itpeasy.hmiproj._shim import install

install(__name__, "itpeasy.backend.file.export")