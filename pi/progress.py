"""Measured file IO and rclone operations; no credentials or database access."""
import hashlib
import errno
import json
import math
import os
import queue
import stat
import subprocess
import threading
import time


def clean_stats(data):
    if not isinstance(data, dict):
        return {}
    return {k: v for k in ('bytes', 'totalBytes', 'speed', 'eta')
            if isinstance((v := data.get(k)), (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0}


class SourceReadError(OSError):
    """A positively identified, file-local source open/stat/read failure."""


def _source_io(operation, *args):
    try:
        return operation(*args)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ESTALE, errno.ENAMETOOLONG):
            raise SourceReadError(error.errno, 'capture source unavailable') from None
        raise


def source_stat(path):
    return _source_io(os.stat, path)


def hashes_measured(path, progress):
    sha, md5 = hashlib.sha256(), hashlib.md5()
    descriptor = type(path) is int
    stream = os.fdopen(os.dup(path), 'rb') if descriptor else _source_io(open, path, 'rb')
    with stream as source:
        if descriptor:
            source.seek(0)
        total, done = os.fstat(source.fileno()).st_size, 0
        progress(0, total)
        read = (lambda: source.read(1 << 20)) if descriptor else (lambda: _source_io(source.read, 1 << 20))
        for block in iter(read, b''):
            sha.update(block); md5.update(block); done += len(block)
            progress(done, total)
    return sha.hexdigest(), md5.hexdigest()


class CopyCleanupError(RuntimeError):
    """Ownership or durable cleanup is uncertain; the caller must stop."""


class _CreatedCopy:
    """Unpublished Linux inode: rejection closes it, never unlinks a pathname.

    O_TMPFILE is required; unsupported storage fails closed, with no named fallback.
    Capture permissions are fixed before any callback can see the descriptor.
    """
    def __init__(self, destination, *, readonly=False):
        self.parent, self.name = os.path.split(os.path.abspath(destination))
        self.directory = os.open(self.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.fd = None
        self.published = False
        try:
            self.fd = os.open('.', os.O_RDWR | os.O_TMPFILE,
                              0o600 if readonly else 0o666, dir_fd=self.directory)
            s = os.fstat(self.fd)
            self.identity = (s.st_dev, s.st_ino)
            if readonly:
                os.fchmod(self.fd, 0o444)  # Still anonymous and not exposed to callbacks.
        except BaseException:
            self.close()
            raise

    def verify(self):
        try:
            parent, pinned = os.stat(self.parent, follow_symlinks=False), os.fstat(self.directory)
            opened = os.fstat(self.fd)
            if (not stat.S_ISDIR(parent.st_mode)
                    or (parent.st_dev, parent.st_ino) != (pinned.st_dev, pinned.st_ino)
                    or not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != int(self.published)
                    or (opened.st_dev, opened.st_ino) != self.identity):
                raise CopyCleanupError('capture copy ownership changed; preserve for review')
            if self.published:
                entry = os.stat(self.name, dir_fd=self.directory, follow_symlinks=False)
                if (entry.st_dev, entry.st_ino) != self.identity or not stat.S_ISREG(entry.st_mode):
                    raise CopyCleanupError('published capture identity changed; preserve for review')
        except OSError:
            raise CopyCleanupError('capture copy ownership uncertain; preserve for review') from None

    def publish(self):
        self.verify()
        # linkat follows only our proc descriptor and never replaces a destination.
        # Linux open(2), O_TMPFILE documents this unprivileged publication method.
        os.link('/proc/self/fd/' + str(self.fd), self.name,
                dst_dir_fd=self.directory, follow_symlinks=True)
        self.published = True
        self.verify()
        os.fsync(self.directory)

    def discard(self):
        if self.fd is None:
            return
        if self.published or os.fstat(self.fd).st_nlink != 0:
            raise CopyCleanupError('named or aliased capture preserved for review')
        self.close()  # Kernel reclaims the unnamed inode; no check/unlink race.

    def close(self):
        fd, self.fd = self.fd, None
        directory, self.directory = self.directory, None
        try:
            if fd is not None:
                os.close(fd)
        finally:
            if directory is not None:
                os.close(directory)


def copy_measured(source, destination, progress, *, on_created=None):
    owned, complete = None, False
    try:
        with _source_io(open, source, 'rb') as src:
            total, done = _source_io(os.fstat, src.fileno()).st_size, 0
            owned = _CreatedCopy(destination, readonly=on_created is not None)
            # Ownership is available before the first callback or write.
            if on_created is not None:
                on_created(owned)
            with os.fdopen(os.dup(owned.fd), 'wb') as dst:
                progress(0, total)
                for block in iter(lambda: _source_io(src.read, 1 << 20), b''):
                    dst.write(block); done += len(block); progress(done, total)
                dst.flush(); os.fsync(dst.fileno())
        if on_created is None:
            owned.publish()
        complete = True
    except BaseException:
        if owned is not None:
            owned.discard()
        raise
    finally:
        if owned is not None and (not complete or on_created is None):
            owned.close()


def measured_command(args, progress, heartbeat, timeout):
    messages = queue.Queue(maxsize=100)
    # Only checksum output is collected; transfer diagnostics aren't logged or returned.
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    output = []

    def stderr_reader():
        for line in proc.stderr:
            try:
                record = json.loads(line)
                stats = clean_stats(record.get('stats')) if isinstance(record, dict) else {}
                if stats:
                    try: messages.put_nowait(stats)
                    except queue.Full: pass
            except (ValueError, TypeError): pass

    def stdout_reader():
        # md5sum output is tiny; bounded to prevent memory growth.
        for line in proc.stdout:
            if sum(map(len, output)) < 8192: output.append(line[:8192])

    threads = [threading.Thread(target=stderr_reader, daemon=True), threading.Thread(target=stdout_reader, daemon=True)]
    for thread in threads: thread.start()
    started = time.monotonic()
    try:
        while proc.poll() is None:
            if time.monotonic() - started > timeout: raise TimeoutError('operation timed out')
            try: progress(messages.get(timeout=0.25))
            except queue.Empty: pass
            heartbeat()
        for thread in threads: thread.join(timeout=2)
        while not messages.empty(): progress(messages.get_nowait())
        return proc.returncode, ''.join(output)
    finally:
        if proc.poll() is None: proc.kill(); proc.wait()
        for stream in (proc.stdout, proc.stderr): stream.close()
