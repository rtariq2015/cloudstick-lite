# Current project status

## STATUS-M2 — merged, not installed

[GitHub milestone: STATUS-M2](https://github.com/rtariq2015/cloudstick-lite/milestone/1)
is closed for source delivery. The owner approved
this limited local feature and its documentation/PR publication separately from
all prior capture corrections and physical tests.

The existing desktop controls now distinguish local snapshot integrity (**not
checked by this view**), the **last recorded cloud result**, and host save
completion (**unknown**). The helper preserves its existing status fields and
adds a conservative evidence object after status filtering. The current producer
has no qualified account binding, so recorded success remains **unconfirmed for
the selected account**, even with a newer timestamp. Malformed timestamps fall
back safely. CodeRabbit Agent review identified both cases; the one permitted
M2 correction cycle addressed them. CodeRabbit GitHub review was rate-limited.
Pullfrog then reviewed all eight changed files at `b862068`, reported **no new
issues**, and completed its GitHub check successfully. Its review was a comment,
not a formal approval. The owner approved [PR #7](https://github.com/rtariq2015/cloudstick-lite/pull/7),
which merged as `5916150`; the reviewed code/docs/image were verified on main.
Refresh reloads recorded status; it performs no new capture
or cloud verification. No new data collector, daemon or completion signal exists.

All **21** focused controls tests passed: 13 existing control tests and eight new
semantic cases. Tests use mocks and synthetic inputs only; no actual privileged
helper, GUI, native Rclone, Pi or cloud action was run. Capture, publication,
transfer/controller actions, authentication, configuration and source paths are
unchanged. The prior 84 capture/export tests were not rerun for this status-only
change. [Validation](VALIDATION.md#status-m2--local-status-evidence-checks) records
coverage and limits.

The merged source is **not installed or physically qualified**. Its merge grants
no device-operation or deployment authorization. M1 corrections remain five;
normal-folder corrections two; qualification windows four with one synthetic
host write. STATUS-M2 has its own approved local feature cycle and does not reset
or reopen those budgets. The failed first-version test and later matching version
remain distinct evidence. The next capture checkpoint predates this local status
implementation and retains its original physical limits.

## Next checkpoint — capture handoff proposal only

The [roadmap proposal](../roadmap.md#proposed-capture-handoff-checkpoint) defines
the next decision and acceptance conditions using existing evidence. No new
capture code, quiet-window adjustment, test window or Pi action was performed.

A controlled synthetic save plus Safe Eject is the proposed baseline for a
future qualification package. Host completion and exclusive device-side reader
visibility must be established separately; Safe Eject alone is not byte proof.
The exact existing acquisition route, commands, resources, recovery and attempt
limits must be reviewed and explicitly approved before any live execution.

Automatic capture while the host remains attached still retains observed
versions, including empty/intermediate states. Its arbitrary application save
completion remains unknown. A successful future handoff test would qualify only
that workflow; it would neither pass historical Q4 nor prove no-eject/scanner
behavior or complete N2 recovery. Normal-folder mode remains uninstalled and Off.

## Current capture checkpoint — November 30, 2026

The owner merged [PR #5](https://github.com/rtariq2015/cloudstick-lite/pull/5).
Its capture improvements passed 84 local tests, but remain **uninstalled** on the
Pi. They retain the existing quiet-window readiness rule and are not a claimed
fix for the empty first observation below. Earlier M1 review/cycle sections are
historical checkpoints, not the current merge state.

A later, separately approved synthetic USB save/readback matched the original
4,096 bytes. The test stopped because its first captured version did not match
that complete fixture. Follow-up bounded reads established:

- Retained version 1 is actually empty and agrees with its catalog size/SHA.
- Retained version 2 matches the original 4,096 bytes and SHA-256.
- The original first-version test remains **failed**. Why the device saw an empty
  first view is unknown; no generic USB/FAT/cache root cause was established.

The owner accepted automatic observed-version retention, including intermediate
and legitimate empty versions, with separate meanings for a checked snapshot,
verified cloud copy and confirmed application save completion. This is a design
decision; the later STATUS-M2 local reporting candidate is described above and
is not installed. Completion stays unknown without a qualified handoff. The decision
neither changes the failed test retrospectively nor proves scanner/no-eject safety.

**Capture-checkpoint focus:** prepare the bounded local status/diagnostic scope
subsequently implemented as the local candidate above. Fresh cloud qualification and ordinary Files/History organization
remain separate later work. Normal-folder mode is not installed and remains Off.
Backup was last confirmed Off during the synthetic test; no fresh flag check is
asserted by this documentation update.

All four qualification windows and the five M1 capture-correction cycles remain
spent; normal-folder cycles remain two. Subsequent metadata/retained inspections
made no new USB write or setting change. Original N2 recovery evidence remains
historical and incomplete; this single later case is not complete physical
recovery or product acceptance. Detailed, sanitized follow-up evidence is in
[Validation](VALIDATION.md#later-single-file-capture-evidence--november-30-2026).
Private commands, credentials, payloads and raw receipts remain outside Git.

## Separation checkpoint — November 30, 2026

This repository is independent of the old hosted website. It carries the existing
Lite/capture source and the local normal-folder candidate without application
edits. The original repository, PR and private physical evidence remain preserved.

The installed Pi still uses its original software. The normal-folder candidate
was **never copied into the installed application** during the latest N1/N2
windows. Moving repositories performs no Pi, USB, network, account or service work.

## Source-review checkpoint — November 30, 2026

The [source-review baseline](VALIDATION.md#source-review-baseline--november-30-2026)
pins commit `15eee7bd530a344f02cc0d24a789d55691197b36`. CodeRabbit Agent reports full
reads of 172 text files plus PNG inspection; the coordinator reconciled all 173
paths and line counts. Its 14 findings are recorded as unvalidated source-review
items, with applicability separated from installed-device evidence. Duplicate
batch review PRs #3/#4 are closed and their follow-ups removed. No application
fixes, tests or live operations followed from this review. This source baseline
does not resolve the N2 physical recovery evidence gap below.

## M1-R5 snapshot size guard — local checks passed, review required

The owner approved a fifth capture-correction cycle limited to the reproduced
catalog-size mismatch. The verified anonymous payload must now match the initial
source size as well as its digest and the final source metadata before publication.
A mismatch uses the existing rejection/incomplete/retry path; no new lifecycle or
recovery mechanism was added.

The new synthetic grow/copy/restore-metadata regression failed on M1-R4 and passes
with the guard. All **84** local tests passed: 68 service/helper/catalog and 16
exporter tests. The test also proves later-file progress, no rejected named copy,
and correct size/checksum when the source becomes genuinely stable. The PR records
actual-head review separately. Smaller diagnostic/test-review items and conditional
in-process recovery/concurrent-helper concerns remain explicitly deferred. No
sixth cycle, merge or Pi installation is authorized. Normal-folder mode stays Off.

## M1-R4 transaction cleanup — target fixed, further size-check gap found

The owner explicitly approved one fourth capture-correction cycle for the sole
remaining M1-R3 browser-review blocker. The persistent hold prevented repeated
copies, but an unclosed capture transaction could retain the SQLite writer lock.
A file-backed two-connection regression reproduced the lock on M1-R3 without a
fixture rollback. The previous 79 passing tests did not cover that guarantee.

Failed catalog publication now rolls back only the capture thread's transaction.
If rollback refuses or leaves a transaction active, cleanup closes that thread's
connection. It preserves the hold, uncertain payload and any already committed
row. Other catalog writers can proceed after successful cleanup. If both cleanup
operations refuse, the error reports uncertainty; it does not claim recovery.

All **83** agreed laptop tests passed: 67 service/helper/catalog tests and 16
exporter tests. Four new two-connection regressions cover commit failure before
and after commit, uncertain INSERT and rollback refusal with connection closing.
The existing commit-failure test now relies on service cleanup rather than a
fixture rollback. The associated PR records current-head independent review;
local passes alone do not establish review acceptance. No automatic fifth cycle,
merge or installation follows. Normal-folder mode remains Off.

## M1-R3 capture hold — local checks passed, review blocked

The owner explicitly approved one third capture-correction cycle after the two
previous cycles stopped. M1-R2's actual-head CodeRabbit review completed with two
confirmed findings: repeated catalog failures could publish additional unreferenced
copies, and the reclamation description needed the alias exception below.

The new regression reproduced three unreferenced copies after three failed
inserts on M1-R2. M1-R3 uses one persistent capture hold beside the existing
catalog. It records the hold before publication and clears it only after a
confirmed catalog commit. Uncertain publication or commit keeps capture held
across later polls and process recreation, before remounting or copying again.
The control inode is retained; clearing writes its pinned descriptor rather than
unlinking a pathname. A held or invalid state needs explicit recovery review.
There is no automatic payload deletion, orphan reconciliation or retry reset.

All **79** agreed laptop tests passed: 63 capture/helper/catalog tests and 16
exporter tests. These are synthetic source checks, including new failure and
restart-context regressions. The associated PR records its actual-head CodeRabbit
review; local tests alone do not establish review acceptance. No fourth cycle,
merge, installation or physical acceptance is implied. Normal-folder mode is Off.

## M1-R2 capture correction — local checks passed, review blocked

The separately approved second capture-repair cycle addresses the three M1
review findings in the same four source/test files. Rejected copies remain
unnamed until verification; closing the descriptor reclaims them without
unlinking a pathname only when no unexpected alias exists. Unexpected aliases
are preserved for review. Capture permissions are set before callbacks, and only
identified source read failures may continue. Destination failures stop.

All **65** agreed laptop tests passed, including regressions that first reproduced
the cleanup race, hardlink mode change and destination-error continuation in M1.
The scoped topic PR carries the source, tests and this status; its current-head
CodeRabbit review is the review record and is not inferred from local tests.
The correction requires Linux anonymous temporary-file publication support,
which was exercised on the laptop only. It has not been installed on the Pi.
Both capture-repair cycles are used; no automatic third cycle or merge follows.

## M1 capture repair — first cycle blocked by safety review

The owner-approved single laptop-only M1 cycle reproduced the long-name and
uncommitted-copy issues, prepared a scoped local repair, and passed all 60 agreed
tests. Its one CodeRabbit diff review returned **NEEDS_CHANGES** for cleanup
replacement races, hardlink mode-change ordering, and destination-error
classification. [M1 validation](VALIDATION.md#m1-capture-repair-cycle--local-checks-pass-review-not-accepted)
records the limits. The patch is retained only in its isolated worktree and is
not accepted for publication or installation. The cycle is used; no further
correction, Pi action or normal-folder activation follows automatically.

## Historical N1/N2 physical outcome

- Existing writable USB/capture and scheduled Rclone backup have earlier synthetic
  qualification evidence. These were not scanner acceptance.
- N1 stopped in preparation: the command list omitted the protected USB gadget
  service. Nothing was shut down or installed. The checklist correction was reviewed.
- N2 passed artifact checks, fresh pre-shutdown capture metadata gates and pending
  archive/native-job drain. Protected account/root/runtime checks showed 178
  matching verification records and zero archive backlog.
- N2 intentionally stopped capture and native Rclone. The Rclone unit then had
  no processes but reported `ActiveState=failed`, `Result=exit-code` and status
  `143`. The checklist required `inactive` and exited 2 before file copying.
- Approved early-abort recovery restarted the original capture/Rclone services
  and timers. Protected binding/verification checks passed again. Later scheduled
  backup and export runs exited zero; original application hashes still matched.
- A closing fresh-capture check returned `MAINTENANCE_READINESS_REFUSED`, exit 2.
  Its exact predicate was not retained. **Fresh post-recovery capture verification
  remains unresolved.** Service-active observations do not override that refusal.
- No new runtime, controller/provider configuration, cutoff, retained payload or
  verification-map replacement occurred. Normal-folder mode remained Off.

Do not describe this as a fully qualified product or a completed normal-folder
backup. Current on-device state has not been broadly re-audited since those receipts.

## Historical continuation direction at separation

The owner asked to rethink delivery: pause installations, preserve the existing
design, explain the unresolved capture check and then prepare a single bounded
synthetic end-to-end baseline test. This is a planning direction, not execution
approval. A new privileged probe or physical test needs its exact reviewed scope.

First distinguish a checker refusal from an actual capture failure using the
smallest relevant source/evidence review. Do not run another installer, restart
services, change credentials or reopen internet access as a diagnostic shortcut.

## Inherited limits

- Normal-folder product source: two correction cycles used; no new cycle implied.
- SIMPLE-CURRENT-PI-PILOT-R1/R2: spent; no automatic repetition.
- Stopped-application N1/N2: each spent; no automatic repetition.
- Earlier R5/fixture and Quick Tunnel approaches retain their exhausted limits.
- No authorization resets through a repo, workspace, branch or task rename.

Local SSH/SFTP connection checks succeeded later; they prove connectivity only.
net2ftp was abandoned. Remote browser access remains deferred and unqualified.

## Historical record

[Original PR #19](https://github.com/rtariq2015/cloudstick-backup-hub/pull/19)
retains the migration discussion and sanitized results. Its source head at
separation was `2487fe3b46364a9e2f284720257ecef300d14d89`.
Private execution packets, sealed configurations and transcripts stay outside
this repository; no sensitive evidence was copied into the new Git history.
