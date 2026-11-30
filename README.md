# CloudStick Lite

Independent development repository for a Raspberry Pi Zero 2 W smart USB backup
device. This separates the Lite source from the older CloudStick website project.

**Development candidate: not an installable or physically qualified release.**
Moving the source does not install software, repair the Pi, reset failed-attempt
budgets or prove a backup succeeded.

## Product scope

- Preserve ordinary writable USB mass storage and the existing capture engine.
- Capture completed files into immutable retained versions without routine eject,
  within the engine's demonstrated limits. Scanner qualification is separate.
- Preserve optional native Rclone Google Drive backup and verification history.
- Keep the graphical desktop, Wi-Fi selection and local browser on 512 MB hardware.
- Reuse Rclone Browser and the existing backup controls for desktop operation.
- Finish original-name `Files` organization with recoverable previous versions in
  `History`, using the approved protected Current source and one-way native Rclone.

The last item is **not installed or qualified**. Normal-folder mode remains Off.
Remote internet access is deferred; net2ftp was abandoned. There is no active
website, new catalog listener, universal installer or remote administration project.

## Start here

1. [Current status](docs/PROJECT-STATUS.md)
2. [Roadmap](roadmap.md)
3. [Validation and inherited limits](docs/VALIDATION.md)
4. [Component map](docs/COMPONENTS.md)
5. [Working agreements](AGENTS.md)

The immediate blocker is the closing fresh-capture check that refused during N2
recovery. Its exact predicate remains unknown. The software update did not reach
the file-copy step. Do not start another Pi installation or repeat a spent test.

## Source organization

`pi/` contains the existing capture engine, shared dependencies, tests and historical
setup/sidecar source. `tools/rclone-lite/` contains the Rclone integration, desktop
controls, ordinary-folder candidate and earlier experiments. Their relative paths
are preserved so the separation does not change code behavior.

Several nested READMEs describe **historical experiments**, including old GUI and
installer commands. They are retained for provenance, not current operating
instructions. Use the component map and current status before running anything.

No production config, credentials, USB image, database, retained payload, private
execution packet, screenshots or raw terminal transcripts belong in this repo.

## Provenance

Source was copied without application edits from
[cloudstick-backup-hub PR #19](https://github.com/rtariq2015/cloudstick-backup-hub/pull/19),
including the local uncommitted Lite candidate. The original repository and its
history remain intact. [SOURCE-SNAPSHOT.json](docs/SOURCE-SNAPSHOT.json) records
the original base and per-file hashes; it is not a release manifest.

No installer command is advertised until hardware qualification passes.
