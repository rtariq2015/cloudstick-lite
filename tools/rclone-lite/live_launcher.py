"""Stdlib-only trusted OpenFile consumer; run with Python -I -S before app imports."""

import contextlib
import errno
import fcntl
import os
from pathlib import Path
import stat

PATH_FLAGS = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
SOURCE_NAMES = ("state.db", "state.db-wal", "state.db-shm", "versions")
WRITABLE = ("/var/lib/cloudstick-lite/published", "/var/lib/cloudstick-lite/published/.transactions",
            "/var/lib/cloudstick-lite/locks/export.lock")


def require(condition):
    if not condition:
        raise ValueError("private namespace boundary failed")


def identity(info):
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_uid, info.st_gid, info.st_nlink


def trusted(info, directory=False):
    require((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and info.st_uid == 0 and not info.st_mode & 0o022
            and (directory or info.st_nlink == 1))


def open_fds():
    # listdir's transient enumeration fd is closed before the fstat checks.
    result = set()
    for name in os.listdir("/proc/self/fd"):
        if name.isdigit():
            try:
                os.fstat(int(name))
                result.add(int(name))
            except OSError as error:
                require(error.errno == errno.EBADF)
    return result


def validate_sources():
    """Compare host O_PATH objects to final private mounts before SQLite opens bytes."""
    require(os.environ.get("LISTEN_PID") == str(os.getpid())
            and os.environ.get("LISTEN_FDS") == "1"
            and os.environ.get("LISTEN_FDNAMES") == "host-var"
            and open_fds() == {0, 1, 2, 3})
    compare_sources(3, SOURCE_NAMES, ("state.db-wal", "state.db-shm"), ("state.db",))


def compare_sources(host_fd, names, optional, databases):
    """Bind fixed host objects to their private mount identities without reading payloads."""
    require(fcntl.fcntl(host_fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)
    with contextlib.ExitStack() as stack:
        host_var = os.fstat(host_fd)
        trusted(host_var, True)
        private_var = os.open("/var", PATH_FLAGS | os.O_DIRECTORY)
        stack.callback(os.close, private_var)
        require(identity(host_var) == identity(os.fstat(private_var)))
        host = os.open("cloudstick", PATH_FLAGS | os.O_DIRECTORY, dir_fd=host_fd)
        stack.callback(os.close, host)
        host_info = os.fstat(host)
        trusted(host_info, True)
        private = os.open("cloudstick", PATH_FLAGS | os.O_DIRECTORY, dir_fd=private_var)
        stack.callback(os.close, private)
        trusted(os.fstat(private), True)
        require(identity(host_info) != identity(os.fstat(private)))  # Must be masked.
        seen = set()
        present = set()
        opened = []
        for name in names:
            pair = []
            for directory in (host, private):
                try:
                    fd = os.open(name, PATH_FLAGS, dir_fd=directory)
                except FileNotFoundError:
                    pair.append(None)
                    continue
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                trusted(info, name == "versions")
                pair.append(info)
            require((pair[0] is None) == (pair[1] is None))
            if pair[0] is None:
                require(name in optional)
                continue
            require(identity(pair[0]) == identity(pair[1]))
            key = (pair[0].st_dev, pair[0].st_ino)
            require(key not in seen)
            seen.add(key)
            present.add(name)
            opened.append((name, identity(pair[0])))
        for db in databases:
            require((db + "-wal" in present) == (db + "-shm" in present))
        # Catch checkpoint/replacement races between the individual opens. Changes
        # to file bytes are governed by SQLite's normal read-only WAL transaction.
        for name, expected in opened:
            require(identity(os.stat(name, dir_fd=host, follow_symlinks=False)) == expected)
        for name in set(names) - present:
            try:
                os.stat(name, dir_fd=host, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise ValueError("optional source changed")
    # All derived host handles closed; caller closes the single activation fd.


def readonly(path):
    require(bool(os.statvfs(path).f_flag & os.ST_RDONLY))


def denied(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as error:
        require(error.errno in (errno.EACCES, errno.EPERM, errno.ENOENT))
        return
    os.close(fd)
    raise ValueError("private path readable")


def self_check(unit_definition, *, sources=SOURCE_NAMES, writable=WRITABLE, extra_fds=()):
    """Runs in the final Python worker, not an outer ExecStartPre namespace."""
    require(open_fds() <= {0, 1, 2, *extra_fds} and not any(key.startswith("LISTEN_") for key in os.environ))
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require(all(int(status[key].strip(), 16) == 0 for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
            and status["NoNewPrivs"].strip() == "1")
    require(set(os.listdir("/sys/class/net")) == {"lo"})
    for line in unit_definition.splitlines():
        if line.startswith("InaccessiblePaths="):
            for path in line.split("=", 1)[1].split():
                denied(path.lstrip("-"))
    denied("/root")
    denied("/var/cloudstick/upload-policy.json")
    require(set(os.listdir("/var/cloudstick")) <= set(sources))
    source_keys = set()
    for name in sources:
        path = "/var/cloudstick/" + name
        try:
            info = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            require(name.endswith(("-wal", "-shm", "-journal")))
            continue
        trusted(info, name == "versions")
        readonly(path)
        source_keys.add((info.st_dev, info.st_ino))
    readonly("/var/lib/cloudstick-lite/staging")
    readonly("/etc/cloudstick-lite/live-export.json")
    readonly("/tmp")
    readonly("/var/tmp")
    lock = os.open(writable[2], os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o660
                and (info.st_dev, info.st_ino) not in source_keys)
        require(not os.statvfs(writable[2]).f_flag & os.ST_RDONLY)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in (*writable[:2], *writable[3:]):
            info = os.stat(path, follow_symlinks=False)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                    and (info.st_dev, info.st_ino) not in source_keys)
            require(not os.statvfs(path).f_flag & os.ST_RDONLY)
            # Anonymous probes prove real write access without adding browser rows
            # or touching a retained file/lock cursor. Unsupported filesystems stop.
            fd = os.open(path, os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600)
            try:
                require(os.write(fd, b"synthetic namespace probe\n") == 26)
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        os.close(lock)
    require(open_fds() <= {0, 1, 2, *extra_fds})


def main():
    try:
        validate_sources()
    finally:
        # Never import application code or exec a payload with a host namespace fd.
        for fd in open_fds() - {0, 1, 2}:
            os.close(fd)
        for key in tuple(os.environ):
            if key.startswith("LISTEN_"):
                del os.environ[key]
    require(open_fds() <= {0, 1, 2})
    os.execve("/usr/bin/python3", ["/usr/bin/python3", "-E", "-S",
              "/opt/cloudstick-lite/live_export.py", "--inside-worker"],
              {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        raise SystemExit("Private live exporter refused; source provenance or namespace needs review.") from None
