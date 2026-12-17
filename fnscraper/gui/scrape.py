"""Runs the crawl away from the window and reports back through a queue.

Tk is single-threaded: touching a widget from a worker thread corrupts the
interpreter, usually much later and somewhere unrelated.  So the worker
only ever puts messages on a queue, and the window drains that queue from
its own event loop.

The crawl runs in a child *process* by default, not a thread.  Parsing
hundreds of listing pages with BeautifulSoup is pure-Python work that
holds the GIL; on a thread it starved the Tk loop, which is why the window
stuttered and beach-balled for the whole of a scrape.  A process has its
own interpreter, so the window stays smooth however hard the crawl works,
and Stop can always end it.  Threads are still available (``use_process``
False) for tests that monkeypatch the pipeline in-process.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from .. import categories, config
from . import places

# (kind, payload) pairs the window knows how to handle.
PROGRESS = "progress"
FINISHED = "finished"
FAILED = "failed"
CANCELLED = "cancelled"
STATS = "stats"            # request counters only, from the crawl process

# How often the crawl process may send a progress tick, and its counters.
PROGRESS_INTERVAL = 0.25
STATS_INTERVAL = 0.5


@dataclass
class CrawlOptions:
    """The rail's crawl settings — what to fetch, and how politely."""

    country: str = places.ALL_COUNTRIES
    state: str = ""                 # "" means every state in the country
    event_type: str = ""            # "" means every category but fairs
    # The dashboard's multi-selects.  When set they win over the single
    # state / event type above.
    states: list[str] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)
    # Crawl only states within this many hours of (lat, lon).
    radius_center: tuple[float, float] | None = None
    radius_hours: float | None = None
    date_from: date | None = None
    date_to: date | None = None
    use_dates: bool = True
    max_drive_hours: float | None = None

    all_pages: bool = True
    delay: float = config.REQUEST_DELAY_SECONDS
    jobs: int = config.DEFAULT_JOBS
    retry_failed: bool = True
    scrape_details: bool = True
    geocode: bool = True
    include_contact: bool = True
    include_fees: bool = True
    refresh_cache: bool = False
    output_dir: str = "reports"
    cache_dir: str = "data/cache"
    geocode_cache: str = "data/geocode_cache.json"

    username: str | None = None
    password: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def weeks_between(start: date | None, end: date | None) -> int:
    """Whole weeks from today to ``end``, which is what the crawl bounds by.

    The pipeline's horizon is "weeks from today", so a date range that
    starts in the future still has to be crawled from today — the range's
    start is applied afterwards as a filter, not as a crawl bound.
    """
    if end is None:
        return 8
    span = (end - date.today()).days
    return max(1, -(-span // 7))       # ceiling division


def states_for(options: CrawlOptions) -> list[str]:
    """The listing-page slugs to crawl."""
    if options.states:
        slugs = []
        for label in options.states:
            place = places.by_label(label) or places.by_code(label)
            if place is not None and place.slug not in slugs:
                slugs.append(place.slug)
        if slugs:
            return slugs
    if options.state:
        place = places.by_label(options.state) or places.by_code(options.state)
        if place is not None:
            return [place.slug]
    if options.radius_center is not None and options.radius_hours:
        lat, lon = options.radius_center
        from .. import business
        within = business.states_within(
            lat, lon, float(options.radius_hours),
            circuity=config.ROAD_CIRCUITY, mph=config.AVG_MPH)
        if within:
            return list(within)
    if options.country == places.ALL_COUNTRIES:
        # No country chosen: keep the shipped shortlist, which is already
        # "states a day's drive from home" rather than all fifty.
        return list(config.DEFAULT_STATES)
    return [p.slug for p in places.places_for(options.country)]


def categories_for(options: CrawlOptions) -> set[str]:
    if options.event_types:
        return set(options.event_types)
    if options.event_type:
        return {options.event_type}
    return categories.default_selection()


def settings_for(options: CrawlOptions) -> config.Settings:
    """Turn the rail's controls into a :class:`config.Settings`."""
    settings = config.Settings.from_env(
        weeks_ahead=weeks_between(options.date_from, options.date_to)
        if options.use_dates else 8,
        output_dir=options.output_dir,
        refresh=options.refresh_cache,
        jobs=max(1, int(options.jobs)),
        max_pages_per_state=config.MAX_PAGES_PER_STATE if options.all_pages else 1,
        request_delay=max(0.0, float(options.delay)),
        max_retries=3 if options.retry_failed else 1,
        scrape_details=options.scrape_details,
        geocode=options.geocode,
        include_contact=options.include_contact,
        include_fees=options.include_fees,
    )
    settings.cache_dir = options.cache_dir
    settings.geocode_cache = options.geocode_cache
    settings.states = states_for(options)
    settings.categories = categories_for(options)
    if options.max_drive_hours:
        settings.max_drive_hours = float(options.max_drive_hours)
    if options.username:
        settings.username = options.username
    if options.password:
        settings.password = options.password
    return settings


@dataclass
class Progress:
    stage: str = ""
    done: int = 0
    total: int = 0
    message: str = ""
    elapsed: float = 0.0
    requests: int = 0
    failures: int = 0

    @property
    def fraction(self) -> float:
        return 0.0 if self.total <= 0 else min(1.0, self.done / self.total)


def _crawl_in_child(settings, results_path, messages, cancel) -> None:
    """The child process: run the pipeline, post messages, exit.

    Everything it sends is plain picklable data.  Progress is throttled to
    a few messages a second, and the request counters ride along on a
    timer so the status bar keeps moving through long, quiet stages.
    """
    from .. import persist, pipeline

    started = time.monotonic()
    fetchers: list = []
    last_sent = [0.0]

    def counters() -> dict:
        return fetchers[0].stats() if fetchers else \
            {"requests": 0, "cache_hits": 0, "failures": 0}

    def report(stage: str, done: int, total: int, message: str):
        now = time.monotonic()
        # The final tick of a stage always goes; the ones between are
        # coalesced, since the window only ever shows the newest.
        if done < total and now - last_sent[0] < PROGRESS_INTERVAL:
            return
        last_sent[0] = now
        stats = counters()
        messages.put((PROGRESS, Progress(
            stage=stage, done=done, total=total, message=message,
            elapsed=now - started, requests=stats["requests"],
            failures=stats["failures"])))

    stop_ticker = threading.Event()

    def ticker():
        while not stop_ticker.wait(STATS_INTERVAL):
            messages.put((STATS, counters()))

    threading.Thread(target=ticker, name="crawl-stats", daemon=True).start()
    try:
        try:
            scored = pipeline.run(settings, progress=report, cancel=cancel,
                                  on_fetcher=fetchers.append)
        except pipeline.Cancelled:
            messages.put((CANCELLED, None))
            return
        except Exception as exc:                  # noqa: BLE001 - reported
            messages.put((FAILED, f"{type(exc).__name__}: {exc}"))
            return
        saved = None
        if results_path is not None:
            try:
                saved = persist.save_results(scored, results_path)
            except OSError as exc:
                messages.put((PROGRESS, Progress(
                    stage="save", message=f"Could not save results: {exc}",
                    elapsed=time.monotonic() - started)))
        messages.put((FINISHED, {"scored": scored, "path": saved,
                                 "elapsed": time.monotonic() - started,
                                 "stats": counters()}))
    finally:
        stop_ticker.set()


def _process_mode_default() -> bool:
    return os.environ.get("FNSCRAPER_THREAD_CRAWL", "") not in ("1", "true", "yes")


class ScrapeController:
    """Starts, stops and reports on one crawl at a time."""

    def __init__(self, sink: Callable[[str, Any], None], *,
                 use_process: bool | None = None):
        self.sink = sink
        self.use_process = _process_mode_default() if use_process is None \
            else use_process
        self.queue: Any = queue.Queue()
        self._thread: threading.Thread | None = None
        self._process = None
        self._cancel: Any = threading.Event()
        self._started_at = 0.0
        self._finished = True
        self._stats: dict[str, int] = {}
        self.last_error: str | None = None
        # In thread mode the run builds its own Fetcher and hands it back
        # through pipeline.run's on_fetcher hook so the status bar can read
        # the request counters as they climb.  In process mode they arrive
        # as STATS messages instead.
        self._fetcher = None

    # -- state ---------------------------------------------------------
    @property
    def running(self) -> bool:
        if self._process is not None:
            return not self._finished
        return self._thread is not None and self._thread.is_alive()

    @property
    def elapsed(self) -> float:
        return 0.0 if not self._started_at else time.monotonic() - self._started_at

    def stats(self) -> dict[str, int]:
        """Live request counters, zeroed before the first request goes out."""
        if self._fetcher is not None:
            return self._fetcher.stats()
        if self._stats:
            return dict(self._stats)
        return {"requests": 0, "cache_hits": 0, "failures": 0}

    # -- control -------------------------------------------------------
    def start(self, settings: config.Settings,
              results_path: Path | None = None) -> bool:
        if self.running:
            return False
        self._started_at = time.monotonic()
        self.last_error = None
        self._fetcher = None
        self._stats = {}
        self._finished = False
        if self.use_process:
            try:
                return self._start_process(settings, results_path)
            except Exception:                     # noqa: BLE001
                # No usable multiprocessing here (an odd frozen build, a
                # sandbox): a thread is slower on the UI but still works.
                self._process = None
        self._cancel = threading.Event()
        self.queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._run, args=(settings, results_path),
            name="fnscraper-crawl", daemon=True,
        )
        self._thread.start()
        return True

    def _start_process(self, settings, results_path) -> bool:
        context = mp.get_context("spawn")
        self.queue = context.Queue()
        self._cancel = context.Event()
        self._process = context.Process(
            target=_crawl_in_child,
            args=(settings, results_path, self.queue, self._cancel),
            name="fnscraper-crawl", daemon=True)
        self._process.start()
        return True

    def stop(self):
        self._cancel.set()

    def kill(self, grace: float = 2.0):
        """End the crawl now: used when the window closes mid-run."""
        self._cancel.set()
        process = self._process
        if process is not None and process.is_alive():
            process.join(grace)
            if process.is_alive():
                process.terminate()
                process.join(1.0)
        self._finished = True

    @property
    def stopping(self) -> bool:
        return self._cancel.is_set() and self.running

    def _run(self, settings: config.Settings, results_path: Path | None):
        # Imported here, not at module scope: the window must open on a
        # machine where `requests` was never installed, and say so, rather
        # than failing to start at all.
        from .. import persist, pipeline

        def report(stage: str, done: int, total: int, message: str):
            counters = self.stats()
            self.queue.put((PROGRESS, Progress(
                stage=stage, done=done, total=total, message=message,
                elapsed=self.elapsed,
                requests=counters["requests"], failures=counters["failures"],
            )))

        def remember(fetcher):
            self._fetcher = fetcher

        try:
            scored = pipeline.run(settings, progress=report,
                                  cancel=self._cancel, on_fetcher=remember)
        except pipeline.Cancelled:
            self.queue.put((CANCELLED, None))
            return
        except Exception as exc:                  # surfaced in the status bar
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.queue.put((FAILED, self.last_error))
            return

        saved: Path | None = None
        if results_path is not None:
            try:
                saved = persist.save_results(scored, results_path)
            except OSError as exc:
                self.queue.put((PROGRESS, Progress(
                    stage="save", message=f"Could not save results: {exc}",
                    elapsed=self.elapsed,
                )))
        self.queue.put((FINISHED, {"scored": scored, "path": saved,
                                   "elapsed": self.elapsed,
                                   "stats": self.stats()}))

    # -- pumping -------------------------------------------------------
    def drain(self, limit: int = 200) -> None:
        """Deliver queued messages.  Call from the Tk event loop.

        A burst of progress ticks collapses to the newest one: the window
        only ever shows the latest, and repainting the status bar for each
        of a hundred queued ticks is exactly the stall this avoids.
        """
        pending_progress = None
        for _ in range(limit):
            try:
                kind, payload = self.queue.get_nowait()
            except (queue.Empty, OSError, EOFError, ValueError):
                break
            if kind == STATS:
                self._stats = dict(payload)
                continue
            if kind == PROGRESS:
                pending_progress = payload
                continue
            if pending_progress is not None:
                self.sink(PROGRESS, pending_progress)
                pending_progress = None
            if kind in (FINISHED, FAILED, CANCELLED):
                self._finished = True
                if kind == FINISHED and isinstance(payload, dict):
                    self._stats = dict(payload.get("stats") or {})
            self.sink(kind, payload)
        if pending_progress is not None:
            self.sink(PROGRESS, pending_progress)
        self._check_child()

    def _check_child(self):
        """A child that died without a word (killed, crashed) still ends the run."""
        process = self._process
        if process is None or self._finished or process.is_alive():
            return
        # Give the queue one last look: the final message can land just
        # after the process exits.
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            try:
                kind, payload = self.queue.get(timeout=0.1)
            except (queue.Empty, OSError, EOFError, ValueError):
                continue
            if kind in (FINISHED, FAILED, CANCELLED):
                self._finished = True
                self.sink(kind, payload)
                return
        self._finished = True
        self.sink(FAILED, "The crawl process stopped unexpectedly "
                          f"(exit code {process.exitcode}).")


def default_results_path(output_dir: str | Path = "reports") -> Path:
    return Path(output_dir) / "results.json"


def timestamped_export_stem(when: date | None = None) -> str:
    when = when or date.today()
    return f"festivals-{when:%Y-%m-%d}"


def format_elapsed(seconds: float) -> str:
    seconds = int(max(0.0, seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def default_date_range() -> tuple[date, date]:
    """Today through a year out — the mockup's 12-month window."""
    today = date.today()
    return today, today + timedelta(days=365)
