#!/bin/sh
# Usage: run-worker.sh <name> <worker args...>   (name: live | backfill-<job>)
set -eu
. "${NEXRAD_ENV_FILE:-/etc/nexrad.env}"
root="${STATE_ROOT:-/var/lib/nexrad}"
name="$1"; shift
registry="${ECR_URI%%/*}"
aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$registry" >/dev/null
docker pull -q "$ECR_URI:latest"
mkdir -p "$root/state/slots" "$root/scratch-$name"
docker rm -f "$name" >/dev/null 2>&1 || true

extra=""
case "$name" in backfill*) extra="--cpu-shares 256" ;; esac
# A systemd drop-in can set NEXRAD_VERSION=v=test so a test run never writes the real v=1 outputs.
[ -n "${NEXRAD_VERSION:-}" ] && extra="$extra -e NEXRAD_VERSION=$NEXRAD_VERSION"

# Each container beats its own file (the watchdog watches heartbeat-live only); all share the
# host-wide vol2bird slot directory so live + backfill together never exceed the R process cap.
# shellcheck disable=SC2086
exec docker run --rm --name "$name" --env-file "${NEXRAD_ENV_FILE:-/etc/nexrad.env}" $extra \
  -e "HEARTBEAT_PATH=/state/heartbeat-$name" -e VOL2BIRD_SLOT_DIR=/state/slots \
  -v "$root/state:/state" -v "$root/scratch-$name:/scratch" \
  --log-driver awslogs --log-opt awslogs-region="$AWS_REGION" \
  --log-opt awslogs-group=/nexrad/worker --log-opt awslogs-stream="$name" \
  "$ECR_URI:latest" "$@"
