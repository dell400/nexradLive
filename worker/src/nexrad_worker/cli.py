"""`worker` command line: live | backfill | bench | selftest | validate."""
from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from datetime import date
from pathlib import Path


def _stations(s: str) -> list[str]:
    return [x.strip().upper() for x in s.split(",") if x.strip()]


def _dates(s: str) -> list[date]:
    return [date.fromisoformat(x.strip()) for x in s.split(",") if x.strip()]


def _backfill_job(s: str) -> tuple[str, str]:
    """NAME:FROM:TO -> (NAME, "backfill --from FROM --to TO"); no spaces, so it survives a job file."""
    try:
        name, start, end = s.split(":")
        date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise argparse.ArgumentTypeError("expected NAME:YYYY-MM-DD:YYYY-MM-DD") from None
    return name, f"backfill --from {start} --to {end}"


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    live = sub.add_parser("live", help="always-on 5-minute loop")
    live.add_argument("--ignore-season", action="store_true")
    live.add_argument("--workers", type=int, default=3)
    live.add_argument("--stations", type=_stations, default=None, help="limit to these stations (testing)")

    bf = sub.add_parser("backfill", help="process a date range of nights")
    bf.add_argument("--from", dest="start", type=date.fromisoformat)
    bf.add_argument("--to", dest="end", type=date.fromisoformat)
    bf.add_argument("--dates", type=_dates, default=None, help="comma-separated night dates instead of a range")
    bf.add_argument("--stations", type=_stations, default=None)

    b = sub.add_parser("bench", help="time one station-night on this machine")
    b.add_argument("--station", required=True)
    b.add_argument("--night", type=date.fromisoformat, required=True)
    b.add_argument("--workers", type=int, default=3)

    st = sub.add_parser("selftest", help="run vol2bird+MistNet on one public scan")
    st.add_argument("key")

    v = sub.add_parser("validate", help="compare nightly output with Dark Ecology")
    v.add_argument("--darkeco", type=Path, required=True)
    v.add_argument("--out", type=Path, default=Path("validation"))

    g = sub.add_parser("gate", help="validate in S3; on PASS queue the next jobs; email the result either way")
    g.add_argument("--darkeco-key", required=True, help="our bucket's key for Dark Ecology's <year>-daily.csv")
    g.add_argument("--on-pass-backfill", dest="on_pass", type=_backfill_job, action="append", default=[],
                   help="NAME:FROM:TO backfill job to queue on PASS (repeatable)")
    a = p.parse_args(argv)
    if a.cmd == "backfill" and a.dates is None and not (a.start and a.end):
        p.error("backfill needs --from and --to, or --dates")
    if a.cmd == "gate":
        a.on_pass = dict(a.on_pass)
    return a


def _selftest(key: str) -> int:
    from .aggregate import direction_deg, summarize_scan
    from .model import PUBLIC_BUCKET
    from .scans import parse_key, public_s3
    from .vol2bird import run_vol2bird

    ref = parse_key(key)
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / ref.name
        public_s3().download_file(PUBLIC_BUCKET, key, str(local))
        df = run_vol2bird(local)
    s = summarize_scan(df, ref.time)
    print(json.dumps({"rows": len(df), "reflectivity": s.reflectivity, "direction": direction_deg(s.u, s.v)}))
    return 0 if len(df) == 25 else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    a = parse_args(sys.argv[1:] if argv is None else argv)
    if a.cmd == "selftest":
        return _selftest(a.key)
    if a.cmd == "validate":
        from .validate import main as validate_main
        return validate_main(a)
    if a.cmd == "gate":
        from .gate import main as gate_main
        return gate_main(a)

    from .context import make_context
    ctx = make_context()
    if a.cmd == "live":
        from dataclasses import replace

        from .live import LiveLoop
        if a.stations:
            ctx = replace(ctx, stations=[s for s in ctx.stations if s.id in a.stations])
        LiveLoop(ctx, workers=a.workers, ignore_season=a.ignore_season).run_forever()
    elif a.cmd == "backfill":
        from .backfill import run_backfill
        from .export import Exporter
        print(json.dumps(run_backfill(ctx, a.start, a.end, a.stations, dates=a.dates,
                                      export=Exporter(ctx.store).refresh)))
    elif a.cmd == "bench":
        from .backfill import bench
        print(json.dumps(bench(ctx, a.station.upper(), a.night, a.workers)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
