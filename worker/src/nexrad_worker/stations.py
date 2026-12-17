"""The CONUS NEXRAD station list shipped with the package."""
from __future__ import annotations

import csv
from importlib.resources import files
from pathlib import Path

from .model import Station


def load_stations(path: Path | None = None) -> list[Station]:
    src = path if path is not None else files("nexrad_worker") / "data" / "stations.csv"
    with src.open() as fh:
        return [Station(r["id"], float(r["lat"]), float(r["lon"]), r["tz"]) for r in csv.DictReader(fh)]
