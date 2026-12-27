"""Read the private settings shared by the keeper and its window sender."""

import json
import os
from pathlib import Path


SETTINGS_ENV = "POPCORN_HELPER_SETTINGS"


def load_settings(file=None):
    file = file if file is not None else os.environ.get(SETTINGS_ENV)
    try:
        settings = json.loads(Path(file).read_text(encoding="utf-8")) if file else None
    except (OSError, ValueError):
        settings = None
    if not isinstance(settings, dict):
        raise ValueError(f"--settings or {SETTINGS_ENV} must name a readable JSON settings file")
    for key in ("sender_name", "dot_name", "lock_dir"):
        value = settings.get(key)
        if not isinstance(value, str) or not value or value != value.strip() or "\0" in value:
            raise ValueError(f"settings missing a valid {key}")
        if key == "lock_dir" and not Path(value).is_absolute():
            raise ValueError("settings lock_dir must be an absolute path")
    return file, settings
