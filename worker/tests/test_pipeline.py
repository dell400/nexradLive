from datetime import date

from conftest import KOKX, fixture_runner, put, raising_runner
from nexrad_worker.pipeline import load_night, process_scan, write_night
from nexrad_worker.scans import parse_key

REF = parse_key("2025/10/02/KOKX/KOKX20251002_030416_V06")
ND = date(2025, 10, 1)


def _put_scan(env):
    put(env.public, [REF.key], body=b"fake radar bytes")


def test_process_scan_writes_profile_and_is_done(env):
    _put_scan(env)
    s = process_scan(REF, ND, env.public, env.store, env.tmp, runner=fixture_runner)
    assert s.reflectivity > 0
    assert REF.name in env.store.done_names("KOKX", ND)
    assert list(env.tmp.iterdir()) == []                       # scratch cleaned


def test_runner_error_records_failure(env):
    _put_scan(env)
    for _ in range(3):
        assert process_scan(REF, ND, env.public, env.store, env.tmp, runner=raising_runner) is None
    assert env.store.failure_attempts(REF, ND) == 3
    assert REF.name in env.store.done_names("KOKX", ND)        # 3 strikes -> skipped from now on
    assert list(env.tmp.iterdir()) == []


def test_two_failures_are_not_done_yet(env):
    _put_scan(env)
    for _ in range(2):
        process_scan(REF, ND, env.public, env.store, env.tmp, runner=raising_runner)
    assert REF.name not in env.store.done_names("KOKX", ND)


def test_write_night_round_trip(env):
    _put_scan(env)
    process_scan(REF, ND, env.public, env.store, env.tmp, runner=fixture_runner)
    summaries = load_night(env.store, KOKX, ND)
    assert len(summaries) == 1 and summaries[0].time == REF.time
    row = write_night(env.store, KOKX, ND, summaries)
    assert row["station"] == "KOKX"
    back = env.store.read_nightly([env.store.nightly_key("KOKX", ND)])
    assert back.iloc[0]["date"] == ND and back.iloc[0]["fraction_missing"] < 1.0
