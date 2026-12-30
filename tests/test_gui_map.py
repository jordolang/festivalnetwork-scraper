"""The Map tab: projection maths, the tile loader and the panel itself."""

from __future__ import annotations

import struct
import time
import tkinter
import zlib

import pytest

from fnscraper import config
from fnscraper.gui import mapview
from fnscraper.gui.us_states import outlines


def _png(color=(200, 220, 240)) -> bytes:
    """A real 256x256 PNG, built by hand so the test needs no imaging library."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    raw = b"".join(b"\x00" + bytes(color) * 256 for _ in range(256))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# -- maths ---------------------------------------------------------------

def test_world_projection_round_trips():
    for lat, lon in ((39.94, -82.01), (25.76, -80.19), (47.6, -122.3), (0, 0)):
        x, y = mapview.to_world(lat, lon, 9)
        back = mapview.from_world(x, y, 9)
        assert back == pytest.approx((lat, lon), abs=1e-6)


def test_fit_zoom_keeps_every_point_on_screen():
    points = [(39.94, -82.01), (42.13, -80.08), (38.25, -85.76), (35.2, -80.8)]
    zoom, lat, lon = mapview.fit_zoom(points, 1000, 700)
    cx, cy = mapview.to_world(lat, lon, zoom)
    for p_lat, p_lon in points:
        x, y = mapview.to_world(p_lat, p_lon, zoom)
        assert abs(x - cx) < 500 and abs(y - cy) < 350
    # one level deeper would push something off the edge
    deeper = zoom + 1
    cx, cy = mapview.to_world(lat, lon, deeper)
    assert any(abs(mapview.to_world(a, b, deeper)[0] - cx) > 500 - 48
               or abs(mapview.to_world(a, b, deeper)[1] - cy) > 350 - 48
               for a, b in points)


def test_miles_per_pixel_matches_known_scale():
    # Web Mercator at zoom 0 and the equator: one pixel is ~97.3 miles.
    assert mapview.miles_per_pixel(0, 0) == pytest.approx(97.3, rel=0.01)


def test_state_outlines_cover_the_lower_48():
    lines = outlines()
    assert len(lines) > 300
    lons = [lon for _, line in lines for lon, _ in line]
    lats = [lat for _, line in lines for _, lat in line]
    assert min(lons) < -124 and max(lons) > -67 and min(lats) < 25 and max(lats) > 49
    assert any(shared for shared, _ in lines) and any(not s for s, _ in lines)


# -- tile loader -----------------------------------------------------------

def _wait(loader, count=1, timeout=3.0):
    got, deadline = [], time.monotonic() + timeout
    while len(got) < count and time.monotonic() < deadline:
        try:
            got.append(loader.done.get(timeout=0.05))
        except Exception:                      # noqa: BLE001 - queue.Empty
            pass
    return got


def test_tiles_are_fetched_once_then_served_from_disk(tmp_path, monkeypatch):
    monkeypatch.delenv(mapview.ENV_OFFLINE, raising=False)
    calls = []
    png = _png()

    def fetch(url):
        calls.append(url)
        return png

    loader = mapview.TileLoader(tmp_path, workers=2, fetch=fetch)
    key = ("streets", 6, 17, 24)
    loader.request(key)
    assert _wait(loader) == [(key, png)]
    assert calls == ["https://tile.openstreetmap.org/6/17/24.png"]
    assert loader.cache_path(key).read_bytes() == png

    again = mapview.TileLoader(tmp_path, workers=1,
                               fetch=lambda url: pytest.fail("refetched"))
    again.request(key)
    assert _wait(again) == [(key, png)]


def test_a_failed_tile_marks_the_map_offline_and_is_not_hammered(tmp_path, monkeypatch):
    monkeypatch.delenv(mapview.ENV_OFFLINE, raising=False)
    calls = []

    def fetch(url):
        calls.append(url)
        raise OSError("no network")

    loader = mapview.TileLoader(tmp_path, workers=1, fetch=fetch)
    key = ("dark", 5, 8, 12)
    loader.request(key)
    assert _wait(loader) == [(key, None)]
    assert loader.online is False
    loader.request(key)                        # within the retry window
    time.sleep(0.1)
    assert len(calls) == 1


def test_offline_mode_and_outline_style_never_fetch(tmp_path, monkeypatch):
    monkeypatch.setenv(mapview.ENV_OFFLINE, "1")
    loader = mapview.TileLoader(tmp_path, fetch=lambda url: pytest.fail("fetched"))
    loader.request(("streets", 5, 8, 12))
    monkeypatch.delenv(mapview.ENV_OFFLINE)
    loader = mapview.TileLoader(tmp_path, fetch=lambda url: pytest.fail("fetched"))
    loader.request(("offline", 5, 8, 12))
    assert not loader.busy


# -- the panel ---------------------------------------------------------------

@pytest.fixture
def root():
    try:
        tk = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"no display for Tk: {exc}")
    tk.geometry("1000x700")
    yield tk
    tk.destroy()


def _rows():
    from fnscraper.gui import demo, viewmodel as vm
    return vm.build_rows(demo.sample_results())


class _FakeLoader(mapview.TileLoader):
    def __init__(self, tmp_path):
        super().__init__(tmp_path, workers=1, fetch=lambda url: _png())
        self.offline = False
        self.requested = []

    def request(self, key):
        self.requested.append(key)
        super().request(key)


def _panel(root, tmp_path, monkeypatch, style="streets"):
    from fnscraper.gui import paths
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path / "config")
    monkeypatch.delenv(mapview.ENV_OFFLINE, raising=False)
    picked = []
    panel = mapview.MapPanel(root, picked.append, loader=_FakeLoader(tmp_path),
                             style=style)
    panel.pack(fill="both", expand=True)
    root.update()
    return panel, picked


def test_the_panel_draws_tiles_pins_and_home(root, tmp_path, monkeypatch):
    panel, _picked = _panel(root, tmp_path, monkeypatch)
    rows = _rows()
    panel.set_rows(rows)
    root.update()
    assert panel.loader.requested, "no tiles were asked for"
    deadline = time.monotonic() + 3
    while not panel.canvas.find_withtag("tile") and time.monotonic() < deadline:
        root.update()
        time.sleep(0.02)
    assert panel.canvas.find_withtag("tile"), "fetched tiles never drawn"
    assert panel.canvas.find_withtag("outline")
    located = [r for r in rows if r.event.lat is not None]
    assert len(panel._points) == len(located)
    hx, hy = panel.project(config.HOME_LAT, config.HOME_LON)
    width, height = panel.canvas.winfo_width(), panel.canvas.winfo_height()
    assert 0 < hx < width and 0 < hy < height


def test_clicking_a_pin_selects_the_show(root, tmp_path, monkeypatch):
    panel, picked = _panel(root, tmp_path, monkeypatch, style="offline")
    panel.set_rows(_rows())
    root.update()
    x, y, row = panel._points[-1]
    event = type("E", (), {"x": int(x), "y": int(y)})()
    panel._press(event)
    panel._release(event)
    assert picked == [row]
    assert panel.selected_key == row.key


def test_dragging_pans_and_zooming_keeps_the_cursor_point(root, tmp_path, monkeypatch):
    panel, picked = _panel(root, tmp_path, monkeypatch, style="offline")
    panel.set_rows(_rows())
    root.update()
    before = panel.center
    E = type("E", (), {})
    for x in (300, 320, 360, 400):
        e = E(); e.x, e.y = x, 300
        (panel._press if x == 300 else panel._motion)(e)
    panel._release(e)
    assert picked == []
    assert panel.center != before and panel.auto_fit is False

    lat, lon = config.HOME_LAT, config.HOME_LON
    ax, ay = panel.project(lat, lon)
    zoom = panel.zoom
    panel.zoom_by(1, (ax, ay))
    assert panel.zoom == zoom + 1
    assert panel.project(lat, lon) == pytest.approx((ax, ay), abs=0.5)

    panel.fit()
    assert panel.auto_fit is True


def test_the_chosen_style_is_remembered(root, tmp_path, monkeypatch):
    panel, _ = _panel(root, tmp_path, monkeypatch, style="streets")
    panel.set_style("dark")
    assert mapview._load_style() == "dark"
    assert panel.style_tabs.active == "dark"
