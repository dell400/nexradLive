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
    assert {u.name for u in units} == {"nexrad-live.service", "nexrad-backfill@.service", "nexrad-watchdog.service",
                                    "nexrad-jobs.service"}
    assert (HOST / "nexrad-jobs.timer").exists()
    for f in units:
        assert "ExecStart=" in f.read_text()
    assert "Restart=always" in (HOST / "nexrad-live.service").read_text()


def test_run_worker_gives_backfill_low_cpu_share():
    text = (HOST / "run-worker.sh").read_text()
    assert "--cpu-shares 256" in text and "awslogs" in text


def _stubs(tmp_path: Path, **scripts: str) -> dict:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (bindir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bindir / name).chmod(0o755)
    envf = tmp_path / "nexrad.env"
    envf.write_text("NEXRAD_BUCKET=bkt\nECR_URI=1.dkr.ecr.us-east-1.amazonaws.com/nexrad-worker\nAWS_REGION=us-east-1\n")
    return {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "NEXRAD_ENV_FILE": str(envf),
            "STATE_ROOT": str(tmp_path / "root"), "JOBS_DIR": str(tmp_path / "jobs")}


def _docker_run_args(tmp_path: Path, name: str, extra_env: dict | None = None) -> str:
    log = tmp_path / "docker.log"
    env = _stubs(tmp_path, aws="true", docker=f'echo "$@" >> {log}')
    env.pop("NEXRAD_VERSION", None)
    subprocess.run(["sh", str(HOST / "run-worker.sh"), name, "live"], env={**env, **(extra_env or {})}, check=True)
    return [line for line in log.read_text().splitlines() if line.startswith("run ")][-1]


def test_run_worker_gives_each_container_its_own_heartbeat_and_shared_slots(tmp_path):
    live = _docker_run_args(tmp_path, "live")
    assert "-e HEARTBEAT_PATH=/state/heartbeat-live" in live
    assert "-e VOL2BIRD_SLOT_DIR=/state/slots" in live
    assert "NEXRAD_VERSION" not in live
    assert "-e HEARTBEAT_PATH=/state/heartbeat-backfill-fall" in _docker_run_args(tmp_path, "backfill-fall")


def test_run_worker_passes_test_version_through(tmp_path):
    assert "-e NEXRAD_VERSION=v=test" in _docker_run_args(tmp_path, "live", {"NEXRAD_VERSION": "v=test"})


def test_watchdog_reads_the_live_heartbeat_by_default(tmp_path):
    env = _stubs(tmp_path, systemctl=f'echo "$@" >> {tmp_path}/sc.log')
    env.pop("HEARTBEAT_FILE", None)
    (tmp_path / "root" / "state").mkdir(parents=True)
    (tmp_path / "root" / "state" / "heartbeat-live").touch()        # fresh live beat; no generic file
    subprocess.run(["sh", str(HOST / "watchdog.sh")], env={**env, "SERVICE_UPTIME_S": "4000"}, check=True)
    assert not (tmp_path / "sc.log").exists()


def _run_jobs(tmp_path: Path, running: str) -> str:
    sc = tmp_path / "sc.log"
    sc.unlink(missing_ok=True)
    env = _stubs(
        tmp_path,
        aws='case "$2" in ls) printf "2026-12-17 10:00:00 30 1-fall2026\\n2026-12-17 10:00:00 30 2-spring2026\\n'
            '2026-12-17 10:00:00 30 Bad_Name\\n";; cp) for a; do last=$a; done; '
            'echo "--from 2026-08-01 --to 2026-11-15" > "$last";; esac',
        systemctl=f'echo "$@" >> {sc}; [ "$1" = is-active ] && [ "$3" = "nexrad-backfill@{running}" ] && exit 0; '
                  '[ "$1" = is-active ] && exit 3; exit 0')
    subprocess.run(["sh", str(HOST / "jobs.sh")], env=env, check=True)
    return sc.read_text()


def _started(calls: str) -> list[str]:
    return [line.split()[1] for line in calls.splitlines() if line.startswith("start ")]


def test_jobs_runs_one_backfill_at_a_time_in_name_order(tmp_path):
    assert _started(_run_jobs(tmp_path, running="none")) == ["nexrad-backfill@1-fall2026"]
    assert (tmp_path / "jobs" / "1-fall2026").read_text().startswith("--from 2026-08-01")
    assert _started(_run_jobs(tmp_path, running="2-spring2026")) == []      # something already running


def test_job_done_deletes_the_job_only_after_a_clean_exit(tmp_path):
    log = tmp_path / "aws.log"
    env = _stubs(tmp_path, aws=f'echo "$@" >> {log}')
    subprocess.run(["sh", str(HOST / "job-done.sh"), "fall"], env={**env, "EXIT_CODE": "exited", "EXIT_STATUS": "137"},
                   check=True)
    assert not log.exists()
    subprocess.run(["sh", str(HOST / "job-done.sh"), "fall"], env={**env, "EXIT_CODE": "exited", "EXIT_STATUS": "0"},
                   check=True)
    assert "s3 rm s3://bkt/jobs/backfill/fall" in log.read_text()
    assert "job-done.sh %i" in (HOST / "nexrad-backfill@.service").read_text()
