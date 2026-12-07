"""Compatibility shim for :mod:`itpeasy.backend.file.codec`."""

from __future__ import annotations

from itpeasy.backend.file.codec import *  # noqa: F401,F403

from itpeasy.hmiproj._shim import install

install(__name__, "itpeasy.backend.file.codec")