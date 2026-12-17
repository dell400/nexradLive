#!/bin/sh
# Usage: run-worker.sh <name> <worker args...>   (name: live | backfill-<instance>)
set -eu
. /etc/nexrad.env
name="$1"; shift
registry="${ECR_URI%%/*}"
aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$registry" >/dev/null
docker pull -q "$ECR_URI:latest"
mkdir -p /var/lib/nexrad/state "/var/lib/nexrad/scratch-$name"
docker rm -f "$name" >/dev/null 2>&1 || true

extra=""
case "$name" in backfill*) extra="--cpu-shares 256" ;; esac

# shellcheck disable=SC2086
exec docker run --rm --name "$name" --env-file /etc/nexrad.env $extra \
  -v /var/lib/nexrad/state:/state -v "/var/lib/nexrad/scratch-$name:/scratch" \
  --log-driver awslogs --log-opt awslogs-region="$AWS_REGION" \
  --log-opt awslogs-group=/nexrad/worker --log-opt awslogs-stream="$name" \
  "$ECR_URI:latest" "$@"
