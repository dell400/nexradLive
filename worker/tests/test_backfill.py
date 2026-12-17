from datetime import UTC, date, datetime

from conftest import KBOX, KOKX, night_keys, night_mid, put
from nexrad_worker.backfill import backfill_workers, bench, run_backfill, station_nights

ND = date(2025, 10, 1)


def test_station_nights_skips_offseason_and_orders():
    sn = station_nights([KOKX, KBOX], date(2026, 6, 14), date(2026, 6, 17))
    assert [(s.id, d.day) for s, d in sn] == [("KBOX", 14), ("KOKX", 14), ("KBOX", 15), ("KOKX", 15)]


def test_backfill_workers_yields_to_live_at_night():
    assert backfill_workers([KOKX], night_mid(KOKX, date(2026, 4, 1))) == 1
    assert backfill_workers([KOKX], datetime(2026, 4, 1, 17, tzinfo=UTC)) == 4
    assert backfill_workers([KOKX], night_mid(KOKX, date(2026, 12, 20))) == 4


def test_backfill_is_resumable(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=3))
    clock = lambda: datetime(2026, 1, 5, 17, tzinfo=UTC)  # noqa: E731  daytime, off-season
    assert run_backfill(live_env.ctx, ND, ND, ["KOKX"], clock=clock)["processed"] == 3
    assert run_backfill(live_env.ctx, ND, ND, ["KOKX"], clock=clock)["processed"] == 0
    row = live_env.store.read_nightly([live_env.store.nightly_key("KOKX", ND)]).iloc[0]
    assert row["station"] == "KOKX"


def test_bench_writes_only_under_bench_prefix(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=4))
    r = bench(live_env.ctx, "KOKX", ND, workers=2)
    assert r["scans"] == 4 and r["scans_per_hour"] > 0 and r["projected_backfill_days"] > 0
    assert live_env.store.list_profiles("KOKX", ND) == []
