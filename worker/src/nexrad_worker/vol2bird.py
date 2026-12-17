"""Run vol2birdR + MistNet on one scan in its own Rscript process, so a hang can be killed."""
from __future__ import annotations

import os
import subprocess
import tempfile
from importlib.resources import files
from pathlib import Path

import pandas as pd


class Vol2BirdError(RuntimeError):
    pass


class Vol2BirdTimeout(Vol2BirdError):
    pass


def _script() -> str:
    return os.environ.get("V2B_SCRIPT") or str(files("nexrad_worker") / "r" / "run_vol2bird.R")


def _env() -> dict[str, str]:
    # One libtorch thread per scan: workers run in parallel, and extra threads only contend
    # (measured on a full KOKX night: 159 s -> 92 s with 4 workers).
    env = dict(os.environ)
    env.setdefault("OMP_NUM_THREADS", "1")
    env.setdefault("MKL_NUM_THREADS", "1")
    return env


def run_vol2bird(scan_path: Path, timeout_s: int = 180) -> pd.DataFrame:
    rscript = os.environ.get("RSCRIPT", "Rscript")
    with tempfile.TemporaryDirectory(prefix="v2b-") as tmp:
        out = Path(tmp) / "vp.csv"
        try:
            proc = subprocess.run([rscript, _script(), str(scan_path), str(out)],
                                  capture_output=True, text=True, timeout=timeout_s, env=_env())
        except subprocess.TimeoutExpired as e:
            raise Vol2BirdTimeout(f"vol2bird timed out after {timeout_s}s on {scan_path}") from e
        if proc.returncode != 0 or not out.exists():
            raise Vol2BirdError(f"vol2bird failed on {scan_path} (exit {proc.returncode}): {proc.stderr[-2000:]}")
        return pd.read_csv(out)
