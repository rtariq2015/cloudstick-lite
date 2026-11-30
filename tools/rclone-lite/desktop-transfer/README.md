# Desktop transfer exclusion on the existing appliance

## Desktop backup controls

Open **CloudStick Backup** from the Pi's application menu or desktop shortcut.
The on-demand dialogs use the installed Zenity application. Rclone Browser
continues to provide file browsing, manual uploads and downloads. Opening it
from the controls closes the controls window to limit simultaneous GUI memory.

The STATUS-M2 source candidate shows the selected Google account,
`CloudStick-Lite` destination, automatic backup On/Off and three separate claims:

| Status line | Meaning |
| --- | --- |
| Local snapshot integrity | **Not checked by this view.** The controls do not open retained files or collect new capture evidence. |
| Cloud backup | Recorded success is **unconfirmed for this account**. The current producer has no qualified account binding; a newer timestamp alone cannot establish one. |
| Host save completion | **Unknown.** This view has no qualified application-completion signal. |

**Refresh status** reloads the recorded result; it does not start a new capture
or cloud verification. **Last recorded cloud check** shows the result timestamp,
not a new observation time. An On setting means scheduling is enabled; Off does
not disable USB capture. Status text does not establish that capture is currently
healthy or that an application finished its save.

The status response keeps its existing fields and adds a conservative `evidence`
object. It is derived after timestamp and account-evidence filtering; arbitrary
extra status fields cannot establish account binding, local integrity or host
completion. Malformed timestamps fall back to waiting safely.
No new data collection, controller action or background service is added. The
STATUS-M2 candidate passed 21 mocked/synthetic controls tests, including eight new
semantic regressions. It is not installed or physically qualified on the Pi.

**Google account settings** pauses backup, checks the desktop connection and
guides native Google consent when needed. Enter the actual Google email address.
After a new login succeeds, apply the address again so the account and exact
Drive folder can be checked before scheduling resumes. Complete active manual
transfers before account setup. Changing only Rclone Browser's configuration
does not select the automatic backup account.

**Back up all saved copies** enables processing of the published backup folder.
A different account receives its own verification partition, including copies
of eligible files backed up to a previous account. Existing cloud objects and
verification records are preserved. Files already verified in the selected
account keep their records. The original publication cutoff still applies, so
unpublished retained history and the live USB image are outside this action.

Viewing sanitized status uses one exact no-argument privileged reader.
Changes use the Pi's administrator authentication through Polkit. The graphical
application runs as the desktop user. The backend accepts only status, On, Off
and checked account selection. It holds the existing transfer lock, preserves
configuration before changes and verifies the native process/listener before
credential-bearing RC calls. No new daemon, web listener or boot autostart is
installed. Declining reconnect keeps backup paused. A revoked stored grant
requires reviewed repair instead of silently resetting verification history.

The current installation requires its previously reviewed, hash-pinned recovery
library. Fresh-card packaging of these controls remains an installer gate. Keep
the protected library, account registry and recovery journals for repair.
Interrupted installation or uncertain commit state requires reconciliation.

The icon is generated with the built-in image tool from a USB-drive, cloud and
upload-arrow brief with a transparent background. Its source asset is
[`assets/cloudstick-backup.png`](assets/cloudstick-backup.png).

The optional Rclone Browser executable preference points to the unprivileged
`desktop-rclone` wrapper. For a transfer it requests the installed backup
controller's lock through a fixed, no-argument helper. The helper opens the
existing lock read-only as the backup service account, takes an exclusive
nonblocking flock and requires the existing in-flight journal to contain null.
It sends only the locked descriptor over a private socket and exits. Rclone
then runs as the desktop user with its existing desktop configuration. Native
Rclone holds the lock until process exit. Closing an idle GUI has no effect
on scheduling. A busy GUI job reports an error and the owner can retry it
later. The installed controller skips a contended timer tick.

The policy applies to transfers launched through the configured GUI and the
existing managed scheduler. A separately launched shell command or a changed
executable preference is outside its scope. Qualification covers foreground
copy jobs. A fresh system without a positive idle journal refuses transfer.
The working Pi supplied that marker during the manually locked test. Keep the
option out of fresh installation until an approved provisioning flow establishes
that initial state. Never manufacture a journal on an existing system.

## Physical qualification

Before installation, confirm the original menu preference, pinned binary,
existing idle journal, controller lock identity inside and outside the backup
service, and absence of pending desktop jobs. Retain the private preference
preimage. Install both executable files in the new root-owned, non-writable
`/usr/local/libexec/cloudstick-desktop/` directory and validate the exact
`sudoers` fragment and effective sudo policy before selecting the wrapper.
The narrow grant permits the fixed broker as cloudstick-lite with no arguments.
Keep the private desktop profile and its original file permissions.

With synthetic data, prove backup-first refusal, including an outstanding
asynchronous job, desktop-first deferral of a scheduled run, and release after
normal completion and cancellation. Observe the next timer run and normal USB
capture. For rollback, close the test GUI after its jobs have stopped, restore
the previous executable preference, then retire only these installed helper
files and the scoped sudoers entry. No backup timer or capture restart is
required. The existing Pi passed the contention and timer recovery checks. See the
[physical receipt](../../../docs/VALIDATION.md#desktop-transfer-exclusion).
