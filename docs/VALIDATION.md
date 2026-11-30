# Validation and inherited evidence

## Evidence boundary

The repository separation is a source/document organization task only. It changes
no installed software or device state. Imported application bytes are recorded
in [SOURCE-SNAPSHOT.json](SOURCE-SNAPSHOT.json). Original Git history and full
historical records remain in the source project; private packets remain private.

| Evidence | Result and limitation |
| --- | --- |
| Earlier actual Pi USB/capture/backup baseline | Synthetic writable USB captures, publication and verified Drive copies were demonstrated earlier; not scanner acceptance or proof of later fresh captures. |
| Ordinary Current candidate | Focused source/local-native tests passed in the old workspace. Preserve those receipts; do not rerun unchanged suites solely because the repo moved. No production normal-folder deployment. |
| N1 stopped-application update | Preparation refusal due to omitted protected gadget unit; no shutdown or installation. |
| N2 pre-shutdown gates | Capture metadata and archive/native drain passed; protected check reported 178 matching verification records and no pending archive work. |
| N2 shutdown | Expected `inactive` guard refused the native service's stopped `failed`/143 state; no runtime copy. Exact guard mismatch is known; it does not demonstrate RAM failure. |
| N2 early-abort recovery | Original services/timers resumed; protected identity/history checks passed and later scheduled backup/export runs exited zero. |
| N2 closing capture gate | `MAINTENANCE_READINESS_REFUSED`, exit 2; exact predicate unknown. Fresh post-recovery capture verification remains unqualified. |
| Local SSH/SFTP | Connection checks passed. No remote internet route or folder-layout acceptance follows. |

## Counters and frozen candidate

The reviewed runtime candidate archive retained outside Git has SHA-256
`ce30c3c7a70bd897beb3b78ec9cafff5b8b0a31089efd44ed03a06d14f919c25`.
It contains 18 Python modules, two templates and a manifest. It is not an
installer or release. Normal-folder product source correction cycles used: 2.
R1/R2, N1/N2 and older exhausted approaches remain spent.

No physical acceptance, new CI, release or renewed test budget is asserted by
this new repository. Source separation validation is recorded separately below.

## Source separation checks — November 30, 2026

- All 164 imported files match both the snapshot manifest and the original working
  copy byte for byte, including the uncommitted candidate.
- All 115 Python files compile for syntax without running application code.
- All imported paths are staged; no symlinks, old website directories, runtime
  databases, production configuration, downloaded binaries or payloads were copied.
- A bounded secret-pattern scan found no key/token signatures. Content review
  separately distinguishes synthetic test values from real configuration.
- The original full Git status and tracked diff still match the saved pre-copy
  records. No old-project edits were made by this separation.
- Staged whitespace review reports one inherited final blank line in
  `pi/cloudstick_service.py`; it is preserved to keep imported application hashes.

These are laptop source checks, not physical or release acceptance.

Independent read-only review accepted the private source snapshot with no concrete
publication blocker: hashes, syntax, shared imports and excluded website paths
were verified; apparent credential literals were synthetic values, placeholders
or configuration-handling logic. Actual reviewer header: `gpt-6.1-sol`, medium,
read-only sandbox, approvals never. It performed no network or device operation.
Private repository visibility is checked separately after creation.

## Source-review baseline — November 30, 2026

Baseline ID: `CS-LITE-SOURCE-REVIEW-BASELINE-20261130`.
Reviewed commit: `15eee7bd530a344f02cc0d24a789d55691197b36`.
Reviewed Git tree: `995e8501238e74ce9668358724302804dc95fe9c`.
Later CodeRabbit configuration and documentation changes are outside this pinned
snapshot. The baseline records the source as reviewed; it is not a known-good
runtime, release qualification or physical recovery result.

CodeRabbit Agent reported end-to-end reads of all **172 tracked text files**
(30,160 lines) and visual inspection of the **one PNG**, across the initial review
and two coverage continuations. All **173 tracked paths** are accounted for,
including 163 under `pi/` and `tools/`. The coordinator independently reconciled
every reported path and line count against the pinned Git tree. That reconciliation
verifies the coverage inventory, not the external agent's reasoning or the
correctness of its findings. The first continuation's incomplete and clipped
coverage record is retained; the final completion delta resolves its unread ranges.

The external review reported **14 distinct findings requiring validation**:

| ID | Component / applicability | Reported issue |
| --- | --- | --- |
| SR-01 | Capture source | A long retained basename can abort the scan and repeatedly skip later files. |
| SR-02 | Uninstalled normal-folder candidate | A stale complete inventory can remain eligible after capture stops observing. |
| SR-03 | Capture source | Rejected or partial retained copies can consume storage without committed catalog rows. |
| SR-04 | Desktop/native backup source | An account-switch race can attribute the old destination's status to the new selection. |
| SR-05 | Uninstalled normal-folder candidate | Interrupted retirement can leave subsequent cycles blocked. |
| SR-06 | Archive verification; conditional | Download verification can match a corrupted local publication without proving the original capture digest. |
| SR-07 | Archive destination; conditional | Verification history may survive replacement of the actual Drive child folder under the same path. |
| SR-08 | Historical Setup | An OAuth child without a completion deadline can leave Setup busy indefinitely. |
| SR-09 | Historical clock test | Its imported clock-recovery dependency is absent from this source snapshot. |
| SR-10 | Historical retained producer; conditional | Chunk transport does not itself establish the committed whole-file digest or handle every short-read case. |
| SR-11 | Historical remote command agent; conditional | A command can be repeated after result delivery fails and the server redelivers its ID. |
| SR-12 | Historical folder installer draft | Removing the active transaction marker before timer enablement leaves a crash-recovery gap. |
| SR-13 | Historical normal staging installer | A durable temporary journal file can be rejected by recovery after an interrupted save. |
| SR-14 | Pi installer tests; invocation-dependent | Direct execution starts the test runner before later suites are defined, omitting those suites. |

These are attributed review findings, not independently reproduced failures or
claims about the installed Pi. Their applicability and existing protections need
scoped verification before any fix. Full reports, coverage records and task receipts
remain in the owner's private coordinator evidence; no raw task transcript,
credentials or device evidence is included here. Redundant batch review PRs #3
and #4 were closed without merging, and their scheduled follow-ups were removed.

The review ran no tests or application code and performed no Pi/Google operations
or application edits. Main remained at the reviewed commit at completion. The
exact N2 `MAINTENANCE_READINESS_REFUSED` predicate remains unknown; complete fresh
post-recovery capture acceptance is still unproven. Normal-folder mode remains
Off. All inherited correction and physical attempt counters remain spent.

Use this pinned baseline and its finding IDs to assess later scoped changes.
Validate a finding against the relevant source and existing tests before proposing
a fix; any newly authorized change needs its own relevant validation. This record
grants no implementation, publication, hardware-test or deployment authorization.

## M1 capture repair cycle — local checks pass; review not accepted

The owner approved `CS-LITE-CAPTURE-RELIABILITY-M1` revision 1 for one laptop-only
implementation/validation/review cycle on top of
`1e00f7aa99ecbb3e03714d4fdc4ffd11eb57ba1c`. Work is isolated on
`rtariq2015/capture-reliability-m1`; no application changes were published or
installed. The source snapshot manifest above remains the original import record.

Two new synthetic tests first reproduced SR-01 (an oversized decorated filename
aborts capture) and SR-03 (a rejected copy remains uncommitted on disk). The local
candidate adds a bounded fallback for new oversized locators and guarded cleanup
of attempt-owned copies. Ordinary retained names and original catalog metadata
are preserved; existing retained files and rows are not migrated.

After implementation, the approved commands passed: **44** tests in
`test_service`, `test_progress`, `test_inventory_catalog`, and **16** in
`test_export_committed`, for **60** total, including **14 new regression cases**.
These use synthetic temporary files/databases and mocked integrations. A local
pass does not prove Pi capture, cloud transfer or scanner acceptance.

The single CodeRabbit diff review returned **NEEDS_CHANGES**. Coordinator source
inspection agrees that the patch does not establish these required guarantees:

1. A filename can be replaced between cleanup's identity check and unlink, so the
   replacement can be removed. Pinning the parent alone does not close this window.
2. A hardlink added during verification can receive a mode change before the
   subsequent identity/link-count refusal.
3. The broad file-local error handler can continue after a retained-destination
   failure instead of stopping for a shared-storage problem.

The new tests cover earlier identity replacement and copy callback failures, not
these specific windows. The review findings were checked statically against the
patch, not dynamically reproduced after review. **M1 is not accepted for
publication or deployment.** The local patch is retained for reassessment; no
automatic rollback or second correction cycle was performed. The one authorized
M1 cycle is used. All older source/physical attempt counts remain spent.

No Pi/SSH, Google/Drive, image, service, network, credential, billing or deployment
operation occurred. Normal-folder mode remains Off, and the N2 closing capture
predicate remains unresolved. Any further implementation requires a separately
bounded correction decision; this result grants no follow-on authorization.

## M1-R2 safety correction — laptop validation

The owner approved `CS-LITE-CAPTURE-RELIABILITY-M1-R2` revision 1 as one additional
bounded cycle on the retained M1 candidate. A later explicit owner instruction
authorizes publishing the sanitized topic PR, updating repository status and
obtaining CodeRabbit review of its actual head. No merge or deployment is granted.
The first M1 patch, test evidence and rejected review remain preserved separately.

Before correction, three deterministic synthetic regressions reproduced the M1
replacement-at-unlink failure, hardlink mode change and continuation after a
retained-parent disappearance. The correction changes only the existing copy
lifecycle and error provenance:

- A new retained copy uses Linux `O_TMPFILE` in the destination filesystem. It has
  no pathname during copying and digest verification. Rejection closes the owned
  anonymous descriptor; there is no check-then-unlink operation or orphan sweep.
- Capture read-only permissions are established before the descriptor is exposed
  to callbacks. No later mode change can alter a hardlink introduced during hashing.
  An unexpected alias prevents publication and is preserved for review.
- Verified data is linked to its final locator without replacement, then the
  directory is synced. A collision preserves the existing destination. Any named
  or uncertain publication/commit is retained, not automatically deleted.
- Only failures tagged at actual source open/stat/read operations can continue as
  file-local. Callback, retained-parent, destination write/flush/fsync, publication
  and database failures stop. Inventory does not certify the failed scan as complete.

The same approved commands passed **49** tests in `test_service`, `test_progress`
and `test_inventory_catalog`, plus **16** in `test_export_committed`: **65 total**.
These include long multibyte names, original metadata/history preservation,
genuine mid-copy source failure, callback-error provenance, collisions, rejected
copies, unexpected aliases, changed parents, uncertain commits and lack of
anonymous-file support. The last case fails closed without a named-file fallback.
Source, tests and this validation record are the scoped PR contents; the actual
current-head CodeRabbit review/checks are recorded on that PR, not asserted here
by the test count. No remote CI or hardware pass is implied.

Compatibility is deliberately bounded: Linux `O_TMPFILE`, same-filesystem
descriptor-based hard linking through `/proc/self/fd`, and directory syncing
must be supported. The unprivileged synthetic laptop capability check passed.
No Pi filesystem/kernel capability was collected or changed. The file lifecycle
uses the Linux [documented anonymous-file publication method](https://man7.org/linux/man-pages/man2/open.2.html).
Unsupported storage is refused; enabling or deploying this candidate remains a
separate decision.

This is the second capture implementation/test/review cycle. No automatic third
cycle, normal-folder activation, installer work or live operation is authorized.
The source-review baseline and its original findings remain historical evidence;
this candidate does not explain the original N2 predicate or prove present device
capture, downloaded backup integrity or scanner acceptance.

## M1-R3 capture hold — explicit third-cycle extension

The owner explicitly approved `CS-LITE-CAPTURE-RELIABILITY-M1-R3` revision 1 after
M1-R2 stopped at its second-cycle limit. The spent cycles remain recorded.
M1-R2 head `7b04cca8a576d83c3ad59ece7c1b8984ea99a9aa` received a completed CodeRabbit
review with two actionable findings: a repeated publication/catalog-failure
storage-growth blocker and the retained-alias documentation qualification.
A successful review check meant completion, not approval. That historical result
is preserved on [PR #5](https://github.com/rtariq2015/cloudstick-lite/pull/5).

Before correction, a synthetic regression at that head produced three full-size
unreferenced payloads after three failed INSERT attempts. M1-R3 adds a single
persistent control file beside the existing database. Its one-byte state contains
no payload names or credentials. An exclusive advisory lock spans the scan;
regular-file, link-count, pinned-directory and inode checks reject unexpected
identity. The hold is synced before payload linking; only a confirmed catalog
commit permits clearing it through the pinned descriptor. No control pathname or
uncertain payload is unlinked. A held, malformed or uncertain state refuses
capture before remount/copy. Failed scans record incomplete inventory.

The same approved commands passed **63** tests in `test_service`, `test_progress`
and `test_inventory_catalog`, plus **16** in `test_export_committed`: **79 total**.
The 14 additional tests cover repeated INSERT failure; commit failure before and
after actual commit; newly constructed service contexts with a persisted hold;
uncertain publication; hold creation/write/file-sync/directory-sync failures;
failed clearing; replaced, aliased and symlinked controls; lock contention; and
successful clearing without unlinking the control inode. Existing history,
long-name, source-failure, rejection and copy-custody tests continue to pass.

The hold intentionally trades automatic capture availability for preservation
when catalog publication is uncertain. It does not recover or adopt earlier
unreferenced copies. A confirmed commit followed by clearing trouble preserves
the catalog and payload; reasserting the hold is best effort if storage itself
refuses writes. Tests do not prove power-loss durability or hostile privileged
filesystem mutation. Recovery needs a separately scoped identity/catalog/payload
review; no live recovery commands are authorized or advertised here.

The scoped PR carries these source/test/docs changes. Actual current-head review
and any remote workflow outcome are recorded on the PR, not inferred from these
local passes. This is the one explicitly extended third cycle; no automatic
fourth correction cycle follows. No Pi/SSH, Google/cloud, service, USB, network,
image, credential, installer, merge or deployment action occurred. Pi filesystem
compatibility, the original N2 predicate and complete physical acceptance remain
unverified. Normal-folder mode stays Off.

## M1-R4 transaction cleanup — explicit fourth-cycle extension

The owner approved `CS-LITE-CAPTURE-RELIABILITY-M1-R4` revision 1 for one bounded
correction/test/review cycle after M1-R3's source-only browser review returned
**NEEDS_CHANGES**. That review checked supplied public excerpts at
`0ecf0e92a8e810dabe306964a2680b9f58bdba9b`; it was not a CodeRabbit check, an
entire-project audit or physical acceptance. It supported the hold's publication
bound and custody/ordering properties but found one transaction-lifetime defect.

The coordinator reproduced the defect using the actual extracted scan and a
temporary file-backed WAL database: a successful INSERT followed by commit
refusal left `in_transaction` true, the hold at H and one retained payload. A
second connection failed with `database is locked`, including after a held poll.
Fixture rollback released the lock. The old in-memory before-commit test supplied
that rollback itself, obscuring the production omission.

M1-R4 adds only failure cleanup around catalog publication: rollback the capture
thread's transaction; if rollback refuses or leaves it active, close that thread's
connection. The original catalog error still propagates when cleanup succeeds.
No hold clearing, payload deletion/adoption, schema migration or automatic
recovery is introduced. An already committed row is preserved. If rollback and
close both refuse, cleanup reports uncertainty while the hold remains; tests do
not imply storage or OS cleanup can always be forced. A closed capture connection
is not reused while held; operator recovery remains separately scoped.

The added file-backed two-connection regression first failed against the M1-R3
source with `database is locked`, without any fixture rollback before the writer
assertion. After correction, the approved commands passed **67** tests in
`test_service`, `test_progress` and `test_inventory_catalog`, plus **16** in
`test_export_committed`: **83 total**. Four new regressions cover failure before
commit, failure after actual commit, uncertain INSERT, and rollback refusal with
capture-connection closing. Each proves that the second writer can commit while
the payload and H remain and later contexts make no copy. The after-commit case
also checks the catalog row remains. Prior commit-failure assertions now verify
service cleanup directly. No other source/test suites were rerun merely for the
repository move.

The source/test/docs candidate is carried by the same topic PR. Its actual head
review and workflow evidence are recorded on that PR; these local results do not
assert independent review or remote CI success. All four capture correction
cycles remain spent; no automatic fifth cycle, merge, release or installation is
authorized. No Pi/SSH, real payload, Google/cloud, service, USB, network, image,
credential or deployment operation occurred. Normal-folder mode remains Off.
Pi compatibility, power-loss behavior and the original N2 closing-capture refusal
remain unqualified.

## M1-R5 snapshot size guard — explicit fifth capture-cycle extension

The owner approved `CS-LITE-CAPTURE-RELIABILITY-M1-R5` revision 1 for the single
reproduced size-consistency gap at `83fd975ad63d83a9eeabc3747547ad3aad2d6b18`.
This fifth capture cycle does not revive the older exhausted R5 physical/fixture
approaches. All inherited counters and the first four capture cycles stay spent.

The preceding CodeRabbit review completed at that exact head and posted five
comments; its successful check recorded completion, not acceptance. The R4
transaction-release target passed its two-connection cases. A separate actual-scan
probe reproduced a catalog size of 15 for a 21-byte retained payload when the
source grew before hashing/copying and later returned to its original size/mtime.
The retained checksum matched its bytes; size metadata was inconsistent.

M1-R5 adds one comparison of the verified owned descriptor's size with the initial
source stat before publication. It uses the existing change-detection branch to
close the rejected anonymous copy, mark inventory incomplete and retry later.
No new payload naming, publication state, recovery, cache API or framework exists.
The new regression first failed on M1-R4 because the inconsistent file was
cataloged. With the guard, only the later stable file is initially retained,
the hold remains clear after that successful capture, and the original source
later captures with the correct bytes, size and checksum. This uses synthetic
files and restored synthetic timestamps only.

The approved commands passed **68** tests in `test_service`, `test_progress` and
`test_inventory_catalog`, plus **16** in `test_export_committed`: **84 total**.
The associated PR records its actual-head independent review; these local counts
do not assert an external-review or remote-workflow pass.

Other R4 comments were classified without expanding this correction: the direct
hold-helper first-use race requires concurrent ungated callers, while the sole
production scan call is inside `backup_iteration` and `desktop_mode.backup_cycle`
with its exclusive cross-process backup lock. CodeRabbit subsequently withdrew
that finding as a current-path blocker in its PR clarification; no general
concurrent-helper contract is claimed. The cached closed connection
concerns a future in-process recovery that clears H; current held scans cannot
reuse it, and recovery remains separately scoped. Primary-error reporting after
uncertain publication and specificity of the older repeat-INSERT assertion are
smaller deferred items. Payload/H preservation and actual 83/84 local passes are
not converted into claims about those deferred guarantees.

One bounded external review uses the available included CodeRabbit allowance or
the already owner-selected ChatGPT browser when that allowance is unavailable;
there is no duplicate review, new tool installation or paid continuation. All five
capture correction cycles are used. No automatic sixth cycle, merge or Pi update
follows. No Pi/SSH, real payload, Google/cloud, service, USB, network, image,
credential, installer, release or deployment operation occurred. Normal-folder
mode remains Off; Pi compatibility, power-loss behavior and the unresolved N2
closing-capture gate still need separately scoped evidence and authorization.

## Later single-file capture evidence — November 30, 2026

This checkpoint supplements the historical records above. It does not rewrite
N2 recovery, source-test results or a refused physical test into a pass. The
installed original capture engine was used; merged M1 fixes remain uninstalled.

| Observation | Result | Boundary |
| --- | --- | --- |
| Coordinated capture metadata check | The unchanged readiness predicate passed under the existing producer-cycle lock. | Current metadata only, not original N2 cause or retained-byte acceptance. |
| First three local qualification windows | Stopped before any USB fixture write. | Their windows remain spent; diagnostic refusals are not product acceptance. |
| Fourth qualification window: one synthetic host write | 4,096-byte write/readback matched the independent original SHA-256. | One new synthetic file only; no cloud test or installation. |
| Fourth window: first-version criterion | Refused at the catalog comparison, before retained bytes were read. | The requirement for a matching first version remains failed. |
| Follow-up catalog metadata | Version 1 recorded size 0; version 2 recorded size 4,096 and the expected SHA. | Catalog metadata alone did not establish retained contents. |
| Independent retained version-2 read | Actual 4,096 bytes/SHA matched the original fixture and catalog; SSH exited 0 and disconnected. | One existing later snapshot only, not first-version or whole-engine acceptance. |
| Independent retained version-1 inspection | Actual empty bytes matched its catalog size/SHA; SSH exited 0 and disconnected. | Confirms an empty retained snapshot; does not explain why that view qualified first. |

The synthetic original SHA-256 was
`3520e1784c73ab3afff7e538e9e9308682cfc954de0d60c1ae00b4438ca1aa76`.
Only the allowlisted synthetic retained versions were opened by those inspections.
No payload, live configuration, credentials, host details or raw transcript is
included here. The follow-up reads made no new USB write or setting change.

An offline extraction of the pinned installed scan, using actual local copy/hash,
inventory and SQLite functions with controlled observation timing and a no-op
remount, confirmed four ordinary-folder cases: quiet empty then full creates two
versions; initially full creates a full first version; a legitimate empty file is
retained; hidden full then rename creates a full first version. This did **not**
reproduce USB/FAT/cache behavior or identify the physical root cause.

The source uses unchanged size/mtime over a monotonic quiet interval as snapshot
eligibility. The owner accepted observed-version retention with distinct snapshot,
cloud verification and completed-save claims. A completed-save claim still needs
a separately qualified writer-completion and reader-visibility boundary. No status
implementation, source correction, installation or physical retest follows from
this contract decision.

Qualification windows used: **4**, with **1** synthetic host write. M1 correction
cycles used: **5**; normal-folder cycles used: **2**. Older exhausted approaches and
all prior receipts remain preserved. No new budget, full recovery, cloud/folder
acceptance, scanner qualification or release is asserted by this documentation.

## STATUS-M2 — local status evidence checks

This is a new owner-approved local reporting feature, separate from the spent
capture-correction and physical-test scopes. It does not change capture readiness,
retention, publication, transfer algorithms, native control actions or credentials.

Command from the isolated candidate root:

```sh
python3 -B -m unittest discover -s tools/rclone-lite/desktop-transfer -p test_backup_controls.py -v
```

Result: **21 tests passed** — 13 existing controls tests and eight new semantic tests:

- A verified cloud batch cannot confirm local snapshot bytes or host save completion,
  including when unsupported extra status fields claim success.
- Raw `verified` and `up_to_date` results remain unconfirmed for the selected
  account because the producer supplies no qualified account binding.
- The previous account's recorded success remains masked after selection changes.
- Missing, unknown and malformed outcomes cannot produce verified status.
- Evidence projection and rendering collect no additional data or processes and
  do not expose arbitrary private diagnostic fields in the new output.
- The actual status-response path projects the filtered result and performs only
  its existing mocked last-status read.
- A late prior-account success cannot be attributed by timestamp or arbitrary
  destination fields.
- Null, numeric, list and object timestamps return a safe status through the helper.

A targeted new test initially failed before the new pure projection function
existed, then passed with the implementation. This is feature test evidence, not
another physical capture failure. The resulting suite and synthetic text previews
exercise local Python functions only. No actual Zenity window, privileged library,
configuration, Pi, Rclone daemon or cloud operation was accessed. The unchanged
capture/export suites were not rerun; their 84-test evidence remains historical.

This status view does not inspect retained payloads or receive a qualified save
completion signal, so its local-integrity and host-completion claims remain
conservative. Refresh reads a recorded result with its original timestamp. No
new logging service, status listener or observation loop was introduced. The
helper's legacy response fields and On/Off/account/Browser behavior are retained.

The initial 19-test candidate was published in PR #7. CodeRabbit Agent review
found the missing account binding and malformed timestamp exception; two new
regressions reproduced them before correction. The single permitted M2 correction
cycle now passes all 21 tests. This supplied-diff Agent consultation is distinct
from GitHub bot review, which was rate-limited and did not complete.

The source candidate is not installed or physically qualified. Its publication,
review and any owner-approved merge are tracked by the
[STATUS-M2 milestone](https://github.com/rtariq2015/cloudstick-lite/milestone/1).
Q4 remains failed on the first-version requirement; later version-2 byte evidence
is unchanged. All previous correction/qualification counts and N2 recovery limits
remain preserved. This feature grants no additional physical or cloud test budget.

## STATUS-M2 merge and handoff-plan checkpoint

The owner approved PR #7 head `b862068`; it merged as `5916150`. Pullfrog with
`deepseek-v4-pro` reviewed all eight changed files and both commits, reported
[no new issues](https://github.com/rtariq2015/cloudstick-lite/pull/7#pullrequestreview-6122315456),
and completed the exact-head GitHub check successfully. That was a `COMMENTED`
review, not a formal approval. The reviewer did not run project tests. The 21-test
local result above remains the test evidence. CodeRabbit GitHub review did not
complete; its earlier Agent consultation is distinct.

The reviewed code, README/status/validation and progress image were verified on
GitHub main after merge. This records source delivery only; no Pi installation,
new device observation or physical acceptance resulted from the merge.

The [handoff proposal](../roadmap.md#proposed-capture-handoff-checkpoint) is a
planning checkpoint based on those existing facts. It defines separate host
completion, exclusive reader visibility and retained-byte checks. No live command
sheet, new fixture, test run or device window is approved or claimed. Document
link/diff/privacy checks are documentation checks only. Q4, N2 and every spent
correction/qualification budget remain unchanged.
