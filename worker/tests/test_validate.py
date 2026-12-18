from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from nexrad_worker.validate import (VALIDATION_NIGHTS, VALIDATION_STATIONS, best_offset, compare,
                                    load_darkeco_daily, write_report)

rng = np.random.default_rng(0)
N = 40
df = pd.DataFrame({
    "station": ["KOKX"] * N,
    "date": [date(2025, 9, 1) + timedelta(days=i) for i in range(N)],
    "reflectivity_hours": 10 ** rng.uniform(1, 4, N),
    "direction": rng.uniform(150, 250, N),
})


def test_validation_set_matches_plan():
    assert len(VALIDATION_STATIONS) == 10 and len(VALIDATION_NIGHTS) == 20
    assert date(2025, 10, 25) in VALIDATION_NIGHTS and date(2025, 4, 15) in VALIDATION_NIGHTS


def test_compare_identical_passes():
    r = compare(df, df.copy(), 0)
    assert r["r_log"] == pytest.approx(1) and r["median_ratio"] == pytest.approx(1) and r["passes"]
    assert r["n"] == N


def test_compare_ratio_out_of_band_fails():
    theirs = df.copy()
    theirs["reflectivity_hours"] *= 1.25
    r = compare(df, theirs, 0)
    assert r["median_ratio"] == pytest.approx(0.8) and not r["passes"]


def test_compare_ratio_inside_band_passes():
    theirs = df.copy()
    theirs["reflectivity_hours"] /= 1.14
    assert compare(df, theirs, 0)["passes"]


def test_direction_uses_circular_difference():
    a = df.assign(direction=355.0)
    b = df.assign(direction=5.0)
    assert compare(a, b, 0)["dir_mae_deg"] == pytest.approx(10)


def test_direction_over_15_fails():
    assert not compare(df, df.assign(direction=df.direction + 16), 0)["passes"]


def test_best_offset_finds_shift():
    shifted = df.assign(date=df.date + timedelta(days=1))
    assert best_offset(df, shifted) == 1


def test_load_darkeco_daily_night_only(tmp_path):
    d = tmp_path / "daily"
    d.mkdir()
    (d / "2025-daily.csv").write_text(
        "station,date,period,period_length,fraction_missing,fraction_filled,reflectivity_hours,"
        "reflectivity_hours_unfiltered,traffic,traffic_unfiltered,u,v,direction,speed,fraction_rain\n"
        "KOKX,2025-10-01,day,11,0,0,240,347,7796,10732,-4.8,-7.4,212.6,9.0,0.16\n"
        "KOKX,2025-10-01,night,12,0,0,2430,2468,99164,100628,-8.7,-6.8,231.5,11.3,0.06\n"
        "KBOX,2025-10-01,night,12,0,0,10,10,1,1,0,1,0,1,0\n")
    out = load_darkeco_daily(tmp_path, ["KOKX"], [date(2025, 10, 1)])
    assert len(out) == 1 and out.iloc[0]["reflectivity_hours"] == 2430 and out.iloc[0]["date"] == date(2025, 10, 1)


def test_write_report(tmp_path):
    res = {"offset": 0, "overall": compare(df, df, 0), "per_station": {"KOKX": compare(df, df, 0)}}
    path = write_report(res, df, df, tmp_path)
    text = path.read_text()
    assert "PASS" in text and "0.93" in text
    assert (tmp_path / "reflectivity_scatter.png").exists()


def test_their_direction_comes_from_their_u_and_v(tmp_path):
    # Dark Ecology's daily `direction` column averages angles without wrapping, so northward nights
    # are wrong there: KFWS 2025-09-20 has u=-3.237, v=6.724 (bearing 334) but direction=247.2.
    d = tmp_path / "daily"
    d.mkdir()
    (d / "2025-daily.csv").write_text(
        "station,date,period,period_length,fraction_missing,fraction_filled,reflectivity_hours,"
        "reflectivity_hours_unfiltered,traffic,traffic_unfiltered,u,v,direction,speed,fraction_rain\n"
        "KFWS,2025-09-20,night,11.8,0,0,2236.8,2300,1,1,-3.23709,6.72402,247.211,8.97,0.04\n"
        "KFWS,2025-10-10,night,12.5,0,0,9943.5,10067,1,1,-1.98055,-3.64164,208.624,5.45,0.04\n")
    out = load_darkeco_daily(tmp_path, ["KFWS"], [date(2025, 9, 20), date(2025, 10, 10)])
    assert out["direction"].tolist() == pytest.approx([334.3, 208.5], abs=0.1)
