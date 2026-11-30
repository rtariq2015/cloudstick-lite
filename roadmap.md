# CloudStick Lite roadmap

Work from the core engine outward. This is the current sequence, not permission
to edit code, repeat spent tests, publish or change a device. Use
[Project status](docs/PROJECT-STATUS.md) for actual evidence and
[Validation](docs/VALIDATION.md) for limitations and historical results.

1. **Make engine evidence clear.** The owner accepted automatic version capture
   and preservation of intermediate/empty observations. Prepare a bounded local
   status/diagnostic scope that distinguishes snapshot integrity, verified cloud
   copies and confirmed/unknown application save completion. Reuse existing
   components; no new supervisor, framework, website or uploader.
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
