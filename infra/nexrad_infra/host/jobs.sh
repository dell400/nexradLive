#!/bin/sh
# Every 5 minutes: keep one backfill running from the queue in s3://$NEXRAD_BUCKET/jobs/backfill/<name>.
# Jobs run one at a time in name order (e.g. 1-fall2026 before 2-spring2026), so two backfills never
# compete for the CPU and memory the live loop needs. Jobs live in S3, not on this host, so they survive
# spot interruptions and instance replacement; job-done.sh deletes a job once it finishes cleanly, and
# the S3 ledger makes every restart resume where it left off.
set -eu
. "${NEXRAD_ENV_FILE:-/etc/nexrad.env}"
jobs_dir="${JOBS_DIR:-/etc/nexrad/backfill}"
mkdir -p "$jobs_dir"
names=""
for name in $(aws s3 ls "s3://$NEXRAD_BUCKET/jobs/backfill/" | awk '{print $4}' | sort); do
  case "$name" in *[!a-z0-9-]*) echo "nexrad jobs: skipping job with a bad name: $name"; continue ;; esac
  systemctl is-active --quiet "nexrad-backfill@$name" && exit 0   # one is already running
  names="$names $name"
done
for name in $names; do
  aws s3 cp --quiet "s3://$NEXRAD_BUCKET/jobs/backfill/$name" "$jobs_dir/$name"
  echo "nexrad jobs: starting backfill $name: $(cat "$jobs_dir/$name")"
  systemctl start "nexrad-backfill@$name"
  exit 0
done
