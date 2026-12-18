"""Compare our nightly output with the Dark Ecology daily `period=night` rows (2025)."""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

VALIDATION_STATIONS = ["KOKX", "KBOX", "KDOX", "KMHX", "KJAX", "KLOT", "KFWS", "KMPX", "KFTG", "KMUX"]
VALIDATION_NIGHTS = (
    [date(2025, 9, d) for d in (10, 15, 20, 25, 30)] + [date(2025, 10, d) for d in (5, 10, 15, 20, 25)]
    + [date(2025, 4, d) for d in (15, 20, 25, 30)] + [date(2025, 5, d) for d in (5, 10, 15, 20, 25, 30)]
)
R_MIN = 0.93
RATIO_BAND = (0.9, 1.15)
DIR_MAX_DEG = 15.0
COLUMNS = ["station", "date", "reflectivity_hours", "u", "v", "speed", "direction"]


def load_darkeco_daily(path: Path, stations: list[str], dates: list[date]) -> pd.DataFrame:
    """Read <path>/daily/<year>-daily.csv (or <path>/<year>-daily.csv) for the needed years."""
    frames = []
    for year in sorted({d.year for d in dates}):
        f = next(p for p in (path / "daily" / f"{year}-daily.csv", path / f"{year}-daily.csv") if p.exists())
        df = pd.read_csv(f)
        frames.append(df[(df["period"] == "night") & df["station"].isin(stations)])
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.date
    # Their `direction` column averages angles without wrapping (wrong on northward nights), so
    # recompute it from their reflectivity-weighted u and v, the same way ours is computed.
    out["direction"] = np.degrees(np.arctan2(out["u"], out["v"])) % 360.0
    return out[out["date"].isin(set(dates))][COLUMNS].reset_index(drop=True)


def _circ_diff(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.abs((a - b + 180.0) % 360.0 - 180.0)


def compare(ours: pd.DataFrame, theirs: pd.DataFrame, date_offset_days: int) -> dict:
    """Match our night D to their row dated D + offset, then apply the agreed tolerance."""
    o = ours[["station", "date", "reflectivity_hours", "direction"]].copy()
    o["date"] = [d + timedelta(days=date_offset_days) for d in o["date"]]
    m = o.merge(theirs[["station", "date", "reflectivity_hours", "direction"]], on=["station", "date"],
                suffixes=("_ours", "_theirs"))
    pos = m[(m["reflectivity_hours_ours"] > 0) & (m["reflectivity_hours_theirs"] > 0)]
    if len(pos) < 3:
        return {"n": len(pos), "r_log": float("nan"), "median_ratio": float("nan"),
                "dir_mae_deg": float("nan"), "passes": False}
    r_log = float(np.corrcoef(np.log10(pos["reflectivity_hours_ours"]), np.log10(pos["reflectivity_hours_theirs"]))[0, 1])
    ratio = float(np.median(pos["reflectivity_hours_ours"] / pos["reflectivity_hours_theirs"]))
    strong = pos[pos["reflectivity_hours_theirs"] > pos["reflectivity_hours_theirs"].quantile(0.25)]
    strong = strong.dropna(subset=["direction_ours", "direction_theirs"])
    dir_mae = float(_circ_diff(strong["direction_ours"].to_numpy(), strong["direction_theirs"].to_numpy()).mean()) \
        if len(strong) else float("nan")
    passes = bool(r_log >= R_MIN and RATIO_BAND[0] <= ratio <= RATIO_BAND[1] and dir_mae <= DIR_MAX_DEG)
    return {"n": len(pos), "r_log": r_log, "median_ratio": ratio, "dir_mae_deg": dir_mae, "passes": passes}


def best_offset(ours: pd.DataFrame, theirs: pd.DataFrame) -> int:
    def score(k: int) -> float:
        r = compare(ours, theirs, k)["r_log"]
        return -np.inf if np.isnan(r) else r
    return max((-1, 0, 1), key=score)


def write_report(results: dict, ours: pd.DataFrame, theirs: pd.DataFrame, out_dir: Path) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    off = results["offset"]
    o = ours.assign(date=[d + timedelta(days=off) for d in ours["date"]])
    m = o.merge(theirs, on=["station", "date"], suffixes=("_ours", "_theirs"))
    fig, ax = plt.subplots(figsize=(5, 5))
    ax.loglog(m["reflectivity_hours_theirs"], m["reflectivity_hours_ours"], "o", alpha=0.6)
    lo, hi = m[["reflectivity_hours_theirs", "reflectivity_hours_ours"]].stack().pipe(
        lambda s: (s[s > 0].min(), s.max())) if len(m) else (1, 10)
    ax.plot([lo, hi], [lo, hi], "k--", lw=1)
    ax.set_xlabel("Dark Ecology reflectivity_hours (cm² h / km²)")
    ax.set_ylabel("Ours")
    ax.set_title("Nightly reflectivity, validation nights")
    fig.tight_layout()
    fig.savefig(out_dir / "reflectivity_scatter.png", dpi=120)
    plt.close(fig)

    ov = results["overall"]
    lines = [
        "# Validation against Dark Ecology (2025 nights)",
        "",
        f"Overall: **{'PASS' if ov['passes'] else 'FAIL'}**. Date offset used: {off:+d} day(s) "
        "(their `date` = our night date + offset).",
        "",
        f"Tolerance: log10 reflectivity_hours r ≥ {R_MIN}; median ratio ours/theirs in "
        f"{RATIO_BAND[0]}–{RATIO_BAND[1]}; mean |Δ direction| ≤ {DIR_MAX_DEG:.0f}° on nights above their 25th percentile.",
        "",
        "| Scope | n | r (log) | median ratio | mean Δdir (°) | result |",
        "|---|---|---|---|---|---|",
    ]

    def fmt(name: str, r: dict) -> str:
        return (f"| {name} | {r['n']} | {r['r_log']:.3f} | {r['median_ratio']:.3f} | {r['dir_mae_deg']:.1f} | "
                f"{'PASS' if r['passes'] else 'FAIL'} |")

    lines.append(fmt("all", ov))
    lines += [fmt(s, r) for s, r in sorted(results["per_station"].items())]
    lines += ["", "![scatter](reflectivity_scatter.png)", ""]
    path = out_dir / "report.md"
    path.write_text("\n".join(lines))
    return path


def run(ours: pd.DataFrame, theirs: pd.DataFrame, out_dir: Path) -> dict:
    off = best_offset(ours, theirs)
    res = {"offset": off, "overall": compare(ours, theirs, off),
           "per_station": {s: compare(ours[ours.station == s], theirs[theirs.station == s], off)
                           for s in sorted(set(ours["station"]))}}
    write_report(res, ours, theirs, out_dir)
    return res


def main(args) -> int:
    from .context import make_context

    ctx = make_context(create_scratch=False)  # validate only reads; it runs on a laptop
    wanted = {ctx.store.nightly_key(s, d) for s in VALIDATION_STATIONS for d in VALIDATION_NIGHTS}
    keys = sorted(set(ctx.store.nightly_etags()) & wanted)
    ours = ctx.store.read_nightly(keys)
    ours["date"] = pd.to_datetime(ours["date"]).dt.date
    theirs = load_darkeco_daily(args.darkeco, VALIDATION_STATIONS, VALIDATION_NIGHTS)
    res = run(ours, theirs, args.out)
    log.info("validation %s: %s", "PASS" if res["overall"]["passes"] else "FAIL", res["overall"])
    return 0 if res["overall"]["passes"] else 1
