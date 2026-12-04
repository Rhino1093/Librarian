"""Dark theme for the app: palette, fonts, buttons, entry fields, ttk styling.

Shared with the ACC Smartsheet Sync app (same palette, button tiers and ttk
styling) so Power Design's tools look like one family. Keep the two in step
when either changes.
"""
import os
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

from librarian.paths import resource_path

# ----------------------------------------------------------------------------
# Dark theme
# ----------------------------------------------------------------------------
#
# One palette, semantic names, used by every widget in the app. Names describe
# the ROLE, not the colour, so a future retheme means editing this dict rather
# than hunting for literal hex codes across two files - which is exactly the
# problem the old {'white': ..., 'slab': ...} palette caused, where 'white' was
# being used as a background name long after it stopped meaning white.
#
# 'bg' is the charcoal ground. Panels that sit on it (the projects table, the
# log, entry fields) are painted one step lighter instead: on a dark UI, a
# border is a much weaker separator than it is on white, so elevation has to be
# carried by the fill or every panel edge disappears.
#
# The brand red needs TWO tokens on a dark background, which is the one thing
# that can't be carried over unchanged from the light theme:
#
#   'brand'       #C8102E, unchanged. Only ever a FILL, with white on top
#                 (5.9:1 - comfortably readable).
#   'brand_text'  the same red lightened until it's legible AS TEXT. #C8102E
#                 on #121212 is only 3.18:1, which fails the 4.5:1 minimum for
#                 body text, so failed rows / red labels / error log lines use
#                 this instead.
#
#                 How light it has to be is set by the WORST background it
#                 lands on, not the darkest: on the #121212 ground a deeper red
#                 would do, but the same token also has to carry the
#                 destructive button's label on the #2A2A2E neutral fill, which
#                 is the binding constraint (4.72:1 there, 6.19:1 on the
#                 ground). Hue is held at ~353 deg against the brand's ~350, so
#                 it still reads as Power Design red rather than a generic
#                 alert colour.
THEME = {
    'bg': '#121212',            # window ground
    'surface': '#1C1C1E',       # raised panels: table, log, read-only fields
    'surface_alt': '#2A2A2E',   # neutral button fill, input fields, headings
    'surface_hi': '#35353A',    # hover
    'surface_press': '#404046',  # pressed
    'border': '#3A3A3F',

    'text': '#F2F2F7',          # primary label text        (16.7:1 on bg)
    'text_muted': '#9A9AA2',    # secondary / frame labels   (6.7:1 on bg)
    'text_faint': '#6A6A72',    # disabled

    'brand': '#C8102E',         # Power Design red - fills only
    'brand_hover': '#DE1233',   # lighter on hover; dark UIs brighten, not darken
    'brand_press': '#A80D26',
    'brand_text': '#FF5A6D',    # brand red made legible as text on every dark fill
    'brand_tint': '#3A1218',    # brand red at ~22% over the ground
    'brand_tint_hover': '#4A171F',
    'brand_tint_press': '#5A1C26',

    'white': '#FFFFFF',
    # Text that sits ON a brand-red fill (selected row, filled button).
    # Named separately from 'white' so a future retheme can move it
    # without hunting through every widget that happens to use white.
    'on_brand': '#FFFFFF',
    'warning': '#FFB020',
}

# Where the icon lives, relative to the project root. Committed as a .ico
# rather than a .png because one file then serves both jobs: Tk's iconbitmap()
# for the running window, and PyInstaller's --icon for the exe itself.
APP_ICON = os.path.join('assets', 'icon.ico')

# Any stable, unique string. Windows groups taskbar buttons by this ID and uses
# it to decide which icon the group shows.
APP_USER_MODEL_ID = 'PowerDesign.Librarian'


def set_taskbar_identity():
    """Tell Windows this process is its own app, not an instance of python.exe.

    Without this the taskbar button inherits the host executable's icon - so
    when running from source you get the Python logo in the taskbar no matter
    what iconbitmap() was set to, and the window and taskbar disagree. Has to
    run before the first window is created.

    Harmless if it fails: the only consequence is the old grouping behaviour.
    """
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def apply_app_icon(window):
    """Give a window the app icon, if one has been added to the project.

    Uses iconbitmap(default=...) rather than iconphoto(): 'default' makes every
    Toplevel created afterwards inherit it, so the dialogs are covered without
    each having to remember, and a .ico carries several sizes so Windows can
    pick the right one per context instead of scaling a single bitmap.

    A missing or unreadable icon is not an error - the app just keeps Tk's
    default feather, exactly as it did before an icon existed.
    """
    path = resource_path(APP_ICON)
    if not path:
        return False

    try:
        # Two calls, not one. 'default' is what every Toplevel created later
        # inherits, but it does not set the icon on THIS window, so the main
        # window would keep Tk's feather without the second call.
        window.iconbitmap(default=path)
        window.iconbitmap(path)
        return True
    except tk.TclError:
        return False


def apply_dark_titlebar(window):
    """Ask Windows to draw this window's title bar dark.

    Without this the app is a charcoal window wearing a bright white title bar,
    which looks broken rather than themed. Tk has no API for it, so this goes
    straight to the DWM.

    Attribute 20 is DWMWA_USE_IMMERSIVE_DARK_MODE on Windows 10 20H1 and later;
    19 is the same flag on the builds before it. Both are tried, and every
    failure is swallowed - a light title bar is a cosmetic disappointment, not
    a reason to stop the app from opening.
    """
    try:
        import ctypes

        window.update_idletasks()
        # winfo_id() is the Tk frame; the real top-level HWND is its parent.
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            return

        for attribute in (20, 19):
            value = ctypes.c_int(1)
            ok = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
            )
            if ok == 0:
                return
    except Exception:
        pass

def entry_options(readonly: bool = False) -> dict:
    """Dark styling for a tk.Entry, as keyword arguments.

    Two of these are load-bearing rather than decorative:

      insertbackground  the text caret. It defaults to black, which on a dark
                        field is invisible - the user sees a field they can
                        apparently type into with no cursor in it.
      highlightcolor    the focus ring. Flat fields with no ring give no
                        feedback at all about which one has keyboard focus.

    readonly=True also sets readonlybackground, which is a separate option from
    'background' - a readonly Entry ignores 'background' entirely and would sit
    there in default system white.
    """
    options = {
        'relief': 'flat',
        'borderwidth': 6,          # flat fields need interior padding to breathe
        'background': THEME['surface_alt'],
        'foreground': THEME['text'],
        'insertbackground': THEME['text'],
        'highlightthickness': 1,
        'highlightbackground': THEME['border'],
        'highlightcolor': THEME['brand'],
        'disabledbackground': THEME['surface'],
        'disabledforeground': THEME['text_faint'],
        'selectbackground': THEME['brand'],
        'selectforeground': THEME['on_brand'],
    }

    if readonly:
        options['readonlybackground'] = THEME['surface']

    return options

# ----------------------------------------------------------------------------
# Flat button styling
# ----------------------------------------------------------------------------
#
# Tkinter cannot draw a rounded corner, a shadow, or anything with opacity, so
# a faithful iOS button is off the table. What it can do is drop the native
# Windows bevel and lean on the cues that survive: a solid or tinted fill, a
# clear three-tier hierarchy, generous padding, and colour that responds to the
# pointer. That is what these tiers encode.
#
# The tiers exist because the app previously used four different colours as
# button fills with no consistent meaning - "Run All Projects" was painted in a
# darker red than "Run Selected Project", which implied it was the quieter of
# the two when it is in fact the one that touches every sheet.
#
#   filled       the one obvious action on the screen
#   tinted       secondary actions, same colour family, much quieter
#   neutral      ordinary actions with no particular weight
#   destructive  neutral shape, red label - iOS's convention for a removal
#                that shouldn't shout as loudly as the primary button
#
# Tint values are the brand red composited onto white at 10/16/24% so the three
# pointer states read as one family rather than three unrelated pinks.
BUTTON_TIERS = {
    'filled': {
        'bg': THEME['brand'], 'fg': THEME['white'],
        'hover': THEME['brand_hover'], 'pressed': THEME['brand_press'],
        'pressed_fg': THEME['white'],
        # A disabled fill has to stay clearly darker than the live one, since
        # on a dark ground "washed out towards white" would read as brighter,
        # i.e. more prominent, which is the opposite of disabled.
        'disabled_bg': '#5A2029', 'disabled_fg': '#9E7A80',
        'weight': 'bold',
    },
    'tinted': {
        'bg': THEME['brand_tint'], 'fg': THEME['brand_text'],
        'hover': THEME['brand_tint_hover'], 'pressed': THEME['brand_tint_press'],
        'pressed_fg': THEME['white'],
        'disabled_bg': '#241214', 'disabled_fg': '#7A4048',
        'weight': 'normal',
    },
    'neutral': {
        'bg': THEME['surface_alt'], 'fg': THEME['text'],
        'hover': THEME['surface_hi'], 'pressed': THEME['surface_press'],
        'pressed_fg': THEME['text'],
        'disabled_bg': '#1E1E22', 'disabled_fg': THEME['text_faint'],
        'weight': 'normal',
    },
    'destructive': {
        'bg': THEME['surface_alt'], 'fg': THEME['brand_text'],
        'hover': THEME['surface_hi'], 'pressed': THEME['surface_press'],
        'pressed_fg': THEME['white'],
        'disabled_bg': '#1E1E22', 'disabled_fg': '#7A4048',
        'weight': 'normal',
    },
}

# Resolved once, on first use, and cached - tkfont.families() needs a live Tk
# root, so this can't be decided at import time.
_BUTTON_FAMILY = None

def get_ui_font_family() -> str:
    """Best available UI font, preferring Windows' own over Arial.

    Segoe UI is what the rest of Windows 11 uses, so buttons drawn in it stop
    looking like they came from a different decade than the window around them.
    Arial is kept as the fallback because it's what the app used before and is
    present everywhere.
    """
    global _BUTTON_FAMILY
    if _BUTTON_FAMILY is None:
        try:
            available = set(tkfont.families())
        except tk.TclError:
            available = set()

        for candidate in ('Segoe UI Variable Text', 'Segoe UI', 'Arial'):
            if candidate in available:
                _BUTTON_FAMILY = candidate
                break
        else:
            _BUTTON_FAMILY = 'TkDefaultFont'

    return _BUTTON_FAMILY

class FlatButton(tk.Button):
    """A borderless button with a tier-based palette and pointer feedback.

    Every native decoration is switched off (relief flat, no border, no focus
    ring): a Windows bevel sitting around a flat fill reads as a rendering bug
    rather than a style, so it's all or nothing.

    State changes are intercepted in configure() rather than being handled by
    the caller, so RulesPanel.set_busy() gets the greyed-out fill for free
    by flipping 'state' alone - Tk's own 'disabled'
    state only dims the *text*, leaving a disabled button still painted in full
    brand red, which looks enabled.
    """

    def __init__(self, parent, tier='neutral', compact=False, **kwargs):
        self.palette = BUTTON_TIERS[tier]

        size = 9 if compact else 10
        kwargs.setdefault('font', (get_ui_font_family(), size, self.palette['weight']))
        kwargs.setdefault('padx', 12 if compact else 18)
        kwargs.setdefault('pady', 4 if compact else 7)
        kwargs.setdefault('cursor', 'hand2')

        super().__init__(
            parent,
            relief='flat',
            borderwidth=0,
            highlightthickness=0,
            # activebackground/foreground are what Tk paints while the mouse
            # button is held. They have to be set explicitly or Tk falls back
            # to the system grey and the button flashes on every click.
            activebackground=self.palette['pressed'],
            activeforeground=self.palette['pressed_fg'],
            disabledforeground=self.palette['disabled_fg'],
            **kwargs
        )

        self._apply_resting_colors()
        self.bind('<Enter>', self._on_enter)
        self.bind('<Leave>', self._on_leave)

    def _is_disabled(self) -> bool:
        # self['state'] can come back as a Tcl object rather than a str.
        return str(self['state']) == 'disabled'

    def _apply_resting_colors(self):
        """Paint the button for its current enabled/disabled state.

        Goes through tk.Button.configure rather than self.configure to avoid
        recursing back into the override below.
        """
        if self._is_disabled():
            bg, fg = self.palette['disabled_bg'], self.palette['disabled_fg']
        else:
            bg, fg = self.palette['bg'], self.palette['fg']

        tk.Button.configure(self, background=bg, foreground=fg)

    def _on_enter(self, _event):
        if not self._is_disabled():
            tk.Button.configure(self, background=self.palette['hover'])

    def _on_leave(self, _event):
        self._apply_resting_colors()

    def configure(self, cnf=None, **kw):
        """Repaint whenever the caller changes 'state'."""
        result = super().configure(cnf, **kw)

        changed_state = 'state' in kw or (isinstance(cnf, dict) and 'state' in cnf)
        if changed_state:
            self._apply_resting_colors()

        return result

    # tk.Button aliases config to configure at class level, so the alias has to
    # be re-pointed here or .config(state=...) would bypass the override.
    config = configure

def apply_ttk_theme():
    """Repaint the ttk widgets - table, scrollbars, progress bar - for dark mode.

    The theme_use('clam') call is not a stylistic preference, it is the
    whole reason this method exists. On Windows, ttk's default theme draws
    the Treeview through the operating system, and the OS ignores
    'background' and 'fieldbackground' outright - the table stays white no
    matter what is configured. clam draws every element itself in Tk, so it
    is the only built-in theme that will actually take a dark fill.

    Must run before any ttk widget is created, since theme_use() only
    affects widgets built after it.
    """
    style = ttk.Style()
    style.theme_use('clam')

    # --- automations table (and the preview table) ---
    style.configure(
        'Rules.Treeview',
        background=THEME['surface'],
        fieldbackground=THEME['surface'],   # the empty area below the rows
        foreground=THEME['text'],
        rowheight=24,
        font=(get_ui_font_family(), 10),
        borderwidth=1,
        relief='flat',
        # clam draws the table's outer frame from these three, NOT from
        # 'borderwidth'/'relief'. Left alone they stay at clam's pale
        # defaults and ring the table in near-white on a charcoal window.
        bordercolor=THEME['border'],
        lightcolor=THEME['border'],
        darkcolor=THEME['border']
    )
    style.configure(
        'Rules.Treeview.Heading',
        background=THEME['surface_alt'],
        foreground=THEME['text_muted'],
        font=(get_ui_font_family(), 9, 'bold'),
        relief='flat',
        borderwidth=0,
        padding=(6, 4)
    )
    style.map(
        'Rules.Treeview.Heading',
        background=[('active', THEME['surface_hi'])]
    )
    # Selection colour has to go through map(), not configure() - it is a
    # state-dependent option and configure() silently ignores it.
    style.map(
        'Rules.Treeview',
        background=[('selected', THEME['brand'])],
        foreground=[('selected', THEME['on_brand'])]
    )

    # --- scrollbars ---
    # clam's default scrollbar is a light grey slab that would glow on a
    # charcoal window, so every part of it is repainted, arrows included.
    for orient in ('Vertical', 'Horizontal'):
        style.configure(
            f'Dark.{orient}.TScrollbar',
            background=THEME['surface_alt'],
            troughcolor=THEME['bg'],
            bordercolor=THEME['bg'],
            arrowcolor=THEME['text_muted'],
            lightcolor=THEME['surface_alt'],
            darkcolor=THEME['surface_alt'],
            borderwidth=0
        )
        style.map(
            f'Dark.{orient}.TScrollbar',
            background=[('active', THEME['surface_hi'])],
            arrowcolor=[('active', THEME['text'])]
        )

    # --- progress bar ---
    style.configure(
        'Brand.Horizontal.TProgressbar',
        background=THEME['brand'],
        troughcolor=THEME['surface'],
        bordercolor=THEME['surface'],
        lightcolor=THEME['brand'],
        darkcolor=THEME['brand'],
        borderwidth=0,
        thickness=8
    )


# ----------------------------------------------------------------------------
# Small helpers used by every panel and dialog
# ----------------------------------------------------------------------------

def check_options() -> dict:
    """Dark styling for tk.Checkbutton / tk.Radiobutton, as keyword arguments.

    selectcolor is the box/circle fill. Left at its default it's white, which
    glows on the charcoal ground and makes the tick hard to see.
    """
    return {
        'bg': THEME['bg'], 'fg': THEME['text'],
        'activebackground': THEME['bg'], 'activeforeground': THEME['text'],
        'selectcolor': THEME['surface_alt'], 'highlightthickness': 0,
        'font': (get_ui_font_family(), 10), 'anchor': 'w',
    }


def make_label(parent, text='', muted=False, size=10, bold=False, bg=None, **kwargs) -> tk.Label:
    """A themed label in the app font."""
    return tk.Label(
        parent, text=text,
        font=(get_ui_font_family(), size, 'bold' if bold else 'normal'),
        bg=bg or THEME['bg'], fg=THEME['text_muted'] if muted else THEME['text'],
        **kwargs
    )


def make_section(parent, title: str) -> tk.LabelFrame:
    """A titled group box, flat, matching the main window's panels."""
    return tk.LabelFrame(
        parent, text=title, font=(get_ui_font_family(), 10, 'bold'),
        bg=THEME['bg'], fg=THEME['text_muted'], relief='flat', borderwidth=0,
        padx=6, pady=4,
    )


def make_dialog(parent, title: str) -> tk.Toplevel:
    """A modal dark dialog anchored to parent."""
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.configure(bg=THEME['bg'])
    dialog.transient(parent)
    apply_dark_titlebar(dialog)
    return dialog


def center_on(window, parent=None):
    """Centre a window over its parent (or the screen)."""
    window.update_idletasks()
    w, h = window.winfo_width(), window.winfo_height()
    if parent is not None and parent.winfo_ismapped():
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
    else:
        x = (window.winfo_screenwidth() - w) // 2
        y = (window.winfo_screenheight() - h) // 2
    window.geometry(f"+{max(0, x)}+{max(0, y)}")
