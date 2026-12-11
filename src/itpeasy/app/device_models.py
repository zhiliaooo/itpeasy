"""Application-level device-model catalog and project device inspection.

This module is the single place MCP / CLI callers use to:

* list the locally installed InoTouchPad device models;
* validate a ``ProjectSpec.device_model`` against its canvas;
* read the device metadata back from an existing ``.hmiproj``.

It deliberately reports **candidate** models for a resolution instead of
claiming one exact model: ITP's ``DeviceType`` integer is not documented in the
vendor catalog, so the model name cannot always be recovered from a project.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from itpeasy.backend.facade import HmiprojProject, NativeSqliteCodec
from itpeasy.backend.file.device_catalog import (
    DeviceCatalog,
    RESOLUTION_DEVICE_TYPE_DEFAULTS,
    load_device_catalog,
    parse_resolution,
)


def list_device_models(
    *,
    series: str | None = None,
    resolution: str | None = None,
    query: str | None = None,
    catalog: DeviceCatalog | None = None,
    include_templates: bool = True,
) -> dict[str, Any]:
    """List installed ITP device models, optionally filtered."""

    active = catalog if catalog is not None else load_device_catalog()
    if not active.available:
        return {
            "ok": False,
            "error_code": "DEVICE_CATALOG_NOT_FOUND",
            "error": "InoTouchPad device catalog is unavailable on this machine.",
            "source": active.source,
            "count": 0,
            "models": [],
            "warnings": list(active.warnings),
            "recommendations": [
                "Install InoTouchPad locally, or set ITP_VENDOR_DIR / vendor_dir in the itpeasy config.",
                "Pass an explicit `device_type` plus `device_model` when the catalog is unavailable.",
            ],
        }
    if resolution and parse_resolution(resolution) is None:
        raise ValueError(f"resolution must look like '1024x768'; got {resolution!r}")
    selected = active.filter(series=series, resolution=resolution, query=query)
    result = active.to_dict(selected)
    result.update(
        {
            "ok": True,
            "filters": {
                "series": series,
                "resolution": resolution,
                "query": query,
            },
        }
    )
    if include_templates:
        try:
            from .device_templates import list_device_templates

            templates = list_device_templates().get("templates") or []
        except Exception as exc:  # noqa: BLE001 - registry read must stay non-fatal
            templates = []
            result["template_registry_error"] = str(exc)
        by_model = {str(item.get("model")): item for item in templates}
        for model in result.get("models") or []:
            template = by_model.get(str(model.get("name")))
            model["registered_template"] = bool(template and template.get("available"))
            model["registered_device_type"] = (
                template.get("device_type") if template else None
            )
        result["registered_templates"] = templates
        result["registered_template_count"] = len(templates)
    return result


def validate_project_device(
    spec: dict[str, Any],
    *,
    catalog: DeviceCatalog | None = None,
    resolved_device_type: int | None = None,
) -> dict[str, Any]:
    """Validate ``device_model`` / ``device_type`` / ``is_rotate`` against canvas.

    Returns structured errors and warnings; it never mutates the spec.
    """

    active = catalog if catalog is not None else load_device_catalog()
    model_name = str(spec.get("device_model") or "").strip()
    raw_device_type = spec.get("device_type")
    is_rotate = bool(spec.get("is_rotate", False))
    canvas = spec.get("canvas")
    canvas_size: tuple[int, int] | None = None
    if isinstance(canvas, dict):
        try:
            canvas_size = (int(canvas.get("width")), int(canvas.get("height")))
        except (TypeError, ValueError):
            canvas_size = None

    errors: list[str] = []
    warnings: list[str] = list(active.warnings)

    if raw_device_type is not None:
        if isinstance(raw_device_type, bool) or not isinstance(raw_device_type, int):
            errors.append("device_type must be an integer ITP DeviceType value.")
        elif raw_device_type < 0:
            errors.append("device_type must be a non-negative integer.")

    found = None
    if model_name:
        found = active.find(model_name)
        if found is None and active.available:
            candidates = (
                active.candidates_for(*canvas_size, is_rotate=is_rotate)
                if canvas_size is not None
                else []
            )
            hint = (
                " Canvas-compatible candidates: "
                + ", ".join(model.name for model in candidates[:8])
                if candidates
                else ""
            )
            errors.append(f"Unknown device_model {model_name!r}.{hint}")
        elif found is None:
            warnings.append(
                f"Device catalog unavailable; cannot validate device_model {model_name!r}."
            )
        elif canvas_size is not None and not found.matches(*canvas_size, is_rotate=is_rotate):
            expected = (
                f"{found.height}x{found.width} (rotated)"
                if is_rotate
                else found.resolution
            )
            errors.append(
                f"device_model {found.name!r} expects {expected}, "
                f"but canvas is {canvas_size[0]}x{canvas_size[1]}"
                + (" (is_rotate=true)" if is_rotate else "")
                + "."
            )
        if raw_device_type is None and resolved_device_type is None:
            warnings.append(
                f"device_model {found.name if found else model_name!r} is set without "
                "device_type; the base project's DeviceType will be preserved. "
                "Pass an explicit device_type (or use a matching base_project) when "
                "the exact model must be written."
            )

    return {
        "ok": not errors,
        "catalog_available": active.available,
        "catalog_source": active.source,
        "device_model": model_name or None,
        "device_type": raw_device_type,
        "resolved_device_type": resolved_device_type,
        "is_rotate": is_rotate,
        "canvas": [canvas_size[0], canvas_size[1]] if canvas_size else None,
        "model_resolution": found.resolution if found else None,
        "errors": errors,
        "warnings": warnings,
    }


def extract_project_device(
    project: HmiprojProject,
    *,
    catalog: DeviceCatalog | None = None,
) -> dict[str, Any]:
    """Read device metadata from an already-open ``HmiprojProject``.

    ``DeviceType`` is an opaque ITP integer, so this returns the raw value plus
    the resolution-compatible candidate model names rather than claiming one
    exact model.
    """

    props = {prop.key: prop for prop in project.screen_list_properties(-1)}
    device_type = _as_int(props["DeviceType"].value) if "DeviceType" in props else None
    screen_size = _as_size(props["ScreenSize"].value) if "ScreenSize" in props else None
    is_rotate_value = props["IsRotate"].value if "IsRotate" in props else None
    is_rotate = _as_bool(is_rotate_value) if "IsRotate" in props else None

    active = catalog if catalog is not None else load_device_catalog()
    candidates: list[str] = []
    if screen_size is not None and active.available:
        candidates = [
            model.name
            for model in active.candidates_for(
                screen_size[0], screen_size[1], is_rotate=bool(is_rotate)
            )
        ]
    default_device_type = (
        RESOLUTION_DEVICE_TYPE_DEFAULTS.get(screen_size)
        if screen_size is not None and not is_rotate
        else None
    )
    return {
        "device_type": device_type,
        "screen_size": list(screen_size) if screen_size is not None else None,
        "is_rotate": is_rotate,
        "model_candidates": candidates,
        "catalog_available": active.available,
        "resolution_default_device_type": default_device_type,
        "catalog_warnings": list(active.warnings),
    }


def read_project_device(
    project_path: str | Path,
    *,
    codec: NativeSqliteCodec | None = None,
    catalog: DeviceCatalog | None = None,
) -> dict[str, Any]:
    """Read device metadata from an on-disk ``.hmiproj`` (read-only)."""

    try:
        project = HmiprojProject(
            codec=codec if codec is not None else NativeSqliteCodec(),
            path=Path(project_path),
        )
        return {"ok": True, **extract_project_device(project, catalog=catalog)}
    except Exception as exc:  # noqa: BLE001 - inspection must stay non-fatal
        return {"ok": False, "error": str(exc)}


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 10)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _as_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    return None


def _as_size(value: object) -> tuple[int, int] | None:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            return int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    return None