"""Our S3 bucket: versioned keys, Parquet/CSV reads and writes, failure markers.

The outputs are the ledger: a scan is done when its profile (or a 3-strike failure marker) exists.
"""
from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import pandas as pd

from .model import VERSION, ScanRef

MAX_ATTEMPTS = 3


def _parquet_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return buf.getvalue()


class Store:
    def __init__(self, s3, bucket: str, version: str = VERSION):
        self.s3 = s3
        self.bucket = bucket
        self.version = version

    # ---- keys -------------------------------------------------------------
    def _sn(self, kind: str, station: str, night_date: date) -> str:
        return f"{self.version}/{kind}/station={station}/date={night_date:%Y-%m-%d}"

    def profile_key(self, ref: ScanRef, night_date: date) -> str:
        return f"{self._sn('profiles', ref.station, night_date)}/{ref.name}.parquet"

    def fivemin_key(self, station: str, night_date: date) -> str:
        return f"{self._sn('fivemin', station, night_date)}/part.parquet"

    def nightly_key(self, station: str, night_date: date) -> str:
        return f"{self._sn('nightly', station, night_date)}.parquet"

    def failed_key(self, ref: ScanRef, night_date: date) -> str:
        return f"{self._sn('failed', ref.station, night_date)}/{ref.name}.json"

    @property
    def export_prefix(self) -> str:
        return f"{self.version}/exports/peregrine/"

    # ---- low level --------------------------------------------------------
    def _list(self, prefix: str) -> list[dict]:
        out: list[dict] = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            out.extend(page.get("Contents", []))
        return out

    def _put(self, key: str, body: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body)

    def _get(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    # ---- ledger -----------------------------------------------------------
    def list_profiles(self, station: str, night_date: date) -> list[str]:
        prefix = self._sn("profiles", station, night_date) + "/"
        return sorted(o["Key"].rsplit("/", 1)[-1].removesuffix(".parquet") for o in self._list(prefix))

    def done_names(self, station: str, night_date: date) -> set[str]:
        done = set(self.list_profiles(station, night_date))
        for obj in self._list(self._sn("failed", station, night_date) + "/"):
            if json.loads(self._get(obj["Key"])).get("attempts", 0) >= MAX_ATTEMPTS:
                done.add(obj["Key"].rsplit("/", 1)[-1].removesuffix(".json"))
        return done

    def failure_attempts(self, ref: ScanRef, night_date: date) -> int:
        try:
            return int(json.loads(self._get(self.failed_key(ref, night_date)))["attempts"])
        except self.s3.exceptions.NoSuchKey:
            return 0

    def record_failure(self, ref: ScanRef, night_date: date, error: str) -> int:
        attempts = self.failure_attempts(ref, night_date) + 1
        body = {"attempts": attempts, "last_error": error[-2000:], "key": ref.key}
        self._put(self.failed_key(ref, night_date), json.dumps(body).encode())
        return attempts

    # ---- data -------------------------------------------------------------
    def put_profile(self, ref: ScanRef, night_date: date, df: pd.DataFrame) -> None:
        self._put(self.profile_key(ref, night_date), _parquet_bytes(df))

    def get_profile(self, ref_name: str, station: str, night_date: date) -> pd.DataFrame:
        key = f"{self._sn('profiles', station, night_date)}/{ref_name}.parquet"
        return pd.read_parquet(io.BytesIO(self._get(key)))

    def put_fivemin(self, station: str, night_date: date, df: pd.DataFrame) -> None:
        self._put(self.fivemin_key(station, night_date), _parquet_bytes(df))

    def put_nightly(self, row: dict) -> None:
        self._put(self.nightly_key(row["station"], row["date"]), _parquet_bytes(pd.DataFrame([row])))

    def list_nightly(self, modified_after: datetime | None) -> list[tuple[str, datetime]]:
        objs = self._list(f"{self.version}/nightly/")
        return [(o["Key"], o["LastModified"]) for o in objs
                if modified_after is None or o["LastModified"] > modified_after]

    def nightly_etags(self) -> dict[str, str]:
        """Every nightly key with its ETag, so the exporter can see changes without a timestamp race."""
        return {o["Key"]: o["ETag"] for o in self._list(f"{self.version}/nightly/")}

    def read_nightly(self, keys: list[str]) -> pd.DataFrame:
        with ThreadPoolExecutor(32) as pool:  # first export after a restart reads every nightly file
            frames = list(pool.map(lambda k: pd.read_parquet(io.BytesIO(self._get(k))), keys))
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def put_export(self, df: pd.DataFrame) -> None:
        self._put(self.export_prefix + "nightly.csv", df.to_csv(index=False).encode())
        self._put(self.export_prefix + "nightly.parquet", _parquet_bytes(df))
