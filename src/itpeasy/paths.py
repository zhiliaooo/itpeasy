"""Standard runtime paths for itpeasy (data, config, captures, logs).

All runtime artifacts default to a per-user application data directory
(``%LOCALAPPDATA%\\itpeasy`` on Windows, ``$XDG_DATA_HOME/itpeasy`` or
``~/.local/share/itpeasy`` on POSIX) so that ``itpeasy`` works identically when
installed as a wheel/tool or launched by an MCP client from any working
directory.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_DATA_DIR = "ITP_DATA_DIR"
ENV_CONFIG_PATH = "ITP_CONFIG_PATH"


def get_data_dir() -> Path:
    """Return the per-user itpeasy runtime data directory."""
    env_dir = (os.environ.get(ENV_DATA_DIR) or "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    if os.name == "nt":
        local_app_data = (os.environ.get("LOCALAPPDATA") or "").strip()
        if local_app_data:
            return Path(local_app_data) / "itpeasy"
        return Path.home() / "AppData" / "Local" / "itpeasy"
    xdg_data = (os.environ.get("XDG_DATA_HOME") or "").strip()
    if xdg_data:
        return Path(xdg_data).expanduser() / "itpeasy"
    return Path.home() / ".local" / "share" / "itpeasy"


def get_config_path() -> Path:
    """Return the path to the local JSON configuration file."""
    env_cfg = (os.environ.get(ENV_CONFIG_PATH) or "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser()
    return get_data_dir() / "config.json"


def get_capture_dir() -> Path:
    """Return the default directory for captured ITP window screenshots."""
    return get_data_dir() / "captures"


def get_cache_dir() -> Path:
    """Return the default directory for compiled runtime helper caches."""
    return get_data_dir() / "cache"


def get_import_sessions_dir() -> Path:
    """Return the default directory for stateful design-import sessions."""
    return get_data_dir() / "import_sessions"


def get_log_dir() -> Path:
    """Return the default directory for Desktop Bridge logs."""
    return get_data_dir() / "logs"


def get_default_bridge_log_path() -> Path:
    """Return the default Desktop Bridge log file path."""
    return get_log_dir() / "bridge.log"


__all__ = [
    "ENV_CONFIG_PATH",
    "ENV_DATA_DIR",
    "get_cache_dir",
    "get_capture_dir",
    "get_config_path",
    "get_data_dir",
    "get_default_bridge_log_path",
    "get_import_sessions_dir",
    "get_log_dir",
]
