import math
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from conftest import FIXTURES, KOKX
from nexrad_worker.aggregate import direction_deg, five_minute, nightly, summarize_scan
from nexrad_worker.model import DARKECO_SCALE, ScanSummary

nan = float("nan")
T0 = datetime(2025, 10, 1, 23, 0, tzinfo=UTC)


def prof(rows):
    return pd.DataFrame(rows, columns=["height", "eta", "u", "v", "ff", "gap", "n_dbz", "n_dbz_all"])


def summ(t, refl=10.0, u=1.0, v=0.0):
    return ScanSummary(t, refl, refl / 11, u, v, math.hypot(u, v), 500.0, 0.0)


def test_vertical_integration_and_density():
    s = summarize_scan(prof([(0, 100, 1, 0, 1, False, 9, 10), (200, 300, 3, 0, 3, False, 9, 10)]), T0)
    vir = (100 + 300) * 0.2                                              # 80 cm^2/km^2 from vol2bird
    assert s.reflectivity == pytest.approx(vir * DARKECO_SCALE)          # on Dark Ecology's scale
    assert s.bird_density == pytest.approx(vir * DARKECO_SCALE / 11)
    assert s.u == pytest.approx((100 * 1 + 300 * 3) / 400)             # 2.5
    assert s.mean_height == pytest.approx((100 * 100 + 300 * 300) / 400)  # 250
    assert s.rain_fraction == pytest.approx(0.1)


def test_gap_layers_excluded_from_velocity_but_not_reflectivity():
    s = summarize_scan(prof([(0, 100, 1, 0, 1, False, 1, 1), (200, 100, 9, 0, 9, True, 1, 1)]), T0)
    assert s.reflectivity == pytest.approx(40 * DARKECO_SCALE) and s.u == pytest.approx(1)


def test_darkeco_scale_is_the_measured_vol2bird_excess():
    # vol2bird profiles integrate to about 1.35x Dark Ecology's for the same scans (docs/calibration.md)
    assert 0.6 < DARKECO_SCALE < 0.9


def test_all_na_profile_gives_nan_summary():
    s = summarize_scan(prof([(0, nan, nan, nan, nan, True, 0, 0)]), T0)
    assert math.isnan(s.reflectivity) and math.isnan(s.u) and math.isnan(s.rain_fraction)


def test_real_kokx_profile_is_southwest_bound():
    s = summarize_scan(pd.read_csv(FIXTURES / "kokx_profile.csv"), T0)
    assert 200 < direction_deg(s.u, s.v) < 260 and s.reflectivity > 0


@pytest.mark.parametrize("u,v,deg", [(0, 1, 0), (1, 0, 90), (0, -1, 180), (-1, 0, 270), (1, 1, 45), (-1, 1, 315)])
def test_direction_wraps(u, v, deg):
    assert direction_deg(u, v) == pytest.approx(deg, abs=1e-6)


def test_five_minute_filled_and_missing():
    w = (T0, T0 + timedelta(minutes=60))
    df = five_minute([summ(T0 + timedelta(minutes=2))], w)
    assert len(df) == 12
    assert not df.loc[0, "missing"] and not df.loc[0, "filled"]   # 2 min away
    assert df.loc[3, "filled"]                                     # 13 min away
    assert df.loc[7, "missing"]                                    # 33 min away


def test_nightly_weights_and_gaps():
    fm = five_minute([summ(T0, refl=10, u=1, v=0), summ(T0 + timedelta(minutes=5), refl=30, u=-1, v=0)],
                     (T0, T0 + timedelta(minutes=10)))
    row = nightly(fm, KOKX, date(2025, 10, 1))
    assert row["reflectivity"] == pytest.approx(20) and row["u"] == pytest.approx(-0.5)
    assert row["season"] == "fall" and row["station"] == "KOKX" and row["date"] == date(2025, 10, 1)
    assert row["reflectivity_hours"] == pytest.approx((10 + 30) * 5 / 60)


def test_nightly_no_scans():
    row = nightly(five_minute([], (T0, T0 + timedelta(hours=1))), KOKX, date(2025, 10, 1))
    assert row["fraction_missing"] == 1.0 and math.isnan(row["bird_density"])
    assert row["lat"] == KOKX.lat
