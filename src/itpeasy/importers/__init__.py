"""Universal external design tool importers (Ardot, Google Stitch, Figma, HTML) & workflow pipeline."""

from .base import BaseDesignImporter, CanvasSizeMismatchError, ImporterRegistry
from .ir import (
    DesignBox,
    DesignDocument,
    DesignInteraction,
    DesignNode,
    DesignPage,
    DesignStyle,
    ImportOptions,
    ImportReport,
    StageResult,
    WorkflowResult,
    normalize_color_to_hex,
)
from .protocols import ApplyController, ControllerFactory, default_controller_factory
from .session import (
    ARDOT_VISUAL_PROPERTIES,
    ArdotSessionAdapter,
    ImportSessionAdapter,
    ImportSessionError,
    ImportSessionManager,
    SessionState,
    VALID_ARTIFACT_KINDS,
    get_session_adapter,
)
from .workflow import DesignImportWorkflow, default_importer_registry, run_import_workflow

__all__ = [
    "ARDOT_VISUAL_PROPERTIES",
    "ApplyController",
    "ArdotSessionAdapter",
    "BaseDesignImporter",
    "CanvasSizeMismatchError",
    "ControllerFactory",
    "DesignBox",
    "DesignDocument",
    "DesignImportWorkflow",
    "DesignInteraction",
    "DesignNode",
    "DesignPage",
    "DesignStyle",
    "ImportOptions",
    "ImportReport",
    "ImportSessionAdapter",
    "ImportSessionError",
    "ImportSessionManager",
    "ImporterRegistry",
    "SessionState",
    "StageResult",
    "VALID_ARTIFACT_KINDS",
    "WorkflowResult",
    "default_controller_factory",
    "default_importer_registry",
    "get_session_adapter",
    "normalize_color_to_hex",
    "run_import_workflow",
]
