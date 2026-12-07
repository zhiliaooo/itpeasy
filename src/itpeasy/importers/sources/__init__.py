"""Pluggable external design source importers."""

from ..base import ImporterRegistry
from .html_stitch import HtmlDomImporter, StitchHtmlImporter
from .vector_tree import ArdotImporter, FigmaImporter, VectorTreeImporter


def default_importer_registry() -> ImporterRegistry:
    """Create the default ImporterRegistry ordered from most specific to most general."""
    return ImporterRegistry(
        [
            ArdotImporter(),
            FigmaImporter(),
            StitchHtmlImporter(),
            HtmlDomImporter(),
            VectorTreeImporter(),
        ]
    )


__all__ = [
    "ArdotImporter",
    "FigmaImporter",
    "HtmlDomImporter",
    "StitchHtmlImporter",
    "VectorTreeImporter",
    "default_importer_registry",
]
