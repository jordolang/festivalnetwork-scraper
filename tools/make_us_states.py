"""Build fnscraper/gui/us_states.py from the us-atlas state outlines.

The Map tab draws these outlines under the event pins, so it shows a
real map even with no network for map tiles.  Source: ``states-10m.json``
from the us-atlas npm package (US Census cartographic boundaries, ISC
licence)::

    npm pack us-atlas@3 && tar xzf us-atlas-3.0.1.tgz
    python tools/make_us_states.py package/states-10m.json

Each TopoJSON arc becomes one polyline.  Arcs used by a single state are
coastline or national border; arcs shared by two states are state lines,
so the map can draw the two differently.
"""

from __future__ import annotations

import base64
import json
import sys
import zlib
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "fnscraper" / "gui" / "us_states.py"
STEP = 0.01          # degrees: about half a mile, finer than any zoom we draw


def _walk(arcs, counter):
    for item in arcs:
        if isinstance(item, list):
            _walk(item, counter)
        else:
            counter[item if item >= 0 else ~item] += 1


def main(source: str) -> None:
    topo = json.loads(Path(source).read_text())
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    uses: Counter[int] = Counter()
    for geometry in topo["objects"]["states"]["geometries"]:
        _walk(geometry["arcs"], uses)

    lines = []
    for index, arc in enumerate(topo["arcs"]):
        x = y = 0
        points, last = [], None
        for dx, dy in arc:
            x, y = x + dx, y + dy
            q = (round((x * sx + tx) / STEP), round((y * sy + ty) / STEP))
            if q != last:
                points.append(q)
                last = q
        if len(points) < 2:
            continue
        flat = [1 if uses[index] > 1 else 0]
        px = py = 0
        for qx, qy in points:
            flat += [qx - px, qy - py]
            px, py = qx, qy
        lines.append(flat)

    blob = base64.b64encode(zlib.compress(json.dumps(lines, separators=(",", ":")).encode(), 9)).decode()
    wrapped = "\n".join(f'    "{blob[i:i + 76]}"' for i in range(0, len(blob), 76))
    OUT.write_text(
        '"""US state outlines for the Map tab (generated; do not edit).\n\n'
        "Built by tools/make_us_states.py from the us-atlas package\n"
        "(US Census cartographic boundaries; us-atlas is ISC-licensed,\n"
        "Copyright 2013-2019 Michael Bostock).\n"
        '"""\n\n'
        "from __future__ import annotations\n\n"
        "import base64\nimport json\nimport zlib\nfrom functools import lru_cache\n\n"
        f"STEP = {STEP}\n\n"
        "_DATA = (\n" + wrapped + "\n)\n\n\n"
        "@lru_cache(maxsize=1)\n"
        "def outlines() -> tuple[tuple[bool, tuple[tuple[float, float], ...]], ...]:\n"
        '    """Every outline as (is_state_line, ((lon, lat), ...))."""\n'
        "    raw = json.loads(zlib.decompress(base64.b64decode(_DATA)))\n"
        "    result = []\n"
        "    for flat in raw:\n"
        "        x = y = 0\n"
        "        points = []\n"
        "        for i in range(1, len(flat), 2):\n"
        "            x += flat[i]\n"
        "            y += flat[i + 1]\n"
        "            points.append((x * STEP, y * STEP))\n"
        "        result.append((bool(flat[0]), tuple(points)))\n"
        "    return tuple(result)\n"
    )
    print(f"{len(lines)} outlines, {len(blob):,} bytes -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "package/states-10m.json")
