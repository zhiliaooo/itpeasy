"""Machinery shared by the ``itpeasy.hmiproj`` compatibility shims.

Each shim module re-exports the real implementation from
``itpeasy.backend.file``.  ``install`` additionally mirrors attribute writes
onto that implementation so legacy monkeypatch targets such as
``itpeasy.hmiproj.rebuild.NativeSqliteCodec`` keep affecting the code under
test.  The shim module object itself stays in ``sys.modules`` under its
historical name.
"""

from __future__ import annotations

import importlib
import sys
import types


class _ForwardingModule(types.ModuleType):
    """Module that forwards attribute writes to its backend implementation."""

    _impl: types.ModuleType

    def __getattr__(self, name: str):
        return getattr(self._impl, name)

    def __setattr__(self, name: str, value: object) -> None:
        if name.startswith("__") and name.endswith("__"):
            super().__setattr__(name, value)
            return
        setattr(self._impl, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name.startswith("__") and name.endswith("__"):
            super().__delattr__(name)
            return
        try:
            delattr(self._impl, name)
        except AttributeError:
            pass
        super().__delattr__(name)


def install(module_name: str, impl_name: str) -> None:
    """Bind shim module ``module_name`` to the implementation module."""
    module = sys.modules[module_name]
    module._impl = importlib.import_module(impl_name)  # type: ignore[attr-defined]
    module.__class__ = _ForwardingModule