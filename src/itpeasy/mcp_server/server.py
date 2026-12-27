"""Zero-dependency MCP JSON-RPC 2.0 server for itpeasy (supports stdio, HTTP /mcp, and Bridge proxy)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from itpeasy import __version__
from itpeasy.app import (
    configure_hmiproj_subsystems,
    export_hmiproj_spec,
    get_widget_schema,
    handle_import_session,
    import_plc_point_table,
    inspect_hmiproj,
    lint_qtscript_code,
    list_device_models,
    list_device_templates,
    list_mcp_resources,
    manage_hmiproj_i18n,
    patch_hmiproj,
    plan_execution_backend,
    read_mcp_resource,
    rebuild_hmiproj_spec,
    register_device_template,
    remove_device_template,
    run_doctor,
    validate_project_plan,
    validate_screen_plan,
    verify_hmiproj_simulator,
)
from itpeasy.app.file_ops import append_hmiproj_spec
from itpeasy.backend.file.bridge_cache import get_bridge_transport_status
from itpeasy.bridge.service import DEFAULT_BRIDGE_URL, ensure_bridge_running
from itpeasy.clipboard.win32 import read_itp_formats
from itpeasy.dsl.models import ProjectSpec, ScreenSpec
from itpeasy.dsl.schema import PROJECT_SPEC_JSON_SCHEMA, SCREEN_SPEC_JSON_SCHEMA
from itpeasy.importers.workflow import execute_import_request
from itpeasy.runtime.controller import BridgeController
from itpeasy.version.probe import probe_payloads

MCP_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_MCP_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
LOCAL_ONLY_TOOLS = frozenset(
    {
        "itp_doctor",
        "itp_plan_backend",
        "itp_widget_schema",
        "itp_validate_screen",
        "itp_validate_project",
        "itp_hmiproj_info",
        "itp_hmiproj_export",
        "itp_hmiproj_rebuild",
        "itp_hmiproj_patch",
        "itp_hmiproj_append",
        "itp_hmiproj_verify",
        "itp_hmiproj_i18n",
        "itp_lint_qtscript",
        "itp_hmiproj_configure",
        "itp_import_point_table",
        "itp_list_device_models",
        "itp_register_device_template",
    }
)


#: Scalar tool arguments that are safe and useful to record in the per-call log.
#: Complex payloads (screen/project/spec/ops bodies, file paths with customer
#: names, image bytes) are deliberately never logged; counts are derived below.
_ARG_SUMMARY_SCALAR_KEYS = (
    "action",
    "mode",
    "backend",
    "paste_scope",
    "paste_strategy",
    "target_version",
    "force_profile",
    "screen_id",
    "auto_compile",
    "force_compile",
    "run_simulator",
    "copy_project_dir",
    "include_spec",
    "include_engineering_data",
    "include_provenance",
    "acknowledge_itp_open",
    "allow_partial",
    "allow_unsafe_widgets",
    "force",
    "probe_bridge",
    "capture_screenshot",
    "auto_paste",
    "auto_apply",
    "settle_seconds",
    "compile_timeout_s",
)


def _safe_summary_scalar(value: Any) -> Any:
    """Return a short scalar for logging, or ``None`` when it is not safe/short."""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 64 else value[:61] + "..."
    return None


def _summarize_tool_arguments(arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Build a compact, non-sensitive summary of one ``tools/call`` payload.

    Only allow-listed scalars and list lengths are emitted. Full ``spec`` /
    ``screen`` / ``project`` objects and file paths stay out of the log so that
    customer data and multi-megabyte payloads never reach stderr.
    """

    args = arguments if isinstance(arguments, dict) else {}
    summary: dict[str, Any] = {}
    for key in _ARG_SUMMARY_SCALAR_KEYS:
        if key not in args:
            continue
        value = _safe_summary_scalar(args[key])
        if value is not None:
            summary[key] = value

    ops = args.get("ops")
    if isinstance(ops, list):
        summary["ops_count"] = len(ops)

    widgets = args.get("widgets")
    if isinstance(widgets, list):
        summary["widgets_count"] = len(widgets)

    screen = args.get("screen")
    if isinstance(screen, dict):
        screen_widgets = screen.get("widgets")
        if isinstance(screen_widgets, list):
            summary["widgets_count"] = len(screen_widgets)

    project = args.get("project")
    if isinstance(project, dict):
        screens = project.get("screens")
        if isinstance(screens, list):
            summary["screens_count"] = len(screens)

    steps = args.get("steps")
    if isinstance(steps, list):
        summary["steps_count"] = len(steps)

    updates = args.get("updates")
    if isinstance(updates, list):
        summary["updates_count"] = len(updates)

    spec = args.get("spec")
    if isinstance(spec, dict):
        summary["spec_source"] = "inline"
    elif isinstance(spec, str):
        summary["spec_source"] = "path"

    out_spec_path = args.get("out_spec_path")
    if isinstance(out_spec_path, str) and out_spec_path.strip():
        summary["has_out_spec_path"] = True

    return summary


def _tool_needs_desktop_bridge(name: str, arguments: dict[str, Any]) -> bool:
    """Return True if an MCP tool benefits from proxying through the Desktop Bridge."""
    if name in LOCAL_ONLY_TOOLS:
        return False
    if name == "itp_import_design":
        return bool(arguments.get("auto_apply", False))
    if name == "itp_import_session":
        return str(arguments.get("action") or "").strip().lower() == "compile" and bool(
            arguments.get("auto_apply", False)
        )
    return True

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "itp_get_environment",
        "description": (
            "Detect local Inovance InoTouchPad (ITP) version, matched protocol profile, "
            "supported widget types, running ITP window, and UIPI auto-paste readiness."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "explicit_version": {"type": "string", "description": "Optional explicit ITP version."},
                "force_profile": {"type": "string", "description": "Optional forced profile ID."},
            },
        },
    },
    {
        "name": "itp_inspect_clipboard",
        "description": (
            "Read and inspect the live Windows clipboard for InoTouchPad widgets, version XML, "
            "project name, and properties."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "itp_validate_screen",
        "description": (
            "Validate a Canonical HMI ScreenSpec JSON (bounds, overlaps, touch target size, "
            "QSS syntax, and target ITP version widget support) without modifying the clipboard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen": SCREEN_SPEC_JSON_SCHEMA,
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
                "backend": {
                    "type": "string",
                    "enum": ["file", "clipboard"],
                    "description": "Optional execution backend for plan-capability checks.",
                },
            },
            "required": ["screen"],
        },
    },
    {
        "name": "itp_apply_screen",
        "description": (
            "Compile a Canonical ScreenSpec JSON into the detected ITP version's Qt QDataStream "
            "clipboard format, write to Windows clipboard, and optionally auto-focus InoTouchPad "
            "to send Ctrl+V and capture a PNG screenshot for visual inspection."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen": SCREEN_SPEC_JSON_SCHEMA,
                "mode": {
                    "type": "string",
                    "enum": ["auto_paste", "clipboard_only"],
                    "default": "auto_paste",
                },
                "paste_scope": {
                    "type": "string",
                    "enum": ["widgets", "whole_screen"],
                    "default": "widgets",
                },
                "paste_strategy": {
                    "type": "string",
                    "enum": ["batch", "widget_by_widget"],
                    "default": "batch",
                },
                "step_delay_seconds": {
                    "type": "number",
                    "default": 0.18,
                    "description": "Delay between individual widgets in widget_by_widget mode.",
                },
                "capture_screenshot": {"type": "boolean", "default": True},
                "inline_images": {
                    "type": "string",
                    "enum": ["summary", "all", "none"],
                    "default": "summary",
                    "description": (
                        "How many captured screenshots to inline as base64 image blocks: "
                        "'summary' (at most max_inline_images, default 2), 'all', or 'none'. "
                        "All screenshot file paths are always included in the JSON payload."
                    ),
                },
                "max_inline_images": {
                    "type": "integer",
                    "default": 2,
                    "description": "Maximum inline screenshots when inline_images='summary'.",
                },
                "screen_targets": {
                    "type": "object",
                    "description": "Optional screen alias -> [screen_id, screen_name] lookup map for navigation buttons.",
                },
                "popup_targets": {
                    "type": "object",
                    "description": "Optional popup alias -> [popup_id, popup_name] lookup map for ShowPopup/HidePopup.",
                },
                "template_targets": {
                    "type": "object",
                    "description": "Optional template alias -> [template_id, template_name] lookup map for templateIds.",
                },
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
            },
            "required": ["screen"],
        },
    },
    {
        "name": "itp_launch_itp",
        "description": (
            "Launch InoTouchPad on the user's interactive Windows desktop (via the Desktop Bridge) "
            "with its install directory as working directory, optionally opening a `.hmiproj` file, "
            "and wait until the main window is ready for auto-paste and visual verification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Optional `.hmiproj` path to open directly in InoTouchPad.",
                },
                "exe_path": {
                    "type": "string",
                    "description": "Optional override path to `InoTouchPad.exe` (auto-discovered if omitted).",
                },
                "wait_seconds": {
                    "type": "number",
                    "default": 30.0,
                    "description": "Maximum seconds to wait for the InoTouchPad main window to become ready.",
                },
                "focus_if_running": {
                    "type": "boolean",
                    "default": True,
                    "description": "Focus the existing window if InoTouchPad is already open.",
                },
            },
        },
    },
    {
        "name": "itp_focus_window",
        "description": (
            "Bring the target InoTouchPad window to the foreground (and optionally click the canvas) "
            "so it is ready for pasting or visual inspection."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "description": "Optional project window filter."},
                "click_canvas": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "itp_close_itp",
        "description": (
            "Save (default) and close the InoTouchPad window that owns a specific .hmiproj project. "
            "Matches the project by window title/path, refuses ambiguous matches or UIPI mismatches, "
            "handles save-confirmation dialogs, and verifies the process exited. Requires the UIAccess "
            "Desktop Bridge when InoTouchPad runs elevated."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Project .hmiproj path whose ITP window should be closed.",
                },
                "save": {
                    "type": "boolean",
                    "default": True,
                    "description": "Send Ctrl+S before closing; false discards unsaved changes.",
                },
                "hwnd": {
                    "type": "integer",
                    "description": "Optional exact window handle when multiple windows match.",
                },
                "pid": {
                    "type": "integer",
                    "description": "Optional exact process id when multiple windows match.",
                },
                "save_timeout_s": {"type": "number", "default": 8.0},
                "close_timeout_s": {"type": "number", "default": 15.0},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "itp_undo",
        "description": (
            "Focus InoTouchPad and send Ctrl+Z to undo the last pasted widgets, optionally "
            "capturing a verification screenshot."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "capture_screenshot": {"type": "boolean", "default": False},
                "project_name": {"type": "string", "description": "Optional project window filter."},
            },
        },
    },
    {
        "name": "itp_capture_canvas",
        "description": "Capture a PNG screenshot of the currently visible InoTouchPad window.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "label": {"type": "string", "default": "canvas"},
                "project_name": {"type": "string", "description": "Optional project window filter."},
            },
        },
    },
    {
        "name": "itp_probe_clipboard_version",
        "description": (
            "Probe the current ITP clipboard payload against the baseline profile (V1R7C03SPC2) "
            "and return a structured compatibility diff report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "baseline": {"type": "string", "default": "V1R7C03SPC2"},
            },
        },
    },
    {
        "name": "itp_list_screens",
        "description": (
            "Inspect the active InoTouchPad Project Tree and return all existing screens "
            "(with integer screen_id, 5-digit ID string, and screen name)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_name": {"type": "string", "description": "Optional project window filter."},
            },
        },
    },
    {
        "name": "itp_open_screen",
        "description": (
            "Double-click an existing screen, popup, or template in the InoTouchPad Project Tree "
            "by ID or name to open it in the editor."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": ["integer", "string"], "description": "Screen ID (e.g. 1 or '00001') or screen name."},
                "screen_kind": {
                    "type": "string",
                    "enum": ["normal", "popup", "template", "any"],
                    "default": "normal",
                },
                "project_name": {"type": "string"},
            },
            "required": ["target"],
        },
    },
    {
        "name": "itp_validate_project",
        "description": (
            "Validate a multi-screen Canonical ProjectSpec JSON (screen keys, navigation link integrity, "
            "reachability, bounds, and widget compatibility) without modifying the clipboard."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": PROJECT_SPEC_JSON_SCHEMA,
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
                "backend": {
                    "type": "string",
                    "enum": ["file", "clipboard"],
                    "description": "Optional execution backend for plan-capability checks.",
                },
            },
            "required": ["project"],
        },
    },
    {
        "name": "itp_apply_project",
        "description": (
            "Orchestrate creation of a multi-screen mutually linked HMI project in InoTouchPad: "
            "seeds screens in the Project Tree to capture real screen IDs, then populates cross-screen "
            "navigation buttons and optionally captures screenshots of each screen."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": PROJECT_SPEC_JSON_SCHEMA,
                "mode": {
                    "type": "string",
                    "enum": ["auto_paste", "clipboard_only"],
                    "default": "auto_paste",
                },
                "capture_screenshot": {"type": "boolean", "default": True},
                "inline_images": {
                    "type": "string",
                    "enum": ["summary", "all", "none"],
                    "default": "summary",
                    "description": (
                        "How many captured screenshots to inline as base64 image blocks: "
                        "'summary' (at most max_inline_images, default 2), 'all', or 'none'. "
                        "All screenshot file paths are always included in the JSON payload."
                    ),
                },
                "max_inline_images": {
                    "type": "integer",
                    "default": 2,
                    "description": "Maximum inline screenshots when inline_images='summary'.",
                },
                "screen_targets": {
                    "type": "object",
                    "description": "Optional screen alias -> [screen_id, screen_name] lookup map for navigation buttons.",
                },
                "popup_targets": {
                    "type": "object",
                    "description": "Optional popup alias -> [popup_id, popup_name] lookup map for ShowPopup/HidePopup.",
                },
                "template_targets": {
                    "type": "object",
                    "description": "Optional template alias -> [template_id, template_name] lookup map for templateIds.",
                },
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "itp_import_session",
        "description": (
            "Stateful, guided design-import state machine for external design MCPs (`source='ardot'`) "
            "AND bitmap screenshots / UI images (`source='image'`). ALWAYS prefer this tool over "
            "hand-writing ScreenSpec JSON from screenshots or guessing coordinates. "
            "For `source='ardot'`: `start` -> execute returned `next_required_call` -> `submit` raw tool "
            "output or JSONL download URL (auto-downloads HTTP JSONL, stitches truncated subtrees, "
            "fetches styles) -> `compile`. "
            "For `source='image'`: `start(source='image', image_path=..., canvas=...)` (if target HMI "
            "resolution is unknown and the image is not an exact standard HMI size, omit `canvas` so "
            "the tool returns `CANVAS_SIZE_REQUIRED` and asks the user instead of guessing) -> inspects "
            "measured `layout_blueprint` + inline `annotated_ruler.png` -> optionally `submit(artifact='crops')` "
            "to cut lossless icon PNGs (`<img src='assets/<name>.png'>` -> native `GraphicsView`) -> "
            "`submit(artifact='html')` (renders in headless Edge and gates on pixel diff with an inline "
            "3-panel diff heatmap until aligned) -> `compile(out_hmiproj_dir=..., verify=true)`. "
            "If `compile` returns `WIDGET_TYPE_CONFIRMATION_REQUIRED`, the engine is unsure about some "
            "widget types (button vs text, editable vs read-only number field): ask the user about each "
            "entry in `questions[]`, then `submit(artifact='decisions', data={'decisions': [{'id': 'q01', "
            "'hmi_type': 'button'}]})` and compile again — or pass `accept_defaults=true` only after the "
            "user agrees to all recommendations."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "status", "submit", "compile"],
                    "description": "State machine action: start a session, check status, submit an artifact, or compile.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by action='start' (required for status/submit/compile).",
                },
                "source": {
                    "type": "string",
                    "enum": ["ardot", "image"],
                    "default": "ardot",
                    "description": "Design source adapter for action='start': 'ardot' (vector design MCP) or 'image' (guided bitmap-to-HMI workflow).",
                },
                "file_url": {
                    "type": "string",
                    "description": "Design file URL (for source='ardot' action='start'; Ardot ?node_id=... is auto-extracted).",
                },
                "image_path": {
                    "type": "string",
                    "description": "Local PNG/JPEG/WEBP/BMP file path (required for source='image' action='start').",
                },
                "node_id": {
                    "type": "string",
                    "description": "Optional target frame/page node ID (overrides URL node_id for source='ardot').",
                },
                "artifact": {
                    "type": "string",
                    "enum": ["tree", "subtree", "layout", "visual_props", "styles", "dev_css", "crops", "html", "decisions"],
                    "description": "Artifact kind being submitted (required for action='submit'). Use 'crops' or 'html' for source='image'.",
                },
                "data": {
                    "type": ["object", "array", "string"],
                    "description": "Raw design MCP response (ardot), crop box list [{name,x,y,width,height}] (image/crops), or full HTML text (image/html).",
                },
                "url": {
                    "type": "string",
                    "description": "Optional HTTP(S) JSONL/JSON download URL (downloaded automatically by itpeasy).",
                },
                "path": {
                    "type": "string",
                    "description": "Optional local JSON/JSONL/HTML file path for action='submit' (or fallback image path on source='image' start).",
                },
                "canvas": {
                    "type": ["string", "object"],
                    "description": "Target ITP canvas size ('1024x768' or {'width': 1024, 'height': 768}). For source='image', omit when unknown to trigger user confirmation if non-standard.",
                },
                "max_diff_ratio": {
                    "type": "number",
                    "default": 0.14,
                    "description": "Maximum allowed global pixel diff ratio (0..1) for source='image' HTML diff gate.",
                },
                "max_worst_zone_diff": {
                    "type": "number",
                    "default": 0.34,
                    "description": "Maximum allowed worst 8x6 zone pixel diff ratio (0..1) for source='image' HTML diff gate.",
                },
                "max_refine_rounds": {
                    "type": "integer",
                    "default": 3,
                    "description": "Maximum HTML refinement rounds before unlocking compile with warning (source='image').",
                },
                "aspect_policy": {
                    "type": "string",
                    "enum": ["auto", "contain", "stretch"],
                    "default": "auto",
                    "description": "Normalization aspect policy for source='image': 'auto' preserves proportions (contain) whenever aspect ratio differs >6% so circles/icons never squash.",
                },
                "auto_trim_margins": {
                    "type": "boolean",
                    "default": True,
                    "description": "Conservatively trim solid uniform outer letterbox/bezel bars around screenshots before blueprint measurement (source='image').",
                },
                "inline_images": {
                    "type": "boolean",
                    "default": True,
                    "description": "Attach annotated ruler / 3-panel diff heatmap / simulator screenshots inline as MCP image blocks.",
                },
                "fit_mode": {
                    "type": "string",
                    "enum": ["strict", "fit", "stretch", "preserve"],
                    "default": "strict",
                },
                "theme": {
                    "type": "string",
                    "enum": ["industrial_light_blue", "dark_scada", "clean_gray"],
                    "default": "industrial_light_blue",
                },
                "project_name": {"type": "string"},
                "target_version": {"type": "string"},
                "out_spec_path": {
                    "type": "string",
                    "description": "Optional destination path to write the compiled Canonical DSL spec JSON (compile).",
                },
                "out_hmiproj_dir": {
                    "type": "string",
                    "description": "Optional output directory to directly rebuild an encrypted .hmiproj from the compiled spec (compile).",
                },
                "base_project": {
                    "type": "string",
                    "description": "Optional base .hmiproj template path when out_hmiproj_dir is set (auto-discovered if omitted).",
                },
                "force": {"type": "boolean", "default": True},
                "allow_unsafe_widgets": {"type": "boolean", "default": False},
                "verify": {
                    "type": "boolean",
                    "default": False,
                    "description": "When out_hmiproj_dir is set, automatically run hidden-desktop compile & HMISimulator screenshot verification.",
                },
                "auto_compile": {"type": "boolean", "default": True},
                "force_compile": {"type": "boolean", "default": True},
                "compile_timeout_s": {"type": "number", "default": 90.0},
                "verify_output_dir": {"type": "string"},
                "strict_fidelity": {
                    "type": "boolean",
                    "default": True,
                    "description": "Fail compile when visible nodes lack valid geometry bounds.",
                },
                "allow_incomplete": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass completeness gate (not recommended; default false).",
                },
                "include_spec": {
                    "type": "boolean",
                    "description": "Include full spec_dict in compile response (defaults to false when out_hmiproj_dir is set).",
                },
                "auto_apply": {"type": "boolean", "default": False},
                "mode": {"type": "string", "enum": ["auto_paste", "clipboard_only"], "default": "auto_paste"},
                "capture_screenshot": {"type": "boolean", "default": False},
                "accept_defaults": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, accept all recommended widget type decisions and skip the user-confirmation gate.",
                },
            },
        },
    },
    {
        "name": "itp_import_design",
        "description": (
            "Run the 7-stage external design import workflow to convert Tencent Ardot (JSON/JSONL + "
            "capture_layout + optional extra_props/dev_css/styles), Figma (scene JSON + styles), "
            "Google Stitch (HTML/Tailwind/ZIP/get_screen via headless DOM extraction), or HTML/CSS "
            "into validated itpeasy HMI ScreenSpec/ProjectSpec DSL with truncation/Auto-Layout gates, "
            "visual fidelity audit, and strict canvas size checking."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "payload": {
                    "type": ["object", "array", "string"],
                    "description": "Design payload (Ardot batch_read JSON/JSONL, Figma JSON, Stitch get_screen dict, HTML string, or file/ZIP path).",
                },
                "path": {"type": "string", "description": "Optional local path to design file/directory/ZIP (alternative to payload)."},
                "layout": {
                    "type": ["object", "array", "string"],
                    "description": "Optional Ardot capture_layout(problemsOnly=false) JSON/JSONL/path to merge exact Auto Layout pixel bounds.",
                },
                "extra_props": {
                    "type": ["object", "array", "string"],
                    "description": (
                        "Optional supplementary visual properties JSON/JSONL/path: Ardot batch_read(properties=[...]), "
                        "extra fetched subtrees for truncated children='...' stitching, use_dev_mode(generate_css) results, "
                        "or fetch_styles payloads."
                    ),
                },
                "dev_css": {
                    "type": ["object", "array", "string"],
                    "description": "Optional Ardot use_dev_mode(action='generate_css') JSON/path to merge resolved CSS colors, font sizes, borders, and corner radii.",
                },
                "styles": {
                    "type": ["object", "array", "string"],
                    "description": "Optional Ardot fetch_styles / Figma styles JSON/path to resolve fillStyleId/strokeStyleId/textStyleId references.",
                },
                "source": {
                    "type": "string",
                    "enum": ["auto", "ardot", "stitch", "figma", "html", "vector_tree"],
                    "default": "auto",
                },
                "canvas": {
                    "type": ["string", "object"],
                    "default": "1024x768",
                    "description": "Target HMI canvas size ('1024x768' or {width, height}).",
                },
                "fit_mode": {
                    "type": "string",
                    "enum": ["strict", "fit", "stretch", "preserve"],
                    "default": "strict",
                },
                "use_browser": {"type": "boolean", "default": True},
                "stop_after": {
                    "type": "string",
                    "enum": ["detect_source", "extract_ir", "canvas_guard", "normalize_ir", "map_to_dsl", "validate_dsl", "apply_to_itp"],
                    "default": "validate_dsl",
                },
                "auto_apply": {"type": "boolean", "default": False},
                "mode": {"type": "string", "enum": ["auto_paste", "clipboard_only"], "default": "auto_paste"},
                "capture_screenshot": {"type": "boolean", "default": False},
                "project_name": {"type": "string"},
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
            },
        },
    },
    {
        "name": "itp_doctor",
        "description": (
            "Run a read-only environment self-check covering Python, detected InoTouchPad version "
            "and install path, offline .hmiproj backend readiness (sqlite3.dll, 32-bit PowerShell), "
            "optional UIAccess Desktop Bridge status, and OCR/browser capabilities."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "explicit_version": {"type": "string", "description": "Optional explicit ITP version."},
                "force_profile": {"type": "string", "description": "Optional forced profile ID."},
                "probe_bridge": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "itp_plan_backend",
        "description": (
            "Deterministically choose between the offline .hmiproj file backend and the live "
            "clipboard backend using the project routing policy: open target project -> clipboard; "
            "closed target project or brand-new project -> file backend; if file-backend prerequisites "
            "(e.g. sqlite3.dll, base_project) are missing -> automatically downgrade to "
            "clipboard backend with clear reasons and next_steps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "intent": {
                    "type": "string",
                    "enum": [
                        "auto",
                        "new_project",
                        "new_screens",
                        "append_widgets",
                        "edit_existing_screen",
                        "visual_iterate",
                    ],
                    "default": "auto",
                    "description": "High-level user task intent.",
                },
                "project_path": {
                    "type": "string",
                    "description": "Optional on-disk .hmiproj path if the user named an existing project.",
                },
                "project_name": {
                    "type": "string",
                    "description": "Optional project name to match against open InoTouchPad window titles.",
                },
                "base_project": {
                    "type": "string",
                    "description": "Optional donor base .hmiproj for new-project file rebuilds.",
                },
                "spec": {
                    "type": "object",
                    "description": "Optional ScreenSpec/ProjectSpec JSON to include capability_issues for the chosen backend.",
                },
            },
        },
    },
    {
        "name": "itp_list_device_models",
        "description": (
            "List the locally installed InoTouchPad physical-device models parsed from "
            "<vendor_dir>/UnifiedDevices/PhysicalDevices/deviceType.xml, including resolution, "
            "series, registered device-template status, and calibrated DeviceType. Use this to "
            "confirm the exact model before creating a project."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "series": {
                    "type": "string",
                    "description": "Optional series filter (e.g. IT7000, ITS7000, APSeries).",
                },
                "resolution": {
                    "type": "string",
                    "description": "Optional 'WxH' filter, matching landscape or rotated resolution.",
                },
                "query": {
                    "type": "string",
                    "description": "Optional case-insensitive model-name substring.",
                },
            },
        },
    },
    {
        "name": "itp_register_device_template",
        "description": (
            "Register a blank InoTouchPad project folder as the reusable template for one device "
            "model. Copies the whole project directory into the per-user device-template registry, "
            "validates the model resolution against the vendor catalog, and records the model's "
            "DeviceType for exact offline new-project rebuilds. action='remove' deletes a template."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["register", "list", "remove"],
                    "default": "register",
                },
                "model": {
                    "type": "string",
                    "description": "Device model name from itp_list_device_models (e.g. 'IT7150E').",
                },
                "project_path": {
                    "type": "string",
                    "description": "Blank .hmiproj file or its project directory (for action='register').",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Replace an existing template for the same model.",
                },
                "delete_files": {
                    "type": "boolean",
                    "default": True,
                    "description": "For action='remove', also delete the copied template folder.",
                },
            },
        },
    },
    {
        "name": "itp_widget_schema",
        "description": (
            "Inspect BOTH the Canonical DSL v1.0 contract (exact top-level fields `type`, `x`, `y`, "
            "`width`, `height`, `text`, `font_size`, `color`, `bg_color`, `border_*`, variants, and a "
            "copy-pasteable JSON example) AND the recovered Qt 4.8.6 native `extra` properties, enums, "
            "signals, and context-dependent crash flags for all 59 supported ITP widgets. Omit 'kind' "
            "to list all 59 kinds; pass a DSL kind (e.g. 'text', 'button', 'number_field', 'gauge') "
            "or native Qt class (e.g. 'TrendView') for full detail."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "description": "Optional DSL widget kind or native ITP Qt class name.",
                },
                "target_version": {"type": "string"},
                "force_profile": {"type": "string"},
            },
        },
    },
    {
        "name": "itp_hmiproj_info",
        "description": (
            "Offline read-only inspection of an encrypted InoTouchPad .hmiproj file: returns header "
            "metadata, SQLite integrity status, table counts, all 5-kind screens (normal, "
            "template, popup, screen_in_screen, keyboard), and the project variable list "
            "(Tags count + names/items with TagList group_id/group_name). tag_query accepts a "
            "short name (Application.HMI.<name> is matched by suffix) or the full name; large "
            "projects page the list with tag_offset/tag_limit. Requires local InoTouchPad sqlite3.dll."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to the .hmiproj file."},
                "include_tags": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include the variable overview (tags_count + tags).",
                },
                "tag_query": {
                    "type": "string",
                    "description": "Optional short/full variable name filter (case-insensitive).",
                },
                "tag_offset": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "Paging offset into the (filtered) variable list.",
                },
                "tag_limit": {
                    "type": "integer",
                    "default": 200,
                    "minimum": 1,
                    "maximum": 5000,
                    "description": "Maximum variables returned in names/items (tags_count stays total).",
                },
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "itp_hmiproj_export",
        "description": (
            "Offline export of an existing encrypted .hmiproj file (or a single screen_id) into "
            "Canonical ProjectSpec/ScreenSpec DSL JSON and optional .provenance.json sidecar for "
            "lossless editing and rebuild."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Path to the source .hmiproj file."},
                "out_spec_path": {
                    "type": "string",
                    "description": "Optional path to write the exported DSL JSON (and .provenance.json).",
                },
                "screen_id": {
                    "type": "integer",
                    "description": "Optional ScreenList.Id to export only one screen.",
                },
                "include_provenance": {"type": "boolean", "default": True},
                "include_spec": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include the exported spec JSON inline in the tool response (set false for large projects when out_spec_path is set).",
                },
                "include_engineering_data": {
                    "type": "boolean",
                    "default": True,
                    "description": "When exporting a full project, also export Connections, Tags, and Alarms into the Canonical ProjectSpec.",
                },
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "itp_hmiproj_rebuild",
        "description": (
            "Offline rebuild of an encrypted .hmiproj project copy from a Canonical ProjectSpec "
            "(either a file path or an inline JSON object). Supports source-preserving mode "
            "(source_project set) or compiled from-spec mode (source_project omitted, base_project "
            "required). Never overwrites the source or protected vendor directories; blocks the 13 "
            "context-dependent crash widget classes by default unless allow_unsafe_widgets=true. "
            "Source-mode rebuilds also refuse a spec that omits visible base screens (which would "
            "be cleared) unless allow_partial=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {
                    "oneOf": [
                        PROJECT_SPEC_JSON_SCHEMA,
                        SCREEN_SPEC_JSON_SCHEMA,
                        {"type": "string", "description": "Path to a ProjectSpec/ScreenSpec JSON file."},
                    ],
                    "description": "Canonical ProjectSpec/ScreenSpec JSON object (with top-level widget x/y/width/height/type) or path to a spec JSON file.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Target directory for the rebuilt .hmiproj copy (must not be source/protected).",
                },
                "source_project": {
                    "type": "string",
                    "description": "Optional source .hmiproj file for byte-preserving widget copy mode.",
                },
                "base_project": {
                    "type": "string",
                    "description": (
                        "Base .hmiproj template project for compiled rebuilds. Optional when InoTouchPad "
                        "is installed locally: auto-discovers a read-only official sample under <vendor_dir>/examples/."
                    ),
                },
                "project_name": {
                    "type": "string",
                    "description": (
                        "Optional output project name for new builds. Defaults to the spec's "
                        "`project_name`. Renames the output .hmiproj, the metadata Name property, "
                        "and the copied projectInfo.xml."
                    ),
                },
                "force": {"type": "boolean", "default": False},
                "allow_unsafe_widgets": {"type": "boolean", "default": False},
                "allow_partial": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Source-mode safety gate (default false): abort before writing when the "
                        "spec does not list visible screens of source/base that the clear pass "
                        "would delete. Set true to keep the legacy clear-everything behaviour."
                    ),
                },
                "align_z_value": {"type": "boolean", "default": False},
                "acknowledge_itp_open": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass the ITP_PROJECT_OPEN guard when the output project is open in InoTouchPad. Prefer itp_close_itp first.",
                },
            },
            "required": ["spec", "out_dir"],
        },
    },
    {
        "name": "itp_hmiproj_patch",
        "description": (
            "Apply non-destructive surgical patch operations to an existing encrypted .hmiproj copy "
            "(untouched tables and untouched controls stay 100% byte-identical, verified by before/after SHA-256 audit). "
            "Supported ops: set_control_text, move_control, delete_control, rename_screen, set_connection_ip, "
            "set_tag_start_value, update_tag_address, rename_tag, bind_control_tag, "
            "bind_screen_navigation, set_screen_bg_color, sync_devxml. "
            "sync_devxml imports an external PLC <Symbolconfiguration> XML into DevXml/<connId>.xml, audits existing "
            "HMI tags against the new XML, backfills missing TagsMapping rows, optionally pre-imports symbols[], and "
            "makes new symbols immediately bindable by subsequent bind_control_tag ops in the same batch. "
            "delete_control removes one widget row plus its ScreenScene i18n/function rows. "
            "bind_control_tag accepts optional write_tag_mode=2|3 (toggle/momentary) for BitButton and "
            "auto-imports a missing variable from DevXml/*.xml into Tags + TagsMapping for *TagsAccess connections."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Source .hmiproj path (never modified in place)."},
                "out_path": {"type": "string", "description": "Destination .hmiproj output path."},
                "ops": {
                    "type": "array",
                    "description": "Ordered list of surgical patch operations (each object requires 'op' plus operation fields).",
                    "items": {
                        "type": "object",
                        "required": ["op"],
                        "properties": {
                            "op": {
                                "type": "string",
                                "enum": [
                                    "set_control_text",
                                    "move_control",
                                    "delete_control",
                                    "rename_screen",
                                    "set_connection_ip",
                                    "set_tag_start_value",
                                    "update_tag_address",
                                    "rename_tag",
                                    "bind_control_tag",
                                    "bind_screen_navigation",
                                    "set_screen_bg_color",
                                    "sync_devxml",
                                ],
                            },
                        },
                    },
                },
                "force": {"type": "boolean", "default": False},
                "copy_project_dir": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "When true (default), also copy projectInfo.xml, version, iot.ini, alarmtable.db, "
                        "logo.* and resource folders beside out_path so the output can be compiled directly; "
                        "pass false to publish only the .hmiproj file."
                    ),
                },
                "acknowledge_itp_open": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass the ITP_PROJECT_OPEN guard when the output project is open in InoTouchPad. Prefer itp_close_itp first.",
                },
            },
            "required": ["project_path", "out_path", "ops"],
        },
    },
    {
        "name": "itp_hmiproj_append",
        "description": (
            "Incrementally append a normal screen or widgets to a copy of an existing encrypted "
            ".hmiproj project. Unlike rebuild (whole project) and patch (existing properties), "
            "this adds new rows while every pre-existing ScreenList/Screen/Connections/Tags/i18n "
            "row stays byte-for-byte unchanged, verified by a per-table SHA-256 row audit. "
            "action='screen' creates one normal screen (widgets + i18n + images); "
            "action='widgets' appends widgets to an existing screen. Navigation targets resolve "
            "by existing screen name/id; tag bindings resolve against existing Tags.Name rows and "
            "auto-import missing symbolic tags from DevXml/*.xml for *TagsAccess connections. "
            "Popups/templates/screen-in-screens/keyboards are not supported."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["screen", "widgets"],
                    "description": "Append one normal screen or widgets to an existing screen.",
                },
                "base_project": {
                    "type": "string",
                    "description": "Base .hmiproj file (read-only; never modified).",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Destination project directory (new, or an existing copy with force=true).",
                },
                "screen": {
                    **SCREEN_SPEC_JSON_SCHEMA,
                    "description": (
                        "Single normal ScreenSpec to append (action='screen'). "
                        "screen_kind must be 'normal'; widgets keep bottom-to-top Z order."
                    ),
                },
                "widgets": {
                    **SCREEN_SPEC_JSON_SCHEMA["properties"]["widgets"],
                    "description": "WidgetSpec list to append to the target screen (action='widgets').",
                },
                "target": {
                    "oneOf": [
                        {"type": "string", "description": "Existing screen name."},
                        {"type": "integer", "description": "Existing ScreenList.Id."},
                    ],
                    "description": "Target screen for action='widgets'.",
                },
                "tag_bindings": {
                    "type": "array",
                    "description": "action='screen': bind appended widgets to existing project tags.",
                    "items": {
                        "type": "object",
                        "required": ["widget", "tag"],
                        "properties": {
                            "widget": {"type": "string"},
                            "tag": {"type": "string"},
                        },
                    },
                },
                "bindings": {
                    "type": "array",
                    "description": "action='widgets': bind appended widgets to existing project tags.",
                    "items": {
                        "type": "object",
                        "required": ["widget", "tag"],
                        "properties": {
                            "widget": {"type": "string"},
                            "tag": {"type": "string"},
                        },
                    },
                },
                "devxml_path": {
                    "type": "string",
                    "description": (
                        "Optional external PLC <Symbolconfiguration> XML path to sync into "
                        "DevXml/<connId>.xml before resolving tag bindings (allows syncing new "
                        "PLC symbols and binding newly appended widgets in one atomic call)."
                    ),
                },
                "devxml_connection": {
                    "oneOf": [
                        {"type": "string", "description": "Target *TagsAccess connection name."},
                        {"type": "integer", "description": "Target *TagsAccess Connections.Id."},
                    ],
                    "description": "Optional target *TagsAccess connection when devxml_path is set (auto-selected if unique).",
                },
                "project_name": {
                    "type": "string",
                    "description": "Optional output .hmiproj file name (defaults to the base project name).",
                },
                "force": {"type": "boolean", "default": False},
                "acknowledge_itp_open": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass the ITP_PROJECT_OPEN guard when the output project is open in InoTouchPad. Prefer itp_close_itp first.",
                },
            },
            "required": ["action", "base_project", "out_dir"],
        },
    },
    {
        "name": "itp_hmiproj_verify",
        "description": (
            "Inspect official InoTouchPad compile artifacts (obj/*.sr, runtime.ini/db/bin) for a project "
            "directory, optionally auto-compile silently via InoTouchPad.exe on a hidden desktop "
            "(auto_compile=true), and run HMISimulator.exe on a hidden Windows desktop (zero foreground/mouse "
            "disruption) to capture PNG screenshots and verify click reactions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {
                    "type": "string",
                    "description": "Project directory (or .hmiproj file path) to inspect/compile/simulate.",
                },
                "run_simulator": {
                    "type": "boolean",
                    "default": True,
                    "description": "If false, stop after inspecting (and optionally auto-compiling) artifacts.",
                },
                "auto_compile": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "When true, silently launch InoTouchPad.exe on a hidden desktop (RunAsInvoker + F5) "
                        "to build runtime.bin whenever compile artifacts are missing (or force_compile=true)."
                    ),
                },
                "force_compile": {
                    "type": "boolean",
                    "default": False,
                    "description": "With auto_compile=true, force a fresh recompile even if runtime.bin already exists.",
                },
                "compile_timeout_s": {"type": "number", "default": 90.0},
                "steps": {
                    "type": "array",
                    "description": "Optional scripted steps (capture / click / wait) executed on the simulator window.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "action": {"type": "string", "enum": ["capture", "click", "wait"]},
                            "x": {"type": "integer"},
                            "y": {"type": "integer"},
                            "wait_s": {"type": "number", "default": 0.6},
                        },
                    },
                },
                "output_dir": {"type": "string", "description": "Optional directory to save captured PNG screenshots."},
                "screen_size": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Optional [width, height] HMI canvas size for viewport click offset.",
                },
                "window_timeout_s": {"type": "number", "default": 30.0},
                "settle_seconds": {"type": "number", "default": 2.0},
                "inline_images": {"type": "boolean", "default": True},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "itp_hmiproj_i18n",
        "description": (
            "Export, audit completeness of, or batch-update 32-language i18n translations in an encrypted "
            ".hmiproj file without modifying untouched language columns."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Source .hmiproj path."},
                "action": {
                    "type": "string",
                    "enum": ["export", "audit", "apply"],
                    "default": "export",
                },
                "out_path": {"type": "string", "description": "Output .hmiproj path (required when action='apply')."},
                "updates": {
                    "type": "array",
                    "description": "Translation updates for action='apply' (each targets entry_id or screen+control+prop_name with translations dict).",
                    "items": {"type": "object"},
                },
                "required_langs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Required language codes for action='audit' (e.g. ['zh_CN', 'en_US']).",
                },
                "class_names": {"type": "array", "items": {"type": "string"}},
                "include_system": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "itp_lint_qtscript",
        "description": (
            "Static linter for Inovance InoTouchPad QtScript (Qt 4.8 ECMAScript 3/5) catching 9 verified "
            "vendor compiler/runtime traps (for-header var/let, ES6 syntax, Bit === 1 strict compare, "
            "SmartTags assignment quirks, unknown tags, reserved names) before writing ScriptList."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "QtScript function body source code."},
                "script_name": {"type": "string", "default": "<script>"},
                "known_tags": {
                    "type": "object",
                    "description": "Optional mapping of tag_name -> data_type (e.g. {'RunFlag': 'Bit', 'Speed': 'Float'}).",
                },
                "params": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["source"],
        },
    },
    {
        "name": "itp_hmiproj_configure",
        "description": (
            "Read or atomically write industrial engineering subsystems in an encrypted .hmiproj copy: "
            "scripts (ScriptList with automatic QtScript lint), schedulers (Schedulers + function TableId=-1), "
            "data_logs/alarm_logs (DataLogs/AlarmLogs + Tags.DataLogId), trends (Trends), "
            "recipes (RecipeList/Elements/DataRecords), and mqtt (broker XML + Publish/Subscribe/IOT topics)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {"type": "string", "description": "Source .hmiproj path."},
                "action": {"type": "string", "enum": ["read", "write"], "default": "read"},
                "out_path": {"type": "string", "description": "Destination .hmiproj path (required for action='write')."},
                "scripts": {"type": "array", "items": {"type": "object"}},
                "schedulers": {"type": "array", "items": {"type": "object"}},
                "data_logs": {"type": "array", "items": {"type": "object"}},
                "alarm_logs": {"type": "array", "items": {"type": "object"}},
                "trends": {"type": "array", "items": {"type": "object"}},
                "recipes": {"type": "array", "items": {"type": "object"}},
                "mqtt": {"type": "object"},
                "strict_lint": {"type": "boolean", "default": True},
                "replace_existing": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
            },
            "required": ["project_path"],
        },
    },
    {
        "name": "itp_import_point_table",
        "description": (
            "Parse and strictly validate a CSV, TSV, or JSON PLC point table across all 18 verified vendor "
            "drivers (enforcing per-driver register address syntax, read-only PLC input protection for "
            "command/setpoint roles, and duplicate address checks). Symbolic *TagsAccess connections "
            "deduplicate by variable name instead of symbolic type address (BOOL/LREAL/...). Supports mode='parse' (emit DSL JSON), "
            "mode='merge_spec' (merge into ProjectSpec and validate), or mode='apply_hmiproj' "
            "(write Connections/Tags/widget tag bindings into an encrypted .hmiproj copy)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": ["string", "object"],
                    "description": "Path to a CSV/TSV/JSON file, raw CSV/TSV/JSON text, or parsed JSON object.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["parse", "merge_spec", "apply_hmiproj"],
                    "default": "parse",
                },
                "format": {
                    "type": "string",
                    "enum": ["auto", "csv", "tsv", "json"],
                    "default": "auto",
                },
                "default_connection": {
                    "type": "object",
                    "description": "Optional fallback ConnectionSpec object for CSV rows that omit connection/driver.",
                },
                "project_spec": {
                    "type": ["object", "string"],
                    "description": "Target ProjectSpec dict or JSON file path (required for mode='merge_spec').",
                },
                "project_path": {
                    "type": "string",
                    "description": "Source .hmiproj path (required for mode='apply_hmiproj').",
                },
                "out_path": {
                    "type": "string",
                    "description": "Output .hmiproj path (required for mode='apply_hmiproj').",
                },
                "update_existing": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "acknowledge_itp_open": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass the ITP_PROJECT_OPEN guard when out_path is open in InoTouchPad. Prefer itp_close_itp first.",
                },
            },
            "required": ["source"],
        },
    },
]


class MCPDispatcher:
    """Handles MCP JSON-RPC 2.0 messages directly or by proxying to an active Desktop Bridge."""

    def __init__(
        self,
        *,
        controller: BridgeController | None = None,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
        auto_start_bridge: bool = False,
        auto_bridge_url: str = DEFAULT_BRIDGE_URL,
        bridge_ensurer: Any = None,
    ) -> None:
        self.bridge_url = (bridge_url or os.environ.get("ITP_BRIDGE_URL") or "").rstrip("/") or None
        self.bridge_token = bridge_token or os.environ.get("ITP_BRIDGE_TOKEN") or None
        self.auto_start_bridge = bool(auto_start_bridge)
        self.auto_bridge_url = auto_bridge_url.rstrip("/")
        self._bridge_ensurer = bridge_ensurer or ensure_bridge_running
        self.controller = controller if controller is not None else BridgeController()

    def _proxy_to_bridge_url(
        self,
        target_url: str,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None]:
        url = f"{target_url.rstrip('/')}/mcp"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.bridge_token:
            headers["Authorization"] = f"Bearer {self.bridge_token}"
        req = urlrequest.Request(url, data=data, headers=headers, method="POST")
        opener = urlrequest.build_opener(urlrequest.ProxyHandler({}))
        try:
            with opener.open(req, timeout=600) as resp:
                if resp.status == 202:
                    return None, None
                raw = resp.read()
                return (json.loads(raw.decode("utf-8")) if raw else None), None
        except (urlerror.URLError, OSError) as exc:
            return None, f"Failed to reach ITP Desktop Bridge at {url}: {exc}"

    def _proxy_to_bridge(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        assert self.bridge_url is not None
        resp, err = self._proxy_to_bridge_url(self.bridge_url, payload)
        if err is not None:
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "error": {"code": -32000, "message": err},
            }
        return resp

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if self.bridge_url and not self.auto_start_bridge:
            method = message.get("method")
            if method == "tools/call":
                params = message.get("params") or {}
                started = time.perf_counter()
                response = self._proxy_to_bridge(message)
                ok = not (isinstance(response, dict) and "error" in response)
                self._log_tool_call(
                    str(params.get("name") or "") if isinstance(params, dict) else "",
                    started,
                    ok,
                    params.get("arguments") if isinstance(params, dict) else None,
                )
                return response
            return self._proxy_to_bridge(message)

        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        # Notifications have no `id` and expect no response
        if method == "notifications/initialized" or (
            isinstance(method, str) and method.startswith("notifications/") and req_id is None
        ):
            return None

        if method == "initialize":
            req_proto = params.get("protocolVersion") if isinstance(params, dict) else None
            negotiated = (
                req_proto
                if isinstance(req_proto, str) and req_proto in SUPPORTED_MCP_PROTOCOL_VERSIONS
                else MCP_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "itpeasy", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"resources": list_mcp_resources()},
            }

        if method == "resources/read":
            uri = str(params.get("uri") or "")
            try:
                contents = read_mcp_resource(uri)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"contents": contents},
                }
            except (KeyError, FileNotFoundError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(exc)},
                }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            arguments = dict(params.get("arguments") or {})
            started = time.perf_counter()
            outcome = {"ok": False}
            try:
                if self.auto_start_bridge and _tool_needs_desktop_bridge(tool_name, arguments):
                    resolved_url, _health, ensure_err = self._bridge_ensurer(
                        explicit_url=self.bridge_url,
                        token=self.bridge_token,
                        auto_discover=True,
                        auto_start_uiaccess=True,
                        default_url=self.auto_bridge_url,
                    )
                    if resolved_url:
                        resp, proxy_err = self._proxy_to_bridge_url(resolved_url, message)
                        if proxy_err is not None:
                            retry_url, _retry_health, _retry_err = self._bridge_ensurer(
                                explicit_url=self.bridge_url,
                                token=self.bridge_token,
                                auto_discover=True,
                                auto_start_uiaccess=True,
                                default_url=self.auto_bridge_url,
                            )
                            if retry_url:
                                resp, proxy_err = self._proxy_to_bridge_url(retry_url, message)
                        if proxy_err is None:
                            outcome["ok"] = not (
                                isinstance(resp, dict) and "error" in resp
                            )
                            return resp
                        return {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": proxy_err},
                        }
                    if ensure_err:
                        sys.stderr.write(f"[itpeasy-mcp] Desktop Bridge unavailable, using local controller: {ensure_err}\n")
                        sys.stderr.flush()

                try:
                    content = self._dispatch_tool(tool_name, arguments)
                    outcome["ok"] = True
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"content": content, "isError": False},
                    }
                except Exception as exc:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                            "isError": True,
                        },
                    }
            finally:
                self._log_tool_call(tool_name, started, outcome["ok"], arguments)

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def _log_tool_call(
        self,
        tool_name: str,
        started: float,
        ok: bool,
        arguments: dict[str, Any] | None = None,
    ) -> None:
        """Emit one structured stderr line per tool call for field attribution.

        The JSON-RPC result shape is left untouched; stderr is not part of the
        stdio MCP protocol, so existing clients keep the same tool contract.
        ``arg_summary`` records only allow-listed scalars and derived counts
        (for example ``ops_count``), never full specs or sensitive payloads.
        """

        record = {
            "event": "mcp_tool_call",
            "tool": tool_name,
            "arg_summary": _summarize_tool_arguments(arguments),
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "ok": bool(ok),
        }
        transport = get_bridge_transport_status()
        if transport["last_tier"] is not None:
            record["bridge_tier"] = transport["last_tier"]
        sys.stderr.write(
            "[itpeasy-mcp] " + json.dumps(record, ensure_ascii=False) + "\n"
        )
        sys.stderr.flush()

    def _attach_screenshot_if_present(
        self,
        content: list[dict[str, Any]],
        screenshot_path: str | None,
    ) -> None:
        if not screenshot_path:
            return
        fp = Path(screenshot_path)
        if fp.exists():
            b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
            content.append({"type": "image", "data": b64, "mimeType": "image/png"})

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> list[dict[str, Any]]:
        if name == "itp_get_environment":
            data = self.controller.get_environment_status(
                explicit_version=args.get("explicit_version"),
                force_profile=args.get("force_profile"),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_inspect_clipboard":
            formats = read_itp_formats()
            if not formats:
                raise RuntimeError("No InoTouchPad/* formats found on the live clipboard.")
            report = probe_payloads(formats)
            return [{"type": "text", "text": json.dumps(report.to_dict(), ensure_ascii=False, indent=2)}]

        if name == "itp_doctor":
            data = run_doctor(
                explicit_version=args.get("explicit_version"),
                force_profile=args.get("force_profile"),
                probe_bridge=bool(args.get("probe_bridge", True)),
                registry=self.controller.registry,
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_plan_backend":
            data = plan_execution_backend(
                intent=str(args.get("intent", "auto")),
                project_path=args.get("project_path"),
                project_name=args.get("project_name"),
                base_project=args.get("base_project"),
                spec=args.get("spec"),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_list_device_models":
            data = list_device_models(
                series=args.get("series"),
                resolution=args.get("resolution"),
                query=args.get("query"),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_register_device_template":
            action = str(args.get("action", "register")).strip().lower()
            if action == "list":
                data = list_device_templates()
            elif action == "remove":
                if not str(args.get("model") or "").strip():
                    raise ValueError("model is required for action='remove'")
                data = remove_device_template(
                    str(args["model"]),
                    delete_files=bool(args.get("delete_files", True)),
                )
            elif action == "register":
                if not str(args.get("model") or "").strip():
                    raise ValueError("model is required for action='register'")
                if not str(args.get("project_path") or "").strip():
                    raise ValueError("project_path is required for action='register'")
                data = register_device_template(
                    str(args["model"]),
                    str(args["project_path"]),
                    overwrite=bool(args.get("overwrite", False)),
                )
            else:
                raise ValueError(f"Unknown action {action!r}; expected register, list, or remove.")
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_widget_schema":
            data = get_widget_schema(
                args.get("kind"),
                target_version=args.get("target_version"),
                force_profile=args.get("force_profile"),
                registry=self.controller.registry,
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_info":
            data = inspect_hmiproj(
                args["project_path"],
                include_tags=bool(args.get("include_tags", True)),
                tag_query=args.get("tag_query"),
                tag_offset=args.get("tag_offset", 0),
                tag_limit=args.get("tag_limit", 200),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_export":
            data = export_hmiproj_spec(
                args["project_path"],
                out_spec_path=args.get("out_spec_path"),
                screen_id=args.get("screen_id"),
                include_provenance=bool(args.get("include_provenance", True)),
                include_spec=bool(args.get("include_spec", True)),
                include_engineering_data=bool(args.get("include_engineering_data", True)),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_rebuild":
            data = rebuild_hmiproj_spec(
                args["spec"],
                args["out_dir"],
                source_project=args.get("source_project"),
                base_project=args.get("base_project"),
                force=bool(args.get("force", False)),
                allow_unsafe_widgets=bool(args.get("allow_unsafe_widgets", False)),
                allow_partial=bool(args.get("allow_partial", False)),
                align_z_value=bool(args.get("align_z_value", False)),
                acknowledge_itp_open=bool(args.get("acknowledge_itp_open", False)),
                project_name=args.get("project_name"),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_validate_screen":
            payload = validate_screen_plan(
                args["screen"],
                target_version=args.get("target_version"),
                force_profile=args.get("force_profile"),
                backend=args.get("backend"),
                registry=self.controller.registry,
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_apply_screen":
            spec = ScreenSpec.from_dict(args["screen"])
            result = self.controller.apply_screen(
                spec,
                mode=str(args.get("mode", "auto_paste")),
                paste_scope=str(args.get("paste_scope", "widgets")),
                paste_strategy=str(args.get("paste_strategy", "batch")),
                step_delay_seconds=float(args.get("step_delay_seconds", 0.18)),
                capture_screenshot=bool(args.get("capture_screenshot", True)),
                target_version=args.get("target_version"),
                force_profile=args.get("force_profile"),
                screen_targets=args.get("screen_targets"),
                popup_targets=args.get("popup_targets"),
                template_targets=args.get("template_targets"),
            )
            content: list[dict[str, Any]] = [
                {"type": "text", "text": json.dumps(result.to_dict(), ensure_ascii=False, indent=2)}
            ]
            self._attach_screenshot_if_present(content, result.screenshot_path)
            return content

        if name == "itp_launch_itp":
            data = self.controller.launch_itp(
                project_path=args.get("project_path"),
                exe_path=args.get("exe_path"),
                wait_seconds=float(args.get("wait_seconds", 30.0)),
                focus_if_running=bool(args.get("focus_if_running", True)),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_focus_window":
            data = self.controller.focus_itp(
                project_name=args.get("project_name"),
                click_canvas=bool(args.get("click_canvas", False)),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_close_itp":
            data = self.controller.close_itp_project(
                args["project_path"],
                save=bool(args.get("save", True)),
                hwnd=int(args["hwnd"]) if args.get("hwnd") is not None else None,
                pid=int(args["pid"]) if args.get("pid") is not None else None,
                save_timeout_s=float(args.get("save_timeout_s", 8.0)),
                close_timeout_s=float(args.get("close_timeout_s", 15.0)),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_undo":
            result = self.controller.undo(
                capture_screenshot=bool(args.get("capture_screenshot", False)),
                project_name=args.get("project_name"),
            )
            content = [{"type": "text", "text": json.dumps(result.to_dict(), ensure_ascii=False, indent=2)}]
            self._attach_screenshot_if_present(content, result.screenshot_path)
            return content

        if name == "itp_capture_canvas":
            shot_path, err = self.controller.capture_screenshot(
                label=str(args.get("label", "canvas")),
                project_name=args.get("project_name"),
            )
            if err:
                raise RuntimeError(err)
            content = [
                {"type": "text", "text": json.dumps({"screenshot_path": shot_path}, ensure_ascii=False)}
            ]
            self._attach_screenshot_if_present(content, shot_path)
            return content

        if name == "itp_probe_clipboard_version":
            formats = read_itp_formats()
            if not formats:
                raise RuntimeError("No InoTouchPad/* formats found on the live clipboard.")
            report = probe_payloads(formats, baseline_version=str(args.get("baseline", "V1R7C03SPC2")))
            return [{"type": "text", "text": json.dumps(report.to_dict(), ensure_ascii=False, indent=2)}]

        if name == "itp_list_screens":
            data = self.controller.list_screens(project_name=args.get("project_name"))
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_open_screen":
            data = self.controller.open_screen(
                args["target"],
                screen_kind=str(args.get("screen_kind", "normal")),
                project_name=args.get("project_name"),
            )
            return [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]

        if name == "itp_validate_project":
            payload = validate_project_plan(
                args["project"],
                target_version=args.get("target_version"),
                force_profile=args.get("force_profile"),
                backend=args.get("backend"),
                registry=self.controller.registry,
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_apply_project":
            proj = ProjectSpec.from_dict(args["project"])
            result = self.controller.apply_project(
                proj,
                mode=str(args.get("mode", "auto_paste")),
                capture_screenshot=bool(args.get("capture_screenshot", True)),
                target_version=args.get("target_version"),
                force_profile=args.get("force_profile"),
            )
            content = [
                {"type": "text", "text": json.dumps(result.to_dict(), ensure_ascii=False, indent=2)}
            ]
            inline_mode = str(args.get("inline_images", "summary")).strip().lower()
            max_inline = max(0, int(args.get("max_inline_images", 2)))
            if inline_mode != "none":
                attached = 0
                for scr_info in result.templates + result.popups + result.screens:
                    if inline_mode == "summary" and attached >= max_inline:
                        break
                    shot = scr_info.get("screenshot_path")
                    if shot and Path(shot).exists():
                        self._attach_screenshot_if_present(content, shot)
                        attached += 1
            return content

        if name == "itp_hmiproj_patch":
            payload = patch_hmiproj(
                args["project_path"],
                args["out_path"],
                list(args["ops"]),
                force=bool(args.get("force", False)),
                copy_project_dir=bool(args.get("copy_project_dir", True)),
                acknowledge_itp_open=bool(args.get("acknowledge_itp_open", False)),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_append":
            payload = append_hmiproj_spec(
                args["base_project"],
                args["out_dir"],
                action=str(args.get("action") or ""),
                screen=args.get("screen"),
                widgets=args.get("widgets"),
                target=args.get("target"),
                tag_bindings=args.get("tag_bindings"),
                bindings=args.get("bindings"),
                devxml_path=args.get("devxml_path"),
                devxml_connection=args.get("devxml_connection"),
                project_name=args.get("project_name"),
                force=bool(args.get("force", False)),
                acknowledge_itp_open=bool(args.get("acknowledge_itp_open", False)),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_verify":
            payload = verify_hmiproj_simulator(
                args["project_dir"],
                run_simulator=bool(args.get("run_simulator", True)),
                auto_compile=bool(args.get("auto_compile", False)),
                force_compile=bool(args.get("force_compile", False)),
                compile_timeout_s=float(args.get("compile_timeout_s", 90.0)),
                steps=args.get("steps"),
                output_dir=args.get("output_dir"),
                screen_size=args.get("screen_size"),
                window_timeout_s=float(args.get("window_timeout_s", 30.0)),
                settle_seconds=float(args.get("settle_seconds", 2.0)),
            )
            content = [
                {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
            ]
            if bool(args.get("inline_images", True)):
                self._attach_screenshot_if_present(content, payload.get("diagnostic_screenshot"))
                self._attach_screenshot_if_present(content, payload.get("initial_screenshot"))
                for step_info in (payload.get("steps") or [])[:3]:
                    if isinstance(step_info, dict):
                        self._attach_screenshot_if_present(content, step_info.get("screenshot_path"))
            return content

        if name == "itp_hmiproj_i18n":
            payload = manage_hmiproj_i18n(
                args["project_path"],
                action=str(args.get("action", "export")),
                out_path=args.get("out_path"),
                updates=args.get("updates"),
                required_langs=args.get("required_langs"),
                class_names=args.get("class_names"),
                include_system=bool(args.get("include_system", False)),
                force=bool(args.get("force", False)),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_lint_qtscript":
            payload = lint_qtscript_code(
                args["source"],
                script_name=str(args.get("script_name", "<script>")),
                known_tags=args.get("known_tags"),
                params=list(args.get("params") or ()),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_hmiproj_configure":
            payload = configure_hmiproj_subsystems(
                args["project_path"],
                action=str(args.get("action", "read")),
                out_path=args.get("out_path"),
                scripts=args.get("scripts"),
                schedulers=args.get("schedulers"),
                data_logs=args.get("data_logs"),
                alarm_logs=args.get("alarm_logs"),
                trends=args.get("trends"),
                recipes=args.get("recipes"),
                mqtt=args.get("mqtt"),
                strict_lint=bool(args.get("strict_lint", True)),
                replace_existing=bool(args.get("replace_existing", False)),
                force=bool(args.get("force", False)),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_import_point_table":
            payload = import_plc_point_table(
                args["source"],
                mode=str(args.get("mode", "parse")),
                format=str(args.get("format", "auto")),
                default_connection=args.get("default_connection"),
                project_spec=args.get("project_spec"),
                project_path=args.get("project_path"),
                out_path=args.get("out_path"),
                update_existing=bool(args.get("update_existing", False)),
                force=bool(args.get("force", False)),
                acknowledge_itp_open=bool(args.get("acknowledge_itp_open", False)),
            )
            return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]

        if name == "itp_import_session":
            payload = handle_import_session(args, controller=self.controller)
            content = [
                {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}
            ]
            if bool(args.get("inline_images", True)):
                self._attach_screenshot_if_present(content, payload.get("annotated_ruler_path"))
                self._attach_screenshot_if_present(content, payload.get("diff_image_path"))
            ver_res = payload.get("verify_result")
            if isinstance(ver_res, dict) and bool(args.get("inline_images", True)):
                self._attach_screenshot_if_present(content, ver_res.get("initial_screenshot"))
                comp_res = ver_res.get("compile")
                if isinstance(comp_res, dict):
                    self._attach_screenshot_if_present(content, comp_res.get("diagnostic_screenshot"))
            app_res = payload.get("apply_result")
            if isinstance(app_res, dict) and bool(args.get("inline_images", True)):
                self._attach_screenshot_if_present(content, app_res.get("screenshot_path"))
                for scr_info in (
                    list(app_res.get("templates") or [])
                    + list(app_res.get("popups") or [])
                    + list(app_res.get("screens") or [])
                ):
                    if isinstance(scr_info, dict):
                        self._attach_screenshot_if_present(content, scr_info.get("screenshot_path"))
            return content

        if name == "itp_import_design":
            wf_res = execute_import_request(args, controller=self.controller)
            content = [
                {"type": "text", "text": json.dumps(wf_res.to_dict(), ensure_ascii=False, indent=2)}
            ]
            app_res = wf_res.apply_result
            if isinstance(app_res, dict):
                self._attach_screenshot_if_present(content, app_res.get("screenshot_path"))
                for scr_info in (
                    list(app_res.get("templates") or [])
                    + list(app_res.get("popups") or [])
                    + list(app_res.get("screens") or [])
                ):
                    if isinstance(scr_info, dict):
                        self._attach_screenshot_if_present(content, scr_info.get("screenshot_path"))
            return content

        raise ValueError(f"Unknown MCP tool: {name}")


def run_stdio_mcp_server(
    *,
    bridge_url: str | None = None,
    bridge_token: str | None = None,
    auto_start_bridge: bool = False,
) -> None:
    """Run newline-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    dispatcher = MCPDispatcher(
        bridge_url=bridge_url,
        bridge_token=bridge_token,
        auto_start_bridge=auto_start_bridge,
    )
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = dispatcher.handle_request(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
