"""The FestivalNet Scraper Pro window.

Layout, left to right under a header bar: a navigation rail with the quick
actions, the search-filter panel, and the results area — tabs, headline
cards, the results table and the selected show's detail card.  A status
bar runs along the bottom.

Two rules keep it responsive:

* nothing on the Tk thread waits on the disk or the network — results are
  read on a worker thread and the crawl runs in its own process;
* nothing is drawn that is not on screen — hidden tabs are redrawn when
  opened, the tables draw only their visible rows, and typing waits for a
  pause before re-filtering.
"""

from __future__ import annotations

import calendar
import json
import queue
import re
import threading
import tkinter as tk
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from typing import Any
from urllib.parse import quote

from .. import __version__, categories, config
from ..models import ScoredEvent
from ..scoring import score_event
from . import icons, paths, places, scrape, theme as t, viewmodel as vm
from . import workspace as wsmod
from .boards import PipelinePanel
from .controls import (Button, ChipBox, Dropdown, Field, IconButton,
                       PasswordField,
                       MultiSelect, NavRail, NumberField, Panel, Popup,
                       RangeSlider, Segmented, StatCard, TabStrip, Toggle,
                       text_width)
from .detail import DetailPane
from .grid import DataGrid
from .panels import CalendarPanel, ChartsPanel, ExportPanel, MapPanel, open_folder
from .widgets import Deck, ScrollFrame, Tooltip

APP_TITLE = "FestivalNet Scraper Pro"
RESULT_TABS = (
    ("overview", "Overview", "home"),
    ("table", "Table", "table"),
    ("map", "Map", "map"),
    ("calendar", "Calendar", "calendar"),
    ("charts", "Charts", "chart"),
    ("pipeline", "Pipeline", "pipeline"),
    ("export", "Export", "download"),
)
NAV_ITEMS = (
    ("dashboard", "Dashboard", "home"),
    ("search", "Search & Scrape", "search"),
    ("results", "Results", "table"),
    ("calendar", "Calendar", "calendar"),
    ("map", "Map View", "map"),
    ("charts", "Charts & Analytics", "chart"),
    ("outreach", "Outreach", "mail"),
    ("saved", "Saved Lists", "star"),
    ("pipeline", "Business Pipeline", "pipeline"),
    ("reports", "Reports", "reports"),
    ("settings", "Settings", "gear"),
)
# Which nav item lights up for each tab, and which tab each item opens.
NAV_FOR_TAB = {"overview": "dashboard", "table": "results", "map": "map",
               "calendar": "calendar", "charts": "charts",
               "pipeline": "pipeline", "export": "reports"}
TAB_FOR_NAV = {"dashboard": "overview", "results": "table", "calendar": "calendar",
               "map": "map", "charts": "charts", "pipeline": "pipeline",
               "outreach": "pipeline", "reports": "export", "saved": "overview"}

NAV_WIDTH = 216
# Below this window width the filter panel folds away (the funnel and
# sidebar buttons bring it back).
NARROW_WINDOW = 1500
FILTER_WIDTH = 292
DETAIL_HEIGHT = 318
DATE_FORMAT = "%b %d, %Y"
# Typing waits this long for the next key before re-filtering, so a word
# costs one refresh rather than one per letter.
TYPING_DEBOUNCE_MS = 180
# How often the window checks on a scrape or a file load, and how often
# it looks when neither is happening.
PUMP_BUSY_MS = 150
PUMP_IDLE_MS = 600
# Auto-scrape looks this often, and re-crawls when the last run is older.
AUTO_CHECK_MS = 30 * 60 * 1000
AUTO_SCRAPE_AGE = timedelta(hours=24)
# Result views that are redrawn only while their tab is showing.
LAZY_VIEWS = ("overview", "table", "map", "calendar", "charts", "pipeline")
ATTENDANCE_RANGE = (1_000, 1_000_000)
RADIUS_HOURS = (2, 4, 6, 8, 10, 12, 15, 20, 24)

# Quick searches for the Preset menu: (label, settings applied).
PRESETS = (
    ("Next 30 days", {"date_to": 30}),
    ("Next 3 months", {"date_to": 91}),
    ("Holiday markets", {"types": ["holiday"]}),
    ("Craft & art shows", {"types": ["crafts", "arts"]}),
    ("Food festivals", {"types": ["food"]}),
    ("Big crowds (50k+)", {"min_attendance": "50,000"}),
    ("Close to home (4 h)", {"radius": "4"}),
)


def _radius_label(hours: int) -> str:
    miles = hours * config.AVG_MPH / config.ROAD_CIRCUITY
    return f"{hours} Hours (~{round(miles, -1):,.0f} mi)"


class RankDropdown(Dropdown):
    """The Sorted By menu.  Answers to the old ranking radio group's API."""

    def select(self, key: str, notify: bool = True):
        self.set(key, notify=notify)


class TypePicker(MultiSelect):
    """Event types, several at once.  ``set``/``get`` keep the old
    single-choice Select's API, which settings files and tests use."""

    def get(self) -> str:
        keys = self.ordered()
        return keys[0] if len(keys) == 1 else vm.ALL_TYPES

    def set(self, key: str, notify: bool = False):
        self.set_selected([] if key in ("", vm.ALL_TYPES) else [key], notify)


class ColumnsMenu:
    """Which table columns show, edited from a checklist popup."""

    def __init__(self, selected, on_change):
        self.selected = list(selected)
        self.on_change = on_change

    def ordered(self) -> list[str]:
        return [c.key for c in vm.COLUMNS if c.key in self.selected]

    def open(self, widget: tk.Misc):
        popup = Popup(widget, 230, max_height=420)

        def build():
            popup.clear()
            popup.heading("Columns")
            for column in vm.COLUMNS:
                popup.add(vm.column_title(column.key),
                          lambda k=column.key: toggle(k),
                          checked=column.key in self.selected, keep_open=True)
            popup.separator()
            popup.add("Reset to default", reset, icon="refresh", keep_open=True)

        def toggle(key):
            if key in self.selected:
                if len(self.selected) > 1:
                    self.selected.remove(key)
            else:
                self.selected.append(key)
            self.on_change(self.ordered())
            build()
            popup.refit()

        def reset():
            self.selected = list(vm.DEFAULT_COLUMNS)
            self.on_change(self.ordered())
            build()
            popup.refit()

        build()
        popup.show(widget, align="right")


class ScraperWindow(tk.Tk):
    def __init__(self, *, sample: bool = False, results_file: Path | None = None):
        super().__init__()
        self.title(f"{APP_TITLE} v{__version__}")
        width = min(1672, max(1240, self.winfo_screenwidth() - 40))
        height = min(941, max(760, self.winfo_screenheight() - 90))
        self.geometry(f"{width}x{height}")
        self.minsize(1240, 760)
        self.configure(bg=t.BG_DEEP)
        t.init(self)
        self._set_window_icon()

        self.all_rows: list[vm.Row] = []
        self.rows: list[vm.Row] = []
        self.sort_order = vm.DEFAULT_SORT
        self.column_sort: tuple[str, bool] | None = None
        self.search_text = ""
        self.sample_data = False
        self.only_saved = False
        self.results_path: Path | None = None
        self.last_progress = scrape.Progress()
        self.controller = scrape.ScrapeController(self._on_scrape_event)
        self.workspace = wsmod.load()
        # Saved results are read off the Tk thread: the file can sit in an
        # iCloud-synced Documents folder, where a read blocks until macOS
        # downloads it, and the window has to stay alive meanwhile.
        self._loads: queue.Queue = queue.Queue()
        self._load_token = 0
        self._loads_in_flight = 0
        self._refresh_job: str | None = None
        self._pump_job: str | None = None
        self._auto_job: str | None = None
        self._stale: set[str] = set(LAZY_VIEWS)
        self._center_cache: dict[str, tuple[float, float] | None] = {}
        self._filters_open = True

        self.output_dir = paths.default_output_dir()
        self.cache_root = paths.cache_dir()

        self._build_menu()
        self._build_header()
        self._build_status_bar()
        body = tk.Frame(self, bg=t.BG_DEEP)
        body.pack(fill="both", expand=True)
        self._build_nav(body)
        self._build_filters(body)
        self._build_content(body)

        self._filters_auto_hidden = False
        self.bind("<Configure>", self._on_window_resize, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _e: self._stop_scrape())
        self.bind("<Control-r>", lambda _e: self._start_scrape())
        self.bind("<Control-e>", lambda _e: self._export_all())
        self.bind("<Control-f>", lambda _e: self.search.entry.focus_set())

        self._restore_settings()
        self._update_workspace_views()
        self._pump_job = self.after(120, self._pump)
        self._auto_job = self.after(AUTO_CHECK_MS, self._auto_scrape_check)
        if results_file is not None:
            self.load_results_in_background(results_file)
        elif sample:
            self.load_sample()
        else:
            self._autoload_last_results()

    # ------------------------------------------------------------------
    # chrome
    # ------------------------------------------------------------------
    def _set_window_icon(self):
        icon = paths.resource_dir() / "assets" / "icons" / "festivalnet-256.png"
        if icon.is_file():
            try:
                self._icon_image = tk.PhotoImage(file=str(icon))
                self.iconphoto(True, self._icon_image)
            except tk.TclError:               # pragma: no cover - Tk build
                pass

    MENU_COLORS = dict(
        bg=t.BG_BAR, fg=t.FG, activebackground=t.ACCENT,
        activeforeground="#ffffff", relief="flat", borderwidth=0,
    )

    def _build_menu(self):
        menubar = tk.Menu(self, **self.MENU_COLORS)
        file_menu = tk.Menu(menubar, tearoff=0, **self.MENU_COLORS)
        file_menu.add_command(label="Open results…", command=self._open_results)
        file_menu.add_command(label="Save results as…", command=self._save_results_as)
        file_menu.add_separator()
        file_menu.add_command(label="Export all…", command=self._export_all)
        file_menu.add_command(label="Open data folder",
                              command=lambda: open_folder(self.output_dir))
        file_menu.add_separator()
        file_menu.add_command(label="Quit", command=self._on_close)
        menubar.add_cascade(label="File", menu=file_menu)

        run_menu = tk.Menu(menubar, tearoff=0, **self.MENU_COLORS)
        run_menu.add_command(label="Start scraping", command=self._start_scrape)
        run_menu.add_command(label="Stop", command=self._stop_scrape)
        run_menu.add_command(label="Resume last run", command=self._resume_last_run)
        run_menu.add_separator()
        run_menu.add_command(label="Load sample data", command=self.load_sample)
        run_menu.add_command(label="Clear results", command=self.clear_results)
        menubar.add_cascade(label="Scrape", menu=run_menu)

        help_menu = tk.Menu(menubar, tearoff=0, **self.MENU_COLORS)
        help_menu.add_command(label="About", command=self._about)
        help_menu.add_command(label="Project page", command=self._project_page)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.configure(menu=menubar)

    def _build_header(self):
        bar = tk.Frame(self, bg=t.BG_DEEP, height=64)
        bar.pack(fill="x")
        bar.pack_propagate(False)

        brand = tk.Canvas(bar, width=NAV_WIDTH - 6, height=64, bg=t.BG_DEEP,
                          highlightthickness=0, bd=0)
        brand.pack(side="left")
        icons.draw(brand, "mark", 16, 13, 40, "#4f8dff", 2.2)
        brand.create_text(66, 22, text="FestivalNet", anchor="w", fill="#ffffff",
                          font=t.UI_BRAND)
        brand.create_text(66, 43, text="Scraper", anchor="w", fill="#ffffff",
                          font=t.UI_BRAND)
        pro_x = 66 + text_width(t.UI_BRAND, "Scraper ")
        brand.create_text(pro_x, 43, text="Pro", anchor="w", fill="#4f8dff",
                          font=t.UI_BRAND)
        tk.Frame(bar, bg=t.BORDER_SOFT, width=1).pack(side="left", fill="y",
                                                    pady=14, padx=(8, 22))
        links = tk.Frame(bar, bg=t.BG_DEEP)
        links.pack(side="left")
        for index, (text, nav) in enumerate((
                ("Event Discovery", "dashboard"), ("Analysis", "charts"),
                ("Outreach", "outreach"), ("Pipeline", "pipeline"))):
            if index:
                tk.Label(links, text="•", bg=t.BG_DEEP, fg=t.FG_DIM,
                         font=t.UI_SMALL).pack(side="left", padx=7)
            link = tk.Label(links, text=text, bg=t.BG_DEEP, fg=t.FG_HEADING,
                            font=t.UI_NAV, cursor="hand2")
            link.pack(side="left")
            link.bind("<Button-1>", lambda _e, k=nav: self._on_nav(k))
            link.bind("<Enter>", lambda _e, w=link: w.configure(fg="#ffffff"))
            link.bind("<Leave>", lambda _e, w=link: w.configure(fg=t.FG_HEADING))

        right = tk.Frame(bar, bg=t.BG_DEEP)
        right.pack(side="right", padx=(0, 14))
        self.sidebar_button = IconButton(right, "sidebar", self._toggle_filters,
                                         size=36, kind="flat")
        self.sidebar_button.pack(side="right", padx=(6, 0))
        Tooltip(self.sidebar_button, "Show or hide the search filters")
        self.help_button = IconButton(right, "help", self._help_menu, size=36,
                                      kind="ghost-dark")
        self.help_button.pack(side="right", padx=(8, 0))
        self.gear_button = IconButton(right, "gear", self._settings_menu,
                                      size=36, kind="ghost-dark")
        self.gear_button.pack(side="right", padx=(8, 0))
        self.bell_button = Button(right, "", self._notifications_menu,
                                  icon="bell", kind="ghost-dark", height=36,
                                  padx=10, icon_size=17)
        self.bell_button.pack(side="right", padx=(8, 0))
        Tooltip(self.bell_button, "Deadlines and shows coming up")
        self.saved_scrapes_button = Button(
            right, "Saved Scrapes", self._saved_scrapes_menu, icon="layers",
            kind="ghost-dark", height=36, trailing="chevron-down",
            font_spec=t.UI_SMALL)
        self.saved_scrapes_button.pack(side="right", padx=(10, 0))
        self.ready_pill = Button(right, "Ready", None, icon="check",
                                 kind="green-outline", height=36, padx=18,
                                 font_spec=t.UI_BOLD)
        self.ready_pill.pack(side="right")

    def _set_pill(self, text: str, kind: str = "green-outline",
                  icon: str = "check"):
        self.ready_pill.configure_text(text, icon=icon, kind=kind)

    # ------------------------------------------------------------------
    # navigation rail
    # ------------------------------------------------------------------
    def _build_nav(self, parent: tk.Misc):
        rail = tk.Frame(parent, bg=t.BG_DEEP, width=NAV_WIDTH)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)
        self.nav = NavRail(rail, NAV_ITEMS, self._on_nav, bg=t.BG_DEEP)
        self.nav.pack(fill="x", pady=(6, 0))

        quick = Panel(rail, fill=t.BG_PANEL, border=t.BORDER, radius=12,
                      pad=12, height=266, bg=t.BG_DEEP)
        rail.bind("<Configure>", lambda e: self._fit_nav(e.height))
        quick.pack(side="bottom", fill="x", padx=10, pady=(0, 12))
        body = quick.body
        tk.Label(body, text="Quick Actions", bg=t.BG_PANEL, fg=t.FG,
                 font=t.UI_HEAD, anchor="w").pack(fill="x", pady=(0, 10))
        self.run_slot = tk.Frame(body, bg=t.BG_PANEL, height=40)
        self.run_slot.pack(fill="x")
        self.run_slot.pack_propagate(False)
        self.start_button = Button(self.run_slot, "Start Scraping",
                                   self._start_scrape, icon="play",
                                   kind="success", height=40, anchor="w",
                                   font_spec=t.UI_BOLD)
        self.start_button.pack(fill="both", expand=True)
        self.stop_button = Button(self.run_slot, "Stop Scraping",
                                  self._stop_scrape, icon="stop", kind="danger",
                                  height=40, anchor="w", font_spec=t.UI_BOLD)
        self.stop_button.set_enabled(False)
        for text, icon, command in (
                ("Resume Last Run", "refresh", self._resume_last_run),
                ("Export Data", "download", self._export_all),
                ("Open Folder", "folder", lambda: open_folder(self.output_dir))):
            button = Button(body, text, command, icon=icon, kind="ghost-dark",
                            height=38, anchor="w", font_spec=t.UI)
            button.pack(fill="x", pady=(9, 0))
            if text == "Resume Last Run":
                self.resume_button = button
            elif text == "Export Data":
                self.export_button = button
            else:
                self.open_folder_button = button

    def _fit_nav(self, height: int):
        """Tighten the nav rows on a short window so Quick Actions fits."""
        room = height - 266 - 30
        row = max(30, min(39, room // len(NAV_ITEMS)))
        if row != self.nav.ROW:
            self.nav.ROW = row
            self.nav.configure(height=row * len(NAV_ITEMS) + 8)
            self.nav.paint()

    def _on_nav(self, key: str):
        self.nav.set_active(key)
        if key == "search":
            self._open_filters(True)
            self.filter_mode.set("events", notify=True)
            self.keyword.entry.focus_set()
            return
        if key == "settings":
            self.show_business_settings()
            return
        if key == "saved":
            self._set_only_saved(True)
        elif key in ("dashboard", "results") and self.only_saved:
            self._set_only_saved(False)
        tab = TAB_FOR_NAV.get(key)
        if tab:
            if tab == "pipeline":
                self.pipeline_panel.set_mode("outreach" if key == "outreach"
                                             else "board")
            self.tabs.select(tab)

    # ------------------------------------------------------------------
    # search filters
    # ------------------------------------------------------------------
    def _build_filters(self, parent: tk.Misc):
        column = tk.Frame(parent, bg=t.BG_SIDEBAR, width=FILTER_WIDTH,
                          highlightthickness=1, highlightbackground=t.BORDER_SOFT)
        column.pack(side="left", fill="y")
        column.pack_propagate(False)
        self.filter_column = column
        bg = t.BG_SIDEBAR
        pad = 14

        head = tk.Frame(column, bg=bg)
        head.pack(fill="x", padx=pad, pady=(12, 8))
        tk.Label(head, text="Search Filters", bg=bg, fg=t.FG,
                 font=t.UI_HEAD).pack(side="left")
        self.reset_button = IconButton(head, "list", self._reset_filters,
                                       size=30, kind="ghost-dark", bg=bg)
        self.reset_button.pack(side="right")
        Tooltip(self.reset_button, "Clear all filters")
        self.preset_button = Button(head, "Preset", self._preset_menu,
                                    kind="ghost-dark", height=30, padx=10,
                                    trailing="chevron-down",
                                    font_spec=t.UI_SMALL, bg=bg)
        self.preset_button.pack(side="right", padx=(0, 8))

        self.filter_mode = Segmented(
            column, [("events", "Events", "calendar"),
                     ("vendors", "Vendors", "store"),
                     ("business", "Business", "briefcase")],
            "events", self._on_filter_mode, height=34, bg=bg)
        self.filter_mode.pack(fill="x", padx=pad, pady=(0, 6))

        bottom = tk.Frame(column, bg=bg)
        bottom.pack(side="bottom", fill="x", padx=pad, pady=(8, 14))
        self.search_button = Button(bottom, "Search Festivals",
                                    self._search_now, icon="search",
                                    kind="primary", height=44,
                                    font_spec=t.UI_HEAD, icon_size=18)
        self.search_button.pack(fill="x")

        self._filter_scroll = ScrollFrame(column, bg=bg)
        self._filter_scroll.pack(fill="both", expand=True)
        holder = self._filter_scroll.body
        self.filter_pages = {}
        for key in ("events", "vendors", "business"):
            self.filter_pages[key] = tk.Frame(holder, bg=bg)
        self._build_event_filters(self.filter_pages["events"], pad)
        self._build_vendor_filters(self.filter_pages["vendors"], pad)
        self._build_business_panel(self.filter_pages["business"], pad)
        self.filter_pages["events"].pack(fill="x")

    def _label(self, parent, text: str, *, pad=14, top=10, note: str = ""):
        row = tk.Frame(parent, bg=parent.cget("bg"))
        row.pack(fill="x", padx=pad, pady=(top, 5))
        tk.Label(row, text=text, bg=parent.cget("bg"), fg=t.FG_HEADING,
                 font=t.UI).pack(side="left")
        if note:
            tk.Label(row, text=note, bg=parent.cget("bg"), fg=t.FG_DIM,
                     font=t.UI_SMALL).pack(side="left", padx=(4, 0))
        return row

    def _build_event_filters(self, body: tk.Frame, pad: int):
        bg = body.cget("bg")
        self._label(body, "Keyword / Event Name", top=6)
        row = tk.Frame(body, bg=bg)
        row.pack(fill="x", padx=pad)
        self.keyword = Field(row, icon="search",
                             placeholder="e.g. craft, harvest, salsa, holiday",
                             on_change=lambda _v: self._refresh_soon(),
                             on_submit=lambda _v: self._search_now(), bg=bg)
        self.keyword.pack(side="left", fill="x", expand=True)
        spark = IconButton(row, "sparkle", self._keyword_ideas, size=32,
                           kind="ghost-dark", bg=bg)
        spark.configure(width=32)
        spark.pack(side="left", padx=(8, 0))
        Tooltip(spark, "Keyword ideas")

        loc = self._label(body, "Location", top=14)
        self.location_mode = Segmented(
            loc, [("radius", "Radius"), ("state", "State"), ("multi", "Multi")],
            "radius", self._on_location_mode, width=180, height=32, bg=bg)
        self.location_mode.pack(side="right")

        self.location_pages: dict[str, tk.Frame] = {}
        holder = tk.Frame(body, bg=bg)
        holder.pack(fill="x")
        radius = tk.Frame(holder, bg=bg)
        self.location_pages["radius"] = radius
        self._label(radius, "Center (City, State or ZIP)", top=4)
        row = tk.Frame(radius, bg=bg)
        row.pack(fill="x", padx=pad)
        self.location = Field(row, icon="pin", value=config.HOME_NAME,
                              placeholder="City, State or ZIP",
                              on_change=lambda _v: self._refresh_soon(), bg=bg)
        self.location.pack(side="left", fill="x", expand=True)
        home = IconButton(row, "target", self._center_on_home, size=32,
                          kind="ghost-dark", bg=bg)
        home.pack(side="left", padx=(8, 0))
        Tooltip(home, f"Back to home base ({config.HOME_NAME})")
        self._label(radius, "Radius", top=8)
        options = [(str(h), _radius_label(h)) for h in RADIUS_HOURS]
        options.append(("any", "Any distance"))
        default = str(int(config.MAX_DRIVE_HOURS))
        if default not in dict(options):
            options.insert(0, (default, _radius_label(int(default))))
        self.radius = Dropdown(radius, options, default,
                               lambda _v: self._refresh(), icon="car", bg=bg)
        self.radius.pack(fill="x", padx=pad)

        state = tk.Frame(holder, bg=bg)
        self.location_pages["state"] = state
        self._label(state, "Country", top=4)
        self.country = Dropdown(state, places.COUNTRIES, places.ALL_COUNTRIES,
                                self._on_country_change, icon="globe", bg=bg)
        self.country.pack(fill="x", padx=pad)
        self._label(state, "State / Province", top=8)
        self.state = Dropdown(state, self._state_options(places.ALL_COUNTRIES),
                              vm.ALL_STATES, lambda _v: self._refresh(),
                              icon="pin", bg=bg, popup_width=260)
        self.state.pack(fill="x", padx=pad)

        multi = tk.Frame(holder, bg=bg)
        self.location_pages["multi"] = multi
        self._label(multi, "States", top=4, note="(pick several)")
        self.multi_states = MultiSelect(
            multi, [(places.label(p), places.label(p))
                    for p in places.places_for(places.ALL_COUNTRIES)],
            (), lambda _keys: self._refresh(), all_label="All States",
            icon="layers", bg=bg, popup_width=260)
        self.multi_states.pack(fill="x", padx=pad)
        radius.pack(fill="x")

        self._label(body, "Event Type", top=14, note="(Multi-select)")
        self.event_type = TypePicker(
            body, [(c.key, c.label) for c in categories.CATEGORIES], (),
            self._on_types_change, all_label="All Event Types", bg=bg)
        self.event_type.pack(fill="x", padx=pad)
        self.type_chips = ChipBox(body, on_remove=self.event_type.toggle,
                                  on_more=lambda _c: self.event_type.open(),
                                  bg=bg, height=26)
        self.type_chips.pack(fill="x", padx=pad, pady=(8, 0))
        self.type_chips.set_items([])

        self._label(body, "Date Range", top=14)
        start, end = scrape.default_date_range()
        row = tk.Frame(body, bg=bg)
        row.pack(fill="x", padx=pad)
        self.date_from = Field(row, icon="calendar",
                               value=start.strftime(DATE_FORMAT),
                               on_change=lambda _v: self._refresh_soon(),
                               width=120, bg=bg)
        self.date_from.pack(side="left", fill="x", expand=True)
        arrow = tk.Canvas(row, width=26, height=32, bg=bg, highlightthickness=0)
        arrow.pack(side="left")
        icons.draw(arrow, "arrow-right", 6, 9, 14, t.FG_MUTED, 1.5)
        self.date_to = Field(row, value=end.strftime(DATE_FORMAT),
                             on_change=lambda _v: self._refresh_soon(),
                             width=110, bg=bg)
        self.date_to.pack(side="left", fill="x", expand=True)
        for field in (self.date_from, self.date_to):
            field.entry.bind("<FocusOut>",
                             lambda _e, f=field: self._tidy_date(f), add="+")

        self._label(body, "Attendance", top=14)
        low, high = ATTENDANCE_RANGE
        self.attendance_slider = RangeSlider(body, low, high, low, high,
                                             self._on_slider, bg=bg)
        self.attendance_slider.pack(fill="x", padx=pad - 6)
        row = tk.Frame(body, bg=bg)
        row.pack(fill="x", padx=pad, pady=(6, 0))
        tk.Label(row, text="Min", bg=bg, fg=t.FG_MUTED,
                 font=t.UI_SMALL).pack(side="left")
        self.min_attendance = Field(row, placeholder=f"{low:,}", width=88,
                                    justify="right",
                                    on_change=self._on_attendance_typed, bg=bg)
        self.min_attendance.pack(side="left", padx=(6, 0))
        self.max_attendance = Field(row, placeholder="Any", width=88,
                                    justify="right",
                                    on_change=self._on_attendance_typed, bg=bg)
        self.max_attendance.pack(side="right")
        tk.Label(row, text="Max", bg=bg, fg=t.FG_MUTED,
                 font=t.UI_SMALL).pack(side="right", padx=(0, 6))

        toggles = tk.Frame(body, bg=bg)
        toggles.pack(fill="x", padx=pad, pady=(12, 0))
        self.use_dates = self._toggle(toggles, "Search by Date", True)
        self.use_location = self._toggle(toggles, "Search by Location", True)
        self.include_past = self._toggle(toggles, "Include Past Festivals", True)
        self.exact_match = self._toggle(toggles, "Exact Match", False)

        self.advanced_button = Button(
            body, "Advanced Filters", self._toggle_advanced, kind="ghost-dark",
            height=34, anchor="w", trailing="chevron-down", font_spec=t.UI,
            bg=bg)
        self.advanced_button.pack(fill="x", padx=pad, pady=(12, 4))
        self.advanced = tk.Frame(body, bg=bg)
        self._advanced_open = False
        self._build_advanced(self.advanced, pad)
        self._set_advanced(False)

    def _tidy_date(self, field: Field):
        """Rewrite a typed date in the field's own format, so a day past the
        month's end (Apr 31) shows as the date the filter really uses."""
        parsed = _parse_date(field.get())
        if parsed and field.get() != parsed.strftime(DATE_FORMAT):
            field.set(parsed.strftime(DATE_FORMAT))

    def _toggle(self, parent, text: str, value: bool) -> Toggle:
        toggle = Toggle(parent, text, value, lambda _v: self._refresh(),
                        bg=parent.cget("bg"))
        toggle.pack(fill="x", pady=2)
        return toggle

    def _build_advanced(self, body: tk.Frame, pad: int):
        bg = body.cget("bg")
        tk.Label(body, text="SCRAPING OPTIONS", bg=bg, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD).pack(anchor="w", padx=pad, pady=(6, 4))
        box = tk.Frame(body, bg=bg)
        box.pack(fill="x", padx=pad)
        self.all_pages = self._plain_toggle(box, "Scrape All Pages", True)
        self.retry_failed = self._plain_toggle(box, "Retry Failed Requests", True)
        self.scrape_details = self._plain_toggle(box, "Scrape Festival Details", True)
        self.geocode = self._plain_toggle(box, "Geocode & Distance Filter", True)
        self.include_contact = self._plain_toggle(box, "Scrape Contact Info", True)
        self.include_fees = self._plain_toggle(box, "Scrape Fees & Financials", True)
        self.refresh_cache = self._plain_toggle(box, "Ignore Cached Pages", False)
        self.delay = self._number_row(body, "Delay between requests (s)",
                                      config.REQUEST_DELAY_SECONDS, 0.0, 30.0,
                                      0.5, decimals=1, pad=pad)
        self.jobs = self._number_row(body, "Max concurrent requests",
                                     config.DEFAULT_JOBS, 1, 16, 1, pad=pad)
        self.drive_hours = self._number_row(body, "Max drive hours (crawl)",
                                            config.MAX_DRIVE_HOURS, 1, 48, 1,
                                            pad=pad)
        tk.Label(body, text="DATA FOLDER", bg=bg, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD).pack(anchor="w", padx=pad, pady=(12, 4))
        self.folder_button = Button(body, "", self._choose_output_dir,
                                    icon="folder", kind="ghost-dark",
                                    height=32, anchor="w", font_spec=t.UI_SMALL,
                                    bg=bg)
        self.folder_button.pack(fill="x", padx=pad, pady=(0, 6))
        self._advanced_count = 10

    def show_business_settings(self):
        """Open the panel with the Pro login and the sales estimate."""
        self._open_filters(True)
        self.filter_mode.set("business", notify=True)
        self.after_idle(lambda: self._filter_scroll.canvas.yview_moveto(0))

    def _build_pro_login(self, body: tk.Frame, pad: int):
        """FestivalNet Pro sign-in: real booth fees and promoter contacts."""
        bg = body.cget("bg")
        tk.Label(body, text="FESTIVALNET PRO LOGIN", bg=bg, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD).pack(anchor="w", padx=pad, pady=(12, 4))
        tk.Label(body, text=("Signs in before each scrape so real booth fees "
                             "and promoter contacts replace the estimates. "
                             "Saved on this computer only."),
                 bg=bg, fg=t.FG_MUTED, font=t.UI_SMALL, wraplength=250,
                 justify="left").pack(anchor="w", padx=pad, pady=(0, 4))
        saved = self._read_pro_login()
        self.pro_user = Field(body, placeholder="Username or email",
                              value=saved.get("username", ""), icon="people",
                              bg=bg)
        self.pro_user.pack(fill="x", padx=pad, pady=(2, 4))
        self.pro_password = PasswordField(body, placeholder="Password",
                                  value=saved.get("password", ""),
                                  bg=bg)
        self.pro_password.pack(fill="x", padx=pad, pady=(0, 4))
        box = tk.Frame(body, bg=bg)
        box.pack(fill="x", padx=pad)
        self.use_pro = self._plain_toggle(
            box, "Sign in to Pro when scraping", bool(saved.get("enabled", True)))
        Button(body, "Save login", self._save_pro_login, icon="save",
               kind="ghost-dark", height=32, bg=bg).pack(
            fill="x", padx=pad, pady=(6, 2))

    def _read_pro_login(self) -> dict:
        """The saved login; else the one in business.json, if any."""
        path = paths.pro_login_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("username"):
            return data
        from .. import business
        pro = business.load().get("festivalnet_pro")
        if isinstance(pro, dict) and pro.get("username"):
            return {"username": str(pro.get("username", "")),
                    "password": str(pro.get("password", "")),
                    "enabled": bool(pro.get("enabled", True))}
        return {}

    def pro_credentials(self) -> tuple[str | None, str | None]:
        """The login to use for the next scrape, or (None, None)."""
        if not self.use_pro.get():
            return None, None
        user = self.pro_user.get().strip()
        password = self.pro_password.get()
        if not user or not password:
            return None, None
        return user, password

    def _save_pro_login(self):
        path = paths.pro_login_file()
        data = {"username": self.pro_user.get().strip(),
                "password": self.pro_password.get(),
                "enabled": self.use_pro.get()}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            try:
                path.chmod(0o600)          # readable by this user only
            except OSError:
                pass
        except OSError as exc:
            self.set_status(f"Could not save the Pro login: {exc}", t.RED)
            return
        self.set_status("Pro login saved. The next scrape signs in first.",
                        t.GREEN)

    def _build_sales_estimate(self, body: tk.Frame, pad: int):
        """The three controls that keep revenue estimates honest."""
        from .. import business
        bg = body.cget("bg")
        tk.Label(body, text="SALES ESTIMATE", bg=bg, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD).pack(anchor="w", padx=pad, pady=(12, 4))
        tk.Label(body, text=("No show is estimated above your best show, and "
                             "never above the product you bring. Turn the "
                             "level down if estimates still read high, up if "
                             "they read low."),
                 bg=bg, fg=t.FG_MUTED, font=t.UI_SMALL, wraplength=250,
                 justify="left").pack(anchor="w", padx=pad, pady=(0, 4))
        now = business.sales_settings(config)
        self.sales_level = self._number_row(
            body, "Estimate level (%)", now["estimate_level"], 10, 300, 5,
            pad=pad)
        self.best_show = self._number_row(
            body, "Best show sales ($)", now["best_show_sales"], 0, 100_000,
            250, pad=pad)
        self.stock_value = self._number_row(
            body, "Product you bring ($)", now["stock_value"], 0, 200_000,
            500, pad=pad)
        for field in (self.sales_level, self.best_show, self.stock_value):
            field.entry.bind("<Return>", lambda _e: self._apply_sales_estimate())
        Button(body, "Apply to estimates", self._apply_sales_estimate,
               icon="refresh", kind="ghost-dark", height=32,
               bg=bg).pack(fill="x", padx=pad, pady=(6, 2))
        self.sales_summary = tk.Label(body, text="", bg=bg, fg=t.FG_MUTED,
                                      font=t.UI_SMALL, wraplength=250,
                                      justify="left")
        self.sales_summary.pack(anchor="w", padx=pad, pady=(2, 6))

    def sales_estimate_values(self) -> dict[str, float]:
        return {
            "estimate_level": max(self.sales_level.value(), 0.0),
            "best_show_sales": max(self.best_show.value(), 0.0),
            "stock_value": max(self.stock_value.value(), 0.0),
        }

    def _apply_sales_estimate(self):
        """Save the controls to the business profile and re-score."""
        from .. import business
        values = self.sales_estimate_values()
        try:
            business.save_sales(values)
            config.reload_business()
        except Exception as exc:                  # noqa: BLE001 - shown
            self.set_status(f"Could not save the sales estimate: {exc}", t.RED)
            return
        self._rescore_loaded()
        self.set_status(
            f"Estimates updated: level {values['estimate_level']:g}%, "
            f"best show ${values['best_show_sales']:,.0f}, "
            f"stock ${values['stock_value']:,.0f}.", t.GREEN)

    def _rescore_loaded(self):
        if not self.all_rows:
            self._update_sales_summary()
            return
        selected = self.detail.row.key if self.detail.row is not None else None
        self.set_results([r.scored for r in self.all_rows],
                         sample=self.sample_data, source=self.results_path)
        if selected and any(r.key == selected for r in self.rows):
            self.grid_view.select_key(selected, notify=True)

    def _update_sales_summary(self):
        label = getattr(self, "sales_summary", None)
        if label is None:
            return
        revenue = sorted(r.scored.breakdown.gross_revenue for r in self.all_rows)
        if not revenue:
            label.configure(text="")
            return
        mid = revenue[len(revenue) // 2]
        label.configure(text=(f"{len(revenue):,} shows: ${revenue[0]:,.0f} to "
                              f"${revenue[-1]:,.0f}, typical ${mid:,.0f}."))

    def _plain_toggle(self, parent, text: str, value: bool) -> Toggle:
        toggle = Toggle(parent, text, value, bg=parent.cget("bg"))
        toggle.pack(fill="x", pady=1)
        return toggle

    def _number_row(self, parent, label: str, value: float, minimum: float,
                    maximum: float, step: float, decimals: int = 0,
                    pad: int = 14) -> NumberField:
        bg = parent.cget("bg")
        row = tk.Frame(parent, bg=bg)
        row.pack(fill="x", padx=pad, pady=3)
        tk.Label(row, text=label, bg=bg, fg=t.FG, font=t.UI_SMALL).pack(
            side="left")
        field = NumberField(row, value=value, minimum=minimum, maximum=maximum,
                            step=step, decimals=decimals, width=64, height=28,
                            bg=bg)
        field.pack(side="right")
        return field

    def _build_vendor_filters(self, body: tk.Frame, pad: int):
        bg = body.cget("bg")
        tk.Label(body, text="Narrow the list to shows that suit your booth.",
                 bg=bg, fg=t.FG_MUTED, font=t.UI_SMALL, wraplength=250,
                 justify="left").pack(anchor="w", padx=pad, pady=(6, 4))
        self._label(body, "Max booth fee ($)")
        self.max_booth_fee = Field(body, placeholder="Any", icon="ticket",
                                   on_change=lambda _v: self._refresh_soon(),
                                   bg=bg)
        self.max_booth_fee.pack(fill="x", padx=pad)
        self._label(body, "Max exhibitors")
        self.max_exhibitors = Field(body, placeholder="Any", icon="store",
                                    on_change=lambda _v: self._refresh_soon(),
                                    bg=bg)
        self.max_exhibitors.pack(fill="x", padx=pad)
        box = tk.Frame(body, bg=bg)
        box.pack(fill="x", padx=pad, pady=(14, 0))
        self.juried_only = self._toggle(box, "Juried shows only", False)
        self.free_admission = self._toggle(box, "Free admission only", False)
        self.saved_only_toggle = Toggle(box, "Saved (starred) only", False,
                                        lambda v: self._set_only_saved(v),
                                        bg=bg)
        self.saved_only_toggle.pack(fill="x", pady=2)

    def _build_business_panel(self, body: tk.Frame, pad: int):
        bg = body.cget("bg")
        self.business_body = body
        self._build_pro_login(body, pad)
        self._build_sales_estimate(body, pad)
        tk.Label(body, text="BUSINESS PROFILE", bg=bg, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD).pack(anchor="w", padx=pad, pady=(14, 0))
        self._business_rows = tk.Frame(body, bg=bg)
        self._business_rows.pack(fill="x", padx=pad, pady=(6, 0))
        Button(body, "Edit business profile…", self._open_business_file,
               icon="briefcase", kind="ghost-dark", height=34,
               bg=bg).pack(fill="x", padx=pad, pady=(12, 0))
        Button(body, "Reload profile", self._reload_business, icon="refresh",
               kind="ghost-dark", height=34, bg=bg).pack(
            fill="x", padx=pad, pady=(8, 0))
        self._fill_business_rows()

    def _fill_business_rows(self):
        holder = self._business_rows
        for child in holder.winfo_children():
            child.destroy()
        bg = holder.cget("bg")
        rows = (
            ("Business", config.BUSINESS_NAME),
            ("Home base", config.HOME_NAME),
            ("Max drive", f"{config.MAX_DRIVE_HOURS:g} h one way"),
            ("Crawl states", f"{len(config.DEFAULT_STATES)} in range"),
            ("Concurrency", f"{config.DEFAULT_JOBS} requests"),
        )
        for label, value in rows:
            line = tk.Frame(holder, bg=bg)
            line.pack(fill="x", pady=3)
            tk.Label(line, text=label, bg=bg, fg=t.FG_MUTED,
                     font=t.UI_SMALL).pack(side="left")
            tk.Label(line, text=value, bg=bg, fg=t.FG,
                     font=t.UI_SMALL_BOLD).pack(side="right")

    def _on_filter_mode(self, mode: str):
        for key, page in self.filter_pages.items():
            if key == mode:
                page.pack(fill="x")
            else:
                page.pack_forget()
        self._filter_scroll.canvas.yview_moveto(0)

    def _on_location_mode(self, mode: str):
        for key, page in self.location_pages.items():
            if key == mode:
                page.pack(fill="x")
            else:
                page.pack_forget()
        self._refresh()

    def _toggle_advanced(self):
        self._set_advanced(not self._advanced_open)

    def _set_advanced(self, show: bool):
        self._advanced_open = show
        if show:
            self.advanced.pack(fill="x", after=self.advanced_button)
        else:
            self.advanced.pack_forget()
        self.advanced_button.configure_text(
            f"Advanced Filters ({self._advanced_count})")
        self.advanced_button.trailing = "chevron-up" if show else "chevron-down"
        self.advanced_button.paint()

    def _toggle_filters(self):
        self._open_filters(not self._filters_open)

    def _open_filters(self, show: bool = True):
        """The user asked for the panel (or asked it away): keep it so."""
        self._filters_auto_hidden = False
        self._filters_user_wants = show
        self._show_filters(show)

    def _on_window_resize(self, event):
        """Fold the filter panel away on a narrow window, and back out when
        there is room again — unless the user put it there themselves."""
        if event.widget is not self:
            return
        narrow = event.width < NARROW_WINDOW
        if narrow and self._filters_open and not self._filters_auto_hidden:
            if not getattr(self, "_filters_user_wants", False):
                self._filters_auto_hidden = True
                self._show_filters(False)
        elif not narrow and self._filters_auto_hidden:
            self._filters_auto_hidden = False
            self._show_filters(True)

    def _show_filters(self, show: bool):
        if show == self._filters_open:
            return
        self._filters_open = show
        if show:
            self.filter_column.pack(side="left", fill="y", before=self.content)
        else:
            self.filter_column.pack_forget()

    def _state_options(self, country: str):
        options = [(vm.ALL_STATES, vm.ALL_STATES)]
        options += [(places.label(p), places.label(p))
                    for p in places.places_for(country)]
        return options

    def _on_country_change(self, country: str):
        self.state.set_options(self._state_options(country), vm.ALL_STATES,
                               notify=False)
        self._refresh()

    def _on_types_change(self, keys: list[str]):
        labels = {c.key: c.label for c in categories.CATEGORIES}
        self.type_chips.set_items([(k, labels.get(k, k)) for k in keys])
        self._refresh()

    def _on_slider(self, low: float, high: float, final: bool):
        lo, hi = ATTENDANCE_RANGE
        self._syncing_slider = True
        self.min_attendance.set("" if low <= lo else f"{int(low):,}")
        self.max_attendance.set("" if high >= hi else f"{int(high):,}")
        self._syncing_slider = False
        if final:
            self._refresh()

    def _on_attendance_typed(self, _text: str):
        if getattr(self, "_syncing_slider", False):
            return
        self.attendance_slider.set_values(
            _parse_int(self.min_attendance.get()),
            _parse_int(self.max_attendance.get()))
        self._refresh_soon()

    def _center_on_home(self):
        self.location.set(config.HOME_NAME)
        self._refresh()

    def _keyword_ideas(self):
        popup = Popup(self.keyword, 240)
        popup.heading("Try a keyword")
        for word in ("holiday", "christmas", "craft", "art", "harvest", "food",
                     "wine", "fall", "market", "salsa", "pepper", "farm"):
            popup.add(word, lambda w=word: (self.keyword.set(w), self._refresh()),
                      icon="search")
        popup.show(self.keyword)

    def _reset_filters(self):
        self.keyword.set("")
        self.search.set("")
        self.search_text = ""
        self.location.set(config.HOME_NAME)
        self.location_mode.set("radius", notify=False)
        self._on_location_mode("radius")
        self.radius.set(str(int(config.MAX_DRIVE_HOURS)))
        self.country.set(places.ALL_COUNTRIES)
        self.state.set_options(self._state_options(places.ALL_COUNTRIES),
                               vm.ALL_STATES, notify=False)
        self.multi_states.set_selected([])
        self.event_type.set_selected([])
        self.type_chips.set_items([])
        start, end = scrape.default_date_range()
        self.date_from.set(start.strftime(DATE_FORMAT))
        self.date_to.set(end.strftime(DATE_FORMAT))
        self.min_attendance.set("")
        self.max_attendance.set("")
        self.attendance_slider.set_values(None, None)
        for toggle, value in ((self.use_dates, True), (self.use_location, True),
                              (self.include_past, True),
                              (self.exact_match, False),
                              (self.juried_only, False),
                              (self.free_admission, False)):
            toggle.set(value)
        self.max_booth_fee.set("")
        self.max_exhibitors.set("")
        self._set_only_saved(False, refresh=False)
        self.column_sort = None
        self._refresh()
        self.set_status("Filters cleared.")

    def _preset_menu(self):
        popup = Popup(self.preset_button, 220)
        popup.heading("Quick searches")
        for label, preset in PRESETS:
            popup.add(label, lambda p=preset, l=label: self._apply_preset(l, p),
                      icon="sparkle")
        popup.show(self.preset_button, align="right")

    def _apply_preset(self, label: str, preset: dict):
        if "date_to" in preset:
            today = date.today()
            self.use_dates.set(True)
            self.date_from.set(today.strftime(DATE_FORMAT))
            self.date_to.set((today + timedelta(days=preset["date_to"]))
                             .strftime(DATE_FORMAT))
        if "types" in preset:
            self.event_type.set_selected(preset["types"], notify=True)
        if "min_attendance" in preset:
            self.min_attendance.set(preset["min_attendance"])
        if "radius" in preset:
            self.location_mode.set("radius", notify=False)
            self._on_location_mode("radius")
            self.location.set(config.HOME_NAME)
            self.radius.set(preset["radius"])
        self._refresh()
        self.set_status(f"Preset applied: {label}.")

    # ------------------------------------------------------------------
    # content
    # ------------------------------------------------------------------
    def _build_content(self, parent: tk.Misc):
        content = tk.Frame(parent, bg=t.BG)
        content.pack(side="left", fill="both", expand=True)
        self.content = content

        top = tk.Frame(content, bg=t.BG)
        top.pack(fill="x", padx=14, pady=(10, 0))
        self.tabs = TabStrip(top, RESULT_TABS, self._on_tab_change, height=40,
                             font_spec=t.UI, padx=12, bg=t.BG)
        self.tabs.configure(width=self.tabs.natural_width())
        self.tabs.pack(side="left")
        self.export_menu_button = Button(
            top, "Export", self._export_menu, icon="upload", kind="ghost-dark",
            height=36, trailing="chevron-down", font_spec=t.UI_SMALL, bg=t.BG)
        self.export_menu_button.pack(side="right")
        self.auto_button = Button(top, "Auto-Scrape (Off)", self._toggle_auto,
                                  icon="wifi", kind="ghost-dark", height=36,
                                  font_spec=t.UI_SMALL_BOLD, bg=t.BG)
        self.auto_button.pack(side="right", padx=(0, 10))
        Tooltip(self.auto_button, "Re-run the last crawl when it is a day old")
        self.saved_searches_button = Button(
            top, "Saved Searches", self._saved_searches_menu, icon="bookmark",
            kind="ghost-dark", height=36, trailing="chevron-down",
            font_spec=t.UI_SMALL, bg=t.BG)
        self.saved_searches_button.pack(side="right", padx=(0, 10))
        self._top_compact = 0
        self._top_labels = {
            self.export_menu_button: "Export",
            self.saved_searches_button: "Saved Searches",
        }
        top.bind("<Configure>", lambda e: self._fit_top_bar(e.width))

        self.progress_bar = tk.Canvas(content, height=3, bg=t.BG,
                                      highlightthickness=0, bd=0)
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 0))

        head = tk.Frame(content, bg=t.BG)
        head.pack(fill="x", padx=16, pady=(4, 8))
        self.results_title = tk.Label(head, text="Results (0 Festivals)",
                                      bg=t.BG, fg="#ffffff", font=t.UI_HUGE)
        self.results_title.pack(side="left")
        self.sample_badge = tk.Label(head, text="", bg=t.BG, fg=t.AMBER,
                                     font=t.UI_TINY_BOLD)
        self.sample_badge.pack(side="left", padx=12)
        self.more_button = IconButton(head, "more", self._more_menu, size=34)
        self.more_button.pack(side="right")
        self.columns_icon = IconButton(
            head, "columns", lambda: self.columns_button.open(self.columns_icon),
            size=34)
        self.columns_icon.pack(side="right", padx=(0, 8))
        Tooltip(self.columns_icon, "Choose columns")
        self.filter_icon = IconButton(head, "filter", self._toggle_filters,
                                      size=34)
        self.filter_icon.pack(side="right", padx=(0, 8))
        Tooltip(self.filter_icon, "Show or hide the search filters")
        self.search = Field(head, icon="search", placeholder="Search results...",
                            on_change=self._on_search_typed, width=340,
                            height=34, bg=t.BG)
        self.search.pack(side="right", padx=(0, 10))

        self.columns_button = ColumnsMenu(vm.DEFAULT_COLUMNS,
                                          self._on_columns_change)
        self.deck = Deck(content, bg=t.BG)
        self.deck.pack(fill="both", expand=True)
        self._build_overview(self.deck.page("overview"))
        self._build_table(self.deck.page("table"))
        self.map_panel = MapPanel(self.deck.page("map"), self._select_row)
        self.map_panel.pack(fill="both", expand=True)
        self.calendar_panel = CalendarPanel(self.deck.page("calendar"),
                                            self._select_row)
        self.calendar_panel.pack(fill="both", expand=True)
        self.charts_panel = ChartsPanel(self.deck.page("charts"))
        self.charts_panel.pack(fill="both", expand=True)
        self.pipeline_panel = PipelinePanel(
            self.deck.page("pipeline"), self.workspace,
            on_open=self._open_by_key, on_email=self._email_entry,
            on_changed=self._on_pipeline_changed)
        self.pipeline_panel.pack(fill="both", expand=True)
        self.export_panel = ExportPanel(self.deck.page("export"),
                                        self._rows_for_export,
                                        str(self.output_dir))
        self.export_panel.pack(fill="both", expand=True)
        self.deck.show("overview")

    def _fit_top_bar(self, width: int):
        """Make room on a narrow window instead of pushing buttons off it.

        First the buttons lose their labels (keeping icons), then the tabs
        lose theirs' icons.  The results header's search box narrows too.
        """
        labels = sum(text_width(t.UI_SMALL, label) + 60
                     for label in self._top_labels.values()) + \
            text_width(t.UI_SMALL_BOLD, "Auto-Scrape (Off)") + 60
        icons_only = 3 * 46 + 20
        if width >= self.tabs.natural_width(True, 12) + labels + 30:
            level = 0
        elif width >= self.tabs.natural_width(True, 12) + icons_only:
            level = 1
        else:
            level = 2
        if level != self._top_compact:
            self._top_compact = level
            for button, label in self._top_labels.items():
                button.configure_text("" if level else label)
            self.tabs.set_compact(level == 2, 10 if level == 2 else 12)
            self._update_workspace_views()
        search_width = 340 if width > 980 else 220
        if int(self.search.cget("width")) != search_width:
            self.search.configure(width=search_width)

    def _build_overview(self, parent: tk.Frame):
        cards = tk.Frame(parent, bg=t.BG)
        cards.pack(fill="x", padx=12, pady=(0, 6))
        self.cards: list[StatCard] = []
        for index, (value, label, glyph) in enumerate(
                vm.cards_for(vm.Summary())):
            card = StatCard(cards, value, label, glyph,
                            t.STAT_STYLES[index % len(t.STAT_STYLES)], bg=t.BG)
            card.grid(row=0, column=index, sticky="nsew",
                      padx=(0 if index == 0 else 6, 0))
            cards.columnconfigure(index, weight=1, uniform="cards")
            self.cards.append(card)

        controls = tk.Frame(parent, bg=t.BG)
        controls.pack(fill="x", padx=16, pady=(4, 8))
        tk.Label(controls, text="Sorted By:", bg=t.BG, fg=t.FG_HEADING,
                 font=t.UI).pack(side="left", padx=(0, 10))
        self.sorted_by = RankDropdown(
            controls, list(vm.SORT_ORDERS), vm.DEFAULT_SORT, self._on_sorted_by,
            width=236, icon="trophy", icon_color=t.AMBER, kind="accent",
            font_spec=t.UI_SMALL_BOLD, bg=t.BG)
        self.sorted_by.pack(side="left")
        self.rank = self.sorted_by

        self.view_options = IconButton(
            controls, "gear", lambda: self.columns_button.open(self.view_options),
            size=32)
        self.view_options.pack(side="right")
        self.list_view_button = IconButton(controls, "list",
                                           lambda: self._set_density(True),
                                           size=32)
        self.list_view_button.pack(side="right", padx=(0, 6))
        self.grid_view_button = IconButton(controls, "grid",
                                           lambda: self._set_density(False),
                                           size=32, kind="nav")
        self.grid_view_button.pack(side="right", padx=(0, 6))
        tk.Label(controls, text="View:", bg=t.BG, fg=t.FG_HEADING,
                 font=t.UI).pack(side="right", padx=(0, 10))

        self.detail_holder = Panel(parent, fill=t.BG_PANEL, border=t.BORDER,
                                   radius=12, pad=3, height=DETAIL_HEIGHT,
                                   bg=t.BG)
        self.detail_holder.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        self.detail = DetailPane(
            self.detail_holder.body, is_favorite=self.workspace.is_favorite,
            in_pipeline=self.workspace.in_pipeline,
            on_favorite=self._toggle_favorite, on_pipeline=self._add_to_pipeline,
            on_email=self._email_row, on_more=self._row_menu)
        self.detail.pack(fill="both", expand=True)
        self._build_sash(parent)
        self._detail_dragged = False
        parent.bind("<Configure>", lambda e: self._fit_detail(e.height), add="+")

        table = Panel(parent, fill=t.BG_PANEL, border=t.BORDER, radius=10,
                      pad=3, bg=t.BG)
        table.pack(fill="both", expand=True, padx=12)
        self.grid_view = DataGrid(
            table.body, vm.DEFAULT_COLUMNS, on_select=self._on_grid_select,
            on_activate=self._open_listing, on_sort=self._on_column_sort,
            on_star=self._toggle_favorite, is_starred=self.workspace.is_favorite,
            empty_text="No results yet — press Start Scraping, or open Saved "
                       "Scrapes to load a results file.")
        self.grid_view.pack(fill="both", expand=True)

    def _build_table(self, parent: tk.Frame):
        head = tk.Frame(parent, bg=t.BG)
        head.pack(fill="x", padx=16, pady=(2, 8))
        tk.Label(head, text="Every column the scraper fills in", bg=t.BG,
                 fg=t.FG_MUTED, font=t.UI_SMALL).pack(side="left")
        self.table_count = tk.Label(head, text="", bg=t.BG, fg=t.FG_MUTED,
                                    font=t.UI_SMALL)
        self.table_count.pack(side="right")
        frame = Panel(parent, fill=t.BG_PANEL, border=t.BORDER, radius=10,
                      pad=3, bg=t.BG)
        frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.table_view = DataGrid(
            frame.body, [c.key for c in vm.COLUMNS],
            on_select=self._on_grid_select, on_activate=self._open_listing,
            on_sort=self._on_column_sort, on_star=self._toggle_favorite,
            is_starred=self.workspace.is_favorite,
            empty_text="Nothing loaded yet.")
        self.table_view.pack(fill="both", expand=True)

    def _build_sash(self, parent: tk.Misc):
        """A drag handle for resizing the detail card."""
        sash = tk.Frame(parent, bg=t.BG, height=10, cursor="sb_v_double_arrow")
        sash.pack(side="bottom", fill="x")
        grip = tk.Frame(sash, bg=t.BORDER, height=2, width=60)
        grip.place(relx=0.5, rely=0.5, anchor="center")
        state = {"y": 0, "height": DETAIL_HEIGHT}

        def press(event):
            state["y"] = event.y_root
            state["height"] = self.detail_holder.winfo_height()

        def drag(event):
            delta = state["y"] - event.y_root
            height = max(120, min(640, state["height"] + delta))
            self._detail_dragged = True
            self.detail_holder.configure(height=height)

        for widget in (sash, grip):
            widget.bind("<Button-1>", press)
            widget.bind("<B1-Motion>", drag)

    def _fit_detail(self, page_height: int):
        """Leave the table a few rows on a short window."""
        if self._detail_dragged or page_height < 50:
            return
        height = max(210, min(DETAIL_HEIGHT, page_height - 330))
        if abs(height - self.detail_holder.winfo_reqheight()) > 2:
            self.detail_holder.configure(height=height)

    def _set_density(self, compact: bool):
        self.grid_view.set_density(compact)
        self.table_view.set_density(compact)
        self.list_view_button.configure_text("", kind="nav" if compact
                                             else "ghost-dark")
        self.grid_view_button.configure_text("", kind="ghost-dark" if compact
                                             else "nav")

    # ------------------------------------------------------------------
    # status bar
    # ------------------------------------------------------------------
    def _build_status_bar(self):
        bar = tk.Frame(self, bg=t.BG_DEEP, height=42)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        tk.Frame(bar, bg=t.BORDER_SOFT, height=1).pack(side="top", fill="x")

        def icon(parent, name, color, size=18):
            canvas = tk.Canvas(parent, width=size + 2, height=size + 2,
                               bg=t.BG_DEEP, highlightthickness=0, bd=0)
            icons.draw(canvas, name, 1, 1, size, color, 1.6)
            return canvas

        right = tk.Frame(bar, bg=t.BG_DEEP)
        right.pack(side="right", fill="y", padx=(0, 16))
        self.activity_icon = icon(right, "activity", t.GREEN, 20)
        self.activity_icon.pack(side="right", padx=(18, 0))

        def stat(name, color, text, fg=t.FG_HEADING, gap=26):
            frame = tk.Frame(right, bg=t.BG_DEEP)
            frame.pack(side="right", padx=(gap, 0))
            if name:
                icon(frame, name, color).pack(side="left", padx=(0, 8))
            label = tk.Label(frame, text=text, bg=t.BG_DEEP, fg=fg, font=t.UI)
            label.pack(side="left")
            return label

        self.pipeline_label = stat("pipeline", "#8f7dff", "Pipeline: 0")
        self.saved_label = stat("database", t.GREEN, "Saved: 0")
        self.failed_label = stat("alert", t.RED, "Failed: 0", fg=t.FG_DIM)
        self.request_label = stat("layers", t.FG_MUTED, "Requests: 0")
        self.time_label = stat("", "", "Duration: 00:00:00", gap=18)
        tk.Label(right, text="•", bg=t.BG_DEEP, fg=t.FG_DIM,
                 font=t.UI).pack(side="right", padx=(18, 0))
        self.last_scrape_label = stat("", "", "Last Scrape: never", gap=0)
        left = tk.Frame(bar, bg=t.BG_DEEP)
        left.pack(side="left", fill="both", expand=True, padx=(16, 12))
        self.status_icon = icon(left, "check-circle", t.GREEN)
        self.status_icon.pack(side="left")
        self.status = tk.Label(left, text="Ready to scrape.", bg=t.BG_DEEP,
                               fg=t.FG_HEADING, font=t.UI, anchor="w")
        self.status.pack(side="left", padx=(10, 0))

        self.path_label = self.folder_label = None
        self._set_output_dir(self.output_dir)

    def _set_output_dir(self, path: Path):
        self.output_dir = Path(path)
        if hasattr(self, "folder_button"):
            self.folder_button.configure_text(_elide_path(self.output_dir, 34))
        if hasattr(self, "export_panel"):
            self.export_panel.set_folder(str(self.output_dir))

    def set_status(self, message: str, color: str = t.FG_HEADING):
        self.status.configure(text=message, fg=color)
        icon = {t.RED: ("alert", t.RED), t.AMBER: ("alert", t.AMBER)}.get(
            color, ("check-circle", t.GREEN))
        if getattr(self, "_status_icon_state", None) != icon:
            self._status_icon_state = icon
            self.status_icon.delete("all")
            icons.draw(self.status_icon, icon[0], 1, 1, 18, icon[1], 1.6)

    # ------------------------------------------------------------------
    # data plumbing
    # ------------------------------------------------------------------
    def filters(self) -> vm.Filters:
        mode = self.location_mode.get()
        location = ""
        center = None
        max_hours = None
        state = vm.ALL_STATES
        country = vm.ALL_COUNTRIES
        states: tuple[str, ...] = ()
        if mode == "radius":
            text = self.location.get()
            hours = self.radius.get()
            max_hours = None if hours == "any" else float(hours)
            if text and not _same_place(text, config.HOME_NAME):
                center = self._center_for(text)
                if center is None:
                    # Somewhere we cannot place: fall back to matching the
                    # words against each show's location.
                    location, max_hours = text, None
        elif mode == "state":
            state = self.state.get()
            country = self.country.get()
        else:
            states = tuple(self.multi_states.ordered())
        only = frozenset(self.workspace.favorites) if self.only_saved else None
        return vm.Filters(
            keyword=self.keyword.get(),
            location=location,
            country=country,
            state=state,
            event_types=tuple(self.event_type.ordered()),
            states=states,
            max_drive_hours=max_hours,
            center=center,
            only_keys=only,
            date_from=_parse_date(self.date_from.get()),
            date_to=_parse_date(self.date_to.get()),
            min_attendance=_parse_int(self.min_attendance.get()),
            max_attendance=_parse_int(self.max_attendance.get()),
            max_booth_fee=_parse_int(self.max_booth_fee.get()),
            max_exhibitors=_parse_int(self.max_exhibitors.get()),
            juried_only=self.juried_only.get(),
            free_admission=self.free_admission.get(),
            use_dates=self.use_dates.get(),
            use_location=self.use_location.get(),
            exact_match=self.exact_match.get(),
            include_past=self.include_past.get(),
        )

    def _center_for(self, text: str) -> tuple[float, float] | None:
        """Where a typed centre is, from the shows already loaded."""
        key = text.strip().lower()
        if key in self._center_cache:
            return self._center_cache[key]
        city, _, state = (p.strip() for p in key.partition(","))
        found = None
        for row in self.all_rows:
            e = row.event
            if e.lat is None or e.lon is None:
                continue
            if (e.zip_code and e.zip_code == key) or (
                    e.city.lower() == city and
                    (not state or e.state.lower() == state)):
                found = (e.lat, e.lon)
                break
        if found is not None or self.all_rows:
            self._center_cache[key] = found
        return found

    def set_results(self, scored: list[ScoredEvent], *, sample: bool = False,
                    source: Path | None = None):
        # Always score with today's model: a results file saved before the
        # sales-estimate settings changed still carries the old numbers.
        scored = [score_event(s.event) for s in scored]
        self.all_rows = vm.build_rows(scored)
        self._update_sales_summary()
        self._center_cache.clear()
        self.sample_data = sample
        self.results_path = source
        self.sample_badge.configure(
            text="SAMPLE DATA — not a live scrape" if sample else "")
        self._refresh()
        self.detail.set_row(self.rows[0] if self.rows else None)
        if self.rows:
            self.grid_view.select_key(self.rows[0].key, notify=False)
        self.saved_label.configure(text=f"Saved: {len(self.all_rows):,}")
        self.nav.set_badge("results", f"{len(self.all_rows):,}"
                           if self.all_rows else "")
        self._update_workspace_views()

    def clear_results(self):
        self._supersede_pending_load()
        self.all_rows = []
        self.sample_data = False
        self.sample_badge.configure(text="")
        self.detail.set_row(None)
        self._refresh()
        self.saved_label.configure(text="Saved: 0")
        self.nav.set_badge("results", "")
        self.set_status("Cleared.")

    def _refresh_soon(self):
        """Re-filter once typing pauses, instead of on every keystroke."""
        if self._refresh_job is not None:
            self.after_cancel(self._refresh_job)
        self._refresh_job = self.after(TYPING_DEBOUNCE_MS, self._refresh_typed)

    def _refresh_typed(self):
        self._refresh_job = None
        self._refresh()

    def _refresh(self, reset_page: bool = False):
        del reset_page                       # kept for old callers: no pages now
        if not hasattr(self, "grid_view"):
            return
        if self._refresh_job is not None:     # this refresh supersedes it
            self.after_cancel(self._refresh_job)
            self._refresh_job = None
        rows = self.filters().apply(self.all_rows)
        if self.search_text:
            needle = self.search_text.lower()
            rows = [r for r in rows if needle in r.search_blob()]
        if self.column_sort:
            column, descending = self.column_sort
            rows = vm.sort_by_column(rows, column, descending)
        else:
            rows = vm.sort_rows(rows, self.sort_order)
        self.rows = rows

        summary = vm.summarize(rows)
        noun = "Festival" if summary.count == 1 else "Festivals"
        suffix = " · Saved" if self.only_saved else ""
        self.results_title.configure(
            text=f"Results ({summary.count:,} {noun}){suffix}")
        self._paint_cards(summary)

        # Keep the detail pane in step: a show the filters hid (or an empty
        # list) must not linger there.
        shown = self.detail.row
        if shown is None or all(r.key != shown.key for r in rows):
            fallback = rows[0] if rows else None
            self.detail.set_row(fallback)
            # Highlight the same show, so the list and the pane agree.
            key = fallback.key if fallback else None
            for grid in (self.grid_view, self.table_view):
                grid.selected_key = key

        # Only the tab on screen is redrawn now; the rest catch up when
        # they are next shown.
        self._stale = set(LAZY_VIEWS)
        self._render_view(self.tabs.active)

    def _paint_cards(self, summary: vm.Summary):
        before = self.workspace.previous_summary \
            if (not self.sample_data and self.all_rows) else {}
        keys = ("count", "states", "cities", "total_booth_fee",
                "total_revenue", "total_attendance")
        for card, (value, label, _icon), key in zip(
                self.cards, vm.cards_for(summary), keys):
            card.update_value(value, label)
            delta = ""
            if before and key in before and not self.search_text:
                now = getattr(summary, key)
                delta = (wsmod.count_change(now, before[key])
                         if key in ("count", "states", "cities")
                         else wsmod.percent_change(now, before[key]))
            card.set_delta(delta, not delta.startswith("-"))

    def _render_view(self, key: str):
        if key not in self._stale:
            return
        self._stale.discard(key)
        rows = self.rows
        if key == "overview":
            self.grid_view.set_rows(rows)
        elif key == "table":
            self.table_view.set_rows(rows)
            self.table_count.configure(text=f"{len(rows):,} festivals")
        elif key == "map":
            self.map_panel.set_rows(rows)
        elif key == "calendar":
            self.calendar_panel.set_rows(rows)
        elif key == "charts":
            self.charts_panel.set_rows(rows)
        elif key == "pipeline":
            self.pipeline_panel.refresh()

    # -- control callbacks ---------------------------------------------
    def _search_now(self):
        self._refresh()
        if not self.all_rows and not self.controller.running:
            self._start_scrape()
            return
        if self.tabs.active not in ("overview", "table"):
            self.tabs.select("overview")
        self.set_status(f"{len(self.rows):,} festivals match your filters.")

    def _on_search(self, text: str):
        self.search_text = text
        self._refresh()

    def _on_search_typed(self, text: str):
        self.search_text = text
        self._refresh_soon()

    def _on_sorted_by(self, order: str):
        self.sort_order = order
        self.column_sort = None
        self._refresh()

    def _on_columns_change(self, keys: list[str]):
        self.grid_view.set_columns(keys)

    def _on_column_sort(self, column: str, descending: bool):
        self.column_sort = (column, descending)
        self._refresh()

    def _on_grid_select(self, row: vm.Row | None):
        self.detail.set_row(row)
        if row is not None:
            for grid in (self.grid_view, self.table_view):
                grid.selected_key = row.key
                grid._paint_backgrounds()

    def _select_row(self, row: vm.Row):
        """Selection coming from the map, the calendar or the pipeline."""
        self.grid_view.select_key(row.key, notify=False)
        self.grid_view.scroll_to_key(row.key)
        self.table_view.select_key(row.key, notify=False)
        self.detail.set_row(row)

    def _open_by_key(self, key: str):
        row = next((r for r in self.all_rows if r.key == key), None)
        if row is None:
            self.set_status("That show is not in the loaded results.", t.AMBER)
            return
        if row not in self.rows:
            self._reset_filters()
        self.tabs.select("overview")
        self._select_row(row)

    def _on_tab_change(self, key: str):
        self._render_view(key)          # before it is shown: no stale flash
        self.deck.show(key)
        nav = NAV_FOR_TAB.get(key)
        if nav and not (self.only_saved and key == "overview"):
            if not (key == "pipeline" and self.nav.active == "outreach"):
                self.nav.set_active(nav)

    def _open_listing(self, row: vm.Row):
        if row.event.url:
            webbrowser.open(row.event.url)

    def _rows_for_export(self, scope: str) -> list[vm.Row]:
        if scope == "all":
            return list(self.all_rows)
        if scope == "selected":
            checked = self.grid_view.checked_rows()
            if checked:
                return checked
            row = (self.grid_view.selected_row() or self.table_view.selected_row()
                   or self.detail.row)
            return [row] if row else []
        return list(self.rows)

    # -- favourites, pipeline, outreach --------------------------------
    def _set_only_saved(self, on: bool, refresh: bool = True):
        self.only_saved = on
        self.saved_only_toggle.set(on)
        if on and self.nav.active != "saved":
            self.nav.set_active("saved")
        if refresh:
            self._refresh()
            if on:
                count = len(self.workspace.favorites)
                noun = "festival" if count == 1 else "festivals"
                self.set_status(f"Showing your {count} saved {noun}. "
                                "Star a row to add one.")

    def _toggle_favorite(self, row: vm.Row):
        on = self.workspace.toggle_favorite(row.key)
        self.grid_view.redraw()
        self.table_view.redraw()
        if self.detail.row is not None and self.detail.row.key == row.key:
            self.detail.refresh_actions()
        self.set_status(("Saved " if on else "Removed ") + row.event.name +
                        (" to your list." if on else " from your list."))
        if self.only_saved:
            self._refresh()
        self._update_workspace_views()

    def _add_to_pipeline(self, row: vm.Row):
        if self.workspace.in_pipeline(row.key):
            self.pipeline_panel.set_mode("board")
            self.tabs.select("pipeline")
            return
        e = row.event
        self.workspace.add_to_pipeline(wsmod.PipelineEntry(
            event_id=row.key, name=e.name, city=e.city, state=e.state,
            dates=row.get("dates") or "", url=e.url,
            email=e.contact_email or "",
            promoter=e.contact_name or e.promoter or "",
            profit=row.get("est_profit"),
            deadline=row.get("deadline") or ""))
        self.detail.refresh_actions()
        self.set_status(f"Added {e.name} to your pipeline (Interested).",
                        t.GREEN)
        self._on_pipeline_changed()

    def _on_pipeline_changed(self):
        self._stale.add("pipeline")
        if self.tabs.active == "pipeline":
            self._render_view("pipeline")
        if self.detail.row is not None:
            self.detail.refresh_actions()
        self._update_workspace_views()

    def _email_row(self, row: vm.Row):
        e = row.event
        self._compose_email(e.contact_email, e.name, e.contact_name, row.key)

    def _email_entry(self, entry: wsmod.PipelineEntry):
        self._compose_email(entry.email, entry.name, entry.promoter,
                            entry.event_id)

    def _compose_email(self, address: str, show: str, person: str, key: str):
        if not address:
            self.set_status("This listing has no promoter email. Open the "
                            "listing to find how to apply.", t.AMBER)
            return
        greeting = f"Hi {person.split()[0]}," if person else "Hello,"
        body = (f"{greeting}\n\nI'm with {config.BUSINESS_NAME} and we'd love to "
                f"exhibit at {show}. Could you send the vendor application and "
                "booth details?\n\nThank you!")
        webbrowser.open(f"mailto:{address}?subject={quote('Vendor inquiry: ' + show)}"
                        f"&body={quote(body)}")
        if self.workspace.in_pipeline(key):
            self.workspace.mark_contacted(key)
            self._on_pipeline_changed()
        self.set_status(f"Opened an email to {address}.")

    def _row_menu(self, row: vm.Row, widget: tk.Misc):
        popup = Popup(widget, 230)
        popup.add("Open listing on FestivalNet", lambda: self._open_listing(row),
                  icon="link")
        popup.add("Remove from saved" if self.workspace.is_favorite(row.key)
                  else "Save to my list", lambda: self._toggle_favorite(row),
                  icon="star")
        if self.workspace.in_pipeline(row.key):
            popup.add("Remove from pipeline", lambda: (
                self.workspace.remove_from_pipeline(row.key),
                self._on_pipeline_changed()), icon="close")
        popup.add("Copy name", lambda: self._copy(row.event.name), icon="list")
        popup.show(widget, align="right")

    def _copy(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.set_status("Copied.")

    def _update_workspace_views(self):
        ws = self.workspace
        self.pipeline_label.configure(text=f"Pipeline: {len(ws.pipeline):,}")
        waiting = len(ws.awaiting_outreach())
        self.nav.set_badge("outreach", str(waiting) if waiting else "", t.GREEN)
        count = len(self._notifications())
        self.bell_button.set_badge(str(count) if count else "")
        self.auto_button.configure_text(
            "" if getattr(self, "_top_compact", 0) else
            f"Auto-Scrape ({'On' if ws.auto_scrape else 'Off'})",
            kind="green-outline" if ws.auto_scrape else "ghost-dark")
        if ws.last_scrape:
            try:
                when = datetime.fromisoformat(ws.last_scrape)
                hour = when.hour % 12 or 12
                text = (f"{when:%b} {when.day}, {when.year} "
                        f"{hour}:{when:%M} {'AM' if when.hour < 12 else 'PM'}")
            except ValueError:
                text = ws.last_scrape
            self.last_scrape_label.configure(text=f"Last Scrape: {text}")
            if not self.controller.running:
                self.time_label.configure(
                    text=f"Duration: {scrape.format_elapsed(ws.last_duration)}")

    def _notifications(self) -> list[tuple[str, str]]:
        """(icon, text) for deadlines and shows coming up soon."""
        ws = self.workspace
        today = date.today()
        watched = set(ws.pipeline) | set(ws.favorites)
        notes = []
        if watched:
            for row in self.all_rows:
                if row.key not in watched:
                    continue
                deadline = row.get("deadline_date")
                start = row.get("start_date")
                if isinstance(deadline, date) and \
                        0 <= (deadline - today).days <= 21:
                    notes.append(("alert", f"Apply by {deadline:%b %d}: "
                                           f"{row.event.name}"))
                elif isinstance(start, date) and 0 <= (start - today).days <= 14:
                    notes.append(("calendar", f"Starts {start:%b %d}: "
                                              f"{row.event.name}"))
        waiting = len(ws.awaiting_outreach())
        if waiting:
            notes.append(("mail", f"{waiting} promoter(s) to email"))
        return notes

    # -- header menus ---------------------------------------------------
    def _notifications_menu(self):
        popup = Popup(self.bell_button, 300)
        popup.heading("Notifications")
        notes = self._notifications()
        if not notes:
            popup.note("Nothing due. Save shows or add them to the pipeline "
                       "to hear about deadlines here.")
        for icon, text in notes[:12]:
            popup.add(text, lambda i=icon: self._on_nav(
                "outreach" if i == "mail" else "pipeline"), icon=icon)
        popup.show(self.bell_button, align="right")

    def _settings_menu(self):
        popup = Popup(self.gear_button, 250)
        popup.add("Pro login & sales estimate…", lambda: self._on_nav("settings"),
                  icon="gear")
        popup.add("Scraping options…", lambda: (
            self._open_filters(True),
            self.filter_mode.set("events", notify=True),
            self._set_advanced(True)), icon="filter")
        popup.add("Choose data folder…", self._choose_output_dir, icon="folder")
        popup.add("Business profile", lambda: (
            self._open_filters(True),
            self.filter_mode.set("business", notify=True)), icon="briefcase")
        popup.separator()
        popup.add("Save settings as…", self._save_settings_as, icon="save")
        popup.add("Load settings…", self._load_settings_from, icon="load")
        popup.separator()
        popup.add("Load sample data", self.load_sample, icon="sparkle")
        popup.add("Clear results", self.clear_results, icon="close")
        popup.show(self.gear_button, align="right")

    def _help_menu(self):
        popup = Popup(self.help_button, 260)
        popup.add(f"About {APP_TITLE}", self._about, icon="help")
        popup.add("Project page", self._project_page, icon="link")
        popup.separator()
        popup.note("Ctrl+R start · Esc stop · Ctrl+E export · Ctrl+F search")
        popup.show(self.help_button, align="right")

    def _saved_scrapes_menu(self):
        popup = Popup(self.saved_scrapes_button, 300)
        popup.heading("Saved scrapes")
        try:
            files = sorted(self.output_dir.glob("*.json"),
                           key=lambda p: p.name != "results.json")[:12]
        except OSError:
            files = []
        if not files:
            popup.note("No saved results in the data folder yet.")
        for path in files:
            popup.add(path.name, lambda p=path: self.load_results_in_background(p),
                      icon="database",
                      detail="iCloud" if paths.is_cloud_placeholder(path) else "")
        popup.separator()
        popup.add("Open another file…", self._open_results, icon="folder")
        popup.add("Load sample data", self.load_sample, icon="sparkle")
        popup.show(self.saved_scrapes_button, align="right")

    def _saved_searches_menu(self):
        popup = Popup(self.saved_searches_button, 260)
        popup.heading("Saved searches")
        presets = self.workspace.presets
        if not presets:
            popup.note("Save the current filters to come back to them.")
        for name in sorted(presets):
            popup.add(name, lambda n=name: self._load_search(n), icon="bookmark")
        popup.separator()
        popup.add("Save current search…", self._save_search, icon="save")
        if presets:
            popup.add("Delete a saved search…", self._delete_search, icon="close")
        popup.show(self.saved_searches_button, align="right")

    def _save_search(self):
        name = simpledialog.askstring(APP_TITLE, "Name this search:", parent=self)
        if not name:
            return
        self.workspace.presets[name.strip()] = self.gather_filter_settings()
        self.workspace.save_soon()
        self.set_status(f"Saved search “{name.strip()}”.", t.GREEN)

    def _load_search(self, name: str):
        data = self.workspace.presets.get(name)
        if data:
            self.apply_settings(data)
            self.set_status(f"Loaded saved search “{name}”.")

    def _delete_search(self):
        name = simpledialog.askstring(APP_TITLE, "Delete which saved search?",
                                      parent=self)
        if name and self.workspace.presets.pop(name.strip(), None) is not None:
            self.workspace.save_soon()
            self.set_status(f"Deleted saved search “{name.strip()}”.")

    def _export_menu(self):
        popup = Popup(self.export_menu_button, 240)
        for key, label in ExportPanel.FORMATS:
            popup.add(label, lambda k=key: self._export_one(k), icon="download")
        popup.separator()
        popup.add("Export options…", lambda: self.tabs.select("export"),
                  icon="gear")
        popup.show(self.export_menu_button, align="right")

    def _export_one(self, key: str):
        if not self.rows:
            self.set_status("Nothing to export yet.", t.AMBER)
            return
        saved = {k: box.get() for k, box in self.export_panel.formats.items()}
        for k, box in self.export_panel.formats.items():
            box.set(k == key)
        try:
            written = self.export_panel.export()
        finally:
            for k, box in self.export_panel.formats.items():
                box.set(saved[k])
        if written:
            self.set_status(f"Exported {written[0].name} to "
                            f"{self.export_panel.folder.get()}.", t.GREEN)

    def _more_menu(self):
        popup = Popup(self.more_button, 250)
        checked = self.grid_view.checked_rows()
        popup.heading(f"{len(checked)} checked" if checked else "Rows")
        targets = checked or ([self.detail.row] if self.detail.row else [])
        popup.add("Save to my list", lambda: [
            self._toggle_favorite(r) for r in targets
            if not self.workspace.is_favorite(r.key)], icon="star")
        popup.add("Add to pipeline", lambda: [
            self._add_to_pipeline(r) for r in targets
            if not self.workspace.in_pipeline(r.key)], icon="pipeline")
        popup.separator()
        popup.add("Show saved only", lambda: self._set_only_saved(
            not self.only_saved), checked=self.only_saved)
        popup.add("Clear sort", lambda: (setattr(self, "column_sort", None),
                                         self._refresh()), icon="sort")
        popup.add("Reset filters", self._reset_filters, icon="refresh")
        popup.show(self.more_button, align="right")

    def _toggle_auto(self):
        ws = self.workspace
        ws.auto_scrape = not ws.auto_scrape
        ws.save_soon()
        self._update_workspace_views()
        self.set_status("Auto-scrape on: the last crawl re-runs once a day "
                        "while the app is open." if ws.auto_scrape else
                        "Auto-scrape off.")
        if ws.auto_scrape:
            self._auto_scrape_check(reschedule=False)

    def _auto_scrape_check(self, reschedule: bool = True):
        if reschedule:
            self._auto_job = self.after(AUTO_CHECK_MS, self._auto_scrape_check)
        ws = self.workspace
        if not ws.auto_scrape or self.controller.running:
            return
        try:
            last = datetime.fromisoformat(ws.last_scrape) if ws.last_scrape else None
        except ValueError:
            last = None
        if last is None or datetime.now() - last > AUTO_SCRAPE_AGE:
            self._resume_last_run()

    # ------------------------------------------------------------------
    # scraping
    # ------------------------------------------------------------------
    def crawl_options(self) -> scrape.CrawlOptions:
        mode = self.location_mode.get()
        state = self.state.get()
        radius_center = radius_hours = None
        max_hours = self.drive_hours.value()
        if mode == "radius" and self.radius.get() != "any":
            text = self.location.get()
            if not text or _same_place(text, config.HOME_NAME):
                radius_center = (config.HOME_LAT, config.HOME_LON)
                max_hours = float(self.radius.get())
            else:
                radius_center = self._center_for(text)
            radius_hours = float(self.radius.get()) if radius_center else None
        pro_user, pro_password = self.pro_credentials()
        return scrape.CrawlOptions(
            country=self.country.get() if mode == "state" else places.ALL_COUNTRIES,
            state="" if state == vm.ALL_STATES else state,
            states=self.multi_states.ordered() if mode == "multi" else [],
            event_type="" if self.event_type.get() == vm.ALL_TYPES
            else self.event_type.get(),
            event_types=self.event_type.ordered(),
            radius_center=radius_center if state == vm.ALL_STATES else None,
            radius_hours=radius_hours,
            date_from=_parse_date(self.date_from.get()),
            date_to=_parse_date(self.date_to.get()),
            use_dates=self.use_dates.get(),
            max_drive_hours=max_hours,
            all_pages=self.all_pages.get(),
            delay=self.delay.value(),
            jobs=int(self.jobs.value()),
            retry_failed=self.retry_failed.get(),
            scrape_details=self.scrape_details.get(),
            geocode=self.geocode.get(),
            include_contact=self.include_contact.get(),
            include_fees=self.include_fees.get(),
            refresh_cache=self.refresh_cache.get(),
            output_dir=str(self.output_dir),
            cache_dir=str(self.cache_root / "pages"),
            geocode_cache=str(self.cache_root / "geocode.json"),
            username=pro_user,
            password=pro_password,
        )

    def _start_scrape(self):
        if self.controller.running:
            return
        try:
            settings = scrape.settings_for(self.crawl_options())
        except Exception as exc:                       # bad number in a box
            messagebox.showerror(APP_TITLE, f"Check the settings: {exc}")
            return
        paths.ensure(self.output_dir)
        paths.ensure(self.cache_root)
        results_path = scrape.default_results_path(self.output_dir)
        if not self.controller.start(settings, results_path):
            return
        self._crawl_settings = self.gather_settings()
        self._supersede_pending_load()
        self._show_running(True)
        self.sample_badge.configure(text="")
        self.set_status(f"Crawling {len(settings.states)} state listing(s)…",
                        t.FG)
        self._show_counters({})
        self.time_label.configure(text="Duration: 00:00:00")
        self._draw_progress(0.0)
        self._pump_now()

    def _resume_last_run(self):
        saved = self.workspace.last_crawl
        if saved:
            self.apply_settings(saved)
            self.set_status("Re-running your last crawl…")
        else:
            self.set_status("No earlier run to resume — starting a new crawl "
                            "with the current filters.")
        self._start_scrape()

    def _show_running(self, running: bool):
        if running:
            self.start_button.set_enabled(False)
            self.start_button.pack_forget()
            self.stop_button.set_enabled(True)
            self.stop_button.pack(fill="both", expand=True)
            self._set_pill("Scraping…", kind="nav", icon="activity")
        else:
            self.stop_button.set_enabled(False)
            self.stop_button.pack_forget()
            self.start_button.set_enabled(True)
            self.start_button.pack(fill="both", expand=True)
            self._set_pill("Ready")

    def _stop_scrape(self):
        if not self.controller.running:
            return
        self.controller.stop()
        self.stop_button.set_enabled(False)
        self._set_pill("Stopping…", kind="ghost-dark", icon="stop")
        self.set_status("Stopping after the current request…", t.AMBER)

    def _pump(self):
        try:
            self.controller.drain()
            self._drain_loads()
            if self.controller.running:
                self.time_label.configure(
                    text=f"Duration: {scrape.format_elapsed(self.controller.elapsed)}")
                self._show_counters(self.controller.stats())
        finally:
            busy = self.controller.running or self._loads_in_flight
            self._pump_job = self.after(PUMP_BUSY_MS if busy else PUMP_IDLE_MS,
                                        self._pump)

    def _pump_now(self):
        """Check the queues straight away rather than at the idle pace."""
        if self._pump_job is not None:
            self.after_cancel(self._pump_job)
        self._pump_job = self.after(PUMP_BUSY_MS, self._pump)

    def _on_scrape_event(self, kind: str, payload: Any):
        if kind == scrape.PROGRESS:
            self.last_progress = payload
            self._draw_progress(payload.fraction)
            label = _STAGE_LABELS.get(payload.stage, payload.stage.title())
            counter = (f" {payload.done:,}/{payload.total:,}"
                       if payload.total else "")
            self.set_status(f"{label}{counter} — {payload.message}", t.FG)
            if payload.total:
                self._set_pill(f"{int(payload.fraction * 100)}%", kind="nav",
                               icon="activity")
            self._show_counters({"requests": payload.requests,
                                 "failures": payload.failures})
        elif kind == scrape.FINISHED:
            self._finish_scrape(payload)
        elif kind == scrape.CANCELLED:
            self._show_running(False)
            self._draw_progress(0.0)
            self.set_status("Stopped. Nothing was overwritten.", t.AMBER)
        elif kind == scrape.FAILED:
            self._show_running(False)
            self._draw_progress(0.0)
            self.set_status(f"Scrape failed — {payload}", t.RED)
            messagebox.showerror(APP_TITLE, f"The scrape failed:\n\n{payload}")

    def _finish_scrape(self, payload: dict):
        scored = payload["scored"]
        self._show_running(False)
        self._draw_progress(0.0)
        elapsed = payload.get("elapsed", 0.0)
        self.workspace.record_scrape(
            _summary_dict(vm.summarize(vm.build_rows(scored))), elapsed,
            getattr(self, "_crawl_settings", None))
        self.set_results(scored, sample=False, source=payload.get("path"))
        self._show_counters(payload.get("stats", {}))
        text = scrape.format_elapsed(elapsed)
        if scored:
            self.set_status(f"Done in {text} — {len(scored):,} scored events.",
                            t.GREEN)
        else:
            self.set_status(
                "Done, but nothing matched. Widen the date range, the event "
                "type, or the drive limit.", t.AMBER)
        self.time_label.configure(text=f"Duration: {text}")

    def _show_counters(self, stats: dict):
        """Paint the request counters — including back to zero.

        Always written, never only-when-nonzero: a new crawl has to clear
        the last one's totals, or the bar reports a run that already
        finished.
        """
        requests = stats.get("requests", 0)
        failures = stats.get("failures", 0)
        self.request_label.configure(text=f"Requests: {requests:,}")
        self.failed_label.configure(text=f"Failed: {failures:,}",
                                    fg=t.RED if failures else t.FG_DIM)

    def _draw_progress(self, fraction: float):
        bar = self.progress_bar
        bar.delete("all")
        width = bar.winfo_width()
        if fraction <= 0 or width < 2:
            return
        bar.create_rectangle(0, 0, width * min(1.0, fraction), 3,
                             fill=t.ACCENT, outline="")

    # ------------------------------------------------------------------
    # files
    # ------------------------------------------------------------------
    def load_sample(self):
        self._supersede_pending_load()
        from . import demo        # pulls in the HTTP stack; not needed to open
        self.set_results(demo.sample_results(), sample=True)
        self.set_status(
            "Loaded a sample result set — invented listings, real scoring "
            "model. Press Start Scraping for live data.", t.AMBER)

    def load_results_file(self, path: Path) -> bool:
        from .. import persist
        try:
            scored = persist.load_results(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.set_status(f"Could not read {path}: {exc}", t.RED)
            return False
        self.set_results(scored, sample=False, source=Path(path))
        self.set_status(f"Loaded {len(scored):,} saved events from "
                        f"{Path(path).name}.", t.GREEN)
        return True

    def load_results_in_background(self, path: Path):
        """Read a results file on a worker thread, then show it.

        Anything that replaces the results meanwhile (a scrape, the sample
        set, Clear) supersedes the load, so a slow read never clobbers
        newer data.
        """
        from .. import persist
        path = Path(path)
        self._load_token += 1
        token = self._load_token
        if paths.is_cloud_placeholder(path):
            self.set_status(
                f"Downloading your saved results from iCloud ({path.name})… "
                "the app is usable meanwhile.", t.AMBER)
        else:
            self.set_status(f"Loading saved results from {path}…", t.FG)
        self._set_pill("Loading…", kind="ghost-dark", icon="download")

        def work():
            try:
                outcome: Any = persist.load_results(path)
            except Exception as exc:          # noqa: BLE001 - shown to user
                outcome = exc
            self._loads.put((token, path, outcome))

        self._loads_in_flight += 1
        threading.Thread(target=work, name="load-results", daemon=True).start()
        self._pump_now()

    def _supersede_pending_load(self):
        self._load_token += 1

    def _drain_loads(self):
        while True:
            try:
                token, path, outcome = self._loads.get_nowait()
            except queue.Empty:
                return
            self._loads_in_flight = max(0, self._loads_in_flight - 1)
            if not self._loads_in_flight and not self.controller.running:
                self._set_pill("Ready")
            if token != self._load_token:
                continue                      # replaced by newer results
            self._load_token += 1
            if isinstance(outcome, Exception):
                self.set_status(f"Could not read {path}: {outcome}", t.RED)
                continue
            self.set_results(outcome, sample=False, source=path)
            self.set_status(
                f"Loaded {len(outcome):,} saved events from {Path(path).name}.",
                t.GREEN)

    def _autoload_last_results(self):
        saved = scrape.default_results_path(self.output_dir)
        if saved.is_file():
            self.load_results_in_background(saved)
        else:
            self.set_status("Ready to scrape.")

    def _open_results(self):
        chosen = filedialog.askopenfilename(
            title="Open saved results",
            initialdir=str(self.output_dir),
            filetypes=[("Saved results", "*.json"), ("All files", "*.*")],
        )
        if chosen:
            self.load_results_in_background(Path(chosen))

    def _save_results_as(self):
        from .. import persist
        if not self.all_rows:
            self.set_status("Nothing to save yet.", t.AMBER)
            return
        chosen = filedialog.asksaveasfilename(
            title="Save results", defaultextension=".json",
            initialdir=str(self.output_dir), initialfile="results.json",
            filetypes=[("Saved results", "*.json")],
        )
        if not chosen:
            return
        persist.save_results([r.scored for r in self.all_rows], Path(chosen))
        self.set_status(f"Saved {len(self.all_rows):,} events to {chosen}.",
                        t.GREEN)

    def _export_all(self):
        if not self.rows:
            self.set_status("Nothing to export yet.", t.AMBER)
            return
        self.tabs.select("export")
        written = self.export_panel.export()
        if written:
            self.set_status(f"Exported {len(written)} file(s) to "
                            f"{self.export_panel.folder.get()}.", t.GREEN)

    def _choose_output_dir(self):
        chosen = filedialog.askdirectory(title="Choose the data folder",
                                         initialdir=str(self.output_dir))
        if chosen:
            self._set_output_dir(Path(chosen))
            self.set_status(f"Data folder: {chosen}")

    def _open_business_file(self):
        from .. import business
        path = business.business_path()
        if not path.is_file():
            business.save(business.load())
        open_folder(path.parent)
        self.set_status(f"Business profile: {path}. Edit it, then press "
                        "Reload profile.")

    def _reload_business(self):
        try:
            config.reload_business()
        except Exception as exc:                  # noqa: BLE001 - shown
            self.set_status(f"Could not read the business profile: {exc}", t.RED)
            return
        self._fill_business_rows()
        self._refill_from_profile()
        self._rescore_loaded()
        self.set_status(f"Business profile reloaded: {config.BUSINESS_NAME}.",
                        t.GREEN)

    def _refill_from_profile(self):
        """Show what the reloaded profile says in the Settings fields."""
        from .. import business
        now = business.sales_settings(config)
        self.sales_level.set(self.sales_level._fmt(now["estimate_level"]))
        self.best_show.set(self.best_show._fmt(now["best_show_sales"]))
        self.stock_value.set(self.stock_value._fmt(now["stock_value"]))
        if not self.pro_user.get():
            saved = self._read_pro_login()
            if saved.get("username"):
                self.pro_user.set(saved["username"])
                self.pro_password.set(saved.get("password", ""))
                self.use_pro.set(bool(saved.get("enabled", True)))

    # ------------------------------------------------------------------
    # settings persistence
    # ------------------------------------------------------------------
    def gather_filter_settings(self) -> dict:
        return {
            "keyword": self.keyword.get(),
            "location": self.location.get(),
            "location_mode": self.location_mode.get(),
            "radius": self.radius.get(),
            "country": self.country.get(),
            "state": self.state.get(),
            "states": self.multi_states.ordered(),
            "event_type": self.event_type.get(),
            "event_types": self.event_type.ordered(),
            "date_from": self.date_from.get(),
            "date_to": self.date_to.get(),
            "min_attendance": self.min_attendance.get(),
            "max_attendance": self.max_attendance.get(),
            "max_booth_fee": self.max_booth_fee.get(),
            "max_exhibitors": self.max_exhibitors.get(),
            "use_dates": self.use_dates.get(),
            "use_location": self.use_location.get(),
            "exact_match": self.exact_match.get(),
            "include_past": self.include_past.get(),
            "juried_only": self.juried_only.get(),
            "free_admission": self.free_admission.get(),
            "rank": self.rank.value,
        }

    def gather_settings(self) -> dict:
        data = {"version": __version__}
        data.update(self.gather_filter_settings())
        data.update({
            "all_pages": self.all_pages.get(),
            "delay": self.delay.get(),
            "jobs": self.jobs.get(),
            "drive_hours": self.drive_hours.get(),
            "retry_failed": self.retry_failed.get(),
            "scrape_details": self.scrape_details.get(),
            "geocode": self.geocode.get(),
            "include_contact": self.include_contact.get(),
            "include_fees": self.include_fees.get(),
            "refresh_cache": self.refresh_cache.get(),
            "columns": self.columns_button.ordered(),
            "compact": self.grid_view.row_height < 28,
            "filters_open": self._filters_open,
            "output_dir": str(self.output_dir),
            "geometry": self.winfo_geometry(),
        })
        return data

    def apply_settings(self, data: dict):
        text_fields = {
            "keyword": self.keyword, "location": self.location,
            "date_from": self.date_from, "date_to": self.date_to,
            "min_attendance": self.min_attendance,
            "max_attendance": self.max_attendance,
            "max_booth_fee": self.max_booth_fee,
            "max_exhibitors": self.max_exhibitors,
            "delay": self.delay, "jobs": self.jobs,
            "drive_hours": self.drive_hours,
        }
        for key, widget in text_fields.items():
            if isinstance(data.get(key), str):
                widget.set(data[key])
        for key in ("date_from", "date_to"):
            parsed = _parse_date(data.get(key) or "")
            if parsed:
                text_fields[key].set(parsed.strftime(DATE_FORMAT))
        self.attendance_slider.set_values(
            _parse_int(self.min_attendance.get()),
            _parse_int(self.max_attendance.get()))
        checks = {
            "use_dates": self.use_dates, "use_location": self.use_location,
            "exact_match": self.exact_match, "include_past": self.include_past,
            "juried_only": self.juried_only,
            "free_admission": self.free_admission,
            "all_pages": self.all_pages, "retry_failed": self.retry_failed,
            "scrape_details": self.scrape_details, "geocode": self.geocode,
            "include_contact": self.include_contact,
            "include_fees": self.include_fees,
            "refresh_cache": self.refresh_cache,
        }
        for key, box in checks.items():
            if key in data:
                box.set(bool(data[key]))
        if data.get("country") in places.COUNTRIES:
            self.country.set(data["country"])
            self.state.set_options(self._state_options(data["country"]),
                                   vm.ALL_STATES, notify=False)
        if isinstance(data.get("state"), str):
            self.state.set(data["state"])
        if isinstance(data.get("states"), list):
            self.multi_states.set_selected(data["states"])
        if data.get("radius") in dict(self.radius.options):
            self.radius.set(data["radius"])
        if data.get("location_mode") in self.location_pages:
            self.location_mode.set(data["location_mode"])
            for key, page in self.location_pages.items():
                page.pack_forget()
            self.location_pages[data["location_mode"]].pack(fill="x")
        if isinstance(data.get("event_types"), list):
            self.event_type.set_selected(data["event_types"])
        elif isinstance(data.get("event_type"), str):
            self.event_type.set(data["event_type"])
        labels = {c.key: c.label for c in categories.CATEGORIES}
        self.type_chips.set_items([(k, labels.get(k, k))
                                   for k in self.event_type.ordered()])
        if data.get("rank") in vm.SORT_LABELS:
            self.sort_order = data["rank"]
            self.rank.select(data["rank"], notify=False)
        columns = [k for k in data.get("columns", []) if k in vm.COLUMN_BY_KEY]
        if columns:
            self.columns_button.selected = columns
            self.grid_view.set_columns(columns)
        if "compact" in data:
            self._set_density(bool(data["compact"]))
        if data.get("filters_open") is False:
            self._open_filters(False)
        if isinstance(data.get("output_dir"), str):
            self._set_output_dir(Path(data["output_dir"]))
        if isinstance(data.get("geometry"), str):
            try:
                self.geometry(data["geometry"])
            except tk.TclError:
                pass
        self._refresh()

    def _restore_settings(self):
        path = paths.settings_file()
        if not path.is_file():
            return
        try:
            self.apply_settings(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, tk.TclError) as exc:
            self.set_status(f"Ignoring unreadable settings file: {exc}", t.AMBER)

    def _persist_settings(self):
        path = paths.settings_file()
        try:
            paths.ensure(path.parent)
            path.write_text(json.dumps(self.gather_settings(), indent=2),
                            encoding="utf-8")
        except OSError:
            pass          # never block quitting over a settings file

    def _save_settings_as(self):
        chosen = filedialog.asksaveasfilename(
            title="Save settings", defaultextension=".json",
            initialfile="fnscraper-settings.json",
            initialdir=str(self.output_dir),
            filetypes=[("Settings", "*.json")],
        )
        if not chosen:
            return
        Path(chosen).write_text(json.dumps(self.gather_settings(), indent=2),
                                encoding="utf-8")
        self.set_status(f"Settings saved to {chosen}.", t.GREEN)

    def _load_settings_from(self):
        chosen = filedialog.askopenfilename(
            title="Load settings", initialdir=str(self.output_dir),
            filetypes=[("Settings", "*.json"), ("All files", "*.*")],
        )
        if not chosen:
            return
        try:
            self.apply_settings(json.loads(Path(chosen).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            messagebox.showerror(APP_TITLE, f"Could not load settings:\n{exc}")
            return
        self.set_status(f"Settings loaded from {chosen}.", t.GREEN)

    # ------------------------------------------------------------------
    def _about(self):
        messagebox.showinfo(
            APP_TITLE,
            f"{APP_TITLE} {__version__}\n\n"
            "Finds craft, art and food shows worth booking, scores them on "
            "what they should pay after fuel, lodging and booth fees, and "
            "tracks the ones you pursue from first email to booked.\n\n"
            f"Home base: {config.HOME_NAME}\n"
            f"Business: {config.BUSINESS_NAME}\n"
            f"Data folder: {self.output_dir}",
        )

    def _project_page(self):
        webbrowser.open("https://github.com/jordolang/festivalnetwork-scraper")

    def _on_close(self):
        if self.controller.running:
            if not messagebox.askokcancel(
                    APP_TITLE, "A scrape is still running. Stop it and quit?"):
                return
            self.controller.kill()
        self._persist_settings()
        self.workspace.save_now()
        self.destroy()

    def destroy(self):
        for job in (self._refresh_job, self._pump_job, self._auto_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._refresh_job = self._pump_job = self._auto_job = None
        if self.controller.running:
            self.controller.kill(grace=0.5)
        super().destroy()


_STAGE_LABELS = {
    "login": "Signing in",
    "crawl": "Crawling listings",
    "filter": "Filtering",
    "geocode": "Locating cities",
    "detail": "Reading event pages",
    "score": "Scoring",
    "save": "Saving",
}


def _summary_dict(summary: vm.Summary) -> dict[str, float]:
    return {key: float(getattr(summary, key)) for key in (
        "count", "states", "cities", "total_booth_fee", "total_revenue",
        "total_profit", "total_attendance")}


def _same_place(a: str, b: str) -> bool:
    def norm(text: str) -> str:
        return " ".join(text.lower().replace(",", " ").split())
    return norm(a) == norm(b)


def _elide_path(path: Path, limit: int = 52) -> str:
    """Keep the tail of a long path — the end is the part that identifies it."""
    text = str(path)
    if len(text) <= limit:
        return text
    return "…" + text[-(limit - 1):]


def _parse_date(text: str) -> date | None:
    text = (text or "").strip()
    if not text:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # A day past the end of its month ("Apr 31, 2027", "2/30/2027") used to
    # parse as nothing, which silently dropped that end of the date filter.
    # Read it as the month's last day instead.
    match = re.fullmatch(r"(.*?)\b(29|30|31)\b(.*)", text)
    if match:
        head, day, tail = match.groups()
        for fmt in _DATE_FORMATS:
            try:
                first = datetime.strptime(f"{head}01{tail}", fmt).date()
            except ValueError:
                continue
            last = calendar.monthrange(first.year, first.month)[1]
            return first.replace(day=min(int(day), last))
    return None


_DATE_FORMATS = ("%b %d, %Y", "%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%d %b %Y",
                 "%b %d %Y", "%B %d, %Y")


def _parse_int(text: str) -> int | None:
    text = (text or "").strip().replace(",", "").replace("$", "")
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None
