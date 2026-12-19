"""The detail pane under the results table.

One event at a time, in the order someone actually asks questions about a
show: where and when, then what it will cost, then who to call.
"""

from __future__ import annotations

import dataclasses
import math
import tkinter as tk
import webbrowser
from datetime import date

from typing import Callable

from .. import config
from . import icons, paint, theme as t
from .controls import Button, IconButton, Surface, TabStrip, elide, text_width
from .viewmodel import Row, format_value, unit_name
from .widgets import Deck, ScrollFrame, Tooltip

BG = t.BG_PANEL
CARD = "#0b142c"

TABS = (
    ("overview", "Overview"),
    ("schedule", "Schedule"),
    ("venue", "Venue"),
    ("financials", "Financials"),
    ("fees", "Fees & Deadlines"),
    ("contact", "Contact / Promoter"),
    ("notes", "Scoring Notes"),
    ("raw", "All Fields"),
)


def _money(value, estimated: bool = False) -> str:
    text = format_value("money2", value)
    return f"~{text}" if estimated and text != "—" else text


class DetailPane(tk.Frame):
    """The selected show: a header card, tabs, and the tab's body."""

    def __init__(self, parent: tk.Misc, *,
                 is_favorite: Callable[[str], bool] | None = None,
                 in_pipeline: Callable[[str], bool] | None = None,
                 on_favorite: Callable[[Row], None] | None = None,
                 on_pipeline: Callable[[Row], None] | None = None,
                 on_email: Callable[[Row], None] | None = None,
                 on_more: Callable[[Row, tk.Misc], None] | None = None,
                 **kw):
        super().__init__(parent, bg=BG, **kw)
        self.row: Row | None = None
        self.is_favorite = is_favorite or (lambda _k: False)
        self.in_pipeline = in_pipeline or (lambda _k: False)
        self.on_favorite = on_favorite
        self.on_pipeline = on_pipeline
        self.on_email = on_email
        self.on_more = on_more

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 0))
        self.thumb = Thumbnail(head, on_heart=self._heart)
        self.thumb.pack(side="left", anchor="n")
        self._thumb_shown = True

        right = tk.Frame(head, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))
        self._right = right
        top = tk.Frame(right, bg=BG)
        top.pack(fill="x")
        titles = tk.Frame(top, bg=BG)
        titles.pack(side="left", fill="x", expand=True)
        self.title = tk.Label(titles, text="No festival selected", bg=BG,
                              fg="#ffffff", font=t.UI_BIG, anchor="w")
        self.title.pack(anchor="w", fill="x")
        self.badge = SubTitle(titles)
        self.badge.pack(anchor="w", fill="x", pady=(2, 0))

        actions = tk.Frame(top, bg=BG)
        actions.pack(side="right", anchor="n")
        self.more_button = IconButton(actions, "more", self._more, size=34)
        self.more_button.pack(side="right")
        Tooltip(self.more_button, "More actions")
        self.bookmark_button = IconButton(actions, "bookmark", self._open_listing,
                                          size=34)
        self.bookmark_button.pack(side="right", padx=(0, 8))
        Tooltip(self.bookmark_button, "Open the listing on festivalnet.com")
        self.email_button = Button(actions, "Email Promoter", self._email,
                                   icon="mail", kind="blue", height=34)
        self.email_button.pack(side="right", padx=(0, 8))
        self.pipeline_button = Button(actions, "Add to Pipeline", self._pipeline,
                                      icon="sparkle", kind="purple", height=34)
        self.pipeline_button.pack(side="right", padx=(0, 10))
        self.score_box = ScoreBox(actions)
        self.score_box.pack(side="right", padx=(0, 18))

        self.tabs = TabStrip(right, TABS, self._show, pill=False, height=36,
                             padx=13)
        self.tabs.pack(fill="x", pady=(8, 0))

        tk.Frame(self, bg=t.BORDER_SOFT, height=1).pack(fill="x", padx=14)
        self.deck = Deck(self, bg=BG)
        self.deck.pack(fill="both", expand=True, padx=6, pady=(4, 8))
        self._bodies: dict[str, ScrollFrame] = {}
        for key, _label in TABS:
            page = self.deck.page(key)
            if key == "overview":
                self.overview = OverviewCanvas(page)
                self.overview.pack(fill="both", expand=True)
                continue
            body = ScrollFrame(page, bg=BG)
            body.pack(fill="both", expand=True)
            self._bodies[key] = body
        # The overview is a canvas, not a frame of labels; give it the same
        # face as the other tabs so callers can ask what is built.
        self._bodies["overview"] = _CanvasBody(self.overview)
        self.deck.show("overview")
        self._wrapped: list[tuple[tk.Label, float, int]] = []
        self._last_width = 0
        self._built: set[str] = set()
        self.bind("<Configure>", self._on_resize)
        self.show_empty()

    def _register_wrap(self, label: tk.Label, fraction: float, inset: int = 24):
        self._wrapped.append((label, fraction, inset))
        self._apply_wrap(label, fraction, inset)

    def _wrap_registrar(self, fraction: float, inset: int = 34):
        return lambda label: self._register_wrap(label, fraction, inset)

    def _apply_wrap(self, label: tk.Label, fraction: float, inset: int):
        width = self._last_width or self.winfo_width() or 1200
        wrap = max(150, int(width * fraction) - inset)
        if int(label.cget("wraplength")) != wrap:
            label.configure(wraplength=wrap)

    def _on_resize(self, event):
        if event.widget is not self or abs(event.width - self._last_width) < 8:
            return
        self._last_width = event.width
        # A narrow window: drop the poster and tighten the tabs so all of
        # them stay reachable.
        narrow = event.width < 1000
        if narrow and self._thumb_shown:
            self._thumb_shown = False
            self.thumb.pack_forget()
        elif not narrow and not self._thumb_shown:
            self._thumb_shown = True
            self.thumb.pack(side="left", anchor="n", before=self._right)
        self.tabs.set_compact(False, 8 if event.width < 900 else 13)
        for label, fraction, inset in self._wrapped:
            self._apply_wrap(label, fraction, inset)

    # -- public --------------------------------------------------------
    def set_row(self, row: Row | None):
        self.row = row
        if row is None:
            self.show_empty()
            return
        event = row.event
        self.title.configure(text=event.name)
        where = ", ".join(x for x in (event.city, event.state) if x)
        self.badge.set(where, row.text("dates"))
        self.score_box.set(row.text("overall"))
        self.thumb.set_row(row, self.is_favorite(row.key))
        self.refresh_actions()
        for button in (self.email_button, self.pipeline_button,
                       self.bookmark_button, self.more_button):
            button.set_enabled(True)
        self._render()

    def refresh_actions(self):
        """Re-read the favourite and pipeline state of the shown row."""
        if self.row is None:
            return
        self.thumb.set_favorite(self.is_favorite(self.row.key))
        if self.in_pipeline(self.row.key):
            self.pipeline_button.configure_text("In Pipeline", icon="check")
        else:
            self.pipeline_button.configure_text("Add to Pipeline", icon="sparkle")

    def show_empty(self):
        self.title.configure(text="No festival selected")
        self.badge.set("", "pick a row above to see everything the scraper found")
        self.score_box.set("—")
        self.thumb.set_row(None, False)
        for button in (self.email_button, self.pipeline_button,
                       self.bookmark_button, self.more_button):
            button.set_enabled(False)
        self._built.clear()
        self.overview.set_row(None)
        for key, body in self._bodies.items():
            if key == "overview":
                continue
            for child in body.body.winfo_children():
                child.destroy()

    # -- actions -------------------------------------------------------
    def _heart(self):
        if self.row is not None and self.on_favorite:
            self.on_favorite(self.row)
            self.refresh_actions()

    def _pipeline(self):
        if self.row is not None and self.on_pipeline:
            self.on_pipeline(self.row)
            self.refresh_actions()

    def _email(self):
        if self.row is not None and self.on_email:
            self.on_email(self.row)
            self.refresh_actions()

    def _open_listing(self):
        if self.row is not None and self.row.event.url:
            webbrowser.open(self.row.event.url)

    def _more(self):
        if self.row is not None and self.on_more:
            self.on_more(self.row, self.more_button)

    # -- rendering -----------------------------------------------------
    def _show(self, key: str):
        if self.row is not None:
            self._build(key)
        self.deck.show(key)

    def _render(self):
        """A new row: clear every tab, then draw just the visible one."""
        self._wrapped.clear()
        self._last_width = self.winfo_width()
        self._built.clear()
        self.overview.set_row(None)
        for key, _label in TABS:
            if key == "overview":
                continue
            for child in self._bodies[key].body.winfo_children():
                child.destroy()
        self._show(self.tabs.active)

    def _build(self, key: str):
        if key in self._built:
            return
        self._built.add(key)
        if key == "overview":
            self.overview.set_row(self.row)
            return
        body = self._bodies[key].body
        getattr(self, f"_build_{key}")(body)
        self._bodies[key].bind_wheel_to(body)

    def _build_schedule(self, parent: tk.Frame):
        event = self.row.event
        days = event.running_dates()
        open_days = event.open_dates()
        weekdays = event.open_weekdays()
        names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        _fields(body, [
            ("Start", _date(event.start_date)),
            ("End", _date(event.end_date)),
            ("Published hours", event.hours_text or "—"),
            ("Calendar days", f"{len(days):,}"),
            ("Days open", f"{len(open_days):,}"),
            ("Open weekdays", ", ".join(names[d] for d in sorted(weekdays))
             if weekdays else "runs straight through"),
            ("Days you would work", f"{event.occurrence_days():,}"),
            ("Schedule read from", _SCHEDULE_SOURCE.get(
                event.schedule_source(), event.schedule_source())),
        ])
        _list_card(body, "Every open day",
                   [f"{d:%A, %B} {d.day}, {d.year}" for d in open_days] or
                   ["No dates published"], pady=(14, 0),
                   register=self._wrap_registrar(0.9))

    def _build_venue(self, parent: tk.Frame):
        event = self.row.event
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        _fields(body, [
            ("Venue", event.venue or "—"),
            ("Address", event.address or "—"),
            ("City", event.city or "—"),
            ("State", event.state or "—"),
            ("ZIP", event.zip_code or "—"),
            ("Coordinates", f"{event.lat:.4f}, {event.lon:.4f}"
             if event.lat is not None else "not geocoded"),
            ("Distance", format_value("int", event.distance_miles) + " mi"
             if event.distance_miles else "—"),
            ("Drive time", self.row.text("drive_hours")),
            ("Home base", f"{config.HOME_NAME}"),
        ])
        if event.lat is not None:
            _link(body, "Open in your map app",
                  f"https://www.openstreetmap.org/?mlat={event.lat}"
                  f"&mlon={event.lon}#map=13/{event.lat}/{event.lon}")

    def _build_financials(self, parent: tk.Frame):
        b = self.row.breakdown
        unit = unit_name()
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        columns = tk.Frame(body, bg=BG)
        columns.pack(fill="both", expand=True)
        left = tk.Frame(columns, bg=BG)
        left.pack(side="left", anchor="n", padx=(0, 40))
        right = tk.Frame(columns, bg=BG)
        right.pack(side="left", anchor="n")
        _fields(left, [
            ("Attendance used", format_value("int", b.est_attendance)
             + (" (estimated)" if b.attendance_estimated else "")),
            ("Exhibitors used", format_value("int", b.est_exhibitors)
             + (" (estimated)" if b.exhibitors_estimated else "")),
            ("Category fit", f"x{b.category_fit:.2f}"),
            ("Competition factor", f"x{b.competition_factor:.2f}"),
            ("Admission factor", f"x{b.admission_factor:.2f}"),
            ("Data-quality factor", f"x{b.quality_factor:.2f}"),
            ("Estimated buyers", f"{b.est_buyers:,.0f}"),
            (f"{unit.capitalize()}s sold", f"{b.jars_sold:,.0f}"),
        ], title="How the crowd was sized")
        _fields(right, [
            ("Crowd demand", _money(b.demand_revenue)),
            ("Gross revenue (realistic)", _money(b.gross_revenue)),
            ("Cost of goods", _money(b.cogs)),
            ("Booth fee", _money(b.booth_fee, b.booth_fee_estimated)),
            ("Fuel", _money(b.fuel_cost)),
            ("Lodging", _money(b.lodging_cost)),
            ("Meals", _money(b.meals_cost)),
            ("Total out of pocket", _money(b.total_cost)),
            ("Estimated profit", _money(b.est_profit)),
            ("Return per dollar", f"{b.roi:,.2f}"),
            (f"Cost per {unit}", _money(b.cost_per_jar)),
            ("Ranking score", f"{b.score:,.0f}"),
        ], title="What it pays")

    def _build_fees(self, parent: tk.Frame):
        event, b = self.row.event, self.row.breakdown
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        _fields(body, [
            ("Booth fee used", _money(b.booth_fee, b.booth_fee_estimated)),
            ("Source", "estimated from attendance tier"
             if b.booth_fee_estimated else "read from the listing"),
            ("Exhibitor fee", _money(event.exhib_fee)),
            ("Food-booth fee", _money(event.food_fee)),
            ("Fee as listed", event.booth_fee_text or "—"),
            ("Application deadline", self.row.get("deadline")),
            ("Exhibit deadline", event.exhibit_deadline or "—"),
            ("Food deadline", event.food_deadline or "—"),
            ("Deadlines (raw)", event.deadlines or "—"),
        ])
        _textbox(body, "How to apply", register=self._wrap_registrar(0.9),
                 text=event.application_info or
                 "The listing did not say how to apply. A FestivalNet Pro "
                 "login usually exposes this field.")
        if not event.pro_data:
            _note(body, "Signed out of FestivalNet Pro, so fees come from the "
                        "attendance-tier estimate rather than the promoter.")

    def _build_contact(self, parent: tk.Frame):
        event = self.row.event
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        _fields(body, [
            ("Promoter", event.promoter or "—"),
            ("Contact", event.contact_name or "—"),
            ("Email", event.contact_email or "—"),
            ("Phone", event.contact_phone or "—"),
        ])
        if event.promoter_website:
            _link(body, event.promoter_website, event.promoter_website)
        _link(body, "FestivalNet listing", event.url)
        if not any((event.contact_name, event.contact_email, event.contact_phone)):
            _note(body, "No contact details were collected. They live behind "
                        "FestivalNet's Pro login, and the rail's "
                        "“Scrape contact information” switch can "
                        "drop them on purpose.")

    def _build_notes(self, parent: tk.Frame):
        b, event = self.row.breakdown, self.row.event
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        notes = list(b.notes)
        if event.unconfirmed_date:
            notes.append("dates are flagged unconfirmed on the listing")
        if event.stale_listing:
            notes.append("the listing looks stale")
        _list_card(body, "What the model had to assume",
                   notes or ["Nothing was assumed — every input came from "
                             "the listing."],
                   register=self._wrap_registrar(0.9))
        _textbox(body, "How the score is built",
                 register=self._wrap_registrar(0.9),
                 text="score = profit x sqrt(return per dollar).\n"
                 "Profit rewards big shows; the square root of return "
                 "tilts the ranking toward shows that pay back the most "
                 "per dollar risked. A show that loses money scores "
                 "negative and sinks.")

    def _build_raw(self, parent: tk.Frame):
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        pairs = []
        for field in dataclasses.fields(self.row.event):
            value = getattr(self.row.event, field.name)
            pairs.append((field.name, _plain(value)))
        _fields(body, pairs, title="Event", columns=2)
        pairs = []
        for field in dataclasses.fields(self.row.breakdown):
            value = getattr(self.row.breakdown, field.name)
            pairs.append((field.name, _plain(value)))
        _fields(body, pairs, title="Score breakdown", columns=2,
                pady=(16, 0))


_SCHEDULE_SOURCE = {
    "hours": "the listing's published hours",
    "text": "the name/description, not the hours",
    "assumed": "assumed Fri-Sun (nothing published)",
    "continuous": "runs straight through",
}


def _plain(value) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, list):
        return "; ".join(str(v) for v in value) or "—"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return f"{value:,.2f}"
    return str(value)


def _date(value: date | None) -> str:
    return f"{value:%A, %B} {value.day}, {value.year}" if value else "—"


def _fields(parent: tk.Misc, pairs, *, title: str | None = None,
            columns: int = 1, pady=(0, 0)) -> tk.Frame:
    holder = tk.Frame(parent, bg=BG)
    holder.pack(fill="x", anchor="nw", pady=pady)
    if title:
        tk.Label(holder, text=title, bg=BG, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD, anchor="w").pack(anchor="w", pady=(0, 6))
    grid = tk.Frame(holder, bg=BG)
    grid.pack(fill="x", anchor="nw")
    per_column = -(-len(pairs) // columns)
    for index, (label, value) in enumerate(pairs):
        column = index // per_column if columns > 1 else 0
        line = index % per_column if columns > 1 else index
        tk.Label(grid, text=label, bg=BG, fg=t.FG_MUTED, font=t.UI_SMALL,
                 anchor="w").grid(row=line, column=column * 2, sticky="w",
                                  padx=(0, 12), pady=1)
        tk.Label(grid, text=value, bg=BG, fg=t.FG, font=t.UI_SMALL,
                 anchor="w", justify="left", wraplength=210).grid(
            row=line, column=column * 2 + 1, sticky="w", padx=(0, 28), pady=1)
    return holder


def _textbox(parent: tk.Misc, title: str, text: str, register=None) -> tk.Frame:
    holder = tk.Frame(parent, bg=BG)
    holder.pack(fill="x", anchor="nw", pady=(0, 12))
    tk.Label(holder, text=title, bg=BG, fg=t.FG_DIM, font=t.UI_TINY_BOLD,
             anchor="w").pack(anchor="w", pady=(0, 5))
    box = tk.Frame(holder, bg=CARD, highlightthickness=1,
                   highlightbackground=t.BORDER)
    box.pack(fill="x")
    label = tk.Label(box, text=text, bg=CARD, fg=t.FG, font=t.UI_SMALL,
                     anchor="nw", justify="left", wraplength=260)
    label.pack(fill="x", padx=10, pady=8)
    if register:
        register(label)
    return holder


def _list_card(parent: tk.Misc, title: str, items, pady=(0, 12),
               register=None) -> tk.Frame:
    holder = tk.Frame(parent, bg=BG)
    holder.pack(fill="x", anchor="nw", pady=pady)
    tk.Label(holder, text=title, bg=BG, fg=t.FG_DIM, font=t.UI_TINY_BOLD,
             anchor="w").pack(anchor="w", pady=(0, 5))
    box = tk.Frame(holder, bg=CARD, highlightthickness=1,
                   highlightbackground=t.BORDER)
    box.pack(fill="x")
    inner = tk.Frame(box, bg=CARD)
    inner.pack(fill="x", padx=10, pady=8)
    for item in items:
        line = tk.Frame(inner, bg=CARD)
        line.pack(fill="x", pady=1)
        tk.Label(line, text="•", bg=CARD, fg=t.ACCENT_TEXT,
                 font=t.UI_SMALL).pack(side="left", padx=(0, 6), anchor="n")
        text = tk.Label(line, text=item, bg=CARD, fg=t.FG,
                        font=t.UI_SMALL, anchor="w", justify="left",
                        wraplength=240)
        text.pack(side="left", fill="x", expand=True)
        if register:
            register(text)
    return holder


def _link(parent: tk.Misc, text: str, url: str) -> tk.Label:
    label = tk.Label(parent, text=text, bg=BG, fg=t.ACCENT_TEXT,
                     font=t.UI_SMALL, cursor="hand2", anchor="w")
    label.pack(anchor="w", pady=(8, 0))
    label.bind("<Button-1>", lambda _e: webbrowser.open(url))
    label.bind("<Enter>", lambda _e: label.configure(
        font=(t.UI_SMALL[0], t.UI_SMALL[1], "underline")))
    label.bind("<Leave>", lambda _e: label.configure(font=t.UI_SMALL))
    return label


def _note(parent: tk.Misc, text: str) -> tk.Label:
    label = tk.Label(parent, text=text, bg=BG, fg=t.FG_DIM, font=t.UI_SMALL,
                     anchor="w", justify="left", wraplength=520)
    label.pack(anchor="w", pady=(12, 0))
    return label


CARD = "#0b142c"


class _CanvasBody:
    """Lets the overview canvas stand where the other tabs' ScrollFrames do."""

    def __init__(self, canvas: tk.Canvas):
        self.body = canvas
        self.canvas = canvas

    def bind_wheel_to(self, _widget):
        pass


class SubTitle(Surface):
    """"📍 Steubenville, OH  •  Dec 5 – 27, 2026" under the title."""

    def __init__(self, parent: tk.Misc, **kw):
        super().__init__(parent, height=22, **kw)
        self.where = ""
        self.when = ""

    def set(self, where: str, when: str):
        self.where, self.when = where, when
        self.paint()

    def paint(self):
        self.delete("all")
        x = 0
        cy = self.h / 2
        if self.where:
            icons.draw(self, "pin", x, cy - 8, 16, t.AMBER, 1.6)
            x += 22
            self.create_text(x, cy, text=self.where, fill=t.FG_HEADING,
                             font=t.UI, anchor="w")
            x += text_width(t.UI, self.where) + 12
            self.create_text(x, cy, text="•", fill=t.FG_DIM, font=t.UI,
                             anchor="w")
            x += 16
        self.create_text(x, cy, text=self.when, fill=t.FG_HEADING if self.where
                         else t.FG_DIM, font=t.UI, anchor="w")

    # Tests and older callers read the sub-title like a label.
    def cget(self, key):
        if key == "text":
            return f"{self.where} · {self.when}" if self.where else self.when
        return super().cget(key)


class ScoreBox(Surface):
    """The green "Overall Score 95.6" box."""

    def __init__(self, parent: tk.Misc, **kw):
        super().__init__(parent, width=96, height=54, **kw)
        self.value = "—"

    def set(self, value: str):
        if value != self.value:
            self.value = value
            self.paint()

    def paint(self):
        self.delete("all")
        w, h = self.w, self.h
        paint.place(self, 0, 0, w, h, 8, ("#0b3a2a", "#08261f"),
                    border="#2fd67b")
        self.create_text(w / 2, 13, text="Overall Score", fill="#c8f7dc",
                         font=t.UI_TINY)
        self.create_text(w / 2, 34, text=self.value, fill=t.GREEN,
                         font=t.UI_SCORE)


class Thumbnail(Surface):
    """A drawn poster for the show: there are no photos to show.

    Night sky, string lights and a tent or a tree, tinted by the event
    type and varied per show so neighbouring rows don't look identical.
    """

    W, H = 168, 88

    def __init__(self, parent: tk.Misc, on_heart=None, **kw):
        super().__init__(parent, width=self.W, height=self.H, **kw)
        self.row: Row | None = None
        self.favorite = False
        self.on_heart = on_heart
        self.bind("<Button-1>", self._click)

    def set_row(self, row: Row | None, favorite: bool):
        self.row = row
        self.favorite = favorite
        self.paint()

    def set_favorite(self, favorite: bool):
        if favorite != self.favorite:
            self.favorite = favorite
            self.paint()

    def _click(self, event):
        if self.row is not None and event.x > self.W - 34 and event.y < 34:
            if self.on_heart:
                self.on_heart()

    def paint(self):
        self.delete("all")
        w, h = self.W, self.H
        if self.row is None:
            paint.place(self, 0, 0, w, h, 10, ("#111a38", "#0b1228"),
                        border=t.BORDER)
            icons.draw(self, "festival", w / 2 - 18, h / 2 - 18, 36,
                       t.FG_DIM, 1.6)
            return
        key = (self.row.get("category_key") or "") + " " + \
            (self.row.get("category") or "")
        seed = sum(ord(c) for c in self.row.key) % 97
        holiday = "holiday" in key.lower() or "christmas" in \
            self.row.event.name.lower()
        sky = ("#1b2b6b", "#0a1030") if holiday else \
            (paint.mix("#3a1f6e", "#123a6e", (seed % 10) / 10), "#0b0f26")
        paint.place(self, 0, 0, w, h, 10, sky, border="#3a4a8a", vertical=True)
        # string lights
        import random
        rnd = random.Random(seed)
        lights = ("#ffd166", "#ff6b9a", "#7bd3ff", "#9dff8a", "#ffb057")
        for i in range(14):
            x = 8 + i * (w - 16) / 13
            y = 14 + 6 * math.sin(i / 13 * math.pi) + rnd.uniform(-1, 1)
            color = lights[i % len(lights)]
            self.create_oval(x - 1.8, y - 1.8, x + 1.8, y + 1.8, fill=color,
                             outline="")
        ground = h - 18
        self.create_rectangle(2, ground, w - 2, h - 3, fill="#0d1838",
                              outline="")
        if holiday:
            # a lit tree
            cx = w / 2 + rnd.uniform(-10, 10)
            self.create_polygon(cx, 22, cx - 22, ground, cx + 22, ground,
                                fill="#1f7a4a", outline="")
            self.create_polygon(cx, 30, cx - 16, ground - 14, cx + 16,
                                ground - 14, fill="#2aa063", outline="")
            for i in range(16):
                yy = rnd.uniform(30, ground - 4)
                span = (yy - 22) / (ground - 22) * 20
                xx = cx + rnd.uniform(-span, span)
                self.create_oval(xx - 1.5, yy - 1.5, xx + 1.5, yy + 1.5,
                                 fill=lights[i % len(lights)], outline="")
            self.create_text(cx, 20, text="★", fill="#ffd166", font=t.UI_BOLD)
        # market tents either side
        for base, tint in ((14, "#c2415f"), (w - 64, "#3b6df6")):
            self.create_polygon(base, ground, base + 25, ground - 24, base + 50,
                                ground, fill=tint, outline="")
            self.create_rectangle(base + 4, ground - 2, base + 46, ground + 8,
                                  fill=paint.mix(tint, "#000000", 0.35),
                                  outline="")
        # heart
        hx, hy = w - 30, 6
        self.create_image(hx, hy, anchor="nw", image=paint.rounded(
            self, 24, 24, 12, "#0a1226", border="#ffffff", fill_alpha=0.55))
        icons.draw(self, "heart-filled" if self.favorite else "heart",
                   hx + 5, hy + 5, 14,
                   "#ff5d8a" if self.favorite else "#ffffff", 1.5)


FIELD_ICONS = (
    ("Location", "pin", "#a78bfa"),
    ("Dates", "calendar", "#5aa8ff"),
    ("Event Type", "ticket", "#ff9a5a"),
    ("Attendance", "people", "#c77dff"),
    ("Exhibitors", "building", "#8f7dff"),
    ("Admission", "ticket", "#ffd166"),
    ("Juried", "scale", "#7fb2ff"),
    ("Drive Time", "car", "#7fb2ff"),
)

MONEY_ICONS = ("ticket", "car", "dollar", "trending", "store")


class OverviewCanvas(Surface):
    """The Overview tab, drawn in one canvas: facts, description, show
    days and the money.  Labels would cost ~40 widgets per click."""

    def __init__(self, parent: tk.Misc, **kw):
        super().__init__(parent, bg=BG, **kw)
        self.row: Row | None = None

    def set_row(self, row: Row | None):
        self.row = row
        self.paint()

    def winfo_children(self):              # "is anything built?"
        return [self] if self.row is not None else []

    def paint(self):
        self.delete("all")
        row = self.row
        if row is None:
            return
        w, h = self.w, self.h
        event, b = row.event, row.breakdown
        pad = 12
        fractions = (0.25, 0.33, 0.16, 0.26)
        xs = [pad]
        for f in fractions[:-1]:
            xs.append(xs[-1] + (w - 2 * pad) * f)
        widths = [(w - 2 * pad) * f for f in fractions]
        top = 10
        bottom = h - 6

        # 1. the facts
        x0 = xs[0]
        values = (
            ", ".join(v for v in (event.city, event.state) if v) or "—",
            row.text("dates"),
            row.get("category") or "—",
            row.text("attendance"),
            row.text("exhibitors"),
            event.admission or "—",
            event.juried or "—",
            _drive_text(row),
        )
        step = min(22, max(17, (bottom - top - 4) / len(values)))
        label_x = x0 + 26
        value_x = x0 + max(110, widths[0] * 0.48)
        for i, ((label, icon, color), value) in enumerate(zip(FIELD_ICONS, values)):
            y = top + 9 + i * step
            icons.draw(self, icon, x0 + 2, y - 8, 16, color, 1.5)
            self.create_text(label_x, y, text=label, fill=t.FG_MUTED,
                             font=t.UI_SMALL, anchor="w")
            self.create_text(value_x, y, anchor="w", fill=t.FG,
                             font=t.UI_SMALL,
                             text=elide(t.UI_SMALL, str(value),
                                        x0 + widths[0] - value_x - 8))
        self.create_line(xs[1] - 6, top, xs[1] - 6, bottom, fill=t.BORDER_SOFT)

        # 2. description
        x1 = xs[1] + 8
        box_w = widths[1] - 20
        self.create_text(x1, top + 8, text="Description", fill=t.FG,
                         font=t.UI_SMALL_BOLD, anchor="w")
        paint.place(self, x1, top + 22, int(box_w), int(bottom - top - 22), 8,
                    CARD, border=t.BORDER)
        text = (event.description or "This listing published no description.").strip()
        notes = list(b.notes)
        if event.unconfirmed_date:
            notes.append("dates are marked unconfirmed")
        if event.stale_listing:
            notes.append("the listing looks stale — verify it is running")
        self._wrapped_text(x1 + 12, top + 32, box_w - 24, bottom - 10, text,
                           notes)

        # 3. show days
        x2 = xs[2] + 4
        icons.draw(self, "calendar", x2, top + 1, 15, "#c77dff", 1.5)
        self.create_text(x2 + 22, top + 8, text="Show Days", fill=t.FG,
                         font=t.UI_SMALL_BOLD, anchor="w")
        paint.place(self, x2, top + 22, int(widths[2] - 14),
                    int(bottom - top - 22), 8, CARD, border=t.BORDER)
        days = event.open_dates()
        lines = [f"{d:%a %b} {d.day}" for d in days]
        room = int((bottom - top - 34) // 21)
        if len(lines) > room:
            lines = lines[:max(0, room - 1)] + [f"+{len(days) - room + 1} more"]
        if not lines:
            lines = ["Dates not published"]
        for i, line in enumerate(lines):
            y = top + 38 + i * 21
            self.create_oval(x2 + 14, y - 2.5, x2 + 19, y + 2.5, fill=t.FG_MUTED,
                             outline="")
            self.create_text(x2 + 30, y, text=line, fill=t.FG, font=t.UI_SMALL,
                             anchor="w")

        # 4. money at a glance
        x3 = xs[3] + 2
        mw = w - pad - x3
        icons.draw(self, "dollar", x3, top + 1, 15, t.GREEN, 1.5)
        self.create_text(x3 + 22, top + 8, text="Money at a Glance", fill=t.FG,
                         font=t.UI_SMALL_BOLD, anchor="w")
        paint.place(self, x3, top + 22, int(mw), int(bottom - top - 22), 8,
                    CARD, border=t.BORDER)
        travel = b.total_cost - b.booth_fee
        items = (
            ("Booth Fee:", _money(b.booth_fee, b.booth_fee_estimated)),
            ("Travel + Lodging:", _money(travel)),
            ("Out of Pocket:", _money(b.total_cost)),
            ("Gross Revenue:", _money(b.gross_revenue)),
            ("Cost of Goods:", _money(b.cogs)),
        )
        colors = ("#ffb057", "#ff9a5a", "#ffd166", "#2fd67b", "#4fe3c1")
        avail = bottom - top - 22 - 36
        mstep = min(24, max(18, avail / len(items)))
        for i, ((label, value), icon, color) in enumerate(
                zip(items, MONEY_ICONS, colors)):
            y = top + 38 + i * mstep
            icons.draw(self, icon, x3 + 12, y - 8, 16, color, 1.5)
            self.create_text(x3 + 36, y, text=label, fill=t.FG, font=t.UI_SMALL,
                             anchor="w")
            self.create_text(x3 + 36 + text_width(t.UI_SMALL, label) + 8, y,
                             text=value, fill=t.FG, font=t.UI_SMALL_BOLD,
                             anchor="w")
        py = top + 38 + len(items) * mstep - 6
        ph = min(30, bottom - py - 4)
        if ph > 16:
            paint.place(self, x3 + 6, py, int(mw - 12), int(ph), 6,
                        ("#0b3a2a", "#0a2a26"), border="#1f6b47")
            profit = b.est_profit
            color = t.GREEN if profit >= 0 else t.RED
            icons.draw(self, "dollar", x3 + 14, py + ph / 2 - 8, 16, color, 1.6)
            self.create_text(x3 + 38, py + ph / 2, text="Profit:", fill=t.FG,
                             font=t.UI_BOLD, anchor="w")
            self.create_text(x3 + 38 + text_width(t.UI_BOLD, "Profit:") + 10,
                             py + ph / 2, text=_money(profit), fill=color,
                             font=t.UI_HEAD, anchor="w")

    def _wrapped_text(self, x, y, width, bottom, text, notes):
        item = self.create_text(x, y, text=text, fill=t.FG_HEADING,
                                font=t.UI_SMALL, anchor="nw", width=width)
        box = self.bbox(item)
        if box and box[3] > bottom:
            # Too long: trim to whole lines that fit and add an ellipsis.
            words = text.split()
            low, high = 0, len(words)
            while low < high:
                mid = (low + high + 1) // 2
                self.itemconfigure(item, text=" ".join(words[:mid]) + "…")
                bb = self.bbox(item)
                if bb and bb[3] <= bottom:
                    low = mid
                else:
                    high = mid - 1
            self.itemconfigure(item, text=" ".join(words[:low]) + "…")
            return
        if notes and box:
            note_y = box[3] + 8
            note = self.create_text(x, note_y, anchor="nw", width=width,
                                    fill=t.FG_DIM, font=t.UI_TINY,
                                    text="Note: " + "; ".join(notes))
            nb = self.bbox(note)
            if nb and nb[3] > bottom:
                self.delete(note)


def _drive_text(row: Row) -> str:
    hours = row.event.drive_hours
    miles = row.event.distance_miles
    if hours is None:
        return "—"
    if miles:
        return f"{hours:.1f} h (~{miles:,.0f} mi)"
    return f"{hours:.1f} h"
