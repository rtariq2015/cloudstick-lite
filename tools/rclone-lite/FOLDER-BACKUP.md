# CloudStick Lite folder backup

A host saves to ordinary writable USB storage. On the Pi, the existing capture
engine waits for a stable file, copies it and compares the retained bytes with
the observed file. Publication reads the committed catalog and places an
immutable version in an ordinary Linux directory. The Google Drive step is
optional. Wi-Fi selection, the graphical desktop and the local browser remain
available.

## What is backed up

The backup source is `/var/lib/cloudstick-lite/published/History/`. Each
capture has its own directory, a metadata file and a `files/` subtree with
the original relative path. Two captures with the same name have distinct
destinations. Existing installations keep their original publication cutoff.
Files present before that cutoff retain their original local records; installing
the folder edition does not select them for a historical upload.

Leave the Pi powered while saving. The engine observes size and modification
time across scans, then verifies the copy before committing it. A 15-second
quiet period is the default. Long pauses in a host write can produce an
intermediate version. The host can keep the USB volume mounted during normal
capture. Use safe removal before physically disconnecting a writable volume
or switching its USB role. Scanner acceptance requires a separate test.

## What runs

| Component | Behavior |
| --- | --- |
| USB gadget and capture | The existing engine writes immutable retained versions. Capture-only mode keeps the original network workers off. |
| Publication | The existing bounded exporter publishes committed versions and exits. Its private staging directory is excluded from the uploader's filesystem view. |
| Cloud backup | The folder timer activates one service about once a minute. It takes the controller lock, selects pending publications, runs native `rclone copy --immutable --checksum`, then independently checks destination bytes using `rclone check --one-way --download`. A changed existing destination causes refusal. A successful check is required before updating verification history. |
| Offline operation | Pending publications remain on disk. A later timer activation can resume when the connection returns. A service already running cannot start a second copy job. |
| Local deletion | Removing a file from the host leaves retained versions and cloud copies in place. A previously verified publication missing locally keeps its verification record. Other eligible files can still be backed up. |

The copy job uses a private, temporary native configuration, bounded concurrency
and a checked destination folder ID. The idle appliance runs no folder-edition
Rclone daemon, HTTP listener, Cloudflare connector or custom login. The earlier
web implementation remains in the repository.

A job scans up to 16,384 directory entries, selects up to 32 pending files,
and verifies smaller groups first. The verification index is limited to 4 MiB with up to 16,384 records in the active destination partition. A batch that would exceed either limit stops before transfer and preserves earlier receipts. Its job deadline is 30 minutes, including
readback. A file that cannot finish within that window stays pending. An idle
tick uses local metadata only. The configured destination and account are
checked again before an upload and before recording success.

## Installation and operations

Use a root-owned, access-controlled copy of the reviewed release on the Pi.
The examples use `/root/cloudstick-kit` and its bundled entry point. Stage the
reviewed Git revision there with root ownership and no group or other write
permission. The entry point verifies the bundled release manifest before
installing. Keep the source kit for repair or rollback.
For example, on a **clean spare card** with Raspberry Pi OS, at least 8 GiB
free, independent power and the USB data cable disconnected, run:

```sh
sudo /root/cloudstick-kit/tools/rclone-lite/folder-install/cloudstick-lite fresh
```

Fresh setup creates the 4 GiB FAT image, installs capture and publication,
configures the USB gadget for the next boot and starts with Google backup Off.
Supply `--archive /absolute/path/to/pinned-rclone.zip` to use a local archive.
A planned reboot is required before the clean card presents storage to the host.
Preserve the boot preimage and installation journal. An interrupted fresh
installation leaves the image and partial state for recovery. Use a clean
spare card to restart fresh qualification.

Use the same entry point with one of these actions:

| Action | When to use it |
| --- | --- |
| `install` | Install or update the folder uploader on a recognized capture-only and publication baseline. On a legacy installation with uploads On, `install --migrate-off` explicitly drains the old scheduler and leaves backup Off for identity checks. |
| `setup` | With backup Off, bind the existing Drive destination or enroll an empty fresh installation. A fresh setup uses native Google consent and an empty `CloudStick-Lite` folder in the selected Drive. A recognized existing setup verifies its prior account, folder and verification partition. |
| `on` / `off` | Enable the bound backup timer or disable scheduled uploads. Local capture and publication continue in either mode. |
| `reconnect` | With backup Off, run native Rclone consent in a private interactive terminal. The staged account and destination must match, including a check with the new refresh grant. The original verification partition is retained. Run `on` separately to resume. |
| `status` / `repair` | Inspect the managed state or reapply reviewed units and runtime on a recognized installation. Changed files with uncertain ownership require reconciliation. |
| `recover` / `rollback` | Reconcile an interrupted managed transaction or undo the last completed one. Preserve changed verification records and all journal evidence if rollback refuses. Fresh provisioning of the USB image and external Google consent have independent effects. |

The consent URL and authorization responses belong in the private owner
terminal. The installer never needs a password or token in a chat, shell
argument or project file. Folder setup keeps scheduling Off until the owner
chooses `on`. Existing migrations require the prior protected Drive identity
receipt. A missing receipt or unmatched destination leaves uploads gated.

## Daily checks

Use `systemctl list-timers cloudstick-folder-backup.timer` to check the next
scheduled activation, and `journalctl -u cloudstick-folder-backup.service` to
check aggregate results. An inactive oneshot between activations is expected.
An active timer alone does not verify any file. Check the job outcome and
preserve the verification index if troubleshooting. A repeated refusal calls
for diagnostics before changing credentials or immutable files.

## Qualification and preservation

Use a spare SD card and independent Pi power for first-install qualification.
Start with uploads Off. Save two synthetic versions under the same USB name,
allow each capture to settle, then check the two local manifests, sizes and
SHA-256 values. For a clean card, use only an authorized empty test destination. If the account already has a populated production folder, keep that card local-only and qualify cloud migration separately against its preserved verification history.

After explicit native Drive consent, use a new synthetic
capture to verify the intended destination, download and compare bytes, test
a connection interruption and recovery, then do a controlled reboot with the
USB host safely released. Check the original destination, verification maps,
scheduler and capture again. A spare card is required to qualify a fresh
install without disturbing the working appliance.

The laptop validation exercises individual service contracts and the synthetic
capture-to-copy path. Production USB, OAuth, actual Drive transfer, reboot
and RAM/CPU on the Zero 2 W require physical qualification of this edition.
[Validation receipts](../../docs/VALIDATION.md#folder-based-backup-edition)
