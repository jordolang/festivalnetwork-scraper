"""Colours, fonts and ttk styling for the desktop app.

Everything visual lives here so the palette can be retuned in one place.
The app is dark by design — the same navy/violet/green scheme on
Windows, macOS and Linux — because a scraper's results table is read for
long stretches and a light theme in a dim room is punishing.

Only three ttk widgets survive into the app (Scrollbar, Combobox, Entry);
the rest are hand-drawn in :mod:`fnscraper.gui.widgets` because ttk's
native macOS theme silently ignores background colours, which would leave
half the window light grey on a Mac.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

# --- surfaces --------------------------------------------------------------
# A deep navy base with layered panels, tuned against the v3 dashboard
# design: the window is a night sky, panels are a shade lighter, and colour
# is reserved for things that mean something (scores, money, state).
BG = "#0a1226"            # main content background
BG_DEEP = "#070d1c"       # window chrome: header, nav rail, status bar
BG_SIDEBAR = "#0b1429"    # the filter panel's surface
BG_BAR = "#080f20"        # status bar
BG_PANEL = "#0d1731"      # raised panels (filters, table, detail)
BG_CARD = "#101b38"       # cards inside panels
BG_CARD_HI = "#14214a"    # a card being pointed at / highlighted
BG_HEADER = "#0f1b39"     # table header row
BG_ROW_ALT = "#0d1834"    # zebra striping
BG_ROW_HOVER = "#16234a"
BG_ROW_SELECTED = "#3a2a8f"
BG_INPUT = "#0c1530"
BG_BUTTON = "#121d3d"
BG_BUTTON_HOVER = "#1a2853"
BG_POPUP = "#111c3a"

# --- lines -----------------------------------------------------------------
BORDER = "#22305a"
BORDER_SOFT = "#18244a"
BORDER_FOCUS = "#3c4f86"

# --- text ------------------------------------------------------------------
FG = "#eef1fb"
FG_MUTED = "#a3aecb"
FG_DIM = "#66729a"
FG_HEADING = "#cdd5ee"

# --- accents ---------------------------------------------------------------
ACCENT = "#6a4cff"        # primary purple: active nav, checkboxes, tabs
ACCENT_2 = "#3b6df6"      # primary blue
ACCENT_TEXT = "#7fb2ff"   # links
GREEN = "#2fd67b"         # scores, profit
GREEN_DIM = "#23a862"
GREEN_BG = "#0b3324"
RED = "#ff5d6c"           # failures, losses
AMBER = "#f4bf3a"
PURPLE = "#a78bfa"
PINK = "#f062c8"
TEAL = "#20d3b0"
DISABLED = "#3f4a6b"

# Gradients, left to right.
GRAD_PRIMARY = ("#3d63f0", "#6a2be0")     # Search Festivals
GRAD_NAV = ("#5530e0", "#3a1fa4")         # active nav item, active tab
GRAD_SUCCESS = ("#1fa65a", "#0e7a3e")     # Start Scraping
GRAD_PURPLE = ("#7b4dff", "#5a32e6")      # Add to Pipeline
GRAD_BLUE = ("#1f6fe5", "#1149b5")        # Email Promoter
GRAD_DANGER = ("#d6344a", "#a3233a")      # Stop Scraping

# The six overview cards: (fill from, fill to, border, icon/accent).
STAT_STYLES = (
    ("#2b2180", "#141a44", "#6c5cf2", "#b9a8ff"),   # festivals - violet
    ("#0a4597", "#081a3c", "#2f7df6", "#58a6ff"),   # states - blue
    ("#04695d", "#061f22", "#17c79a", "#35e3b4"),   # cities - teal
    ("#5f511d", "#2a2416", "#e3b53b", "#ffd457"),   # booth fees - gold
    ("#0353a8", "#081f44", "#3aa2ff", "#5cc2ff"),   # revenue - sky
    ("#6b2169", "#2a1437", "#e052cf", "#ff7ae6"),   # attendance - magenta
)

# Event-type pills: border/text colour and a dark fill.
TYPE_STYLES = {
    "holiday": ("#b49cff", "#241a4f"),
    "crafts": ("#ff7aa8", "#3a1530"),
    "arts": ("#7fb2ff", "#15244d"),
    "food": ("#ffb057", "#3a2512"),
    "markets": ("#4fe3c1", "#0d3330"),
    "music": ("#f472b6", "#3a1533"),
    "fairs": ("#f4bf3a", "#352b10"),
    "festivals": ("#a78bfa", "#221a4a"),
    "default": ("#a3aecb", "#18234a"),
}

# Card accent colours, in the order the overview lays them out.
CARD_ACCENTS = tuple(style[3] for style in STAT_STYLES)

# Font stacks, best first.  Whichever is actually installed wins.
_UI_FAMILIES = (
    "Segoe UI Variable Text", "Segoe UI",          # Windows
    "SF Pro Text", ".AppleSystemUIFont", "Helvetica Neue",   # macOS
    "Inter", "Noto Sans", "DejaVu Sans", "Liberation Sans",  # Linux
)
_MONO_FAMILIES = (
    "Cascadia Mono", "Consolas", "SF Mono", "Menlo",
    "DejaVu Sans Mono", "Liberation Mono", "Courier New",
)

# Filled in by init(); the module-level names are what widgets reference.
UI = ("TkDefaultFont", 10)
UI_SMALL = ("TkDefaultFont", 9)
UI_TINY = ("TkDefaultFont", 8)
UI_BOLD = ("TkDefaultFont", 10, "bold")
UI_SMALL_BOLD = ("TkDefaultFont", 9, "bold")
UI_TINY_BOLD = ("TkDefaultFont", 8, "bold")
UI_TITLE = ("TkDefaultFont", 13, "bold")
UI_HUGE = ("TkDefaultFont", 20, "bold")
UI_BRAND = ("TkDefaultFont", 17, "bold")
UI_NAV = ("TkDefaultFont", 11)
UI_NAV_BOLD = ("TkDefaultFont", 11, "bold")
UI_HEAD = ("TkDefaultFont", 12, "bold")
UI_STAT = ("TkDefaultFont", 17, "bold")
UI_SCORE = ("TkDefaultFont", 19, "bold")
UI_BIG = ("TkDefaultFont", 15, "bold")
MONO = ("TkFixedFont", 9)


def _first_installed(root: tk.Misc, families: tuple[str, ...], fallback: str) -> str:
    available = {name.lower() for name in tkfont.families(root)}
    for family in families:
        if family.lower() in available:
            return family
    return fallback


def init(root: tk.Misc) -> None:
    """Resolve the font stacks and install the ttk styles.

    Call once, right after the root window exists — font enumeration needs
    a live interpreter.
    """
    global UI, UI_SMALL, UI_TINY, UI_BOLD, UI_SMALL_BOLD, UI_TINY_BOLD
    global UI_TITLE, UI_HUGE, UI_BIG, MONO
    global UI_BRAND, UI_NAV, UI_NAV_BOLD, UI_HEAD, UI_STAT, UI_SCORE

    ui = _first_installed(root, _UI_FAMILIES, "TkDefaultFont")
    mono = _first_installed(root, _MONO_FAMILIES, "TkFixedFont")
    # Windows and Linux measure UI text a point smaller than macOS does;
    # without the bump the Mac window looks like a scaled-up mockup.
    base = 12 if root.tk.call("tk", "windowingsystem") == "aqua" else 10

    UI = (ui, base)
    UI_SMALL = (ui, base - 1)
    UI_TINY = (ui, base - 2)
    UI_BOLD = (ui, base, "bold")
    UI_SMALL_BOLD = (ui, base - 1, "bold")
    UI_TINY_BOLD = (ui, base - 2, "bold")
    UI_TITLE = (ui, base + 3, "bold")
    UI_BIG = (ui, base + 5, "bold")
    UI_HUGE = (ui, base + 10, "bold")
    MONO = (mono, base - 1)
    UI_BRAND = (ui, base + 7, "bold")
    UI_NAV = (ui, base + 1)
    UI_NAV_BOLD = (ui, base + 1, "bold")
    UI_HEAD = (ui, base + 2, "bold")
    UI_STAT = (ui, base + 6, "bold")
    UI_SCORE = (ui, base + 9, "bold")

    # Tk's own defaults leak into menus, dialogs and the odd stray widget.
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name).configure(family=ui, size=base)
        except tk.TclError:      # pragma: no cover - font missing on this box
            pass

    _init_ttk(root)


def _init_ttk(root: tk.Misc) -> None:
    style = ttk.Style(root)
    # 'clam' is the only built-in theme that honours colour options on all
    # three platforms; the native themes draw from the OS and ignore us.
    if "clam" in style.theme_names():
        style.theme_use("clam")

    style.configure(
        "Dark.Vertical.TScrollbar",
        troughcolor=BG_PANEL, background="#26345f", bordercolor=BG_PANEL,
        arrowcolor=FG_DIM, darkcolor="#26345f", lightcolor="#26345f",
        gripcount=0, relief="flat", arrowsize=0, width=8,
    )
    style.map(
        "Dark.Vertical.TScrollbar",
        background=[("active", "#34457a"), ("pressed", "#41548f")],
    )
    style.configure(
        "Dark.Horizontal.TScrollbar",
        troughcolor=BG_PANEL, background="#26345f", bordercolor=BG_PANEL,
        arrowcolor=FG_DIM, darkcolor="#26345f", lightcolor="#26345f",
        gripcount=0, relief="flat", arrowsize=0, width=8,
    )
    style.map(
        "Dark.Horizontal.TScrollbar",
        background=[("active", "#34457a"), ("pressed", "#41548f")],
    )


def scrollbar(parent: tk.Misc, orient: str = "vertical", **kw) -> ttk.Scrollbar:
    """A thin dark scrollbar."""
    name = "Dark.Vertical.TScrollbar" if orient == "vertical" \
        else "Dark.Horizontal.TScrollbar"
    return ttk.Scrollbar(parent, orient=orient, style=name, **kw)
