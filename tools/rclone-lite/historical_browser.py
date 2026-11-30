"""Short-lived authenticated native Rclone browser for catalog-pinned history."""
import base64
import contextlib
import ctypes
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import os
from pathlib import Path
import re
import resource
import signal
import socket
import sys
import time

import binary_receipt
import historical_eligibility as history
from export_committed import _mount_id, _parts
from historical_browse_proof import PATH_FLAGS, signature

PORT = 5583
BINARY = Path("/opt/cloudstick-lite/bin/rclone")
LOGIN = Path("/run/credentials/cloudstick-lite-history.service/history-login")
ROOT = Path("/tmp")
FILES = ROOT/"history"
LIB = ctypes.CDLL(None, use_errno=True)
RDONLY, NOSUID, NODEV, NOEXEC = 1, 2, 4, 8
REMOUNT, BIND, REC, PRIVATE = 32, 4096, 16384, 1 << 18
SAFE = RDONLY | NOSUID | NODEV | NOEXEC


def need(ok):
    if not ok:
        raise ValueError("private historical browser unavailable")


def syscall(result):
    if result != 0:
        raise OSError(ctypes.get_errno(), "kernel boundary failed")


def mount(source, target, fs, flags, data=None):
    def arg(s):
        return None if s is None else os.fsencode(s)
    syscall(LIB.mount(arg(source), arg(target), arg(fs), ctypes.c_ulong(flags), arg(data)))


def isolate():
    old = os.stat("/proc/self/ns/mnt")
    syscall(LIB.unshare(0x00020000))  # CLONE_NEWNS
    need(not os.path.samestat(old, os.stat("/proc/self/ns/mnt")))
    mount(None, "/", None, REC | PRIVATE)
    with open("/proc/self/mountinfo") as f:
        for line in f:
            need(not any(tag.startswith(("shared:", "master:", "propagate_from:"))
                         for tag in line.split(" - ", 1)[0].split()[6:]))
    mount("tmpfs", ROOT, "tmpfs", NOSUID | NODEV | NOEXEC,
          "mode=0700,size=8m,nr_inodes=4096")


def fd_for(path, stack):
    fd = os.open(path, PATH_FLAGS)
    stack.callback(os.close, fd)
    return fd


def project(entries):
    FILES.mkdir(mode=0o755)
    mounts = set()
    with contextlib.ExitStack() as stack:
        top = fd_for(FILES, stack)
        for version, source, expected in entries:
            need(len(mounts) < history.MAX_PROJECTED and
                 fcntl.fcntl(source, fcntl.F_GETFL) & os.O_PATH and
                 signature(os.fstat(source)) == expected)
            parts = _parts(version.path)
            need(len(parts) <= 32 and type(version.version) is int and version.version >= 1)
            stamp = ("time-unknown" if version.captured_at is None else
                     datetime.fromtimestamp(version.captured_at, timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ"))
            dest = FILES.joinpath("v"+str(version.version), stamp, *parts)
            dest.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            dest.touch(mode=0o444, exist_ok=False)
            mount(f"/proc/self/fd/{source}", dest, None, BIND)
            mount(None, dest, None, REMOUNT | BIND | SAFE)
            with contextlib.ExitStack() as leaf:
                fd = fd_for(dest, leaf)
                mid = _mount_id(fd)
                need(mid not in mounts and mid not in (_mount_id(source), _mount_id(top))
                     and signature(os.fstat(fd)) == expected
                     and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
                mounts.add(mid)
        mount(None, ROOT, None, REMOUNT | SAFE)
        need(os.fstatvfs(top).f_flag & os.ST_RDONLY)
        for version, source, expected in entries:
            need(signature(os.fstat(source)) == expected)


def login_gate(listener, login):
    """Fixed Basic challenge; the first authorized GET activates native serving."""
    expected = b"Basic " + base64.b64encode(login)
    for _ in range(32):
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(2)
            request = bytearray()
            while b"\r\n\r\n" not in request and len(request) < 8192:
                chunk = conn.recv(8192-len(request))
                if not chunk:
                    break
                request.extend(chunk)
            lines = bytes(request).split(b"\r\n")
            auth = [line.split(b":", 1)[1].strip() for line in lines[1:]
                    if line.lower().startswith(b"authorization:")]
            allowed = (lines[0] == b"GET / HTTP/1.1" and lines[-2:] == [b"", b""] and
                       len(auth) == 1 and hmac.compare_digest(auth[0], expected))
            status = (b"303 See Other\r\nLocation: /" if allowed else
                      b'401 Unauthorized\r\nWWW-Authenticate: Basic realm="Private history"')
            conn.sendall(b"HTTP/1.1 " + status + b"\r\nCache-Control: no-store\r\n"
                         b"Content-Length: 0\r\nConnection: close\r\n\r\n")
            if allowed:
                return
    raise ValueError("private access refused")


def drop_privileges(last_cap):
    syscall(LIB.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
    for cap in range(last_cap+1):
        if LIB.prctl(23, cap, 0, 0, 0) == 1:  # PR_CAPBSET_READ
            syscall(LIB.prctl(24, cap, 0, 0, 0))
    syscall(LIB.prctl(28, 3, 0, 0, 0))  # SECBIT_NOROOT + lock, including exec
    header = (ctypes.c_uint32*2)(0x20080522, 0)
    empty = (ctypes.c_uint32*6)()
    syscall(LIB.capset(ctypes.byref(header), ctypes.byref(empty)))
    for cap in range(last_cap+1):
        need(LIB.prctl(23, cap, 0, 0, 0) == 0)


def serve(listener, binary, login, snapshot):
    isolate()
    user, password = login.decode("ascii").split(":")
    encoded = base64.b64encode(hashlib.sha1(password.encode()).digest()).decode()
    (ROOT/"login").write_text(f"{user}:{{SHA}}{encoded}\n")
    (ROOT/"config").touch(mode=0o400)
    with snapshot() as entries:
        project(entries)
    cap = int(Path("/proc/sys/kernel/cap_last_cap").read_text())
    need(0 < cap < 128)
    # Only the listening socket survives exec. The native executable itself
    # is pinned and CLOEXEC. Discard every other descriptor before chroot.
    exe = fcntl.fcntl(binary, fcntl.F_DUPFD_CLOEXEC, 5)
    os.dup2(listener.fileno(), 3, inheritable=True)
    os.set_inheritable(3, True)
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 3 and fd != exe:
            try:
                os.close(fd)
            except OSError:
                pass
    os.chdir(ROOT)
    os.chroot(".")
    os.chdir("/")
    drop_privileges(cap)
    signal.alarm(0)
    os.execve(exe, ["rclone", "serve", "http", "/history", "--config", "/config",
              "--addr", f"127.0.0.1:{PORT}", "--htpasswd", "/login", "--realm", "Private history",
              "--read-only", "--disable-zip", "--vfs-cache-mode", "off", "--buffer-size", "256K",
              "--response-header", "X-Content-Type-Options: nosniff", "--response-header", "Cache-Control: no-store",
              "--response-header", "Content-Security-Policy: sandbox allow-downloads; default-src 'none'; style-src 'unsafe-inline'",
              "--log-level", "ERROR"], {"HOME": "/", "LANG": "C", "LISTEN_PID": str(os.getpid()),
                                     "LISTEN_FDS": "1", "GOMAXPROCS": "2", "GOMEMLIMIT": "48MiB"})


@contextlib.contextmanager
def snapshot():
    entries = []
    with history.assessment(projection=entries):
        yield entries


def supervise(listener, binary, login, snapshot_factory):
    # Single-threaded sentinel owns the bounded lifetime and a single namespace child.
    parent = os.getpid()
    pid = os.fork()
    if pid == 0:
        try:
            syscall(LIB.prctl(1, signal.SIGKILL, 0, 0, 0))
            need(os.getppid() == parent)
            with open("/dev/null", "r+b", buffering=0) as sink:
                for fd in (0, 1, 2):
                    os.dup2(sink.fileno(), fd)
            signal.alarm(45)
            login_gate(listener, login)
            signal.alarm(30)
            serve(listener, binary, login, snapshot_factory)
        finally:
            os._exit(1)
    listener.close()
    reaped = False
    deadline = time.monotonic() + 300
    try:
        while time.monotonic() < deadline:
            ended, status = os.waitpid(pid, os.WNOHANG)
            if ended:
                reaped = True
                return int(os.waitstatus_to_exitcode(status) != 0)
            time.sleep(0.2)
    finally:
        if not reaped:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    return 0


def main():
    # Load a separate, protected credential supplied explicitly for this
    # private service. Do not consult controller, environment or cloud config.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    login = history.live.root_file(LOGIN, mode=0o400).removesuffix(b"\n")
    need(re.fullmatch(rb"history-reader:[A-Za-z0-9_-]{43}", login))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", PORT))
        listener.listen(8)
        fd = os.open(BINARY, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            binary_receipt.verify(BINARY)
            need(os.path.samestat(os.fstat(fd), BINARY.lstat()))
            return supervise(listener, fd, login, snapshot)
        finally:
            os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("Private historical browser unavailable.")
