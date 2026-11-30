#!/usr/bin/python3 -I
"""Hand the desktop one locked read-only descriptor; run as the backup account."""
import contextlib
import fcntl
import os
import pwd
import socket
import stat
import sys

STATE = "/var/lib/cloudstick-lite/control"


def private_fd(name, directory=None):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory is None:
        flags |= os.O_DIRECTORY
    fd = os.open(name, flags, dir_fd=directory)
    st = os.fstat(fd)
    valid = (stat.S_ISDIR(st.st_mode) if directory is None else
             stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    mode = 0o700 if directory is None else 0o600
    if not valid or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != mode:
        os.close(fd)
        raise ValueError("unexpected state permissions")
    return fd


def grant(peer, state):
    with contextlib.ExitStack() as stack:
        directory = private_fd(state)
        stack.callback(os.close, directory)
        fd = private_fd("controller.lock", directory)
        stack.callback(os.close, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            peer.sendall(b"B")
            return
        flight = private_fd("in-flight.json", directory)
        stack.callback(os.close, flight)
        # The installed controller atomically publishes JSON null after completion.
        # Missing, malformed or nonempty state always prevents desktop transfer.
        if os.read(flight, 16).strip() != b"null" or os.read(flight, 1):
            peer.sendall(b"B")
            return
        socket.send_fds(peer, [b"L"], [fd])


def main():
    if len(sys.argv) != 1 or os.geteuid() != pwd.getpwnam("cloudstick-lite").pw_uid:
        return 1
    with socket.socket(fileno=0) as peer:
        if peer.family != socket.AF_UNIX or peer.type != socket.SOCK_STREAM:
            return 1
        grant(peer, STATE)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, ValueError):
        sys.exit(1)
