"""Heartbeat file (for the host watchdog) and CloudWatch metrics (for the alarms)."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
NAMESPACE = "Nexrad"


def touch(ctx) -> None:
    ctx.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    ctx.heartbeat_path.touch()


def beat(ctx, metrics: dict[str, float], service: str = "live") -> None:
    """Touch this container's heartbeat file and publish metrics with a Service dimension,
    so the live loop's health is never masked by a running backfill."""
    touch(ctx)
    dims = [{"Name": "Service", "Value": service}]
    data = [{"MetricName": "Heartbeat", "Value": 1.0, "Unit": "Count", "Dimensions": dims}]
    data += [{"MetricName": k, "Value": float(v), "Unit": "Count", "Dimensions": dims} for k, v in metrics.items()]
    try:
        ctx.cw.put_metric_data(Namespace=NAMESPACE, MetricData=data)
    except Exception:  # metrics must never stop processing
        log.exception("could not publish CloudWatch metrics")
