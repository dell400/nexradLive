"""Backfill whole station-nights over a date range, yielding CPU and memory to the live loop."""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from .context import Context
from .heartbeat import beat
from .model import Station
from .pipeline import load_night, process_scan, write_night
from .scans import scans_for_night
from .store import Store
from .timeutil import in_season_night, season_of

log = logging.getLogger(__name__)
TOTAL_BACKFILL_SCANS = 2_600_000


def station_nights(stations: list[Station], start: date, end: date) -> list[tuple[Station, date]]:
    ordered = sorted(stations, key=lambda s: s.id)
    out, d = [], start
    while d <= end:
        if season_of(d):
            out += [(st, d) for st in ordered]
        d += timedelta(days=1)
    return out


def backfill_workers(stations: list[Station], now: datetime) -> int:
    """The dedicated backfill server sets BACKFILL_WORKERS (one per core); a shared server yields to live."""
    if os.environ.get("BACKFILL_WORKERS"):
        return int(os.environ["BACKFILL_WORKERS"])
    return 1 if any(in_season_night(st, now) for st in stations) else 4


def _process_night(ctx: Context, st: Station, nd: date, workers: int) -> dict:
    refs = scans_for_night(ctx.public, st, nd)
    done = ctx.store.done_names(st.id, nd)
    pending = [r for r in refs if r.name not in done]

    def one(ref):
        try:
            return process_scan(ref, nd, ctx.public, ctx.store, ctx.scratch, runner=ctx.runner)
        except Exception:
            log.exception("scan %s errored", ref.name)
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, pending))
    processed = sum(r is not None for r in results)
    write_night(ctx.store, st, nd, load_night(ctx.store, st, nd))  # every night gets a row, even with no scans
    return {"processed": processed, "failed": len(pending) - processed, "skipped": len(refs) - len(pending)}


EXPORT_EVERY = timedelta(minutes=30)


def _export(export: Callable[[], object]) -> None:
    try:
        export()
    except Exception:  # noqa: BLE001 - a broken export must not stop a 20-day backfill
        log.exception("export refresh failed")


def run_backfill(ctx: Context, start: date | None, end: date | None, station_ids: list[str] | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), dates: list[date] | None = None,
                 export: Callable[[], object] | None = None) -> dict:
    """Process every station-night from start to end, or only the given dates.

    export (the Peregrine export refresh) runs every EXPORT_EVERY and at the end, because the live
    server, which normally refreshes it, is parked between seasons."""
    stations = [s for s in ctx.stations if station_ids is None or s.id in station_ids]
    totals = {"station_nights": 0, "processed": 0, "failed": 0, "skipped": 0}
    last_export: datetime | None = None
    if dates is not None:
        work = [(st, d) for d in sorted(set(dates)) if season_of(d) for st in sorted(stations, key=lambda s: s.id)]
    else:
        work = station_nights(stations, start, end)
    for st, nd in work:
        r = _process_night(ctx, st, nd, backfill_workers(ctx.stations, clock()))
        totals["station_nights"] += 1
        for k in ("processed", "failed", "skipped"):
            totals[k] += r[k]
        beat(ctx, {"BackfillScansProcessed": r["processed"], "BackfillScansFailed": r["failed"]}, service="backfill")
        log.info("backfill %s %s: %s", st.id, nd, r)
        now = clock()
        if export and (last_export is None or now - last_export >= EXPORT_EVERY):
            _export(export)
            last_export = now
    if export:
        _export(export)
    return totals


def bench(ctx: Context, station_id: str, night_date: date, workers: int) -> dict:
    """Time a full station-night under a throwaway prefix; real outputs are untouched."""
    store = Store(ctx.store.s3, ctx.store.bucket, version=f"v=bench-{int(time.time())}")
    bctx = replace(ctx, store=store)
    st = next(s for s in ctx.stations if s.id == station_id)
    t0 = time.monotonic()
    r = _process_night(bctx, st, night_date, workers)
    wall = time.monotonic() - t0
    scans = r["processed"] + r["failed"]
    per_hour = scans / wall * 3600 if wall > 0 else 0.0
    for obj in store._list(store.version + "/"):
        store.s3.delete_object(Bucket=store.bucket, Key=obj["Key"])
    return {"scans": scans, "failed": r["failed"], "wall_s": round(wall, 1), "workers": workers,
            "s_per_scan_per_worker": round(wall * workers / scans, 2) if scans else None,
            "scans_per_hour": round(per_hour), "projected_backfill_days":
                round(TOTAL_BACKFILL_SCANS / per_hour / 24, 1) if per_hour else None}
