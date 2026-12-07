"""Compatibility shim for the file backend, now in :mod:`itpeasy.backend.file`.

The implementation moved to ``itpeasy.backend.file``; this package keeps the
historical import surface working::

    from itpeasy.hmiproj import HmiprojProject
    from itpeasy.hmiproj.export import export_project

New code should import from ``itpeasy.backend.file`` directly.
"""

from __future__ import annotations

from itpeasy.backend.file import *  # noqa: F401,F403
from itpeasy.backend.file import __all__ as __all__