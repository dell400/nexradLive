"""The Peregrine nightly table: exact columns, full replace, row cap."""
from __future__ import annotations

import logging

import pandas as pd

from .store import Store

log = logging.getLogger(__name__)

PEREGRINE_COLUMNS = ["station", "date", "season", "bird_density", "reflectivity", "u", "v",
                     "direction", "speed", "mean_height", "rain_fraction", "lat", "lon"]
ROW_LIMIT = 100_000
ROW_ALARM = 95_000


class ExportTooLarge(RuntimeError):
    pass


def to_peregrine(nightly_df: pd.DataFrame) -> pd.DataFrame:
    if len(nightly_df) > ROW_ALARM:
        raise ExportTooLarge(f"{len(nightly_df)} rows > {ROW_ALARM}; switch the export to a rolling window")
    df = nightly_df.loc[nightly_df["season"].notna(), PEREGRINE_COLUMNS].copy()  # --ignore-season test nights
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    num = [c for c in PEREGRINE_COLUMNS if c not in ("station", "date", "season")]
    df[num] = df[num].astype(float).round(4)
    return df.sort_values(["date", "station"], kind="stable").reset_index(drop=True)


class Exporter:
    """Keeps the whole nightly table in memory and rewrites the export only when a nightly file changed."""

    def __init__(self, store: Store):
        self.store = store
        self._etags: dict[str, str] = {}
        self._rows: dict[str, dict] = {}

    @property
    def row_count(self) -> int:
        return len(self._rows)

    def refresh(self) -> int:
        current = self.store.nightly_etags()
        changed = [k for k, tag in current.items() if self._etags.get(k) != tag]
        if changed:
            for rec in self.store.read_nightly(changed).to_dict("records"):
                self._rows[self.store.nightly_key(rec["station"], pd.Timestamp(rec["date"]).date())] = rec
            self._etags.update({k: current[k] for k in changed})
            self.store.put_export(to_peregrine(pd.DataFrame(list(self._rows.values()))))
            log.info("export rewritten: %d rows (%d changed)", len(self._rows), len(changed))
        return len(self._rows)
