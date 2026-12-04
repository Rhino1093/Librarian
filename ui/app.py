"""The main window and the controller every panel and dialog talks to.

Rule of the house: file work happens on one worker thread, holding the run
lock, at background priority. The worker never touches a widget - it puts
progress events on a queue that the main thread drains with after().
"""
import logging
import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from librarian import APP_VERSION, logs, paths, scheduler, system
from librarian.engine import Engine, format_size
from librarian.ledger import Ledger
from librarian.rules import Rule, RuleStore, duplicate
from librarian.settings import Settings, parse_time
from ui.log_panel import LogPanel
from ui.preview_dialog import PreviewDialog
from ui.rule_dialog import RuleDialog
from ui.rules_panel import RulesPanel
from ui.settings_dialog import SettingsDialog
from ui.theme import (THEME, FlatButton, apply_app_icon, apply_dark_titlebar, apply_ttk_theme,
                      get_ui_font_family, make_label, set_taskbar_identity)

log = logging.getLogger('app')

PROGRESS_POLL_MS = 100
RESULTS_REFRESH_MS = 60_000   # pick up results of a scheduled run that finished in the background


class LibrarianApp:
    """Top-level window and controller."""

    def __init__(self):
        """Create the window, load data, and show it."""
        set_taskbar_identity()  # before the first window, or the taskbar shows Python's icon
        self.root = tk.Tk()
        self.root.title("Librarian")
        self.root.geometry("1040x860")
        self.root.minsize(860, 700)
        self.root.configure(bg=THEME['bg'])
        apply_dark_titlebar(self.root)
        apply_app_icon(self.root)
        apply_ttk_theme()  # must precede every ttk widget

        self.settings = Settings()
        self.store = RuleStore()
        self.ledger = Ledger()
        self.lock = system.RunLock()
        self.roots = self.settings.roots()
        self.rules = []

        self._events = queue.Queue()
        self._stop = threading.Event()
        self._worker = None

        self._build_ui()
        self.log_panel.attach()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.reload()
        self.root.after(PROGRESS_POLL_MS, self._drain_events)
        self.root.after(RESULTS_REFRESH_MS, self._periodic_refresh)
        threading.Thread(target=self._check_schedule, daemon=True).start()

    # ------------------------------------------------------------------ layout

    def _build_ui(self):
        """Header, automations, activity log, progress bar."""
        header = tk.Frame(self.root, bg=THEME['bg'])
        header.pack(fill='x', padx=20, pady=(16, 4))
        tk.Label(header, text="Librarian", font=(get_ui_font_family(), 18, 'bold'),
                 bg=THEME['bg'], fg=THEME['brand_text']).pack(side='left')
        make_label(header, "  file automations", muted=True, size=11).pack(side='left', pady=(6, 0))
        FlatButton(header, text="Settings", tier='neutral', compact=True,
                   command=self.open_settings).pack(side='right')
        self.schedule_label = make_label(header, "", muted=True, size=9)
        self.schedule_label.pack(side='right', padx=(0, 12))

        self.rules_panel = RulesPanel(self.root, controller=self)
        self.rules_panel.pack(fill='both', expand=True, padx=20, pady=(6, 4))

        self.log_panel = LogPanel(self.root, controller=self)
        self.log_panel.pack(fill='both', expand=True, padx=20, pady=(0, 4))

        bottom = tk.Frame(self.root, bg=THEME['bg'])
        bottom.pack(fill='x', padx=20, pady=(0, 14))
        self.status_label = make_label(bottom, "Ready", muted=True, size=9, anchor='w')
        self.status_label.pack(fill='x')
        self.progress = ttk.Progressbar(bottom, maximum=100, style='Brand.Horizontal.TProgressbar')
        self.progress.pack(fill='x', pady=(4, 0))

    # ------------------------------------------------------------------ data

    def reload(self):
        """Re-read rules, run results and folder roots, and redraw the table."""
        try:
            self.rules = self.store.load()
        except ValueError as e:  # damaged rules.json - already moved aside by the store
            messagebox.showerror("Automations couldn't be loaded", str(e), parent=self.root)
            self.rules = []
        self.roots = self.settings.roots()
        try:
            last_runs = self.ledger.last_runs()
        except Exception:
            log.warning("Couldn't read run results", exc_info=True)
            last_runs = {}
        self.rules_panel.show(self.rules, last_runs, self.roots)

    def _periodic_refresh(self):
        """Refresh results now and then, so a background run's outcome shows up."""
        if not self.busy:
            try:
                self.rules_panel.show(self.rules, self.ledger.last_runs(), self.roots)
            except Exception:
                pass
        self.root.after(RESULTS_REFRESH_MS, self._periodic_refresh)

    def _check_schedule(self):
        """Worker: read the task status and repair a stale or missing task.

        If the app was moved (new exe location) the task would launch a file
        that no longer exists, and nothing would say so. Re-registering on
        startup quietly fixes that.
        """
        status = scheduler.status()
        if self.settings['schedule_enabled'] and (not status.exists or not status.points_here):
            hour_minute = parse_time(self.settings['schedule_time']) or (12, 30)
            ok, message = scheduler.register(*hour_minute)
            log.info("Daily run task %s: %s", "repaired" if ok else "could not be repaired", message)
            status = scheduler.status()
        # Via the event queue, not root.after(): this runs on a worker thread,
        # possibly before mainloop() has started, when Tk calls from another
        # thread raise 'main thread is not in main loop'.
        self._events.put({'type': 'call', 'fn': lambda: self._show_schedule(status)})

    def _show_schedule(self, status):
        """Header text for the schedule."""
        if self.settings['schedule_enabled'] and status.exists:
            text = f"Daily at {self.settings['schedule_time']}  ·  next: {status.next_run}"
        elif self.settings['schedule_enabled']:
            text = "Daily run is ON in Settings but Windows has no task - open Settings and Save"
        else:
            text = "Daily run is off (Settings)"
        self.schedule_label.config(text=text)

    # ------------------------------------------------------------------ editing

    @property
    def busy(self):
        """True while a run is in progress."""
        return self._worker is not None and self._worker.is_alive()

    def _guard_busy(self):
        """Explain and return True if something can't be done during a run."""
        if self.busy:
            messagebox.showinfo("Run in progress", "Wait for the current run to finish (or press Stop) first.",
                                parent=self.root)
            return True
        return False

    def add_rule(self):
        """Open the form for a new automation."""
        if self._guard_busy():
            return
        rule = RuleDialog(self.root, Rule(), self.roots, self.ledger, is_new=True).show()
        if rule:
            self.store.upsert(rule)
            log.info("Added automation '%s'", rule.name)
            self.reload()
            self.rules_panel.tree.selection_set(rule.id)

    def edit_selected(self):
        """Edit the selected automation."""
        selected = self.rules_panel.selected_rules()
        if not selected or self._guard_busy():
            return
        rule = RuleDialog(self.root, selected[0], self.roots, self.ledger, is_new=False).show()
        if rule:
            self.store.upsert(rule)
            log.info("Saved automation '%s'", rule.name)
            self.reload()

    def duplicate_selected(self):
        """Copy the selected automation and open the copy for editing."""
        selected = self.rules_panel.selected_rules()
        if not selected or self._guard_busy():
            return
        clone = RuleDialog(self.root, duplicate(selected[0]), self.roots, self.ledger, is_new=True).show()
        if clone:
            self.store.upsert(clone)
            log.info("Added automation '%s' (duplicated from '%s')", clone.name, selected[0].name)
            self.reload()
            self.rules_panel.tree.selection_set(clone.id)

    def toggle_selected(self):
        """Flip enabled/disabled on the selection."""
        selected = self.rules_panel.selected_rules()
        if not selected or self._guard_busy():
            return
        for rule in selected:
            rule.enabled = not rule.enabled
            self.store.upsert(rule)
            log.info("%s '%s'", "Enabled" if rule.enabled else "Disabled", rule.name)
        self.reload()

    def remove_selected(self):
        """Delete the selected automations (never touches any files)."""
        selected = self.rules_panel.selected_rules()
        if not selected or self._guard_busy():
            return
        names = "\n".join(f"  • {r.name}" for r in selected)
        if not messagebox.askyesno("Remove automations?",
                                   f"Remove these automations?\n\n{names}\n\nNo files are touched - "
                                   "anything already copied or moved stays where it is.", parent=self.root):
            return
        for rule in selected:
            self.store.delete(rule.id)
            self.ledger.forget_rule(rule.id)
            log.info("Removed automation '%s'", rule.name)
        self.reload()

    def reset_history_selected(self):
        """Make an automation forget which files it already handled."""
        selected = self.rules_panel.selected_rules()
        if not selected or self._guard_busy():
            return
        if not messagebox.askyesno(
                "Forget what's been copied?",
                "The selected automation(s) will forget which files they've already handled. The next run "
                "re-checks every matching file against the destination using your 'if it already exists' "
                "choice.\n\nNo files are deleted. Continue?", parent=self.root):
            return
        for rule in selected:
            count = self.ledger.forget_rule(rule.id)
            log.info("'%s' forgot %d handled file(s)", rule.name, count)

    def open_folder(self, which):
        """Open the selected automation's source or destination in Explorer."""
        selected = self.rules_panel.selected_rules()
        if not selected:
            return
        try:
            folder = paths.expand(getattr(selected[0], which), self.roots)
        except paths.PathTokenError as e:
            messagebox.showwarning("Folder not available", str(e), parent=self.root)
            return
        if not os.path.isdir(folder):
            messagebox.showwarning("Folder not found", f"This folder doesn't exist yet:\n{folder}", parent=self.root)
            return
        system.open_in_explorer(folder)

    def import_rules(self):
        """Add automations from an export file."""
        if self._guard_busy():
            return
        path = filedialog.askopenfilename(parent=self.root, title="Import automations",
                                          filetypes=[("Librarian automations", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            imported = self.store.import_rules(path)
        except ValueError as e:
            messagebox.showerror("Import failed", str(e), parent=self.root)
            return
        log.info("Imported %d automation(s) from %s", len(imported), path)
        self.reload()
        missing = [r.name for r in imported if not self._folders_resolve(r)]
        note = ("\n\nThese need their folders fixed on this PC (Edit them):\n" + "\n".join(missing)) if missing else ""
        messagebox.showinfo("Imported", f"Added {len(imported)} automation(s).{note}", parent=self.root)

    def _folders_resolve(self, rule):
        """True if both of a rule's folders can be resolved on this PC."""
        try:
            paths.expand(rule.source, self.roots)
            paths.expand(rule.destination, self.roots)
            return True
        except paths.PathTokenError:
            return False

    def export_rules(self):
        """Save the selected automations (or all) to a file to share."""
        rules = self.rules_panel.selected_rules() or self.rules
        if not rules:
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Export automations", defaultextension=".json",
            initialfile=f"Librarian automations {datetime.now():%Y-%m-%d}.json",
            filetypes=[("Librarian automations", "*.json")])
        if path:
            self.store.export_rules(rules, path)
            log.info("Exported %d automation(s) to %s", len(rules), path)
            messagebox.showinfo("Exported", f"Saved {len(rules)} automation(s) to:\n{path}\n\n"
                                "Folders inside ACC Docs and OneDrive will work on a teammate's PC as-is.",
                                parent=self.root)

    def open_settings(self):
        """Settings dialog; re-reads roots and schedule after saving."""
        if SettingsDialog(self.root, self.settings).show():
            log.info("Settings saved")
            self.reload()
            threading.Thread(target=self._check_schedule, daemon=True).start()

    # ------------------------------------------------------------------ running

    def run_selected(self):
        """Run the selected automations (even disabled ones - the user asked)."""
        selected = self.rules_panel.selected_rules()
        if selected:
            self.run_rules(selected)

    def run_all(self):
        """Run every enabled automation."""
        enabled = [r for r in self.rules if r.enabled]
        if not enabled:
            messagebox.showinfo("Nothing to run", "No automations are enabled.", parent=self.root)
            return
        self.run_rules(enabled)

    def preview_selected(self):
        """Preview the selection, or every enabled automation if none is selected."""
        rules = self.rules_panel.selected_rules() or [r for r in self.rules if r.enabled]
        if rules and not self._guard_busy():
            PreviewDialog(self.root, self, rules, self.roots, self.ledger)

    def run_rules(self, rules):
        """Start a run on the worker thread."""
        if self._guard_busy():
            return
        if not self.lock.acquire():
            messagebox.showinfo("Already running",
                                "The daily run is working right now in the background. "
                                "Try again in a few minutes - its results will appear here.", parent=self.root)
            return
        self._stop.clear()
        self.rules_panel.set_busy(True)
        self.progress.config(value=0)
        roots = self.roots

        def work():
            results = []
            try:
                with system.background_priority():
                    results = Engine(roots, ledger=self.ledger).run(
                        rules, trigger='manual', progress=self._events.put, stop=self._stop)
            except Exception as e:
                log.exception("Run crashed")
                self._events.put({'type': 'crash', 'error': f"{type(e).__name__}: {e}"})
            finally:
                self.lock.release()
                self._events.put({'type': 'finished', 'results': results})

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def stop(self):
        """Ask the run to stop after the current chunk."""
        if self.busy:
            self._stop.set()
            self.status_label.config(text="Stopping...")
            log.warning("Stop requested")

    def _drain_events(self):
        """Main thread: apply progress events from the worker."""
        try:
            while True:
                event = self._events.get_nowait()
                kind = event.get('type')
                if kind == 'rule_start':
                    self.status_label.config(text=f"Running '{event['rule']}' ({event['index'] + 1} of {event['count']})")
                    self.progress.config(value=0)
                elif kind == 'file_start':
                    self.status_label.config(text=f"{event['rule']}: {event['file']}  "
                                                  f"({event['index']} of {event['count']}, {format_size(event['size'])})")
                    self.progress.config(value=0)
                elif kind == 'file_progress' and event.get('total'):
                    self.progress.config(value=100 * event['done'] / event['total'])
                elif kind == 'call':
                    event['fn']()
                elif kind == 'crash':
                    messagebox.showerror("Run failed", f"The run stopped unexpectedly:\n\n{event['error']}\n\n"
                                         "Use 'Export Diagnostics' and send the file for help.", parent=self.root)
                elif kind == 'finished':
                    self._finished(event['results'])
        except queue.Empty:
            pass
        finally:
            self.root.after(PROGRESS_POLL_MS, self._drain_events)

    def _finished(self, results):
        """Main thread: wrap up a run."""
        self.rules_panel.set_busy(False)
        self.progress.config(value=0)
        copied = sum(r.copied for r in results)
        moved = sum(r.moved for r in results)
        failed = [r for r in results if r.status == 'error']
        self.status_label.config(text=f"Finished {datetime.now():%H:%M} - {copied} copied, {moved} moved"
                                      + (f", {len(failed)} with problems" if failed else ""))
        self.reload()
        if failed:
            lines = "\n\n".join(f"• {r.rule_name}: " + "\n   ".join(r.problems[:3]) for r in failed)
            messagebox.showwarning("Some automations had problems", lines, parent=self.root)

    # ------------------------------------------------------------------ logs

    def open_logs_folder(self):
        """Open the logs folder in Explorer."""
        system.open_in_explorer(str(paths.logs_dir()))

    def export_diagnostics(self):
        """Zip logs + config for troubleshooting, then show it in Explorer."""
        default_dir = os.path.join(os.environ.get('USERPROFILE', ''), 'Desktop')
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save diagnostics", defaultextension=".zip",
            initialdir=default_dir if os.path.isdir(default_dir) else None,
            initialfile=f"Librarian-diagnostics-{datetime.now():%Y%m%d-%H%M}.zip",
            filetypes=[("Zip file", "*.zip")])
        if not path:
            return
        status = scheduler.status()
        running = system.running_process_names()
        extra = "\n".join([
            f"Automations: {len(self.rules)} ({sum(r.enabled for r in self.rules)} enabled)",
            f"Folders detected: {self.roots}",
            f"Scheduled task: exists={status.exists} next={status.next_run} last={status.last_run} "
            f"result={status.last_result} points_here={status.points_here}",
            f"Task command: {status.command}",
            f"Desktop Connector running: {'desktopconnector.applications.tray.exe' in running}",
            f"OneDrive running: {'onedrive.exe' in running}",
        ])
        try:
            logs.export_diagnostics(path, extra)
        except OSError as e:
            messagebox.showerror("Couldn't save", f"{e}\n\nTry saving to your Desktop instead.", parent=self.root)
            return
        log.info("Diagnostics saved to %s", path)
        system.open_in_explorer(path)

    # ------------------------------------------------------------------ lifecycle

    def _on_close(self):
        """Confirm before closing mid-run; stop cleanly so no temp files are left."""
        if self.busy:
            if not messagebox.askyesno("Run in progress",
                                       "A run is still going. Stop it and close?", parent=self.root):
                return
            self._stop.set()
            # Stop is checked between 8 MB chunks; reading one chunk of an online-only
            # file can take a while on a slow connection, so allow time to clean up.
            self._worker.join(timeout=30)
        self.root.destroy()

    def run(self):
        """Enter the Tk main loop."""
        log.info("Librarian %s started - data folder %s", APP_VERSION, paths.data_dir())
        self.root.mainloop()
