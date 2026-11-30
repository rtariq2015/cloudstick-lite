# Component and file map

This is a navigation guide, not an installation list. A source file can exist
without being enabled or physically qualified. Keep the historical source paths
and frozen import manifest intact.

## The engine, part by part

![The USB, capture, history and native Rclone workflow](images/workflow.png)

| Part | Responsibility | Existing source |
| --- | --- | --- |
| USB input | Present the existing writable USB drive; preserve its identity and recovery path. | Existing Linux USB/image configuration; no new adapter or role change is implied. |
| Observe and settle | Detect changed files and maintain fresh inventory and quiet-window observations. | [`scan()`](../pi/cloudstick_service.py), [`SeenCatalog`](../pi/appliance_runtime.py), [`InventoryCatalog`](../pi/inventory_catalog.py) |
| Copy and check | Copy an observed version, measure bytes/checksums and detect changes during capture. | [`progress.py`](../pi/progress.py), [`cloudstick_service.py`](../pi/cloudstick_service.py) |
| Commit and preserve | Record capture identity, size and checksum; preserve retained versions and uncertain outcomes. | [`cloudstick_service.py`](../pi/cloudstick_service.py), [`appliance_runtime.py`](../pi/appliance_runtime.py) |
| Publish | Expose committed, checked retained versions as the existing backup source. | [`export_committed.py`](../tools/rclone-lite/export_committed.py), [`live_export.py`](../tools/rclone-lite/live_export.py) |
| Back up and verify | Coordinate the existing native Rclone daemon, persistent work and separate copy verification. | [`backup.py`](../tools/rclone-lite/backup.py), [`unit_guard.py`](../tools/rclone-lite/unit_guard.py) |
| Controls and status | Display the selected account, backup policy and last recorded cloud result; keep control locks. | [`desktop-transfer/`](../tools/rclone-lite/desktop-transfer/), [`desktop_mode.py`](../pi/desktop_mode.py) |

The capture routine still coordinates several of these responsibilities. This
map does not claim a new engine refactor, supervisor, unified status API or health
service has been built. Capture-only policy leaves the older network workers
disabled; native Rclone remains the separate transfer engine. Merged STATUS-M2
separates local snapshot integrity, cloud results and unknown save completion in
the desktop status. It adds no observation loop and remains uninstalled.

The [current status](PROJECT-STATUS.md) distinguishes the installed original
software from the merged, uninstalled capture fixes. The quiet-window rule does
not supply a host application completion event.

## Find the existing tests

| Component | Tests |
| --- | --- |
| Capture and runtime | [`test_service.py`](../pi/test_service.py), [`test_appliance_runtime.py`](../pi/test_appliance_runtime.py) |
| Copy/checksum helpers | [`test_progress.py`](../pi/test_progress.py) |
| Inventory | [`test_inventory_catalog.py`](../pi/test_inventory_catalog.py) |
| Publication | [`test_export_committed.py`](../tools/rclone-lite/test_export_committed.py) |
| Native backup controller | [`test_backup.py`](../tools/rclone-lite/test_backup.py) |
| Desktop controls | [`test_backup_controls.py`](../tools/rclone-lite/desktop-transfer/test_backup_controls.py) |

These are source/laptop test entry points. A local pass does not qualify a Pi
installation or scanner workflow. Use [Validation](VALIDATION.md) for recorded
results and limitations; copied historical scripts are not permission to run them.

## Candidates and historical code

| Source group | Status |
| --- | --- |
| [`current_folder.py`](../tools/rclone-lite/current_folder.py), [`current_inventory.py`](../tools/rclone-lite/current_inventory.py), [`normal_source.py`](../tools/rclone-lite/normal_source.py), [`normal_source_launcher.py`](../tools/rclone-lite/normal_source_launcher.py), [`normal_layout.py`](../tools/rclone-lite/normal_layout.py) | Protected Current and native Files/History candidate. Not installed or physically qualified; normal-folder mode Off. |
| [`folder_backup.py`](../tools/rclone-lite/folder_backup.py), [`folder_fresh.py`](../tools/rclone-lite/folder_fresh.py), [`folder-install/`](../tools/rclone-lite/folder-install/) | Alternative historical drafts; not the active delivery route. |
| [`normal-install/`](../tools/rclone-lite/normal-install/) | Stopped staging-installer work, retained for provenance. |
| `catalog*`, `historical*`, `selected_transfer.py`, `rclone-web/` and older GUI helpers under [`rclone-lite/`](../tools/rclone-lite/) | Prior experiments and some shared dependencies. No new catalog listener, website or remote administration activation. |
| Other files under [`pi/`](../pi/) | Shared/historical setup, health and remote source. The old health sidecar depends on the excluded hosted application; its presence is not Lite installation authorization. |
| [`tools/notifications/`](../tools/notifications/) | Existing optional alert source; private configuration is outside Git. No new alert setup is implied. |

The old hosted frontend, API, Supabase, Cloudflare and Lovable application are
excluded. Do not restore them or run broad old packaging examples to follow this
map. Existing source paths and all private runtime/credential/data boundaries
remain preserved.
