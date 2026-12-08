"""Local user configuration helpers for itpeasy.

Stores machine-local settings such as ``vendor_dir`` and ``protected_dirs`` in
``%LOCALAPPDATA%\\itpeasy\\config.json`` (overridable via ``ITP_CONFIG_PATH``
or ``ITP_DATA_DIR``) so that no personal machine paths live in source code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from itpeasy.paths import get_config_path

VALID_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "vendor_dir",
        "protected_dirs",
        "default_target_version",
        "bridge_url",
    }
)


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load the local JSON config file, returning ``{}`` if it does not exist."""
    cfg_path = Path(path) if path is not None else get_config_path()
    if not cfg_path.is_file():
        return {}
    raw = cfg_path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in config file: {cfg_path}")
    return dict(data)


def save_config(data: dict[str, Any], path: Path | None = None) -> Path:
    """Persist *data* as UTF-8 JSON and return the written path."""
    cfg_path = Path(path) if path is not None else get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return cfg_path


def get_config_value(key: str, *, path: Path | None = None) -> Any:
    """Return a single configured value or ``None`` if absent/unreadable."""
    try:
        data = load_config(path)
    except (OSError, ValueError):
        return None
    return data.get(key)


def set_config_value(key: str, value: Any, *, path: Path | None = None) -> Path:
    """Set *key* in the local config file and save it."""
    if key not in VALID_CONFIG_KEYS:
        raise ValueError(
            f"Unknown config key {key!r}; expected one of: {', '.join(sorted(VALID_CONFIG_KEYS))}"
        )
    data = load_config(path)
    data[key] = value
    return save_config(data, path)


def unset_config_value(key: str, *, path: Path | None = None) -> Path:
    """Remove *key* from the local config file if present and save it."""
    data = load_config(path)
    data.pop(key, None)
    return save_config(data, path)


def resolve_setting(
    explicit: str | None,
    *,
    env_var: str,
    config_key: str,
    config_path: Path | None = None,
) -> str | None:
    """Resolve a string setting by precedence: explicit > env > config.json."""
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    env_val = (os.environ.get(env_var) or "").strip()
    if env_val:
        return env_val
    cfg_val = get_config_value(config_key, path=config_path)
    if isinstance(cfg_val, str) and cfg_val.strip():
        return cfg_val.strip()
    return None


def mask_secret(value: str | None) -> str:
    """Return a redacted display preview of a secret string."""
    if not value:
        return ""
    text = str(value)
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}...{text[-4:]}"


__all__ = [
    "VALID_CONFIG_KEYS",
    "get_config_value",
    "load_config",
    "mask_secret",
    "resolve_setting",
    "save_config",
    "set_config_value",
    "unset_config_value",
]
