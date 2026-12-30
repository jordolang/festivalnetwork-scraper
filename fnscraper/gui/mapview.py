"""The Map tab: a real, pannable map with every located show pinned on it.

The base map is drawn in two layers:

* US state outlines that ship inside the app (:mod:`.us_states`), so the
  map is never blank — offline, behind a firewall, or while tiles load;
* web map tiles (OpenStreetMap or CARTO's dark style), fetched on worker
  threads and cached on disk so a map you have looked at once opens
  instantly and offline the next time.

Tk is not thread-safe, so the workers only move bytes: they hand finished
tiles back through a queue, and the panel turns them into images on the
main thread when it polls.
"""

from __future__ import annotations

import base64
import json
import math
import os
import queue
import threading
import time
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Sequence

from .. import config
from . import paths, theme as t
from .us_states import outlines
from .viewmodel import Row, format_value
from .widgets import FlatButton, TabBar, Tooltip, bind_wheel

TILE = 256
MIN_ZOOM, MAX_ZOOM = 3, 15
FIT_MAX_ZOOM = 11
MILES_PER_METER = 1 / 1609.344
EARTH_CIRCUMFERENCE_M = 40_075_016.686
MAX_LAT = 85.05112878

# Set to 1 to keep the map from touching the network (tests, metered links).
ENV_OFFLINE = "FNSCRAPER_MAP_OFFLINE"


class TileStyle:
    def __init__(self, key: str, label: str, url: str | None, credit: str,
                 *, dark: bool = True):
        self.key, self.label, self.url, self.credit = key, label, url, credit
        self.dark = dark


STYLES: dict[str, TileStyle] = {
    "streets": TileStyle(
        "streets", "Streets", "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors", dark=False),
    "dark": TileStyle(
        "dark", "Dark", "https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors © CARTO"),
    "offline": TileStyle(
        "offline", "Outline", None, "State lines: US Census Bureau"),
}
DEFAULT_STYLE = "streets"


# ---------------------------------------------------------------------------
# Web Mercator
# ---------------------------------------------------------------------------

def world_size(zoom: float) -> float:
    return TILE * (2 ** zoom)


def to_world(lat: float, lon: float, zoom: float) -> tuple[float, float]:
    """Latitude/longitude to Web Mercator pixels at ``zoom``."""
    size = world_size(zoom)
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    s = math.sin(math.radians(lat))
    x = (lon + 180.0) / 360.0 * size
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * size
    return x, y


def from_world(x: float, y: float, zoom: float) -> tuple[float, float]:
    size = world_size(zoom)
    lon = x / size * 360.0 - 180.0
    n = math.pi - 2 * math.pi * y / size
    lat = math.degrees(math.atan(math.sinh(n)))
    return lat, lon


def miles_per_pixel(lat: float, zoom: float) -> float:
    return (EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat))
            / world_size(zoom) * MILES_PER_METER)


def fit_zoom(points: Sequence[tuple[float, float]], width: int, height: int,
             margin: int = 48) -> tuple[int, float, float]:
    """The deepest zoom showing every (lat, lon), and the centre to use."""
    xs, ys = zip(*(to_world(lat, lon, 0) for lat, lon in points))
    span_x = max(max(xs) - min(xs), 1e-6)
    span_y = max(max(ys) - min(ys), 1e-6)
    usable_w = max(width - 2 * margin, 40)
    usable_h = max(height - 2 * margin, 40)
    zoom = math.floor(math.log2(min(usable_w / span_x, usable_h / span_y)))
    zoom = max(MIN_ZOOM, min(FIT_MAX_ZOOM, zoom))
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    lat, lon = from_world(cx, cy, 0)
    return zoom, lat, lon


_WORLD_OUTLINES: list | None = None


def _world_outlines():
    """State outlines as flat zoom-0 world pixel lists, with bounding boxes."""
    global _WORLD_OUTLINES
    if _WORLD_OUTLINES is None:
        result = []
        for is_state_line, line in outlines():
            flat: list[float] = []
            for lon, lat in line:
                flat += to_world(lat, lon, 0)
            xs, ys = flat[0::2], flat[1::2]
            result.append((is_state_line, flat, (min(xs), min(ys), max(xs), max(ys))))
        _WORLD_OUTLINES = result
    return _WORLD_OUTLINES


# ---------------------------------------------------------------------------
# tile fetching
# ---------------------------------------------------------------------------

TileKey = tuple[str, int, int, int]          # style, z, x, y


def _http_fetch(url: str) -> bytes | None:
    import requests
    response = requests.get(url, timeout=12,
                            headers={"User-Agent": config.USER_AGENT})
    if response.status_code != 200:
        return None
    data = response.content
    return data if data[:8] == b"\x89PNG\r\n\x1a\n" else None


class TileLoader:
    """Fetches tiles on daemon threads, newest request first, with a disk cache.

    ``fetch`` is injectable so tests never touch the network.
    """

    MAX_AGE = 30 * 24 * 3600          # re-download tiles older than a month
    RETRY_AFTER = 45.0                # seconds before retrying a failed tile

    def __init__(self, cache_root: Path | None = None, *, workers: int = 4,
                 fetch: Callable[[str], bytes | None] | None = None):
        self.cache_root = Path(cache_root or paths.cache_dir() / "map-tiles")
        self.fetch = fetch or _http_fetch
        self.done: "queue.Queue[tuple[TileKey, bytes | None]]" = queue.Queue()
        self._work: "queue.LifoQueue[TileKey]" = queue.LifoQueue()
        self._pending: set[TileKey] = set()
        self._failed: dict[TileKey, float] = {}
        self._flying: set[TileKey] = set()
        self._lock = threading.Lock()
        self.online = True
        self._threads = [threading.Thread(target=self._run, daemon=True,
                                          name=f"map-tiles-{i}")
                         for i in range(workers)]
        self._started = False
        self.offline = os.environ.get(ENV_OFFLINE, "") not in ("", "0")

    def cache_path(self, key: TileKey) -> Path:
        style, z, x, y = key
        return self.cache_root / style / str(z) / str(x) / f"{y}.png"

    def request(self, key: TileKey) -> None:
        if self.offline or STYLES[key[0]].url is None:
            return
        with self._lock:
            if key in self._pending:
                return
            failed = self._failed.get(key)
            if failed is not None and time.monotonic() - failed < self.RETRY_AFTER:
                return
            self._pending.add(key)
        if not self._started:
            self._started = True
            for thread in self._threads:
                thread.start()
        self._work.put(key)

    def forget_pending(self, keep: set[TileKey]) -> None:
        """Drop queued requests for tiles that scrolled out of view."""
        with self._lock:
            self._pending &= keep | self._flying

    @property
    def busy(self) -> bool:
        return bool(self._pending)

    def _run(self) -> None:
        while True:
            key = self._work.get()
            with self._lock:
                if key not in self._pending:
                    continue               # cancelled: scrolled away
                self._flying.add(key)
            data = None
            try:
                data = self._load(key)
            except Exception:              # noqa: BLE001 - network, disk, anything
                data = None
            with self._lock:
                self._pending.discard(key)
                self._flying.discard(key)
                if data is None:
                    self._failed[key] = time.monotonic()
                else:
                    self._failed.pop(key, None)
            self.done.put((key, data))

    def _load(self, key: TileKey) -> bytes | None:
        path = self.cache_path(key)
        cached = None
        try:
            if path.exists():
                cached = path.read_bytes()
                if time.time() - path.stat().st_mtime < self.MAX_AGE:
                    return cached
        except OSError:
            cached = None
        style, z, x, y = key
        try:
            data = self.fetch(STYLES[style].url.format(z=z, x=x, y=y))
        except Exception:                  # noqa: BLE001
            data = None
        if data is None:
            self.online = False
            return cached                  # a stale tile beats no tile
        self.online = True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            pass
        return data


# ---------------------------------------------------------------------------
# the panel
# ---------------------------------------------------------------------------

def _prefs_file() -> Path:
    return paths.config_dir() / "map-view.json"


def _load_style() -> str:
    try:
        style = json.loads(_prefs_file().read_text()).get("style")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_STYLE
    return style if style in STYLES else DEFAULT_STYLE


def _save_style(style: str) -> None:
    try:
        path = _prefs_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"style": style}))
    except OSError:
        pass


class MapPanel(tk.Frame):
    """Every located result pinned on a pannable, zoomable map."""

    IMAGE_CACHE = 320            # decoded tiles kept in memory

    def __init__(self, parent: tk.Misc,
                 on_select: Callable[[Row], None] | None = None, *,
                 loader: TileLoader | None = None, style: str | None = None,
                 **kw):
        super().__init__(parent, bg=t.BG, **kw)
        self.rows: list[Row] = []
        self.on_select = on_select
        self.loader = loader or TileLoader()
        self.style = style if style in STYLES else _load_style()
        self.zoom = 6
        self.center = (config.HOME_LAT, config.HOME_LON)
        self.auto_fit = True
        self.selected_key: str | None = None
        self._images: OrderedDict[TileKey, tk.PhotoImage] = OrderedDict()
        self._points: list[tuple[float, float, Row]] = []
        self._drag: tuple[int, int] | None = None
        self._dragged = False
        self._redraw_job: str | None = None
        self._poll_job: str | None = None
        self._wheel_at = 0.0
        self._wheel_sum = 0
        self._tip: list[int] = []

        self._build_bar()
        self.canvas = tk.Canvas(self, bg=self._sea(), highlightthickness=0,
                                bd=0, cursor="fleur")
        self.canvas.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        c = self.canvas
        c.bind("<Configure>", self._on_configure)
        c.bind("<Motion>", self._hover)
        c.bind("<Leave>", lambda _e: self._clear_tip())
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._motion)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Double-Button-1>", self._double)
        bind_wheel(c, self._wheel)

    # -- toolbar -------------------------------------------------------
    def _build_bar(self):
        bar = tk.Frame(self, bg=t.BG)
        bar.pack(fill="x", padx=12, pady=(10, 6))
        self.style_tabs = TabBar(bar, [(s.key, s.label) for s in STYLES.values()],
                                 self.set_style, bg=t.BG, active=self.style,
                                 padx=10, pady=6)
        self.style_tabs.pack(side="left")
        zoom_in = FlatButton(bar, "+", lambda: self.zoom_by(1), padx=9, pady=3)
        zoom_out = FlatButton(bar, "−", lambda: self.zoom_by(-1), padx=9, pady=3)
        fit = FlatButton(bar, "Fit all", self.fit, icon="map", padx=9, pady=3)
        home = FlatButton(bar, "Home", self.go_home, icon="pin", padx=9, pady=3)
        for widget in (zoom_in, zoom_out, fit, home):
            widget.pack(side="left", padx=(8 if widget is zoom_in else 4, 0))
        Tooltip(zoom_in, "Zoom in (or scroll / double-click the map)")
        Tooltip(zoom_out, "Zoom out")
        Tooltip(fit, "Show every located show")
        Tooltip(home, f"Centre on {config.HOME_NAME}")
        self.summary = tk.Label(bar, text="", bg=t.BG, fg=t.FG_MUTED,
                                font=t.UI_SMALL)
        self.summary.pack(side="right")

    def _sea(self) -> str:
        return "#0c1a33" if STYLES[self.style].dark else "#e4e2dc"

    # -- public API ----------------------------------------------------
    def set_rows(self, rows: Sequence[Row]):
        self.rows = [r for r in rows
                     if r.event.lat is not None and r.event.lon is not None]
        self.summary.configure(
            text=f"{len(self.rows):,} located shows · pin size = attendance")
        if self.auto_fit:
            self.fit()
        else:
            self.redraw()

    def set_style(self, style: str):
        if style not in STYLES or style == self.style:
            return
        self.style = style
        _save_style(style)
        self.canvas.configure(bg=self._sea())
        if self.style_tabs.active != style:
            self.style_tabs.select(style)
        self.redraw()

    def fit(self):
        width, height = self._size()
        points = [(config.HOME_LAT, config.HOME_LON)]
        points += [(r.event.lat, r.event.lon) for r in self.rows]
        if len(points) == 1:
            self.zoom, self.center = 7, points[0]
        else:
            self.zoom, *center = fit_zoom(points, width, height)
            self.center = tuple(center)
        self.auto_fit = True
        self.redraw()

    def go_home(self):
        self.center = (config.HOME_LAT, config.HOME_LON)
        self.zoom = max(self.zoom, 7)
        self.auto_fit = False
        self.redraw()

    def zoom_by(self, steps: int, anchor: tuple[float, float] | None = None):
        new = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom + steps))
        if new == self.zoom:
            return
        width, height = self._size()
        ax, ay = anchor if anchor else (width / 2, height / 2)
        # keep the point under the cursor where it is
        cx, cy = to_world(*self.center, self.zoom)
        wx, wy = cx + ax - width / 2, cy + ay - height / 2
        lat, lon = from_world(wx, wy, self.zoom)
        self.zoom = new
        nx, ny = to_world(lat, lon, new)
        self.center = from_world(nx - ax + width / 2, ny - ay + height / 2, new)
        self.auto_fit = False
        self.redraw()

    # -- geometry ------------------------------------------------------
    def _size(self) -> tuple[int, int]:
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 40 or height < 40:
            width, height = 900, 600          # not laid out yet
        return width, height

    def _origin(self) -> tuple[float, float]:
        """World pixel at the canvas's top-left corner."""
        width, height = self._size()
        cx, cy = to_world(*self.center, self.zoom)
        return cx - width / 2, cy - height / 2

    def project(self, lat: float, lon: float) -> tuple[float, float]:
        ox, oy = self._origin()
        x, y = to_world(lat, lon, self.zoom)
        return x - ox, y - oy

    # -- drawing -------------------------------------------------------
    def _on_configure(self, _event):
        if self.auto_fit:
            self.fit()
        else:
            self.redraw_soon()

    def redraw_soon(self):
        if self._redraw_job is None:
            self._redraw_job = self.after(16, self.redraw)

    def redraw(self):
        if self._redraw_job is not None:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
            self._redraw_job = None
        c = self.canvas
        c.delete("all")
        self._tip = []
        self._points = []
        width, height = c.winfo_width(), c.winfo_height()
        if width < 40 or height < 40:
            return
        self._draw_outlines(width, height)
        self._draw_tiles(width, height)
        self._draw_rings()
        self._draw_pins()
        self._draw_home()
        self._draw_overlay(width, height)
        if not self.rows:
            box = c.create_text(width / 2, 30,
                                text="No located shows yet. Run a scrape, or "
                                     "load a saved results file.",
                                fill=t.FG, font=t.UI_SMALL)
            self._backdrop(box)

    def _draw_outlines(self, width: int, height: int):
        style = STYLES[self.style]
        state_color = "#3a4f86" if style.dark else "#9aa7b8"
        coast_color = "#5a74b8" if style.dark else "#6b7a90"
        land = "#13203f" if style.dark else "#f2efe9"
        ox, oy = self._origin()
        # a land backdrop for the lower 48, so the sea colour reads as sea
        if self.style == "offline":
            x0, y0 = to_world(49.5, -125.0, self.zoom)
            x1, y1 = to_world(24.3, -66.8, self.zoom)
            self.canvas.create_rectangle(x0 - ox, y0 - oy, x1 - ox, y1 - oy,
                                         fill=land, outline="")
        scale = 2 ** self.zoom
        for is_state_line, line, (bx0, by0, bx1, by1) in _world_outlines():
            if (bx1 * scale - ox < -20 or bx0 * scale - ox > width + 20
                    or by1 * scale - oy < -20 or by0 * scale - oy > height + 20):
                continue
            coords = [v * scale - (ox if i % 2 == 0 else oy)
                      for i, v in enumerate(line)]
            self.canvas.create_line(
                *coords, fill=state_color if is_state_line else coast_color,
                width=1, dash=(4, 3) if is_state_line else None,
                tags=("outline",))

    def _draw_tiles(self, width: int, height: int):
        style = STYLES[self.style]
        if style.url is None:
            return
        z = int(self.zoom)
        n = 2 ** z
        ox, oy = self._origin()
        first_x, last_x = math.floor(ox / TILE), math.floor((ox + width) / TILE)
        first_y = max(0, math.floor(oy / TILE))
        last_y = min(n - 1, math.floor((oy + height) / TILE))
        wanted: set[TileKey] = set()
        for ty in range(first_y, last_y + 1):
            for tx in range(first_x, last_x + 1):
                key = (style.key, z, tx % n, ty)
                wanted.add(key)
                image = self._images.get(key)
                if image is not None:
                    self._images.move_to_end(key)
                    self.canvas.create_image(tx * TILE - ox, ty * TILE - oy,
                                             image=image, anchor="nw",
                                             tags=("tile",))
                else:
                    self.loader.request(key)
        self.loader.forget_pending(wanted)
        if self.loader.busy:
            self._schedule_poll()

    def _draw_rings(self):
        hx, hy = self.project(config.HOME_LAT, config.HOME_LON)
        scale = miles_per_pixel(config.HOME_LAT, self.zoom)
        dark = STYLES[self.style].dark
        rings = ((5, "#5b8cff" if dark else "#2856c7"),
                 (10, "#2fd6a0" if dark else "#11845f"),
                 (15, "#f4a13a" if dark else "#b3620c"))
        for hours, color in rings:
            miles = hours * config.AVG_MPH / config.ROAD_CIRCUITY
            radius = miles / scale
            self.canvas.create_oval(hx - radius, hy - radius, hx + radius,
                                    hy + radius, outline=color, width=1.5,
                                    dash=(5, 4))
            label = self.canvas.create_text(hx, hy - radius, text=f"{hours} h drive",
                                            fill=color, font=t.UI_TINY_BOLD)
            self._backdrop(label, pad=2)

    def _draw_pins(self):
        width, height = self._size()
        for row in sorted(self.rows, key=lambda r: r.get("overall") or 0):
            x, y = self.project(row.event.lat, row.event.lon)
            if not (-20 < x < width + 20 and -20 < y < height + 20):
                continue
            score = row.get("overall") or 0
            attendance = row.get("attendance") or 0
            radius = 4 + min(7.0, math.sqrt(max(attendance, 1)) / 80)
            color = t.GREEN if score >= 60 else (t.AMBER if score >= 30 else "#8a94b8")
            if row.key == self.selected_key:
                self.canvas.create_oval(x - radius - 5, y - radius - 5,
                                        x + radius + 5, y + radius + 5,
                                        outline=t.FG, width=2)
            self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                    fill=color, outline="#0a1226", width=1.5)
            self._points.append((x, y, row))

    def _draw_home(self):
        hx, hy = self.project(config.HOME_LAT, config.HOME_LON)
        c = self.canvas
        c.create_oval(hx - 7, hy - 7, hx + 7, hy + 7, fill=t.ACCENT,
                      outline="white", width=2)
        label = c.create_text(hx, hy + 12, text=config.HOME_NAME, fill=t.FG,
                              font=t.UI_TINY_BOLD, anchor="n")
        self._backdrop(label)

    def _draw_overlay(self, width: int, height: int):
        c = self.canvas
        legend = [("Strong score", t.GREEN), ("Middling", t.AMBER),
                  ("Weak / unprofitable", "#8a94b8"), ("Home", t.ACCENT)]
        box_h = 14 + 17 * len(legend)
        c.create_rectangle(10, height - box_h - 10, 168, height - 10,
                           fill=t.BG_POPUP, outline=t.BORDER, tags=("overlay",))
        for index, (label, color) in enumerate(legend):
            y = height - box_h + 4 + index * 17
            c.create_oval(20, y - 5, 30, y + 5, fill=color, outline="",
                          tags=("overlay",))
            c.create_text(38, y, text=label, fill=t.FG_MUTED, font=t.UI_TINY,
                          anchor="w", tags=("overlay",))
        credit = STYLES[self.style].credit
        if STYLES[self.style].url and not self.loader.online:
            credit = "Map tiles unavailable (offline?) · showing state lines"
        text = c.create_text(width - 8, height - 6, text=credit, fill=t.FG_MUTED,
                             font=t.UI_TINY, anchor="se", tags=("overlay",))
        self._backdrop(text, pad=3, tags=("overlay",))

    def _backdrop(self, item: int, pad: int = 4, tags: tuple = ()):
        box = self.canvas.bbox(item)
        if box:
            back = self.canvas.create_rectangle(
                box[0] - pad, box[1] - pad + 1, box[2] + pad, box[3] + pad - 1,
                fill=t.BG_POPUP, outline="", tags=tags)
            self.canvas.tag_lower(back, item)

    # -- tiles arriving ------------------------------------------------
    def _schedule_poll(self):
        if self._poll_job is None:
            self._poll_job = self.after(60, self._poll)

    def _poll(self):
        self._poll_job = None
        fresh = False
        while True:
            try:
                key, data = self.loader.done.get_nowait()
            except queue.Empty:
                break
            if data is None or key in self._images:
                fresh = fresh or data is None
                continue
            try:
                image = tk.PhotoImage(master=self.canvas,
                                      data=base64.b64encode(data).decode("ascii"),
                                      format="png")
            except tk.TclError:
                continue
            self._images[key] = image
            while len(self._images) > self.IMAGE_CACHE:
                self._images.popitem(last=False)
            fresh = True
        if fresh and self._drag is None:
            self.redraw()
        elif self.loader.busy or fresh:
            self._schedule_poll()

    # -- interaction ---------------------------------------------------
    def _press(self, event):
        self._drag = (event.x, event.y)
        self._dragged = False
        self._clear_tip()

    def _motion(self, event):
        if self._drag is None:
            return
        dx, dy = event.x - self._drag[0], event.y - self._drag[1]
        if not self._dragged and abs(dx) + abs(dy) < 4:
            return
        self._dragged = True
        self._drag = (event.x, event.y)
        self.canvas.move("all", dx, dy)
        self.canvas.move("overlay", -dx, -dy)
        cx, cy = to_world(*self.center, self.zoom)
        self.center = from_world(cx - dx, cy - dy, self.zoom)
        self.auto_fit = False
        if self._redraw_job is None:
            self._redraw_job = self.after(90, self._redraw_while_dragging)

    def _redraw_while_dragging(self):
        self._redraw_job = None
        self.redraw()

    def _release(self, event):
        dragged = self._dragged
        self._drag = None
        self._dragged = False
        if dragged:
            self.redraw()
            return
        row = self._nearest(event)
        if row is not None:
            self.selected_key = row.key
            self.redraw()
            if self.on_select:
                self.on_select(row)

    def _double(self, event):
        if self._nearest(event) is None:
            self.zoom_by(1, (event.x, event.y))

    def _wheel(self, step: int):
        # Trackpads send a burst of small events; one zoom step per burst.
        now = time.monotonic()
        if now - self._wheel_at < 0.18:
            return
        self._wheel_at = now
        x = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        y = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        self.zoom_by(-1 if step > 0 else 1, (x, y))

    def _nearest(self, event) -> Row | None:
        best, best_distance = None, 12.0
        for x, y, row in self._points:
            distance = math.hypot(event.x - x, event.y - y)
            if distance <= best_distance:
                best, best_distance = row, distance
        return best

    def _clear_tip(self):
        for item in self._tip:
            self.canvas.delete(item)
        self._tip = []

    def _hover(self, event):
        if self._drag is not None:
            return
        self._clear_tip()
        row = self._nearest(event)
        self.canvas.configure(cursor="hand2" if row else "fleur")
        if row is None:
            return
        distance = row.get("distance_miles")
        where = f"{row.event.city}, {row.event.state}"
        if distance:
            where += f" · {distance:,.0f} mi"
        text = (f"{row.event.name}\n{where} · {row.text('dates')}\n"
                f"Score {row.text('overall')} · profit "
                f"{format_value('money', row.get('est_profit'))}\nClick for details")
        width, _height = self._size()
        anchor = "nw" if event.x < width - 260 else "ne"
        offset = 14 if anchor == "nw" else -14
        item = self.canvas.create_text(event.x + offset, event.y + 10, text=text,
                                       fill=t.FG, font=t.UI_TINY, anchor=anchor,
                                       justify="left")
        box = self.canvas.bbox(item)
        back = self.canvas.create_rectangle(box[0] - 7, box[1] - 5, box[2] + 7,
                                            box[3] + 5, fill=t.BG_POPUP,
                                            outline=t.BORDER)
        self.canvas.tag_lower(back, item)
        self._tip = [back, item]


__all__ = ["MapPanel", "TileLoader", "STYLES", "to_world", "from_world",
           "fit_zoom", "miles_per_pixel"]
