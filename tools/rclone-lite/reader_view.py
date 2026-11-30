"""Check the publication view in the actual reader process before opening data."""
import os
from pathlib import Path

PUBLISHED = Path("/var/lib/cloudstick-lite/published")
OLD_STAGE = PUBLISHED.parent / "staging"
LOCK = PUBLISHED.parent / "locks/export.lock"
TRANSACTIONS = ".transactions"
HISTORY = PUBLISHED / "History"
SYSTEM = Path("/etc/systemd/system")
READERS = ("cloudstick-lite-gui.service", "cloudstick-lite-backup.service")
READER_DROP = "live-history.conf"
VIEW = (f"[Service]\nReadOnlyPaths=\nTemporaryFileSystem={PUBLISHED}:ro\n"
        f"BindReadOnlyPaths={HISTORY}\n")


def check_reader(unit, source_root):
    """A fixture reader may continue only while the raw live stage is absent."""
    if unit not in READERS:
        raise ValueError("unexpected reader")
    guard = SYSTEM / (unit + ".d") / READER_DROP
    try:
        guard.lstat()
    except FileNotFoundError:
        for path in (PUBLISHED / TRANSACTIONS, SYSTEM / "cloudstick-lite-export.service.d/live-export.conf"):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            raise ValueError("live reader guard required")
        return
    except PermissionError:
        # Private existing drop-in directories still require the full projected view.
        pass
    if source_root != str(PUBLISHED):
        raise ValueError("fixed publication source required")
    mounts = {}
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        if fields[4] in (str(PUBLISHED), str(HISTORY)):
            if fields[4] in mounts or "ro" not in fields[5].split(","):
                raise ValueError("ambiguous reader mount")
            mounts[fields[4]] = right.split()[0]
    if (mounts.get(str(PUBLISHED)) != "tmpfs" or str(HISTORY) not in mounts
            or set(os.listdir(PUBLISHED)) != {"History"} or HISTORY.is_symlink()
            or not HISTORY.is_dir()):
        raise ValueError("private History view required")
