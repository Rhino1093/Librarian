"""The Add / Edit automation dialog.

Laid out as three plain questions - where are the files, which files, what
should happen - with a live check at the bottom showing what the automation
would do to the files that are in the folder right now. That check is the main
guard against a wrong wildcard or a name pattern that collides: you see the
result before saving, not after the files have moved.
"""
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from librarian import paths
from librarian.engine import Engine
from librarian.rules import CONFLICT_POLICIES, Rule, validate_rule
from ui.theme import (THEME, FlatButton, center_on, check_options, entry_options,
                      get_ui_font_family, make_dialog, make_label, make_section)

TOKEN_HELP = {
    "{name}": "original name, no extension",
    "{date}": "date from the file name, else modified date (YYYY-MM-DD)",
    "{time}": "time from the file name, else modified time (HHMM)",
    "{ext}": "extension (added automatically if left out)",
    "{modified}": "last-modified date",
    "{today}": "date of the run",
    "{folder}": "name of the folder the file is in",
}

CHECK_DELAY_MS = 700     # wait for typing to pause before re-scanning the folder
CHECK_EXAMPLES = 8


class RuleDialog:
    """Modal form. Call show(); returns the saved Rule, or None if cancelled."""

    def __init__(self, parent, rule: Rule, roots: dict, ledger, is_new: bool):
        """Build the form pre-filled from 'rule'."""
        self.parent = parent
        self.original = rule
        self.roots = roots
        self.ledger = ledger
        self.result = None
        self._check_job = None
        self._check_generation = 0

        self.dialog = make_dialog(parent, "Add Automation" if is_new else f"Edit Automation - {rule.name}")
        self.dialog.resizable(True, True)
        self.dialog.minsize(760, 600)

        self.vars = {
            'name': tk.StringVar(value=rule.name),
            'enabled': tk.BooleanVar(value=rule.enabled),
            'source': tk.StringVar(value=self._display_path(rule.source)),
            'include_subfolders': tk.BooleanVar(value=rule.include_subfolders),
            'keep_subfolders': tk.BooleanVar(value=rule.keep_subfolders),
            'patterns': tk.StringVar(value=rule.patterns),
            'exclude': tk.StringVar(value=rule.exclude),
            'min_size_kb': tk.StringVar(value=str(rule.min_size_kb)),
            'min_age_minutes': tk.StringVar(value=str(rule.min_age_minutes)),
            'action': tk.StringVar(value=rule.action),
            'destination': tk.StringVar(value=self._display_path(rule.destination)),
            'rename': tk.StringVar(value=rule.rename),
            'on_conflict': tk.StringVar(value=rule.on_conflict),
            'notes': tk.StringVar(value=rule.notes),
        }
        self._build()
        for var in self.vars.values():
            var.trace_add('write', lambda *_: self._schedule_check())
        self._schedule_check(immediate=True)

    # ------------------------------------------------------------------ layout

    def _display_path(self, stored: str) -> str:
        """Show the real folder path; fall back to the stored text if its root is missing here."""
        try:
            return paths.expand(stored, self.roots) if stored else ""
        except paths.PathTokenError:
            return stored

    def _build(self):
        """Create every widget."""
        body = tk.Frame(self.dialog, bg=THEME['bg'])
        body.pack(fill='both', expand=True, padx=18, pady=(14, 6))
        body.columnconfigure(0, weight=1)

        top = tk.Frame(body, bg=THEME['bg'])
        top.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        make_label(top, "Name").pack(side='left')
        name_entry = tk.Entry(top, textvariable=self.vars['name'], width=40, **entry_options())
        name_entry.pack(side='left', padx=(8, 16), fill='x', expand=True)
        tk.Checkbutton(top, text="Enabled (runs daily and in Run All)", variable=self.vars['enabled'],
                       **check_options()).pack(side='left')
        name_entry.focus_set()

        # 1. Where
        where = make_section(body, "1.  Where are the files?")
        where.grid(row=1, column=0, sticky='ew', pady=4)
        where.columnconfigure(1, weight=1)
        self._path_row(where, 0, "Source folder", 'source')
        opts = tk.Frame(where, bg=THEME['bg'])
        opts.grid(row=2, column=1, columnspan=2, sticky='w')
        tk.Checkbutton(opts, text="Include subfolders", variable=self.vars['include_subfolders'],
                       command=self._sync_keep_state, **check_options()).pack(side='left')
        self.keep_check = tk.Checkbutton(opts, text="Recreate those subfolders at the destination",
                                         variable=self.vars['keep_subfolders'], **check_options())
        self.keep_check.pack(side='left', padx=(16, 0))
        self._sync_keep_state()

        # 2. Which
        which = make_section(body, "2.  Which files?")
        which.grid(row=2, column=0, sticky='ew', pady=4)
        which.columnconfigure(1, weight=1)
        make_label(which, "Include").grid(row=0, column=0, sticky='w', pady=3)
        tk.Entry(which, textvariable=self.vars['patterns'], **entry_options()).grid(row=0, column=1, sticky='ew', pady=3)
        make_label(which, "* = any text   ? = one character   separate with ;    e.g.  *.nwd    *Pendry*.mp4",
                   muted=True, size=9).grid(row=1, column=1, sticky='w')
        make_label(which, "Exclude").grid(row=2, column=0, sticky='w', pady=3)
        tk.Entry(which, textvariable=self.vars['exclude'], **entry_options()).grid(row=2, column=1, sticky='ew', pady=3)

        limits = tk.Frame(which, bg=THEME['bg'])
        limits.grid(row=3, column=1, sticky='w', pady=(4, 0))
        make_label(limits, "Ignore files smaller than").pack(side='left')
        tk.Entry(limits, textvariable=self.vars['min_size_kb'], width=7, **entry_options()).pack(side='left', padx=4)
        make_label(limits, "KB.     Wait until a file has been unchanged for").pack(side='left')
        tk.Entry(limits, textvariable=self.vars['min_age_minutes'], width=5, **entry_options()).pack(side='left', padx=4)
        make_label(limits, "min").pack(side='left')

        # 3. What
        what = make_section(body, "3.  What should happen?")
        what.grid(row=3, column=0, sticky='ew', pady=4)
        what.columnconfigure(1, weight=1)
        actions = tk.Frame(what, bg=THEME['bg'])
        actions.grid(row=0, column=0, columnspan=3, sticky='w')
        tk.Radiobutton(actions, text="Copy  - the original stays where it is", value='copy',
                       variable=self.vars['action'], **check_options()).pack(side='left')
        tk.Radiobutton(actions, text="Move  - the original is deleted once the copy is verified", value='move',
                       variable=self.vars['action'], **check_options()).pack(side='left', padx=(20, 0))

        self._path_row(what, 1, "Destination folder", 'destination')

        make_label(what, "New name").grid(row=3, column=0, sticky='w', pady=3)
        self.rename_entry = tk.Entry(what, textvariable=self.vars['rename'], **entry_options())
        self.rename_entry.grid(row=3, column=1, columnspan=2, sticky='ew', pady=3)
        tokens = tk.Frame(what, bg=THEME['bg'])
        tokens.grid(row=4, column=1, columnspan=2, sticky='w')
        make_label(tokens, "Blank keeps the original name. Insert:", muted=True, size=9).pack(side='left', padx=(0, 6))
        for token, help_text in TOKEN_HELP.items():
            btn = FlatButton(tokens, text=token, tier='neutral', compact=True, padx=6, pady=1,
                             command=lambda t=token: self._insert_token(t))
            btn.pack(side='left', padx=2)
            _Tooltip(btn, help_text)

        make_label(what, "If a file with that name is already there:").grid(
            row=5, column=0, columnspan=3, sticky='w', pady=(8, 0))
        conflicts = tk.Frame(what, bg=THEME['bg'])
        conflicts.grid(row=6, column=0, columnspan=3, sticky='w', padx=(12, 0))
        for i, (value, label) in enumerate(CONFLICT_POLICIES.items()):
            tk.Radiobutton(conflicts, text=label, value=value, variable=self.vars['on_conflict'],
                           **check_options()).grid(row=i // 2, column=i % 2, sticky='w', padx=(0, 24))

        notes = tk.Frame(body, bg=THEME['bg'])
        notes.grid(row=4, column=0, sticky='ew', pady=(6, 2))
        make_label(notes, "Notes").pack(side='left')
        tk.Entry(notes, textvariable=self.vars['notes'], **entry_options()).pack(side='left', fill='x', expand=True, padx=(8, 0))

        # Live check
        check = make_section(body, "Check - what would happen right now")
        check.grid(row=5, column=0, sticky='nsew', pady=(6, 0))
        body.rowconfigure(5, weight=1)
        self.check_label = make_label(check, "", muted=True, justify='left', anchor='w', wraplength=700)
        self.check_label.pack(fill='x')
        self.check_tree = ttk.Treeview(check, columns=('file', 'what', 'to'), show='headings', height=6,
                                       style='Rules.Treeview')
        for col, text, width in (('file', 'File', 300), ('what', 'Would', 110), ('to', 'Result / reason', 330)):
            self.check_tree.heading(col, text=text, anchor='w')
            self.check_tree.column(col, width=width, anchor='w', stretch=True)
        self.check_tree.pack(fill='both', expand=True, pady=(4, 0))

        buttons = tk.Frame(self.dialog, bg=THEME['bg'])
        buttons.pack(fill='x', padx=18, pady=(6, 14))
        FlatButton(buttons, text="Cancel", command=self.dialog.destroy, tier='neutral').pack(side='right')
        FlatButton(buttons, text="Save", command=self._save, tier='filled').pack(side='right', padx=(0, 8))

        self.dialog.bind('<Escape>', lambda _e: self.dialog.destroy())

    def _path_row(self, parent, row, label, key):
        """Label + entry + Browse button, plus a muted line showing the portable form."""
        make_label(parent, label).grid(row=row, column=0, sticky='w', pady=3, padx=(0, 8))
        tk.Entry(parent, textvariable=self.vars[key], **entry_options()).grid(row=row, column=1, sticky='ew', pady=3)
        FlatButton(parent, text="Browse...", tier='neutral', compact=True,
                   command=lambda: self._browse(key)).grid(row=row, column=2, padx=(6, 0))
        # wraplength keeps a deep ACC path from stretching the whole dialog.
        hint = make_label(parent, "", muted=True, size=8, wraplength=560, justify='left')
        hint.grid(row=row + 1, column=1, sticky='w')

        def refresh(*_):
            portable = paths.tokenize(self.vars[key].get().strip(), self.roots)
            hint.config(text=f"Saved as {portable}  - works on teammates' PCs too"
                        if portable.startswith("{") else "")
        self.vars[key].trace_add('write', refresh)
        refresh()

    def _browse(self, key):
        """Folder picker, starting at the current value if it exists."""
        current = self.vars[key].get().strip()
        start = current if current and os.path.isdir(current) else self.roots.get("ACCDocs") or self.roots.get("Home")
        chosen = filedialog.askdirectory(parent=self.dialog, initialdir=start, title=f"Choose the {key} folder")
        if chosen:
            self.vars[key].set(os.path.normpath(chosen))

    def _sync_keep_state(self):
        """'Recreate subfolders' only means something when subfolders are included."""
        self.keep_check.config(state='normal' if self.vars['include_subfolders'].get() else 'disabled')

    def _insert_token(self, token):
        """Put a token at the cursor in the New name box."""
        self.rename_entry.insert(tk.INSERT, token)
        self.rename_entry.focus_set()

    # ------------------------------------------------------------------ data

    def _int(self, key, label):
        """Read a whole-number field, or raise ValueError with a fix-it message."""
        text = self.vars[key].get().strip() or "0"
        try:
            value = int(text)
        except ValueError:
            raise ValueError(f"'{label}' must be a whole number (you typed '{text}').")
        if value < 0:
            raise ValueError(f"'{label}' can't be negative.")
        return value

    def _rule_from_form(self) -> Rule:
        """A Rule built from the current form values (raises ValueError on bad numbers)."""
        v = self.vars
        return Rule(
            id=self.original.id,
            name=v['name'].get().strip(),
            enabled=v['enabled'].get(),
            source=paths.tokenize(v['source'].get().strip(), self.roots),
            include_subfolders=v['include_subfolders'].get(),
            keep_subfolders=v['keep_subfolders'].get() and v['include_subfolders'].get(),
            patterns=v['patterns'].get().strip() or "*",
            exclude=v['exclude'].get().strip(),
            min_size_kb=self._int('min_size_kb', "Ignore files smaller than"),
            min_age_minutes=self._int('min_age_minutes', "Wait until unchanged for"),
            action=v['action'].get(),
            destination=paths.tokenize(v['destination'].get().strip(), self.roots),
            rename=v['rename'].get().strip(),
            on_conflict=v['on_conflict'].get(),
            notes=v['notes'].get().strip(),
        )

    # ------------------------------------------------------------------ live check

    def _schedule_check(self, immediate=False):
        """Debounce: re-run the check once typing pauses."""
        if self._check_job:
            self.dialog.after_cancel(self._check_job)
        self._check_job = self.dialog.after(0 if immediate else CHECK_DELAY_MS, self._start_check)

    def _start_check(self):
        """Plan the rule on a worker thread (folder listings can be slow on cloud drives)."""
        self._check_job = None
        self._check_generation += 1
        generation = self._check_generation
        try:
            rule = self._rule_from_form()
        except ValueError as e:
            self._show_check(generation, str(e), [])
            return
        if not rule.source or not rule.destination:
            self._show_check(generation, "Pick a source and destination folder to see what would happen.", [])
            return
        self.check_label.config(text="Checking...")

        def work():
            try:
                plan = Engine(self.roots, ledger=self.ledger, check_sync_clients=False).plan(rule)
                rows = [(a.source, a.describe(), a.dest if a.kind in ('copy', 'move') else a.reason, a.kind)
                        for a in plan.actions]
                summary = plan.summary()
            except Exception as e:
                rows, summary = [], f"Couldn't check: {e}"
            try:
                self.dialog.after(0, lambda: self._show_check(generation, summary, rows))
            except Exception:
                pass  # dialog closed while checking

        threading.Thread(target=work, daemon=True).start()

    def _show_check(self, generation, summary, rows):
        """Display check results, unless a newer check has started since."""
        if generation != self._check_generation or not self.dialog.winfo_exists():
            return
        # Work first, then problems, then skips: the interesting rows on top.
        order = {'copy': 0, 'move': 0, 'error': 1, 'skip': 2}
        rows = sorted(rows, key=lambda r: order.get(r[3], 3))
        extra = f"   (showing {CHECK_EXAMPLES} of {len(rows)})" if len(rows) > CHECK_EXAMPLES else ""
        self.check_label.config(text=summary + extra)
        self.check_tree.delete(*self.check_tree.get_children())
        for source, what, to, _kind in rows[:CHECK_EXAMPLES]:
            shown_to = os.path.basename(to) if what.startswith(("Copy", "Move")) else to
            self.check_tree.insert('', 'end', values=(os.path.basename(source), what, shown_to))

    # ------------------------------------------------------------------ save

    def _save(self):
        """Validate, confirm anything risky, then close with the result."""
        try:
            rule = self._rule_from_form()
        except ValueError as e:
            messagebox.showwarning("Please fix this", str(e), parent=self.dialog)
            return
        problems = validate_rule(rule, self.roots)
        if problems:
            messagebox.showwarning("Please fix this", "\n\n".join(problems), parent=self.dialog)
            return
        if rule.action == 'move' and rule.patterns.strip() in ("*", "*.*"):
            if not messagebox.askyesno(
                    "Move everything?",
                    "This automation will MOVE every file in the source folder "
                    f"({'and its subfolders' if rule.include_subfolders else 'not subfolders'}).\n\n"
                    "Is that what you want?", parent=self.dialog):
                return
        self.result = rule
        self.dialog.destroy()

    def show(self):
        """Display modally and return the saved Rule or None."""
        center_on(self.dialog, self.parent)
        self.dialog.grab_set()
        self.dialog.wait_window()
        return self.result


class _Tooltip:
    """A small hover hint (used to explain each {token} button)."""

    def __init__(self, widget, text):
        """Attach to a widget."""
        self.widget, self.text, self.tip = widget, text, None
        widget.bind('<Enter>', self._show, add='+')
        widget.bind('<Leave>', self._hide, add='+')

    def _show(self, _event):
        """Show the hint just below the widget."""
        if self.tip:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.geometry(f"+{self.widget.winfo_rootx()}+{self.widget.winfo_rooty() + self.widget.winfo_height() + 2}")
        tk.Label(self.tip, text=self.text, bg=THEME['surface_hi'], fg=THEME['text'],
                 font=(get_ui_font_family(), 9), padx=6, pady=3).pack()

    def _hide(self, _event):
        """Remove the hint."""
        if self.tip:
            self.tip.destroy()
            self.tip = None
