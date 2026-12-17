"""Review fixes C2, I1, I2, I3 for the live loop."""
from datetime import date, timedelta

import pytest

from conftest import KBOX, KOKX, fixture_runner, night_keys, night_mid, put
from nexrad_worker.live import LiveLoop
from nexrad_worker.timeutil import night_window
from nexrad_worker.vol2bird import Vol2BirdError

ND = date(2025, 10, 1)
NOW = night_mid(KOKX, ND)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_cycle_stops_at_time_budget_and_carries_over(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=6))
    clock = FakeClock()

    def slow(path, timeout_s=180):
        clock.t += 10
        return fixture_runner(path)

    live_env.ctx.runner = slow
    loop = LiveLoop(live_env.ctx, workers=1, budget_s=25, clock=clock)
    first = loop.cycle(NOW).processed
    second = loop.cycle(NOW + timedelta(minutes=5)).processed
    assert first < 6 and first + second == 6


def test_heartbeat_is_touched_as_scans_finish(live_env):
    put(live_env.public, night_keys(KOKX, ND, n=2))
    seen = []

    def runner(path, timeout_s=180):
        seen.append(live_env.ctx.heartbeat_path.exists())
        return fixture_runner(path)

    live_env.ctx.runner = runner
    LiveLoop(live_env.ctx, workers=1).cycle(NOW)
    assert seen == [False, True]


def test_night_with_no_scans_still_gets_a_row(live_env):
    LiveLoop(live_env.ctx).cycle(NOW)
    row = live_env.store.read_nightly([live_env.store.nightly_key("KOKX", ND)]).iloc[0]
    assert row["fraction_missing"] == 1.0


def test_stalled_only_while_a_night_is_in_progress(live_env):
    def failing(path, timeout_s=180):
        raise Vol2BirdError("nope")

    put(live_env.public, night_keys(KOKX, ND, n=1))
    live_env.ctx.runner = failing
    loop = LiveLoop(live_env.ctx)
    loop.cycle(NOW)
    _, sunrise = night_window(KOKX, ND)
    loop.cycle(sunrise + timedelta(hours=4))                      # daytime, lookback night still active
    assert loop.last_metrics["Stalled"] == 0
    next_start, _ = night_window(KOKX, ND + timedelta(days=1))
    loop.cycle(next_start + timedelta(minutes=5))                  # just after the next sunset
    assert loop.last_metrics["Stalled"] == 0


def test_one_bad_station_night_does_not_abort_the_cycle(live_env):
    live_env.ctx.stations = [KOKX, KBOX]
    bad_key = live_env.store.profile_key(
        __import__("nexrad_worker.scans", fromlist=["parse_key"]).parse_key(night_keys(KOKX, ND, 1)[0]), ND)
    live_env.s3.put_object(Bucket=live_env.store.bucket, Key=bad_key, Body=b"not parquet")
    put(live_env.public, night_keys(KBOX, ND, n=2))
    r = LiveLoop(live_env.ctx).cycle(night_mid(KBOX, ND))
    assert r.processed == 2


def test_live_heartbeat_metric_has_service_dimension(live_env):
    LiveLoop(live_env.ctx).cycle(NOW)
    dims = [m["Dimensions"] for m in live_env.ctx.cw.list_metrics(Namespace="Nexrad", MetricName="Heartbeat")["Metrics"]]
    assert [{"Name": "Service", "Value": "live"}] in dims
