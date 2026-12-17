"""Everything a worker process needs, built from environment variables in production."""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import boto3

from .model import Station
from .scans import public_s3
from .stations import load_stations
from .store import Store
from .vol2bird import run_vol2bird


@dataclass
class Context:
    public: object
    store: Store
    stations: list[Station]
    scratch: Path
    cw: object
    heartbeat_path: Path
    runner: Callable = field(default=run_vol2bird)


def make_context(version: str = "v=1") -> Context:
    bucket = os.environ["NEXRAD_BUCKET"]
    ours = boto3.client("s3", region_name="us-east-1")
    scratch = Path(os.environ.get("SCRATCH_DIR", "/scratch"))
    scratch.mkdir(parents=True, exist_ok=True)
    return Context(
        public=public_s3(),
        store=Store(ours, bucket, version=version),
        stations=load_stations(),
        scratch=scratch,
        cw=boto3.client("cloudwatch", region_name="us-east-1"),
        heartbeat_path=Path(os.environ.get("HEARTBEAT_PATH", "/state/heartbeat")),
    )
