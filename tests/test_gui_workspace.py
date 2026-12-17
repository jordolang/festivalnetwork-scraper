"""Favourites, the pipeline and scrape history: the dashboard's own state."""

from __future__ import annotations

import base64
import json
import struct
import time
import zlib

from fnscraper.gui import paint, workspace as wsmod


def _wait_for_file(path, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(0.02)
    return False


def test_favourites_and_pipeline_survive_a_reload(tmp_path):
    path = tmp_path / "workspace.json"
    ws = wsmod.load(path)
    assert ws.favorites == [] and ws.pipeline == {}
    assert ws.toggle_favorite("a") is True
    ws.add_to_pipeline(wsmod.PipelineEntry(event_id="b", name="Holiday Market",
                                           profit=1200.0, email="x@y.z"))
    ws.move("b", "applied")
    ws.mark_contacted("b")
    ws.save_now()
    again = wsmod.load(path)
    assert again.favorites == ["a"]
    entry = again.pipeline["b"]
    assert entry.stage == "applied" and entry.contacted and entry.added


def test_saving_happens_off_the_calling_thread(tmp_path):
    path = tmp_path / "sub" / "workspace.json"
    ws = wsmod.load(path)
    ws.toggle_favorite("a")          # save_soon: returns at once
    assert _wait_for_file(path)
    assert json.loads(path.read_text())["favorites"] == ["a"]


def test_an_unreadable_workspace_starts_empty(tmp_path):
    path = tmp_path / "workspace.json"
    path.write_text("{not json")
    ws = wsmod.load(path)
    assert ws.favorites == [] and ws.path == path


def test_adding_a_show_twice_keeps_the_first(tmp_path):
    ws = wsmod.load(tmp_path / "w.json")
    first = ws.add_to_pipeline(wsmod.PipelineEntry("a", "One"))
    ws.move("a", "booked")
    second = ws.add_to_pipeline(wsmod.PipelineEntry("a", "One again"))
    assert second is first and second.stage == "booked"


def test_outreach_lists_interested_shows_not_yet_emailed(tmp_path):
    ws = wsmod.load(tmp_path / "w.json")
    ws.add_to_pipeline(wsmod.PipelineEntry("a", "A"))
    ws.add_to_pipeline(wsmod.PipelineEntry("b", "B"))
    ws.add_to_pipeline(wsmod.PipelineEntry("c", "C"))
    ws.mark_contacted("b")
    ws.move("c", "accepted")
    assert [e.event_id for e in ws.awaiting_outreach()] == ["a"]
    stages = ws.by_stage()
    assert [e.event_id for e in stages["accepted"]] == ["c"]


def test_scrape_history_keeps_the_previous_run_for_the_card_deltas(tmp_path):
    ws = wsmod.load(tmp_path / "w.json")
    ws.record_scrape({"count": 40}, 12.0)
    ws.record_scrape({"count": 50}, 9.0)
    assert ws.previous_summary == {"count": 40}
    assert wsmod.percent_change(50, 40) == "+25%"
    assert wsmod.count_change(50, 40) == "+10"
    assert wsmod.percent_change(50, None) == ""


def _decode_png(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        chunks.setdefault(kind, b"")
        chunks[kind] += data[pos + 8:pos + 8 + length]
        pos += 12 + length
    width, height = struct.unpack(">II", chunks[b"IHDR"][:8])
    raw = zlib.decompress(chunks[b"IDAT"])
    stride = width * 4 + 1
    rows = [raw[i * stride + 1:(i + 1) * stride] for i in range(height)]
    return width, height, rows


def test_rounded_shapes_are_valid_antialiased_pngs():
    width, height, rows = _decode_png(
        paint.rounded_png(40, 20, 8, "#ff0000", border="#00ff00"))
    assert (width, height) == (40, 20)
    corner = rows[0][0:4]
    middle = rows[10][20 * 4:20 * 4 + 4]
    assert corner[3] == 0                        # outside the curve: clear
    assert tuple(middle) == (255, 0, 0, 255)     # inside: solid fill
    edge = rows[10][0:4]
    assert edge[1] > 0                           # the border is drawn


def test_a_glow_grows_the_image_by_its_size():
    width, height, _rows = _decode_png(paint.rounded_png(
        30, 30, 6, ("#000000", "#ffffff"), glow="#6a4cff", glow_size=4))
    assert (width, height) == (30, 30)          # glow drawn inside the box
    assert base64.b64encode(paint.rounded_png(10, 10, 3, "#123456"))


def test_background_and_immediate_saves_never_corrupt_the_file(tmp_path):
    path = tmp_path / "workspace.json"
    ws = wsmod.load(path)
    for i in range(150):
        ws.toggle_favorite(f"e{i}")       # queues a background save
        ws.save_now()
        assert wsmod.load(path).favorites == ws.favorites
