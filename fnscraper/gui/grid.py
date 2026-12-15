"""The results table.

Drawn on a canvas rather than built from ``ttk.Treeview``: a Treeview can't
put a pill in one cell or colour a single value, and its native macOS
styling ignores background colours entirely.

Only the rows in view are drawn.  The canvas's scroll region covers every
row, and each scroll, resize or hover repaints the twenty-odd rows on
screen — so a 2,000-show result set scrolls as smoothly as a 20-show one,
where drawing every row used to cost a quarter of a second per refresh.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Sequence

from . import icons, paint, theme as t
from .controls import draw_checkbox
from .viewmodel import COLUMN_BY_KEY, Row, column_title
from .widgets import bind_wheel

ROW_HEIGHT = 28
COMPACT_ROW_HEIGHT = 24
MEASURE_CACHE_LIMIT = 20_000
HEADER_HEIGHT = 34
CELL_PAD = 9
CHECK_WIDTH = 38
STAR_WIDTH = 38

PILL_COLUMNS = ("overall", "profit_index")
# How narrow a text column may get before the table scrolls sideways
# instead: a festival name cut to six letters is no use to anyone.
TEXT_FLOORS = {"name": 140, "city": 76, "dates": 104, "category": 70,
               "venue": 110, "promoter": 110, "url": 140}
SCORE_PILL = (50, 20)
POTENTIAL_PILL = (44, 20)


class DataGrid(tk.Frame):
    """A sortable, scrollable table of :class:`Row` with one selected row,
    a column of checkboxes and a column of stars."""

    def __init__(self, parent: tk.Misc, columns: Sequence[str], *,
                 on_select: Callable[[Row | None], None] | None = None,
                 on_activate: Callable[[Row], None] | None = None,
                 on_sort: Callable[[str, bool], None] | None = None,
                 on_star: Callable[[Row], None] | None = None,
                 is_starred: Callable[[str], bool] | None = None,
                 on_check: Callable[[set[str]], None] | None = None,
                 empty_text: str = "No results yet.", checks: bool = True,
                 stars: bool = True, bg: str = t.BG_PANEL, **kw):
        super().__init__(parent, bg=bg, **kw)
        self.columns = list(columns)
        self.rows: list[Row] = []
        self.on_select = on_select
        self.on_activate = on_activate
        self.on_sort = on_sort
        self.on_star = on_star
        self.is_starred = is_starred or (lambda _key: False)
        self.on_check = on_check
        self.empty_text = empty_text
        self.show_checks = checks
        self.show_stars = stars
        self.sort_column: str | None = None
        self.sort_descending = True
        self.selected_key: str | None = None
        self.checked: set[str] = set()
        self.row_height = ROW_HEIGHT
        self._bg = bg
        self._hover_index: int | None = None
        self._widths: list[float] = []
        self._draw_job: str | None = None
        self._layout_width = 0

        self.header = tk.Canvas(self, bg=t.BG_HEADER, highlightthickness=0,
                                bd=0, height=HEADER_HEIGHT, takefocus=0)
        self.header.pack(fill="x", side="top")
        body = tk.Frame(self, bg=bg)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, bg=bg, highlightthickness=0, bd=0,
                                takefocus=1)
        self.vbar = t.scrollbar(body, "vertical", command=self._yview)
        self.canvas.configure(yscrollcommand=self._on_yscroll)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.hbar = t.scrollbar(self, "horizontal", command=self._xview)
        self.canvas.configure(xscrollcommand=self._on_xscroll)

        self._body_font = None
        self._bold_font = None
        self._widths_cache: dict[tuple[int, str], float] = {}
        self._hbar_shown = False
        self._vbar_shown = False

        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda _e: self._set_hover(None))
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        self.canvas.bind("<Up>", lambda _e: self._step(-1))
        self.canvas.bind("<Down>", lambda _e: self._step(1))
        self.canvas.bind("<Return>", lambda _e: self._activate_selected())
        self.header.bind("<Button-1>", self._on_header_click)
        self.header.bind("<Motion>", self._on_header_motion)
        bind_wheel(self.canvas, lambda step: self._yview("scroll", step, "units"))

    # -- fonts ---------------------------------------------------------
    def _fonts(self):
        if self._body_font is None:
            self._body_font = tkfont.Font(font=t.UI_SMALL)
            self._bold_font = tkfont.Font(font=t.UI_SMALL_BOLD)
        return self._body_font, self._bold_font

    def _measure(self, font, text: str) -> float:
        key = (id(font), text)
        width = self._widths_cache.get(key)
        if width is None:
            if len(self._widths_cache) >= MEASURE_CACHE_LIMIT:
                self._widths_cache.clear()
            width = self._widths_cache[key] = font.measure(text)
        return width

    # -- data ----------------------------------------------------------
    def set_columns(self, columns: Sequence[str]):
        self.columns = list(columns)
        self.redraw()

    def set_density(self, compact: bool):
        self.row_height = COMPACT_ROW_HEIGHT if compact else ROW_HEIGHT
        self.redraw()

    def set_rows(self, rows: Sequence[Row], keep_selection: bool = True,
                 keep_scroll: bool = False):
        self.rows = list(rows)
        if not keep_selection or not any(r.key == self.selected_key for r in self.rows):
            self.selected_key = None
        keys = {r.key for r in self.rows}
        self.checked &= keys
        if not keep_scroll:
            self.canvas.yview_moveto(0)
        self.redraw()

    def selected_row(self) -> Row | None:
        for row in self.rows:
            if row.key == self.selected_key:
                return row
        return None

    def checked_rows(self) -> list[Row]:
        return [r for r in self.rows if r.key in self.checked]

    def select_key(self, key: str | None, notify: bool = True):
        self.selected_key = key
        self._paint_backgrounds()
        if notify and self.on_select:
            self.on_select(self.selected_row())

    def scroll_to_key(self, key: str):
        index = next((i for i, r in enumerate(self.rows) if r.key == key), None)
        if index is None:
            return
        total = max(1, len(self.rows) * self.row_height)
        top = index * self.row_height
        first, last = self.canvas.yview()
        if not (first * total <= top <= last * total - self.row_height):
            self.canvas.yview_moveto(max(0, (top - self.row_height * 2) / total))
            self._schedule_draw()

    # -- scrolling -----------------------------------------------------
    def _yview(self, *args):
        self.canvas.yview(*args)
        self._schedule_draw()

    def _xview(self, *args):
        self.canvas.xview(*args)
        self.header.xview(*args)

    def _on_xscroll(self, first: str, last: str):
        wanted = not (float(first) <= 0.0 and float(last) >= 1.0)
        if wanted != self._hbar_shown:
            self._hbar_shown = wanted
            if wanted:
                self.hbar.pack(fill="x", side="bottom")
            else:
                self.hbar.pack_forget()
        self.hbar.set(first, last)
        self.header.xview_moveto(float(first))

    def _on_yscroll(self, first: str, last: str):
        wanted = not (float(first) <= 0.0 and float(last) >= 1.0)
        if wanted != self._vbar_shown:
            self._vbar_shown = wanted
            if wanted:
                self.vbar.pack(side="right", fill="y")
            else:
                self.vbar.pack_forget()
        self.vbar.set(first, last)

    # -- layout --------------------------------------------------------
    def _fixed(self) -> float:
        return (CHECK_WIDTH if self.show_checks else 0) + \
            (STAR_WIDTH if self.show_stars else 0)

    def _min_width(self, key: str) -> float:
        body, bold = self._fonts()
        longest = self._measure(bold, column_title(key)) + \
            (12 if key in (self.sort_column, "overall") else 0)
        longest = max(longest, TEXT_FLOORS.get(key, 0))
        if key in PILL_COLUMNS:
            longest = max(longest, SCORE_PILL[0])
        elif COLUMN_BY_KEY[key].numeric and self.rows:
            longest = max(longest, max(self._measure(body, row.text(key))
                                       for row in self.rows[:400]))
        return longest + 2 * CELL_PAD + 6

    def _layout(self) -> list[float]:
        specs = [COLUMN_BY_KEY[key] for key in self.columns]
        widths = [float(spec.width) for spec in specs]
        available = self.canvas.winfo_width() - 1 - self._fixed()
        if available <= 40:
            return widths
        total = sum(widths)
        if total < available:
            stretchy = [i for i, spec in enumerate(specs) if spec.key == "name"] or \
                [i for i, spec in enumerate(specs) if not spec.numeric] or \
                list(range(len(widths)))
            # The name gets most of the slack; the rest spread evenly.
            slack = available - total
            if len(specs) > 1:
                for i in range(len(widths)):
                    widths[i] += slack * 0.35 / len(widths)
                slack *= 0.65
            for i in stretchy:
                widths[i] += slack / len(stretchy)
            return widths
        minimums = [self._min_width(key) for key in self.columns]
        if sum(minimums) >= available:
            return minimums
        deficit = total - available
        for numeric_pass in (True, False):
            slack = sum(max(0.0, width - minimum)
                        for width, minimum, spec in zip(widths, minimums, specs)
                        if spec.numeric is numeric_pass)
            if slack <= 0:
                continue
            take = min(deficit, slack)
            for i, spec in enumerate(specs):
                if spec.numeric is numeric_pass:
                    widths[i] -= max(0.0, widths[i] - minimums[i]) * take / slack
            deficit -= take
            if deficit <= 0.5:
                break
        return widths

    def _elide(self, text: str, font, width: float) -> str:
        if self._measure(font, text) <= width:
            return text
        ellipsis = "…"
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if self._measure(font, text[:middle] + ellipsis) <= width:
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip() + ellipsis

    # -- painting ------------------------------------------------------
    def redraw(self):
        """Re-lay the columns, redraw the header and the rows in view."""
        self._widths = self._layout()
        total_width = sum(self._widths) + self._fixed()
        self._paint_header(total_width)
        height = max(1, len(self.rows) * self.row_height)
        wide = max(total_width, self.canvas.winfo_width())
        self.canvas.configure(scrollregion=(0, 0, total_width,
                                            height if self.rows else 120))
        self._layout_width = wide
        self._draw_visible()

    def _schedule_draw(self):
        if self._draw_job is None:
            self._draw_job = self.after_idle(self._run_draw)

    def _run_draw(self):
        self._draw_job = None
        try:
            self._draw_visible()
        except tk.TclError:
            pass

    def destroy(self):
        if self._draw_job is not None:
            try:
                self.after_cancel(self._draw_job)
            except tk.TclError:
                pass
            self._draw_job = None
        super().destroy()

    def _paint_header(self, total_width: float):
        body_font, bold_font = self._fonts()
        h = self.header
        h.delete("all")
        width = max(total_width, h.winfo_width())
        h.create_rectangle(0, 0, width, HEADER_HEIGHT, fill=t.BG_HEADER,
                           outline="")
        x = 0.0
        if self.show_checks:
            every = bool(self.rows) and len(self.checked) == len(self.rows)
            some = bool(self.checked) and not every
            draw_checkbox(h, x + 13, HEADER_HEIGHT / 2 - 8, every, partial=some)
            x += CHECK_WIDTH
        for key, col_width in zip(self.columns, self._widths):
            spec = COLUMN_BY_KEY[key]
            anchor, tx = _anchor_for(spec.anchor, x, col_width)
            title = column_title(key)
            arrow = 12 if key in (self.sort_column, "overall") else 0
            label = self._elide(title, bold_font,
                                col_width - 2 * CELL_PAD - arrow)
            h.create_text(tx, HEADER_HEIGHT / 2, text=label, fill=t.FG_HEADING,
                          font=bold_font, anchor=anchor)
            if key == self.sort_column or key == "overall":
                tw = self._measure(bold_font, label)
                if anchor == "w":
                    ax = tx + tw + 5
                elif anchor == "center":
                    ax = tx + tw / 2 + 5
                else:
                    ax = tx + 3
                ax = min(ax, x + col_width - 11)
                color = t.ACCENT_TEXT if key == self.sort_column else t.FG_MUTED
                if key == self.sort_column:
                    cy = HEADER_HEIGHT / 2
                    points = ([ax, cy - 2, ax + 7, cy - 2, ax + 3.5, cy + 3]
                              if self.sort_descending else
                              [ax, cy + 2, ax + 7, cy + 2, ax + 3.5, cy - 3])
                    h.create_polygon(points, fill=color, outline="")
                else:
                    icons.draw(h, "sort", ax - 1, HEADER_HEIGHT / 2 - 5, 10,
                               color, 1.0)
            x += col_width
        if self.show_stars:
            icons.draw(h, "star", x + STAR_WIDTH / 2 - 8, HEADER_HEIGHT / 2 - 8,
                       16, t.FG_MUTED, 1.4)
        h.create_line(0, HEADER_HEIGHT - 1, width, HEADER_HEIGHT - 1,
                      fill=t.BORDER)
        h.configure(scrollregion=(0, 0, total_width, HEADER_HEIGHT))

    def _visible_range(self) -> tuple[int, int]:
        if not self.rows:
            return 0, 0
        total = len(self.rows) * self.row_height
        first, last = self.canvas.yview()
        top = int(first * total // self.row_height)
        bottom = int(last * total // self.row_height) + 2
        view = max(1, self.canvas.winfo_height() // self.row_height + 2)
        bottom = max(bottom, top + view)
        return max(0, top - 1), min(len(self.rows), bottom)

    def _draw_visible(self):
        c = self.canvas
        c.delete("all")
        if not self.rows:
            c.create_text(max(self._layout_width, c.winfo_width()) / 2, 60,
                          text=self.empty_text, fill=t.FG_DIM, font=t.UI_SMALL)
            return
        start, stop = self._visible_range()
        for index in range(start, stop):
            self._draw_row(index)

    def _draw_row(self, index: int):
        c = self.canvas
        body_font, bold_font = self._fonts()
        row = self.rows[index]
        rh = self.row_height
        top = index * rh
        wide = self._layout_width
        tag = f"r{index}"
        selected = row.key == self.selected_key
        if selected:
            paint.place(c, 1, top + 1, paint.snap(wide - 2, 8), rh - 2, 5,
                        ("#4a2fc4", "#2a1d78"), border="#8b74ff", tags=tag)
        else:
            fill = t.BG_ROW_HOVER if index == self._hover_index else \
                (t.BG_ROW_ALT if index % 2 else self._bg)
            c.create_rectangle(0, top, wide, top + rh, fill=fill, outline="",
                               tags=tag)
            c.create_line(0, top + rh - 1, wide, top + rh - 1,
                          fill=t.BORDER_SOFT, tags=tag)
        cy = top + rh / 2
        x = 0.0
        if self.show_checks:
            draw_checkbox(c, x + 13, cy - 8, row.key in self.checked, tags=tag)
            x += CHECK_WIDTH
        for key, width in zip(self.columns, self._widths):
            spec = COLUMN_BY_KEY[key]
            if key in PILL_COLUMNS:
                self._pill(row, key, x + width / 2, cy, tag)
            elif key == "category":
                self._type_pill(row, x + CELL_PAD, cy, width - 2 * CELL_PAD, tag)
            else:
                anchor, tx = _anchor_for(spec.anchor, x, width)
                font = bold_font if key == "est_profit" else body_font
                label = self._elide(row.text(key), font, width - 2 * CELL_PAD)
                color = cell_color(key, row)
                if selected and key == "name":
                    color = "#c9d8ff"
                c.create_text(tx, cy, text=label, fill=color, font=font,
                              anchor=anchor, tags=tag)
            x += width
        if self.show_stars:
            on = self.is_starred(row.key)
            icons.draw(c, "star-filled" if on else "star",
                       x + STAR_WIDTH / 2 - 8, cy - 8, 16,
                       "#ffc53d" if on else t.FG_DIM, 1.3, tags=tag)

    def _pill(self, row: Row, key: str, cx: float, cy: float, tag: str):
        value = row.get(key) or 0
        w, h = SCORE_PILL if key == "overall" else POTENTIAL_PILL
        if value >= 60:
            fill, border, fg = ("#0c3d26" if key == "overall" else "#12603a",
                                "#2fd67b", "#8ff5bd" if key == "overall" else "#ffffff")
        elif value >= 30:
            fill, border, fg = "#3a3212", "#d9b23a", "#ffe08a"
        else:
            fill, border, fg = "#1a2140", "#3c4f86", t.FG_MUTED
        paint.place(self.canvas, cx - w / 2, cy - h / 2, w, h, h / 2, fill,
                    border=border, tags=tag)
        self.canvas.create_text(cx, cy, text=row.text(key), fill=fg,
                                font=self._fonts()[1], tags=tag)

    def _type_pill(self, row: Row, x: float, cy: float, room: float, tag: str):
        label = row.text("category")
        if label in ("", "—"):
            return
        color, fill = type_style(row.get("category_key"), label)
        body_font = self._fonts()[0]
        label = self._elide(label, body_font, max(20, room - 16))
        w = min(room, self._measure(body_font, label) + 18)
        paint.place(self.canvas, x, cy - 10, paint.snap(w, 2), 20, 6, fill,
                    border=color, tags=tag)
        self.canvas.create_text(x + paint.snap(w, 2) / 2, cy, text=label,
                                fill=paint.mix(color, "#ffffff", 0.35),
                                font=body_font, tags=tag)

    def _paint_backgrounds(self):
        """Repaint for a selection/hover change: only the rows in view."""
        self._draw_visible()

    # -- interaction ---------------------------------------------------
    def _row_at(self, event) -> int | None:
        y = self.canvas.canvasy(event.y)
        index = int(y // self.row_height)
        if 0 <= index < len(self.rows):
            return index
        return None

    def _zone_at(self, event) -> str:
        x = self.canvas.canvasx(event.x)
        if self.show_checks and x < CHECK_WIDTH:
            return "check"
        total = sum(self._widths) + (CHECK_WIDTH if self.show_checks else 0)
        if self.show_stars and total <= x <= total + STAR_WIDTH:
            return "star"
        return "row"

    def _set_hover(self, index: int | None):
        if index == self._hover_index:
            return
        self._hover_index = index
        self._schedule_draw()

    def _on_motion(self, event):
        self._set_hover(self._row_at(event))
        zone = self._zone_at(event)
        self.canvas.configure(cursor="hand2" if zone != "row" else "")

    def _on_click(self, event):
        self.canvas.focus_set()
        index = self._row_at(event)
        if index is None:
            return
        row = self.rows[index]
        zone = self._zone_at(event)
        if zone == "check":
            self.checked ^= {row.key}
            self._paint_header(sum(self._widths) + self._fixed())
            self._schedule_draw()
            if self.on_check:
                self.on_check(set(self.checked))
            return
        if zone == "star" and self.on_star:
            self.on_star(row)
            self._schedule_draw()
            return
        self.select_key(row.key)

    def _step(self, delta: int):
        if not self.rows:
            return
        index = next((i for i, r in enumerate(self.rows)
                      if r.key == self.selected_key), -1)
        index = max(0, min(len(self.rows) - 1, index + delta))
        self.select_key(self.rows[index].key)
        self.scroll_to_key(self.rows[index].key)

    def _activate_selected(self):
        row = self.selected_row()
        if row is not None and self.on_activate:
            self.on_activate(row)

    def _on_double_click(self, event):
        index = self._row_at(event)
        if index is not None and self._zone_at(event) == "row" and self.on_activate:
            self.on_activate(self.rows[index])

    def _column_at(self, event) -> str | None:
        x = self.header.canvasx(event.x)
        edge = CHECK_WIDTH if self.show_checks else 0.0
        if self.show_checks and x < edge:
            return "_check"
        for key, width in zip(self.columns, self._widths or self._layout()):
            if edge <= x < edge + width:
                return key
            edge += width
        return None

    def _on_header_motion(self, event):
        self.header.configure(
            cursor="hand2" if self._column_at(event) else "arrow")

    def _on_header_click(self, event):
        key = self._column_at(event)
        if key is None:
            return
        if key == "_check":
            if self.rows and len(self.checked) == len(self.rows):
                self.checked = set()
            else:
                self.checked = {r.key for r in self.rows}
            self.redraw()
            if self.on_check:
                self.on_check(set(self.checked))
            return
        if key == self.sort_column:
            self.sort_descending = not self.sort_descending
        else:
            self.sort_column = key
            self.sort_descending = COLUMN_BY_KEY[key].numeric
        if self.on_sort:
            self.on_sort(key, self.sort_descending)


def _anchor_for(anchor: str, x: float, width: float) -> tuple[str, float]:
    if anchor == "e":
        return "e", x + width - CELL_PAD
    if anchor == "center":
        return "center", x + width / 2
    return "w", x + CELL_PAD


def type_style(key: str | None, label: str = "") -> tuple[str, str]:
    text = f"{key or ''} {label}".lower()
    for name, style in t.TYPE_STYLES.items():
        if name != "default" and name.rstrip("s") in text:
            return style
    return t.TYPE_STYLES["default"]


def cell_color(key: str, row: Row) -> str:
    """Per-cell text colour."""
    if key in ("overall", "profit_index"):
        value = row.get(key) or 0
        if value >= 60:
            return t.GREEN
        if value >= 30:
            return t.GREEN_DIM
        return t.FG_DIM
    if key in ("est_profit", "roi"):
        value = row.get(key)
        if value is None:
            return t.FG_DIM
        return t.GREEN if value > 0 else t.RED
    if key == "name":
        return t.FG
    if key == "url":
        return t.ACCENT_TEXT
    if COLUMN_BY_KEY[key].numeric:
        return t.FG
    return t.FG_HEADING
