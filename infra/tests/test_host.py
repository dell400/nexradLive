import os
import subprocess
import time
from pathlib import Path

HOST = Path(__file__).resolve().parents[1] / "nexrad_infra" / "host"


def run_watchdog(tmp_path: Path, service_uptime_s: int) -> str:
    log = tmp_path / "systemctl.log"
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "systemctl"
    stub.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
           "HEARTBEAT_FILE": str(tmp_path / "heartbeat"), "SERVICE_UPTIME_S": str(service_uptime_s)}
    subprocess.run(["sh", str(HOST / "watchdog.sh")], env=env, check=True)
    out = log.read_text() if log.exists() else ""
    log.unlink(missing_ok=True)
    return out


def test_watchdog_restarts_only_when_stale(tmp_path):
    hb = tmp_path / "heartbeat"
    hb.touch()
    os.utime(hb, (time.time() - 2000,) * 2)
    assert "restart nexrad-live" in run_watchdog(tmp_path, service_uptime_s=4000)
    os.utime(hb, None)
    assert "restart" not in run_watchdog(tmp_path, service_uptime_s=4000)
    os.utime(hb, (time.time() - 2000,) * 2)
    assert "restart" not in run_watchdog(tmp_path, service_uptime_s=100)


def test_watchdog_restarts_when_heartbeat_never_written(tmp_path):
    assert "restart nexrad-live" in run_watchdog(tmp_path, service_uptime_s=4000)


def test_units_parse():
    units = list(HOST.glob("*.service"))
    assert {u.name for u in units} == {"nexrad-live.service", "nexrad-backfill@.service", "nexrad-watchdog.service"}
    for f in units:
        assert "ExecStart=" in f.read_text()
    assert "Restart=always" in (HOST / "nexrad-live.service").read_text()


def test_run_worker_gives_backfill_low_cpu_share():
    text = (HOST / "run-worker.sh").read_text()
    assert "--cpu-shares 256" in text and "awslogs" in text
