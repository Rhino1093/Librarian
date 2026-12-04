"""The Automations panel: the table, a details pane, and the buttons acting on them.

The panel only draws and forwards clicks. Everything that changes data or
starts work goes through the controller (ui/app.py), which keeps "what happens
when I click Run" in exactly one place.
"""
import tkinter as tk
from datetime import datetime, timedelta
from tkinter import ttk

from librarian import paths
from librarian.engine import format_size
from librarian.rules import ACTIONS, CONFLICT_POLICIES
from ui.theme import THEME, FlatButton, get_ui_font_family

STATUS_ICONS = {'ok': '✓', 'warning': '!', 'error': '✕', None: '–'}


def format_when(iso: str) -> str:
    """'Today 12:41', 'Yesterday 09:02' or 'Dec 1 12:30'."""
    if not iso:
        return "Never"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    today = datetime.now().date()
    if when.date() == today:
        return f"Today {when:%H:%M}"
    if when.date() == today - timedelta(days=1):
        return f"Yesterday {when:%H:%M}"
    return f"{when:%b} {when.day} {when:%H:%M}"


class RulesPanel(tk.LabelFrame):
    """Table of automations with run/manage buttons."""

    COLUMNS = (
        # id, heading, width, stretch, anchor
        ('status', '', 30, False, 'center'),
        ('name', 'Automation', 240, True, 'w'),
        ('action', 'Action', 70, False, 'w'),
        ('files', 'Files', 150, False, 'w'),
        ('last_run', 'Last Run', 120, False, 'w'),
        ('result', 'Result', 280, True, 'w'),
    )

    def __init__(self, parent, controller):
        """Build the panel; call show(rules, last_runs, roots) to fill it."""
        super().__init__(parent, text="Automations", font=(get_ui_font_family(), 12, 'bold'),
                         bg=THEME['bg'], fg=THEME['text_muted'], relief='flat', borderwidth=0)
        self.controller = controller
        self.rules = []
        self.last_runs = {}
        self.roots = {}
        self._build_table()
        self._build_details()
        self._build_buttons()
        self._build_menu()
        self._update_buttons()

    # ------------------------------------------------------------------ build

    def _build_table(self):
        """The automations table."""
        frame = tk.Frame(self, bg=THEME['bg'])
        frame.pack(fill='both', expand=True, padx=10, pady=(8, 6))
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in self.COLUMNS], show='headings',
                                 selectmode='extended', style='Rules.Treeview', height=8)
        for col, heading, width, stretch, anchor in self.COLUMNS:
            self.tree.heading(col, text=heading, anchor=anchor)
            self.tree.column(col, width=width, stretch=stretch, anchor=anchor, minwidth=30)
        scroll = ttk.Scrollbar(frame, orient='vertical', command=self.tree.yview, style='Dark.Vertical.TScrollbar')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')

        self.tree.tag_configure('disabled', foreground=THEME['text_faint'])
        self.tree.tag_configure('error', foreground=THEME['brand_text'])
        self.tree.tag_configure('warning', foreground=THEME['warning'])

        self.tree.bind('<<TreeviewSelect>>', lambda _e: (self._show_details(), self._update_buttons()))
        self.tree.bind('<Double-1>', lambda _e: self.controller.edit_selected())
        self.tree.bind('<Delete>', lambda _e: self.controller.remove_selected())
        self.tree.bind('<Button-3>', self._popup_menu)

    def _build_details(self):
        """Read-only text showing everything about the selected automation."""
        self.details = tk.Text(self, height=6, bg=THEME['surface'], fg=THEME['text'], relief='flat',
                               borderwidth=0, font=(get_ui_font_family(), 9), wrap='word',
                               padx=10, pady=6, highlightthickness=0, cursor='arrow')
        self.details.pack(fill='x', padx=10, pady=(0, 8))
        self.details.tag_config('label', foreground=THEME['text_muted'])
        self.details.tag_config('error', foreground=THEME['brand_text'])
        self.details.config(state='disabled')

    def _build_buttons(self):
        """Run row (one filled button) and manage row (compact)."""
        run_row = tk.Frame(self, bg=THEME['bg'])
        run_row.pack(fill='x', padx=10, pady=(0, 5))
        self.run_btn = FlatButton(run_row, text="Run Selected", tier='filled', command=self.controller.run_selected)
        self.run_btn.pack(side='left', padx=(0, 8))
        self.run_all_btn = FlatButton(run_row, text="Run All Enabled", tier='tinted', command=self.controller.run_all)
        self.run_all_btn.pack(side='left', padx=(0, 8))
        self.preview_btn = FlatButton(run_row, text="Preview...", tier='tinted', command=self.controller.preview_selected)
        self.preview_btn.pack(side='left', padx=(0, 8))
        self.stop_btn = FlatButton(run_row, text="Stop", tier='destructive', command=self.controller.stop,
                                   state='disabled')
        self.stop_btn.pack(side='right')

        manage = tk.Frame(self, bg=THEME['bg'])
        manage.pack(fill='x', padx=10, pady=(0, 10))
        self.add_btn = FlatButton(manage, text="Add Automation", tier='neutral', compact=True,
                                  command=self.controller.add_rule)
        self.edit_btn = FlatButton(manage, text="Edit", tier='neutral', compact=True,
                                   command=self.controller.edit_selected)
        self.dup_btn = FlatButton(manage, text="Duplicate", tier='neutral', compact=True,
                                  command=self.controller.duplicate_selected)
        self.toggle_btn = FlatButton(manage, text="Enable / Disable", tier='neutral', compact=True,
                                     command=self.controller.toggle_selected)
        self.remove_btn = FlatButton(manage, text="Remove", tier='destructive', compact=True,
                                     command=self.controller.remove_selected)
        for btn in (self.add_btn, self.edit_btn, self.dup_btn, self.toggle_btn, self.remove_btn):
            btn.pack(side='left', padx=(0, 6))
        self.export_btn = FlatButton(manage, text="Export...", tier='neutral', compact=True,
                                     command=self.controller.export_rules)
        self.export_btn.pack(side='right')
        self.import_btn = FlatButton(manage, text="Import...", tier='neutral', compact=True,
                                     command=self.controller.import_rules)
        self.import_btn.pack(side='right', padx=(0, 6))

    def _build_menu(self):
        """Right-click menu mirroring the buttons."""
        self.menu = tk.Menu(self, tearoff=0, bg=THEME['surface_alt'], fg=THEME['text'],
                            activebackground=THEME['brand'], activeforeground=THEME['on_brand'])
        for label, command in (("Run", self.controller.run_selected),
                               ("Preview...", self.controller.preview_selected),
                               (None, None),
                               ("Edit...", self.controller.edit_selected),
                               ("Duplicate", self.controller.duplicate_selected),
                               ("Enable / Disable", self.controller.toggle_selected),
                               ("Open source folder", lambda: self.controller.open_folder('source')),
                               ("Open destination folder", lambda: self.controller.open_folder('destination')),
                               ("Forget what's been copied...", self.controller.reset_history_selected),
                               (None, None),
                               ("Remove...", self.controller.remove_selected)):
            if label is None:
                self.menu.add_separator()
            else:
                self.menu.add_command(label=label, command=command)

    def _popup_menu(self, event):
        """Select the row under the cursor, then show the menu."""
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------------ data

    def show(self, rules, last_runs, roots):
        """Fill the table, keeping the selection where possible."""
        selected = set(self.tree.selection())
        self.rules, self.last_runs, self.roots = rules, last_runs, roots
        self.tree.delete(*self.tree.get_children())
        for rule in rules:
            run = last_runs.get(rule.id)
            status = run['status'] if run else None
            tag = 'disabled' if not rule.enabled else (status if status in ('error', 'warning') else '')
            self.tree.insert('', 'end', iid=rule.id, tags=(tag,), values=(
                '○' if not rule.enabled else STATUS_ICONS.get(status, '–'),
                rule.name + ('' if rule.enabled else '   (disabled)'),
                ACTIONS[rule.action],
                '; '.join(rule.pattern_list()),
                format_when(run['finished_at']) if run else 'Never',
                run['message'] if run else '',
            ))
        keep = [iid for iid in selected if self.tree.exists(iid)]
        if keep:
            self.tree.selection_set(keep)
        elif rules:
            self.tree.selection_set(rules[0].id)
        self._show_details()
        self._update_buttons()

    def selected_rules(self):
        """Selected rules, in table order."""
        chosen = set(self.tree.selection())
        return [r for r in self.rules if r.id in chosen]

    def _show_details(self):
        """Describe the first selected rule in plain language."""
        text = self.details
        text.config(state='normal')
        text.delete('1.0', tk.END)
        rules = self.selected_rules()
        if not self.rules:
            text.insert(tk.END, "No automations yet. Click 'Add Automation' to create your first one - "
                                "pick a source folder, which files, and where they should go.")
        elif not rules:
            text.insert(tk.END, "Select an automation to see its details.")
        else:
            rule = rules[0]

            def line(label, value, tag=None):
                text.insert(tk.END, f"{label:<11}", 'label')
                text.insert(tk.END, value + "\n", tag)

            def shown(stored):
                try:
                    return paths.expand(stored, self.roots)
                except paths.PathTokenError as e:
                    return f"{stored}   ⚠ {e}"

            sub = "  (and subfolders" + (", keeping them" if rule.keep_subfolders else "") + ")" \
                if rule.include_subfolders else ""
            line("From", shown(rule.source) + sub)
            files = '; '.join(rule.pattern_list())
            if rule.exclude_list():
                files += f"   except {'; '.join(rule.exclude_list())}"
            files += f"   (over {rule.min_size_kb} KB, unchanged for {rule.min_age_minutes} min)"
            line("Files", files)
            line(ACTIONS[rule.action] + " to", shown(rule.destination))
            line("Name", f"{rule.rename}" if rule.rename else "Keep the original name")
            line("If exists", CONFLICT_POLICIES[rule.on_conflict])
            run = self.last_runs.get(rule.id)
            if run:
                moved = f", {format_size(run['bytes'])}" if run['bytes'] else ""
                line("Last run", f"{format_when(run['finished_at'])} ({run['trigger']}{moved}) - {run['message']}",
                     'error' if run['status'] == 'error' else None)
            if rule.notes:
                line("Notes", rule.notes)
        text.config(state='disabled')

    def set_busy(self, busy):
        """Disable everything that could start or change work while a run is going."""
        self._busy = busy
        self._update_buttons()

    def _update_buttons(self):
        """Enable buttons that make sense for the current selection and state."""
        busy = getattr(self, '_busy', False)
        has_sel = bool(self.tree.selection())
        single = len(self.tree.selection()) == 1

        def state(cond):
            return 'normal' if cond else 'disabled'

        self.run_btn.config(state=state(has_sel and not busy))
        self.run_all_btn.config(state=state(bool(self.rules) and not busy))
        self.preview_btn.config(state=state(bool(self.rules) and not busy))
        self.stop_btn.config(state=state(busy))
        self.add_btn.config(state=state(not busy))
        self.import_btn.config(state=state(not busy))
        self.edit_btn.config(state=state(single and not busy))
        self.dup_btn.config(state=state(single and not busy))
        self.toggle_btn.config(state=state(has_sel and not busy))
        self.remove_btn.config(state=state(has_sel and not busy))
        self.export_btn.config(state=state(bool(self.rules)))
