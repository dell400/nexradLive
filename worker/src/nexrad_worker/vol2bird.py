"""Run vol2birdR + MistNet on one scan in its own Rscript process, so a hang can be killed."""
from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import tempfile
import time
from importlib.resources import files
from pathlib import Path

import pandas as pd


class Vol2BirdError(RuntimeError):
    """vol2bird could not produce a profile for this scan (counts as a failure strike)."""


class Vol2BirdTimeout(Vol2BirdError):
    pass


class Vol2BirdKilled(RuntimeError):
    """The R process was killed by a signal (e.g. the kernel OOM killer): retry later, no strike."""


def _script() -> str:
    return os.environ.get("V2B_SCRIPT") or str(files("nexrad_worker") / "r" / "run_vol2bird.R")


def _env() -> dict[str, str]:
    # One libtorch thread per scan: workers run in parallel, and extra threads only contend
    # (measured on a full KOKX night: 159 s -> 92 s with 4 workers).
    env = dict(os.environ)
    env.setdefault("OMP_NUM_THREADS", "1")
    env.setdefault("MKL_NUM_THREADS", "1")
    return env


@contextlib.contextmanager
def _slot():
    """Host-wide cap on concurrent R processes (each peaks ~2.5 GB), shared by the live and backfill
    containers through lock files in VOL2BIRD_SLOT_DIR. No cap when the variable is unset."""
    slot_dir = os.environ.get("VOL2BIRD_SLOT_DIR")
    if not slot_dir:
        yield
        return
    n = int(os.environ.get("VOL2BIRD_SLOTS", "5"))
    Path(slot_dir).mkdir(parents=True, exist_ok=True)
    while True:
        for i in range(n):
            fh = open(Path(slot_dir) / f"slot-{i}", "w")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                continue
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
                fh.close()
            return
        time.sleep(0.2)


def run_vol2bird(scan_path: Path, timeout_s: int = 180) -> pd.DataFrame:
    rscript = os.environ.get("RSCRIPT", "Rscript")
    with tempfile.TemporaryDirectory(prefix="v2b-") as tmp, _slot():
        out = Path(tmp) / "vp.csv"
        try:
            proc = subprocess.run([rscript, _script(), str(scan_path), str(out)],
                                  capture_output=True, text=True, timeout=timeout_s, env=_env())
        except subprocess.TimeoutExpired as e:
            raise Vol2BirdTimeout(f"vol2bird timed out after {timeout_s}s on {scan_path}") from e
        if proc.returncode < 0:
            raise Vol2BirdKilled(f"vol2bird killed by signal {-proc.returncode} on {scan_path}")
        if proc.returncode != 0 or not out.exists():
            raise Vol2BirdError(f"vol2bird failed on {scan_path} (exit {proc.returncode}): {proc.stderr[-2000:]}")
        try:
            return pd.read_csv(out)
        except (pd.errors.EmptyDataError, pd.errors.ParserError) as e:
            raise Vol2BirdError(f"vol2bird output unreadable for {scan_path}: {e}") from e
