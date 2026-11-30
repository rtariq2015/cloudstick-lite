#!/bin/bash
# CloudStick setup fixer + checklist. Safe to run many times. Never touches saved backups.
# Usage: curl -fsSL <dashboard>/api/public/device/download/setup | sudo bash
set -uo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo"; exit 1; }
ok(){ echo "  [OK]   $1"; }; bad(){ echo "  [FIX]  $1"; FAIL=1; }; FAIL=0; REBOOT=0
CFG=/boot/firmware/config.txt; [ -f "$CFG" ] || CFG=/boot/config.txt
echo "== CloudStick setup check =="
# 1. USB gadget overlay must be under [all] and without dr_mode=host
if grep -q 'dr_mode=host' "$CFG"; then cp -p "$CFG" "$CFG.bak-$(date +%s)"; sed -i 's/dtoverlay=dwc2,dr_mode=host/dtoverlay=dwc2/' "$CFG"; REBOOT=1; echo "  fixed: removed dr_mode=host"; fi
if ! awk '/^\[/{s=$0} /^dtoverlay=dwc2[[:space:]]*$/ && (s=="" || s=="[all]"){f=1} END{exit !f}' "$CFG"; then
  cp -p "$CFG" "$CFG.bak-$(date +%s)"; printf '\n[all]\ndtoverlay=dwc2\n' >> "$CFG"; REBOOT=1; echo "  fixed: added dtoverlay=dwc2 under [all]"; fi
grep -qx dwc2 /etc/modules || { echo dwc2 >> /etc/modules; REBOOT=1; }
[ -n "$(ls /sys/class/udc 2>/dev/null)" ] && ok "USB controller ready" || bad "USB controller not active yet (reboot needed)"
lsmod | grep -q g_mass_storage && ok "USB drive mode loaded" || bad "USB drive mode not loaded"
# 2. Services
for s in cloudstick cloudstick-remote cloudstick-health; do systemctl is-active -q $s && ok "$s running" || bad "$s not running"; done
# 3. Config
C=/etc/cloudstick/cloudstick.conf
if [ -f $C ]; then
  grep -q '^device_key *= *csk_' $C && ok "device key set" || bad "device key missing in $C"
  grep -q 'id-preview--' $C && { sed -i 's#https://id-preview--\([a-z0-9-]*\)\.lovable\.app#https://project--\1-dev.lovable.app#' $C; echo "  fixed: dashboard address"; systemctl restart cloudstick cloudstick-remote 2>/dev/null; }
  URL=$(sed -n 's/^dashboard_url *= *//p' $C)
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL" -d '{}' -H 'Content-Type: application/json')
  [ "$code" = 401 ] || [ "$code" = 400 ] || [ "$code" = 200 ] && ok "dashboard reachable" || bad "dashboard not reachable ($code)"
else bad "missing $C"; fi
# 4. Cloud access (must be root's rclone config, the service runs as root)
rclone listremotes 2>/dev/null | grep -q . && ok "cloud remote configured for service" || bad "run: sudo rclone config"
ping -c1 -W2 8.8.8.8 >/dev/null && ok "internet" || bad "no internet (captive portal?)"
# Only ask for a reboot when a setting changed AND USB drive mode is not already active.
echo; if [ $REBOOT = 1 ] && ! lsmod | grep -q g_mass_storage; then echo "Settings fixed. Reboot now: sudo reboot"; fi
[ $FAIL = 0 ] && echo "All checks passed." || echo "Some items need attention (see [FIX])."
echo "Note: the Pi Zero's middle USB port acts as the USB drive, so keyboard/mouse can't use it. Use SSH, Pi Connect or VNC."
