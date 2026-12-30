"""The dashboard's controls: rounded, gradient, anti-aliased.

Every control here is a single :class:`tk.Canvas` that paints itself from
cached images (see :mod:`fnscraper.gui.paint`) plus a little text, rather
than a nest of frames and labels.  One widget per control keeps the window
cheap to build and cheap to resize, and a canvas looks the same on
Windows, macOS and Linux.

Popups deliberately take no grab.  A global grab on a borderless window is
how the old dropdowns could leave the whole window ignoring clicks on
macOS; these close on Escape, on a click anywhere else, or when the window
moves.
"""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Iterable, Sequence

from . import icons, paint, theme as t

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_fonts: dict[tuple, tkfont.Font] = {}
_widths: dict[tuple, int] = {}


_fonts_owner: list = [None]


def font(spec) -> tkfont.Font:
    # Fonts belong to one interpreter; a new root window starts afresh.
    root = tk._default_root
    if root is not _fonts_owner[0]:
        _fonts.clear()
        _fonts_owner[0] = root
    key = tuple(spec)
    cached = _fonts.get(key)
    if cached is None:
        cached = _fonts[key] = tkfont.Font(font=spec)
    return cached


def text_width(spec, text: str) -> int:
    key = (tuple(spec), text)
    width = _widths.get(key)
    if width is None:
        if len(_widths) > 8000:
            _widths.clear()
        width = _widths[key] = font(spec).measure(text)
    return width


def elide(spec, text: str, width: float) -> str:
    if text_width(spec, text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if text_width(spec, text[:middle] + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "…"


def parent_bg(widget: tk.Misc) -> str:
    try:
        return widget.cget("bg")
    except tk.TclError:
        return t.BG


def wheel(widget: tk.Misc, handler: Callable[[int], None]) -> None:
    def on_wheel(event):
        if getattr(event, "num", None) == 4:
            handler(-1)
        elif getattr(event, "num", None) == 5:
            handler(1)
        else:
            delta = event.delta
            step = -1 if delta > 0 else 1
            handler(step * max(1, min(3, abs(delta) // 120 or 1)))
        return "break"

    widget.bind("<MouseWheel>", on_wheel, add="+")
    widget.bind("<Button-4>", on_wheel, add="+")
    widget.bind("<Button-5>", on_wheel, add="+")


class Surface(tk.Canvas):
    """A canvas that repaints once per idle after a resize."""

    def __init__(self, parent: tk.Misc, *, bg: str | None = None, **kw):
        kw.setdefault("highlightthickness", 0)
        kw.setdefault("bd", 0)
        kw.setdefault("takefocus", 0)
        super().__init__(parent, bg=bg or parent_bg(parent), **kw)
        self._paint_job: str | None = None
        self._size = (0, 0)
        self.bind("<Configure>", self._on_configure, add="+")

    def _on_configure(self, event):
        size = (event.width, event.height)
        if size == self._size:
            return
        self._size = size
        self.schedule_paint()

    def schedule_paint(self):
        if self._paint_job is None:
            self._paint_job = self.after_idle(self._run_paint)

    def _run_paint(self):
        self._paint_job = None
        try:
            self.paint()
        except tk.TclError:          # destroyed mid-paint
            pass

    def destroy(self):
        if self._paint_job is not None:
            try:
                self.after_cancel(self._paint_job)
            except tk.TclError:
                pass
            self._paint_job = None
        super().destroy()

    @property
    def w(self) -> int:
        return max(1, self.winfo_width())

    @property
    def h(self) -> int:
        return max(1, self.winfo_height())

    def paint(self):        # pragma: no cover - overridden
        pass


# ---------------------------------------------------------------------------
# popups
# ---------------------------------------------------------------------------

_active_popup: "Popup | None" = None
_global_bound: set[str] = set()


def _close_active(event=None):
    popup = _active_popup
    if popup is None:
        return
    if event is not None:
        try:
            widget = event.widget
            if isinstance(widget, str):
                widget = popup.nametowidget(widget)
            if str(widget).startswith(str(popup)):
                return              # a click inside the popup
            if popup.owner is not None and str(widget) == str(popup.owner):
                return              # the owner toggles itself
        except (KeyError, tk.TclError):
            pass
    popup.close()


class Popup(tk.Toplevel):
    """A borderless menu anchored to a widget.  No grab: see module doc."""

    def __init__(self, owner: tk.Misc, width: int = 220, max_height: int = 360):
        global _active_popup
        if _active_popup is not None:
            _active_popup.close()
        super().__init__(owner)
        self.owner = owner
        self.withdraw()
        self.wm_overrideredirect(True)
        try:
            self.tk.call("::tk::unsupported::MacWindowStyle", "style",
                         self._w, "help", "noActivates")
        except tk.TclError:
            pass
        self.configure(bg=t.BORDER_FOCUS)
        self._width = width
        self._max_height = max_height
        self.canvas = tk.Canvas(self, bg=t.BG_POPUP, highlightthickness=0,
                                bd=0, width=width - 2)
        self.canvas.pack(fill="both", expand=True, padx=1, pady=1)
        self.body = tk.Frame(self.canvas, bg=t.BG_POPUP)
        self._window = self.canvas.create_window(0, 0, window=self.body,
                                                 anchor="nw", width=width - 2)
        wheel(self.canvas, lambda step: self.canvas.yview_scroll(step, "units"))
        self.bind("<Escape>", lambda _e: self.close())
        root = owner.winfo_toplevel()
        key = str(root)
        if key not in _global_bound:
            root.bind_all("<Button-1>", _close_active, add="+")
            root.bind("<Configure>", lambda _e: _close_active(), add="+")
            _global_bound.add(key)
        _active_popup = self

    def add(self, label: str, command: Callable[[], None] | None = None, *,
            checked: bool | None = None, icon: str | None = None,
            color: str | None = None, keep_open: bool = False,
            detail: str = "") -> tk.Frame:
        row = tk.Frame(self.body, bg=t.BG_POPUP, cursor="hand2")
        row.pack(fill="x")
        mark = tk.Canvas(row, width=16, height=16, bg=t.BG_POPUP,
                         highlightthickness=0, bd=0, takefocus=0)
        mark.pack(side="left", padx=(10, 0), pady=6)
        if checked is not None:
            if checked:
                mark.create_image(0, 0, anchor="nw", image=paint.rounded(
                    mark, 15, 15, 4, t.GRAD_NAV))
                icons.draw(mark, "check", 2, 2, 11, "#ffffff", 1.7)
            else:
                mark.create_image(0, 0, anchor="nw", image=paint.rounded(
                    mark, 15, 15, 4, t.BG_INPUT, border=t.BORDER_FOCUS))
        elif icon:
            icons.draw(mark, icon, 1, 1, 14, color or t.FG_MUTED, 1.5)
        text = tk.Label(row, text=label, bg=t.BG_POPUP, fg=color or t.FG,
                        font=t.UI_SMALL, anchor="w", justify="left")
        text.pack(side="left", fill="x", expand=True, padx=(8, 12))
        parts = [row, mark, text]
        if detail:
            extra = tk.Label(row, text=detail, bg=t.BG_POPUP, fg=t.FG_DIM,
                             font=t.UI_TINY, anchor="e")
            extra.pack(side="right", padx=(0, 10))
            parts.append(extra)

        def hover(on: bool):
            for part in parts:
                part.configure(bg=t.BG_ROW_HOVER if on else t.BG_POPUP)

        def click(_event=None):
            if not keep_open:
                self.close()
            if command is not None:
                command()
            return "break"

        for part in parts:
            part.bind("<Enter>", lambda _e: hover(True))
            part.bind("<Leave>", lambda _e: hover(False))
            part.bind("<Button-1>", click)
        return row

    def separator(self):
        tk.Frame(self.body, bg=t.BORDER, height=1).pack(fill="x", pady=3)

    def heading(self, text: str):
        tk.Label(self.body, text=text.upper(), bg=t.BG_POPUP, fg=t.FG_DIM,
                 font=t.UI_TINY_BOLD, anchor="w").pack(fill="x", padx=12,
                                                       pady=(8, 2))

    def note(self, text: str):
        tk.Label(self.body, text=text, bg=t.BG_POPUP, fg=t.FG_DIM,
                 font=t.UI_SMALL, anchor="w", justify="left",
                 wraplength=self._width - 26).pack(fill="x", padx=12, pady=8)

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()

    def show(self, widget: tk.Misc, align: str = "left"):
        self.update_idletasks()
        height = min(self._max_height, self.body.winfo_reqheight())
        self.canvas.configure(height=height,
                              scrollregion=(0, 0, self._width,
                                            self.body.winfo_reqheight()))
        x = widget.winfo_rootx()
        if align == "right":
            x = widget.winfo_rootx() + widget.winfo_width() - self._width
        y = widget.winfo_rooty() + widget.winfo_height() + 4
        if y + height > self.winfo_screenheight():
            y = max(0, widget.winfo_rooty() - height - 6)
        self.wm_geometry(f"{self._width}x{height + 2}+{max(0, x)}+{y}")
        self.deiconify()
        self.lift()

    def refit(self):
        self.update_idletasks()
        height = min(self._max_height, self.body.winfo_reqheight())
        self.canvas.configure(height=height,
                              scrollregion=(0, 0, self._width,
                                            self.body.winfo_reqheight()))
        geometry = self.wm_geometry().split("+", 1)
        if len(geometry) == 2:
            self.wm_geometry(f"{self._width}x{height + 2}+{geometry[1]}")

    def close(self):
        global _active_popup
        if _active_popup is self:
            _active_popup = None
        try:
            self.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# buttons
# ---------------------------------------------------------------------------

# name: (fill, hover fill, border, text colour, icon colour, glow)
BUTTON_STYLES = {
    "primary": (t.GRAD_PRIMARY, ("#4a70ff", "#7a3cf0"), "#7d6bff", "#ffffff",
                "#ffffff", "#6a4cff"),
    "success": (t.GRAD_SUCCESS, ("#26b866", "#118a47"), "#3ce58a", "#ffffff",
                "#ffffff", "#2fd67b"),
    "danger": (t.GRAD_DANGER, ("#e2425a", "#b52a44"), "#ff7d8a", "#ffffff",
               "#ffffff", "#ff5d6c"),
    "purple": (t.GRAD_PURPLE, ("#8a60ff", "#6640f0"), "#a68bff", "#ffffff",
               "#ffffff", None),
    "blue": (t.GRAD_BLUE, ("#2b7cf2", "#1856c4"), "#5c9cff", "#ffffff",
             "#ffffff", None),
    "ghost": (t.BG_BUTTON, t.BG_BUTTON_HOVER, t.BORDER, t.FG, t.FG_MUTED, None),
    "ghost-dark": ("#0c1630", "#13204a", t.BORDER, t.FG, t.FG, None),
    "green-outline": ("#0a2c25", "#0e3a30", "#26c77a", "#41e795", "#41e795",
                      None),
    "nav": (t.GRAD_NAV, ("#6040ee", "#4428b8"), "#8a72ff", "#ffffff",
            "#ffffff", None),
    "flat": (None, t.BG_BUTTON_HOVER, None, t.FG_MUTED, t.FG_MUTED, None),
}


class Button(Surface):
    """A rounded, optionally gradient button with an icon and a label."""

    def __init__(self, parent: tk.Misc, text: str = "", command=None, *,
                 icon: str | None = None, kind: str = "ghost",
                 height: int = 32, width: int | None = None,
                 radius: float = 8, font_spec=None, padx: int = 12,
                 trailing: str | None = None, icon_size: int = 15,
                 anchor: str = "center", bg: str | None = None,
                 badge: str = "", **kw):
        self.text = text
        self.command = command
        self.icon = icon
        self.kind = kind
        self.radius = radius
        self.font_spec = font_spec or t.UI_SMALL_BOLD
        self.padx = padx
        self.trailing = trailing
        self.icon_size = icon_size
        self.anchor = anchor
        self.badge = badge
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._fixed_width = width
        natural = width or self.natural_width()
        super().__init__(parent, width=natural, height=height, bg=bg,
                         cursor="hand2", **kw)
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)

    def natural_width(self) -> int:
        width = 2 * self.padx
        if self.icon:
            width += self.icon_size + (8 if self.text else 0)
        if self.text:
            width += text_width(self.font_spec, self.text)
        if self.trailing:
            width += 20
        if self.badge:
            width += 22
        return int(width)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool):
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self.paint()

    def configure_text(self, text: str, *, icon: str | None = None,
                       kind: str | None = None):
        changed = text != self.text or (icon and icon != self.icon) or \
            (kind and kind != self.kind)
        self.text = text
        if icon:
            self.icon = icon
        if kind:
            self.kind = kind
        if changed:
            if self._fixed_width is None:
                self.configure(width=self.natural_width())
            self.paint()

    def set_badge(self, badge: str):
        if badge != self.badge:
            self.badge = badge
            if self._fixed_width is None:
                self.configure(width=self.natural_width())
            self.paint()

    def _set_hover(self, on: bool):
        if on != self._hover:
            self._hover = on
            self.paint()

    def _press(self, _event=None):
        self._pressed = True

    def _release(self, event=None):
        inside = event is None or (0 <= event.x <= self.w and 0 <= event.y <= self.h)
        if self._pressed and inside and self._enabled and self.command:
            self._pressed = False
            self.command()
        self._pressed = False

    def invoke(self):
        if self._enabled and self.command:
            self.command()

    def paint(self):
        self.delete("all")
        fill, hover, border, fg, icon_fg, glow = BUTTON_STYLES.get(
            self.kind, BUTTON_STYLES["ghost"])
        w, h = self.w, self.h
        if not self._enabled:
            fill, border, fg, icon_fg, glow = t.BG_BUTTON, t.BORDER_SOFT, \
                t.DISABLED, t.DISABLED, None
        elif self._hover:
            fill = hover
        if fill is not None:
            kw = {}
            if border:
                kw["border"] = border
            paint.place(self, 0, 0, w, h, self.radius, fill, **kw)
        # contents
        parts_width = 0
        if self.icon:
            parts_width += self.icon_size + (8 if self.text else 0)
        if self.text:
            parts_width += text_width(self.font_spec, self.text)
        if self.anchor == "w":
            x = self.padx
        else:
            room = w - (20 if self.trailing else 0) - (22 if self.badge else 0)
            x = max(self.padx, (room - parts_width) / 2)
        cy = h / 2
        if self.icon:
            icons.draw(self, self.icon, x, cy - self.icon_size / 2,
                       self.icon_size, icon_fg, 1.6)
            x += self.icon_size + (8 if self.text else 0)
        if self.text:
            self.create_text(x, cy, text=self.text, fill=fg,
                             font=self.font_spec, anchor="w")
            x += text_width(self.font_spec, self.text)
        if self.badge:
            bx = x + 6
            self.create_image(bx, cy - 9, anchor="nw", image=paint.rounded(
                self, 18, 18, 9, "#e6466b"))
            self.create_text(bx + 9, cy, text=self.badge, fill="#ffffff",
                             font=t.UI_TINY_BOLD)
        if self.trailing:
            icons.draw(self, self.trailing, w - self.padx - 11, cy - 5.5, 11,
                       t.FG_MUTED if fill is not None else fg, 1.5)


class IconButton(Button):
    """A square icon button: filter, columns, the "…" menu."""

    def __init__(self, parent: tk.Misc, icon: str, command=None, *,
                 size: int = 32, kind: str = "ghost-dark", icon_size: int = 15,
                 **kw):
        super().__init__(parent, "", command, icon=icon, kind=kind,
                         height=size, width=size, padx=0,
                         icon_size=icon_size, **kw)


# ---------------------------------------------------------------------------
# panels and cards
# ---------------------------------------------------------------------------

class Panel(Surface):
    """A rounded surface with a body frame inset inside it."""

    def __init__(self, parent: tk.Misc, *, fill: str | Sequence[str] = t.BG_PANEL,
                 border: str | None = t.BORDER, radius: float = 12,
                 pad: int = 12, glow: str | None = None, height: int | None = None,
                 body_bg: str | None = None, **kw):
        kw2 = {"height": height} if height else {}
        super().__init__(parent, **kw2, **kw)
        self.fill = fill
        self.border = border
        self.radius = radius
        self.glow = glow
        self.pad = pad
        bg = body_bg or (fill if isinstance(fill, str) else fill[0])
        self.body = tk.Frame(self, bg=bg)
        self.body.place(x=pad, y=pad, relwidth=1, width=-2 * pad,
                        relheight=1, height=-2 * pad)

    def paint(self):
        self.delete("bg")
        kw = {}
        if self.border:
            kw["border"] = self.border
        if self.glow:
            kw.update(glow=self.glow, glow_size=6, glow_strength=0.25)
        glow = 6 if self.glow else 0
        paint.place(self, glow, glow, self.w - 2 * glow, self.h - 2 * glow,
                    self.radius, self.fill, tags="bg", **kw)
        self.tag_lower("bg")


class StatCard(Surface):
    """One headline number: gradient card, glowing icon, value, delta."""

    def __init__(self, parent: tk.Misc, value: str, label: str, icon: str,
                 style: tuple[str, str, str, str], **kw):
        super().__init__(parent, height=72, **kw)
        self.value = value
        self.label = label
        self.icon = icon
        self.style = style
        self.delta = ""
        self.delta_good = True

    def update_value(self, value: str, label: str | None = None):
        changed = value != self.value or (label is not None and label != self.label)
        self.value = value
        if label is not None:
            self.label = label
        if changed:
            self.paint()

    def set_delta(self, text: str, good: bool = True):
        if (text, good) != (self.delta, self.delta_good):
            self.delta, self.delta_good = text, good
            self.paint()

    def paint(self):
        self.delete("all")
        start, end, border, accent = self.style
        w, h = self.w, self.h
        g = 3
        paint.place(self, g, g, paint.snap(w - 2 * g, 2), h - 2 * g, 10,
                    (start, end), border=border, glow=border, glow_size=g,
                    glow_strength=0.4)
        size = 26
        x = 16
        icons.draw(self, self.icon, x, h / 2 - size / 2, size, accent, 1.9)
        tx = x + size + 13
        room = w - tx - (56 if self.delta else 12)
        value_font = t.UI_STAT
        if text_width(value_font, self.value) > room:
            value_font = t.UI_BIG              # a narrow card: step down first
            if self.delta and text_width(value_font, self.value) > room:
                room += 44                     # then give up the delta's room
                self.delta_hidden = True
        self.create_text(tx, h / 2 - 9, text=elide(value_font, self.value, room),
                         fill="#ffffff", font=value_font, anchor="w")
        self.create_text(tx, h / 2 + 13,
                         text=elide(t.UI_SMALL, self.label, w - tx - 8),
                         fill=t.FG_HEADING, font=t.UI_SMALL, anchor="w")
        if self.delta and not getattr(self, "delta_hidden", False):
            color = t.GREEN if self.delta_good else t.RED
            self.create_text(w - 12, 17, text=self.delta, fill=color,
                             font=t.UI_TINY_BOLD, anchor="e")
        self.delta_hidden = False


# ---------------------------------------------------------------------------
# navigation
# ---------------------------------------------------------------------------

class NavRail(Surface):
    """The left-hand navigation list: icon, label, optional badge."""

    ROW = 39

    def __init__(self, parent: tk.Misc, items: Sequence[tuple[str, str, str]],
                 on_select: Callable[[str], None], *, active: str | None = None,
                 **kw):
        super().__init__(parent, height=len(items) * self.ROW + 8, **kw)
        self.items = list(items)
        self.on_select = on_select
        self.active = active or (items[0][0] if items else "")
        self.badges: dict[str, tuple[str, str]] = {}
        self._hover: str | None = None
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda _e: self._set_hover(None))
        self.bind("<Button-1>", self._click)
        self.configure(cursor="hand2")

    def set_active(self, key: str):
        if key != self.active:
            self.active = key
            self.paint()

    def set_badge(self, key: str, text: str, color: str = t.ACCENT):
        value = (text, color)
        if self.badges.get(key) != value:
            if text:
                self.badges[key] = value
            else:
                self.badges.pop(key, None)
            self.paint()

    def _key_at(self, y: int) -> str | None:
        index = int((y - 4) // self.ROW)
        if 0 <= index < len(self.items):
            return self.items[index][0]
        return None

    def _set_hover(self, key: str | None):
        if key != self._hover:
            self._hover = key
            self.paint()

    def _motion(self, event):
        self._set_hover(self._key_at(event.y))

    def _click(self, event):
        key = self._key_at(event.y)
        if key is not None:
            self.set_active(key)
            self.on_select(key)

    def paint(self):
        self.delete("all")
        w = self.w
        for index, (key, label, icon) in enumerate(self.items):
            top = 4 + index * self.ROW
            on = key == self.active
            if on:
                paint.place(self, 10, top + 1, w - 20, self.ROW - 3, 9,
                            t.GRAD_NAV, border="#8b74ff", glow="#6a4cff",
                            glow_size=3, glow_strength=0.35)
            elif key == self._hover:
                paint.place(self, 10, top + 1, w - 20, self.ROW - 3, 9,
                            t.BG_BUTTON)
            cy = top + self.ROW / 2
            color = "#ffffff" if on else t.FG_HEADING
            icons.draw(self, icon, 24, cy - 9, 18,
                       "#ffffff" if on else t.FG_MUTED, 1.6)
            self.create_text(56, cy, text=label, fill=color,
                             font=t.UI_NAV_BOLD if on else t.UI_NAV, anchor="w")
            badge = self.badges.get(key)
            if badge:
                text, color = badge
                bw = max(26, text_width(t.UI_SMALL_BOLD, text) + 14)
                paint.place(self, w - 24 - bw, cy - 10, bw, 20, 10, color)
                self.create_text(w - 24 - bw / 2, cy, text=text,
                                 fill="#06120c" if color == t.GREEN else "#ffffff",
                                 font=t.UI_SMALL_BOLD)


class TabStrip(Surface):
    """Pill tabs with icons (the results deck) or plain tabs (details)."""

    def __init__(self, parent: tk.Misc, tabs: Sequence[tuple],
                 on_change: Callable[[str], None] | None = None, *,
                 height: int = 38, pill: bool = True, font_spec=None,
                 padx: int = 14, **kw):
        super().__init__(parent, height=height, **kw)
        self.tabs = [(tab[0], tab[1], tab[2] if len(tab) > 2 else None)
                     for tab in tabs]
        self.on_change = on_change
        self.active = self.tabs[0][0] if self.tabs else ""
        self.pill = pill
        self.font_spec = font_spec or t.UI_SMALL
        self.padx = padx
        self.show_icons = True
        self._hover: str | None = None
        self._spans: list[tuple[float, float, str]] = []
        # The old TabBar exposed its tabs by key; tests and callers rely on it.
        self._tabs = {key: None for key, _l, _i in self.tabs}
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda _e: self._set_hover(None))
        self.bind("<Button-1>", self._click)
        self.configure(cursor="hand2")

    def _tab_width(self, label: str, icon: str | None) -> float:
        return (text_width(self.font_spec, label) + 2 * self.padx
                + (22 if icon and self.show_icons else 0))

    def natural_width(self, icons: bool | None = None, padx: int | None = None) -> int:
        """Width needed for every tab (optionally as if icons/padding differed)."""
        keep = self.show_icons, self.padx
        if icons is not None:
            self.show_icons = icons
        if padx is not None:
            self.padx = padx
        try:
            return int(sum(self._tab_width(label, icon) + 4
                           for _k, label, icon in self.tabs))
        finally:
            self.show_icons, self.padx = keep

    def set_compact(self, compact: bool, padx: int | None = None):
        """Drop the icons (and tighten the padding) when room is short."""
        icons_on = not compact
        new_padx = padx if padx is not None else self.padx
        if icons_on != self.show_icons or new_padx != self.padx:
            self.show_icons = icons_on
            self.padx = new_padx
            self.configure(width=self.natural_width())
            self.paint()

    def select(self, key: str, notify: bool = True):
        if key not in self._tabs:
            return
        self.active = key
        self.paint()
        if notify and self.on_change:
            self.on_change(key)

    def refresh(self):
        self.paint()

    def _key_at(self, x: float) -> str | None:
        for x0, x1, key in self._spans:
            if x0 <= x <= x1:
                return key
        return None

    def _set_hover(self, key):
        if key != self._hover:
            self._hover = key
            self.paint()

    def _motion(self, event):
        self._set_hover(self._key_at(event.x))

    def _click(self, event):
        key = self._key_at(event.x)
        if key is not None and key != self.active:
            self.select(key)

    def paint(self):
        self.delete("all")
        self._spans = []
        x = 2.0
        h = self.h
        for key, label, icon in self.tabs:
            width = self._tab_width(label, icon)
            on = key == self.active
            if self.pill:
                if on:
                    paint.place(self, x, 3, int(width), h - 6, 9, t.GRAD_NAV,
                                border="#7d66ff")
                elif key == self._hover:
                    paint.place(self, x, 3, int(width), h - 6, 9, t.BG_BUTTON)
            else:
                if on:
                    paint.place(self, x, 3, int(width), h - 6, 8, "#1b2450",
                                border="#2e3d78")
                    self.create_rectangle(x + 6, h - 3, x + width - 6, h - 1,
                                          fill=t.ACCENT, outline="")
            cx = x + self.padx
            cy = h / 2
            color = "#ffffff" if on else (t.FG if key == self._hover
                                          else t.FG_HEADING)
            if icon and self.show_icons:
                icons.draw(self, icon, cx, cy - 8, 16,
                           "#ffffff" if on else t.FG_MUTED, 1.5)
                cx += 22
            self.create_text(cx, cy, text=label, fill=color,
                             font=t.UI_SMALL_BOLD if on and not self.pill
                             else self.font_spec, anchor="w")
            self._spans.append((x, x + width, key))
            x += width + 4


class Segmented(Surface):
    """Two or three mutually exclusive options in a rounded track."""

    def __init__(self, parent: tk.Misc, options: Sequence[tuple],
                 value: str | None = None,
                 on_change: Callable[[str], None] | None = None, *,
                 height: int = 34, **kw):
        super().__init__(parent, height=height, **kw)
        self.options = [(o[0], o[1], o[2] if len(o) > 2 else None)
                        for o in options]
        self.value = value or self.options[0][0]
        self.on_change = on_change
        self.bind("<Button-1>", self._click)
        self.configure(cursor="hand2")

    def get(self) -> str:
        return self.value

    def set(self, value: str, notify: bool = False):
        if value not in [o[0] for o in self.options]:
            return
        self.value = value
        self.paint()
        if notify and self.on_change:
            self.on_change(value)

    def _click(self, event):
        width = self.w / len(self.options)
        index = min(len(self.options) - 1, max(0, int(event.x // width)))
        key = self.options[index][0]
        if key != self.value:
            self.set(key, notify=True)

    def paint(self):
        self.delete("all")
        w, h = self.w, self.h
        paint.place(self, 0, 0, w, h, 9, "#0c1530", border=t.BORDER)
        width = w / len(self.options)
        for index, (key, label, icon) in enumerate(self.options):
            x = index * width
            on = key == self.value
            if on:
                paint.place(self, x + 3, 3, int(width - 6), h - 6, 7,
                            t.GRAD_NAV, border="#8b74ff")
            elif index > 0 and self.options[index - 1][0] != self.value:
                self.create_line(x, 9, x, h - 9, fill=t.BORDER)
            parts = text_width(t.UI_SMALL, label) + (22 if icon else 0)
            cx = x + (width - parts) / 2
            color = "#ffffff" if on else t.FG_HEADING
            if icon:
                icons.draw(self, icon, cx, h / 2 - 8, 15, color, 1.5)
                cx += 22
            self.create_text(cx, h / 2, text=label, fill=color,
                             font=t.UI_SMALL_BOLD if on else t.UI_SMALL,
                             anchor="w")


# ---------------------------------------------------------------------------
# toggles, chips, sliders
# ---------------------------------------------------------------------------

class Toggle(Surface):
    """A labelled switch.  Same get/set API as the old CheckBox."""

    def __init__(self, parent: tk.Misc, text: str, value: bool = False,
                 command: Callable[[bool], None] | None = None, *,
                 height: int = 26, **kw):
        super().__init__(parent, height=height, **kw)
        self.text = text
        self._value = bool(value)
        self.command = command
        self.bind("<Button-1>", lambda _e: self.set(not self._value, notify=True))
        self.configure(cursor="hand2")

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, notify: bool = False):
        self._value = bool(value)
        self.paint()
        if notify and self.command:
            self.command(self._value)

    def paint(self):
        self.delete("all")
        w, h = self.w, self.h
        cy = h / 2
        on = self._value
        # The little check mark in front of the label.
        if on:
            self.create_image(0, cy - 8, anchor="nw",
                              image=paint.rounded(self, 16, 16, 4, "#1d2350",
                                                  border="#8b74ff"))
            icons.draw(self, "check", 2.5, cy - 5.5, 11, "#c9bcff", 1.6)
        else:
            self.create_image(0, cy - 8, anchor="nw",
                              image=paint.rounded(self, 16, 16, 8, t.BG_INPUT,
                                                  border=t.FG_DIM))
        self.create_text(26, cy, text=self.text, fill=t.FG, font=t.UI_SMALL,
                         anchor="w")
        tw, th = 38, 20
        x = w - tw - 2
        if on:
            paint.place(self, x, cy - th / 2, tw, th, th / 2, ("#7b4dff", "#a35cff"),
                        border="#b9a4ff")
            self.create_image(x + tw - th + 2, cy - th / 2 + 2, anchor="nw",
                              image=paint.rounded(self, th - 4, th - 4,
                                                  (th - 4) / 2, "#ffffff"))
        else:
            paint.place(self, x, cy - th / 2, tw, th, th / 2, "#1a2346",
                        border=t.BORDER_FOCUS)
            self.create_image(x + 2, cy - th / 2 + 2, anchor="nw",
                              image=paint.rounded(self, th - 4, th - 4,
                                                  (th - 4) / 2, "#e9ecf5"))


class CheckMark(Surface):
    """A bare checkbox (no label) — the table's select-all box."""

    def __init__(self, parent: tk.Misc, value: bool = False,
                 command: Callable[[bool], None] | None = None, size: int = 16,
                 **kw):
        super().__init__(parent, width=size, height=size, **kw)
        self._value = value
        self.command = command
        self.bind("<Button-1>", lambda _e: self.set(not self._value, True))

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, notify: bool = False):
        self._value = value
        self.paint()
        if notify and self.command:
            self.command(value)

    def paint(self):
        self.delete("all")
        draw_checkbox(self, 0, 0, self._value)


def draw_checkbox(canvas: tk.Canvas, x: float, y: float, on: bool,
                  partial: bool = False, tags=()):
    if on or partial:
        canvas.create_image(x, y, anchor="nw", tags=tags, image=paint.rounded(
            canvas, 16, 16, 4, ("#3d8bff", "#5a6cff"), border="#8fb6ff"))
        if on:
            icons.draw(canvas, "check", x + 2.5, y + 2.5, 11, "#ffffff", 1.8,
                       tags=tags or "icon")
        else:
            canvas.create_line(x + 4, y + 8, x + 12, y + 8, fill="#ffffff",
                               width=2, tags=tags)
    else:
        canvas.create_image(x, y, anchor="nw", tags=tags, image=paint.rounded(
            canvas, 16, 16, 4, "#0c1530", border="#3c4f86"))


class ChipBox(tk.Frame):
    """Removable chips that wrap onto new lines, plus a trailing action."""

    def __init__(self, parent: tk.Misc, *, on_remove: Callable[[str], None],
                 on_more: Callable[[tk.Misc], None] | None = None,
                 more_text: str = "+ More", **kw):
        super().__init__(parent, bg=kw.pop("bg", parent_bg(parent)), **kw)
        self.on_remove = on_remove
        self.on_more = on_more
        self.more_text = more_text
        self.items: list[tuple[str, str]] = []
        self.bind("<Configure>", lambda _e: self._layout(), add="+")
        self._chips: list[tk.Canvas] = []
        self._last_width = 0

    def set_items(self, items: Sequence[tuple[str, str]]):
        self.items = list(items)
        self._rebuild()

    def _chip(self, label: str, removable: bool, command) -> tk.Canvas:
        width = text_width(t.UI_SMALL, label) + (34 if removable else 20)
        chip = tk.Canvas(self, width=width, height=24, bg=self.cget("bg"),
                         highlightthickness=0, bd=0, cursor="hand2")
        if removable:
            chip.create_image(0, 0, anchor="nw", image=paint.rounded(
                chip, width, 24, 7, "#1a1f55", border="#3b3a8f"))
            chip.create_text(10, 12, text=label, fill="#dcd6ff",
                             font=t.UI_SMALL, anchor="w")
            icons.draw(chip, "close", width - 18, 7.5, 9, "#b7aef5", 1.6)
        else:
            chip.create_image(0, 0, anchor="nw", image=paint.rounded(
                chip, width, 24, 7, "#111a38", border=t.BORDER))
            chip.create_text(width / 2, 12, text=label, fill=t.FG_MUTED,
                             font=t.UI_SMALL)
        chip.bind("<Button-1>", lambda _e: command(chip))
        return chip

    def _rebuild(self):
        for chip in self._chips:
            chip.destroy()
        self._chips = []
        for key, label in self.items:
            self._chips.append(self._chip(
                label, True, lambda _c, k=key: self.on_remove(k)))
        if self.on_more is not None:
            # Run the action after the click has finished.  The action
            # usually opens a popup owned by another widget, and the
            # popups' global click handler, which runs after this chip's
            # own binding, would otherwise close it again at once.
            self._chips.append(self._chip(
                self.more_text, False,
                lambda chip: self.after_idle(self.on_more, chip)))
        self._last_width = 0
        self._layout()

    def _layout(self):
        width = self.winfo_width()
        if width <= 1:
            width = 260
        if width == self._last_width:
            return
        self._last_width = width
        x = y = 0
        for chip in self._chips:
            cw = int(chip.cget("width"))
            if x and x + cw > width:
                x = 0
                y += 30
            chip.place(x=x, y=y)
            x += cw + 6
        height = (y + 26) if self._chips else 2
        if int(self.cget("height")) != height:
            self.configure(height=height)


class RangeSlider(Surface):
    """Two thumbs on a log-scaled track (attendance runs 1k to 1M)."""

    def __init__(self, parent: tk.Misc, minimum: float, maximum: float,
                 low: float, high: float,
                 on_change: Callable[[float, float, bool], None] | None = None,
                 *, height: int = 24, **kw):
        super().__init__(parent, height=height, **kw)
        self.minimum, self.maximum = minimum, maximum
        self.low, self.high = low, high
        self.on_change = on_change
        self._drag: str | None = None
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        self.configure(cursor="hand2")

    def _to_x(self, value: float) -> float:
        lo, hi = math.log10(self.minimum), math.log10(self.maximum)
        f = (math.log10(max(self.minimum, min(self.maximum, value))) - lo) / (hi - lo)
        return 10 + f * (self.w - 20)

    def _to_value(self, x: float) -> float:
        lo, hi = math.log10(self.minimum), math.log10(self.maximum)
        f = min(1.0, max(0.0, (x - 10) / max(1, self.w - 20)))
        return _nice(10 ** (lo + f * (hi - lo)))

    def set_values(self, low: float | None, high: float | None):
        self.low = self.minimum if low is None else low
        self.high = self.maximum if high is None else high
        self.paint()

    def _press(self, event):
        lx, hx = self._to_x(self.low), self._to_x(self.high)
        self._drag = "low" if abs(event.x - lx) <= abs(event.x - hx) else "high"
        self._move(event)

    def _move(self, event):
        if self._drag is None:
            return
        value = self._to_value(event.x)
        if self._drag == "low":
            self.low = min(value, self.high)
        else:
            self.high = max(value, self.low)
        self.paint()
        if self.on_change:
            self.on_change(self.low, self.high, False)

    def _release(self, _event=None):
        if self._drag is not None and self.on_change:
            self.on_change(self.low, self.high, True)
        self._drag = None

    def paint(self):
        self.delete("all")
        w, h = self.w, self.h
        cy = h / 2
        paint.place(self, 8, cy - 2, max(4, w - 16), 4, 2, "#222d55")
        lx, hx = self._to_x(self.low), self._to_x(self.high)
        if hx - lx >= 2:
            paint.place(self, lx, cy - 2, int(hx - lx), 4, 2, ("#5b3cf0", "#8a5cff"))
        for x in (lx, hx):
            self.create_image(x - 8, cy - 8, anchor="nw", image=paint.rounded(
                self, 16, 16, 8, "#7b54ff", border="#cfc2ff", border_width=2))


def _nice(value: float) -> float:
    """Round a slider value to two significant figures."""
    if value <= 0:
        return 0
    digits = int(math.floor(math.log10(value))) - 1
    step = 10 ** max(0, digits)
    return round(value / step) * step


# ---------------------------------------------------------------------------
# text input and dropdowns
# ---------------------------------------------------------------------------

class Field(Surface):
    """A rounded single-line input with an optional icon and placeholder.

    Keeps the old TextField's API: ``get``, ``set``, ``entry``, ``var``,
    ``on_change``, ``set_enabled``.
    """

    def __init__(self, parent: tk.Misc, *, placeholder: str = "",
                 value: str = "", icon: str | None = None,
                 on_change: Callable[[str], None] | None = None,
                 on_submit: Callable[[str], None] | None = None,
                 height: int = 32, width: int | None = None, fill: str = "#0d1733",
                 font_spec=None, justify: str = "left", **kw):
        kw2 = {"width": width} if width else {}
        super().__init__(parent, height=height, **kw2, **kw)
        self.placeholder = placeholder
        self.on_change = on_change
        self.icon = icon
        self.fill = fill
        self._focused = False
        self._showing_placeholder = False
        self.var = tk.StringVar(value=value)
        self.entry = tk.Entry(
            self, textvariable=self.var, bg=fill, fg=t.FG,
            font=font_spec or t.UI_SMALL, insertbackground=t.FG, relief="flat",
            bd=0, highlightthickness=0, disabledbackground=fill,
            disabledforeground=t.DISABLED, width=1, justify=justify,
        )
        left = 32 if icon else 10
        self._window = self.create_window(left, height / 2, window=self.entry,
                                          anchor="w")
        self._left = left
        self.entry.bind("<FocusIn>", self._focus_in)
        self.entry.bind("<FocusOut>", self._focus_out)
        if on_submit:
            self.entry.bind("<Return>", lambda _e: on_submit(self.get()))
        self.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self.var.trace_add("write", self._changed)
        self._show_placeholder()

    def paint(self):
        self.delete("bg")
        w, h = self.w, self.h
        border = "#5b6fd0" if self._focused else t.BORDER
        paint.place(self, 0, 0, w, h, 8, self.fill, border=border, tags="bg")
        if self.icon:
            icons.draw(self, self.icon, 11, h / 2 - 7.5, 15, t.FG_MUTED, 1.5,
                       tags="bg")
        self.tag_lower("bg")
        self.itemconfigure(self._window, width=max(10, w - self._left - 8))
        self.coords(self._window, self._left, h / 2)

    def _show_placeholder(self):
        if not self.placeholder or self.var.get():
            return
        self._showing_placeholder = True
        self.entry.configure(fg=t.FG_DIM)
        self.var.set(self.placeholder)

    def _focus_in(self, _event=None):
        self._focused = True
        if self._showing_placeholder:
            self._showing_placeholder = False
            self.var.set("")
            self.entry.configure(fg=t.FG)
        self.paint()

    def _focus_out(self, _event=None):
        self._focused = False
        if not self.var.get():
            self._show_placeholder()
        self.paint()

    def _changed(self, *_args):
        if self._showing_placeholder:
            return
        if self.on_change:
            self.on_change(self.get())

    def get(self) -> str:
        return "" if self._showing_placeholder else self.var.get().strip()

    def set(self, value: str):
        self._showing_placeholder = False
        self.entry.configure(fg=t.FG)
        self.var.set(value)
        if not value and self.focus_get() is not self.entry:
            self._show_placeholder()

    def set_enabled(self, enabled: bool):
        self.entry.configure(state="normal" if enabled else "disabled")


class PasswordField(Field):
    """A Field that masks what is typed but still shows its placeholder."""

    MASK = "\u2022"

    def _mask(self):
        self.entry.configure(show="" if self._showing_placeholder else self.MASK)

    def _show_placeholder(self):
        super()._show_placeholder()
        self._mask()

    def _focus_in(self, _event=None):
        super()._focus_in(_event)
        self._mask()

    def set(self, value: str):
        super().set(value)
        self._mask()

    def get(self) -> str:
        # Passwords keep their spaces; only the placeholder reads as empty.
        return "" if self._showing_placeholder else self.var.get()


class NumberField(Field):
    """A Field that holds a number, with arrow-key and wheel stepping."""

    def __init__(self, parent: tk.Misc, *, value: float = 0, minimum: float = 0,
                 maximum: float = 999, step: float = 1, decimals: int = 0,
                 **kw):
        self.minimum, self.maximum, self.step = minimum, maximum, step
        self.decimals = decimals
        kw.setdefault("justify", "right")
        super().__init__(parent, value=self._fmt(value), **kw)
        self.entry.bind("<Up>", lambda _e: self.bump(1))
        self.entry.bind("<Down>", lambda _e: self.bump(-1))
        wheel(self.entry, lambda step: self.bump(-step))

    def _fmt(self, value: float) -> str:
        return f"{value:.{self.decimals}f}" if self.decimals else str(int(value))

    def value(self) -> float:
        try:
            return float(self.get().replace(",", ""))
        except ValueError:
            return self.minimum

    def bump(self, direction: int):
        new = min(self.maximum, max(self.minimum,
                                    self.value() + direction * self.step))
        self.set(self._fmt(new))


class Dropdown(Surface):
    """A read-only choice: icon, current label, chevron, popup list.

    Keeps the old Select's API: ``options``, ``value``, ``get``, ``set``,
    ``set_options``, ``label_for``, ``open``.
    """

    def __init__(self, parent: tk.Misc, options, value: str | None = None,
                 on_change: Callable[[str], None] | None = None, *,
                 icon: str | None = None, icon_color: str | None = None,
                 height: int = 32, width: int | None = None,
                 fill: str = "#0d1733", font_spec=None, popup_width: int | None = None,
                 kind: str = "field", **kw):
        kw2 = {"width": width} if width else {}
        super().__init__(parent, height=height, **kw2, **kw)
        self.on_change = on_change
        self.icon = icon
        self.icon_color = icon_color
        self.fill = fill
        self.kind = kind
        self.font_spec = font_spec or t.UI_SMALL
        self.popup_width = popup_width
        self._hover = False
        self.set_options(options, value, notify=False, redraw=False)
        self.bind("<Button-1>", lambda _e: self.open())
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.configure(cursor="hand2")

    def set_options(self, options, value=None, notify=True, redraw=True):
        self.options: list[tuple[str, str]] = [
            (o, o) if isinstance(o, str) else tuple(o) for o in options]
        keys = [key for key, _ in self.options]
        if value is None or value not in keys:
            value = self.options[0][0] if self.options else ""
        self.value = value
        if redraw:
            self.paint()
        if notify and self.on_change:
            self.on_change(value)

    def label_for(self, key: str) -> str:
        for option_key, label in self.options:
            if option_key == key:
                return label
        return key

    def get(self) -> str:
        return self.value

    def set(self, key: str, notify: bool = False):
        self.value = key
        self.paint()
        if notify and self.on_change:
            self.on_change(key)

    def _set_hover(self, on: bool):
        if on != self._hover:
            self._hover = on
            self.paint()

    def open(self):
        popup = Popup(self, self.popup_width or max(180, self.w))
        for key, label in self.options:
            popup.add(label, lambda k=key: self.set(k, notify=True),
                      checked=None, icon="check" if key == self.value else None,
                      color=t.FG if key == self.value else t.FG_HEADING)
        popup.show(self)

    def paint(self):
        self.delete("all")
        w, h = self.w, self.h
        fill = self.fill
        border = "#4a5ca8" if self._hover else t.BORDER
        if self.kind == "accent":
            border = "#6a5cf0" if not self._hover else "#8f7dff"
        paint.place(self, 0, 0, w, h, 8, fill, border=border)
        x = 11
        if self.icon:
            icons.draw(self, self.icon, x, h / 2 - 8, 16,
                       self.icon_color or t.FG_MUTED, 1.6)
            x += 26
        label = elide(self.font_spec, self.label_for(self.value), w - x - 30)
        self.create_text(x, h / 2, text=label, fill=t.FG, font=self.font_spec,
                         anchor="w")
        icons.draw(self, "chevron-down", w - 24, h / 2 - 6, 12, t.FG_MUTED, 1.6)


class MultiSelect(Dropdown):
    """A dropdown whose popup is a checklist (event types, states)."""

    def __init__(self, parent: tk.Misc, options, selected: Iterable[str] = (),
                 on_change: Callable[[list[str]], None] | None = None, *,
                 all_label: str = "All", **kw):
        self.selected: list[str] = list(selected)
        self.all_label = all_label
        self.on_multi = on_change
        super().__init__(parent, options, None, None, **kw)

    def label_for(self, key: str) -> str:            # the closed label
        if not self.selected:
            return self.all_label
        labels = [label for k, label in self.options if k in self.selected]
        if len(labels) <= 2:
            return ", ".join(labels)
        return f"{len(labels)} selected"

    def ordered(self) -> list[str]:
        return [key for key, _ in self.options if key in self.selected]

    def set_selected(self, keys: Iterable[str], notify: bool = False):
        self.selected = [k for k in keys if k in dict(self.options)]
        self.paint()
        if notify and self.on_multi:
            self.on_multi(self.ordered())

    def toggle(self, key: str):
        if key in self.selected:
            self.selected.remove(key)
        else:
            self.selected.append(key)
        self.paint()
        if self.on_multi:
            self.on_multi(self.ordered())

    def open(self):
        popup = Popup(self, self.popup_width or max(220, self.w), max_height=380)

        def build():
            popup.clear()
            popup.add(self.all_label, lambda: (self.set_selected([], True),
                                               build(), popup.refit()),
                      checked=not self.selected, keep_open=True)
            popup.separator()
            for key, label in self.options:
                popup.add(label, lambda k=key: (self.toggle(k), build(),
                                                popup.refit()),
                          checked=key in self.selected, keep_open=True)

        build()
        popup.show(self)


class Divider(tk.Frame):
    def __init__(self, parent: tk.Misc, color: str = t.BORDER_SOFT, **kw):
        super().__init__(parent, bg=color, height=1, **kw)


class Label(tk.Label):
    def __init__(self, parent: tk.Misc, text: str = "", *, fg: str = t.FG_HEADING,
                 font_spec=None, **kw):
        super().__init__(parent, text=text, bg=kw.pop("bg", parent_bg(parent)),
                         fg=fg, font=font_spec or t.UI_SMALL, anchor="w", **kw)
