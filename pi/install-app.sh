#!/bin/bash
# One command for a fresh Desktop Pi, a resumable setup, or a software-only update.
set -euo pipefail
test "$(id -u)" -eq 0 || { echo 'Run with sudo'; exit 1; }
SOURCE=$(dirname "$(readlink -f "$0")")
python3 - "$SOURCE" <<'PY'
import sys,os
sys.path.insert(0, sys.argv[1])
from release import validate_directory
validate_directory(sys.argv[1])
from setup_wizard import valid_url
if os.environ.get("CLOUDSTICK_REPORT_URL") and not valid_url(os.environ["CLOUDSTICK_REPORT_URL"]):
    raise ValueError("Invalid reporting origin; nothing installed")
PY
if [ "${1:-}" = --remote ]; then
  exec python3 "$SOURCE/setup_app.py" --remote-installer "$SOURCE"
fi
if [ "${1:-}" != --apply ] && [ "${1:-}" != --apply-remote ] && [ "${1:-}" != --console ]; then
  exec python3 "$SOURCE/setup_app.py" --installer "$SOURCE"
fi
# Check again immediately before any package, image, boot or service changes.
SRC="$SOURCE" INSTALLER_MODE="${1:-}" python3 - <<'PY_CHECK'
import os,sys
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import installation_check
result=installation_check(graphical=os.environ.get("INSTALLER_MODE") != "--console", remote=os.environ.get("INSTALLER_MODE") == "--apply-remote")
if not result['ready']:
    raise SystemExit('Setup stopped before changes: ' + ' '.join(result['blockers']))
PY_CHECK
mapfile -t MISSING < <(SRC="$SOURCE" INSTALLER_MODE="${1:-}" python3 - <<'PY_PACKAGES'
import os,sys
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import installation_check
print('\n'.join(installation_check(graphical=os.environ.get('INSTALLER_MODE') != '--console', remote=os.environ.get('INSTALLER_MODE') == '--apply-remote')['missingPackages']))
PY_PACKAGES
)
if [ "${#MISSING[@]}" -gt 0 ] && [ -n "${MISSING[0]}" ]; then
  apt-get update -qq
  apt-get install -y -qq "${MISSING[@]}"
fi
MODE=$(SRC="$SOURCE" python3 - <<'PY'
import os,sys
from pathlib import Path
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import installation_mode
print(installation_mode(Path('/')))
PY
)
if [ "$MODE" = update ]; then
  echo 'Updating software only. USB, settings, saved versions and cloud logins are preserved.'
  exec bash "$SOURCE/install-bundle.sh"
fi
DESK_USER=${SUDO_USER:-$(getent passwd 1000 | cut -d: -f1)}
test -n "$DESK_USER" && test "$DESK_USER" != root || { echo 'A Desktop user is required. Run from your Pi desktop Terminal with sudo.'; exit 1; }
HOME_DIR=$(getent passwd "$DESK_USER" | cut -d: -f6)
test -d "$HOME_DIR" || { echo 'Raspberry Pi OS with Desktop and a desktop account is required.'; exit 1; }
# Defaults are changed only on new/resumed setup, never by an existing-device update.
python3 "$SOURCE/setup_desktop.py" --configure-user "$DESK_USER"
if [ "$MODE" = fresh ]; then
  grep -q 'Raspberry Pi Zero 2' /proc/device-tree/model 2>/dev/null || { echo 'Fresh setup supports Raspberry Pi Zero 2 W.'; exit 1; }
  SRC="$SOURCE" python3 - <<'PY'
import os,sys
from pathlib import Path
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import provision_desktop
provision_desktop(Path('/'))
PY
fi
if [ "$MODE" = resume ]; then
  SRC="$SOURCE" python3 - <<'PY'
import os,sys
from pathlib import Path
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import resume_provision
resume_provision(Path('/'))
PY
fi
install -d -m 700 /var/cloudstick/versions
install -d -m 755 /mnt/cloudstick_ro
# Only the manifest-validated release is copied; no keys or arbitrary source-directory files.
SRC="$SOURCE" python3 - <<'PY'
import os,sys
from pathlib import Path
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import deploy_setup
deploy_setup(Path(os.environ['SRC']))
PY
cat > /etc/systemd/system/cloudstick-setup.service <<UNIT
[Unit]
Description=CloudStick Setup (local only)
After=network-online.target
ConditionPathExists=/etc/cloudstick/setup-state.json
[Service]
User=root
WorkingDirectory=/opt/cloudstick-setup
ExecStart=/usr/bin/python3 /opt/cloudstick-setup/setup_app.py
Restart=on-failure
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=CLOUDSTICK_SETUP_USER=$DESK_USER
Environment=CLOUDSTICK_REPORT_URL=${CLOUDSTICK_REPORT_URL:-}
[Install]
WantedBy=multi-user.target
UNIT
ENTRY="[Desktop Entry]
Type=Application
Name=CloudStick Setup
Exec=/usr/bin/python3 /opt/cloudstick-setup/setup_desktop.py --port 8765
Icon=drive-removable-media"
if [ "${1:-}" != --apply-remote ]; then
  for dir in "$HOME_DIR/Desktop" "$HOME_DIR/.config/autostart"; do
    install -d -o "$DESK_USER" "$dir"; printf '%s\n' "$ENTRY" > "$dir/cloudstick-setup.desktop"
    chown "$DESK_USER" "$dir/cloudstick-setup.desktop"; chmod 755 "$dir/cloudstick-setup.desktop"
  done
fi
systemctl daemon-reload
systemctl enable cloudstick-gadget.service >/dev/null
systemctl enable cloudstick-setup.service >/dev/null
systemctl restart cloudstick-setup.service
SRC="$SOURCE" python3 - <<'PY'
import os,sys
sys.path.insert(0,os.environ['SRC'])
from setup_wizard import wait_for_setup
wait_for_setup()
PY
if [ "${1:-}" != --apply ] && [ "${1:-}" != --apply-remote ]; then
  sudo -u "$DESK_USER" DISPLAY=:0 WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/$(id -u "$DESK_USER") \
    nohup /usr/bin/python3 /opt/cloudstick-setup/setup_desktop.py --port 8765 >/dev/null 2>&1 &
fi
echo 'Open CloudStick Setup on the desktop to continue. Saved setup steps are kept.'
echo 'After fresh setup, reboot once. Routine backups do not require ejecting the drive.'
