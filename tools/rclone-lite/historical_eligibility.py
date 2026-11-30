"""Aggregate, metadata-only eligibility in the protected read-only inventory namespace.

Private callers can select ONE eligible version by capture ID via selected().
The returned descriptor is O_PATH and owned by the context. No listener,
filesystem projection, credential, persistent index or scheduled-source write.
For a device count, run this module only in a separately authorized, stable,
read-only inventory namespace with the original protected cutoff and identities,
protected catalog and WAL/SHM, retained root and History. Optionally bind only
the installer expected.json read-only at its canonical path. A missing receipt
leaves all unmatched entries unclassified. Capture time and retained mtime are
distinct; the catalog does not record original scanner modification time.
"""
from collections import Counter
from contextlib import ExitStack, contextmanager
import json
import math
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import time
import uuid

import live_export as live
import reconcile_inventory as audit
from export_committed import ExportError, _directory, _identity, _parts, _mount_id
from historical_browse_proof import PATH_FLAGS, Version, identity, owned_fd, protected_dir, signature

FIXTURE_RECEIPT = Path("/var/lib/cloudstick-lite/fixtures/expected.json")
FIXTURES = {
    "SYNTHETIC-NOT-CLINICAL.pdf": (620, "4bf32bee5dbe300bbf0af899a6fa0bdc1acf7cb54000e861db8231c1bc71ef6f"),
    "nested/SYNTHETIC-NOT-CLINICAL.csv": (41, "32582852f73ed3c5cb2951b5d33d7dcc7c31d9120ec7c2b01d61fe46bf10dfa1"),
    "SYNTHETIC-1MiB.bin": (1048576, "3b3db1660e2206616b8f26c71666e9ed7097e7d50a232f67d662e8ee59e766df"),
}
MAX_ENTRIES = 2048
MAX_METADATA = 4 << 20
MAX_PROJECTED = 320
SECONDS = 15


def fixture_ids(raw):
    def unique_fields(pairs):
        obj = dict(pairs)
        audit.require(len(obj) == len(pairs))
        return obj
    rows = json.loads(raw, object_pairs_hook=unique_fields)
    audit.require(type(rows) is list and len(rows) == len(FIXTURES))
    result = {}
    paths = set()
    for row in rows:
        audit.require(type(row) is dict and set(row) == {"capture_id", "path", "size", "sha256"})
        metadata = _identity({**row, "n": 1})
        capture = metadata["capture_id"]
        audit.require(str(uuid.UUID(capture, version=4)) == capture and capture not in result
                      and FIXTURES.get(row["path"]) == (row["size"], row["sha256"]))
        result[capture] = metadata
        paths.add(row["path"])
    audit.require(paths == FIXTURES.keys())
    return result


def fixture_receipt():
    try:
        parent = live.private_parent(FIXTURE_RECEIPT)
        try:
            fd = os.open(FIXTURE_RECEIPT.name, PATH_FLAGS, dir_fd=parent)
            try:
                st = os.fstat(fd)
                audit.require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1
                              and not st.st_mode & 0o022 and 0 < st.st_size <= 4096
                              and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
                with open(f"/proc/self/fd/{fd}", "rb") as f:
                    raw = f.read(4097)
                    audit.require(len(raw) == st.st_size and signature(os.fstat(fd)) == signature(st))
                    return fixture_ids(raw)
            finally:
                os.close(fd)
        finally:
            os.close(parent)
    except (OSError, ExportError, TypeError, ValueError, RecursionError):
        # Missing/untrusted fixture evidence cannot classify any publication.
        return {}


def retained_file(stack, root, mount, row):
    item = _identity(row)
    stamp = row["captured_at"]
    audit.require(stamp is None or (type(stamp) in (float, int) and math.isfinite(stamp) and stamp >= 0))
    local = row["local"]
    prefix = str(live.RETAINED) + "/"
    audit.require(isinstance(local, str) and local.startswith(prefix))
    parts = _parts(local[len(prefix):])
    original = _parts(item["path"])
    audit.require(len(parts) <= 32)
    with ExitStack() as directories:
        parent = root
        for part in parts[:-1]:
            parent = owned_fd(directories, part, PATH_FLAGS | os.O_DIRECTORY, parent)
            audit.require(_mount_id(parent) == mount)
            protected_dir(parent)
        fd = owned_fd(stack, parts[-1], PATH_FLAGS, parent)
    st = os.fstat(fd)
    audit.require(_mount_id(fd) == mount)
    audit.require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                  and st.st_dev == os.fstat(root).st_dev and stat.S_IMODE(st.st_mode) == 0o444
                  and st.st_size == item["size"] and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
    return fd, st, item, parts, original


def retained(stack, root, mount, row):
    fd, st, item, parts, original = retained_file(stack, root, mount, row)
    stamp = row["captured_at"]
    # The committed catalog supplies the name/version even for other historical
    # layouts. Report those objects separately until their naming is qualified.
    suffix = re.escape(original[-1])
    pattern = rf"v{item['n']}_[0-9]{{8}}-[0-9]{{6}}_[0-9]+_{suffix}"
    mirrored = parts[:-1] == original[:-1]
    if mirrored and re.fullmatch(pattern, parts[-1]):
        layout = "current"
    elif mirrored and parts[-1] == f"v{item['n']}_{original[-1]}":
        layout = "version_prefixed"
    elif mirrored and re.fullmatch(rf"v{item['n']}_[0-9]{{8}}-[0-9]{{6}}_{suffix}", parts[-1]):
        layout = "version_timestamp_prefixed"
    else:
        layout = "unconfirmed_layout"
    return fd, st, layout, Version(item["path"], item["n"], item["capture_id"],
                                   stamp, st.st_mtime_ns, st.st_size)


ROW_COLUMNS = "rowid,path,n,local,size,sha256,capture_id,captured_at"


def metadata_bytes(row):
    return sum(len(x.encode()) if isinstance(x, str) else len(x) if isinstance(x, bytes)
               else 8 for x in row)


def check_catalog(db, history, selection, root, deadline):
    protected_dir(root)
    protected_dir(history)
    audit.require(list(identity(os.fstat(root))) == selection["retained_identity"])
    audit.require(os.fstatvfs(root).f_flag & os.ST_RDONLY)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32768)
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    audit.require(any(t["name"] == "versions" and t["schema"] == "main" and t["type"] == "table"
                      for t in db.execute("PRAGMA table_list")))
    cutoff = selection["after_rowid"]
    audit.require(db.execute("SELECT coalesce(max(rowid),0) FROM versions").fetchone()[0] >= cutoff)


def inspect(db, history, selection, root, fixtures, deadline, wanted=None, held=None, listing=None, projection=None,
            *, transfer_metadata=False):
    def check_time():
        if time.monotonic() >= deadline:
            raise TimeoutError()
    check_catalog(db, history, selection, root, deadline)
    mount = _mount_id(root)
    baseline = os.fstat(history).st_ctime_ns
    publications = set()
    with os.scandir(history) as entries:
        for entry in entries:
            check_time()
            audit.require(len(publications) < MAX_ENTRIES)
            publications.add(entry.name)
    cutoff = selection["after_rowid"]
    groups = {age: dict(current=0, version_prefixed=0, version_timestamp_prefixed=0, unconfirmed_layout=0,
                        missing=0, unavailable=0, ambiguous=0) for age in ("pre_cutoff", "post_cutoff")}
    observed = []
    ids, keys, inodes, locators = Counter(), Counter(), Counter(), Counter()
    missing_timestamp = 0
    total = 0
    selected = None
    for row in db.execute(f"SELECT {ROW_COLUMNS} FROM versions LIMIT ?", (MAX_ENTRIES+1,)):
        check_time()
        total += metadata_bytes(row)
        audit.require(len(observed) < MAX_ENTRIES and total <= MAX_METADATA)
        capture, key = row["capture_id"], (row["path"], row["n"])
        locator = row["local"]
        locators[locator] += 1
        missing_timestamp += row["captured_at"] is None
        publications.discard(capture)
        ids[capture] += 1
        keys[key] += 1
        inode = version = None
        layout = "unavailable"
        try:
            with ExitStack() as opened:
                fd, st, layout, version = retained(opened, root, mount, row)
                inode = identity(st)
                inodes[inode] += 1
                if projection is not None:
                    audit.require(len(projection) < MAX_PROJECTED)
                    pinned = os.dup(fd)
                    held.callback(os.close, pinned)
                    projection.append((version, pinned, signature(st)))
                if wanted is not None and capture == wanted and selected is None:
                    pinned = os.dup(fd)
                    held.callback(os.close, pinned)
                    metadata = _identity(row) if transfer_metadata else version
                    selected = (metadata, pinned, signature(st))
        except FileNotFoundError:
            layout = "missing"
        except (NotADirectoryError, PermissionError, ExportError, ValueError):
            pass
        if projection is not None:
            # Never release a truncated or partially trusted snapshot.
            audit.require(len(projection) == len(observed) + 1)
        observed.append((row["rowid"], capture, key, inode, layout, locator, version))
    eligible_selection = False
    for rid, capture, key, inode, layout, locator, version in observed:
        if (ids[capture] > 1 or keys[key] > 1 or (locator and locators[locator] > 1)
                or (inode is not None and inodes[inode] > 1)):
            layout = "ambiguous"
        if projection is not None:
            audit.require(layout in ("current", "version_prefixed", "version_timestamp_prefixed"))
        groups["pre_cutoff" if rid <= cutoff else "post_cutoff"][layout] += 1
        if layout in ("current", "version_prefixed", "version_timestamp_prefixed"):
            if listing is not None:
                listing.append(version)
            if capture == wanted:
                eligible_selection = True
    classified = 0
    for capture in publications & fixtures.keys():
        check_time()
        try:
            audit.check_entry(history, fixtures[capture])
        except (OSError, ExportError, ValueError, RecursionError):
            continue
        classified += 1
    check_time()
    audit.require(os.fstat(history).st_ctime_ns == baseline)
    if wanted is not None:
        audit.require(eligible_selection and selected is not None)
    return (dict(**groups, catalog_rows=len(observed), unmatched_entries=len(publications),
                 capture_time_absent=missing_timestamp, installer_receipt_entries=len(fixtures),
                 installer_metadata_matched=classified,
                 unmatched_unclassified=len(publications)-classified), selected)


@contextmanager
def assessment(wanted=None, listing=None, projection=None, *, transfer_metadata=False):
    deadline = time.monotonic() + SECONDS
    with ExitStack() as held:
        root = _directory(live.RETAINED)
        held.callback(os.close, root)
        fixtures = fixture_receipt()
        def evaluate(db, history, selection):
            return inspect(db, history, selection, root, fixtures, deadline, wanted, held, listing, projection,
                           transfer_metadata=transfer_metadata)
        report, selected_entry = audit.collect(evaluate)
        if selected_entry:
            audit.require(signature(os.fstat(selected_entry[1])) == selected_entry[2])
        yield report, selected_entry


def private_listing():
    """Caller-private metadata only; no output, disk index or publication."""
    listing = []
    with assessment(listing=listing):
        return tuple(listing)


@contextmanager
def selected(capture_id):
    audit.require(isinstance(capture_id, str) and 0 < len(capture_id) <= 128)
    with assessment(capture_id) as (_, entry):
        version, fd, _ = entry
        yield version, fd


def find_source(db, history, selection, root, held, capture_id, deadline):
    check_catalog(db, history, selection, root, deadline)
    history_ctime = os.fstat(history).st_ctime_ns
    mount = _mount_id(root)
    cursor = db.execute(f"SELECT {ROW_COLUMNS} FROM versions WHERE capture_id=? LIMIT 2", (capture_id,))
    candidate = cursor.fetchone()
    audit.require(candidate is not None and cursor.fetchone() is None and candidate["capture_id"] == capture_id)
    fd, st, layout, _ = retained(held, root, mount, candidate)
    audit.require(layout in ("current", "version_prefixed", "version_timestamp_prefixed"))
    # The database has no inode index. Compare each sibling while its descriptor
    # is held and discard it immediately. Raw metadata collisions count even if
    # that sibling's retained file is missing or otherwise ineligible.
    total = 0
    for count, row in enumerate(db.execute(f"SELECT {ROW_COLUMNS} FROM versions LIMIT ?",
                                           (MAX_ENTRIES + 1,)), 1):
        if time.monotonic() >= deadline:
            raise TimeoutError()
        total += metadata_bytes(row)
        audit.require(count <= MAX_ENTRIES and total <= MAX_METADATA)
        if row["capture_id"] == capture_id:  # Exactly one match in this same transaction.
            continue
        audit.require(row["local"] != candidate["local"]
                      and (row["path"], row["n"]) != (candidate["path"], candidate["n"]))
        with ExitStack() as opened:
            try:
                _, sibling, _, _, _ = retained_file(opened, root, mount, row)
            except (FileNotFoundError, NotADirectoryError, PermissionError, ExportError, ValueError):
                continue
            audit.require(identity(sibling) != identity(st))
    audit.require(os.fstat(history).st_ctime_ns == history_ctime)
    return _identity(candidate), fd, signature(st)


@contextmanager
def selected_source(capture_id):
    """Pin one eligible source using a bounded streaming collision scan."""
    audit.require(isinstance(capture_id, str) and 0 < len(capture_id) <= 128)
    deadline = time.monotonic() + SECONDS
    with ExitStack() as held:
        root = _directory(live.RETAINED)
        held.callback(os.close, root)

        def evaluate(db, history, selection):
            return find_source(db, history, selection, root, held, capture_id, deadline)

        metadata, fd, expected = audit.collect(evaluate)
        if time.monotonic() >= deadline:
            raise TimeoutError()
        audit.require(signature(os.fstat(fd)) == expected)
        yield metadata, fd, expected


def main():
    def timeout(*_):
        raise TimeoutError()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(SECONDS)
    try:
        with assessment() as (report, _):
            print(json.dumps(report, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, sqlite3.Error, ExportError, RecursionError):
        print('{"error":"eligibility_unavailable"}')
        return 1
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    raise SystemExit(main())
