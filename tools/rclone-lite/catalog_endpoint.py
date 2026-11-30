"""One private socket-activated HTTP request in the verified catalog reader namespace."""
import argparse
import base64
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from email.utils import formatdate
from functools import partial
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import signal
import socket
import sqlite3
import stat
import time
from urllib.parse import quote, unquote

from catalog_files import CatalogFiles
from current_inventory import current_snapshot
from export_committed import ExportError, _directory, _parts
import historical_eligibility as history
import live_export as live

PREFIX = "/files/catalog/"
HOST = "127.0.0.1:5582"
BASE = "qualification/CloudStickLiteLocalCatalogR1/"
V1 = b"CloudStick Lite local catalog synthetic v1\n"
V2 = b"CloudStick Lite local catalog synthetic v2\n"
APPROVED = {(BASE+name, n): (len(data), hashlib.sha256(data).hexdigest())
            for name, n, data in (("scan.txt", 1, V1), ("scan.txt", 2, V2), ("renamed.txt", 1, V2))}
NAMES = tuple(sorted({path for path, _ in APPROVED}))


def require(ok):
    if not ok:
        raise ValueError("catalog unavailable")


@contextmanager
def databases():
    """Launcher pins these mounts against host identities before transferring control."""
    parent = live.DATABASE.parent
    with ExitStack() as stack:
        directory = _directory(parent)
        stack.callback(os.close, directory)
        require(os.fstatvfs(directory).f_flag & os.ST_RDONLY)
        seen = set()
        connections = []
        for name in ("inventory.db", "state.db"):
            held = {}
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    fd = os.open(name+suffix, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
                except FileNotFoundError:
                    continue
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                key = (info.st_dev, info.st_ino)
                require(key not in seen and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                        and info.st_uid == 0 and not info.st_mode & 0o022
                        and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
                seen.add(key)
                held[suffix] = fd
            require("" in held and "-journal" not in held)
            with open(f"/proc/self/fd/{held['']}", "rb", buffering=0) as db:
                header = db.read(100)
            require(len(header) == 100 and header[:16] == b"SQLite format 3\0")
            if header[18:20] == b"\x02\x02":
                require(set(held) == {"", "-wal", "-shm"} and os.fstat(held["-shm"]).st_size >= 32768)
                # SQLite permits a checkpoint-truncated empty WAL. A nonempty
                # WAL must at least have a complete matching-format header.
                if os.fstat(held["-wal"]).st_size:
                    with open(f"/proc/self/fd/{held['-wal']}", "rb", buffering=0) as wal:
                        wh = wal.read(32)
                    page_size = int.from_bytes(header[16:18], "big")
                    require(len(wh) == 32 and wh[:4] in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83")
                            and int.from_bytes(wh[4:8], "big") == 3007000
                            and int.from_bytes(wh[8:12], "big") == (65536 if page_size == 1 else page_size))
            else:
                require(header[18:20] == b"\x01\x01" and set(held) == {""})
            conn = sqlite3.connect((parent/name).as_uri()+"?mode=ro", uri=True, timeout=.25)
            stack.callback(conn.close)
            connections.append(conn)
        yield connections


def model(*, qualification=True):
    """Production selection is available to trusted callers only. The activated entry always qualifies."""
    cutoff = live.load()
    require(cutoff["mode"] == "production")
    with databases() as pair:
        def generations():
            return tuple(db.execute("PRAGMA data_version").fetchone()[0] for db in pair)
        before = generations()
        snapshot = current_snapshot(*pair)
        # Use the eligibility audit's protected SQLite snapshot, collision checks and
        # O_PATH verification. No projection or accumulated retained descriptors.
        def collect(db, published, selection):
            require(selection == cutoff)
            versions = []
            digests = {}
            root = _directory(live.RETAINED)
            deadline = time.monotonic()+history.SECONDS
            try:
                history.check_catalog(db, published, selection, root, deadline)
                if not qualification:
                    history.inspect(db, published, selection, root, {}, deadline, listing=versions)
                    eligible_ids = {v.capture_id for v in versions if v.size <= 50 * 1024 * 1024}
                    versions = [v for v in versions if v.capture_id in eligible_ids]
                    rows = db.execute("SELECT capture_id,sha256 FROM versions LIMIT ?",
                                      (history.MAX_ENTRIES+1,))
                    total = 0
                    for row in rows:
                        total += 1
                        require(total <= history.MAX_ENTRIES and time.monotonic() < deadline)
                        if row["capture_id"] in eligible_ids:
                            digests[row["capture_id"]] = row["sha256"].lower()
                    return versions, digests, total
                # Count even unexpected or ineligible versions of the two approved paths.
                # Other rows enter only the existing selector's bounded collision checks.
                rows = db.execute("SELECT path,n,capture_id,size,sha256,captured_at FROM versions "
                                  "WHERE path COLLATE BINARY IN (?,?) LIMIT ?", (*NAMES, history.MAX_ENTRIES+1))
                total = 0
                for row in rows:
                    total += 1
                    require(total <= history.MAX_ENTRIES and time.monotonic() < deadline)
                    if APPROVED.get((row["path"], row["n"])) != (row["size"], row["sha256"]):
                        continue
                    with ExitStack() as held:
                        item, fd, _ = history.find_source(db, published, selection, root, held,
                                                          row["capture_id"], deadline)
                        require((item["path"], item["n"], item["size"], item["sha256"]) ==
                                (row["path"], row["n"], row["size"], row["sha256"]))
                        versions.append(history.Version(item["path"], item["n"], item["capture_id"],
                                                        row["captured_at"], os.fstat(fd).st_mtime_ns, item["size"]))
                        digests[item["capture_id"]] = item["sha256"]
                return versions, digests, total
            finally:
                os.close(root)

        versions, digests, total = history.audit.collect(collect)
        require(before == generations())
    entries = tuple(e for e in snapshot.entries if not qualification or e.path in NAMES)
    selected = replace(snapshot, entries=tuple(e for e in entries if not qualification or e.kind == "file"))
    observed = sum(e.kind == "file" or qualification for e in entries)
    view = CatalogFiles(selected, versions, bound_digests=digests)
    downloadable = sum(key.startswith("Current/") for key in view.files)
    counts = {"current_observed":observed, "current_downloadable":downloadable,
              "current_unsettled":sum(not e.settled for e in entries),
              "current_unavailable":observed-downloadable,
              "history_recorded":total, "history_downloadable":len(versions),
              "complete_available":snapshot.generation is not None,
              "newer_pending":snapshot.newer_pending, "newer_incomplete":snapshot.newer_incomplete}
    view.directory("Status")
    labels = ["Completed scan available" if counts["complete_available"] else "No completed scan available",
              f"Current files available - {downloadable}", f"Current files pending - {counts['current_unsettled']}",
              f"Settled files without eligible capture - {counts['current_unavailable']-counts['current_unsettled']}",
              f"Historical versions available - {len(versions)}",
              f"Historical versions unavailable - {total-len(versions)}"]
    if snapshot.newer_pending:
        labels.append("Newer scan pending")
    if snapshot.newer_incomplete:
        labels.append("Newer scan incomplete")
    for label in labels:
        view.directory("Status/"+label)
    return view, counts


class _InvalidCredential(ValueError):
    def __init__(self, code):
        self.code = code


def credential():
    path = Path(os.environ["CREDENTIALS_DIRECTORY"])/"catalog-basic"
    require(path.is_absolute())
    parent = live.private_parent(path)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        checks = (stat.S_ISREG(st.st_mode), st.st_uid == 0, st.st_nlink == 1,
                  stat.S_IMODE(st.st_mode) == 0o400, 0 < st.st_size <= 512,
                  bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY))
        for slot, valid in enumerate(checks):
            if not valid:
                raise _InvalidCredential(60 + slot)
        value = stream.read(513).removesuffix(b"\n")
    require(value.startswith(b"Basic "))
    raw = base64.b64decode(value[6:], validate=True)
    user, sep, password = raw.partition(b":")
    require(user and sep and len(password) >= 24 and all(32 <= c < 127 for c in raw))
    return value


def path_key(target):
    require(target.startswith(PREFIX) and "?" not in target and "#" not in target)
    raw = target[len(PREFIX):]
    require(not re.search(r"%(?![0-9a-fA-F]{2})|%2[fF]|%5[cC]", raw))
    path = unquote(raw.removesuffix("/"), errors="strict")
    if path:
        _parts(path)
    return path


def request(reader, sock, secret, load=model, *, guard):
    started = False
    method = b""
    def headers(status, size, content_type, extras=(), *, checked=False):
        nonlocal started
        if checked:
            guard()
        started = True
        lines = [f"HTTP/1.0 {status}", "Connection: close", "Cache-Control: no-store",
                 "X-Content-Type-Options: nosniff", "Content-Security-Policy: default-src 'none'; sandbox",
                 f"Content-Length: {size}", f"Content-Type: {content_type}", *extras, "", ""]
        sock.sendall("\r\n".join(lines).encode("ascii"))

    def response(status, data=b"", mime="text/plain", extras=(), *, checked=False):
        headers(status, len(data), mime, extras, checked=checked)
        if method != b"HEAD" and data:
            if checked:
                guard()
            sock.sendall(data)

    try:
        line = reader.readline(8193)
        require(len(line) <= 8192 and line.endswith(b"\r\n"))
        method, raw, protocol = line[:-2].split(b" ")
        require(protocol in (b"HTTP/1.0", b"HTTP/1.1"))
        values = {}
        count = 0
        while True:
            line = reader.readline(8193)
            count += len(line)
            require(count <= 16384 and len(line) <= 8192 and line.endswith(b"\r\n"))
            if line == b"\r\n":
                break
            name, sep, value = line[:-2].partition(b":")
            name = name.lower()
            require(sep and re.fullmatch(rb"[a-z0-9-]+", name) and name not in values)
            values[name] = value.strip(b" \t")
        if values.get(b"host") != HOST.encode() or not hmac.compare_digest(values.get(b"authorization", b""), secret):
            return response("401 Unauthorized", extras=('WWW-Authenticate: Basic realm="Catalog Files"',))
        if method not in (b"GET", b"HEAD"):
            return response("405 Method Not Allowed", extras=("Allow: GET, HEAD",))
        require(b"transfer-encoding" not in values and values.get(b"content-length", b"0") == b"0")
        path = path_key(raw.decode("ascii"))

    except (ValueError, ExportError, UnicodeError):
        return response("400 Bad Request")

    try:
        guard()
        view, counts = load()
        guard()
        if path == "status.json":
            return response("200 OK", json.dumps(counts, separators=(",", ":")).encode(), "application/json", checked=True)
        if path.split("/")[0] == "Current" and not counts["complete_available"]:
            return response("503 Service Unavailable", b"No completed inventory\n")
        if path in view.directories:
            if (path == "Current" and counts["current_observed"] and not counts["current_downloadable"]):
                return response("503 Service Unavailable", b"Observed files await eligible captures\n")
            return response("200 OK", view.listing(path), "text/html; charset=utf-8",
                            ("Link: </files/catalog/status.json>; rel=describedby",), checked=True)
        file = view.files.get(path)
        if file is None:
            stale = re.fullmatch(r"@[0-9a-f]{64}~.+", path.rpartition("/")[2])
            return response("409 Conflict" if stale else "404 Not Found")
        extra = ["Accept-Ranges: none", f'ETag: "{file.digest}"']
        # Rclone uses the HEAD disposition filename as its object key. Only
        # the attachment GET should supply the browser's original save name.
        if method == b"GET":
            basename = quote(file.path.rpartition("/")[2], safe="")
            extra.append(f"Content-Disposition: attachment; filename*=UTF-8''{basename}")
        if file.timestamp is not None:
            extra.append("Last-Modified: "+formatdate(file.timestamp, usegmt=True))
        status = "200 OK"
        if b"range" in values:
            if file.size == 0 or values[b"range"] not in (b"bytes=0-", f"bytes=0-{file.size-1}".encode()):
                return response("416 Range Not Satisfiable", extras=(f"Content-Range: bytes */{file.size}",))
            extra.append(f"Content-Range: bytes 0-{file.size-1}/{file.size}")
            status = "206 Partial Content"
        def begin(size):
            headers(status, size, "application/octet-stream", extra, checked=True)
        def write(chunk):
            guard()
            sock.sendall(chunk)
        if method == b"HEAD":
            begin(file.size)
        else:
            view.download(path, begin, write)
    except (OSError, sqlite3.Error, ValueError, ExportError, OverflowError, KeyError, TypeError, RuntimeError):
        if not started:
            response("503 Service Unavailable", b"Catalog or selected bytes could not be verified\n")
        # After the first chunk, closing before Content-Length is satisfied signals
        # failure; stream_selected withholds the final chunk until the digest matches.


def main(*, guard=None):
    require(callable(guard))
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--qualification", action="store_true", help="fixed synthetic selection (default)")
    modes.add_argument("--production", action="store_true", help="all eligible catalog rows")
    args = parser.parse_args()
    signal.alarm(45)
    with socket.socket(fileno=0) as sock:
        require(sock.family == socket.AF_INET and sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM
                and sock.getsockname() == ("127.0.0.1", 5582) and sock.getpeername()[0] == "127.0.0.1")
        sock.settimeout(5)
        with sock.makefile("rb") as reader:
            try:
                secret = credential()
            except _InvalidCredential as error:
                return error.code
            except (OSError, ValueError, KeyError, ExportError):
                return 95  # Credential validation
            request(reader, sock, secret, partial(model, qualification=not args.production), guard=guard)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError):
        raise SystemExit(1) from None
