#!/bin/sh
# Backfill server only, every 5 minutes: keep one job running from the queue in s3://$NEXRAD_BUCKET/jobs/backfill/<name>.
# Jobs run one at a time in name order (e.g. 0-val-fall, then 0-validate-gate, then 1-fall2026), so two
# jobs never compete for CPU and memory. Jobs live in S3, not on this host, so they survive
# spot interruptions and instance replacement; job-done.sh deletes a job once it finishes cleanly, and
# the S3 ledger makes every restart resume where it left off.
set -eu
. "${NEXRAD_ENV_FILE:-/etc/nexrad.env}"
[ "${NEXRAD_ROLE:-}" = backfill ] || exit 0   # only the dedicated backfill server runs jobs
jobs_dir="${JOBS_DIR:-/etc/nexrad/backfill}"
mkdir -p "$jobs_dir"
# list-objects-v2 exits 0 with "None" for an empty queue and non-zero on an error, so a transient S3
# failure stops this run (set -e) instead of looking like an empty queue and shutting the server down.
keys=$(aws s3api list-objects-v2 --bucket "$NEXRAD_BUCKET" --prefix jobs/backfill/ \
  --query 'Contents[].Key' --output text)
names=""
for name in $(printf '%s\n' $keys | grep '^jobs/backfill/.' | sed 's#^jobs/backfill/##' | sort); do
  case "$name" in *[!a-z0-9-]*) echo "nexrad jobs: skipping job with a bad name: $name"; continue ;; esac
  systemctl is-active --quiet "nexrad-backfill@$name" && exit 0   # one is already running
  names="$names $name"
done
if [ -z "$names" ]; then
  # Nothing queued and nothing running: the backfill server turns itself off (queue a job and set the
  # group's desired capacity to 1 to bring it back; the GitHub "ops" workflow does both).
  if [ -n "${ALERT_TOPIC_ARN:-}" ]; then
    aws sns publish --topic-arn "$ALERT_TOPIC_ARN" --subject "NEXRAD backfill server stopping" \
      --message "The backfill queue is empty, so the backfill server is shutting itself down." >/dev/null || true
  fi
  aws autoscaling set-desired-capacity --auto-scaling-group-name "$BACKFILL_ASG" --desired-capacity 0
  exit 0
fi
for name in $names; do
  aws s3 cp --quiet "s3://$NEXRAD_BUCKET/jobs/backfill/$name" "$jobs_dir/$name"
  echo "nexrad jobs: starting backfill $name: $(cat "$jobs_dir/$name")"
  systemctl start "nexrad-backfill@$name"
  exit 0
done
