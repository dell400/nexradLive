"""Night windows (local sunset -> next sunrise) and migration seasons."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from astral import Observer
from astral.sun import sunrise, sunset

from .model import Station

Season = Literal["spring", "fall"]


def night_window(st: Station, night_date: date) -> tuple[datetime, datetime]:
    """UTC (start, end) of the night that begins at local sunset on night_date."""
    obs = Observer(latitude=st.lat, longitude=st.lon)
    tz = ZoneInfo(st.tz)
    start = sunset(obs, night_date, tzinfo=tz)
    end = sunrise(obs, night_date + timedelta(days=1), tzinfo=tz)
    return start.astimezone(UTC), end.astimezone(UTC)


def night_date_for(st: Station, ts: datetime) -> date | None:
    """The night date whose window contains ts, or None during daytime."""
    local_day = ts.astimezone(ZoneInfo(st.tz)).date()
    for d in (local_day, local_day - timedelta(days=1)):
        start, end = night_window(st, d)
        if start <= ts < end:
            return d
    return None


def season_of(night_date: date) -> Season | None:
    md = (night_date.month, night_date.day)
    if (3, 1) <= md <= (6, 15):
        return "spring"
    if (8, 1) <= md <= (11, 15):
        return "fall"
    return None


def season_label(night_date: date) -> str:
    season = season_of(night_date)
    if season is None:
        raise ValueError(f"{night_date} is outside the migration seasons")
    return f"{night_date.year}-{season}"


def in_season_night(st: Station, ts: datetime) -> bool:
    nd = night_date_for(st, ts)
    return nd is not None and season_of(nd) is not None
