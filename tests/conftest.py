"""Pytest-only test grouping and slow markers (P31-H).

``unittest`` never imports this file; pytest loads it during collection.  The
group of a test module is derived from its filename so that no existing
``tests/test_*.py`` module needs to import pytest or declare markers itself.

Every module gets exactly one of ``dsl`` / ``file`` / ``clipboard`` /
``transport``.  Unmatched modules fall back to ``transport``; new test files
should also be added to the explicit sets below so the intent stays visible.
Modules in :data:`SLOW_MODULES` additionally get the ``slow`` marker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

#: Pure DSL / codec / profile / architecture modules.
DSL_MODULES = frozenset(
    {
        "test_action_codecs",
        "test_architecture_boundaries",
        "test_backend_capabilities",
        "test_backend_routing",
        "test_compiler_split",
        "test_datastream",
        "test_dsl_and_compiler",
        "test_dsl_schema_contract",
        "test_m4_widgets_and_fidelity",
        "test_native_widgets",
        "test_roundtrip_v1r7c03spc2",
        "test_v05_full_suite",
        "test_v06_alarms_and_widgets",
        "test_version_management",
        "test_whitebox_charts_and_mqtt",
    }
)

#: File backend modules that do not use the ``test_hmiproj_`` prefix.
FILE_MODULES = frozenset(
    {
        "test_export_split",
        "test_project_split",
        "test_rebuild_split",
    }
)
FILE_PREFIXES = ("test_hmiproj_",)

#: Clipboard modules that do not use the ``test_clipboard_`` prefix.
CLIPBOARD_MODULES = frozenset(
    {
        "test_bridge_screen_kind",
        "test_compiler_extra_roundtrip",
    }
)
CLIPBOARD_PREFIXES = ("test_clipboard_",)

#: Everything else: transports, runtime, importers, and acceptance harnesses.
TRANSPORT_MODULES = frozenset(
    {
        "test_bridge_and_mcp",
        "test_capability_wiring",
        "test_hud_visuals",
        "test_import_session",
        "test_importer_fidelity",
        "test_importers",
        "test_importers_workflow_protocol",
        "test_launch_itp",
        "test_p18_verify_popup_save",
        "test_phase1_release_readiness",
        "test_phase2_app_and_mcp",
        "test_phase3_packaging_and_cli",
        "test_runtime_split",
        "test_simulator",
        "test_transport_boundaries",
        "test_tree_split",
        "test_unsafe_widgets_guard",
        "test_v03_mcp_integration",
        "test_v04_mcp_integration",
        "test_widget_pixel_acceptance",
        "test_widget_safety_matrix",
    }
)

#: Modules that build or inspect real .hmiproj files, run subprocesses, or
#: drive acceptance harnesses.  Marked in addition to their group marker.
SLOW_MODULES = frozenset(
    {
        "test_hmiproj_bridge_cache",
        "test_hmiproj_eng_data",
        "test_hmiproj_export",
        "test_hmiproj_history_trends",
        "test_hmiproj_i18n_export",
        "test_hmiproj_no_source_targets",
        "test_hmiproj_patch",
        "test_hmiproj_project",
        "test_hmiproj_rebuild",
        "test_hmiproj_screen_fidelity",
        "test_hmiproj_script_actions",
        "test_hmiproj_scripts",
        "test_hmiproj_serialize",
        "test_hmiproj_write_api",
        "test_p18_verify_popup_save",
        "test_unsafe_widgets_guard",
    }
)

GROUPS = ("dsl", "file", "clipboard", "transport")


def classify_module(module: str) -> str:
    """Return the single group marker name for a test module stem."""

    if module in DSL_MODULES:
        return "dsl"
    if module in FILE_MODULES or module.startswith(FILE_PREFIXES):
        return "file"
    if module in CLIPBOARD_MODULES or module.startswith(CLIPBOARD_PREFIXES):
        return "clipboard"
    return "transport"


def _module_stem(item: pytest.Item) -> str:
    path = getattr(item, "path", None)
    if path is None:
        path = getattr(item, "fspath", None)
    if path is not None:
        return Path(str(path)).stem
    module = getattr(item, "module", None)
    name = getattr(module, "__name__", "")
    return name.rsplit(".", 1)[-1]


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Attach group and slow markers without touching any test module."""

    del config
    for item in items:
        stem = _module_stem(item)
        item.add_marker(getattr(pytest.mark, classify_module(stem)))
        if stem in SLOW_MODULES:
            item.add_marker(pytest.mark.slow)