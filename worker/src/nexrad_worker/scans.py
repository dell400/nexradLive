"""Find completed volume scans in the public Unidata NEXRAD bucket."""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

import boto3
from botocore import UNSIGNED
from botocore.config import Config

from .model import PUBLIC_BUCKET, ScanRef, Station
from .timeutil import night_window

_KEY = re.compile(r"^\d{4}/\d{2}/\d{2}/(?P<site>[A-Z0-9]{4})/(?P=site)(?P<ts>\d{8}_\d{6})_V06$")


POOL = 64  # room for every worker on the 16-core backfill server (botocore default: 10)


def public_s3():
    """Anonymous client; the bucket only answers in us-east-1."""
    return boto3.client("s3", region_name="us-east-1", config=Config(signature_version=UNSIGNED, max_pool_connections=POOL))


def parse_key(key: str) -> ScanRef | None:
    m = _KEY.match(key)
    if not m:
        return None
    ts = datetime.strptime(m["ts"], "%Y%m%d_%H%M%S").replace(tzinfo=UTC)
    return ScanRef(m["site"], ts, key)


def list_scans(s3, station_id: str, day: date) -> list[ScanRef]:
    prefix = f"{day:%Y/%m/%d}/{station_id}/"
    by_time: dict[datetime, ScanRef] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=PUBLIC_BUCKET, Prefix=prefix):
        for obj in page.get("Contents", []):
            ref = parse_key(obj["Key"])
            if ref is not None:
                by_time.setdefault(ref.time, ref)
    return [by_time[t] for t in sorted(by_time)]


def scans_for_night(s3, st: Station, night_date: date) -> list[ScanRef]:
    start, end = night_window(st, night_date)
    refs: list[ScanRef] = []
    day = start.date()
    while day <= end.date():
        refs.extend(r for r in list_scans(s3, st.id, day) if start <= r.time < end)
        day += timedelta(days=1)
    return sorted(refs, key=lambda r: r.time)
