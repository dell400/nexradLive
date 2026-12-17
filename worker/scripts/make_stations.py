"""Build src/nexrad_worker/data/stations.csv from Dark Ecology's nexrad-stations.csv.

Usage: python scripts/make_stations.py <nexrad-stations.csv> [out.csv]
Keeps CONUS NEXRAD sites and drops any with no _V06 scans in the public bucket on two 2026 dates.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import boto3
from botocore import UNSIGNED
from botocore.config import Config

EXCLUDED_STATES = {"AK", "HI", "PR", "GU", ""}
CHECK_DATES = ["2026/06/01", "2026/10/01"]


def has_scans(s3, station: str) -> bool:
    for d in CHECK_DATES:
        resp = s3.list_objects_v2(Bucket="unidata-nexrad-level2", Prefix=f"{d}/{station}/")
        if any(o["Key"].endswith("_V06") for o in resp.get("Contents", [])):
            return True
    return False


def main(src: str, out: str) -> None:
    s3 = boto3.client("s3", region_name="us-east-1", config=Config(signature_version=UNSIGNED))
    kept, dropped = [], []
    for r in csv.DictReader(open(src)):
        if r["stntype"] != "NEXRAD" or r["country"] != "UNITED STATES" or r["st"] in EXCLUDED_STATES:
            continue
        if not has_scans(s3, r["callsign"]):
            dropped.append((r["callsign"], f"no _V06 scans on {' or '.join(CHECK_DATES)}"))
            continue
        kept.append({"id": r["callsign"], "lat": r["lat"], "lon": r["lon"], "tz": r["tz"]})
    kept.sort(key=lambda r: r["id"])
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "lat", "lon", "tz"])
        w.writeheader()
        w.writerows(kept)
    print(f"kept {len(kept)}")
    for sid, why in dropped:
        print(f"dropped {sid}: {why}")


if __name__ == "__main__":
    here = Path(__file__).resolve().parent.parent
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else str(here / "src/nexrad_worker/data/stations.csv"))
