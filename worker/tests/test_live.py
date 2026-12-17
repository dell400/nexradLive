import io
from datetime import date, timedelta

import pandas as pd

from conftest import KOKX, fixture_runner, night_keys, night_mid, put
from nexrad_worker.live import LiveLoop
from nexrad_worker.vol2bird import Vol2BirdError

ND = date(2025, 10, 1)
NOW = night_mid(KOKX, ND)          # scans at sunset+5, +15, ... are all before this


def _export(env):
    body = env.s3.get_object(Bucket=env.store.bucket, Key="v=1/exports/peregrine/nightly.csv")["Body"].read()
    return pd.read_csv(io.BytesIO(body))


def _nightly(env, station, nd):
    return env.store.read_nightly([env.store.nightly_key(station, nd)]).iloc[0]


def test_cycle_processes_new_scans_once(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=3))
    loop = LiveLoop(live_env.ctx)
    assert loop.cycle(NOW).processed == 3
    assert loop.cycle(NOW + timedelta(minutes=5)).processed == 0
    out = _export(live_env)
    assert (out["date"] == str(ND)).sum() == 1                       # Sep 30 is in the lookback too: own row
    assert live_env.ctx.heartbeat_path.exists()


def test_out_of_season_does_nothing_unless_ignored(live_env):
    put(live_env.public, night_keys(KOKX, date(2025, 12, 1), n=2))
    now = night_mid(KOKX, date(2025, 12, 1))
    assert LiveLoop(live_env.ctx).cycle(now).processed == 0
    assert LiveLoop(live_env.ctx, ignore_season=True).cycle(now).processed == 2


def test_restart_seeds_from_store_and_catches_up(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=2))
    LiveLoop(live_env.ctx).cycle(NOW)
    put(live_env.public, night_keys(KOKX, ND, n=4))                 # 2 more landed while "down"
    fresh = LiveLoop(live_env.ctx)                                  # new process, empty caches
    assert fresh.cycle(NOW + timedelta(hours=1)).processed == 2
    assert _nightly(live_env, "KOKX", ND)["fraction_missing"] < 1.0


def test_previous_night_is_still_checked_after_sunrise(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=2))
    morning = night_mid(KOKX, ND) + timedelta(hours=8)             # daytime on Oct 2
    assert LiveLoop(live_env.ctx).cycle(morning).processed == 2


def test_failed_scan_does_not_stop_cycle(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=2))
    calls = []

    def runner(path, timeout_s=180):
        calls.append(path)
        if len(calls) == 1:
            raise Vol2BirdError("corrupt")
        return fixture_runner(path)

    live_env.ctx.runner = runner
    r = LiveLoop(live_env.ctx, workers=1).cycle(NOW)
    assert (r.processed, r.failed) == (1, 1)


def test_stalled_metric(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=1))

    def always_failing(path, timeout_s=180):
        raise Vol2BirdError("nope")

    live_env.ctx.runner = always_failing
    loop = LiveLoop(live_env.ctx)
    loop.cycle(NOW)
    assert loop.last_metrics["Stalled"] == 0
    loop.cycle(NOW + timedelta(minutes=61))
    assert loop.last_metrics["Stalled"] == 1


def test_metrics_reach_cloudwatch(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=1))
    loop = LiveLoop(live_env.ctx)
    loop.cycle(NOW)
    names = {m["MetricName"] for m in live_env.ctx.cw.list_metrics(Namespace="Nexrad")["Metrics"]}
    assert {"Heartbeat", "ScansProcessed", "ScansFailed", "Stalled", "ExportRows"} <= names
    assert loop.last_metrics["ExportRows"] == 2                     # tonight + last night (no scans)


def test_run_forever_survives_a_failing_cycle(live_env):
    loop = LiveLoop(live_env.ctx)
    seen, sleeps = [], []

    def flaky(now):
        seen.append(now)
        if len(seen) == 1:
            raise RuntimeError("transient")

    loop.cycle = flaky
    loop.run_forever(sleep=sleeps.append, max_cycles=2)
    assert len(seen) == 2 and len(sleeps) == 2 and all(0 <= s <= 300 for s in sleeps)
