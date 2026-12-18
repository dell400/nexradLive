"""Autonomous operation: backfill by date list, worker count from the environment, and the validation gate."""
import io
from datetime import UTC, date, datetime

import pandas as pd

from conftest import KOKX, OUR_BUCKET, night_keys, night_mid, put
from nexrad_worker.backfill import backfill_workers, run_backfill
from nexrad_worker.cli import parse_args
from nexrad_worker.validate import VALIDATION_NIGHTS, VALIDATION_STATIONS

DAY = lambda: datetime(2026, 1, 5, 17, tzinfo=UTC)  # noqa: E731


def test_backfill_workers_come_from_the_environment_on_the_backfill_server(monkeypatch):
    monkeypatch.setenv("BACKFILL_WORKERS", "16")
    assert backfill_workers([KOKX], night_mid(KOKX, date(2026, 4, 1))) == 16


def test_cli_backfill_takes_a_date_list():
    a = parse_args(["backfill", "--dates", "2025-09-10,2025-10-05", "--stations", "KOKX"])
    assert a.dates == [date(2025, 9, 10), date(2025, 10, 5)]
    a = parse_args(["backfill", "--from", "2026-08-01", "--to", "2026-08-02"])
    assert a.dates is None and a.start == date(2026, 8, 1)


def test_backfill_processes_only_the_listed_dates(live_env):
    d1, d2 = date(2025, 10, 1), date(2025, 10, 2)
    put(live_env.public, night_keys(KOKX, d1, n=2) + night_keys(KOKX, d2, n=3))
    assert run_backfill(live_env.ctx, None, None, ["KOKX"], clock=DAY, dates=[d2])["processed"] == 3


def _darkeco(rows) -> bytes:
    df = pd.DataFrame(rows)
    df["period"] = "night"
    return df.to_csv(index=False).encode()


def _validation_data(live_env, scale: float):
    """Their rows for every validation station-night; our nightly rows = theirs x scale."""
    theirs, k = [], 0
    for s in VALIDATION_STATIONS:
        for d in VALIDATION_NIGHTS:
            k += 1
            refl = 100.0 + 37.0 * (k % 11) + k
            theirs.append({"station": s, "date": d.isoformat(), "reflectivity_hours": refl, "u": 1.0, "v": 1.0,
                           "speed": 1.4, "direction": 45.0})
            live_env.store.put_nightly({"station": s, "date": d, "reflectivity_hours": refl * scale,
                                        "direction": 47.0, "season": "fall"})
    live_env.s3.put_object(Bucket=OUR_BUCKET, Key="reference/darkeco/2025-daily.csv", Body=_darkeco(theirs))


def _run_gate(live_env, sent):
    from nexrad_worker.gate import run_gate
    return run_gate(live_env.store, "reference/darkeco/2025-daily.csv",
                    {"1-fall2026": "backfill --from 2026-08-01 --to 2026-11-15"},
                    notify=lambda subject, body: sent.append((subject, body)), now=DAY())


def _jobs(live_env):
    out = live_env.s3.list_objects_v2(Bucket=OUR_BUCKET, Prefix="jobs/backfill/").get("Contents", [])
    return {o["Key"].rsplit("/", 1)[1]: live_env.s3.get_object(Bucket=OUR_BUCKET, Key=o["Key"])["Body"].read().decode()
            for o in out}


def test_gate_pass_queues_the_next_jobs_and_publishes_the_report(live_env):
    _validation_data(live_env, scale=1.05)
    sent = []
    assert _run_gate(live_env, sent) is True
    assert _jobs(live_env) == {"1-fall2026": "backfill --from 2026-08-01 --to 2026-11-15"}
    report = live_env.s3.get_object(Bucket=OUR_BUCKET, Key="v=1/validation/latest/report.md")["Body"].read().decode()
    assert "PASS" in report
    assert sent and "PASS" in sent[0][0] and "queued" in sent[0][1]


def test_gate_fail_queues_nothing_and_says_why(live_env):
    _validation_data(live_env, scale=1.5)
    sent = []
    assert _run_gate(live_env, sent) is False
    assert _jobs(live_env) == {}
    assert "FAIL" in sent[0][0] and "1.5" in sent[0][1]


def test_cli_parses_gate_without_spaces_in_any_argument():
    # The server runs a job as `run-worker.sh ... $(cat jobfile)`: plain word splitting, no quotes,
    # so every argument of a queued command must be free of spaces.
    job = ("gate --darkeco-key reference/darkeco/2025-daily.csv "
           "--on-pass-backfill 1-fall2026:2026-08-01:2026-11-15 --on-pass-backfill 2-spring2026:2026-03-01:2026-06-15")
    a = parse_args(job.split())
    assert a.on_pass == {"1-fall2026": "backfill --from 2026-08-01 --to 2026-11-15",
                         "2-spring2026": "backfill --from 2026-03-01 --to 2026-06-15"}
