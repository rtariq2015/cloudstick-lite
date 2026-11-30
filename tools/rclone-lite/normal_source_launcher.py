"""Explicit opt-in export entry; retains only the reviewed source invalidation watch."""
import os
from pathlib import Path
import sys
import stat
import uuid

# -I omits the script directory; only the fixed root-installed code is trusted.
sys.path.insert(0, "/opt/cloudstick-lite")

from live_launcher import compare_sources, open_fds, require, readonly
from catalog_watch import SourceWatch

DATABASES = ('state.db', 'inventory.db')
OPTIONAL = tuple(db + suffix for db in DATABASES for suffix in ('-wal', '-shm', '-journal'))
SOURCES = DATABASES + OPTIONAL + ('versions',)
# A new root-owned directory; never under published or History, never payload storage.
WRITABLE = ('/var/lib/cloudstick-lite/published',
            '/var/lib/cloudstick-lite/published/.transactions',
            '/var/lib/cloudstick-lite/locks/export.lock',
            '/var/lib/cloudstick-lite/current-view')


def invalidate():
    """Invalidate even when SQLite provenance fails, without importing app code.

    The new fixed metadata root must already exist with protected root ancestors.
    No source bytes or host namespace handles are consumed here.
    """
    root = '/var/lib/cloudstick-lite/current-view'
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open('/', flags)
    temporary = '.invalid-' + uuid.uuid4().hex
    try:
        for part in (None, *Path(root).parts[1:]):
            if part is not None:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
        output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o640, dir_fd=fd)
        try:
            data = b'{"unavailable":true}\n'
            require(os.write(output, data) == len(data))
            os.fchmod(output, 0o640)
            os.fsync(output)
        finally:
            os.close(output)
        os.replace(temporary, 'current.json', src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    require(os.environ.get('LISTEN_PID') == str(os.getpid())
            and os.environ.get('LISTEN_FDS') == '1'
            and os.environ.get('LISTEN_FDNAMES') == 'host-var'
            and open_fds() == {0, 1, 2, 3})
    invalidate()
    watch = SourceWatch(3, SOURCES)
    try:
        try:
            compare_sources(3, SOURCES, OPTIONAL, DATABASES)
            require(not any(Path('/var/cloudstick', db + '-journal').exists() for db in DATABASES))
            watch.check()
        finally:
            os.close(3)
            for key in tuple(os.environ):
                if key.startswith('LISTEN_'):
                    del os.environ[key]
        import live_export
        import normal_source
        live_export.verify_unit(normal_source=True)
        readonly(str(normal_source.CONFIG))
        result = live_export.publish(normal_source=True, watch=watch)
        watch.check()
        return result
    except BaseException:
        # Provenance failures cannot leave an older successful view eligible.
        invalidate()
        raise
    finally:
        watch.close()


if __name__ == '__main__':
    import json
    try:
        print(json.dumps(main(), sort_keys=True))
    except Exception:
        raise SystemExit('Normal source refused; protected preparation needs review.') from None
