"""The validation gate, run as a queued job on the backfill server.

Compares our nightly output for the validation set with Dark Ecology, saves the report to
s3://<bucket>/<version>/validation/{<timestamp>,latest}/, emails the result, and queues the next
jobs only on PASS. A FAIL is a decision, not an error: it exits 0 so the job is not retried.
"""
from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from .store import Store
from .validate import VALIDATION_NIGHTS, VALIDATION_STATIONS, load_darkeco_daily, run

log = logging.getLogger(__name__)
JOBS_PREFIX = "jobs/backfill/"


def run_gate(store: Store, darkeco_key: str, on_pass: dict[str, str],
             notify: Callable[[str, str], None], now: datetime) -> bool:
    wanted = {store.nightly_key(s, d) for s in VALIDATION_STATIONS for d in VALIDATION_NIGHTS}
    keys = sorted(set(store.nightly_etags()) & wanted)
    ours = store.read_nightly(keys)
    ours["date"] = pd.to_datetime(ours["date"]).dt.date
    with tempfile.TemporaryDirectory() as tmp:
        ref = Path(tmp) / "darkeco"
        ref.mkdir()
        (ref / Path(darkeco_key).name).write_bytes(store._get(darkeco_key))
        theirs = load_darkeco_daily(ref, VALIDATION_STATIONS, VALIDATION_NIGHTS)
        out = Path(tmp) / "report"
        res = run(ours, theirs, out)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        for f in sorted(out.iterdir()):
            for folder in (stamp, "latest"):
                store._put(f"{store.version}/validation/{folder}/{f.name}", f.read_bytes())
        report = (out / "report.md").read_text()

    ov = res["overall"]
    passed = bool(ov["passes"])
    if passed:
        for name, command in on_pass.items():
            store._put(JOBS_PREFIX + name, command.encode())
        tail = "The 2026 backfill is queued: " + ", ".join(on_pass) if on_pass else "Nothing was set to queue."
    else:
        tail = "Nothing was queued. The 2026 backfill waits for a fix and a new validation run."
    subject = (f"NEXRAD validation {'PASS' if passed else 'FAIL'}: ratio {ov['median_ratio']:.2f}, "
               f"r {ov['r_log']:.3f}, direction {ov['dir_mae_deg']:.1f} deg")
    body = (f"Validation of {ov['n']} station-nights against Dark Ecology.\n\n{report}\n\n{tail}\n\n"
            f"Report: s3://{store.bucket}/{store.version}/validation/{stamp}/report.md (and .../latest/)")
    notify(subject, body)
    log.info("%s — %s", subject, tail)
    return passed


def sns_notify(subject: str, body: str) -> None:
    topic = os.environ.get("ALERT_TOPIC_ARN")
    if not topic:
        log.warning("ALERT_TOPIC_ARN not set; not emailing: %s", subject)
        return
    import boto3
    boto3.client("sns", region_name="us-east-1").publish(TopicArn=topic, Subject=subject[:100], Message=body)


def main(args) -> int:
    from .context import make_context

    ctx = make_context(create_scratch=False)
    run_gate(ctx.store, args.darkeco_key, args.on_pass, notify=sns_notify, now=datetime.now(UTC))
    return 0
