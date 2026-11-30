# CloudStick Rclone restart candidate

See the [folder-backup installer and operator guide](FOLDER-BACKUP.md) for the current release candidate. The web preview commands below belong to the earlier browsing edition.

## Backup-only Lite release scope

The supported target is the 512 MB Zero 2 W with its graphical desktop,
Wi-Fi selection and local browser available. On the existing appliance, save
to the writable USB normally and let the capture engine finish observing the
write. A completed capture has a retained local version. A verified Drive
backup is a separate result from the optional Rclone uploader. Preserve the
existing upload policy and verification history. The R5 catalog connector
is outside the backup-only install.

For qualification on an authorized spare card, first demonstrate a mounted
synthetic USB save and a same-name change with cloud uploads Off. Check that
both completed versions survive locally. Then, with separate Drive consent,
verify a new synthetic backup by byte count and checksum, followed by a
scheduler pass that leaves previously verified files alone. Check repair,
rerun and rollback against those records. The staging installer below is
synthetic-only; fresh backup-only installation and scanner operation still
require separate physical qualification.

### Independent browser access qualification

For a staged deployment, the protected controller configuration can contain a
`files_login` object with distinct `user` and `password` fields. The password
must be at least 24 characters. Keep the RC credentials in the existing
top-level fields. Start the Files helper with `--require-separate-login` when
qualifying independent access. Missing or reused credentials then fail before
the helper contacts RC. Existing private laptop deployments retain their
current login until an explicit migration. Previously shared administrative
credentials must be rotated privately during migration.

This option changes authentication on the fixed read-only Files listener.
The official GUI's native Download still requires a separate resolution.
Keep the GUI and raw RC listeners private. A public route requires an approved
synthetic-only origin and an identity-restricted Access policy verified before
routing traffic. The live backup source can contain future captures.


This directory is a separately staged prototype for the owner's November 27 restart.
Read the [research and cutover plan](../../docs/RCLONE-RESTART.md) before running it.
No command below formats a USB image. The installer is **synthetic-only** and leaves
services stopped; it does not replace the existing application or connect Google.

## Components

| File | Purpose |
| --- | --- |
| `preflight.py` | Read hardware/service metadata without listing or opening retained/USB files |
| `download_rclone.py` | Download an official pinned archive and verify its SHA-256 |
| `install.py` | Stage a separate binary, service identity, synthetic data and disabled units on a Pi Zero 2 W |
| `export_committed.py` | Export committed, hash-checked immutable versions through atomic publication |
| `live_export.py` | Opt-in protected new-only cutoff and live catalog bridge |
| `live_launcher.py` | Isolated stdlib consumer of one systemd host metadata descriptor, closed before worker exec |
| `unit_guard.py` | Manager-wide loaded/unloaded override audit and effective security validation |
| `live-export.conf.in` | Reviewed sandbox template; generated drop-in preserves the installed image denial |
| `gui.py` | Start one private Rclone GUI/RC process with protected credentials |
| `file_server.py` | Start the authenticated read-only Files browser in that same process |
| `check_bind_guard.py` | Refuse startup if the service can create an unexpected listener |
| `backup.py` | Schedule copy and byte verification, recover known jobs and persist truthful status |
| `systemd/` | Separate exporter timer, backup timer and private Rclone service |
| `integration_test.py` | Actual Rclone test using fake files and an in-memory destination only |
| `validation-local.json` | Recorded local integration evidence, with explicit untested items |

## Reproduce the local tests

Receiving-coordinator review corrected fail-open configuration reads, unit
validation after staging mutations, and restrictive-umask directory permissions.
The affected 25 staging/setup/exporter tests passed, including a staging regression
under umask 077. The staging harness stubs root identity, archive execution and
systemd calls; it exercises real synthetic publication without installing anything.
It does not qualify the physical Pi sandbox or hardware recovery.

Linux and Python's standard library are sufficient for unit tests. No Pi, USB,
database credentials or cloud account are required.

```sh
python3 -m unittest discover -s tools/rclone-lite -p 'test_*.py' -v
python3 tools/rclone-lite/download_rclone.py --arch amd64 --directory /tmp/cloudstick-rclone-cache
python3 tools/rclone-lite/integration_test.py --rclone /path/to/extracted/rclone
systemd-analyze verify tools/rclone-lite/systemd/*.service tools/rclone-lite/systemd/*.timer
```

The integration command requires an installer-qualified `rclone` executable.
Startup also requires the installer's sibling
`rclone.receipt.json`: schema version 1, pinned version `rclone v1.76.0`, executable
byte size and SHA-256. The installer writes it only after official archive checksum
and executable version checks. Both files must be root-owned single-link regular
files (binary 0755, receipt 0644), with root-owned ancestors that are not writable
by group or others; symlinks are refused throughout. Startup hashes the protected
binary without launching a version subprocess. Missing or mismatched receipts
stop startup; an ordinary user-owned extracted test binary is intentionally refused.
The integration command therefore needs an already qualified protected binary and
receipt; it does not create or authorize those trusted files.
Do not replace the operating system binary. The actual
integration uses localhost ports 5572, 5580 and 5581 and refuses occupied ports.
It stops its child daemon even on test failure. It does not prove systemd sandbox
enforcement, Pi resources, browser/phone acceptance or Google success.

## Stage the synthetic preview on the actual Pi

Use the laptop's existing authenticated SSH session. No password or token belongs
in this repository or a chat message. Use `arm64` for a verified arm64 OS; use
`arm-v7` for a verified armhf OS. The commands below show arm64; on armhf,
replace `--arch arm64` with `--arch arm-v7` and use the matching
`rclone-v1.76.0-linux-arm-v7.zip` in the install command.

```sh
python3 tools/rclone-lite/preflight.py
python3 tools/rclone-lite/download_rclone.py --arch arm64 --directory /tmp/cloudstick-rclone-cache
sudo python3 tools/rclone-lite/install.py --archive /tmp/cloudstick-rclone-cache/rclone-v1.76.0-linux-arm64.zip
```

The installer refuses the wrong hardware, existing staging directories or unknown
service identities. A partial install remains available for inspection rather
than being recursively erased. It preserves `/usr/bin/rclone`, existing application
configuration, USB setup and originals. It installs a dedicated account with no
login shell. The initial alias `SavedCopies` points only to the new publication tree.
Google is unconfigured and scheduled backup is Off.

After reviewing the preflight and synthetic staging result, the connected operator
can start the preview:

```sh
sudo systemctl start cloudstick-lite-gui.service
```

The startup probe must pass. An unsupported listener restriction is a stopped
preview, not permission to expose arbitrary ports. The included synthetic exporter
and backup timers are still disabled. Their source arguments must not be repointed
to live history before the physical cutover review.

## Open it from the laptop

Forward all three fixed ports over the existing trusted SSH connection. Replace
`PI_HOST` with the Pi's currently verified address; no old remembered IP is assumed.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 5572:127.0.0.1:5572 -L 5580:127.0.0.1:5580 -L 5581:127.0.0.1:5581 pi@PI_HOST
```

- **Files:** <http://127.0.0.1:5581/> — the simple password-protected file index.
- **Transfers/settings:** <http://127.0.0.1:5580/login?url=http%3A%2F%2F127.0.0.1%3A5572%2F> — Rclone's embedded administration interface.

The installer creates a private owner login in
`/etc/cloudstick-lite/controller.json`. The trusted operator should provide it
locally to the owner; do not print it in a shared transcript or put it in a URL.
Neither URL is a public website or a phone URL. The browser must be on the computer
running the SSH forward. Phone routing is a later physical setup step.

Use the **Files** bookmark for downloads. The shipped GUI's native Download action
creates a random unauthenticated listener; the service deliberately blocks it.
The Files browser provides ordinary HTTP transfers with byte ranges. Folder ZIP
downloads are disabled in this first qualification scope.

The directory is saved history, organized by capture identity and original path.
It does not pretend that deleted USB files are still present on the current USB,
or that every uncommitted live file has already been captured.

## Optional Google backup after physical qualification

Use Rclone's supported authorization process on the trusted laptop/Pi. Keep the
existing connection intact until the new one is verified. Check the owner's OAuth
client and account; Rclone's shared Google client is being retired. For a headless
Pi, use the [official remote setup](https://rclone.org/remote_setup/) and complete
Google's consent locally. Do not paste authorization tokens into chat. The restricted
running GUI is not the environment for an unplanned OAuth callback listener.

Configure a named remote in the new private
`/var/lib/cloudstick-lite/config/rclone.conf`, preserving the `SavedCopies` alias.
Perform external configuration while the dedicated Rclone service is stopped,
then restart it so it reads the new connection. This controller initially accepts
ordinary Google Drive OAuth with a refresh token; other providers, aliases and
service-account/environment credentials need separate identity qualification.
Use a separate `CloudStick-Lite` destination for qualification. The root-owned
controller settings have the following shape; its actual password is generated
locally and must not be replaced by the example text:

```json
{
  "enabled": false,
  "destination": "gdrive:CloudStick-Lite",
  "api_url": "http://127.0.0.1:5572",
  "user": "cloudstick-owner",
  "password": "KEEP_THE_EXISTING_PRIVATE_GENERATED_VALUE",
  "source_root": "/var/lib/cloudstick-lite/published",
  "state_dir": "/var/lib/cloudstick-lite/control",
  "export_lock": "/var/lib/cloudstick-lite/locks/export.lock"
}
```

Keep the file root:cloudstick-lite mode 0640. Enable a single uploader only after
the old upload worker has been paused through the reviewed capture-only cutover.
Starting the new backup timer while the old policy says On does not itself pause
the old uploader. The kit does not automatically change either live policy.

The backup service uses the daemon's job API. A successful copy is followed by
downloaded byte comparison. The source is immutable; new captures are picked up by
later snapshots. The durable verified index avoids repeatedly reading all old
bytes. There is no source or destination deletion operation in this controller.
Verification history is bound to a stable fingerprint of the destination configuration.
Reauthorizing the same remote name for another account triggers fresh verification;
changing it during a transfer blocks acceptance. Ordinary access-token refresh is
excluded from that fingerprint. This safeguard does not identify the correct account
for the owner: that still requires the physical Google consent/round-trip check.

Local status is in `control/last-status.json`; history contains fixed outcomes and
counters, while private manifests contain filenames. `verified` means the selected
captured bytes matched the destination at the completed check. `up_to_date` is not
a fresh audit of every old cloud object. `blocked` requires investigation; do not
delete state files to force retries.

If a job outcome is uncertain, stop and restart the dedicated Rclone daemon after
reviewing pending work, then explicitly reconcile its new identity:

```sh
sudo -u cloudstick-lite python3 /opt/cloudstick-lite/backup.py --reconcile-after-daemon-restart
```

Reconciliation refuses the same daemon. It does not declare the interrupted copy
successful or remove data. Previously published immutable objects are retained.

## Stop the preview

```sh
sudo systemctl stop cloudstick-lite-backup.timer cloudstick-lite-backup.service
sudo systemctl stop cloudstick-lite-export.timer cloudstick-lite-export.service
sudo systemctl stop cloudstick-lite-gui.service
```

These commands affect only the new candidate. Leave its files for review. No cleanup
script deletes originals, the USB image, old history or prior deployment evidence.
Once a real cutover is performed, its separately recorded service/configuration
backup is the recovery source; stopping these preview units alone is not a complete
rollback of a future migration.

## Before calling it working on CloudStick

The remaining gates are actual Pi service isolation and resources, authenticated
browser downloads, a verified synthetic Google round-trip, interruption/restart
behavior, a measured larger-file test, sufficient archive-copy space, the old-network
worker/capture-only handoff, and exact scanner qualification. The existing USB
capacity and filesystem limits remain. A local test or new commit cannot close
these physical checks.


The controller rechecks Off immediately before copy submission. This narrows the
race; policy writes and RC job acceptance are not atomic. Transient identity reads
leave a known active job resumable, while identity changes still require review.
Traversal errors block acceptance rather than reporting an incomplete tree current.

Exporter batches rotate attempts using a private row cursor in the existing export
lock file. Failed rows remain eligible on subsequent rotations; this cursor never
marks data verified. An interrupted `capture-*` staging copy stops subsequent export
with `abandoned staging requires review`, preserving payload and recovery evidence.
Do not delete those copies to force retries; reviewed recovery must first identify
and preserve the interrupted attempt and assess available space.

The Files server uses Rclone v1.76.0 native response headers to sandbox retained
HTML/SVG and prohibit scripts, forms and external resources, with MIME sniffing
disabled. The sandbox permits downloads (`allow-downloads`) while retaining its
script and same-origin restrictions. HTTP checks alone do not qualify browser
download navigation. These restrictions also apply to the index and document previews; they
do not force attachment downloads. Actual browser behavior still needs qualification.
See the [pinned upstream HTTP options](https://github.com/rclone/rclone/blob/v1.76.0/lib/http/server.go).

## Opt-in automatic publication of new retained copies

**Physical qualification stopped at publication.** The Pi captured a new synthetic
PDF, but the worker failed to publish it. A synthetic Pi probe using separate
writable systemd paths reproduced `EXDEV` on atomic rename. The namespace checks
and matching filesystem device numbers can both pass with this layout. Keep the
live timers stopped until staging and History share a verified mount and a fresh
capture passes the complete workflow. The steps below document the trial.

Preview installation still uses only the synthetic fixture exporter. The live
bridge is a separate deployment step; the commands below are a review contract,
not evidence that the Pi has run them. The existing Files server, authentication,
published tree and backup controller stay in place. Publishing does not turn
cloud backup On or pause an old uploader.

`/etc/cloudstick-lite/live-export.json` is an exclusive-create, root-owned 0600
cutoff. It records schema version 1, the fixed catalog and retained-root paths,
their device/inode identities, an explicit mode, and the maximum committed rowid
at activation. Initialization reads only aggregate rowid metadata, not historic
paths or file contents. Repeated ticks select committed captures strictly above
that cutoff. Restarting never advances or recreates it. Missing, malformed,
writable or linked cutoffs, replaced catalog/retained roots, catalog regression,
and symlinked catalog/WAL/SHM paths stop the bridge. The source contract is the
existing append-only versions table; rewriting a catalog in place is unsupported
and requires recovery review rather than a cutoff reset.

Qualification additionally filters rows **in SQL before fetching them** to:

- `qualification/CloudStickLite20261128BridgeR1/SYNTHETIC-NOT-CLINICAL.pdf`
- `qualification/CloudStickLite20261128BridgeR1/SYNTHETIC-1MiB.bin`

Both modes use the same exporter, immutable publication, lock, timer and backup
snapshot path. No historic backfill, image mount, active-image read, source scan
or retained-file deletion is performed. New-only means committed after activation;
it does not assert scanner completion.

### Stopped migration

With exclusive administrative control, keep backup Off, require no outstanding
backup attempt, and stop both candidate timers plus the GUI, backup and export
services. Check both timers are inactive and all three services are inactive
with zero main/control PIDs. Preserve capture and USB services. Save the
installed modules, three base units and all drop-ins with checksums, ownership
and modes in a new private recovery directory. Record the cutoff identity and
rowid, published History identity, and original unit states.

The reviewed installed modules in this change are `export_committed.py`,
`live_export.py`, `live_launcher.py`, `unit_guard.py`, `reader_view.py`,
`gui.py`, `file_server.py` and `backup.py`. Stage them and the
`live-export.conf.in` template together as root-owned 0644 files in
`/opt/cloudstick-lite`. The normal fixture installer includes the modules but
does not install the live drop-ins. Preserve the current authenticated config,
daemon binary and receipt.

For a previous live trial, preserve and retire **only** the exact reviewed old
exporter drop-in with the services stopped, reload systemd, and verify the
fixture base is loaded with its image denial. Keep the existing validated cutoff.
On first initialization only, use `--initialize qualification` to create the
exclusive cutoff. Unknown overrides, active units, unaccounted published
entries or pending staging contents require reconciliation before proceeding.

With the services still stopped:

```sh
sudo python3 /opt/cloudstick-lite/live_export.py --prepare-readers
sudo python3 /opt/cloudstick-lite/live_export.py --prepare-unit
sudo systemctl daemon-reload
sudo python3 /opt/cloudstick-lite/live_export.py --verify-unit
sudo python3 /opt/cloudstick-lite/live_export.py --prepare-transactions
```

Each creation is exclusive. A partial preparation leaves its files for
inspection. Preserve any partial changes and keep services stopped until the
reviewed layout is restored. `--prepare-readers` creates
`live-history.conf` in each of `cloudstick-lite-gui.service.d` and
`cloudstick-lite-backup.service.d`. Both units receive a read-only tmpfs at
`/var/lib/cloudstick-lite/published` and a read-only bind of its existing
`History` child at the same pathname. The original History directory and its
capture bytes stay in place. The Rclone GUI process, Files startup and backup
controller check their own read-only mount records, fixed source path and
History-only directory listing before use. The backup unit may retain the
exact reviewed `automatic-qualification.conf` with its single marker condition.
An altered, unloaded or additional override blocks publication. Only in
`/etc/systemd/system/cloudstick-lite-gui.service.d`, the audit and drop-in writer
also accept these inactive archives: `cloud-config-probe.conf.saved`,
`diagnostic-successor.conf.saved`, `diagnostic.conf.saved`,
`gui-failure-probe.conf.saved` and `invocation-probe.conf.saved`. Each must be
a root-owned, single-link regular file with mode 0644. Both checks inspect
metadata without following symlinks and leave the archives untouched. An archive
reported in the manager's loaded drop-in list still blocks publication.

Only after the reader guards verify and both readers remain stopped does
`--prepare-transactions` create the root-owned 0700 `published/.transactions`
directory. It requires the old private staging directory empty and the published
root to contain exactly the existing History directory. The exporter receives
one writable mount at published plus the separate export lock. Old staging
is read-only and checked on every tick. Any entry in either staging location
blocks further copies pending review. The exporter opens the private stage and
History with no-follow directory handles and compares their actual Linux
`mnt_id` before copying a payload. Publication retains
`renameat2(RENAME_NOREPLACE)` and directory fsync. Neither reader sees the
private subtree, including between ticks and after interruption.

The generator requires an inactive exporter and timer, the exact reviewed base
unit plus its single installer-inserted image denial, and no loaded or unloaded
drop-ins on any manager `UnitPath`. Exact-unit, dash-prefix, type-level and
applicable template overrides are audited; aliases, alternate fragments and
unsafe/symlinked load roots stop rather than being ignored. Unknown overrides or
a changed base stop preparation. It removes only
the base's blanket `/var/cloudstick` denial; it preserves **every other denial,
including the actual configured image path**. It writes an exclusive, durable
`/etc/systemd/system/cloudstick-lite-export.service.d/live-export.conf`.
Never install the `.in` template directly or hand-edit away a rejected guard.

The generated sandbox hides `/var/cloudstick` behind a read-only private tmpfs,
then binds only `state.db`, optional existing `state.db-wal`/`state.db-shm`, and
`versions` read-only. The live write allowances are published and the export lock.
Systemd additionally passes exactly `OpenFile=/var:host-var:read-only` to a tiny
trusted launcher running Python `-I -S` (stdlib only, no application imports).
It requires exact activation PID/count/name, verifies the `/var` descriptor,
opens only fixed `cloudstick`/DB/WAL/SHM/versions objects with no-follow `O_PATH`
handles, and matches ownership, type and device/inode provenance against the
private mounts. Optional WAL/SHM presence must agree as a pair and remain stable
during verification. Replaced, aliased, linked or unsafe objects stop before
SQLite opens bytes. Every host/derived descriptor is closed and activation
environment cleared before the normal worker is executed with a fixed environment.
This uses no Bubblewrap and adds no capabilities or privileges.
The live exporter also explicitly hides private software backups, controller
credentials, Rclone config and backup-control state; its cutoff and exact export
lock remain available. Read-only protection alone would not hide root-readable
private files from this root-owned service.
GUI/backup units gain no live-source access. Read-only WAL behavior, namespace
enforcement, custom image denial, storage capacity and timer restart behavior
still require exact-Pi qualification. If SQLite cannot read a consistent WAL
snapshot, the tick stops; there is no immutable/stale SQLite fallback.

The final worker rechecks unit layout/effective security and calls
`live_launcher.self_check()` before publication, rather than relying on an outer
`ExecStartPre` namespace. It requires no inherited host descriptors or activation
environment, zero capability sets, NoNewPrivs, private loopback-only networking,
private-path read denials, read-only sources/cutoff/tmp, and writable exact output
destinations. Anonymous `O_TMPFILE` probes write/fsync synthetic bytes in published
and its private transaction directory without adding browser entries; the exact lock is opened read/write
without changing its cursor, and source/output inode aliases are rejected.
Unsupported anonymous probes stop safely. Successful worker JSON includes
`namespace_self_check: passed`; mocks and syntax checks are not actual namespace
proof. Coordinator qualification must collect this result from the real worker.

With the separately approved synthetic qualification fence in effect, the
coordinator may start the guarded readers and export timer in the reviewed
qualification sequence. Verify the effective reader mounts, successful worker
namespace check, exact two synthetic captures, matching authenticated downloads,
and verified backup including the controlled outage/recovery. Leave startup
enablement gated until physical qualification passes.

### Cutoff continuity at promotion

Qualification uses only the two exact SQL paths above. Production promotion is
a separate accepted cutover. Pause capture at an approved boundary, drain the
candidate, preserve the original qualification marker bytes, and revalidate the
catalog and retained-root identities. An aggregate post-cutoff count must be
exactly two, with exactly one committed row for each expected synthetic path,
size and checksum and verified publication of both. Any other row or uncertain
identity stops promotion for reconciliation. The reviewed promotion changes
only the mode, preserving both identities and the original rowid. New captures
after the pause remain eligible and historic rows remain excluded.

### Rollback

Stop both candidate timers and all three candidate services, keep backup Off,
and verify a drained controller. Preserve the cutoff, drop-ins, original History,
retry state, captured data and any incomplete transaction. Keep **both reader
views installed** while the private subtree contains anything or its integrity
is uncertain. Leave the candidate stopped for evidence review in that case.

With an empty root-owned 0700 private directory verified under the same fixed
publication parent, `rmdir /var/lib/cloudstick-lite/published/.transactions`
removes only that empty directory. Verify the raw root contains exactly the
original History and old staging is empty. Retire only the reviewed live exporter
and two reader drop-ins, restore the exact saved modules and unit state for the
approved recovery target, reload systemd, and verify the intended fixture
command and security settings before restarting any reader. Preserve any
separate qualification boot fence until its own recovery procedure releases it.
Never recursively remove staging or move History. Capture, USB, provider
objects and the legacy uploader remain under their separate recovery procedure.
