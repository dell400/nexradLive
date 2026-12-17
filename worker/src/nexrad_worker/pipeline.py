"""Process one scan, and rebuild one station-night's 5-minute and nightly outputs."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pandas as pd

from .aggregate import five_minute, nightly, summarize_scan
from .model import PUBLIC_BUCKET, ScanRef, ScanSummary, Station
from .store import Store
from .timeutil import night_window
from .vol2bird import Vol2BirdError, run_vol2bird

log = logging.getLogger(__name__)
Runner = Callable[..., pd.DataFrame]


def process_scan(ref: ScanRef, night_date: date, public, store: Store, scratch: Path,
                 runner: Runner = run_vol2bird) -> ScanSummary | None:
    local = scratch / ref.name
    try:
        public.download_file(PUBLIC_BUCKET, ref.key, str(local))
        try:
            profile = runner(local)
        except Vol2BirdError as e:
            attempts = store.record_failure(ref, night_date, str(e))
            log.warning("scan %s failed (attempt %d): %s", ref.name, attempts, str(e)[-300:])
            return None
    finally:
        local.unlink(missing_ok=True)
    profile = profile.assign(station=ref.station, scan_time=ref.time)
    store.put_profile(ref, night_date, profile)
    return summarize_scan(profile, ref.time)


def load_night(store: Store, st: Station, night_date: date) -> list[ScanSummary]:
    out = []
    for name in store.list_profiles(st.id, night_date):
        df = store.get_profile(name, st.id, night_date)
        scan_time = pd.Timestamp(df["scan_time"].iloc[0]).to_pydatetime()
        out.append(summarize_scan(df, scan_time))
    return sorted(out, key=lambda s: s.time)


def write_night(store: Store, st: Station, night_date: date, summaries: list[ScanSummary]) -> dict:
    fm = five_minute(summaries, night_window(st, night_date))
    store.put_fivemin(st.id, night_date, fm)
    row = nightly(fm, st, night_date)
    store.put_nightly(row)
    return row
