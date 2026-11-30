#!/bin/bash
# First installation only. Keep the data port disconnected and use separate power.
set -euo pipefail
test "$(id -u)" -eq 0 || { echo 'Run sudo bash install-fresh.sh'; exit 1; }
SOURCE=$(dirname "$(readlink -f "$0")")
test -r /proc/device-tree/model && grep -q 'Raspberry Pi Zero 2' /proc/device-tree/model || {
  echo 'First setup supports Raspberry Pi Zero 2 W only.'; exit 1;
}
if test -e /etc/cloudstick/cloudstick.conf || test -e /piusb.img; then
  echo 'Existing CloudStick found. Nothing was changed. Use sudo bash install-bundle.sh for updates.'
  exit 1
fi
echo 'CloudStick first setup · synthetic QA only'
echo 'Raspberry Pi OS with Desktop must already be installed and connected to the internet.'
echo 'This will install required tools and create a new 4 GB USB image, only after your confirmation.'
read -r -p 'Continue? Type yes: ' ANSWER
test "$ANSWER" = yes || { echo 'Cancelled.'; exit 1; }
apt-get update
apt-get install -y python3 rclone dosfstools unzip curl iw wireless-tools
python3 "$SOURCE/setup_wizard.py" "$@"
install -d -m 700 /var/cloudstick/versions /opt/cloudstick
install -d -m 755 /mnt/cloudstick_ro
# This gadget service is only installed on a fresh Pi, never by the software updater.
cat > /etc/systemd/system/cloudstick-gadget.service <<'EOF'
[Unit]
Description=CloudStick USB mass-storage drive
After=local-fs.target
Before=cloudstick.service
ConditionPathExists=/piusb.img

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/sbin/modprobe dwc2
ExecStart=/sbin/modprobe g_mass_storage file=/piusb.img removable=1 stall=0

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable cloudstick-gadget.service
bash "$SOURCE/install-bundle.sh"
echo
echo '5 / 5 · Installed; physical checks still required'
echo 'Reboot with sudo reboot. Then connect the USB data port nearest HDMI using a data-capable cable.'
echo 'On your computer, confirm CLOUDSTICK appears. Save a small synthetic QA file.'
echo 'Keep the Pi powered. Check for a new capture and Verified status, and inspect the file in your selected cloud storage.'
echo 'USB recognition and no-eject reliability are not proven by this installer. Do not use patient files.'