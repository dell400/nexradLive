from datetime import UTC, date, datetime, timedelta

from conftest import KOKX, night_keys, put

from nexrad_worker.backfill import EXPORT_EVERY, run_backfill


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 18, 12, tzinfo=UTC)

    def __call__(self):
        self.t += timedelta(minutes=7)   # each station-night "takes" 7 minutes
        return self.t


def test_backfill_refreshes_the_peregrine_export_as_it_goes(live_env):
    # The live server is parked between seasons; backfilled nights must still reach Peregrine.
    nights = [date(2025, 10, 1) + timedelta(days=i) for i in range(12)]
    put(live_env.public, [k for d in nights for k in night_keys(KOKX, d, n=1)])
    calls = []
    run_backfill(live_env.ctx, None, None, ["KOKX"], clock=Clock(), dates=nights, export=lambda: calls.append(1))
    # 12 nights x 7 min = 84 min: first night, then every 30 min, then once at the end
    assert EXPORT_EVERY == timedelta(minutes=30)
    assert 3 <= len(calls) <= 5


def test_a_failing_export_does_not_stop_the_backfill(live_env):
    d = date(2025, 10, 1)
    put(live_env.public, night_keys(KOKX, d, n=2))

    def boom():
        raise RuntimeError("export broke")
    assert run_backfill(live_env.ctx, None, None, ["KOKX"], clock=Clock(), dates=[d], export=boom)["processed"] == 2


def test_cli_backfill_refreshes_the_real_export(live_env, monkeypatch):
    import nexrad_worker.backfill as backfill
    import nexrad_worker.cli as cli
    import nexrad_worker.context as context
    seen = {}
    monkeypatch.setattr(context, "make_context", lambda **kw: live_env.ctx)
    monkeypatch.setattr(backfill, "run_backfill", lambda *a, **kw: seen.update(kw) or {})
    cli.main(["backfill", "--dates", "2025-10-01", "--stations", "KOKX"])
    assert seen["export"].__self__.store is live_env.ctx.store   # bound Exporter.refresh on our store
