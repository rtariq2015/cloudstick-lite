# CloudStick Device Health update — review package

This is a separate **optional sidecar**, not a replacement for your working CloudStick program. Nothing has been installed on your Pi. Review this source before installation. No fresh OS is required.

## What it measures

CPU temperature, available/used RAM, free/total backup storage, Wi-Fi association/signal (wlan0), IPv4 address, uptime, systemd backup service state, HTTPS internet access, configured Drive folder access and failed queue count. Measurements are reported about once a minute; the dashboard polls every five seconds. Reports older than three minutes are stale. Checks are independent: Drive access may fail even when internet works. Missing commands/counters are Unknown. A failed Drive check does **not** prove expired authorization; networking, folder permissions and missing configuration can cause the same result.

The health sidecar reports its own software version and supported checks. Existing backup/remote helper versions remain Unknown; this update does not invent a version for old installations. Capture/upload/verification timestamps come only from their actual database records/events. Old agents do not record an upload event, so the upload timestamp stays Unknown. Verification timestamps are existing MD5 verification events, **not** evidence of an independent download. Independent download verification is separately recorded for the synthetic test.

## Safety boundary

- Does not restart the Pi, backup service, remote helper or USB gadget.
- Does not mount, remount, format, detach or read the USB backing image.
- Reads the existing backup SQLite database in `mode=ro`; does not change versions or history.
- Does not rewrite CloudStick or USB configuration or Google Drive setup. rclone may refresh the existing OAuth token during authorized Drive checks, as normal.
- Reports aggregate health only, no credentials, file contents, remote listing or SSIDs.
- Wi-Fi and IP measurements are sensitive operational information; visible only to signed-in clinic team members under the app's existing access model. This update does not add owner/operator/viewer roles.
- No-eject capture safety is **not** established by a quiet file size. Scanner capture, caching, simultaneous writes and power-loss durability require physical validation with synthetic data.

## Optional installation after review

Transfer `cloudstick-health.zip` to the Pi, then on the Pi:

```bash
unzip cloudstick-health.zip
cd cloudstick-health
python3 -m unittest test_health.py
sudo bash install-health.sh
sudo systemctl status cloudstick-health --no-pager
```

Requires the existing `/etc/cloudstick/cloudstick.conf`, `/var/cloudstick`, Python 3, rclone and systemd. `iw`/`iwgetid`/`ip` enable Wi-Fi measurements; absence produces Unknown. The Pi still needs internet and captive-portal access. Use the current working **public** reporting URL in the existing config. Do not share the device key or OAuth token. The installer validates configuration without printing secrets and leaves other services untouched.

Open **Device Health** in the dashboard. Run Diagnostics performs the same read-only checks on request. Requests expire if not picked up within two minutes; abandoned running checks time out after ten minutes. Results include their actual observation times. No shutdown or restart commands are part of this sidecar.

## Synthetic round-trip verification (explicit opt-in)

The dashboard asks for confirmation before requesting this test. It creates one new 64 KB synthetic object in `_cloudstick_diagnostics` under the configured remote destination, using a unique UUID and `--immutable`. It independently downloads the object into a temporary directory and compares SHA-256 against the original synthetic bytes. Upload, download and checksum results are separate; upload alone never counts as verification. Each transfer has a two-minute timeout. Local temporary test files are removed; the remote test object is retained for inspection. No existing backup is overwritten/deleted; the USB image is not touched. This proves only the tested round trip, not capture safety or integrity of every existing backup.

## Rollback

To return to exactly the existing backup operation, disable only this sidecar:

```bash
sudo systemctl disable --now cloudstick-health.service
```

Leave existing backups, config and credentials intact. For an upgrade, the installer prints a backup directory. To restore a previous sidecar: stop `cloudstick-health`, restore its two `.py` files from that directory into `/opt/cloudstick-health`, restore `previous.service` if present, run `sudo systemctl daemon-reload`, then start **only** `cloudstick-health`. Do not stop or modify the gadget or backup service.

## Checks still required on real hardware

Confirm each reported value against Pi tools; hospital captive portal/firewall behavior; actual revoked authorization handling; low-storage and failed-queue alerts/recovery history; signed-in request → Pi execution → recorded results; synthetic round trip; reboots while only the sidecar is running; and that USB presentation and existing backups remain unchanged. Automated tests/mock transfers are not successful hardware tests.