"""Base plugin protocol and registry for external design tool importers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from .ir import DesignDocument, ImportOptions


class CanvasSizeMismatchError(ValueError):
    """Raised in `strict` mode when a design page does not match the target HMI canvas."""

    def __init__(
        self,
        page_name: str,
        actual_size: tuple[float, float],
        expected_size: tuple[float, float],
    ) -> None:
        self.page_name = page_name
        self.actual_size = actual_size
        self.expected_size = expected_size
        super().__init__(
            f"Canvas size mismatch on page {page_name!r}: "
            f"design is {actual_size[0]:g}x{actual_size[1]:g}, "
            f"expected {expected_size[0]:g}x{expected_size[1]:g} (fit_mode='strict')."
        )


class BaseDesignImporter(ABC):
    """Pluggable adapter interface for turning an external design source into DesignDocument IR."""

    source_id: str = "base"

    @abstractmethod
    def can_import(self, payload: Any) -> bool:
        """Return True if this importer recognizes `payload` (path, dict, list, JSONL, or HTML)."""

    @abstractmethod
    def parse(self, payload: Any, *, options: ImportOptions) -> DesignDocument:
        """Extract geometry, computed styles, text, and interactions into a DesignDocument."""


class ImporterRegistry:
    """Ordered registry of design source adapters with explicit or `auto` sniffing resolution."""

    def __init__(self, importers: list[BaseDesignImporter] | None = None) -> None:
        self._importers: dict[str, BaseDesignImporter] = {}
        self._order: list[str] = []
        for imp in importers or []:
            self.register(imp)

    def register(self, importer: BaseDesignImporter) -> None:
        sid = importer.source_id.strip().lower()
        if sid not in self._importers:
            self._order.append(sid)
        self._importers[sid] = importer

    def get(self, source_id: str) -> BaseDesignImporter | None:
        return self._importers.get((source_id or "").strip().lower())

    def list_sources(self) -> list[str]:
        return list(self._order)

    def resolve(self, payload: Any, *, source: str = "auto") -> BaseDesignImporter:
        src = (source or "auto").strip().lower()
        if src != "auto":
            imp = self.get(src)
            if imp is None:
                raise ValueError(
                    f"Unsupported design source {source!r} (available: {self.list_sources()})."
                )
            return imp

        for sid in self._order:
            imp = self._importers[sid]
            if imp.can_import(payload):
                return imp

        raise ValueError(
            "Unable to auto-detect design source from input payload; "
            f"specify explicit --source ({', '.join(self.list_sources())})."
        )
