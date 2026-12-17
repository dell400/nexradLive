"""Process one scan, and rebuild one station-night's 5-minute and nightly outputs."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from .aggregate import five_minute, nightly, summarize_scan
from .model import PUBLIC_BUCKET, ScanRef, ScanSummary, Station
from .store import Store
from .timeutil import night_window
from .vol2bird import Vol2BirdKilled, run_vol2bird

log = logging.getLogger(__name__)
Runner = Callable[..., pd.DataFrame]


def scan_time_from_name(name: str) -> datetime:
    """KOKX20251002_030416_V06 -> 2025-10-02 03:04:16 UTC."""
    return datetime.strptime(name[4:19], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)


def process_scan(ref: ScanRef, night_date: date, public, store: Store, scratch: Path,
                 runner: Runner = run_vol2bird) -> ScanSummary | None:
    """Download errors and signal kills propagate (retried next cycle, no strike). Any other failure
    to turn the scan into a profile counts as a strike; after MAX_ATTEMPTS the scan is skipped."""
    local = scratch / ref.name
    try:
        public.download_file(PUBLIC_BUCKET, ref.key, str(local))
        try:
            profile = runner(local).assign(station=ref.station, scan_time=ref.time)
            summary = summarize_scan(profile, ref.time)
        except Vol2BirdKilled:
            raise
        except Exception as e:  # noqa: BLE001 - vol2bird errors, unreadable or malformed profiles
            attempts = store.record_failure(ref, night_date, f"{type(e).__name__}: {e}")
            log.warning("scan %s failed (attempt %d): %s", ref.name, attempts, str(e)[-300:])
            return None
    finally:
        local.unlink(missing_ok=True)
    store.put_profile(ref, night_date, profile)
    return summary


def load_night(store: Store, st: Station, night_date: date) -> list[ScanSummary]:
    out = []
    for name in store.list_profiles(st.id, night_date):
        df = store.get_profile(name, st.id, night_date)
        out.append(summarize_scan(df, scan_time_from_name(name)))
    return sorted(out, key=lambda s: s.time)


def write_night(store: Store, st: Station, night_date: date, summaries: list[ScanSummary]) -> dict:
    fm = five_minute(summaries, night_window(st, night_date))
    store.put_fivemin(st.id, night_date, fm)
    row = nightly(fm, st, night_date)
    store.put_nightly(row)
    return row
