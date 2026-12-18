#!/bin/sh
# Runs once from EC2 user data, after the host files are in /opt/nexrad and /etc/nexrad.env exists.
set -eux
dnf install -y docker
systemctl enable --now docker
mkdir -p /var/lib/nexrad/state/slots /etc/nexrad/backfill
chmod +x /opt/nexrad/*.sh
cp /opt/nexrad/*.service /opt/nexrad/*.timer /etc/systemd/system/
systemctl daemon-reload
. /etc/nexrad.env
case "${NEXRAD_ROLE:-live}" in
  backfill) systemctl enable --now nexrad-jobs.timer ;;                       # runs the S3 job queue only
  *)        systemctl enable --now nexrad-live.service nexrad-watchdog.timer ;;
esac
