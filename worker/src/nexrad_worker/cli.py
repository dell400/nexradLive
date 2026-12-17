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


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    live = sub.add_parser("live", help="always-on 5-minute loop")
    live.add_argument("--ignore-season", action="store_true")
    live.add_argument("--workers", type=int, default=3)
    live.add_argument("--stations", type=_stations, default=None, help="limit to these stations (testing)")

    bf = sub.add_parser("backfill", help="process a date range of nights")
    bf.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    bf.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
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
    return p.parse_args(argv)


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
        print(json.dumps(run_backfill(ctx, a.start, a.end, a.stations)))
    elif a.cmd == "bench":
        from .backfill import bench
        print(json.dumps(bench(ctx, a.station.upper(), a.night, a.workers)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
