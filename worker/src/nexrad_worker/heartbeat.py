"""Heartbeat file (for the host watchdog) and CloudWatch metrics (for the alarms)."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
NAMESPACE = "Nexrad"


def beat(ctx, metrics: dict[str, float]) -> None:
    ctx.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    ctx.heartbeat_path.touch()
    data = [{"MetricName": "Heartbeat", "Value": 1.0, "Unit": "Count"}]
    data += [{"MetricName": k, "Value": float(v), "Unit": "Count"} for k, v in metrics.items()]
    try:
        ctx.cw.put_metric_data(Namespace=NAMESPACE, MetricData=data)
    except Exception:  # metrics must never stop processing
        log.exception("could not publish CloudWatch metrics")
