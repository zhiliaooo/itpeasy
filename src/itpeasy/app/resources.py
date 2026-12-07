"""Built-in MCP resources exposing HMI design guidelines and backend capabilities."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from itpeasy.backend.capabilities import CLIPBOARD_BACKEND, FILE_BACKEND
from itpeasy.dsl.schema import DSL_WIDGET_SPECS, render_dsl_schema_markdown
from itpeasy.version.registry import ProfileRegistry


def _find_skill_reference(filename: str) -> Path | None:
    pkg_root = Path(__file__).resolve().parent.parent
    candidates = [
        pkg_root / "assets" / "skills" / "itp-hmi-designer" / "references" / filename,
        pkg_root.parent.parent / "skills" / "itp-hmi-designer" / "references" / filename,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


RESOURCE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "uri": "itpeasy://docs/dsl-schema",
        "name": "Canonical HMI DSL v1.0 Schema & All-59-Widget Reference",
        "description": (
            "Authoritative Canonical DSL v1.0 JSON structure for ScreenSpec, ProjectSpec, and all "
            "59 verified ITP widgets (15 core DSL widgets with full field tables & copy-paste examples "
            "+ 44 native templates with safety flags, plus 30 semantic event actions)."
        ),
        "mimeType": "text/markdown",
    },
    {
        "uri": "itpeasy://docs/design-system",
        "name": "Industrial HMI Design System",
        "description": (
            "Grid layout, touch target sizes, color palette, typography, and Z-order "
            "rules for Inovance InoTouchPad (ITP) HMI screens."
        ),
        "mimeType": "text/markdown",
    },
    {
        "uri": "itpeasy://docs/qss-cookbook",
        "name": "ITP Qt QSS Cookbook",
        "description": (
            "Hardware-verified Qt 4.8.6 QSS styling recipes and pitfalls for ITP widgets "
            "(cards, buttons, IO fields, progress bars, padded text)."
        ),
        "mimeType": "text/markdown",
    },
    {
        "uri": "itpeasy://docs/backend-capabilities",
        "name": "Execution Backend Capability Matrix",
        "description": (
            "Declarative comparison of the offline .hmiproj file backend vs. the live "
            "Windows clipboard/Desktop Bridge backend."
        ),
        "mimeType": "application/json",
    },
]


def list_mcp_resources() -> list[dict[str, Any]]:
    """Return MCP resource descriptors."""
    return [dict(item) for item in RESOURCE_DEFINITIONS]


def read_mcp_resource(uri: str) -> list[dict[str, Any]]:
    """Read one built-in MCP resource by URI."""
    if uri == "itpeasy://docs/dsl-schema":
        native_list: list[dict[str, Any]] = []
        try:
            reg = ProfileRegistry()
            res = reg.resolve("V1R7C03SPC2")
            if res.adapter is not None:
                catalog = res.adapter.load_widget_catalog()
                unsafe = res.adapter.load_unsafe_classes()
                for k, meta in sorted(catalog.items()):
                    if k in DSL_WIDGET_SPECS or not isinstance(meta, dict):
                        continue
                    cn = str(meta.get("class_name") or "")
                    native_list.append(
                        {
                            "kind": k,
                            "class_name": cn,
                            "default_size": meta.get("default_size"),
                            "context_dependent_crash": cn in unsafe,
                        }
                    )
        except Exception:
            pass
        return [
            {
                "uri": uri,
                "mimeType": "text/markdown",
                "text": render_dsl_schema_markdown(native_templates=native_list),
            }
        ]
    if uri == "itpeasy://docs/design-system":
        path = _find_skill_reference("hmi_design_system.md")
        if path is None:
            raise FileNotFoundError("Built-in hmi_design_system.md resource not found.")
        return [
            {
                "uri": uri,
                "mimeType": "text/markdown",
                "text": path.read_text(encoding="utf-8"),
            }
        ]
    if uri == "itpeasy://docs/qss-cookbook":
        path = _find_skill_reference("qss_cookbook.md")
        if path is None:
            raise FileNotFoundError("Built-in qss_cookbook.md resource not found.")
        return [
            {
                "uri": uri,
                "mimeType": "text/markdown",
                "text": path.read_text(encoding="utf-8"),
            }
        ]
    if uri == "itpeasy://docs/backend-capabilities":
        data = {
            "file": FILE_BACKEND.to_dict(),
            "clipboard": CLIPBOARD_BACKEND.to_dict(),
            "guidance": {
                "routing_policy": [
                    "If the target project is ALREADY open in InoTouchPad: default to the clipboard backend (WYSIWYG auto-paste, screenshots, Ctrl+Z). Exception: in-place editing of existing widgets requires the file backend (safe copy) or creating a replacement screen via clipboard.",
                    "If the target project is NOT open in InoTouchPad, or a brand-new project is requested: default to the offline .hmiproj file backend (auto-discovering a read-only official sample under <vendor_dir>/examples/ as base_project when omitted).",
                    "Mandatory fallback: whenever file-backend prerequisites are missing (e.g. sqlite3.dll missing, non-Windows, or no base_project), ALWAYS downgrade to the clipboard backend.",
                ],
                "prefer_file_backend_when": [
                    "Target project is not currently open in InoTouchPad, or creating a brand-new project",
                    "Editing existing widgets in-place or rebuilding an existing .hmiproj project",
                    "Creating multi-screen projects with Group rows or exact screen IDs offline",
                ],
                "prefer_clipboard_backend_when": [
                    "Target project is already open in InoTouchPad (adding screens/widgets or visual iteration)",
                    "File backend prerequisites (e.g. sqlite3.dll or base_project) are not available (automatic fallback)",
                ],
            },
        }
        return [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(data, ensure_ascii=False, indent=2),
            }
        ]
    raise KeyError(f"Unknown MCP resource URI: {uri!r}")


__all__ = [
    "RESOURCE_DEFINITIONS",
    "list_mcp_resources",
    "read_mcp_resource",
]
