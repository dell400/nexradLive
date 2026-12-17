import io
from datetime import date, timedelta

import pandas as pd
import pytest

from nexrad_worker.export import ExportTooLarge, Exporter, to_peregrine

COLS = ["station", "date", "season", "bird_density", "reflectivity", "u", "v",
        "direction", "speed", "mean_height", "rain_fraction", "lat", "lon"]


def row(station, d, reflectivity=10.0, **kw):
    r = {"station": station, "date": d, "season": "fall", "bird_density": reflectivity / 11,
         "reflectivity": reflectivity, "u": 1.0, "v": -1.0, "direction": 135.0, "speed": 1.4,
         "mean_height": 600.0, "rain_fraction": 0.0, "lat": 40.0, "lon": -73.0,
         "fraction_missing": 0.0, "reflectivity_hours": 100.0, "n_steps": 140}
    r.update(kw)
    return r


def make_rows(n):
    d0 = date(2020, 1, 1)
    return pd.DataFrame([row(f"K{i % 143:03d}", d0 + timedelta(days=i // 143)) for i in range(n)])


def test_columns_and_order():
    df = to_peregrine(pd.DataFrame([row("KOKX", date(2025, 10, 1)), row("KBOX", date(2025, 10, 1))]))
    assert list(df.columns) == COLS
    assert df["date"].tolist() == ["2025-10-01", "2025-10-01"] and df["station"].tolist() == ["KBOX", "KOKX"]


def test_export_keeps_empty_nights():
    rows = pd.DataFrame([row("KOKX", date(2025, 10, 1)),
                         row("KBOX", date(2025, 10, 1), reflectivity=float("nan"), fraction_missing=1.0)])
    df = to_peregrine(rows)
    assert df["bird_density"].isna().sum() == 1 and len(df) == 2


def test_row_cap():
    with pytest.raises(ExportTooLarge):
        to_peregrine(make_rows(95_001))


def _read_csv(env):
    body = env.s3.get_object(Bucket=env.store.bucket, Key="v=1/exports/peregrine/nightly.csv")["Body"].read()
    return pd.read_csv(io.BytesIO(body))


def test_exporter_is_incremental_and_full_replace(env):
    env.store.put_nightly(row("KOKX", date(2025, 10, 1)))
    ex = Exporter(env.store)
    assert ex.refresh() == 1
    env.store.put_nightly(row("KOKX", date(2025, 10, 1), reflectivity=99.0))   # same key, updated
    env.store.put_nightly(row("KBOX", date(2025, 10, 1)))
    assert ex.refresh() == 2
    csv = _read_csv(env)
    assert len(csv) == 2 and csv.loc[csv.station == "KOKX", "reflectivity"].item() == 99


def test_exporter_skips_write_when_nothing_changed(env):
    env.store.put_nightly(row("KOKX", date(2025, 10, 1)))
    ex = Exporter(env.store)
    ex.refresh()
    env.s3.delete_object(Bucket=env.store.bucket, Key="v=1/exports/peregrine/nightly.csv")
    assert ex.refresh() == 1
    with pytest.raises(env.s3.exceptions.NoSuchKey):
        _read_csv(env)
