# Private historical browser qualification

The foreground entry point is historical_browser.py. On the loopback interface,
open http://127.0.0.1:5583/ and enter the separate history-reader login. A
successful login builds a private view and redirects the browser to the native
Rclone index. Each file is under vNUMBER/CAPTURE-TIME-UTC/original/path, with
time-unknown for an absent capture time. The leaf retains its filesystem mtime.
Ordinary GET and byte-range downloads use the selected retained inode. The
five-minute lifetime includes authentication and building the view. Terminating
the supervisor ends the server. A later session rebuilds from the catalog.

## Requirements before any device or private-user handoff

* Independently review and authorize historical access and a specific user and
  time window. Provision a separate root-protected mode 0400 credential at
  /run/credentials/cloudstick-lite-history.service/history-login. Its contents
  are history-reader, a colon and a freshly generated 43-character base64url
  secret, optionally followed by one newline. Never reuse Files, GUI or RC
  credentials. Use an authorized encrypted private connection terminating in a
  local loopback forward. Keep the service outside public ingress.
* Use protected application code and the receipt-verified, static Linux Rclone
  installed at /opt/cloudstick-lite/bin/rclone. Qualify the supervisor in a
  separate bounded transient service with its own private read-only live catalog,
  consistent WAL/SHM, retained root, original cutoff, and read-only History view
  satisfying the inventory contract. Verify object provenance before exposing
  these sources. Mask the active image, production configuration and backups.
  Scope the socket to IPv4 TCP port 5583, check the actual loopback address,
  set a bounded runtime and KillMode=control-group, and check cleanup. Only the
  dedicated history credential belongs in this service. Keep all production
  units, backup roots and timers separate.
* The setup child requires permission to create a mount namespace, make its
  propagation private, mount a tmpfs and individual read-only file binds,
  chroot, and drop its capability bounding set. On Linux these operations
  require CAP_SYS_ADMIN, CAP_SYS_CHROOT and CAP_SETPCAP in the relevant
  namespace. Test them under the intended reviewed confinement with synthetic
  inputs first. Previously demonstrated unprivileged namespace behavior on a
  laptop does not establish availability on the Pi. A denied operation
  closes the trial. No existing service needs broader privileges.
* A login gates the first catalog read. A single protected transaction
  selects at most 320 versions; ambiguous, missing, unsafe or unrecognized
  rows refuse the whole view. The broker pins O_PATH handles until each
  target's inode, generation metadata, independent mount ID and read-only
  flag have been checked. A read-only 8 MiB tmpfs holds directory and access
  metadata only. Bind mounts keep the selected inodes alive after the handles
  close. The chrooted native worker has zero capabilities and no retained-root
  or catalog descriptors. It accepts only the inherited loopback socket, uses
  an empty local config and rechecks Basic authentication on each request.
  Payloads are trusted as immutable under the capture service contract. This
  viewer does not calculate or verify payload hashes during listing.
* After exit, confirm the cgroup is empty, the listener is gone, and no mount
  exists in the original namespace. Simultaneous or future captures appear
  after a new authenticated snapshot. Requalify authorization, privacy of the
  private transport, actual device memory usage and cleanup before real data.

The synthetic native test uses an unprivileged disposable Linux user/mount
namespace and the reviewed Rclone v1.76.0 AMD64 binary. From tools/rclone-lite,
set HISTORY_TEST_RCLONE to its absolute path and run
`python3 -B -m unittest test_historical_browser`. Without that binary the
native test is skipped. No browser service or unit is installed by these files.
