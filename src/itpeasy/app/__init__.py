"""Application service layer shared by MCP, HTTP Bridge, and CLI."""

from __future__ import annotations

from .device_models import list_device_models
from .device_templates import (
    list_device_templates,
    register_device_template,
    remove_device_template,
    resolve_device_template,
)
from .doctor import run_doctor
from .file_ops import (
    configure_hmiproj_subsystems,
    export_hmiproj_spec,
    import_plc_point_table,
    inspect_hmiproj,
    lint_qtscript_code,
    manage_hmiproj_i18n,
    patch_hmiproj,
    rebuild_hmiproj_spec,
    verify_hmiproj_simulator,
)
from .import_session import VALID_SESSION_ACTIONS, handle_import_session
from .resources import RESOURCE_DEFINITIONS, list_mcp_resources, read_mcp_resource
from .routing import VALID_ROUTING_INTENTS, plan_execution_backend
from .schema import get_widget_schema
from .validation import (
    VALIDATE_BACKENDS,
    resolve_validate_backend,
    validate_project_plan,
    validate_screen_plan,
)

__all__ = [
    "RESOURCE_DEFINITIONS",
    "VALIDATE_BACKENDS",
    "VALID_ROUTING_INTENTS",
    "VALID_SESSION_ACTIONS",
    "configure_hmiproj_subsystems",
    "export_hmiproj_spec",
    "get_widget_schema",
    "handle_import_session",
    "import_plc_point_table",
    "inspect_hmiproj",
    "lint_qtscript_code",
    "list_mcp_resources",
    "manage_hmiproj_i18n",
    "patch_hmiproj",
    "plan_execution_backend",
    "read_mcp_resource",
    "rebuild_hmiproj_spec",
    "resolve_validate_backend",
    "list_device_models",
    "list_device_templates",
    "register_device_template",
    "remove_device_template",
    "resolve_device_template",
    "run_doctor",
    "validate_project_plan",
    "validate_screen_plan",
    "verify_hmiproj_simulator",
]
