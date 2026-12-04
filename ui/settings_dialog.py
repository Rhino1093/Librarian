"""Settings: the daily schedule, notifications, folder roots and log retention."""
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

from librarian import paths, scheduler, system
from librarian.settings import parse_time
from ui.theme import (THEME, FlatButton, center_on, check_options, entry_options,
                      make_dialog, make_label, make_section)


class SettingsDialog:
    """Modal settings form. Saving also creates/removes the Windows scheduled task."""

    def __init__(self, parent, settings):
        """Build the form from a Settings object."""
        self.parent, self.settings = parent, settings
        self.saved = False
        s = settings
        self.vars = {
            'schedule_enabled': tk.BooleanVar(value=bool(s['schedule_enabled'])),
            'schedule_time': tk.StringVar(value=s['schedule_time']),
            'idle_minutes': tk.StringVar(value=str(s['idle_minutes'])),
            'max_idle_wait_minutes': tk.StringVar(value=str(s['max_idle_wait_minutes'])),
            'notify_on_error': tk.BooleanVar(value=bool(s['notify_on_error'])),
            'notify_on_success': tk.BooleanVar(value=bool(s['notify_on_success'])),
            'log_retention_days': tk.StringVar(value=str(s['log_retention_days'])),
            'root_ACCDocs': tk.StringVar(value=s['roots'].get('ACCDocs', '')),
            'root_OneDrive': tk.StringVar(value=s['roots'].get('OneDrive', '')),
        }

        self.dialog = make_dialog(parent, "Settings")
        self.dialog.resizable(False, False)
        body = tk.Frame(self.dialog, bg=THEME['bg'])
        body.pack(fill='both', expand=True, padx=18, pady=14)

        # Schedule
        sched = make_section(body, "Daily run")
        sched.pack(fill='x', pady=4)
        row = tk.Frame(sched, bg=THEME['bg'])
        row.pack(fill='x')
        tk.Checkbutton(row, text="Run enabled automations every day at", variable=self.vars['schedule_enabled'],
                       **check_options()).pack(side='left')
        tk.Entry(row, textvariable=self.vars['schedule_time'], width=6, **entry_options()).pack(side='left', padx=4)
        make_label(row, "(24-hour, e.g. 12:30)", muted=True, size=9).pack(side='left')

        row = tk.Frame(sched, bg=THEME['bg'])
        row.pack(fill='x', pady=(4, 0))
        make_label(row, "First wait until the PC has been idle for").pack(side='left', padx=(22, 0))
        tk.Entry(row, textvariable=self.vars['idle_minutes'], width=4, **entry_options()).pack(side='left', padx=4)
        make_label(row, "min, but no longer than").pack(side='left')
        tk.Entry(row, textvariable=self.vars['max_idle_wait_minutes'], width=5, **entry_options()).pack(side='left', padx=4)
        make_label(row, "min - then run anyway.").pack(side='left')
        make_label(sched, "Runs at low priority so it won't slow down Revit or Navisworks. If the PC is off or "
                          "asleep at that time, it runs when you next sign in.",
                   muted=True, size=9, wraplength=620, justify='left').pack(anchor='w', padx=22, pady=(4, 0))
        self.task_label = make_label(sched, "Checking Windows Task Scheduler...", muted=True, size=9)
        self.task_label.pack(anchor='w', padx=22, pady=(4, 0))

        # Notifications
        notes = make_section(body, "Windows notifications")
        notes.pack(fill='x', pady=4)
        tk.Checkbutton(notes, text="When a daily run has a problem", variable=self.vars['notify_on_error'],
                       **check_options()).pack(anchor='w')
        row = tk.Frame(notes, bg=THEME['bg'])
        row.pack(fill='x')
        tk.Checkbutton(row, text="When a daily run copies or moves files", variable=self.vars['notify_on_success'],
                       **check_options()).pack(side='left')
        FlatButton(row, text="Send Test Notification", tier='neutral', compact=True,
                   command=self._test_notification).pack(side='right')

        # Folders
        folders = make_section(body, "Folders (leave blank to detect automatically)")
        folders.pack(fill='x', pady=4)
        folders.columnconfigure(1, weight=1)
        detected = paths.detect_roots({})
        for i, (token, label) in enumerate((('ACCDocs', "ACC Docs (Desktop Connector)"), ('OneDrive', "OneDrive"))):
            make_label(folders, label).grid(row=i * 2, column=0, sticky='w', padx=(0, 8), pady=(3, 0))
            tk.Entry(folders, textvariable=self.vars[f'root_{token}'], width=52,
                     **entry_options()).grid(row=i * 2, column=1, sticky='ew', pady=(3, 0))
            FlatButton(folders, text="Browse...", tier='neutral', compact=True,
                       command=lambda t=token: self._browse(t)).grid(row=i * 2, column=2, padx=(6, 0), pady=(3, 0))
            make_label(folders, f"Detected: {detected.get(token, 'not found on this PC')}", muted=True,
                       size=8).grid(row=i * 2 + 1, column=1, sticky='w')

        # Logs
        logs = make_section(body, "Logs")
        logs.pack(fill='x', pady=4)
        row = tk.Frame(logs, bg=THEME['bg'])
        row.pack(fill='x')
        make_label(row, "Keep logs for").pack(side='left')
        tk.Entry(row, textvariable=self.vars['log_retention_days'], width=5, **entry_options()).pack(side='left', padx=4)
        make_label(row, f"days.   Data folder: {paths.data_dir()}", muted=True, size=9).pack(side='left')

        buttons = tk.Frame(self.dialog, bg=THEME['bg'])
        buttons.pack(fill='x', padx=18, pady=(0, 14))
        FlatButton(buttons, text="Cancel", command=self.dialog.destroy, tier='neutral').pack(side='right')
        FlatButton(buttons, text="Save", command=self._save, tier='filled').pack(side='right', padx=(0, 8))

        threading.Thread(target=self._load_task_status, daemon=True).start()

    def _load_task_status(self):
        """Worker: ask Task Scheduler (takes ~0.5 s) without freezing the dialog."""
        text = scheduler.status().describe()
        try:
            self.dialog.after(0, lambda: self.task_label.winfo_exists() and self.task_label.config(
                text=f"Windows Task Scheduler: {text}"))
        except Exception:
            pass

    def _browse(self, token):
        """Pick a root folder."""
        chosen = filedialog.askdirectory(parent=self.dialog, title=f"Choose your {token} folder")
        if chosen:
            self.vars[f'root_{token}'].set(os.path.normpath(chosen))

    def _test_notification(self):
        """Fire a toast so the user can confirm notifications reach them."""
        def work():
            ok = system.notify("Librarian test", "Notifications are working.", open_path=str(paths.logs_dir()))
            if not ok:
                self.dialog.after(0, lambda: messagebox.showwarning(
                    "Notification failed",
                    "Windows didn't show the notification. Check Settings > System > Notifications "
                    "is on (and Focus / Do Not Disturb is off). Details are in the log.", parent=self.dialog))
        threading.Thread(target=work, daemon=True).start()

    def _number(self, key, label, minimum=0):
        """Read a whole number field or raise ValueError with a fix-it message."""
        text = self.vars[key].get().strip()
        try:
            value = int(text)
        except ValueError:
            raise ValueError(f"'{label}' must be a whole number (you typed '{text}').")
        if value < minimum:
            raise ValueError(f"'{label}' must be at least {minimum}.")
        return value

    def _save(self):
        """Validate, save, then apply the schedule to Windows."""
        try:
            hour_minute = parse_time(self.vars['schedule_time'].get())
            if not hour_minute:
                raise ValueError("Time must be 24-hour HH:MM, e.g. 12:30 or 17:45.")
            idle = self._number('idle_minutes', "Idle for")
            max_wait = self._number('max_idle_wait_minutes', "No longer than")
            retention = self._number('log_retention_days', "Keep logs for", minimum=1)
            for token in ('ACCDocs', 'OneDrive'):
                value = self.vars[f'root_{token}'].get().strip()
                if value and not os.path.isdir(value):
                    raise ValueError(f"The {token} folder doesn't exist: {value}\nBrowse to it, or clear the box "
                                     "to detect it automatically.")
        except ValueError as e:
            messagebox.showwarning("Please fix this", str(e), parent=self.dialog)
            return

        s = self.settings
        s['schedule_enabled'] = self.vars['schedule_enabled'].get()
        s['schedule_time'] = f"{hour_minute[0]:02d}:{hour_minute[1]:02d}"
        s['idle_minutes'], s['max_idle_wait_minutes'], s['log_retention_days'] = idle, max_wait, retention
        s['notify_on_error'] = self.vars['notify_on_error'].get()
        s['notify_on_success'] = self.vars['notify_on_success'].get()
        s['roots'] = {t: self.vars[f'root_{t}'].get().strip() for t in ('ACCDocs', 'OneDrive')}
        s.save()

        if s['schedule_enabled']:
            ok, message = scheduler.register(*hour_minute)
        else:
            ok, message = scheduler.unregister()
        if not ok:
            messagebox.showerror("Schedule not saved", message, parent=self.dialog)
            return
        self.saved = True
        self.dialog.destroy()

    def show(self):
        """Display modally. Returns True if saved."""
        center_on(self.dialog, self.parent)
        self.dialog.grab_set()
        self.dialog.wait_window()
        return self.saved
