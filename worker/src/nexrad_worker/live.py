"""The always-on live loop: every 5 minutes, process new night scans and refresh the outputs."""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .context import Context
from .export import Exporter, ExportTooLarge
from .heartbeat import beat
from .model import ScanRef, ScanSummary, Station
from .pipeline import load_night, process_scan, write_night
from .scans import scans_for_night
from .store import MAX_ATTEMPTS
from .timeutil import night_window, season_of

log = logging.getLogger(__name__)

INTERVAL_S = 300
LOOKBACK = timedelta(hours=24)     # keep checking a night for late scans this long after sunrise
CACHE_TTL = timedelta(hours=36)
STALL_AFTER = timedelta(minutes=60)


@dataclass
class CycleResult:
    processed: int
    failed: int
    active_station_nights: int


class LiveLoop:
    def __init__(self, ctx: Context, workers: int = 3, ignore_season: bool = False):
        self.ctx = ctx
        self.workers = workers
        self.ignore_season = ignore_season
        self.exporter = Exporter(ctx.store)
        self._done: dict[tuple[str, date], set[str]] = {}
        self._summaries: dict[tuple[str, date], list[ScanSummary]] = {}
        self._last_success: datetime | None = None
        self.last_metrics: dict[str, float] = {}

    def _active(self, now: datetime) -> list[tuple[Station, date]]:
        out = []
        for st in self.ctx.stations:
            local = now.astimezone(ZoneInfo(st.tz)).date()
            for nd in (local, local - timedelta(days=1), local - timedelta(days=2)):
                start, end = night_window(st, nd)
                if start <= now and end > now - LOOKBACK and (self.ignore_season or season_of(nd)):
                    out.append((st, nd))
        return out

    def _seed(self, st: Station, nd: date) -> None:
        key = (st.id, nd)
        if key not in self._done:
            self._done[key] = self.ctx.store.done_names(st.id, nd)
            self._summaries[key] = load_night(self.ctx.store, st, nd)

    def _run_one(self, ref: ScanRef, nd: date) -> ScanSummary | None:
        try:
            return process_scan(ref, nd, self.ctx.public, self.ctx.store, self.ctx.scratch, runner=self.ctx.runner)
        except Exception:
            log.exception("scan %s errored; will retry next cycle", ref.name)
            return None

    def cycle(self, now: datetime) -> CycleResult:
        if self._last_success is None:
            self._last_success = now
        active = self._active(now)
        work: list[tuple[Station, date, ScanRef]] = []
        for st, nd in active:
            self._seed(st, nd)
            done = self._done[(st.id, nd)]
            work += [(st, nd, r) for r in scans_for_night(self.ctx.public, st, nd) if r.name not in done]
        work.sort(key=lambda w: w[2].time, reverse=True)  # newest first

        processed = failed = 0
        touched: set[tuple[str, date]] = set()
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            results = list(pool.map(lambda w: self._run_one(w[2], w[1]), work))
        for (st, nd, ref), summary in zip(work, results):
            key = (st.id, nd)
            if summary is None:
                failed += 1
                if self.ctx.store.failure_attempts(ref, nd) >= MAX_ATTEMPTS:
                    self._done[key].add(ref.name)
                continue
            processed += 1
            self._done[key].add(ref.name)
            self._summaries[key].append(summary)
            touched.add(key)
        stations = {st.id: st for st, _ in active}
        for sid, nd in touched:
            write_night(self.ctx.store, stations[sid], nd, sorted(self._summaries[(sid, nd)], key=lambda s: s.time))
        if processed:
            self._last_success = now

        try:
            rows = self.exporter.refresh()
        except ExportTooLarge as e:
            log.error("%s", e)
            rows = len(self.exporter._rows)
        stalled = int(bool(active) and now - self._last_success > STALL_AFTER)
        self.last_metrics = {"ScansProcessed": processed, "ScansFailed": failed, "Stalled": stalled,
                             "ExportRows": rows, "ActiveStationNights": len(active)}
        beat(self.ctx, self.last_metrics)
        self._evict(now)
        log.info("cycle %s: processed=%d failed=%d active=%d rows=%d", now.isoformat(), processed, failed,
                 len(active), rows)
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
