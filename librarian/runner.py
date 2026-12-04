"""The headless daily run that Task Scheduler starts (main.py --scheduled).

Sequence: wait for the PC to go idle (bounded) -> take the run lock -> run
every enabled automation at background priority -> tidy old logs -> notify.
"""
from __future__ import annotations

import logging
import time
from typing import List

from librarian import logs, paths, system
from librarian.engine import Engine, RuleResult
from librarian.rules import RuleStore
from librarian.settings import Settings

log = logging.getLogger("scheduled")

# If the window (or another run) holds the lock, keep trying this long.
LOCK_WAIT_MINUTES = 60


def notification_text(results: List[RuleResult]) -> tuple:
    """(title, message, is_error) summarising a run for a toast."""
    failed = [r for r in results if r.status == "error"]
    copied = sum(r.copied for r in results)
    moved = sum(r.moved for r in results)
    if failed:
        names = ", ".join(r.rule_name for r in failed[:3]) + ("..." if len(failed) > 3 else "")
        return ("Librarian: some automations had problems",
                f"{names}: {failed[0].message()}  - Open Librarian for details.", True)
    parts = [f"{copied} copied" if copied else "", f"{moved} moved" if moved else ""]
    return "Librarian finished", ", ".join(p for p in parts if p) or "Nothing new today.", False


def scheduled_run(skip_idle_wait: bool = False) -> int:
    """Entry point for the daily task. Returns a process exit code (0 = fine)."""
    settings = Settings()
    logs.setup_logging("scheduled")
    log.info("Scheduled run starting")

    try:
        if not skip_idle_wait:
            outcome = system.wait_for_idle(
                idle_minutes=float(settings["idle_minutes"]),
                cpu_limit=float(settings["idle_cpu_percent"]),
                max_wait_minutes=float(settings["max_idle_wait_minutes"]),
            )
            if outcome == "timeout":
                log.info("PC didn't go idle within %s min - running anyway at low priority",
                         settings["max_idle_wait_minutes"])
            else:
                log.info("PC is idle - starting")

        lock = system.RunLock()
        deadline = time.monotonic() + LOCK_WAIT_MINUTES * 60
        while not lock.acquire():
            if time.monotonic() > deadline:
                log.warning("Another run has been going for over %d min - skipping today's scheduled run",
                            LOCK_WAIT_MINUTES)
                return 0
            time.sleep(60)

        try:
            rules = [r for r in RuleStore().load() if r.enabled]
            if not rules:
                log.info("No enabled automations - nothing to do")
                return 0
            with system.background_priority():
                results = Engine(settings.roots()).run(rules, trigger="scheduled")
        finally:
            lock.release()

        logs.cleanup_old_logs(int(settings["log_retention_days"]))
        title, message, is_error = notification_text(results)
        if (is_error and settings["notify_on_error"]) or \
                (not is_error and settings["notify_on_success"] and any(r.did_work for r in results)):
            system.notify(title, message, open_path=str(paths.logs_dir()))
        return 1 if is_error else 0

    except Exception as e:
        # Anything unexpected: log the traceback for diagnosis and tell the
        # user, since nobody is watching a scheduled run.
        log.exception("Scheduled run crashed")
        if settings["notify_on_error"]:
            system.notify("Librarian: the daily run crashed",
                          f"{type(e).__name__}: {e}. Open Librarian > Export diagnostics and send it for help.",
                          open_path=str(paths.logs_dir()))
        return 2
