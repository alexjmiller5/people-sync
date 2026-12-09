"""Read the optional Notion mirror selectors from People Sync's config."""

import json
import os
from pathlib import Path


def read() -> dict:
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = root / "people-sync" / "notion.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("notion.json must contain an object")
    return settings
