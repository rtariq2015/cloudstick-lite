"""Verify installer-attested bytes without starting a second Rclone process."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from backup import SafeError

VERSION = "rclone v1.76.0"
RECEIPT = "rclone.receipt.json"
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def checksum(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def write_receipt(binary, verified_checksum):
    """Called by the root installer only after official archive/version checks."""
    with binary.open("rb") as stream:
        if checksum(stream) != verified_checksum:
            raise ValueError("Installed binary does not match verified extraction.")
    value = {"schema_version": 1, "version": VERSION,
             "size": binary.stat().st_size, "sha256": verified_checksum}
    target = binary.with_name(RECEIPT)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fchmod(stream.fileno(), 0o644)
        os.fsync(stream.fileno())
    directory = os.open(binary.parent, DIRECTORY_FLAGS)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _directory_owned(info):
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise SafeError("binary_receipt_untrusted")


def _open_file(directory, name, mode):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                 dir_fd=directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != mode):
            raise SafeError("binary_receipt_untrusted")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def verify(binary):
    """Require root-protected, no-follow ancestors, executable and exact receipt."""
    binary = Path(binary)
    if not binary.is_absolute() or ".." in binary.parts or binary.name != "rclone":
        raise SafeError("binary_receipt_untrusted")
    try:
        with contextlib.ExitStack() as stack:
            directory = os.open("/", DIRECTORY_FLAGS)
            stack.callback(os.close, directory)
            _directory_owned(os.fstat(directory))
            for part in binary.parts[1:-1]:
                directory = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
                stack.callback(os.close, directory)
                _directory_owned(os.fstat(directory))
            receipt = stack.enter_context(_open_file(directory, RECEIPT, 0o644))
            data = receipt.read(4097)
            if len(data) > 4096:
                raise SafeError("binary_receipt_invalid")
            value = json.loads(data)
            if (not isinstance(value, dict)
                    or set(value) != {"schema_version", "version", "size", "sha256"}
                    or type(value["schema_version"]) is not int or value["schema_version"] != 1
                    or value["version"] != VERSION or type(value["size"]) is not int
                    or not 0 < value["size"] < 200_000_000
                    or not isinstance(value["sha256"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"])):
                raise SafeError("binary_receipt_invalid")
            executable = stack.enter_context(_open_file(directory, binary.name, 0o755))
            before = os.fstat(executable.fileno())
            if before.st_size != value["size"] or checksum(executable) != value["sha256"]:
                raise SafeError("binary_receipt_mismatch")
            after = os.fstat(executable.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise SafeError("binary_receipt_mismatch")
    except (OSError, ValueError, TypeError, KeyError):
        raise SafeError("binary_receipt_unavailable") from None
