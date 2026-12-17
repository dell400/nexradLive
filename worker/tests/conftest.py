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
