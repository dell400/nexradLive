from datetime import UTC

import pytest

from nexrad_worker.model import Station

KOKX = Station("KOKX", 40.86555, -72.86389, "America/New_York")
KBOX = Station("KBOX", 41.95578, -71.13686, "America/New_York")
KMUX = Station("KMUX", 37.155, -121.898, "America/Los_Angeles")


@pytest.fixture
def aws_env(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def public_bucket(aws_env):
    import boto3
    from moto import mock_aws

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="unidata-nexrad-level2")
        yield s3


def put(s3, keys, bucket="unidata-nexrad-level2", body=b""):
    for k in keys:
        s3.put_object(Bucket=bucket, Key=k, Body=body)


REPO = __import__("pathlib").Path(__file__).resolve().parents[2]
SPIKE = REPO / "spike"
FIXTURES = __import__("pathlib").Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def spike_r_env(monkeypatch):
    if not (SPIKE / "rlib").exists():
        pytest.skip("spike R library not present")
    monkeypatch.setenv("R_LIBS", str(SPIKE / "rlib"))
    monkeypatch.setenv("MISTNET_HOME", str(SPIKE / "mistnet"))


def write_exe(tmp_path, body: str):
    p = tmp_path / "fake_rscript"
    p.write_text(f"#!/bin/sh\n{body}\n")
    p.chmod(0o755)
    return p


OUR_BUCKET = "nexrad-test-bucket"


@pytest.fixture
def env(aws_env, tmp_path):
    """moto S3 with the public bucket and our bucket, plus a Store and a scratch dir."""
    import types

    import boto3
    from moto import mock_aws

    from nexrad_worker.store import Store

    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="unidata-nexrad-level2")
        s3.create_bucket(Bucket=OUR_BUCKET)
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        yield types.SimpleNamespace(s3=s3, public=s3, store=Store(s3, OUR_BUCKET), tmp=scratch, root=tmp_path)


def fixture_runner(scan_path, timeout_s=180):
    import pandas as pd
    return pd.read_csv(FIXTURES / "kokx_profile.csv")


def raising_runner(scan_path, timeout_s=180):
    from nexrad_worker.vol2bird import Vol2BirdError
    raise Vol2BirdError("bad scan")


def night_keys(st, night_date, n, step_min=10):
    """n public-bucket keys for scans inside the station's night, starting 5 min after sunset."""
    from datetime import timedelta

    from nexrad_worker.timeutil import night_window
    start, _ = night_window(st, night_date)
    out = []
    for i in range(n):
        t = start + timedelta(minutes=5 + step_min * i)
        out.append(f"{t:%Y/%m/%d}/{st.id}/{st.id}{t:%Y%m%d_%H%M%S}_V06")
    return out


def night_mid(st, night_date):
    from nexrad_worker.timeutil import night_window
    s, e = night_window(st, night_date)
    return s + (e - s) / 2


@pytest.fixture
def live_env(env):
    import boto3

    from nexrad_worker.context import Context
    env.ctx = Context(public=env.public, store=env.store, stations=[KOKX], scratch=env.tmp,
                      cw=boto3.client("cloudwatch", region_name="us-east-1"),
                      heartbeat_path=env.root / "state" / "heartbeat", runner=fixture_runner)
    return env
