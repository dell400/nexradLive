#!/bin/sh
# ExecStopPost of nexrad-backfill@<name>. A clean finish removes the job from the S3 queue and emails;
# a job that keeps failing emails once, on its 3rd failure (it keeps retrying every 2 minutes).
set -eu
. "${NEXRAD_ENV_FILE:-/etc/nexrad.env}"
name="$1"
state="${STATE_ROOT:-/var/lib/nexrad}/state"
mkdir -p "$state"
notify() {
  [ -n "${ALERT_TOPIC_ARN:-}" ] || return 0
  aws sns publish --topic-arn "$ALERT_TOPIC_ARN" --subject "$1" --message "$2" >/dev/null || true
}
if [ "${EXIT_CODE:-}" = exited ] && [ "${EXIT_STATUS:-}" = 0 ]; then
  aws s3 rm "s3://$NEXRAD_BUCKET/jobs/backfill/$name"
  rm -f "${JOBS_DIR:-/etc/nexrad/backfill}/$name" "$state/failures-$name"
  notify "NEXRAD job finished: $name" "Job $name finished cleanly and was removed from the queue."
  exit 0
fi
n=$(( $(cat "$state/failures-$name" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$state/failures-$name"
if [ "$n" -eq 3 ]; then
  notify "NEXRAD job failing: $name" "Job $name has exited with an error $n times (last: ${EXIT_CODE:-?} ${EXIT_STATUS:-?}). It keeps retrying every 2 minutes. Logs: CloudWatch /nexrad/worker, stream backfill-$name."
fi
exit 0
