"""Count committed versions against published History using metadata only.

Run on Linux in a trusted read-only view of the fixed catalog, SQLite sidecars
and History with the original protected cutoff and inode identities. The caller
must provide a stable view for a point-in-time comparison. Row groups describe
age relative to the cutoff, not eligibility for a qualification export. A match
compares the recorded digest and payload stat, not the digest of payload bytes.
Published-only counts directory entries unreferenced by a catalog capture ID.

Independent historical browsing requires a separate view. Capture writes retained
files before its catalog commit, so serving the raw versions directory can reveal
partial or uncommitted files. Linux read-only bind mounts could project individually
approved, catalog-bound immutable files beneath a separate root outside published.
An isolated local filesystem reader, or a separate authenticated loopback Rclone
HTTP reader without RC or cloud configuration, could then use that root. Before
deployment qualify the selection, no-follow file identity and mount isolation,
access controls and unchanged scheduled source using synthetic data. This helper
only reports counts and does not construct or serve that view.
"""
import contextlib
import json
import os
import sqlite3
import stat

import live_export as live
from export_committed import (DIRECTORY_FLAGS, ExportError, _directory, _identity,
                              _owned_directory, _parts, _regular)
from reader_view import HISTORY


def require(condition):
    if not condition:
        raise ExportError("inventory unavailable")


def exact_names(directory, expected):
    with os.scandir(directory) as entries:
        remaining = set(expected)
        for entry in entries:
            if entry.name not in remaining:
                return False
            remaining.remove(entry.name)
        return not remaining


def check_entry(history, identity):
    with contextlib.ExitStack() as stack:
        def directory(parent, name):
            fd = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
            _owned_directory(fd)
            return fd

        capture = directory(history, identity["capture_id"])
        require(exact_names(capture, {"files", "metadata.json"}))
        manifest = os.stat("metadata.json", dir_fd=capture, follow_symlinks=False)
        require(stat.S_ISREG(manifest.st_mode) and manifest.st_nlink == 1)
        fd, info = _regular(capture, ["metadata.json"])
        with os.fdopen(fd, "rb") as handle:
            require(os.path.samestat(manifest, info) and info.st_uid == os.geteuid() and not info.st_mode & 0o222
                    and info.st_size <= 65536)
            raw = handle.read(65537)
            require(len(raw) == info.st_size)
            pairs = json.loads(raw, object_pairs_hook=list)
            require(isinstance(pairs, list) and len(pairs) == len(identity))
            # Type-sensitive comparison: JSON booleans compare equal to Python integers.
            require(all(isinstance(pair, tuple) and len(pair) == 2 for pair in pairs))
            require(json.dumps(dict(pairs), sort_keys=True) == json.dumps(identity, sort_keys=True))
        parent = directory(capture, "files")
        parts = _parts(identity["path"])
        for part in parts[:-1]:
            require(exact_names(parent, {part}))
            parent = directory(parent, part)
        require(exact_names(parent, {parts[-1]}))
        leaf = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        require(stat.S_ISREG(leaf.st_mode) and leaf.st_nlink == 1
                and leaf.st_uid == os.geteuid() and not leaf.st_mode & 0o222
                and leaf.st_size == identity["size"])


def reconcile(db, history, cutoff):
    def counts():
        return dict(matched=0, catalog_only=0, conflict=0, ambiguous=0, invalid=0)

    _owned_directory(history)
    before = os.fstat(history)
    published = set(os.listdir(history))
    referenced = set()
    groups = {"pre_cutoff": counts(), "post_cutoff": counts()}
    relation = db.execute("SELECT type FROM sqlite_schema WHERE name='versions'").fetchone()
    require(relation is not None and relation[0] == "table")
    require(db.execute("SELECT coalesce(max(rowid),0) FROM versions").fetchone()[0] >= cutoff)
    query = """SELECT rowid, capture_id, path, n, size, sha256,
                      count(*) OVER (PARTITION BY capture_id) AS occurrences
               FROM versions"""
    for row in db.execute(query):
        count = groups["pre_cutoff" if row["rowid"] <= cutoff else "post_cutoff"]
        capture = row["capture_id"]
        if capture in published:
            referenced.add(capture)
        try:
            identity = _identity(row)
        except ExportError:
            count["invalid"] += 1
            continue
        if row["occurrences"] != 1:
            count["ambiguous"] += 1
        elif capture not in published:
            count["catalog_only"] += 1
        else:
            try:
                check_entry(history, identity)
            except (FileNotFoundError, NotADirectoryError, ExportError, ValueError, RecursionError):
                count["conflict"] += 1
            else:
                count["matched"] += 1
    require(os.fstat(history).st_ctime_ns == before.st_ctime_ns)
    return {**groups, "published_entries": len(published),
            "published_only": len(published - referenced)}


def collect(inspect=None):
    with contextlib.ExitStack() as stack:
        parent = _directory(live.DATABASE.parent)
        stack.callback(os.close, parent)
        require(os.fstatvfs(parent).f_flag & os.ST_RDONLY)
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                fd = os.open(live.DATABASE.name + suffix, os.O_PATH | os.O_NOFOLLOW,
                             dir_fd=parent)
            except FileNotFoundError:
                if not suffix:
                    raise
                continue
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
        selection = live.load()
        history = _directory(HISTORY)
        stack.callback(os.close, history)
        require(os.fstatvfs(history).f_flag & os.ST_RDONLY)
        db = sqlite3.connect(live.DATABASE.as_uri() + "?mode=ro", uri=True, timeout=2)
        stack.callback(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        generation = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("BEGIN")
        report = (reconcile(db, history, selection["after_rowid"]) if inspect is None
                  else inspect(db, history, selection))
        db.rollback()
        require(db.execute("PRAGMA data_version").fetchone()[0] == generation)
        require(live.load() == selection)
        return report


def main():
    try:
        report = collect()
    except (OSError, sqlite3.Error, ExportError, ValueError, TypeError, RecursionError):
        print('{"error":"inventory_unavailable"}')
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
