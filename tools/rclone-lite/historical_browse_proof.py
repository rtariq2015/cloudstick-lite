"""Unprivileged Linux proof. No CLI, mounts, listener, persistent index or writes.

The caller supplies a trusted directory FD, expected catalog and versions
(dev, ino) from independent trusted metadata, and the catalog's absolute
retained-root spelling. Fixtures represent an owner-protected, checkpointed
rollback-journal snapshot. Do not use this proof on a live WAL database.

Listing holds O_PATH handles, which cannot read data. A caller can explicitly
open a listed version read-only while the context is active. Display capture
time and retained-file mtime separately; neither establishes scanner mtime.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import math
import os
from pathlib import PurePosixPath
import re
import sqlite3
import stat

from export_committed import _identity, _parts

MAX_ROWS = 128
MAX_CATALOG = 4 * 1024 * 1024
PATH_FLAGS = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC


def require(ok):
    if not ok:
        raise ValueError("historical view unavailable")


def identity(st):
    return st.st_dev, st.st_ino


def signature(st):
    return identity(st), st.st_mode, st.st_nlink, st.st_size, st.st_ctime_ns, st.st_mtime_ns


def protected_dir(fd):
    st = os.fstat(fd)
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022)


def owned_fd(stack, name, flags, parent):
    fd = os.open(name, flags, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def rows(base, pin):
    with ExitStack() as stack:
        fd = owned_fd(stack, "state.db", PATH_FLAGS, base)
        st = os.fstat(fd)
        require(identity(st) == pin and st.st_uid == os.geteuid() and st.st_nlink == 1
                and stat.S_ISREG(st.st_mode) and not st.st_mode & 0o022
                and 100 <= st.st_size <= MAX_CATALOG)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                os.stat("state.db" + suffix, dir_fd=base, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ValueError("standalone catalog required")
        with open(f"/proc/self/fd/{fd}", "rb") as catalog:
            data = catalog.read(MAX_CATALOG + 1)
        require(len(data) == st.st_size and signature(os.fstat(fd)) == signature(st)
                and data[:16] == b"SQLite format 3\0" and data[18:20] == b"\x01\x01")
        db = sqlite3.connect(":memory:")
        stack.callback(db.close)
        db.deserialize(data)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32768)
        db.set_progress_handler(lambda: 1, 100000)
        require(any(t["name"] == "versions" and t["schema"] == "main" and t["type"] == "table"
                    for t in db.execute("PRAGMA table_list")))
        found = db.execute("""SELECT path,n,captured_at,size,sha256,local,capture_id
                              FROM main.versions LIMIT ?""", (MAX_ROWS + 1,)).fetchall()
        require(len(found) <= MAX_ROWS)
        return found


@dataclass(frozen=True)
class Version:
    path: str
    version: int
    capture_id: str
    captured_at: float
    retained_mtime_ns: int
    size: int


class View:
    def __init__(self):
        self._entries = {}
        self._selected = None

    def _close(self):
        self._entries.clear()
        if self._selected is not None:
            self._selected.close()

    def listing(self):
        return tuple(self._entries)

    @contextmanager
    def open_selected(self, version):
        require(self._selected is None)
        fd, expected = self._entries[version]
        require(signature(os.fstat(fd)) == expected)
        with open(f"/proc/self/fd/{fd}", "rb") as stream:
            require(signature(os.fstat(stream.fileno())) == expected)
            self._selected = stream
            try:
                yield stream
            finally:
                self._selected = None


@contextmanager
def historical_view(base_fd, catalog_pin, retained_pin, logical_root):
    protected_dir(base_fd)
    require(isinstance(logical_root, PurePosixPath) and logical_root.is_absolute()
            and ".." not in logical_root.parts)
    with ExitStack() as view_fds:
        root = owned_fd(view_fds, "versions", PATH_FLAGS | os.O_DIRECTORY, base_fd)
        protected_dir(root)
        require(identity(os.fstat(root)) == retained_pin)
        view = View()
        view_fds.callback(view._close)
        ids, versions, inodes = set(), set(), set()
        for row in rows(base_fd, catalog_pin):
            item = _identity(row)
            stamp = row["captured_at"]
            require(isinstance(stamp, (int, float)) and math.isfinite(stamp) and stamp >= 0)
            parts = _parts(item["path"])
            require(len(parts) <= 32 and isinstance(row["local"], str))
            local = PurePosixPath(row["local"])
            require(local.parent == logical_root.joinpath(*parts[:-1])
                    and re.fullmatch(rf"v{item['n']}_[0-9]{{8}}-[0-9]{{6}}_[0-9]+_"
                                     + re.escape(parts[-1]), local.name))
            with ExitStack() as directories:
                parent = root
                for part in parts[:-1]:
                    parent = owned_fd(directories, part, PATH_FLAGS | os.O_DIRECTORY, parent)
                    protected_dir(parent)
                fd = owned_fd(view_fds, local.name, PATH_FLAGS, parent)
            st = os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                    and stat.S_IMODE(st.st_mode) == 0o444 and st.st_size == item["size"])
            key = (item["path"], item["n"])
            require(key not in versions and item["capture_id"] not in ids and identity(st) not in inodes)
            versions.add(key)
            ids.add(item["capture_id"])
            inodes.add(identity(st))
            version = Version(*key, item["capture_id"], stamp, st.st_mtime_ns, st.st_size)
            view._entries[version] = (fd, signature(st))
        yield view
