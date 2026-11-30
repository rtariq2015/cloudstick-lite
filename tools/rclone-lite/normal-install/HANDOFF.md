# Diagnostic-only source exception — final parent review handoff

This section is the current handoff. The previous correction-2 handoff below is
retained verbatim as historical evidence, including its prior artifact hashes and
61-test result. Owner approved one additional **code-only diagnostic exception**:
this single coding invocation, focused local testing and parent independent review.
No launcher, agent, Orca, nested delegation, commit, push, network, SSH, Pi,
installation retry, privileged operation, native/RC/provider operation, real QA,
credential/configuration or account change was performed. Only `activate.py`,
`test_activate.py` and this `HANDOFF.md` were edited. The private old physical
package `normal-default-off-stage-r1` was neither edited nor copied over.

The earlier two installer fix cycles and physical attempt remain closed/spent.
This exception does not reopen application/physical counters or authorize another
fix/review cycle. Parent final independent review follows; it has not run in this
child. A new functional blocker requires stop/report, not bypass or another child.
**This is not a staging fix or a new physical package.** No claim is made that
staging now passes or that its historical cause has been identified.

## Evidence and implemented diagnostic correction

The reviewed proposal and independent review were read before editing:
`normal-stage-diagnostic-proposal-r1/proposal.json` in the existing private state,
and `/tmp/cloudstick-normal-preservation-proposal-review.log`. Approved preservation
passed: original code/unit hashes and required absences match, saved capture and
desktop identities and native custody are preserved, schedules active/enabled,
backup On, normal Off, no journal/recovery units. These are current preservation
observations, not reconstruction of the historical rejected predicate. The saved
exit 2 and `observe_independent_recovery` wrapper step do not uniquely identify it.
No memory, Google, or current-busy cause is inferred.

Existing refusal text/API, main's caught exception types and exit 2 remain intact.
The original generic first output line is retained. A second JSON line contains
only closed vocabulary reason/site/phase/operation plus bounded invocation identity.
Unknown Refused text maps to `unknown_refusal`; other already-caught exceptions map
to `caught_exception`. No exception string/args/traceback/locals, actual manager
property values, path, configuration, account, environment, HTTP body or credential
value is printed. Fixed function/check sites identify startup, lock, native,
journal and execution contexts. Native HTTP/JSON/OS errors retain the original
`rc_request_failed` behavior and guaranteed close/custody sequence.

Only the `execution_contract` conjunction and root-directory/root-image comparison
were split into named checks, with exactly the original lazy query/evaluation
order and reason strings. Hook checks use their fixed allowlisted property names.
Command-row shape/argv and process custody checks retain their original grouped
expressions. No accepted state, guard, bounds, fixed resource, authentication,
listener proof, transaction/recovery/timer semantics or no-enable behavior changed.
No runtime, release or archive content changed.

## Retention and proposed future collection — NOT executed/authorized

There is one fixed record slot, `/var/backups/cloudstick/normal-install-r1/failure.json`,
inside the existing root-private package; no arbitrary logging path or new service.
It is **not** in the transaction journal and does not create or mutate that journal.
Retention becomes eligible only after the existing root/package/source-pin guards
pass. The logger independently rechecks protected ancestry, root:root 0700 package,
root:root single-link 0600 source/receipt files, exact receipt/source pins and stable
package/source identities. It holds the verified directory descriptor and uses
relative exclusive/no-follow creation. The record is regular, root:root, single-link,
0600, <=2048 bytes and fsynced. There is no append, overwrite, pruning or retry;
an existing slot, including stale/foreign/symlink/hardlink/partial evidence, is left
untouched. A partial I/O failure may leave an invalid record for separate review.
Any logger failure leaves the original refusal/exit intact and cannot run recovery
or change policy. Availability of a retained record is best effort, not acceptance.

Exact schema (no additional keys): `schema`, `reason`, `site`, `phase`, `operation`,
`boot`, `invocation`, `started_ns`, `failed_ns`, `source_sha256`. Schema is integer 1.
Invocation is a fresh local 32-hex token, **not** an environment or manager-property
value. Boot UUID is read from the fixed kernel boot-id source only when package
trust exists. Timestamps are monotonic nanoseconds. Before trust, stdout still
contains sanitized attribution but boot/source are null and no file is created.
Absent valid identity/source, retention refuses. No pretrust configuration read is
added. The source hash is the already verified receipt's management-helper pin.

`parse_failure` is a pure bounded parser with no filesystem/configuration/manager
queries. The caller must supply trusted expected boot, invocation, operation,
management-source hash, lower attempt-time bound and current monotonic time. It
rejects extra/missing/duplicate keys, unknown codes/sites/phase, foreign identity,
source or operation, invalid types/UUID/token/hash, future/reversed timestamps,
invocation runtime >120s, or evidence older than 300s from invocation start. A
successfully captured dictionary/its exact canonical bytes survives simulated
service-object collection; later unit disappearance is not used to infer success.

A separately reviewed and explicitly approved future physical capture package must:

1. Preserve the forensic old physical package; do not copy this helper over it.
   Specify new exact approved resources/receipt hashes and disposition of the one
   failure slot. This child created no such package and grants no execution approval.
2. Capture the exact bounded stdout pipe of the authorized invocation (the old
   wrapper discarded it), command exit and attempted operation. Independently bind
   the attempt to trusted boot and monotonic launch/collection bounds. Take the
   random invocation token from that exact invocation's captured line, never from
   an old disk record or a collected manager object. Stdout with null identity is
   sanitized fallback evidence only and cannot pass the retained-record parser.
3. Under separately authorized bounded root-private collection, read the fixed
   record only after ancestry, regular/single-link/root:root/0600/size and stable
   inode/content checks. Match it exactly against the captured invocation line;
   call `parse_failure` with the expected identity/window and new trusted helper
   hash. Retain accepted canonical bytes and observation time privately before
   or after transient unit collection within the freshness window. Pure parsing
   itself does not certify filesystem ownership or stdout provenance.
4. Retain refusal evidence separately from stage/recovery acceptance. No record,
   stale/mismatched/partial record, missing service, or logger failure is a pass or
   a reason to retry/change a guard. A diagnostic record does not reveal any past
   failure that occurred before this source exception.

## Local validation and exact review inputs

Private original comparison snapshot (0700 directory):
`/tmp/normal-diagnostic-before-n434b1u7/{activate.py,test_activate.py,HANDOFF.md}`.
All three approved base hashes matched before edits. `integrity.json` in that
snapshot freezes the 22 runtime files, release and original local archive.
Exact per-file review diffs are `/tmp/normal-diagnostic-{activate,test,handoff}.diff`.

Current sidecar hashes (handoff hash supplied externally to avoid self-reference):

| File | SHA-256 |
| --- | --- |
| activate.py | `5ab8355431b90d14338ff16fae07d9ac2040ffd1badcc601455bd3a32aaf39c1` |
| test_activate.py | `61f208fd9cb02cecb607eb62f0bda47f76b42745c4e259a025b1fb4d28c04ff7` |
| release.json (unchanged) | `1b16c33123017b68f169aae710643229c4c5271e3701e744d926aa0c14ab4b07` |
| original archive (unchanged) | `4e272c6c2cbcdd8eca68fd373b519ccce3cfac87fcae42186c22b6e0191b109d` |

Focused command: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tools/rclone-lite/normal-install -p test_activate.py -v`.
**80 tests passed in 24.815s**: all original 61 plus 19 new diagnostic tests.
Log: `/tmp/normal-diagnostic-tests.log`. An initial new-test run caught two missing
method-site annotations; those diagnostic annotations were corrected within this
same coding invocation. That log remains `/tmp/normal-diagnostic-tests-initial.log`;
no functional guard correction or new review cycle was taken.

New tests exercise actual code with temporary synthetic disk/controlled IPC,
including distinct startup/lock/native/journal sites; each named execution operand
and original short-circuit property sequence; unchanged reasons and exit 2;
previously uncaught types still propagating; synthetic unknown Refused, malformed
JSON, HTTP and OS secret nonleakage; private exclusive bounded records; changed pins,
foreign source inode/owner/mode/hardlink, unsafe output links, stale/foreign/schema
refusals, no overwrite, logger failure and evidence retained after simulated unit
collection. Root ownership/ancestry is a controlled test adapter, not a privileged
operation or proof of target filesystem custody. No real config/native access,
unshare probe, dependency installation or broad connector suite was used.

`/tmp/normal-diagnostic-integrity.log`: syntax/diff checks; 53 existing functions'
AST statement/guard equivalence after removing diagnostic-only annotations and
expanding only the two conjunctions; 326 frozen-original differential execution
cases with identical guard decisions, reason strings, exception types and exact
property/kernel-query sequences; all 22 runtime files/release/archive unchanged,
with all 23 archive members verified. Script: `/tmp/normal-diagnostic-verify.py`.
Target boot/source custody, actual systemd execution/collection, root-private
retention durability/liveness and future physical capture remain unverified.
No hardware, cloud, staging, normal-folder, installation or deployment acceptance.

---

# Historical correction-2 handoff (verbatim)

# Normal installation packaging correction 2 — final parent review handoff

Laptop implementation preparation only. No Pi, SSH, installation, provider,
credential, privilege, publication or real-payload operation was performed.
Frozen application sources, runtime pins and spent application/metadata trial
counts were not changed. This is the final allowed packaging correction in the existing coding
child; no other agent or launcher was used. Parent independent review of the three
findings is pending. No third technical fix/review cycle is authorized; any new
different blocker must be reported and stopped without fixes.

## Supported behavior and limits

`activate.py` now implements default-Off **code staging** and disk recovery using
its production `Transaction`, `Manager`, `Native` and `Locks` classes. It installs
only the 22 runtime allowlist members into `/opt/cloudstick-lite`; four are inert
templates. It never renders a template, installs a catalog unit, writes controller
settings, creates `normal-source.json`/current-view, activates an export drop-in,
or restarts capture, desktop, GUI, native Rclone or networking. Existing original
archive configuration and normal opt-in remain unchanged. Only job/list and
job/status are permitted RC methods. No provider/config RC methods are used.

`enable` still refuses without any live I/O. This stage is not normal-folder,
provider, hardware, performance or deployment acceptance. True opt-in still
requires its separately approved inventory/SQLite, Google identity/destination,
current-payload projection and synthetic-first qualification package. These later
proofs are not prerequisites to installing inert default-Off source code.

The archive remains byte-identical to the accepted offline kit. The previous
15 fixture tests were offline fixture evidence only. Those fixture classes have
been replaced, not relabeled as a production installer.

## Fixed reviewed artifacts

| Artifact | SHA-256 |
| --- | --- |
| `activate.py` | `c4047ab7be4b763b5517324c6ca232a3c57d14067662f5d3261caf1d516f9a51` |
| `test_activate.py` | `b42b862c98513af17b23d3bacdbba0496b5fb79efcfbaefd45e5c3b0d99ccfb1` |
| `release.json` (unchanged runtime pins) | `1b16c33123017b68f169aae710643229c4c5271e3701e744d926aa0c14ab4b07` |
| uncompressed deterministic archive | `4e272c6c2cbcdd8eca68fd373b519ccce3cfac87fcae42186c22b6e0191b109d` |

Frozen correction1 inputs were independently matched before edits:
`activate.py` = `0afcad5c0b47b83497ae3d90112c9dbf6e0337c160af7ccfa416e6db798e58a2`,
`test_activate.py` = `324877fcd8ed66b61e9d4fd0cb66a5401739b3f4fba85e6e6750ab46471f3130`,
`HANDOFF.md` = `f2ea46c753c806dc7d015919d68356181344779eaa514b45018ef34b64f9c345`.
The final handoff hash is supplied externally with the parent's result, avoiding
an impossible self-referential digest. Backups of these three inputs remain at
`/tmp/normal-correction2-{activate,test,handoff}.before`.

Local archive: `/tmp/normal-correction1-kit.tar`, 23 members including the manifest.
The management helper and this handoff are sidecars, not runtime archive members.
Publish/pin their hashes through the owner's trusted package receipt; a helper's
own printed digest is not an authenticity mechanism. No runtime pin was refreshed.

Read-only source references, never imported/executed:

- `/tmp/cloudstick-account-switch-r1/support.py`,
  `edefa25390263b4e0aa599a657bffa4780d53fd4ecd22a67afb4d775325d56bb`.
- `/tmp/cloudstick-account-switch-r1/switch.py`,
  `958af8f6692accdaa76e314cfa7ed08a50c095567ee7e06cf78bb86912cff146`.
- Existing `desktop-transfer/acquire.py` for the shared controller lock, and local
  `catalog-activation-r4/activate.py` for typed collection-safe manager queries.

These sources are now available locally. The old missing-source statement is
obsolete. The new helper independently implements the narrow custody/job/lock
primitives; it never loads the account-switch support module or its top-level
configuration reads, nor account-switch apply/main/provider/config callbacks.
There is no runtime dependency on those private helper modules or the old catalog
activation packet.

## Source plan and preservation

`OLD` contains seven literal installed hashes from the authorized metadata receipt:
`/home/home/.local/state/cloudstick/rclone-lite-r1/normal-mode-metadata-preflight-r2/retry1-output.private`.
They cover backup, export_committed, live-export template, live_export,
live_launcher, reader_view and unit_guard. Every other allowlisted target must
be absent. Unknown installed bytes are refused, even if they match the candidate.
The receipt established absence of 12 new targets. It did **not** collect
`catalog_launcher.py` or the two `catalog-units/*` template paths; these three have
an explicit conservative absence-only plan, not a claimed observed baseline.
Their fixed existence/ancestry checks must be included in any eventual physical
execution authorization. Existing content there is not adopted or overwritten.

`UNIT_PINS` separately freezes the original complete service/timer and installed
export-drop-in hashes from that receipt. In particular the export base unit's
full hash is not compared with its normalized image-deny hash. This helper neither
imports unit verification from the application nor interprets that difference as
a source conflict. Known reader drop-ins and normal-source.json must remain absent.

Before replacement the helper verifies protected ancestry, root owner/mode,
recognized installed bytes and current device/inode identities; it copies and
pins exact preimage bytes/identities in the private journal. It captures the native
PID/start token and a hash of the original controller bytes, including the policy.
Controller bytes must match on every subsequent native check. A normal_layout key
must be absent or exactly `{ "enabled": false }` with a Boolean false. Historical
receipt inode numbers are not assumed stable; the verified current inode is what
the transaction owns. Same-byte foreign target or preimage inodes are refused.

There are no writes to cutoff, verified maps, retained/archive data, catalog/DB,
normal maps, skeletons or History/Changes. New application modules are never
imported by the installer. Existing source/import closure and tar member checks
remain in build/inspect. The tar has a strict outer receipt pin as well as member
pins, with no archive extraction API or user-controlled installation paths.

## Future fixed bootstrap — NOT execution authorization

An owner-approved physical package must separately prepare these exact resources;
this child did not create or inspect them on a target:

- `/var/backups/cloudstick/normal-install-r1`, root:root 0700, under root-protected
  nonsymlink ancestry. Install exact `activate.py`, `release.json`, `normal.tar`
  and `receipt.json` as root:root single-link 0600 regular files. The receipt has
  exactly `activate`, `release`, `archive` keys containing the three hashes above.
  The external trusted distribution/owner review pins the receipt itself.
- Precreate `transaction.lock` there, root:root single-link 0600. This maintenance
  lock serializes caller and independent recovery. Journal must initially not
  exist. It is retained at that package's fixed `journal/`, root:root 0700;
  its files are root:root 0600. No arbitrary journal/recovery command is accepted.
- `/opt/cloudstick-lite` must already be root:root 0755 under protected ancestry.
  Targets are exact allowlist paths, root:root 0644. A newly owned catalog-units
  directory is 0755 and journaled by inode; an existing directory is identity-pinned
  and never retired. No install operation changes existing directory permissions.
- Existing account `cloudstick-lite` supplies the exact UID/GID: control is that
  account/group 0700, controller.lock and in-flight.json are that account/group
  single-link 0600. In-flight JSON must be exactly null (whitespace permitted).
  `/var/lib/cloudstick-lite` and its `locks/` directory must be root:that-group
  0750; export.lock is root:that-group single-link 0660. No general relaxation for
  service-owned or writable parents is allowed. Locks use nonblocking flock and
  recheck owner/mode/path-to-held-inode custody. The same controller.lock excludes
  desktop Browser-wrapper transfers via the existing acquire.py broker.
- Existing root-owned controller.json is 0640 with the service group. It is read
  only after the native executable/listener proof and never copied into output
  or modified. No credentials enter the journal or command output.
- Require an exclusive-administrator maintenance window: no manual/native RC or
  uncoordinated root writes. These locks do not exclude arbitrary administrator
  clients. Conditional replacement under that contract is not Linux filesystem
  compare-and-swap against hostile root writers. Keep this contract through the
  independent recovery command and final collection.

Exact proposed staging command, run only within a separately approved privileged
package (no sudo/authentication bypass is supplied):

```sh
/usr/bin/systemd-run --unit=cloudstick-normal-r1-stage --collect --wait --property=Type=exec --property=RuntimeMaxSec=120s --property=TimeoutStopSec=5s /usr/bin/python3 -I -B -S /var/backups/cloudstick/normal-install-r1/activate.py stage
```

The helper checks that its own PID/argv/singleton cgroup belongs to that fixed
transient manager service, its exact ExecStartEx with no command prefixes/hooks,
root execution, no environment files/pass-through or alternate root, 120s runtime
and 5s stop bound. Python also sets a 110s alarm. A direct stage invocation refuses.
Absolute existing `/usr/bin/{python3,systemd-run,systemctl,busctl}` and Linux
renameat2(RENAME_NOREPLACE), procfs and unified cgroups are required; stdlib only.
No dependencies or manager units are installed persistently.

## Independent recovery protocol

1. Prepare all preimages, staged member bytes, exact inode identities, original
   enabled/active timer states and native/controller identity durably before
   changing scheduling. An incomplete journal is refused and retained.
2. Arm the fixed `cloudstick-normal-r1-recovery.timer`/`.service` pair with this
   exact source command (implemented in Manager.arm):

```sh
/usr/bin/systemd-run --unit=cloudstick-normal-r1-recovery --on-active=180s --timer-property=AccuracySec=1s --timer-property=RemainAfterElapse=no --collect --property=Type=exec --property=RuntimeMaxSec=120s --property=TimeoutStopSec=5s /usr/bin/python3 -I -B -S /var/backups/cloudstick/normal-install-r1/activate.py recover-lease
```

3. Verify typed manager properties for exact service command/source pins, execution
   contract, inactive/dead service with no PID/job, transient waiting timer and
   exact trigger. Initial monotonic deadline must be >125s and <=182s away;
   before replacements it must remain >5s and <=182s away. Recovery proves its own
   fixed manager process/argv/cgroup at entry when it actually runs. Stage's
   bounded process lifetime ends before the recovery deadline. No GetUnit call
   pins collectible manager objects. Missing properties/nonzero/timeout/signal
   are errors, not inactive state. Existing fixed unit names cause creation refusal.
   Arm/ack/deadline failure occurs before any timer stop or module replacement.
4. Stop ONLY backup/export timers, after journaling each stop intent. Do not
   enable/disable them. Refuse active/failed/unknown services, pending jobs,
   populated cgroups, lock contention, non-null/unknown in-flight state, changed
   listener/daemon/controller, or any unfinished/unknown native job. Failed services
   have no exceptional waiver here. No cancel, reset-failed, service kill/restart.
   Manager queries are fixed unit properties plus bounded typed ListJobs filtered
   to those schedulers. Native proof pins the exact ARM binary, executable,
   MainPID/start and singleton cgroup, and exclusive loopback 5572 listener custody
   before credentials and after every attempted bounded authenticated request,
   including HTTP/oversize/JSON/transport failures, in guaranteed cleanup after
   connection close. Errors are sanitized and no credential values are logged. Jobs are
   bounded at 64, status must be finished, and a second job list must agree.
5. Journal a staged inode intent before EACH apply and undo rename. Fresh targets
   use NOREPLACE. Recheck protected management sources, locks, native idleness,
   services, original units/controller, target identities and preimages throughout.
   A pending APPLY intent is reconciled before undo, including from a fresh disk
   reload. Fresh-target undo renames only its matching owned inode to a fixed
   undo temporary, checks it, then unlinks it. Owned empty directories have durable
   promotion/retirement intents. Never adopt or clean unknown temporaries, foreign
   appearances or damaged preimages. Interrupted journal publication, or loss
   between undo-temp unlink and journal commit, is deliberately unknown and
   retains evidence for review instead of guessing completion.
6. Successful stage writes `staged` and returns `staged_awaiting_manager_collection`.
   Timers remain stopped. The independent command reloads and re-proves original
   custody/quiescence and exact code. Completed staging selects `stage_complete`;
   interrupted staging reconciles pending APPLY and restores original code/allowed
   absences, selecting `restored`. Before scheduling resumes it durably writes
   phase `resuming`, the selected final phase and lease flag, ordered completed
   timers and per-timer intent. No code change/undo is allowed in that transition.
   Only then does it release runtime controller/export flocks; journal serialization
   and management/source/path/inode/config preservation checks remain in force.
7. Resume accepts genuinely active/waiting OR active/running timers, with the exact
   original enabled/active policy; initial staging/drain guards remain strict.
   An immediately triggered old archive backup does not prevent the second timer
   from resuming. Fresh reentry selects the durable phase before runtime flock
   acquisition: resume observes lock-file custody without acquiring busy runtime
   locks or requiring null in-flight, inactive services or native idle/job lists.
   It retains native executable/listener/PID/start and controller-byte checks.
   Completed timers are observed without commands. A start whose acknowledgement
   was lost can be repeated idempotently for its pending intent; it cannot cause
   code undo, restop an already resumed timer, or cancel busy transfers.
8. Repeated `recover-lease` at `stage_complete`, and either recovery entry at
   `restored`, validate retained code/preimages/management/config-byte evidence and
   return a no-op BEFORE timer commands. No old native-idle/custody/credential/RC
   call is required for those completed no-ops. Later operator pause or enable
   policy is preserved. Unknown/foreign code or changed controller bytes still
   refuse; no external files are adopted and no history is removed.
9. A timer merely existing, caller return, or an exited/missing collectible service
   is NOT success. Collect the private journal's final phase AND actual timer
   states via separately authorized bounded collection. A timer failure/unknown
   observation retains `resuming` and evidence; it does not mark completion or
   restart code restoration. Manager owns transient cleanup; no broad unit deletion,
   retry daemon, indefinite lease or busy-work cancellation is introduced.

For an explicit guarded rollback after a completed stage, the fixed manual entry
also requires a bounded manager service and performs fresh-disk custody/drain
checks. This is deliberately distinct from repeated lease recovery: after checks
it captures CURRENT operator enabled/active timer policy and journals `restoring`
before any timer stop. Crash reentry retains that policy; after code undo it resumes
that policy. Busy work must finish naturally before this separate transition can
start. If invoked during `resuming`, it only finishes that existing transition;
a later deliberate manual call is needed to request rollback from `stage_complete`:

```sh
/usr/bin/systemd-run --unit=cloudstick-normal-r1-manual-recovery --collect --wait --property=Type=exec --property=RuntimeMaxSec=120s --property=TimeoutStopSec=5s /usr/bin/python3 -I -B -S /var/backups/cloudstick/normal-install-r1/activate.py recover
```

An operator must not bypass a failed guard by deleting journals, altering pins,
changing ownership, disabling host checks, restarting native work, or forcing a
rename. Authentication and all physical privilege/operation gates remain separate.

## Laptop validation for this correction

Final focused command:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tools/rclone-lite/normal-install -p test_activate.py -v
```

**61 tests passed**, 24.072s. Log: `/tmp/normal-correction2-tests.log`.
The prior correction1 evidence remains **51 tests**, 18.391s, in
`/tmp/normal-correction1-tests.log`; the first correction2 run passed 59 tests
before two additional production-boundary checks were added.
Syntax compilation and whitespace/diff checks passed. Exact runtime/release/archive
verification: `/tmp/normal-correction2-integrity.log`. The archive manifest is the
existing canonical JSON serialization, while the sidecar release file uses its
existing formatting; an initial validation assertion incorrectly compared their
raw formatting, then was corrected to the existing canonical archive contract.
No artifact change was required. All 22 current runtime sources match unchanged
pins; all 23 archive members and its exact SHA-256 remain unchanged. No
connector suite was repeated; no runtime application source was changed.

Tests execute the actual production Transaction.prepare/stage/recover methods
with temporary disk roots and controlled manager/native/lock boundaries. They
cover before/after apply and undo rename crashes, existing and absent targets,
direct recovery from pending APPLY after reload, timer-stop bookkeeping loss,
caller loss, directory promotion/retirement, foreign same-byte inodes/appearance,
unknown temporaries, damaged/foreign preimages, incomplete/unsafe journal paths,
recovery scheduling failures before replacement, exact scheduling restoration
and failures, retained controller/cutoff/index/archive/maps/skeleton sentinels,
allowlist-only outputs and unavailable enable. Real Manager and Native methods
are separately exercised with controlled property/HTTP boundaries for typed
queries, fixed commands, command failures, deadlines/command pins/hooks, pending
jobs/services, job changes, post-response custody, forbidden RC methods and no
credential reads before custody. Actual temporary-file flock contention and
Linux NOREPLACE refusal are also exercised, including the controller lock adapter.

New regression coverage exercises immediate active/running restoration of both
timers, partial resume with fresh journal reload and no stop/code/idle operations,
post-start acknowledgement loss, completed operator-pause replay, deliberate
journaled manual rollback with current policy, incomplete/unknown restoration,
real lock release during busy resume, real preserved-config checks without RC,
and guaranteed post-close custody on success, HTTP, oversize, JSON, transport,
close failure and custody failure. Original 51 tests retain their crash,
NOREPLACE, foreign-inode, preservation, locks and manager-refusal meaning.

These tests do not run systemd, contact RC or a provider, read real configuration,
prove the physical target's ancestry or verify manager recovery delivery/liveness.
Filesystem test ownership uses the laptop test account; production hardcodes
root ownership. Fake manager/native results prove orchestration/refusal ordering,
not native or service acceptance. Root-private management source pin enforcement
and manager process/cgroup checks still require parent source review and eventual
separately authorized physical evidence. No deployment or normal-folder acceptance
is claimed. Any newly found frozen runtime blocker stops without another app fix;
prior correction and metadata counters remain spent.
