# CloudStick Lite roadmap

Work from the core engine outward. This is the current sequence, not permission
to edit code, repeat spent tests, publish or change a device. Use
[Project status](docs/PROJECT-STATUS.md) for actual evidence and
[Validation](docs/VALIDATION.md) for limitations and historical results.

1. **Make engine evidence clear — source complete.** STATUS-M2 merged in
   [PR #7](https://github.com/rtariq2015/cloudstick-lite/pull/7): 21 local controls
   tests and a current-head Pullfrog review/check passed. The view distinguishes
   snapshot integrity, recorded cloud results and unknown save completion. It is
   uninstalled and adds no completion sensor or diagnostic daemon.
2. **Qualify the capture handoff.** Define and review what establishes writer
   completion and final bytes visible to the capture reader. Preserve the failed
   first-version test: its empty first copy and matching later 4 KiB copy do not
   prove strict completed-first-version behavior. No arbitrary wait increase,
   blanket empty suppression or automatic fifth qualification window.
3. **Qualify the chosen runtime and optional cloud path.** Merged M1 fixes have
   not been installed. Any update needs its own reviewed scope and recovery plan;
   it is not a claimed readiness fix. Then separately qualify synthetic capture,
   publication, bound native Rclone upload and independent readback, including
   backup-Off behavior. Preserve history and stop on refusal.
4. **Finish ordinary Files / History organization.** Use the existing protected
   Current source and one-way native Rclone. The candidate is not installed and
   remains Off. Qualify updates, rename/deletion, preserved older versions and real
   resource use on the desktop-enabled 512 MB Pi before enabling real files.
5. **Qualify reliability and recovery.** Bounded combined workload,
   interruption/recovery and authorized unattended/reboot checks. Reuse completed
   evidence. A later synthetic success does not close original N2 recovery gaps.
6. **Package only the proven path.** A simple install/upgrade/repair path needs
   separately approved spare-card/device qualification. Existing installer drafts
   are historical, not a qualified release. No new installer framework.
7. **Qualify the actual scanner separately.** Siemens SOMATOM X.cite with local
   IT permission and synthetic/authorized reports. No scanner software or driver
   changes are part of this roadmap.

Keep the writable USB identity, desktop, Wi-Fi selection, browser and SSH recovery;
retain one capture engine, one native Rclone backup engine, credentials, original
cutoff, versions and verification history. Remote internet administration and all
website/catalog work remain deferred.

All spent budgets carry forward: four local qualification windows, five M1 capture
correction cycles, two normal-folder cycles, R1/R2, N1/N2 and older exhausted
approaches. New development or live work must be scoped explicitly; changing a
repo, branch, task name or acceptance proposal resets none of these counts.

## Proposed capture-handoff checkpoint

This is a bounded planning artifact, not an execution package or approval of a
fifth qualification window. The automatic observed-version design stays in
place. No new capture algorithm, longer wait or empty-file suppression is proposed.

**Proposed baseline:** use a conventional test computer and synthetic fixture;
finish the host save, close the writer, flush and independently read back the
known bytes, then perform Safe Eject. Separately establish exclusive device-side
acquisition through the existing preservation route under new exact approval and verify reader
visibility and retained bytes. This workflow is not yet qualified, and no exact
live commands are authorized by this document. No scanner is involved.

The [Linux Mass Storage Gadget documentation](https://docs.kernel.org/usb/mass-storage.html)
warns that host buffering leaves concurrent reads of writable backing storage
ill-defined. That supports testing a controlled ownership boundary; it does not
prove that this Pi's existing route establishes one. The proposed sequence is a
qualification hypothesis, not a diagnosed cause of the historical empty view.

| Stage | Required evidence before it can pass |
| --- | --- |
| Prepare the exact package | Pin fixture identity/bytes/hash, source build, host/device resources, existing acquisition commands and recovery artifacts. Set privileges, output/privacy bounds, one attempt and first-refusal stop. Review actual installation and backup state only within a separately approved fixed read scope. |
| Establish host completion | Record writer close, successful host flush, independent fixture readback and successful Safe Eject. A timer or unchanged size/mtime cannot substitute for this boundary. |
| Establish reader visibility | Prove the host has relinquished the medium and the device has exclusive acquisition before accessing its backing view. Use the reviewed existing route; no new adapter, concurrent mount or role change. Compare the post-handoff source bytes with the independent original. |
| Check the retained snapshot | Bind the tested retained version to its catalog identity and byte count/SHA, and compare its actual bytes with the known original. Trace it to the qualified post-handoff observation/capture; selecting a matching historical version alone is insufficient. Preserve intermediate/empty versions. |
| Close the attempt | Record the actual outcome and restore only the approved state through the reviewed recovery steps. Preserve unknown native work; prove quiescence before rollback. Refusal, missing provenance or unknown recovery is a stop, never a reason to improvise commands. |

The next preparatory work is to turn these conditions into an exact private
command/recovery package using existing evidence. If the existing route cannot
establish exclusive acquisition and trace a retained candidate to that boundary,
report that specific gap before proposing implementation or another test. No
proposed step may bypass the unresolved readiness/recovery constraints.

Acceptance would apply **only to the defined synthetic handoff workflow**. It
would not establish arbitrary host application intent while USB stays attached,
no-eject safety, whole-engine readiness, cloud verification, scanner use or full
N2 recovery. Historical Q4 remains failed; a later matching copy stays separate.

Installation of M1/STATUS-M2, the selected-account bound cloud leg and ordinary
Files/History organization each follow under their own exact scope after the
relevant prerequisites pass. Backup-Off behavior, selected destination,
credentials, image identity, retained versions and verification history must be
preserved. No budget is renewed by approving this plan or merging its docs.
