"""Anti-aliased rounded shapes, rendered to PNG in pure Python.

Tk's canvas draws polygons without anti-aliasing on Windows and X11, so a
"rounded" rectangle there is a staircase, and it has no gradients at all.
The dashboard's cards, pills and buttons need both.  Pillow would do it,
but Pillow publishes no universal2 macOS wheel, which the Mac build needs.

So this module rasterises the few shapes the window uses — a rounded
rectangle with a fill (flat or a two-stop gradient), an inner border and an
optional soft outer glow — straight into an RGBA PNG, which Tk 8.6 loads
natively.  Only the pixels near an edge are computed one at a time; every
other row is a precomputed run of bytes, so a 300×70 card costs about a
millisecond.  Images are cached by their exact parameters, and callers
round their sizes so a window drag reuses most of them.
"""

from __future__ import annotations

import base64
import math
import struct
import tkinter as tk
import zlib
from collections import OrderedDict
from typing import Sequence

CACHE_LIMIT = 600

_cache: "OrderedDict[tuple, tk.PhotoImage]" = OrderedDict()


def _rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    if len(color) == 3:
        color = "".join(c * 2 for c in color)
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def hex_color(rgb: Sequence[float]) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c)))) for c in rgb)


def mix(a: str, b: str, amount: float) -> str:
    """``a`` moved ``amount`` (0..1) of the way towards ``b``."""
    ra, rb = _rgb(a), _rgb(b)
    return hex_color([x + (y - x) * amount for x, y in zip(ra, rb)])


def _png(width: int, height: int, rows: list[bytes]) -> bytes:
    raw = b"".join(b"\x00" + row for row in rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


def _distance(px: float, py: float, x0: float, y0: float, x1: float, y1: float,
              r: float) -> float:
    """Signed distance from a pixel centre to a rounded rectangle's edge."""
    cx = min(max(px, x0 + r), x1 - r)
    cy = min(max(py, y0 + r), y1 - r)
    dx, dy = px - cx, py - cy
    if (x0 + r <= px <= x1 - r) or (y0 + r <= py <= y1 - r):
        # Straight edge: the distance to the nearest side.
        inside = min(px - x0, x1 - px, py - y0, y1 - py)
        if x0 <= px <= x1 and y0 <= py <= y1:
            return -inside
        return max(x0 - px, px - x1, y0 - py, py - y1, 0.0)
    return math.hypot(dx, dy) - r


def rounded_png(width: int, height: int, radius: float, fill: str | Sequence[str],
                *, border: str | None = None, border_width: float = 1.0,
                glow: str | None = None, glow_size: int = 0,
                glow_strength: float = 0.35, vertical: bool = False,
                fill_alpha: float = 1.0) -> bytes:
    """An RGBA PNG of a rounded rectangle ``width``×``height`` pixels.

    ``fill`` is one colour or a (from, to) pair for a left-to-right (or,
    with ``vertical``, top-to-bottom) gradient.  ``glow`` paints a soft
    halo ``glow_size`` pixels wide outside the shape, inside the image.
    """
    width, height = max(2, int(width)), max(2, int(height))
    m = max(0, int(glow_size)) if glow else 0
    x0, y0, x1, y1 = m, m, width - m, height - m
    r = max(0.0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    stops = [fill, fill] if isinstance(fill, str) else list(fill)
    c0, c1 = _rgb(stops[0]), _rgb(stops[-1])
    bc = _rgb(border) if border else None
    gc = _rgb(glow) if glow else None
    bw = float(border_width) if border else 0.0
    fa = max(0.0, min(1.0, fill_alpha))

    def fill_at(x: int, y: int) -> tuple[float, float, float]:
        if c0 == c1:
            return c0
        if vertical:
            f = (y - y0) / max(1, (y1 - y0 - 1))
        else:
            f = (x - x0) / max(1, (x1 - x0 - 1))
        f = min(1.0, max(0.0, f))
        return (c0[0] + (c1[0] - c0[0]) * f, c0[1] + (c1[1] - c0[1]) * f,
                c0[2] + (c1[2] - c0[2]) * f)

    # The shape is symmetric about both axes, so each distance is shared
    # by four pixels: compute it once per quadrant position.
    distances: dict[tuple[int, int], float] = {}

    def pixel(x: int, y: int) -> bytes:
        qx, qy = min(x, width - 1 - x), min(y, height - 1 - y)
        d = distances.get((qx, qy))
        if d is None:
            d = distances[(qx, qy)] = _distance(qx + 0.5, qy + 0.5,
                                                 x0, y0, x1, y1, r)
        cover = min(1.0, max(0.0, 0.5 - d))           # inside the shape
        if cover > 0:
            color = fill_at(x, y)
            alpha = fa
            if bc is not None:
                # 1 inside the border band, 0 deeper in, anti-aliased edge.
                band = min(1.0, max(0.0, d + bw + 0.5))
                if band > 0:
                    color = tuple(c + (b - c) * band for c, b in zip(color, bc))
                    alpha = alpha + (1.0 - alpha) * band
            a = cover * alpha
            if gc is not None and cover < 1:
                # Blend the glow under the anti-aliased rim.
                ga = glow_strength * (1 - cover)
                total = a + ga * (1 - a)
                if total > 0:
                    color = tuple((c * a + g * ga * (1 - a)) / total
                                  for c, g in zip(color, gc))
                a = total
            return bytes((int(color[0]), int(color[1]), int(color[2]),
                          int(round(a * 255))))
        if gc is not None and d < m:
            fade = (1 - d / max(1, m)) ** 2 * glow_strength
            return bytes((gc[0], gc[1], gc[2], int(round(fade * 255))))
        return b"\x00\x00\x00\x00"

    # Columns whose pixels need per-pixel work on every row: the left and
    # right rims (plus glow).  Everything between is one run per row.
    edge = int(math.ceil(m + max(r, bw) + 2))
    edge = min(edge, width // 2)
    rows: list[bytes] = []
    plain_cache: dict[int, object] = {}
    for y in range(height):
        cy = y + 0.5
        straight = (y0 + r + 1) <= cy <= (y1 - r - 1)
        rims = plain_cache.get(1) if straight and not vertical else None
        if rims is None:
            rims = (b"".join(pixel(x, y) for x in range(edge)),
                    b"".join(pixel(x, y) for x in range(width - edge, width)))
            if straight and not vertical:
                plain_cache[1] = rims
        left, right = rims
        middle_width = width - 2 * edge
        if middle_width <= 0:
            rows.append(b"".join(pixel(x, y) for x in range(width)))
            continue
        d_mid = _distance(width / 2, cy, x0, y0, x1, y1, r)
        deep = d_mid <= -(bw + 1.0)
        if deep and not vertical and c0 != c1:
            middle = plain_cache.get(0)
            if middle is None:
                a = int(round(fa * 255))
                middle = b"".join(
                    bytes((*(int(v) for v in fill_at(x, y)), a))
                    for x in range(edge, width - edge))
                plain_cache[0] = middle
        elif c0 == c1 or vertical or d_mid >= 0.5:
            # The row is uniform between the rims: one pixel, repeated.
            middle = pixel(width // 2, y) * middle_width
        else:
            middle = b"".join(pixel(x, y) for x in range(edge, width - edge))
        rows.append(left + middle + right)
    return _png(width, height, rows)


def rounded(master: tk.Misc, width: int, height: int, radius: float,
            fill: str | Sequence[str], **kw) -> tk.PhotoImage:
    """A cached :class:`tk.PhotoImage` of :func:`rounded_png`."""
    global _cache_owner
    # Images belong to one Tk interpreter.  A second window (or a test
    # that opens one after another) must not be handed the dead first
    # one's images.
    owner = master.tk
    if owner is not _cache_owner:
        _cache.clear()
        _cache_owner = owner
    key = (int(width), int(height), round(radius, 1),
           fill if isinstance(fill, str) else tuple(fill),
           tuple(sorted(kw.items())))
    image = _cache.get(key)
    if image is not None:
        _cache.move_to_end(key)
        return image
    data = base64.b64encode(rounded_png(width, height, radius, fill, **kw))
    image = tk.PhotoImage(master=master, data=data, format="png")
    _cache[key] = image
    if len(_cache) > CACHE_LIMIT:
        _cache.popitem(last=False)
    return image


def place(canvas: tk.Canvas, x: float, y: float, width: int, height: int,
          radius: float, fill, *, tags: str | tuple = (), **kw) -> int:
    """Draw a rounded shape on ``canvas`` with its top-left at (x, y).

    The glow, when there is one, extends outside (x, y, width, height).
    """
    glow = kw.get("glow_size", 0) if kw.get("glow") else 0
    image = rounded(canvas, width + 2 * glow, height + 2 * glow, radius, fill,
                    **kw)
    return canvas.create_image(x - glow, y - glow, image=image, anchor="nw",
                               tags=tags)


def snap(value: float, step: int = 4) -> int:
    """Round a size so resizes reuse cached images."""
    return max(step, int(round(value / step)) * step)


def clear_cache() -> None:
    _cache.clear()


_cache_owner = None
