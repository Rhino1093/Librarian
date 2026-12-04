"""Preview: exactly what a run would do, file by file, without doing any of it."""
import os
import threading
import tkinter as tk
from tkinter import ttk

from librarian.engine import Engine, format_size
from ui.theme import (THEME, FlatButton, center_on, check_options, make_dialog, make_label)


class PreviewDialog:
    """Plans the given rules on a worker thread and lists every decision.

    'Run these now' hands the same rules to the controller's normal run, so the
    preview never becomes a second, subtly different way of running.
    """

    def __init__(self, parent, controller, rules, roots, ledger):
        """Open the dialog and start planning."""
        self.parent, self.controller, self.rules = parent, controller, rules
        self.roots, self.ledger = roots, ledger
        self.plans = []

        names = rules[0].name if len(rules) == 1 else f"{len(rules)} automations"
        self.dialog = make_dialog(parent, f"Preview - {names}")
        self.dialog.geometry("1000x560")
        self.dialog.minsize(700, 360)

        top = tk.Frame(self.dialog, bg=THEME['bg'])
        top.pack(fill='x', padx=16, pady=(14, 6))
        self.summary = make_label(top, "Looking at the folders...", justify='left', anchor='w', wraplength=760)
        self.summary.pack(side='left', fill='x', expand=True)
        self.show_all = tk.BooleanVar(value=False)
        tk.Checkbutton(top, text="Show unchanged / ignored files", variable=self.show_all,
                       command=self._fill, **check_options()).pack(side='right')

        frame = tk.Frame(self.dialog, bg=THEME['bg'])
        frame.pack(fill='both', expand=True, padx=16)
        cols = (('rule', 'Automation', 160), ('file', 'File', 260), ('what', 'Will', 110),
                ('size', 'Size', 70), ('detail', 'New name / reason', 380))
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show='headings', style='Rules.Treeview')
        for key, text, width in cols:
            self.tree.heading(key, text=text, anchor='w')
            self.tree.column(key, width=width, anchor='w', stretch=key in ('file', 'detail'))
        scroll = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview, style='Dark.Vertical.TScrollbar')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.tree.tag_configure('error', foreground=THEME['brand_text'])
        self.tree.tag_configure('skip', foreground=THEME['text_muted'])

        buttons = tk.Frame(self.dialog, bg=THEME['bg'])
        buttons.pack(fill='x', padx=16, pady=12)
        FlatButton(buttons, text="Close", command=self.dialog.destroy, tier='neutral').pack(side='right')
        self.run_btn = FlatButton(buttons, text="Run These Now", command=self._run, tier='filled', state='disabled')
        self.run_btn.pack(side='right', padx=(0, 8))
        make_label(buttons, "Nothing has been changed - this is only a preview.", muted=True, size=9).pack(side='left')

        threading.Thread(target=self._plan, daemon=True).start()
        center_on(self.dialog, parent)
        self.dialog.grab_set()

    def _plan(self):
        """Worker thread: plan every rule."""
        try:
            plans = Engine(self.roots, ledger=self.ledger).preview(self.rules)
            error = None
        except Exception as e:
            plans, error = [], f"Preview failed: {e}"
        try:
            self.dialog.after(0, lambda: self._done(plans, error))
        except Exception:
            pass  # closed already

    def _done(self, plans, error):
        """Main thread: show results."""
        if not self.dialog.winfo_exists():
            return
        self.plans = plans
        if error:
            self.summary.config(text=error, fg=THEME['brand_text'])
            return
        work = sum(p.count('copy') + p.count('move') for p in plans)
        problems = sum(1 for p in plans if p.error) + sum(p.count('error') for p in plans)
        size = sum(a.size for p in plans for a in p.actions if a.kind in ('copy', 'move') and not a.finish_move)
        text = f"{work} file(s) would be copied or moved ({format_size(size)})."
        if problems:
            text += f"   {problems} problem(s) - see the red rows."
        self.summary.config(text=text)
        self.run_btn.config(state='normal' if work else 'disabled')
        self._fill()

    def _fill(self):
        """(Re)populate the table, hiding routine skips unless asked."""
        self.tree.delete(*self.tree.get_children())
        for plan in self.plans:
            if plan.error:
                self.tree.insert('', 'end', values=(plan.rule.name, '', 'Problem', '', plan.error), tags=('error',))
                continue
            shown = 0
            for a in plan.actions:
                if a.kind == 'skip' and a.routine and not self.show_all.get():
                    continue
                shown += 1
                # The new name is what people check; the folder is the same for
                # every row of a rule and is shown in the main window anyway.
                detail = os.path.basename(a.dest) if a.kind in ('copy', 'move') else a.reason
                if a.kind in ('copy', 'move') and a.reason:
                    detail += f"   ({a.reason})"
                self.tree.insert('', 'end', tags=(a.kind,), values=(
                    plan.rule.name, os.path.basename(a.source), a.describe(), format_size(a.size), detail))
            if not shown:
                self.tree.insert('', 'end', tags=('skip',),
                                 values=(plan.rule.name, '', 'Nothing', '', plan.summary()))

    def _run(self):
        """Close and run the same rules for real."""
        self.dialog.destroy()
        self.controller.run_rules(self.rules)
