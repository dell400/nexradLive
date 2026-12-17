from datetime import UTC, date, datetime, timedelta

import pytest

from conftest import KMUX, KOKX
from nexrad_worker.timeutil import night_date_for, night_window, season_label, season_of


def test_kokx_night_2025_10_01_window():
    start, end = night_window(KOKX, date(2025, 10, 1))
    assert datetime(2025, 10, 1, 22, 30, tzinfo=UTC) < start < datetime(2025, 10, 1, 22, 50, tzinfo=UTC)
    assert datetime(2025, 10, 2, 10, 40, tzinfo=UTC) < end < datetime(2025, 10, 2, 11, 10, tzinfo=UTC)


def test_night_date_for_after_midnight_utc_is_previous_local_date():
    assert night_date_for(KOKX, datetime(2025, 10, 2, 3, 4, 16, tzinfo=UTC)) == date(2025, 10, 1)


def test_night_date_for_daytime_is_none():
    assert night_date_for(KOKX, datetime(2025, 10, 1, 17, 0, tzinfo=UTC)) is None


def test_dst_fall_back_night_is_one_hour_longer_in_utc_terms():
    s1, e1 = night_window(KOKX, date(2025, 11, 1))
    s2, e2 = night_window(KOKX, date(2025, 11, 2))
    assert abs((e2 - s2) - (e1 - s1)) < timedelta(minutes=10)  # astronomical night, not clock night
    assert night_date_for(KOKX, datetime(2025, 11, 2, 6, 30, tzinfo=UTC)) == date(2025, 11, 1)


def test_pacific_night_crosses_utc_date():
    s, e = night_window(KMUX, date(2025, 9, 15))
    assert s.date() == date(2025, 9, 16) and e.date() == date(2025, 9, 16)


@pytest.mark.parametrize("d,expected", [
    (date(2026, 2, 28), None), (date(2026, 3, 1), "spring"), (date(2026, 6, 15), "spring"),
    (date(2026, 6, 16), None), (date(2026, 7, 31), None), (date(2026, 8, 1), "fall"),
    (date(2026, 11, 15), "fall"), (date(2026, 11, 16), None)])
def test_season_edges(d, expected):
    assert season_of(d) == expected


def test_season_label():
    assert season_label(date(2025, 10, 1)) == "2025-fall"
    with pytest.raises(ValueError):
        season_label(date(2025, 12, 1))
