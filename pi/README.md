# Install CloudStick on a Raspberry Pi

## New Raspberry Pi

Use a **Pi Zero 2 W with Raspberry Pi OS Desktop** and at least 8 GB free. The main setup path runs on your **Zorin / Linux laptop or Windows PC**; the Pi needs no attached monitor, keyboard or mouse for CloudStick installation. First prepare its SD card, compatible Wi-Fi, a unique hostname/account and SSH using [Raspberry Pi Imager](https://www.raspberrypi.com/documentation/computers/getting-started.html). Establish the SSH host identity through a trusted channel before using this preview. First-time identity provisioning is not automated by these launchers; they never accept an unknown/scanned key or replace a changed one.

1. Keep separate Pi power connected and its data port nearest HDMI empty. Put the computer and Pi on a trusted network where SSH is permitted. The launcher does not change network profiles or add USB networking.
2. Open **Maintenance → Set up a new Pi** on your computer. Choose **Download for Zorin / Linux** or **Download for Windows**. Linux runs `bash ~/Downloads/cloudstick-setup-linux.sh`. Windows uses the reviewed `.ps1` under your existing PowerShell policy; it needs PowerShell 5.1+ and the Windows OpenSSH Client. The launcher does not install Windows features or weaken script policy. See [Microsoft’s OpenSSH client guide](https://learn.microsoft.com/en-us/windows/terminal/tutorials/ssh).
3. Enter the Pi's hostname/address and the account created for it. SSH and sudo prompt normally in the computer Terminal; never put the password in the dashboard or chat. Existing SSH configuration, keys and known-host records are reused. Unknown/changed host keys and occupied local ports stop the connection.
4. The installer opens at `http://127.0.0.1:8766` in the **computer’s browser**, forwarded privately over SSH. Paste the private **setup access code** shown in the terminal to open it; this is different from the later dashboard pairing code. Review the detected Pi, fresh/resume/update mode, versions, helpers, storage and missing packages. A new/resumed Pi requires the empty-data-port confirmation and approval. The root-private candidate is hash/member validated and retained on the Pi; a transient installer service keeps an in-progress installation running independently of the SSH connection. No application/image provisioning changes occur before the review approval.
5. New setup creates a 4 GB FAT32 image, keeps boot recovery and requests only missing tools. NetSurf becomes the **Pi user's** default with old associations backed up. Other browser programs/profiles are kept. The computer route needs no Tk component, Pi browser window or Pi Desktop autostart. Existing images and identities are never cloned/replaced. Unknown images or conflicting setup progress stop for review.
6. Choose Continue for pairing at forwarded port 8765. Get the short code and enter it in the dashboard's **Devices → Add with code**, naming this Pi. It has a distinct locally generated key; only its hash reaches the dashboard. Signed-in members still share one clinic app, not isolated customer workspaces.
7. Select your provider and open sign-in in the **computer's browser**. The fixed loopback OAuth port 53682 is forwarded to rclone on the Pi, so provider callbacks reach the Pi and cloud tokens stay in its configuration. Approve the separate synthetic cloud test; it uploads/downloads one random object in `CloudStick-setup-test`, compares SHA-256 and requests deletion of only that object. Finish after it passes.
8. Finish all work, restart once for fresh USB setup, then connect the Pi data port nearest HDMI to a test computer. Confirm CLOUDSTICK appears, copy a synthetic file and check automatic capture plus Verified status. The setup cloud test alone does not verify host USB attachment/capture or the intended scanner.

Set up one Pi at a time per computer because the three local ports are fixed. Close the launcher after finishing. If Wi-Fi/SSH drops during installation or unfinished pairing/cloud setup, reconnect with the launcher; an already running release is reused only after its private cache and manifest identity validate. A newer download does not replace an active session. Unknown or corrupted active installers stop for review. Strict incompatible file sets still require review. Staging publishes the final candidate atomically, so an interrupted copy leaves retained staging evidence without blocking a clean retry. Source caches and recovery journals are not deleted automatically. This does not qualify power-loss recovery or a connection failure during every possible step.

Keep the installer terminal open while installation is running. Its **Close installer** button is available while idle; closing it does not stop the separately installed Setup service. During a remote install the in-progress job is retained for reconnect. Pair additional Pis separately and choose their names in the dashboard's persistent selector.

After this initial reboot, the intended scanner workflow stays connected without routine Safe Eject. The quiet-window capture method must still pass the exact scanner's qualification tests before relying on unattended operation.

## Existing Raspberry Pi

The unreleased desktop maintenance preview adds a dashboard-guided pause/return
flow, disabled until the exact Pi's USB role interface and recovery are qualified.
USB receivers and wired keyboards require host mode; CloudStick drive mode uses
the same data port. A hub cannot provide both roles simultaneously. Keep a
phone/laptop dashboard over Wi-Fi for the return transition. Do not disconnect
or switch a working drive merely to try the preview. See
[desktop maintenance](../docs/DESKTOP-MODE.md) for activation gates and recovery.

Use the computer launcher from Zorin / Linux or Windows, or run the Pi-local fallback installer. Its review screen offers **Update / repair software** and checks dependencies again immediately before applying changes. It selects the software-only update path when an existing configuration is present and setup is complete. It does not format, replace or detach the USB image, change cloud credentials, reset saved versions or rewrite the queue.

Missing runtime tools can be restored without reauthorizing the cloud account. An update/repair is a software operation and may restart app services; it does not reinstall the OS.

Version 0.3.1 attempts due cloud transfers without a ping prerequisite and uses monotonic capture quiet windows across clock corrections. An optional HTTPS clock fallback requires separate operator approval and installation; the ordinary updater does not alter OS time services. See [upload and clock recovery](https://github.com/rtariq2015/cloudstick-backup-hub/blob/main/docs/UPLOADS-CLOCK.md).

The updater backs up changed application files and unit definitions, stops only the backup/remote/health services as needed, replaces software, reloads units and checks started services. The USB gadget service is not stopped or restarted. Intentionally inactive services stay inactive during an update.

A first manual update installs the standalone updater used by future remote update jobs. The current dashboard routes users to these instructions because its live command schema does not yet support the `update` command. That database change is separate; this source milestone does not silently modify it.

## Resume setup

Recognized setup progress is saved privately in `/etc/cloudstick/setup-state.json`, together with the identity of its newly created image. Run the same installer, review **Resume setup**, and approve it to reopen Setup after a later sign-in, pairing, test or software-installation failure. The same pending/configured device key is reused; conflicts stop rather than generating a replacement.

An image without recognized ownership, corrupt progress, or an interrupted provisioning step before ownership was recorded requires review. **Do not delete the image or configuration to force fresh installation.** See [recovery](https://github.com/rtariq2015/cloudstick-backup-hub/blob/main/docs/UPDATES-RECOVERY.md).

## Paths

| Purpose | Location |
| --- | --- |
| USB backing image | `/piusb.img` |
| Device configuration | `/etc/cloudstick/cloudstick.conf` |
| Preserved local versions | `/var/cloudstick/versions` |
| Persistent backup queue | `/var/cloudstick/state.db` |
| Software backups and recovery journal | `/var/cloudstick/software-backups` |
| Durable update jobs | `/var/cloudstick/updates` |
| Installed software metadata | `/var/cloudstick/installed-release.json` |

Never paste device keys, rclone configuration or raw operational logs into GitHub. The Pi Zero's USB data port is occupied by the storage-gadget connection; manage the Pi through the desktop or an approved SSH connection.

## Other cloud choices and diagnostics

Dropbox, OneDrive, HTTPS WebDAV and Synology remain available in fresh setup. They require separate provider authorization and real-device acceptance. Existing-device destination switching is not performed by the updater. Cloud backups use MD5 lookup, with downloaded-stream MD5 fallback; the synthetic diagnostics sidecar independently downloads and compares SHA-256.

The separate [health sidecar](https://github.com/rtariq2015/cloudstick-backup-hub/blob/main/pi/HEALTH-README.md) download remains independent and is rebuilt from current source. The legacy progress download now carries the full validated software update and its `install-progress.sh` delegates to the full installer. Follow the current update guide rather than mixing older packages.

## Terminal-only fallback

When run directly on the Pi, the fallback bootstrap prefers the small native window. An already installed Chromium or Firefox can show the existing web view if the native component is unavailable. NetSurf is not sent the JavaScript-dependent setup page. If neither interface is available, the controlling Terminal displays the same Pi checks, package list and preservation summary and requires an explicit `yes` plus physical-disconnect confirmation before installing the missing native component. This works when the verified download bootstrap has disconnected stdin; it reads only the controlling terminal. Without an interactive terminal it stops before changes.

The native client runs as the desktop user and talks only to the existing loopback API using its session header. It bypasses environment proxies and refuses redirects. It cannot run arbitrary commands, change the selected Pi, or bypass pairing, cloud-test, installation-review or image-ownership checks. The root-private downloaded release is not made public to launch the window; only the credential-free frontend is passed to the unprivileged interpreter. The deployed frontend is readable on the Pi; backend files and all setup identity/credentials remain private.

For a deliberately immediate console operation, `sudo bash ~/Downloads/cloudstick-installer.sh --console` retains its existing explicit apply behavior. Inspect the downloaded script first. A software-only console update needs neither Tk nor a browser and does not change browser defaults. New or resumed setup still needs a Pi Desktop session and an empty data port. The internal `--apply` entry point is used by the reviewed installer.

## What a new Pi reproduces

The installer creates the supported CloudStick layout: a fresh 4 GB FAT32 drive, version/queue directories, backup/remote/health services, NetSurf defaults and, for Pi-local setup, the native Setup desktop shortcut. It detects missing tools instead of copying an old OS image. It preserves an existing 2 GB or 4 GB image during resume/update and never imports another Pi’s keys, cloud tokens, backup database, Wi-Fi profiles or personal desktop theme. Every new Pi gets its own pairing code; enter it in **Devices → Add with code** and give the Pi a unique name.

Wi-Fi association and any portal approval remain user steps. NetSurf compatibility with a hospital portal or cloud provider’s sign-in page is not established by this change; provider sign-in may need a more capable browser. Desktop/USB switching stays unqualified on a new Pi until the separate hardware/recovery checks pass. The optional HTTPS clock-recovery helper remains outside the ordinary bundle. Initial USB appearance and a real synthetic capture/automatic Verified result remain required physical acceptance steps. Plugging a blank Pi into a laptop does not start installation, and Raspberry Pi OS Desktop must already be installed.

## Tested scope

The 0.3.3 computer-first preview is tested locally with synthetic service/staging/HTTP fixtures, a Linux pseudo-terminal launcher, browser layout checks and a native fallback GUI fixture. Windows PowerShell parsing/native-argument tests are defined for CI but are not claimed as passing until that job runs. Fresh physical Pi installation, OAuth approval and the final USB appearance/capture check still require a spare Pi. Do not treat a successful fixture test as device qualification.


## Integrated retained access preview (0.3.5-integrated.preview1)

Development preview; source/synthetic tests are not installed-Pi acceptance.
The existing capture acquisition/quiet-window/copy/hash safeguards remain. Stable
capture UUIDs are added to existing rows without replacing their immutable fields.
Full inventory is emitted from that same observer into a two-generation SQLite
metadata catalog. Network reporting and upload work use separate worker threads
and SQLite connections; they no longer hold up capture while waiting on HTTP or
rclone. A single coalesced reporting signal holds no unbounded queue.

The new `cloudstick-retained.service` uses the same `retained_transfer.py` core as
the synthetic prototype, one active download per device, 64 KiB chunks and a
provisional 50 MiB remote-download bound. Larger USB files, retained versions and
cloud uploads are not limited by that remote bound. Normal USB mode never changes
for downloads. Only committed retained catalog entries can resolve to file bytes;
absolute paths are checked against the retained root and opened without symlinks,
hard links or nonregular files. No image mount, image read, sync command or capture
restart is performed by the retained agent.

The service runs with root UID to read the existing private catalog/key/retained
folders without changing their ownership or permissions. Its capability set is
empty; systemd makes its filesystem read-only except its private runtime folder,
hides home directories/devices and makes the image/acquisition mount inaccessible.
It has no rclone authorization access. This is a constrained root service, not a
claim of Unix user-level privilege separation. Qualification must verify these
unit restrictions on the target OS.

Existing updates preserve reporting URL, device key, image and cloud configuration.
Explicit new settings activate the separate outbound channel:
`remote_downloads_enabled`, `remote_access_origin`, optional
`download_relay_origin`. Discovery authenticates only to the configured HTTPS
backend; redirects are refused. The device key never goes to the relay/browser.
A fresh computer bootstrap passes its own validated HTTPS reporting origin into
Setup instead of pairing a new installation accidentally with the old site.

The source-only negotiated chunk candidate keeps64KiB by default. Advanced
`remote_download_chunk_bytes` accepts65536/131072/262144/524288; a bounded qualification
lease uses `until:<10digit-unix-seconds>:<size>` and falls back to64KiB for the next
producer after expiry or an implausibly distant deadline. The hosted relay must
also explicitly permit a larger ceiling; the authenticated job/grant freezes the
lower endpoint value. Missing older peer fields stay64KiB. This is not permission
to enable an unqualified size: install/hosted changes and actual Pi comparison
require a reviewed bounded package, preserving the working64KiB/reuseOn baseline.
Do not resize an active transfer or change cloud policy for a chunk comparison.

`remote_access_prefix` is an optional qualification-only folder restriction. It
filters unrelated inventory, history, writing entries and events from the second
website; the snapshot is honestly marked partial. It does not delete or modify
retained data. The primary existing dashboard is preserved during qualification.
The secondary reporter reads a bounded recent `/run/cloudstick/latest-state.json`
observation; a stale snapshot cannot refresh backup contact indefinitely. Bounded
metadata backups are published outside the live SQLite read transaction.

Cloud backup policy is persisted in `/var/cloudstick/upload-policy.json`. The
website saves a desired revision; the uploader acknowledges it only after all
provider children have stopped. Off preserves credentials, queue attempts/backoff
and all history, and local capture/report/downloads continue. Re-enable drains due
held work without resetting exhausted failures. Fresh web/native/console Setup
can choose local-only without OAuth or a cloud test. Enabling an unconfigured
provider remains unapplied and needs local authorization; no credentials are
entered in the website.

The exact backend proposals are `docs/upload-policy-schema-proposal.sql` and
`docs/inventory-search-schema-proposal.sql`, in addition to the prior staging
proposal. They are exercised only in isolated local resources before hosted
application. No generated auth/database file or managed migration is hand-edited.

A permanent start guard outside the rollback payload survives old installers.
Uploads-Off rejects a downgrade to unknown software before service/file changes;
a previously installed known policy-aware baseline may be restored. Every update
keeps a verified credential-free repair release alongside its transaction. Repair
restores software, never an old database or USB image. See docs/UPDATES-RECOVERY.md for
the approval, preflight, backup and physical qualification gates.


### Negotiated download chunk qualification

Remote retained-file transfers still default to64KiB and one active transfer per
device. Source preview11 adds512KiB as an explicitly configured, mutually negotiated
qualification candidate; older peers and expired leases fall back to64KiB. Existing
job grants keep their selected size.1MiB remains unsupported. This source capability
is not physical qualification or permission to change an installed Pi. The current
approved appliance stays at64KiB/reuseOn/uploadsOff3 with a50MiB remote-download
ceiling; USB/capture/cloud capacity is independent. Use the reviewed qualification
package and recovery plan for any later trial,not manual production option changes.
