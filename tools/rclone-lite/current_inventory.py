"""Private metadata adapter. Supply two dedicated, provenance-checked mode=ro connections.

The caller qualifies the inventory/catalog and their SQLite companions before opening.
Results describe one completed inventory scan. A capture reference authorizes no reads;
a download must separately authorize the job and revalidate the retained descriptor.
"""
from contextlib import ExitStack
from dataclasses import dataclass
import json
import sqlite3
import time

from export_committed import ExportError, _identity, _parts
from live_export import RETAINED

MAX_ROWS = 2048
MAX_BYTES = 4 << 20
SECONDS = 15


@dataclass(frozen=True)
class Capture:
    capture_id: str
    version: int
    size: int
    sha256: str


@dataclass(frozen=True)
class Entry:
    path: str
    kind: str
    size: int
    modified_at: int | None
    settled: bool
    capture: Capture | None


@dataclass(frozen=True)
class Snapshot:
    generation: str | None
    observed_at: int | None
    newer_pending: bool
    newer_incomplete: bool
    entries: tuple


def require(ok):
    if not ok:
        raise ValueError("current inventory unavailable")


def unique_fields(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def match_capture(db, path, version, size):
    rows = db.execute("SELECT path,n,size,capture_id,sha256,local FROM main.versions "
                      "WHERE path=? AND n=? LIMIT 2", (path, version)).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    prefix = str(RETAINED) + "/"
    if not isinstance(row["local"], str) or not row["local"].startswith(prefix):
        return None
    try:
        _parts(row["local"][len(prefix):])
        item = _identity(row)
    except ExportError:
        return None
    if (item["path"] != path or item["n"] != version or item["size"] != size):
        return None
    for sql, value in (("SELECT 1 FROM main.versions WHERE capture_id=? LIMIT 2", item["capture_id"]),
                       ("SELECT 1 FROM main.versions WHERE local=? LIMIT 2", row["local"])):
        if len(db.execute(sql, (value,)).fetchall()) != 1:
            return None
    return Capture(item["capture_id"], version, size, item["sha256"])


def current_snapshot(inventory, catalog, *, capture_paths=None):
    """Take overlapping read snapshots and return private immutable metadata. No payload I/O."""
    deadline = time.monotonic() + SECONDS

    def budget():
        if time.monotonic() >= deadline:
            raise TimeoutError("current inventory deadline")

    with ExitStack() as stack:
        versions = []
        for db, tables in ((inventory, ("snapshots", "entries")), (catalog, ("versions",))):
            require(not db.in_transaction)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA busy_timeout=250")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32768)
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            stack.callback(db.set_progress_handler, None, 0)
            versions.append(db.execute("PRAGMA data_version").fetchone()[0])
            db.execute("BEGIN")
            stack.callback(db.rollback)
            for name in tables:
                rows = db.execute("SELECT type FROM pragma_table_list(?) WHERE schema='main'", (name,))
                require([r[0] for r in rows] == ["table"])

        pending = incomplete = False
        generation = observed = None
        for count, row in enumerate(inventory.execute(
                "SELECT id,observed_at,complete FROM main.snapshots ORDER BY rowid DESC LIMIT ?",
                (MAX_ROWS+1,)), 1):
            budget()
            require(count <= MAX_ROWS and type(row["id"]) is str and 0 < len(row["id"]) <= 128
                    and type(row["observed_at"]) is int and row["observed_at"] >= 0)
            state = row["complete"]
            require(state is None or type(state) is int and state in (0, 1))
            if state == 1:
                generation, observed = row["id"], row["observed_at"]
                break
            pending |= state is None
            incomplete |= state == 0

        entries = []
        seen = {}
        total = 0
        if generation is not None:
            require(len(inventory.execute("SELECT 1 FROM main.snapshots WHERE id=? LIMIT 2",
                                          (generation,)).fetchall()) == 1)
            for path, raw in inventory.execute("SELECT path,data FROM main.entries WHERE generation=? "
                                               "LIMIT ?", (generation, MAX_ROWS+1)):
                budget()
                _parts(path)
                require(type(raw) is str and path not in seen)
                total += len(path.encode()) + len(raw.encode())
                require(len(entries) < MAX_ROWS and total <= MAX_BYTES)
                item = json.loads(raw, object_pairs_hook=unique_fields)
                require(type(item) is dict and set(item) == {"path","kind","size","modifiedAt","settled","capturedN"}
                        and item["path"] == path and item["kind"] in ("file", "directory")
                        and type(item["size"]) is int and item["size"] >= 0 and type(item["settled"]) is bool)
                stamp, version = item["modifiedAt"], item["capturedN"]
                require(stamp is None or type(stamp) is int)
                require(version is None or type(version) is int and version > 0)
                seen[path] = item["kind"]
                capture = None
                if (item["kind"] == "file" and item["settled"] and version is not None
                        and (capture_paths is None or path in capture_paths)):
                    capture = match_capture(catalog, path, version, item["size"])
                entries.append(Entry(path, item["kind"], item["size"], stamp, item["settled"], capture))

        for entry in entries:
            parent = entry.path.rpartition("/")[0]
            require(not parent or seen.get(parent) == "directory")
        entries.sort(key=lambda entry: entry.path)

        # Detect a concurrent commit even between acquisition of the two database snapshots.
        for db in (inventory, catalog):
            db.rollback()
        for db, value in zip((inventory, catalog), versions):
            require(db.execute("PRAGMA data_version").fetchone()[0] == value)
        budget()
        return Snapshot(generation, observed, pending, incomplete, tuple(entries))
