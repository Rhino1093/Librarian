"""App-wide settings (schedule, notifications, folder roots, log retention).

Stored as settings.json in the data folder. Unknown keys are kept and missing
keys are filled from DEFAULTS, so adding a setting in a later version never
breaks an existing install.
"""
from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, Optional

from librarian import paths

SETTINGS_FILENAME = "settings.json"

DEFAULTS: Dict[str, Any] = {
    "schedule_enabled": False,
    "schedule_time": "12:30",
    # Before a scheduled run starts, wait until there's been no keyboard/mouse
    # input for this long and the CPU is quiet...
    "idle_minutes": 5,
    "idle_cpu_percent": 30,
    # ...but never wait longer than this. After it, run anyway at low priority,
    # because a daily job that silently never runs is worse than a slower PC.
    "max_idle_wait_minutes": 180,
    "notify_on_error": True,
    "notify_on_success": False,
    "log_retention_days": 30,
    # Blank = auto-detect. See paths.detect_roots().
    "roots": {"ACCDocs": "", "OneDrive": ""},
}

_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_time(text: str) -> Optional[tuple]:
    """'12:30' -> (12, 30); anything invalid -> None."""
    match = _TIME_RE.match((text or "").strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


class Settings:
    """Read/write access to settings.json."""

    def __init__(self, path: Optional[Path] = None):
        """Open the settings file, defaulting to the data folder."""
        self.path = Path(path) if path else paths.data_dir() / SETTINGS_FILENAME
        self.values: Dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        """Re-read the file. A damaged file falls back to defaults (and is kept
        aside) - settings are cheap to re-enter, a crash on startup is not."""
        stored: Dict[str, Any] = {}
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self.path.replace(self.path.with_suffix(".corrupt.json"))
        merged = deepcopy(DEFAULTS)
        for key, value in stored.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value
        self.values = merged

    def save(self) -> None:
        """Write atomically."""
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.values, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def __getitem__(self, key: str) -> Any:
        """settings['schedule_time']"""
        return self.values.get(key, DEFAULTS.get(key))

    def __setitem__(self, key: str, value: Any) -> None:
        """settings['schedule_time'] = '13:00' (call save() afterwards)."""
        self.values[key] = value

    def roots(self) -> Dict[str, str]:
        """This computer's resolved root folders, honouring any overrides."""
        return paths.detect_roots(self["roots"])
