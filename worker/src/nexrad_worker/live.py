"""The always-on live loop: every 5 minutes, process new night scans and refresh the outputs.

Each cycle is bounded by a time budget (newest scans first; the rest carries over), touches the
heartbeat as scans finish, and writes every touched or newly seen station-night before exporting.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .context import Context
from .export import Exporter, ExportTooLarge
from .heartbeat import beat, touch
from .model import ScanRef, ScanSummary, Station
from .pipeline import load_night, process_scan, write_night
from .scans import scans_for_night
from .store import MAX_ATTEMPTS
from .timeutil import night_window, season_of

log = logging.getLogger(__name__)

INTERVAL_S = 300
BUDGET_S = 240                     # stop starting new scans after this; leftovers go to the next cycle
LOOKBACK = timedelta(hours=24)     # keep checking a night for late scans this long after sunrise
CACHE_TTL = timedelta(hours=36)
STALL_AFTER = timedelta(minutes=60)
IO_THREADS = 32

Key = tuple[str, date]


@dataclass
class CycleResult:
    processed: int
    failed: int
    active_station_nights: int


class LiveLoop:
    def __init__(self, ctx: Context, workers: int = 3, ignore_season: bool = False,
                 budget_s: float = BUDGET_S, clock=time.monotonic):
        self.ctx = ctx
        self.workers = workers
        self.ignore_season = ignore_season
        self.budget_s = budget_s
        self.clock = clock
        self.exporter = Exporter(ctx.store)
        self._done: dict[Key, set[str]] = {}
        self._summaries: dict[Key, list[ScanSummary]] = {}
        self._last_success: datetime | None = None
        self._was_in_progress = False
        self.last_metrics: dict[str, float] = {}

    # ---- which station-nights to look at ------------------------------------
    def _active(self, now: datetime) -> list[tuple[Station, date]]:
        out = []
        for st in self.ctx.stations:
            local = now.astimezone(ZoneInfo(st.tz)).date()
            for nd in (local, local - timedelta(days=1), local - timedelta(days=2)):
                start, end = night_window(st, nd)
                if start <= now and end > now - LOOKBACK and (self.ignore_season or season_of(nd)):
                    out.append((st, nd))
        return out

    def _seed_one(self, st: Station, nd: date) -> tuple[Key, set[str], list[ScanSummary]] | None:
        try:
            return (st.id, nd), self.ctx.store.done_names(st.id, nd), load_night(self.ctx.store, st, nd)
        except Exception:
            log.exception("could not load %s %s; skipping it this cycle", st.id, nd)
            return None

    def _list_one(self, st: Station, nd: date, done: set[str]) -> list[tuple[Station, date, ScanRef]]:
        try:
            return [(st, nd, r) for r in scans_for_night(self.ctx.public, st, nd) if r.name not in done]
        except Exception:
            log.exception("could not list %s %s", st.id, nd)
            return []

    def _run_one(self, ref: ScanRef, nd: date) -> ScanSummary | None:
        try:
            return process_scan(ref, nd, self.ctx.public, self.ctx.store, self.ctx.scratch, runner=self.ctx.runner)
        except Exception:
            log.exception("scan %s errored; will retry next cycle", ref.name)
            return None

    def _run_bounded(self, work):
        deadline = self.clock() + self.budget_s
        results, pending, it = [], {}, iter(work)
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            def submit_next() -> None:
                w = next(it, None)
                if w is not None:
                    pending[pool.submit(self._run_one, w[2], w[1])] = w
            for _ in range(self.workers):
                submit_next()
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for f in done:
                    results.append((pending.pop(f), f.result()))
                    touch(self.ctx)
                    if self.clock() < deadline:
                        submit_next()
        return results

    def cycle(self, now: datetime) -> CycleResult:
        active = self._active(now)
        in_progress = any(night_window(st, nd)[0] <= now < night_window(st, nd)[1] for st, nd in active)
        if self._last_success is None or (in_progress and not self._was_in_progress):
            self._last_success = now  # stall clock starts when a night starts

        new = [(st, nd) for st, nd in active if (st.id, nd) not in self._done]
        with ThreadPoolExecutor(IO_THREADS) as io:
            seeded = [s for s in io.map(lambda a: self._seed_one(*a), new) if s is not None]
        dirty: set[Key] = set()
        for key, done, summaries in seeded:
            self._done[key], self._summaries[key] = done, summaries
            dirty.add(key)  # write once when first seen, so empty nights still get a row

        ready = [(st, nd) for st, nd in active if (st.id, nd) in self._done]
        with ThreadPoolExecutor(IO_THREADS) as io:
            work = [w for ws in io.map(lambda a: self._list_one(a[0], a[1], self._done[(a[0].id, a[1])]), ready)
                    for w in ws]
        work.sort(key=lambda w: w[2].time, reverse=True)  # newest first

        processed = failed = 0
        for (st, nd, ref), summary in self._run_bounded(work):
            key = (st.id, nd)
            if summary is None:
                failed += 1
                if self.ctx.store.failure_attempts(ref, nd) >= MAX_ATTEMPTS:
                    self._done[key].add(ref.name)
                continue
            processed += 1
            self._done[key].add(ref.name)
            self._summaries[key].append(summary)
            dirty.add(key)
        if processed:
            self._last_success = now

        stations = {st.id: st for st in self.ctx.stations}

        def write(key: Key) -> None:
            try:
                write_night(self.ctx.store, stations[key[0]], key[1],
                            sorted(self._summaries[key], key=lambda s: s.time))
            except Exception:
                log.exception("could not write %s %s", *key)
        with ThreadPoolExecutor(IO_THREADS) as io:
            list(io.map(write, dirty))

        try:
            rows = self.exporter.refresh()
        except ExportTooLarge as e:
            log.error("%s", e)
            rows = self.exporter.row_count
        stalled = int(in_progress and now - self._last_success > STALL_AFTER)
        self._was_in_progress = in_progress
        self.last_metrics = {"ScansProcessed": processed, "ScansFailed": failed, "Stalled": stalled,
                             "ExportRows": rows, "ActiveStationNights": len(active), "Backlog": len(work) - processed - failed}
        beat(self.ctx, self.last_metrics, service="live")
        self._evict(now)
        log.info("cycle %s: processed=%d failed=%d active=%d backlog=%d rows=%d", now.isoformat(), processed,
                 failed, len(active), self.last_metrics["Backlog"], rows)
        return CycleResult(processed, failed, len(active))

    def _evict(self, now: datetime) -> None:
        stations = {st.id: st for st in self.ctx.stations}
        for key in [k for k in self._done if night_window(stations[k[0]], k[1])[1] < now - CACHE_TTL]:
            self._done.pop(key, None)
            self._summaries.pop(key, None)

    def run_forever(self, sleep=time.sleep, clock=time.monotonic, max_cycles: int | None = None) -> None:
        n = 0
        while max_cycles is None or n < max_cycles:
            t0 = clock()
            try:
                self.cycle(datetime.now(UTC))
            except Exception:
                log.exception("cycle failed; continuing")
            n += 1
            sleep(max(0.0, INTERVAL_S - (clock() - t0)))
