#!/bin/bash
set -euo pipefail
test "$(id -u)" -eq 0 || { echo 'Run with sudo bash install-health.sh'; exit 1; }
test -r /etc/cloudstick/cloudstick.conf
test -d /var/cloudstick
for tool in python3 rclone systemctl; do command -v "$tool" >/dev/null; done
SOURCE=$(dirname "$(readlink -f "$0")")
python3 - "$SOURCE" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from health_agent import configuration
configuration()
PY
DEST=/opt/cloudstick-health
BACKUP="/opt/cloudstick-health-backup-$(date -u +%Y%m%dT%H%M%SZ)"
if test -d "$DEST"; then
  cp -a "$DEST" "$BACKUP"
  test ! -f /etc/systemd/system/cloudstick-health.service || cp -a /etc/systemd/system/cloudstick-health.service "$BACKUP/previous.service"
  echo "Previous health sidecar saved at $BACKUP"
fi
# Stop only an existing health sidecar. Never stop backup, remote helper or gadget services.
systemctl stop cloudstick-health.service 2>/dev/null || true
install -d -m 700 "$DEST"
install -m 600 "$SOURCE/health_agent.py" "$SOURCE/health_checks.py" "$DEST/"
install -m 644 "$SOURCE/cloudstick-health.service" /etc/systemd/system/cloudstick-health.service
systemctl daemon-reload
systemctl enable --now cloudstick-health.service
echo 'Health sidecar installed. No backup, USB or remote-control settings were changed.'
echo 'Review: sudo journalctl -u cloudstick-health -n 20 --no-pager'
echo 'Disable: sudo systemctl disable --now cloudstick-health.service'