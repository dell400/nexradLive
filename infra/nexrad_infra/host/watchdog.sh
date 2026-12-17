#!/bin/sh
# Restart the live worker if its heartbeat is older than 30 minutes (and it has been up that long).
HEARTBEAT_FILE="${HEARTBEAT_FILE:-${STATE_ROOT:-/var/lib/nexrad}/state/heartbeat-live}"
MAX_AGE_S=1800

if [ -z "$SERVICE_UPTIME_S" ]; then
  active_us=$(systemctl show nexrad-live -p ActiveEnterTimestampMonotonic --value)
  now_s=$(cut -d. -f1 /proc/uptime)
  SERVICE_UPTIME_S=$(( now_s - ${active_us:-0} / 1000000 ))
fi
[ "$SERVICE_UPTIME_S" -lt "$MAX_AGE_S" ] && exit 0

if [ -f "$HEARTBEAT_FILE" ]; then
  mtime=$(stat -c %Y "$HEARTBEAT_FILE" 2>/dev/null || stat -f %m "$HEARTBEAT_FILE")
  age=$(( $(date +%s) - mtime ))
else
  age=$(( MAX_AGE_S + 1 ))
fi

if [ "$age" -gt "$MAX_AGE_S" ]; then
  echo "nexrad watchdog: heartbeat ${age}s old, restarting nexrad-live"
  systemctl restart nexrad-live
fi
