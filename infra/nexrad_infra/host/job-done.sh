#!/bin/sh
# ExecStopPost of nexrad-backfill@<name>: after a clean finish, delete the S3 job so it is not started again.
set -eu
[ "${EXIT_CODE:-}" = exited ] && [ "${EXIT_STATUS:-}" = 0 ] || exit 0
. "${NEXRAD_ENV_FILE:-/etc/nexrad.env}"
aws s3 rm "s3://$NEXRAD_BUCKET/jobs/backfill/$1"
rm -f "${JOBS_DIR:-/etc/nexrad/backfill}/$1"
