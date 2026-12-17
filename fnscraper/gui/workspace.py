"""What the window remembers about your work, between launches.

Starred shows (Saved Lists), the booking pipeline and its outreach state,
saved searches, and the numbers from the previous scrape the headline
cards compare against.  Kept apart from the window's layout settings
because losing this would lose real work, so it is written atomically and
off the UI thread.

The file lives in the app's config folder (Application Support on a Mac),
never in Documents: Documents may be synced by iCloud, and reading an
evicted file there blocks until it downloads.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from . import paths

STAGES: tuple[tuple[str, str], ...] = (
    ("interested", "Interested"),
    ("applied", "Applied"),
    ("accepted", "Accepted"),
    ("booked", "Booked & Paid"),
)
STAGE_LABELS = dict(STAGES)


@dataclass
class PipelineEntry:
    event_id: str
    name: str
    stage: str = "interested"
    added: str = ""
    city: str = ""
    state: str = ""
    dates: str = ""
    url: str = ""
    email: str = ""
    promoter: str = ""
    contacted: str = ""          # ISO date the promoter was emailed
    profit: float | None = None
    deadline: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "PipelineEntry":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class Workspace:
    favorites: list[str] = field(default_factory=list)
    pipeline: dict[str, PipelineEntry] = field(default_factory=dict)
    presets: dict[str, dict] = field(default_factory=dict)
    previous_summary: dict[str, float] = field(default_factory=dict)
    last_summary: dict[str, float] = field(default_factory=dict)
    last_scrape: str = ""
    last_duration: float = 0.0
    last_crawl: dict[str, Any] = field(default_factory=dict)
    auto_scrape: bool = False
    path: Path | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _pending: bool = field(default=False, repr=False)
    # Writes are serialised and numbered, so the background writer and
    # save_now() never interleave on the temp file and an older snapshot
    # never lands on top of a newer one.
    _write_lock: threading.Lock = field(default_factory=threading.Lock,
                                        repr=False)
    _snapshots: int = field(default=0, repr=False)
    _written: int = field(default=0, repr=False)

    # -- favourites ----------------------------------------------------
    def is_favorite(self, event_id: str) -> bool:
        return event_id in self._favorite_set()

    def _favorite_set(self) -> set[str]:
        return set(self.favorites)

    def toggle_favorite(self, event_id: str) -> bool:
        if event_id in self.favorites:
            self.favorites.remove(event_id)
            on = False
        else:
            self.favorites.append(event_id)
            on = True
        self.save_soon()
        return on

    # -- pipeline ------------------------------------------------------
    def in_pipeline(self, event_id: str) -> bool:
        return event_id in self.pipeline

    def add_to_pipeline(self, entry: PipelineEntry) -> PipelineEntry:
        existing = self.pipeline.get(entry.event_id)
        if existing is not None:
            return existing
        entry.added = entry.added or date.today().isoformat()
        self.pipeline[entry.event_id] = entry
        self.save_soon()
        return entry

    def remove_from_pipeline(self, event_id: str):
        if self.pipeline.pop(event_id, None) is not None:
            self.save_soon()

    def move(self, event_id: str, stage: str):
        entry = self.pipeline.get(event_id)
        if entry is not None and stage in STAGE_LABELS and entry.stage != stage:
            entry.stage = stage
            self.save_soon()

    def mark_contacted(self, event_id: str):
        entry = self.pipeline.get(event_id)
        if entry is not None:
            entry.contacted = date.today().isoformat()
            self.save_soon()

    def awaiting_outreach(self) -> list[PipelineEntry]:
        """Pipeline shows whose promoter has not been emailed yet."""
        return [e for e in self.pipeline.values()
                if not e.contacted and e.stage == "interested"]

    def by_stage(self) -> dict[str, list[PipelineEntry]]:
        out: dict[str, list[PipelineEntry]] = {key: [] for key, _ in STAGES}
        for entry in self.pipeline.values():
            out.setdefault(entry.stage, []).append(entry)
        for entries in out.values():
            entries.sort(key=lambda e: (-(e.profit or 0), e.name.lower()))
        return out

    # -- scrape history ------------------------------------------------
    def record_scrape(self, summary: dict[str, float], duration: float,
                      crawl: dict[str, Any] | None = None):
        if self.last_summary:
            self.previous_summary = dict(self.last_summary)
        self.last_summary = dict(summary)
        self.last_scrape = datetime.now().isoformat(timespec="minutes")
        self.last_duration = float(duration)
        if crawl is not None:
            self.last_crawl = crawl
        self.save_soon()

    # -- persistence ---------------------------------------------------
    def to_json(self) -> dict:
        return {
            "version": 1,
            "favorites": list(self.favorites),
            "pipeline": {k: asdict(v) for k, v in self.pipeline.items()},
            "presets": self.presets,
            "previous_summary": self.previous_summary,
            "last_summary": self.last_summary,
            "last_scrape": self.last_scrape,
            "last_duration": self.last_duration,
            "last_crawl": self.last_crawl,
            "auto_scrape": self.auto_scrape,
        }

    def save_soon(self):
        """Write on a background thread; a burst of changes writes once."""
        if self.path is None:
            return
        with self._lock:
            if self._pending:
                return
            self._pending = True
        threading.Thread(target=self._write, name="workspace-save",
                         daemon=True).start()

    def _write(self):
        with self._lock:
            self._pending = False
        self.save_now()

    def _snapshot(self) -> tuple[int, str]:
        with self._lock:
            self._snapshots += 1
            return self._snapshots, json.dumps(self.to_json(), indent=2,
                                               default=str)

    def save_now(self):
        if self.path is None:
            return
        number, data = self._snapshot()
        with self._write_lock:
            if number < self._written:
                return          # a newer snapshot is already on disk
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(data, encoding="utf-8")
                os.replace(tmp, self.path)
                self._written = number
            except OSError:
                pass        # never take the window down over this file


def workspace_file() -> Path:
    return paths.config_dir() / "workspace.json"


def load(path: Path | None = None) -> Workspace:
    path = Path(path) if path is not None else workspace_file()
    ws = Workspace(path=path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ws
    if not isinstance(data, dict):
        return ws
    ws.favorites = [str(x) for x in data.get("favorites", []) if x]
    for key, value in (data.get("pipeline") or {}).items():
        if isinstance(value, dict):
            try:
                ws.pipeline[str(key)] = PipelineEntry.from_dict(value)
            except TypeError:
                continue
    ws.presets = {str(k): v for k, v in (data.get("presets") or {}).items()
                  if isinstance(v, dict)}
    ws.previous_summary = dict(data.get("previous_summary") or {})
    ws.last_summary = dict(data.get("last_summary") or {})
    ws.last_scrape = str(data.get("last_scrape") or "")
    ws.last_duration = float(data.get("last_duration") or 0.0)
    ws.last_crawl = dict(data.get("last_crawl") or {})
    ws.auto_scrape = bool(data.get("auto_scrape", False))
    return ws


def percent_change(now: float, before: float | None) -> str:
    """"+24%" style delta for a stat card; "" when there is no baseline."""
    if not before:
        return ""
    change = (now - before) / abs(before) * 100
    if abs(change) < 0.5:
        return ""
    return f"{change:+.0f}%"


def count_change(now: float, before: float | None) -> str:
    if before is None or before == "" or now == before:
        return ""
    return f"{now - before:+,.0f}"


def entries_for(ids: Iterable[str], ws: Workspace) -> list[PipelineEntry]:
    return [ws.pipeline[i] for i in ids if i in ws.pipeline]
