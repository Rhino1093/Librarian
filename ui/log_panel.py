"""The Activity panel: live log lines, plus buttons for the log folder and diagnostics."""
import logging
import queue
import tkinter as tk
from tkinter import ttk

from ui.theme import THEME, FlatButton, check_options, get_ui_font_family


class _QueueHandler(logging.Handler):
    """Feeds log records into the panel's queue. Safe from any thread: it only
    queues, the main thread does the drawing (Tkinter isn't thread-safe)."""

    def __init__(self, sink: queue.Queue):
        """Remember where to put lines."""
        super().__init__()
        self.sink = sink

    def emit(self, record):
        """Format and queue one record; a broken line never breaks the caller."""
        try:
            self.sink.put_nowait((self.format(record), record.levelno))
        except Exception:
            pass


class LogPanel(tk.LabelFrame):
    """Shows everything the app logs, coloured by severity."""

    MAX_LINES = 3000          # Tk slows down well before a log file would
    DRAIN_BATCH = 200         # lines rendered per tick, so a burst can't freeze the UI
    DRAIN_INTERVAL_MS = 150

    def __init__(self, parent, controller):
        """Build the panel. controller provides open_logs_folder() and export_diagnostics()."""
        super().__init__(parent, text="Activity", font=(get_ui_font_family(), 12, 'bold'),
                         bg=THEME['bg'], fg=THEME['text_muted'], relief='flat', borderwidth=0)
        self.controller = controller
        self._queue = queue.Queue()

        controls = tk.Frame(self, bg=THEME['bg'])
        controls.pack(fill='x', padx=10, pady=(5, 0))

        self.detailed_var = tk.BooleanVar(value=False)
        tk.Checkbutton(controls, text="Show detail (every file, including unchanged)",
                       variable=self.detailed_var, command=self._apply_verbosity,
                       **{**check_options(), 'fg': THEME['text_muted'], 'font': (get_ui_font_family(), 9)}
                       ).pack(side='left')

        FlatButton(controls, text="Export Diagnostics...", command=controller.export_diagnostics,
                   tier='neutral', compact=True).pack(side='right')
        FlatButton(controls, text="Open Logs Folder", command=controller.open_logs_folder,
                   tier='neutral', compact=True).pack(side='right', padx=(0, 5))
        FlatButton(controls, text="Clear", command=self.clear,
                   tier='neutral', compact=True).pack(side='right', padx=(0, 5))

        # A plain Text + ttk scrollbar rather than ScrolledText: ScrolledText's
        # built-in scrollbar is a native Windows control that ignores colours,
        # so it stays bright white on the dark panel.
        box = tk.Frame(self, bg=THEME['bg'])
        box.pack(fill='both', expand=True, padx=10, pady=10)
        self.text = tk.Text(
            box, height=9, bg=THEME['surface'], fg=THEME['text'],
            insertbackground=THEME['text'], selectbackground=THEME['brand'],
            selectforeground=THEME['on_brand'], relief='flat', borderwidth=0,
            font=('Consolas', 9), wrap='none', padx=6, pady=4,
        )
        scroll = ttk.Scrollbar(box, orient='vertical', command=self.text.yview, style='Dark.Vertical.TScrollbar')
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.text.tag_config('ERROR', foreground=THEME['brand_text'])
        self.text.tag_config('WARNING', foreground=THEME['warning'])
        self.text.tag_config('DEBUG', foreground=THEME['text_muted'])

    def attach(self):
        """Start receiving everything logged through the root logger."""
        handler = _QueueHandler(self._queue)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)-7s %(message)s', datefmt='%H:%M:%S'))
        logging.getLogger().addHandler(handler)
        self.after(self.DRAIN_INTERVAL_MS, self._drain)

    def _drain(self):
        """Main thread: render queued lines, trim, scroll, reschedule. Never raises."""
        try:
            pending = []
            for _ in range(self.DRAIN_BATCH):
                try:
                    pending.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            if pending:
                for line, levelno in pending:
                    tag = logging.getLevelName(levelno) if levelno != logging.INFO else ''
                    self.text.insert(tk.END, line + '\n', tag)
                excess = int(self.text.index('end-1c').split('.')[0]) - 1 - self.MAX_LINES
                if excess > 0:
                    self.text.delete('1.0', f'{excess + 1}.0')
                self.text.see(tk.END)
        except Exception:
            pass
        finally:
            try:
                self.after(self.DRAIN_INTERVAL_MS, self._drain)
            except Exception:
                pass  # window is closing

    def _apply_verbosity(self):
        """DEBUG shows every file decision (unchanged, too small...); INFO only what matters.

        The level is set on the root logger, so the log file gets the extra
        detail too - which is the point when something's being diagnosed.
        """
        level = logging.DEBUG if self.detailed_var.get() else logging.INFO
        logging.getLogger().setLevel(level)
        logging.getLogger('app').info("Detail %s", "on" if level == logging.DEBUG else "off")

    def clear(self):
        """Empty the panel (the log file is untouched)."""
        self.text.delete('1.0', tk.END)
