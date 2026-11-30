"""Invalidate a request if any fixed SQLite source name changes inode or permissions.

A directory watch follows changes in the host directory, including a rename away
and back between checks. No host directory descriptor is retained by this guard.
"""
import ctypes
import errno
import os
import struct

EVENT = struct.Struct("=iIII")
ATTRIB = 0x4
MOVE_FROM_TO = 0xc0
CREATE_DELETE = 0x300
SELF_GONE = 0xc00
UNMOUNT = 0x2000
OVERFLOW = 0x4000
IGNORED = 0x8000
ONLYDIR = 0x01000000
MASK = ATTRIB | MOVE_FROM_TO | CREATE_DELETE | SELF_GONE | ONLYDIR


class SourceChanged(ValueError):
    pass


class SourceWatch:
    def __init__(self, host_var, names):
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "catalog watch unavailable")
        self.invalid = False
        self.watched = {}
        try:
            root = f"/proc/self/fd/{host_var}"
            for path, leaves in ((root, ("cloudstick",)), (root + "/cloudstick", names)):
                wd = libc.inotify_add_watch(self.fd, os.fsencode(path), MASK)
                if wd < 0 or wd in self.watched:
                    raise OSError(ctypes.get_errno() or errno.EINVAL, "catalog watch refused")
                self.watched[wd] = {os.fsencode(name) for name in leaves}
        except BaseException:
            self.close()
            raise

    def check(self):
        try:
            while not self.invalid:
                try:
                    events = os.read(self.fd, 65536)
                except BlockingIOError:
                    return
                if not events:
                    break
                offset = 0
                while offset < len(events):
                    wd, mask, _, length = EVENT.unpack_from(events, offset)
                    offset += EVENT.size
                    end = offset + length
                    if end > len(events):
                        raise SourceChanged("malformed catalog watch")
                    name = events[offset:end].rstrip(b"\0")
                    offset = end
                    if (wd not in self.watched or mask & (SELF_GONE | UNMOUNT | OVERFLOW | IGNORED)
                            or not name or name in self.watched[wd]):
                        raise SourceChanged("catalog source changed")
        except BaseException:
            self.invalid = True
            raise
        self.invalid = True
        raise SourceChanged("catalog watch unavailable")

    def close(self):
        os.close(self.fd)
        self.invalid = True
