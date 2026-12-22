"""Machine-specific paths (HoloOcean interpreter and package executable).

Nothing machine-specific is stored in the code. A path comes from its environment variable,
else from the git-ignored ``holoenergy.local.json`` at the repository root (or the file named by
``HOLOENERGY_LOCAL_CONFIG``); ``holoenergy.local.example.json`` shows the keys.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_CONFIG_ENV = "HOLOENERGY_LOCAL_CONFIG"
LOCAL_CONFIG_NAME = "holoenergy.local.json"


def local_config_path():
    configured = os.environ.get(LOCAL_CONFIG_ENV)
    return Path(configured) if configured else REPO_ROOT / LOCAL_CONFIG_NAME


def local_setting(env_name, key):
    """The value of ``env_name`` if set, else ``key`` of the local config file, else ``None``."""
    value = os.environ.get(env_name)
    if value:
        return value
    path = local_config_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path.name} is not readable JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must hold a JSON object")
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{path.name}: {key} must be a path string")
    return value or None
