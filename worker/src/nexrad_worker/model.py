"""Shared data types and constants."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

PUBLIC_BUCKET = "unidata-nexrad-level2"
VERSION = "v=1"
LAYER_KM = 0.2          # vol2bird default layer thickness, 200 m
BIRD_RCS_CM2 = 11.0     # vol2bird default bird radar cross-section
# vol2bird's vertically integrated reflectivity runs ~1.35x Dark Ecology's for the same scans
# (a stable difference between the two profile algorithms; see docs/calibration.md). Scaling by
# this puts our reflectivity on Dark Ecology's 1995-2025 scale. Raw profiles stay unscaled.
DARKECO_SCALE = 0.74


@dataclass(frozen=True)
class Station:
    id: str
    lat: float
    lon: float
    tz: str  # IANA timezone name


@dataclass(frozen=True)
class ScanRef:
    station: str
    time: datetime  # UTC-aware scan start time
    key: str        # key in the public bucket

    @property
    def name(self) -> str:
        return self.key.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class ScanSummary:
    time: datetime
    reflectivity: float   # cm^2/km^2, vertically integrated eta
    bird_density: float   # birds/km^2 = reflectivity / BIRD_RCS_CM2
    u: float
    v: float
    speed: float
    mean_height: float    # m above sea level
    rain_fraction: float  # 0-1
