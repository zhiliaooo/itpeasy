"""Compatibility shim for :mod:`itpeasy.backend.file.serialize`."""

from __future__ import annotations

from itpeasy.backend.file.serialize import *  # noqa: F401,F403

from itpeasy.hmiproj._shim import install

install(__name__, "itpeasy.backend.file.serialize")