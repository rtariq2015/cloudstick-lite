# Component map

Paths were preserved during separation to avoid changing imports or frozen pins.
Presence of a file does not mean that component is enabled or qualified.

| Path | Role / status |
| --- | --- |
| `pi/cloudstick_service.py`, `appliance_runtime.py`, `inventory_catalog.py`, `progress.py`, `desktop_mode.py`, `upload_guard.py` | Existing capture engine and dependencies. Preserve installed capture-only policy and USB setup. |
| `tools/rclone-lite/backup.py`, `live_export.py`, `live_launcher.py`, `export_committed.py`, `reader_view.py`, `unit_guard.py` | Existing native Rclone/publication integration plus uninstalled candidate changes. Source and installed identities differ. |
| `tools/rclone-lite/desktop-transfer/` | Existing desktop transfer locking, Rclone Browser entry and backup controls. Contains tests/source, not live credentials. |
| `current_folder.py`, `normal_source.py`, `normal_source_launcher.py`, `normal_layout.py`, `normal-source.conf.in` | Protected Current/native Files-and-History candidate; not installed or physically qualified. |
| `tools/rclone-lite/folder_backup.py`, `folder_fresh.py`, `folder-install/` | Alternative folder-backup/installer draft retained as historical source. Not a qualified active deployment; do not resume development automatically. |
| `tools/rclone-lite/normal-install/` | Stopped complicated staging-installer work, preserved for provenance. Not the next delivery route. |
| `catalog*`, `historical*`, `selected_transfer.py`, `rclone-web/`, GUI helpers | Prior browser/catalog experiments and some shared metadata dependencies. No catalog listener or website activation is authorized. Preserve dependencies; do not start experiments. |
| Other `pi/` setup, health and remote files | Shared/historical source. Broad legacy installation and website pairing instructions are not the Lite operating procedure. |
| `tools/notifications/` | Existing optional generic owner-alert source; private topic/config is outside Git. No new alert setup is implied. |

The old website application (`src/`, hosted API, Supabase, Cloudflare and Lovable
frontend) is excluded. Historical docs may reference it; those references are not
instructions to restore it. Do not run broad legacy packaging commands that expect
the excluded frontend.
