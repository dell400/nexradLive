"""Profile -> per-scan summary -> 5-minute series -> nightly row.

Definitions follow docs/superpowers/specs/2026-12-17-nexrad-v1-design.md and the plan's Task 5 decisions.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from .model import BIRD_RCS_CM2, DARKECO_SCALE, LAYER_KM, ScanSummary, Station
from .timeutil import season_of

NAN = float("nan")
STEP = timedelta(minutes=5)
NORMAL_MAX = timedelta(minutes=10)   # nearest scan within 10 min: a normal step
FILLED_MAX = timedelta(minutes=30)   # 10-30 min: filled; beyond: missing
FIVEMIN_VALUES = ["reflectivity", "bird_density", "u", "v", "speed", "direction", "mean_height", "rain_fraction"]


def _weighted(values: np.ndarray, weights: np.ndarray) -> float:
    ok = ~np.isnan(values) & ~np.isnan(weights)
    wsum = weights[ok].sum()
    return float((values[ok] * weights[ok]).sum() / wsum) if ok.any() and wsum > 0 else NAN


def direction_deg(u: float, v: float) -> float:
    if math.isnan(u) or math.isnan(v):
        return NAN
    return math.degrees(math.atan2(u, v)) % 360.0


def summarize_scan(profile: pd.DataFrame, scan_time: datetime) -> ScanSummary:
    eta = profile["eta"].to_numpy(dtype=float)
    if np.isnan(eta).all():
        reflectivity = NAN
    else:
        reflectivity = float(np.nansum(eta) * LAYER_KM * DARKECO_SCALE)

    gap = profile["gap"].astype(bool).to_numpy()
    u = profile["u"].to_numpy(dtype=float)
    v = profile["v"].to_numpy(dtype=float)
    ff = profile["ff"].to_numpy(dtype=float)
    vel_w = np.where(gap | np.isnan(u) | np.isnan(v), NAN, eta)

    heights = profile["height"].to_numpy(dtype=float) + LAYER_KM * 1000 / 2
    n_dbz = profile["n_dbz"].to_numpy(dtype=float)
    n_all = profile["n_dbz_all"].to_numpy(dtype=float)
    total = np.nansum(n_all)
    rain = float(1 - np.nansum(n_dbz) / total) if total > 0 else NAN

    return ScanSummary(
        time=scan_time,
        reflectivity=reflectivity,
        bird_density=reflectivity / BIRD_RCS_CM2,
        u=_weighted(u, vel_w),
        v=_weighted(v, vel_w),
        speed=_weighted(ff, vel_w),
        mean_height=_weighted(heights, eta),
        rain_fraction=rain,
    )


def _ceil5(t: datetime) -> datetime:
    base = t.replace(second=0, microsecond=0)
    if base < t:
        base += timedelta(minutes=1)
    return base + timedelta(minutes=(-base.minute) % 5)


def five_minute(summaries: list[ScanSummary], window: tuple[datetime, datetime]) -> pd.DataFrame:
    start, end = window
    scans = sorted(summaries, key=lambda s: s.time)
    rows = []
    t = _ceil5(start)
    while t < end:
        nearest = min(scans, key=lambda s: (abs(s.time - t), s.time), default=None)
        dist = abs(nearest.time - t) if nearest else None
        missing = nearest is None or dist > FILLED_MAX
        row = {"datetime": t, "filled": (not missing) and dist > NORMAL_MAX, "missing": missing}
        if missing:
            row.update({k: NAN for k in FIVEMIN_VALUES})
        else:
            row.update(reflectivity=nearest.reflectivity, bird_density=nearest.bird_density, u=nearest.u,
                       v=nearest.v, speed=nearest.speed, direction=direction_deg(nearest.u, nearest.v),
                       mean_height=nearest.mean_height, rain_fraction=nearest.rain_fraction)
        rows.append(row)
        t += STEP
    return pd.DataFrame(rows, columns=["datetime", *FIVEMIN_VALUES, "filled", "missing"])


def nightly(fivemin: pd.DataFrame, st: Station, night_date: date) -> dict:
    n = len(fivemin)
    ok = fivemin[~fivemin["missing"].astype(bool)] if n else fivemin
    refl = ok["reflectivity"].to_numpy(dtype=float)

    def mean(col: str) -> float:
        vals = ok[col].to_numpy(dtype=float)
        return float(np.nanmean(vals)) if len(vals) and not np.isnan(vals).all() else NAN

    def wmean(col: str) -> float:
        return _weighted(ok[col].to_numpy(dtype=float), refl) if len(ok) else NAN

    u, v = wmean("u"), wmean("v")
    return {
        "station": st.id,
        "date": night_date,
        "season": season_of(night_date),
        "bird_density": mean("bird_density"),
        "reflectivity": mean("reflectivity"),
        "u": u,
        "v": v,
        "direction": direction_deg(u, v),
        "speed": wmean("speed"),
        "mean_height": wmean("mean_height"),
        "rain_fraction": mean("rain_fraction"),
        "lat": st.lat,
        "lon": st.lon,
        "fraction_missing": float((n - len(ok)) / n) if n else 1.0,
        "reflectivity_hours": float(np.nansum(refl) * STEP.total_seconds() / 3600) if len(ok) else NAN,
        "n_steps": n,
    }
