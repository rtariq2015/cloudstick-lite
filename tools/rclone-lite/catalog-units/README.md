# Local catalog integration

The socket unit is dormant until a loopback client connects. Its instantiated
worker handles one authenticated HTTP request, then exits. The owner GUI
discovers a native HTTP remote named `catalogfiles` in the existing Rclone
process. No downloader, uploader or web proxy runs alongside it at idle.

The qualification unit selects the two new synthetic paths under
`qualification/CloudStickLiteLocalCatalogR1`. Preserve the existing capture
and backup units and their original installed module hashes. Stage the reader
and its imports in a separate root-owned, non-writable
`/opt/cloudstick-lite/catalog-reader/` directory. Its imported copy of
`live_launcher.py` supplies the no-follow host/source comparison. The installed
exporter keeps its own copy.

Before staging any unit, render the single image-deny placeholder from the
installed exporter's verified absolute image deny. Verify both the loaded and
on-disk units and refuse unexpected fragments, drop-ins, aliases or prior
staging. The reader receives the original protected cutoff, read-only retained
versions, published History and read-only inventory/catalog with companions.
The inventory pin credential contains the independently verified device and
inode of the original root-owned inventory.db as ASCII `dev:ino` plus LF.
The other credential contains an independent catalog-reader Basic header.
Keep owner RC and provider credentials out of the reader. Never submit the
reader credential to administrative RC.

For the pinned rclone-web checkout, apply `protected-download.patch` followed
by `local-service.patch`. The local variant accepts only the exact native
loopback GUI origin. Its links point at the protected Files and catalog
listeners. The origin for RC authentication remains unchanged. The GUI launcher
recognizes the digest-pinned root-installed `/opt/cloudstick-lite/catalog-gui.zip`.
An already running embedded GUI must select the new bundle at its next
controlled startup. The GUI unit provides the Rclone process used for backup,
so this transition requires a drained idle backup, recorded timers, a verified
recovery copy and a bounded restore. Preserve the provider remote and its
credentials. The launcher supplies the HTTP remote in the service process environment, without editing rclone.conf. Its settings are the fixed
`url=http://127.0.0.1:5582/files/catalog/` and catalog-reader authorization
header. Preserve any existing case-insensitive remote named catalogfiles and stop on collision.

Physical qualification starts only after independent implementation and
activation-package review. Confirm the signed-in desktop stays active, the
unrelated provider configuration is preserved, all three loopback endpoints
belong to their expected services and the receipt-pinned inventory is the real
producer database. Ensure both synthetic paths have no catalog history and do
not exist on the mounted test USB. Create scan.txt exclusively with the approved
v1 bytes, await settled capture, overwrite that same test file with v2 and wait
for the latest complete scan. Save Current v2 and History v1 from the official
GUI and verify both digests. Rename the exact v2 file to renamed.txt without
replacement, then remove only that verified synthetic USB file; wait for a
complete scan after each step and confirm earlier versions remain accessible.
Record path eligibility, capture generation, elapsed times, native saves, Pi
CPU and available memory, service RSS, backup verification and unchanged
upload policy. Keep synthetic retained history and backup records.

On trial failure stop the browser/writer and retain the independently armed
manager rollback timer. Only the reviewed undo may drain the controller,
close the socket, collect its instances and remove identity-checked trial
files. A refused early undo leaves the lease and journal in place. Observe
the scheduled outcome. Require the restored marker, original GUI preimage
and three listeners, original capture PID, both enabled and active timers,
preserved verification maps, and absence of trial targets, instances and
listener. If the manager also refuses, preserve evidence for a separate
recovery decision. Keep failed jobs and index records intact. A browser GET,
source-level unit check or previous successful archive download cannot satisfy
this acceptance test.


## First status request and failure boundaries

1. The laptop opens the official GUI and authenticates its owner session to
   native RC. The acceptance driver then sends a separate HTTP GET to the
   catalog status URL. The socket accepts a connected IPv4 loopback stream.
   The instance receives that stream, a named read-only directory descriptor
   and two manager-provisioned private credentials.
2. Before reading HTTP, the launcher imports trusted code, checks its mode,
   namespace PID and activation environment, descriptor count/names/open set,
   credential directory, socket type and both peer addresses. It arms source
   watches and verifies the host directory, private mount identities, owners,
   protection bits, WAL/SHM pairing, unique inodes and the inventory pin.
   It closes the host directory handle and verifies read-only mounts, denied
   paths, capability masks and no-new-privileges.
3. It remaps the connection onto stdin/stdout, clears the environment, checks
   the remaining descriptors, applies memory admission, starts the resource
   monitor and imports the endpoint. The endpoint validates the connected
   socket, sets a timeout, validates and reads its local Basic credential,
   then reads the request. Invalid authentication returns 401. Invalid syntax
   or method returns 400 or 405. These handled responses do not imply worker
   failure.
4. For an authenticated status GET, source watches bracket a bounded inventory
   and history assessment. Both databases and companions are checked before
   opening read-only, query-only snapshots. The reader selects the latest
   completed inventory, compares it with eligible retained metadata, validates
   the generation again and sends only the qualification counts and status
   flags. It opens no payload for this response. A handled catalog refusal
   before headers returns 503. Loss of integrity during a response closes the
   stream. The monitor and source watch are retired as the process exits.

In frozen R3, ordinary uncaught exceptions at **any** of these boundaries
returned Python's default status 1. These included missing imports or
environment keys, false predicates, OS errors from open/stat/inotify/socket
or descriptor operations, memory sampling or thread construction errors,
credential parsing, request read/timeout, failed error-response writes,
exceptions outside the HTTP handler's catch list, and teardown errors.
The frozen launcher calls the endpoint as a library, so the endpoint's
standalone exception wrapper does not determine the service status.
An explicit admission/floor/RSS/monitor refusal uses 75/76/77/78. Argument
parser errors and signals have separate outcomes. Exceptions before Python
can execute the launcher, or errors inside the service manager itself, are
outside application diagnostics.

The one-unit correction sets `Environment=LISTEN_PID=1` with
`PrivatePIDs=yes`. The code independently requires namespace PID 1, the
matching advertised recipient and the complete activation contract. A second
process inside that namespace fails the PID check even if it inherits the
environment and descriptors. Any future package must check the rendered
template digest, its exact loaded fragment and ExecStart, and its effective
`PrivatePIDs=yes` and `Environment=LISTEN_PID=1`. Refuse drop-ins,
environment files or UnsetEnvironment overrides. The previously frozen
package remains recovery evidence.

### Reading the worker's process exit status

Read the numeric process exit status from the service manager. The worker
keeps stderr disabled. These codes contain no supplied headers, paths,
database values, exception strings or credentials. For a range, the first
listed item corresponds to its lowest code.

| Exit | Failing check or operation |
| --- | --- |
| 10–13 | Invocation mode, actual worker PID, descriptor count, descriptor names |
| **80** | **Advertised activation PID missing or different from 1** |
| 14–17 | Socket family, type, local address/port, peer address |
| 18–22 | Inventory pin length, pin value, initial source watch check, unexpected mount name, rollback journal present |
| 30–38 | Read-only flag on the named source in launcher `SOURCES` order |
| 40–44 | Read-only catalog root, published History, cutoff, private tmp, private var/tmp |
| 45–50 | Denial of upload policy, provider config directory, controller config, controller state, transactions directory, root home |
| 51–56 | Bounding, effective, permitted, ambient or inheritable capabilities, then no-new-privileges |
| 60–65 | Credential file type, owner, link count, mode, size, read-only mount |
| 75–78 | Startup RAM admission, running host RAM floor, worker RSS limit, invalid resource sample/monitor failure |
| 79, 81–89 | Trusted bootstrap import, credential directory, socket access, watch setup, mount comparison fallback, inventory pin I/O, mount enumeration, privilege data, descriptor handoff, monitor startup |
| 90, 91 | Application import, uncaught endpoint setup or transport error |
| 95, 96 | Credential open/format validation, inherited descriptor set/inspection |
| 97, 98 | Monitor/watch teardown, otherwise uncaught launcher exception |
| 100–153 | Source-check site: add `status - 100` to the first line of the installed, pinned `compare_sources` definition in `live_launcher.py` |

Interpret codes against the reviewed source revision. An I/O or fallback
code identifies its operation, and multiple OS errors can occur there.
Ordinary HTTP denials and handled 503 responses keep their existing wire
and exit behavior.
