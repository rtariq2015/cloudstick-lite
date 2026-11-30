#!/usr/bin/env python3
"""Publish committed retained copies, never the USB image, for Rclone to read.

Linux-only, standard library only. This is not a scanner-completion detector.
Existing publications are checked against their immutable manifest and structure;
they are not continuously rehashed. The publication tree must be exporter-owned.
"""

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import uuid


BUFFER_BYTES = 1024 * 1024
CONFIDENCE = "observed_copy_not_scanner_completion"
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class ExportError(Exception):
    """A deliberately path-free error suitable for a service boundary."""


def _absolute(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ExportError("absolute roots required")
    return path


def _parts(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ExportError("unsafe catalog identity")
    parts = value.split("/")
    if len(parts) > 128 or any(p in ("", ".", "..") for p in parts):
        raise ExportError("unsafe catalog identity")
    return parts


def _directory(path, *, create=False, mode=0o755):
    """Traverse even the configured root with no-follow directory handles."""
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=mode, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _regular(root_fd, parts):
    directory = os.dup(root_fd)
    fd = None
    try:
        for part in parts[:-1]:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], READ_FLAGS, dir_fd=directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ExportError("unsafe regular file")
        return fd, info
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise
    finally:
        os.close(directory)


def _identity(row):
    capture = row["capture_id"]
    if (not isinstance(capture, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", capture)):
        raise ExportError("unsafe catalog identity")
    _parts(row["path"])
    if (type(row["n"]) is not int or row["n"] < 1
            or type(row["size"]) is not int or row["size"] < 0
            or not isinstance(row["sha256"], str)
            or not re.fullmatch(r"[a-fA-F0-9]{64}", row["sha256"])):
        raise ExportError("unsafe catalog identity")
    return {"schema_version": 1, "capture_id": capture, "path": row["path"],
            "n": row["n"], "size": row["size"], "sha256": row["sha256"].lower(),
            "capture_confidence": CONFIDENCE}


def _source_parts(local, source_root):
    if not isinstance(local, str):
        raise ExportError("unsafe retained path")
    path = Path(local)
    if ".." in path.parts:
        raise ExportError("unsafe retained path")
    if path.is_absolute():
        try:
            local = path.relative_to(source_root).as_posix()
        except ValueError:
            raise ExportError("unsafe retained path") from None
    return _parts(local)


def _owned_directory(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ExportError("publication ownership required")


def _already_published(history_fd, identity):
    try:
        capture_fd = os.open(identity["capture_id"], DIRECTORY_FLAGS, dir_fd=history_fd)
    except FileNotFoundError:
        return False
    with contextlib.ExitStack() as stack:
        stack.callback(os.close, capture_fd)
        _owned_directory(capture_fd)
        if set(os.listdir(capture_fd)) != {"files", "metadata.json"}:
            raise ExportError("publication conflict")
        manifest_fd, info = _regular(capture_fd, ["metadata.json"])
        with os.fdopen(manifest_fd, "rb") as handle:
            if (info.st_uid != os.geteuid() or info.st_mode & 0o222
                    or info.st_size > 65536):
                raise ExportError("publication conflict")
            actual = json.loads(handle.read(65537))
        if actual != identity:
            raise ExportError("publication conflict")
        directory = os.open("files", DIRECTORY_FLAGS, dir_fd=capture_fd)
        stack.callback(os.close, directory)
        _owned_directory(directory)
        parts = _parts(identity["path"])
        for part in parts[:-1]:
            if set(os.listdir(directory)) != {part}:
                raise ExportError("publication conflict")
            directory = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
            stack.callback(os.close, directory)
            _owned_directory(directory)
        if set(os.listdir(directory)) != {parts[-1]}:
            raise ExportError("publication conflict")
        payload_fd, info = _regular(directory, parts[-1:])
        os.close(payload_fd)
        if (info.st_uid != os.geteuid() or info.st_size != identity["size"]
                or info.st_mode & 0o222):
            raise ExportError("publication conflict")
    return True


def _rename_no_replace(source_fd, source, destination_fd, destination):
    """Plain rename can replace empty directories; Linux NOREPLACE cannot."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise ExportError("atomic publication unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                       ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), destination_fd,
              os.fsencode(destination), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, "atomic publication failed")


def _source_signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_nlink)


def _publish(source_fd, source_parts, history_fd, staging_fd, identity):
    name = "capture-" + uuid.uuid4().hex
    os.mkdir(name, mode=0o700, dir_fd=staging_fd)
    renamed = False
    try:
        with contextlib.ExitStack() as stack:
            stage_fd = os.open(name, DIRECTORY_FLAGS, dir_fd=staging_fd)
            stack.callback(os.close, stage_fd)
            directories = [stage_fd]
            directory = stage_fd
            parts = ["files"] + _parts(identity["path"])
            for part in parts[:-1]:
                os.mkdir(part, mode=0o700, dir_fd=directory)
                directory = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
                stack.callback(os.close, directory)
                directories.append(directory)
            retained_fd, before = _regular(source_fd, source_parts)
            with os.fdopen(retained_fd, "rb", buffering=0) as retained:
                if before.st_size != identity["size"]:
                    raise ExportError("retained identity mismatch")
                output_fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                    | os.O_NOFOLLOW | os.O_CLOEXEC,
                                    0o600, dir_fd=directory)
                with os.fdopen(output_fd, "wb") as output:
                    digest = hashlib.sha256()
                    size = 0
                    while True:
                        chunk = retained.read(min(BUFFER_BYTES, identity["size"] - size + 1))
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > identity["size"]:
                            raise ExportError("retained identity mismatch")
                        digest.update(chunk)
                        output.write(chunk)
                    if (size != identity["size"] or digest.hexdigest() != identity["sha256"]
                            or _source_signature(before) != _source_signature(os.fstat(retained.fileno()))):
                        raise ExportError("retained identity mismatch")
                    output.flush()
                    os.fchmod(output.fileno(), 0o444)
                    os.fsync(output.fileno())
            metadata_fd = os.open("metadata.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                  | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=stage_fd)
            with os.fdopen(metadata_fd, "w", encoding="utf-8") as metadata:
                json.dump(identity, metadata, sort_keys=True, ensure_ascii=True)
                metadata.write("\n")
                metadata.flush()
                os.fchmod(metadata.fileno(), 0o444)
                os.fsync(metadata.fileno())
            for fd in reversed(directories):
                os.fchmod(fd, 0o755)
                os.fsync(fd)
            _rename_no_replace(staging_fd, name, history_fd, identity["capture_id"])
            renamed = True
            os.fsync(history_fd)
            os.fsync(staging_fd)
    finally:
        if not renamed:
            shutil.rmtree(name, dir_fd=staging_fd)


def _mount_id(fd):
    # Bind mounts of the same filesystem share st_dev but rename returns EXDEV.
    lines = Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
    ids = [line.split(":", 1)[1].strip() for line in lines if line.startswith("mnt_id:")]
    if len(ids) != 1 or not re.fullmatch("[0-9]+", ids[0]) or int(ids[0]) <= 0:
        raise ExportError("mount identity unavailable")
    return int(ids[0])


def export_batch(database, source_root, published_root, staging_root, *, limit=20,
                 lock_file=None, selection=None):
    """Return published/skipped/failed counts without exposing names or paths.

    At most ``limit`` unpublished or conflicting rows are attempted. Matching
    immutable publications are skipped without reading the retained source, so
    repeated batches progress through history. Only SQLite-committed rows with
    capture IDs are considered. Orphan files are never scanned or reported.
    """
    if type(limit) is not int or limit < 1:
        raise ExportError("invalid batch limit")
    database, source_root, published_root, staging_root = map(
        _absolute, (database, source_root, published_root, staging_root))
    live = selection is not None
    if live:
        from reader_view import PUBLISHED, TRANSACTIONS, LOCK, OLD_STAGE
        if (published_root != PUBLISHED or staging_root != PUBLISHED / TRANSACTIONS
                or lock_file != LOCK):
            raise ExportError("unexpected live publication layout")
    roots = (source_root, published_root) if live else (source_root, published_root, staging_root)
    if any(a == b or a in b.parents or b in a.parents
           for i, a in enumerate(roots) for b in roots[i + 1:]):
        raise ExportError("roots must be separate")
    lock_file = _absolute(lock_file or published_root.parent / "control" / "export.lock")
    if published_root in lock_file.parents or source_root in lock_file.parents:
        raise ExportError("lock must remain private")
    if selection is not None:
        from live_export import validate
        validate(selection)
        if str(database) != selection["database"] or str(source_root) != selection["retained_root"]:
            raise ExportError("live bridge roots changed")
    counts = {"published": 0, "skipped": 0, "failed": 0}
    try:
        with contextlib.ExitStack() as stack:
            lock_parent = _directory(lock_file.parent, create=not live, mode=0o750)
            stack.callback(os.close, lock_parent)
            lock_fd = os.open(lock_file.name, os.O_RDWR | (0 if live else os.O_CREAT) | os.O_NOFOLLOW
                              | os.O_CLOEXEC, 0o640, dir_fd=lock_parent)
            stack.callback(os.close, lock_fd)
            lock_info = os.fstat(lock_fd)
            catalog_info = os.stat(database, follow_symlinks=False)
            if not stat.S_ISREG(catalog_info.st_mode):
                raise ExportError("unsafe catalog")
            if (lock_info.st_dev, lock_info.st_ino) == (catalog_info.st_dev, catalog_info.st_ino):
                raise ExportError("catalog and lock must be separate")
            if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
                raise ExportError("unsafe lock")
            if selection is not None and [catalog_info.st_dev, catalog_info.st_ino] != selection["catalog_identity"]:
                raise ExportError("live catalog replaced")
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            source_fd = _directory(source_root)
            stack.callback(os.close, source_fd)
            if selection is not None:
                retained_info = os.fstat(source_fd)
                if [retained_info.st_dev, retained_info.st_ino] != selection["retained_identity"]:
                    raise ExportError("live retained root replaced")
            published_fd = _directory(published_root, create=not live)
            stack.callback(os.close, published_fd)
            _owned_directory(published_fd)
            if live:
                if set(os.listdir(published_fd)) != {"History", TRANSACTIONS}:
                    raise ExportError("unexpected live publication layout")
                old = _directory(OLD_STAGE)
                stack.callback(os.close, old)
                old_info = os.fstat(old)
                if (old_info.st_uid != os.geteuid() or stat.S_IMODE(old_info.st_mode) != 0o700
                        or os.listdir(old)):
                    raise ExportError("legacy staging requires review")
                staging_fd = os.open(TRANSACTIONS, DIRECTORY_FLAGS, dir_fd=published_fd)
            else:
                staging_fd = _directory(staging_root, create=True, mode=0o700)
            stack.callback(os.close, staging_fd)
            private = os.fstat(staging_fd)
            if (private.st_uid != os.geteuid() or private.st_mode & 0o077
                    or private.st_dev != os.fstat(published_fd).st_dev):
                raise ExportError("private staging on publication filesystem required")
            # Interrupted payloads remain private recovery evidence. Never delete an
            # unknown previous attempt, and never allocate another copy over it.
            if live and (stat.S_IMODE(private.st_mode) != 0o700 or os.listdir(staging_fd)):
                raise ExportError("live staging requires review")
            with os.scandir(staging_fd) as entries:
                if any(entry.name.startswith("capture-") for entry in entries):
                    raise ExportError("abandoned staging requires review")
            catalog_key = [catalog_info.st_dev, catalog_info.st_ino]
            # The existing private lock also holds a non-authoritative retry cursor.
            # Torn/old cursor data merely restarts bounded attempts, never acceptance.
            os.lseek(lock_fd, 0, os.SEEK_SET)
            try:
                cursor_record = json.loads(os.read(lock_fd, 513))
                cursor = cursor_record["rowid"]
                if (cursor_record["catalog"] != catalog_key or type(cursor) is not int
                        or not 0 <= cursor <= 9223372036854775807):
                    cursor = 0
            except (ValueError, TypeError, KeyError):
                cursor = 0
            last_position = cursor
            created_history = False
            if not live:
                try:
                    os.mkdir("History", mode=0o755, dir_fd=published_fd)
                    created_history = True
                except FileExistsError:
                    pass
            history_fd = os.open("History", DIRECTORY_FLAGS, dir_fd=published_fd)
            stack.callback(os.close, history_fd)
            _owned_directory(history_fd)
            if live and _mount_id(staging_fd) != _mount_id(history_fd):
                raise ExportError("transaction and History mount identities differ")
            if created_history:
                os.fchmod(history_fd, 0o755)
            os.fsync(published_fd)
            if not stat.S_ISREG(os.stat(database, follow_symlinks=False).st_mode):
                raise ExportError("unsafe catalog")
            with contextlib.closing(sqlite3.connect(database.as_uri() + "?mode=ro",
                                                    uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                condition = "capture_id IS NOT NULL AND capture_id != ''"
                parameters = []
                if selection is not None:
                    from live_export import validate, QUALIFICATION_PATHS
                    validate(selection)
                    if db.execute("SELECT coalesce(max(rowid),0) FROM versions").fetchone()[0] < selection["after_rowid"]:
                        raise ExportError("live catalog regressed")
                    condition += " AND rowid > ?"
                    parameters.append(selection["after_rowid"])
                    if selection["mode"] == "qualification":
                        condition += " AND path IN (?,?)"
                        parameters.extend(QUALIFICATION_PATHS)
                # Qualification restrictions are in SQL before any row is fetched.
                rows = db.execute("SELECT rowid AS export_rowid, capture_id, path, n, local, size, sha256 FROM versions "
                                  "WHERE " + condition + " ORDER BY (rowid <= ?), rowid", parameters + [cursor])
                for row in rows:
                    if counts["published"] + counts["failed"] >= limit:
                        break
                    if selection is not None:
                        validate(selection)
                    last_position = row["export_rowid"]
                    try:
                        identity = _identity(row)
                        if _already_published(history_fd, identity):
                            counts["skipped"] += 1
                            continue
                        parts = _source_parts(row["local"], source_root)
                        _publish(source_fd, parts, history_fd, staging_fd, identity)
                        counts["published"] += 1
                    except (OSError, ValueError, TypeError, ExportError):
                        counts["failed"] += 1
            if last_position != cursor:
                record = json.dumps({"catalog": catalog_key, "rowid": last_position}).encode()
                os.lseek(lock_fd, 0, os.SEEK_SET)
                os.ftruncate(lock_fd, 0)
                if os.write(lock_fd, record) != len(record):
                    raise ExportError("cursor write failed")
                os.fsync(lock_fd)
        return counts
    except (OSError, ValueError, TypeError, sqlite3.Error):
        raise ExportError("export batch unavailable") from None


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ExportError("invalid command options")


def main(argv=None):
    parser = _Parser(description=__doc__)
    for name in ("database", "source-root", "published-root", "staging-root"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--lock-file")
    parser.add_argument("--limit", type=int, default=20)
    try:
        args = parser.parse_args(argv)
        result = export_batch(args.database, args.source_root, args.published_root,
                              args.staging_root, limit=args.limit, lock_file=args.lock_file)
        print(json.dumps(result, sort_keys=True))
        return 1 if result["failed"] else 0
    except ExportError as exc:
        if str(exc) == "abandoned staging requires review":
            print('{"error":"abandoned_staging_requires_review"}')
        else:
            print('{"error":"export_unavailable"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
