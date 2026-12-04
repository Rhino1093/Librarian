"""Librarian - daily file automations (copy / move / rename between folders).

    python main.py                 open the window
    python main.py --scheduled     the daily run Task Scheduler starts (no window)
    python main.py --run-now       run all enabled automations now, no idle wait, log to console
    python main.py --preview       print what a run would do, change nothing
"""
import argparse
import logging
import os
import sys


def ensure_stdio():
    """Give stdout/stderr somewhere to go in a windowed build.

    A --windowed PyInstaller exe (and pythonw.exe) sets them to None, so any
    library that prints raises "'NoneType' object has no attribute 'write'" -
    only in the packaged build, which makes it miserable to diagnose.
    """
    for name in ('stdout', 'stderr'):
        if getattr(sys, name, None) is None:
            try:
                setattr(sys, name, open(os.devnull, 'w', encoding='utf-8'))
            except Exception:
                pass


def run_cli(preview: bool) -> int:
    """--run-now / --preview: work from a terminal, printing to the console."""
    from librarian import logs, system
    from librarian.engine import Engine
    from librarian.rules import RuleStore
    from librarian.settings import Settings

    logs.setup_logging('cli', console=True)
    settings = Settings()
    rules = [r for r in RuleStore().load() if r.enabled]
    if not rules:
        print("No enabled automations. Open the app (python main.py) to add one.")
        return 0
    engine = Engine(settings.roots())

    if preview:
        for plan in engine.preview(rules):
            print(f"\n== {plan.rule.name}: {plan.summary()}")
            for a in plan.actions:
                if not (a.kind == 'skip' and a.routine):
                    print(f"   {a.describe():<16} {os.path.basename(a.source)}  ->  {a.dest or a.reason}")
        return 0

    with system.RunLock() as got_lock:
        if not got_lock:
            print("Another run is in progress (the app window or the daily run). Try again shortly.")
            return 1
        results = engine.run(rules, trigger='cli')
    return 1 if any(r.status == 'error' for r in results) else 0


def run_gui() -> int:
    """Open the window."""
    from librarian import logs
    from librarian.settings import Settings

    logs.setup_logging('ui')
    logs.cleanup_old_logs(int(Settings()['log_retention_days']))
    try:
        from ui.app import LibrarianApp
        LibrarianApp().run()
        return 0
    except Exception as e:
        logging.getLogger('app').exception("Startup failed")
        try:
            from tkinter import messagebox
            messagebox.showerror("Librarian couldn't start",
                                 f"{type(e).__name__}: {e}\n\nThe details are in the log file "
                                 f"({logs.current_log_file()}).")
        except Exception:
            pass
        return 1


def main() -> int:
    """Parse arguments and dispatch."""
    ensure_stdio()
    parser = argparse.ArgumentParser(description="Librarian file automations")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--scheduled', action='store_true', help="daily run (waits for idle, no window)")
    mode.add_argument('--run-now', action='store_true', help="run enabled automations now")
    mode.add_argument('--preview', action='store_true', help="show what would happen, change nothing")
    args = parser.parse_args()

    if args.scheduled:
        from librarian.runner import scheduled_run
        return scheduled_run()
    if args.run_now or args.preview:
        return run_cli(preview=args.preview)
    return run_gui()


if __name__ == '__main__':
    sys.exit(main())
