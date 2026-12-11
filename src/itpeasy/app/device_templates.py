"""Local device-template registry for exact InoTouchPad model selection.

``deviceType.xml`` maps a model to a resolution but not to the opaque
``DeviceType`` integer that actually selects the model inside ``.hmiproj``.
The only reliable way to obtain that integer (and every other model-specific
project setting) is to let InoTouchPad create a blank project for the model
once.

This module stores those blank projects as reusable templates::

    %LOCALAPPDATA%/itpeasy/device_templates/
        index.json
        IT7150E/  <project folder copied wholesale>
        AP70X/

Registering a template also records ``model -> device_type`` in the index, so
new-project rebuilds can either copy the template (default, preserves all
model-specific settings) or write the calibrated ``device_type`` directly.
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any

from itpeasy.backend.facade import NativeSqliteCodec
from itpeasy.backend.file.device_catalog import DeviceCatalog, load_device_catalog
from itpeasy.paths import get_data_dir

from .device_models import read_project_device

TEMPLATES_DIRNAME = "device_templates"
INDEX_FILENAME = "index.json"
INDEX_VERSION = 1

#: Build artifacts and VCS metadata are not part of a reusable blank template.
_COPY_IGNORE = shutil.ignore_patterns(
    "obj",
    "history",
    ".git",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    "crashes",
)


def get_device_templates_dir() -> Path:
    """Return the per-user device-template registry directory."""

    return get_data_dir() / TEMPLATES_DIRNAME


def _index_path() -> Path:
    return get_device_templates_dir() / INDEX_FILENAME


def _load_index() -> dict[str, Any]:
    path = _index_path()
    if not path.is_file():
        return {"version": INDEX_VERSION, "templates": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": INDEX_VERSION, "templates": {}}
    if not isinstance(data, dict):
        return {"version": INDEX_VERSION, "templates": {}}
    templates = data.get("templates")
    if not isinstance(templates, dict):
        data["templates"] = {}
    data.setdefault("version", INDEX_VERSION)
    return data


def _save_index(index: dict[str, Any]) -> None:
    root = get_device_templates_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = _index_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _slugify(model: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", str(model).strip()).strip("._")
    if not slug or slug in {".", ".."}:
        raise ValueError(f"Unsupported device model name for a template path: {model!r}")
    return slug


def _resolve_project_file(project_path: str | Path) -> Path:
    """Accept an ``.hmiproj`` file or a project directory and return the file."""

    path = Path(project_path).expanduser()
    if path.is_dir():
        matches = sorted(path.glob("*.hmiproj"))
        if len(matches) != 1:
            raise ValueError(
                f"Project directory must contain exactly one .hmiproj file: {path} "
                f"(found {len(matches)})"
            )
        return matches[0]
    if not path.is_file():
        raise ValueError(f"Project file not found: {path}")
    if path.suffix.lower() != ".hmiproj":
        raise ValueError(f"Expected an .hmiproj file or project directory: {path}")
    return path


def register_device_template(
    model: str,
    project_path: str | Path,
    *,
    overwrite: bool = False,
    catalog: DeviceCatalog | None = None,
    codec: NativeSqliteCodec | None = None,
) -> dict[str, Any]:
    """Register a blank ITP project as the template for ``model``.

    The whole project directory is copied into the registry (minus build/VCS
    artifacts), the model resolution is validated against the vendor catalog,
    and the project's ``DeviceType`` is recorded as the model calibration.
    """

    model_name = str(model or "").strip()
    if not model_name:
        raise ValueError("model is required")
    active_catalog = catalog if catalog is not None else load_device_catalog()
    catalog_model = active_catalog.find(model_name)
    if active_catalog.available and catalog_model is None:
        candidates = ", ".join(
            item.name for item in active_catalog.models[:12]
        )
        raise ValueError(
            f"Unknown device model {model_name!r} in the local InoTouchPad catalog. "
            f"Try one of: {candidates}"
        )
    if catalog_model is not None:
        # Store the catalog's canonical casing so list/filter and resolution
        # lookups match the vendor XML exactly.
        model_name = catalog_model.name

    src_project = _resolve_project_file(project_path)
    src_dir = src_project.parent
    if (src_dir / "runtime.ini").is_file() is False:
        # A template is copied wholesale; a folder without runtime.ini is
        # probably not an ITP project and would fail to open on the next run.
        raise ValueError(
            f"Project folder has no runtime.ini and cannot be used as a template: {src_dir}"
        )

    device = read_project_device(src_project, codec=codec, catalog=active_catalog)
    if not device.get("ok") or device.get("device_type") is None:
        raise ValueError(
            f"Cannot read DeviceType from template project: {src_project} "
            f"({device.get('error') or 'missing DeviceType'})"
        )
    device_type = int(device["device_type"])
    screen_size = device.get("screen_size")
    is_rotate = bool(device.get("is_rotate"))
    if catalog_model is not None and screen_size:
        if not catalog_model.matches(screen_size[0], screen_size[1], is_rotate=is_rotate):
            expected = (
                f"{catalog_model.height}x{catalog_model.width} (rotated)"
                if is_rotate
                else catalog_model.resolution
            )
            raise ValueError(
                f"Template resolution {screen_size[0]}x{screen_size[1]} does not match "
                f"catalog model {catalog_model.name} ({expected})."
            )

    store = get_device_templates_dir()
    store.mkdir(parents=True, exist_ok=True)
    try:
        src_dir.resolve().relative_to(store.resolve())
    except ValueError:
        pass
    else:
        raise ValueError(
            "Cannot register a project that already lives inside the device-template registry."
        )
    slug = _slugify(model_name)
    dest_dir = store / slug
    try:
        dest_dir.resolve().relative_to(store.resolve())
    except ValueError as exc:
        raise ValueError(f"Unsafe device template path for model {model_name!r}") from exc
    if dest_dir.exists() and not overwrite:
        raise ValueError(
            f"Device template for {model_name!r} already exists at {dest_dir}; "
            "pass overwrite=true to replace it."
        )

    tmp_dir = store / f".{slug}.tmp-{os.getpid()}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    shutil.copytree(src_dir, tmp_dir, ignore=_COPY_IGNORE)
    rel_project = src_project.relative_to(src_dir)
    copied_project = tmp_dir / rel_project

    old_dir: Path | None = None
    try:
        if dest_dir.exists():
            old_dir = store / f".{slug}.old-{os.getpid()}"
            if old_dir.exists():
                shutil.rmtree(old_dir)
            dest_dir.rename(old_dir)
        tmp_dir.rename(dest_dir)
    except Exception:
        if old_dir is not None and old_dir.exists() and not dest_dir.exists():
            old_dir.rename(dest_dir)
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    if old_dir is not None and old_dir.exists():
        shutil.rmtree(old_dir, ignore_errors=True)

    index = _load_index()
    index["version"] = INDEX_VERSION
    index["templates"][model_name] = {
        "model": model_name,
        "series": catalog_model.series if catalog_model is not None else None,
        "resolution": catalog_model.resolution if catalog_model is not None else (
            f"{screen_size[0]}x{screen_size[1]}" if screen_size else None
        ),
        "device_type": device_type,
        "screen_size": list(screen_size) if screen_size else None,
        "is_rotate": is_rotate,
        "project_file": f"{slug}/{rel_project.as_posix()}",
        "source_project": str(src_project),
        "registered_at": datetime.now().isoformat(timespec="seconds"),
        "catalog_available": active_catalog.available,
    }
    _save_index(index)

    return {
        "ok": True,
        "model": model_name,
        "device_type": device_type,
        "screen_size": list(screen_size) if screen_size else None,
        "is_rotate": is_rotate,
        "template_dir": str(dest_dir),
        "template_project": str(dest_dir / rel_project),
        "source_project": str(src_project),
        "index_path": str(_index_path()),
        "catalog_available": active_catalog.available,
        "catalog_warnings": list(active_catalog.warnings),
    }


def list_device_templates() -> dict[str, Any]:
    """Return the registered templates with resolved, existence-checked paths."""

    index = _load_index()
    store = get_device_templates_dir()
    entries: list[dict[str, Any]] = []
    for model, raw in sorted((index.get("templates") or {}).items()):
        if not isinstance(raw, dict):
            continue
        entry = dict(raw)
        rel = str(entry.get("project_file") or "")
        entry["template_dir"] = str(store / rel.split("/", 1)[0]) if rel else None
        entry["template_project"] = str(store / rel) if rel else None
        entry["available"] = bool(rel and (store / rel).is_file())
        entries.append(entry)
    return {
        "ok": True,
        "count": len(entries),
        "index_path": str(_index_path()),
        "templates": entries,
    }


def resolve_device_template(model: str) -> dict[str, Any] | None:
    """Return the registered template entry for ``model`` if its file exists."""

    model_name = str(model or "").strip()
    if not model_name:
        return None
    index = _load_index()
    entries = index.get("templates") or {}
    entry = entries.get(model_name)
    if not isinstance(entry, dict):
        # Case-insensitive fallback so an agent does not need exact casing.
        folded = model_name.casefold()
        entry = next(
            (
                value
                for key, value in entries.items()
                if str(key).casefold() == folded and isinstance(value, dict)
            ),
            None,
        )
    if not isinstance(entry, dict):
        return None
    rel = str(entry.get("project_file") or "")
    if not rel:
        return None
    project = get_device_templates_dir() / rel
    if not project.is_file():
        return None
    return {**entry, "template_project": str(project)}


def resolve_device_type(model: str) -> int | None:
    """Return the calibrated ``DeviceType`` for ``model`` from the registry."""

    entry = resolve_device_template(model)
    if entry is None:
        return None
    value = entry.get("device_type")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def remove_device_template(
    model: str,
    *,
    delete_files: bool = True,
) -> dict[str, Any]:
    """Remove a registered template (and its copied project folder by default)."""

    model_name = str(model or "").strip()
    index = _load_index()
    entries = index.get("templates") or {}
    key = model_name if model_name in entries else next(
        (name for name in entries if str(name).casefold() == model_name.casefold()),
        None,
    )
    if key is None:
        return {"ok": False, "error": f"Device template not registered: {model_name!r}"}
    entry = entries.pop(key)
    _save_index({**index, "version": INDEX_VERSION, "templates": entries})
    removed_dir: str | None = None
    if delete_files and isinstance(entry, dict):
        rel = str(entry.get("project_file") or "")
        if rel:
            template_dir = get_device_templates_dir() / rel.split("/", 1)[0]
            try:
                template_dir.resolve().relative_to(get_device_templates_dir().resolve())
            except ValueError:
                template_dir = get_device_templates_dir()  # never delete outside the store
            if template_dir != get_device_templates_dir() and template_dir.exists():
                shutil.rmtree(template_dir, ignore_errors=True)
                removed_dir = str(template_dir)
    return {"ok": True, "model": key, "removed_dir": removed_dir}