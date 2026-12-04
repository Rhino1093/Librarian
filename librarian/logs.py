"""Logging: a readable daily text log, a machine-readable action history, and
the "Export diagnostics" bundle.

Two formats on purpose:
  logs/librarian_YYYYMMDD.log   for a person - one line per event, plain English.
  logs/history_YYYYMM.jsonl     for tooling (or Claude) - one JSON object per file
                                action, with every field, easy to filter.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from librarian import APP_VERSION, paths

LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(process_tag)s] %(name)s: %(message)s"


def _install_process_tag(tag: str) -> None:
    """Stamp every log record with 'ui' or 'scheduled', so lines from the window
    and from the background run can be told apart in the shared daily file.

    Done with a record factory rather than a filter because filters on the root
    logger don't run for records propagated up from child loggers, and every
    handler added later (the UI's log panel) would need its own copy.
    """
    base_factory = logging.getLogRecordFactory()
    # Unwrap a factory we installed earlier, so calling setup twice doesn't nest.
    base_factory = getattr(base_factory, "_librarian_base", base_factory)

    def factory(*args, **kwargs):
        record = base_factory(*args, **kwargs)
        record.process_tag = tag
        return record

    factory._librarian_base = base_factory
    logging.setLogRecordFactory(factory)


def current_log_file() -> Path:
    """Today's text log."""
    return paths.logs_dir() / f"librarian_{datetime.now():%Y%m%d}.log"


def setup_logging(process_tag: str, level: int = logging.INFO, console: bool = False) -> Path:
    """Send all logging to today's file (and optionally the console). Returns the file path.

    Both processes append to the same daily file; Windows allows that, and one
    file per day is easier to hand over than one per process.
    """
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    _install_process_tag(process_tag)
    formatter = logging.Formatter(LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")

    log_file = current_log_file()
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if console and sys.stderr:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        root.addHandler(stream)
    return log_file


class History:
    """Appends one JSON line per file action to logs/history_YYYYMM.jsonl."""

    _lock = threading.Lock()

    def write(self, **event) -> None:
        """Record an event. Never raises - history is diagnostics, not the job."""
        event.setdefault("ts", datetime.now().isoformat(timespec="seconds"))
        try:
            line = json.dumps(event, default=str, ensure_ascii=False)
            target = paths.logs_dir() / f"history_{datetime.now():%Y%m}.jsonl"
            with self._lock, open(target, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            logging.getLogger(__name__).debug("Could not write history line", exc_info=True)


def cleanup_old_logs(retention_days: int) -> int:
    """Delete logs older than retention_days. Returns how many were removed."""
    cutoff = time.time() - max(1, retention_days) * 86400
    removed = 0
    for pattern in ("librarian_*.log", "history_*.jsonl"):
        for file in paths.logs_dir().glob(pattern):
            try:
                if file.stat().st_mtime < cutoff:
                    file.unlink()
                    removed += 1
            except OSError:
                pass
    return removed


def export_diagnostics(dest_zip: Path, extra_text: str = "", days: int = 14) -> Path:
    """Zip up recent logs, history, rules and settings for troubleshooting.

    extra_text lets the caller add things only it knows (scheduled task status,
    detected folders) as summary.txt at the top of the zip.
    """
    dest_zip = Path(dest_zip)
    cutoff = time.time() - days * 86400
    data = paths.data_dir()

    summary = [
        f"Librarian {APP_VERSION} diagnostics - {datetime.now():%Y-%m-%d %H:%M:%S}",
        f"Python {sys.version.split()[0]} | {platform.platform()} | frozen={paths.is_frozen()}",
        f"Data folder: {data}",
        "",
        extra_text,
    ]

    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("summary.txt", "\n".join(summary))
        for name in ("rules.json", "settings.json"):
            if (data / name).exists():
                zf.write(data / name, name)
        for file in sorted(paths.logs_dir().iterdir()):
            try:
                if file.is_file() and file.stat().st_mtime >= cutoff:
                    zf.write(file, f"logs/{file.name}")
            except OSError:
                pass
    return dest_zip


def tail(path: Path, lines: int = 200) -> Iterable[str]:
    """Last N lines of a text file (for showing recent activity)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.readlines()[-lines:]
    except OSError:
        return []
