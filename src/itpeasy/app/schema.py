"""Widget property schema lookup shared by MCP and CLI."""

from __future__ import annotations

from typing import Any

from itpeasy.dsl.schema import (
    DSL_GEOMETRY_RULE,
    DSL_WIDGET_SPECS,
    WIDGET_SPEC_FIELDS,
    build_native_template_dsl_spec,
)
from itpeasy.version.registry import ProfileRegistry


def get_widget_schema(
    kind: str | None = None,
    *,
    target_version: str | None = None,
    force_profile: str | None = None,
    registry: ProfileRegistry | None = None,
) -> dict[str, Any]:
    """Return either a compact catalog summary or the full property schema for one widget kind/class."""
    reg = registry or ProfileRegistry()
    res = reg.resolve(
        target_version or "V1R7C03SPC2",
        force_profile=force_profile,
    )
    adapter = res.adapter
    if adapter is None or res.manifest is None:
        raise RuntimeError(res.error or f"No usable profile for version {target_version!r}")

    classes = adapter.load_class_properties() if hasattr(adapter, "load_class_properties") else {}
    catalog = adapter.load_widget_catalog() if hasattr(adapter, "load_widget_catalog") else {}
    unsafe_info = adapter.load_unsafe_classes() if hasattr(adapter, "load_unsafe_classes") else {}
    unsafe_map = unsafe_info if isinstance(unsafe_info, dict) else {}

    if not classes:
        raise RuntimeError(
            f"No recovered property schema for profile {res.manifest.version_id!r}."
        )

    if not kind:
        widgets: list[dict[str, Any]] = []
        for widget_kind, meta in sorted(catalog.items()):
            cls_name = str(meta.get("class_name") or "")
            schema = classes.get(cls_name)
            if not schema:
                continue
            props = schema.get("properties", [])
            prop_names = {p["name"] for p in props}
            observed = len(set(schema.get("observed_keys", [])) & prop_names)
            methods = schema.get("methods", [])
            signals = [m["signature"] for m in methods if m.get("is_signal")]
            widgets.append(
                {
                    "kind": widget_kind,
                    "class_name": cls_name,
                    "core_dsl": widget_kind in DSL_WIDGET_SPECS,
                    "default_size": meta.get("default_size"),
                    "declared_properties": len(props),
                    "observed_properties": observed,
                    "signal_count": len(signals),
                    "context_dependent_crash": cls_name in unsafe_map,
                    "chain": list(schema.get("chain", [])),
                }
            )
        return {
            "profile": res.manifest.version_id,
            "dsl_geometry_rule": DSL_GEOMETRY_RULE,
            "screen_spec_required_fields": ["widgets"],
            "screen_spec_common_fields": [
                "screen_name", "screen_key", "canvas", "bg_color", "theme", "widgets", "templates", "groups",
            ],
            "widget_spec_top_level_fields": sorted(WIDGET_SPEC_FIELDS),
            "widget_count": len(widgets),
            "core_dsl_widget_count": sum(1 for w in widgets if w["core_dsl"]),
            "unsafe_class_count": len(unsafe_map),
            "widgets": widgets,
        }

    lookup = str(kind).strip()
    meta_entry = catalog.get(lookup)
    class_name = str(meta_entry["class_name"]) if isinstance(meta_entry, dict) else lookup
    schema = classes.get(class_name)
    if not schema:
        raise KeyError(
            f"Unknown widget kind or native class {lookup!r}. "
            "Call with no kind argument to list all supported widget kinds."
        )

    observed_keys = set(schema.get("observed_keys", []))
    methods = schema.get("methods", [])
    signals = [
        {
            "signature": m.get("signature"),
            "declared_in": m.get("declared_in"),
            "args": list(m.get("args", [])),
        }
        for m in methods
        if m.get("is_signal")
    ]
    properties = [
        {
            "name": p.get("name"),
            "type": p.get("type"),
            "qtype": p.get("qtype"),
            "declared_in": p.get("declared_in"),
            "enum": p.get("enum"),
            "observed": p.get("name") in observed_keys,
        }
        for p in schema.get("properties", [])
    ]
    unsafe_entry = unsafe_map.get(class_name)
    unsafe_reason = (
        unsafe_entry.get("note") or unsafe_entry.get("reason")
        if isinstance(unsafe_entry, dict)
        else None
    )
    if lookup in DSL_WIDGET_SPECS:
        dsl_contract = dict(DSL_WIDGET_SPECS[lookup])
    else:
        dsl_contract = build_native_template_dsl_spec(
            lookup,
            class_name=class_name,
            default_size=meta_entry.get("default_size") if isinstance(meta_entry, dict) else None,
            context_dependent_crash=unsafe_entry is not None,
            unsafe_reason=unsafe_reason,
        )
    return {
        "profile": res.manifest.version_id,
        "kind": lookup,
        "class_name": class_name,
        "dsl_geometry_rule": DSL_GEOMETRY_RULE,
        "dsl_contract": dsl_contract,
        "native_qt_properties_note": (
            "The `properties` list below contains low-level Qt C++ properties for optional `extra` overrides ONLY. "
            "ALWAYS place position, size, text, and common styles in TOP-LEVEL `dsl_contract` fields "
            "(`type`, `x`, `y`, `width`, `height`, `text`, `font_size`, `color`, `bg_color`, `border_*`)."
        ),
        "chain": list(schema.get("chain", [])),
        "context_dependent_crash": unsafe_entry is not None,
        "unsafe_reason": unsafe_reason,
        "signal_count": len(signals),
        "signals": signals,
        "enums": dict(schema.get("enums", {})),
        "property_count": len(properties),
        "observed_property_count": sum(1 for p in properties if p["observed"]),
        "properties": properties,
    }


__all__ = ["get_widget_schema"]
