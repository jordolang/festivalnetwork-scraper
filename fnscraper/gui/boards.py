"""The Business Pipeline: a board of shows by booking stage, and outreach.

Drawn on one canvas rather than a frame per card, so a pipeline of a
hundred shows costs a hundred canvas items, not a few hundred widgets.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from . import icons, paint, theme as t
from .controls import Popup, Segmented, elide, text_width, wheel
from .workspace import STAGES, STAGE_LABELS, PipelineEntry, Workspace

STAGE_COLORS = {
    "interested": ("#7b4dff", "#2a1f66"),
    "applied": ("#3b8bff", "#112c5c"),
    "accepted": ("#f4bf3a", "#4a3a10"),
    "booked": ("#2fd67b", "#0b3324"),
}
CARD_HEIGHT = 78
ROW_HEIGHT = 54


class PipelinePanel(tk.Frame):
    """Kanban columns, or the list of promoters still to email."""

    def __init__(self, parent: tk.Misc, ws: Workspace, *,
                 on_open: Callable[[str], None] | None = None,
                 on_email: Callable[[PipelineEntry], None] | None = None,
                 on_changed: Callable[[], None] | None = None, **kw):
        super().__init__(parent, bg=t.BG, **kw)
        self.ws = ws
        self.on_open = on_open
        self.on_email = on_email
        self.on_changed = on_changed
        self.mode = "board"
        self._scroll = 0
        self._content_height = 0
        self._hits: list[tuple[float, float, float, float, str, str]] = []

        bar = tk.Frame(self, bg=t.BG)
        bar.pack(fill="x", padx=16, pady=(12, 8))
        tk.Label(bar, text="Business Pipeline", bg=t.BG, fg=t.FG,
                 font=t.UI_HEAD).pack(side="left")
        self.summary = tk.Label(bar, text="", bg=t.BG, fg=t.FG_MUTED,
                                font=t.UI_SMALL)
        self.summary.pack(side="left", padx=14)
        self.switch = Segmented(bar, [("board", "Board", "pipeline"),
                                      ("outreach", "Outreach", "mail")],
                                "board", self.set_mode, width=230, height=32)
        self.switch.pack(side="right")

        self.canvas = tk.Canvas(self, bg=t.BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._click)
        wheel(self.canvas, self._wheel)

    # -- public --------------------------------------------------------
    def set_mode(self, mode: str):
        self.mode = mode
        self.switch.set(mode)
        self._scroll = 0
        self.redraw()

    def refresh(self):
        self.redraw()

    # -- drawing -------------------------------------------------------
    def redraw(self):
        c = self.canvas
        c.delete("all")
        self._hits = []
        entries = list(self.ws.pipeline.values())
        waiting = self.ws.awaiting_outreach()
        total_profit = sum(e.profit or 0 for e in entries)
        self.summary.configure(
            text=f"{len(entries)} shows · ${total_profit:,.0f} est. profit · "
                 f"{len(waiting)} awaiting outreach")
        if not entries:
            self._empty("Your pipeline is empty. Select a festival and press "
                        "Add to Pipeline to start tracking it here.")
            return
        if self.mode == "board":
            self._draw_board()
        else:
            self._draw_outreach()

    def _empty(self, text: str):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        icons.draw(c, "pipeline", w / 2 - 18, h / 2 - 60, 36, t.FG_DIM, 1.6)
        c.create_text(w / 2, h / 2, text=text, fill=t.FG_MUTED,
                      font=t.UI_SMALL, width=min(420, w - 40), justify="center")

    def _draw_board(self):
        c = self.canvas
        width = max(400, c.winfo_width())
        gap = 12
        col_w = (width - gap * (len(STAGES) - 1)) / len(STAGES)
        stages = self.ws.by_stage()
        tallest = 0
        top = 0 - self._scroll
        for index, (key, label) in enumerate(STAGES):
            x = index * (col_w + gap)
            accent, tint = STAGE_COLORS[key]
            entries = stages.get(key, [])
            paint.place(c, x, top, int(col_w), 40, 9, tint, border=accent)
            c.create_text(x + 14, top + 20, text=label, fill="#ffffff",
                          font=t.UI_SMALL_BOLD, anchor="w")
            c.create_text(x + col_w - 14, top + 20, text=str(len(entries)),
                          fill=accent, font=t.UI_SMALL_BOLD, anchor="e")
            y = top + 50
            for entry in entries:
                self._draw_card(x, y, col_w, entry, accent)
                y += CARD_HEIGHT + 8
            tallest = max(tallest, y - top)
        self._content_height = tallest

    def _draw_card(self, x, y, width, entry: PipelineEntry, accent: str):
        c = self.canvas
        w = int(width)
        paint.place(c, x, y, w, CARD_HEIGHT, 9, t.BG_CARD, border=t.BORDER)
        c.create_rectangle(x + 1, y + 10, x + 4, y + CARD_HEIGHT - 10,
                           fill=accent, outline="")
        c.create_text(x + 14, y + 18, anchor="w", fill=t.FG,
                      font=t.UI_SMALL_BOLD,
                      text=elide(t.UI_SMALL_BOLD, entry.name, w - 50))
        where = ", ".join(p for p in (entry.city, entry.state) if p)
        c.create_text(x + 14, y + 38, anchor="w", fill=t.FG_MUTED,
                      font=t.UI_TINY,
                      text=elide(t.UI_TINY, " · ".join(
                          p for p in (where, entry.dates) if p), w - 28))
        profit = f"${entry.profit:,.0f}" if entry.profit is not None else "—"
        c.create_text(x + 14, y + 58, anchor="w", fill=t.GREEN,
                      font=t.UI_SMALL_BOLD, text=profit)
        note = "Emailed" if entry.contacted else (
            f"Due {entry.deadline}" if entry.deadline else "")
        if note:
            c.create_text(x + w - 12, y + 58, anchor="e", fill=t.FG_DIM,
                          font=t.UI_TINY, text=elide(t.UI_TINY, note, w / 2))
        icons.draw(c, "more", x + w - 26, y + 10, 14, t.FG_MUTED, 1.6)
        self._hits.append((x, y, x + w, y + CARD_HEIGHT, "card", entry.event_id))

    def _draw_outreach(self):
        c = self.canvas
        width = max(400, c.winfo_width())
        entries = sorted(self.ws.pipeline.values(),
                         key=lambda e: (bool(e.contacted), -(e.profit or 0)))
        y = 0 - self._scroll
        c.create_text(4, y + 10, anchor="w", fill=t.FG_MUTED, font=t.UI_SMALL,
                      text="Promoters to contact first: shows still marked "
                           "Interested that you have not emailed.")
        y += 28
        for entry in entries:
            done = bool(entry.contacted)
            paint.place(c, 0, y, int(width), ROW_HEIGHT - 6, 9,
                        t.BG_PANEL if done else t.BG_CARD, border=t.BORDER)
            icons.draw(c, "check-circle" if done else "mail", 14,
                       y + ROW_HEIGHT / 2 - 12, 18,
                       t.GREEN if done else t.ACCENT_TEXT, 1.6)
            c.create_text(44, y + 16, anchor="w", font=t.UI_SMALL_BOLD,
                          fill=t.FG_MUTED if done else t.FG,
                          text=elide(t.UI_SMALL_BOLD, entry.name, width * 0.45))
            who = entry.promoter or "Promoter"
            contact = entry.email or "no email on the listing"
            c.create_text(44, y + 34, anchor="w", font=t.UI_TINY,
                          fill=t.FG_DIM, text=elide(
                              t.UI_TINY, f"{who} · {contact}", width * 0.5))
            c.create_text(width * 0.58, y + ROW_HEIGHT / 2 - 3, anchor="w",
                          font=t.UI_SMALL, fill=t.FG_MUTED,
                          text=STAGE_LABELS.get(entry.stage, entry.stage))
            right = width - 12
            label = "Emailed " + entry.contacted if done else "Mark contacted"
            lw = text_width(t.UI_SMALL, label) + 22
            paint.place(c, right - lw, y + 10, int(lw), 28, 7,
                        t.BG_BUTTON, border=t.BORDER)
            c.create_text(right - lw / 2, y + 24, text=label, font=t.UI_SMALL,
                          fill=t.GREEN if done else t.FG)
            self._hits.append((right - lw, y + 10, right, y + 38, "contacted",
                               entry.event_id))
            right -= lw + 8
            if entry.email:
                ew = text_width(t.UI_SMALL, "Email") + 40
                paint.place(c, right - ew, y + 10, int(ew), 28, 7, t.GRAD_BLUE)
                icons.draw(c, "mail", right - ew + 10, y + 17, 14, "#ffffff", 1.5)
                c.create_text(right - ew + 30, y + 24, text="Email", anchor="w",
                              font=t.UI_SMALL_BOLD, fill="#ffffff")
                self._hits.append((right - ew, y + 10, right, y + 38, "email",
                                   entry.event_id))
                right -= ew + 8
            self._hits.append((0, y, right, y + ROW_HEIGHT - 6, "card",
                               entry.event_id))
            y += ROW_HEIGHT
        self._content_height = y + self._scroll

    # -- interaction ---------------------------------------------------
    def _wheel(self, step: int):
        room = self._content_height - self.canvas.winfo_height()
        if room <= 0:
            return
        self._scroll = max(0, min(room, self._scroll + step * 40))
        self.redraw()

    def _click(self, event):
        for x0, y0, x1, y1, kind, event_id in self._hits:
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                entry = self.ws.pipeline.get(event_id)
                if entry is None:
                    return
                if kind == "email" and self.on_email:
                    self.on_email(entry)
                elif kind == "contacted":
                    if not entry.contacted:
                        self.ws.mark_contacted(event_id)
                        self._changed()
                else:
                    self._card_menu(entry)
                return

    def _card_menu(self, entry: PipelineEntry):
        popup = Popup(self.canvas, 230)
        popup.heading(elide(t.UI_SMALL_BOLD, entry.name, 200))
        if self.on_open:
            popup.add("Show details", lambda: self.on_open(entry.event_id),
                      icon="search")
        popup.separator()
        for key, label in STAGES:
            popup.add(f"Move to {label}",
                      lambda k=key: (self.ws.move(entry.event_id, k),
                                     self._changed()),
                      icon="check" if key == entry.stage else "arrow-right",
                      color=t.FG if key == entry.stage else t.FG_HEADING)
        popup.separator()
        if entry.email and self.on_email:
            popup.add("Email promoter", lambda: self.on_email(entry), icon="mail")
        if not entry.contacted:
            popup.add("Mark contacted", lambda: (
                self.ws.mark_contacted(entry.event_id), self._changed()),
                icon="check-circle")
        popup.add("Remove from pipeline", lambda: (
            self.ws.remove_from_pipeline(entry.event_id), self._changed()),
            icon="close", color=t.RED)
        popup.show(self.canvas)
        x = self.canvas.winfo_pointerx()
        y = self.canvas.winfo_pointery()
        popup.geometry(f"+{x}+{y}")

    def _changed(self):
        self.redraw()
        if self.on_changed:
            self.on_changed()
