"""Final-review fixes outside the live loop: I2 (backfill), I6 (version isolation), M1 (no scratch for validate)."""
from datetime import UTC, date, datetime

import pandas as pd

from conftest import KOKX
from nexrad_worker.backfill import run_backfill
from nexrad_worker.export import to_peregrine

ND = date(2025, 10, 1)
DAY = lambda: datetime(2026, 1, 5, 17, tzinfo=UTC)  # noqa: E731


def test_backfill_night_with_no_scans_still_gets_a_row(live_env):
    run_backfill(live_env.ctx, ND, ND, ["KOKX"], clock=DAY)
    row = live_env.store.read_nightly([live_env.store.nightly_key("KOKX", ND)]).iloc[0]
    assert row["fraction_missing"] == 1.0


def test_make_context_uses_nexrad_version(monkeypatch, tmp_path, aws_env):
    from nexrad_worker.context import make_context
    monkeypatch.setenv("NEXRAD_BUCKET", "b")
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "s"))
    monkeypatch.setenv("NEXRAD_VERSION", "v=test")
    assert make_context().store.version == "v=test"


def test_make_context_can_skip_creating_scratch(monkeypatch, tmp_path, aws_env):
    from nexrad_worker.context import make_context
    monkeypatch.setenv("NEXRAD_BUCKET", "b")
    monkeypatch.setenv("SCRATCH_DIR", str(tmp_path / "nope"))
    make_context(create_scratch=False)
    assert not (tmp_path / "nope").exists()


def test_export_drops_out_of_season_rows():
    base = {"station": "KOKX", "bird_density": 1.0, "reflectivity": 1.0, "u": 0.0, "v": 1.0, "direction": 0.0,
            "speed": 1.0, "mean_height": 500.0, "rain_fraction": 0.0, "lat": 40.0, "lon": -72.0}
    df = pd.DataFrame([{**base, "date": "2025-10-01", "season": "fall"},
                       {**base, "date": "2025-12-01", "season": None}])
    assert list(to_peregrine(df)["date"]) == ["2025-10-01"]


def test_s3_clients_have_room_for_a_16_core_backfill():
    # 16 workers on the backfill server each hold a connection to both buckets;
    # botocore's default pool of 10 discards connections and logs a warning per scan.
    from nexrad_worker.context import make_context
    from nexrad_worker.scans import public_s3
    assert public_s3().meta.config.max_pool_connections >= 32
    import os
    os.environ.setdefault("NEXRAD_BUCKET", "b")
    ctx = make_context(create_scratch=False)
    assert ctx.store.s3.meta.config.max_pool_connections >= 32
