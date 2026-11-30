# CloudStick Lite

A Raspberry Pi Zero 2 W smart USB backup project. A computer saves files to an
ordinary writable USB drive; CloudStick retains versions locally, and optional
native Rclone backup sends published copies to Google Drive. The Pi desktop,
Wi-Fi selection and local browser remain part of the design.

> **Development candidate — not an installable or scanner-qualified release.**
> One synthetic file's later retained version has been independently verified.
> The first-version test failed. The newer capture fixes are not installed.

![CloudStick Lite workflow and the difference between snapshots, cloud verification and completed saves](docs/images/workflow.png)

## Start here

| What you want to know | Read this |
| --- | --- |
| What works, what failed and the current focus | [Project status](docs/PROJECT-STATUS.md) |
| What happens next, in order | [Roadmap](roadmap.md) |
| Where each engine component lives | [Component and file map](docs/COMPONENTS.md) |
| What the tests actually establish | [Validation](docs/VALIDATION.md) |
| How changes and device work are controlled | [Working agreements](AGENTS.md) |

## Milestones

| Milestone | Source progress | Evidence / tracking |
| --- | --- | --- |
| M1 — capture integrity fixes | Merged; not installed on the Pi | [PR #5](https://github.com/rtariq2015/cloudstick-lite/pull/5), 84 local tests |
| Visual project guide | Merged | [PR #6](https://github.com/rtariq2015/cloudstick-lite/pull/6), workflow/progress images and file navigation |
| STATUS-M2 — clear evidence in desktop status | Merged; not installed | [GitHub milestone](https://github.com/rtariq2015/cloudstick-lite/milestone/1), 21 controls tests; [PR #7](https://github.com/rtariq2015/cloudstick-lite/pull/7), Pullfrog review found no new issues |

| HANDOFF-PLAN-R1 — define the next qualification | Proposal only; no device action | [GitHub milestone](https://github.com/rtariq2015/cloudstick-lite/milestone/2), [proposed acceptance](roadmap.md#proposed-capture-handoff-checkpoint) |

A merged source change is not an installation or physical qualification. The
milestone links track source delivery; the current device evidence is below.

## What has been demonstrated

![Current progress, remaining readiness issue and later qualification stages](docs/images/progress.png)

- **Source:** capture fixes in [PR #5](https://github.com/rtariq2015/cloudstick-lite/pull/5)
  are merged; 84 local tests passed. These fixes remain **uninstalled on the Pi**.
- **One real synthetic file:** the USB write/readback matched the original
  4,096 bytes. Independent retained reads found an empty first version that
  agrees with its catalog, followed by a second version matching the original
  bytes and SHA-256.
- **Still unresolved:** the test required the first version to match the complete
  file, so that test remains failed. Why the device saw an empty first view is
  unknown. This is not full capture, recovery, cloud or scanner acceptance.

## How to understand the engine

The working design keeps automatic version capture and history, including
intermediate and legitimate empty versions. A file can change again after a
quiet observation. These results therefore mean different things:

| Result | What it establishes |
| --- | --- |
| **Snapshot checked** | A particular retained version's bytes and checksum agree with its catalog and applicable capture checks. |
| **Cloud copy verified** | A particular published copy passed a separate destination verification check. |
| **Save completion confirmed** | A qualified workflow establishes that the writer finished and that the capture reader can see the final bytes. Otherwise completion is **unknown**. |

The **merged STATUS-M2 source** implements these distinctions in the
existing desktop status. This view reports local snapshot integrity as **not
checked**, the last recorded cloud result, and host save completion as **unknown**.
It adds no new observation or completion signal and is **not installed on the Pi**.
Quiet time, an active service or a verified older copy does not establish that an
application finished its save. See the [desktop-controls guide](tools/rclone-lite/desktop-transfer/README.md).
The merged source fixes keep the same quiet-window readiness rule; they are not
a claimed fix for the empty first observation.

## Current next step

Prepare a controlled capture-handoff qualification plan before changing the Pi.
The proposed baseline is a synthetic save, host close/flush/readback and Safe
Eject, followed by separately approved exclusive device acquisition and byte
checks. This is a proposal, not an approved test or a proven no-eject workflow.
See the [bounded plan and acceptance](roadmap.md#proposed-capture-handoff-checkpoint).

## Find the files

```text
README.md                       Project overview and entry points
roadmap.md                      Current work order
AGENTS.md                       Working and approval rules
docs/
  PROJECT-STATUS.md             Current checkpoint and historical context
  VALIDATION.md                 Evidence, failures and inherited limits
  COMPONENTS.md                 Source responsibilities and navigation
  images/                      Diagrams used on this page
pi/                            Capture, inventory, retained versions and tests
tools/rclone-lite/              Publication, native Rclone integration and tests
  desktop-transfer/            Existing desktop backup controls
```

The [component map](docs/COMPONENTS.md) separates active source, uninstalled
candidates and historical experiments. Source paths stay in place to preserve
imports and frozen provenance. The old hosted website is outside this repository.

## Use the documentation safely

1. Read the current [status](docs/PROJECT-STATUS.md) before following a nested guide.
2. Use the [component map](docs/COMPONENTS.md) to locate the relevant code and tests.
3. Treat old installer, remote-access and GUI examples as historical unless the
   current status explicitly qualifies them. **No installation command is
   advertised yet.** Live operations require their exact approved scope.

Normal-folder `Files` / `History` organization is **not installed** and remains
Off. Remote internet administration and website/catalog work are deferred.
Existing backups, credentials, retained versions and verification history must
be preserved. Private configuration, payloads, recovery packets, screenshots
and raw logs stay outside Git.

## Provenance

The source was separated from
[cloudstick-backup-hub PR #19](https://github.com/rtariq2015/cloudstick-backup-hub/pull/19).
The original repository remains preserved. [SOURCE-SNAPSHOT.json](docs/SOURCE-SNAPSHOT.json)
records the unchanged initial import; later approved source changes have their
own history. That frozen import manifest is not a release manifest.
