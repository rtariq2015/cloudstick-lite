"""Private ordinary Current trees for normal_layout, never retained hard links.

Controller/export locks serialize construction. Production state is service-owned
0700 below a root-protected parent; attempts is service-owned 0700. Each UUID
.current (or .history-current) tree is 0500, with 0400 nlink=1 streamed copies.
Only the controller UID may write/chmod it. The EXISTING rcd needs a read-only
bind of this same attempts path in its private namespace, running with read access
as that UID. No new daemon, privilege helper, watcher or persistent process.
The root exporter's current-view/current.json remains separate root-owned metadata.

Durable manifests pin descriptors, complete paths and bytes across asynchronous
jobs. Only explicit retired manifests in a successful receipt may be removed;
unknown/failed attempts are never discovered or pruned by a directory scan.
2048 rows / 4 MiB metadata / 15 seconds per operation; payload is streamed at 1 MiB.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from backup import SafeError
from current_inventory import MAX_BYTES, MAX_ROWS, SECONDS
from export_committed import (_directory, _parts, _regular, _source_signature,
                              DIRECTORY_FLAGS, ExportError)


def require(ok):
    if not ok:
        raise SafeError('normal_current_changed')


def budget(deadline):
    if time.monotonic() >= deadline:
        raise SafeError('normal_source_deadline')


def owned(info, mode):
    require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == mode)


def parent(path):
    require(path.is_absolute() and '..' not in path.parts and path.parent.name == 'attempts'
            and re.fullmatch(r'[a-f0-9]{32}\.(?:history-)?current', path.name))
    fd = _directory(path.parent)
    try:
        owned(os.fstat(fd), 0o700)
        return fd
    except BaseException:
        os.close(fd)
        raise


def entries(root, view, deadline):
    """Descriptor traversal; never follow links, even during inventory or removal."""
    expected = dict.fromkeys(view['directories'], 'directory')
    expected.update(dict.fromkeys(view['files'], 'file'))
    require(len(expected) == len(view['directories']) + len(view['files']) <= MAX_ROWS)
    found = {}
    def walk(fd, prefix):
        budget(deadline)
        owned(os.fstat(fd), 0o500)
        found[prefix] = list(_source_signature(os.fstat(fd)))
        for name in os.listdir(fd):
            budget(deadline)
            path = prefix + '/' + name if prefix else name
            _parts(path)
            kind = expected.get(path)
            require(kind is not None)
            if kind == 'directory':
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
                try:
                    walk(child, path)
                finally:
                    os.close(child)
            else:
                file, info = _regular(fd, [name])
                os.close(file)
                owned(info, 0o400)
                found[path] = list(_source_signature(info))
    walk(root, '')
    require(set(found) == {''} | set(expected))
    return found


def validate(path, view, manifest, *, hash_bytes=True, deadline=None):
    deadline = deadline if deadline is not None else time.monotonic() + SECONDS
    base = parent(path)
    try:
        root = os.open(path.name, DIRECTORY_FLAGS, dir_fd=base)
        try:
            require(entries(root, view, deadline) == manifest)
            for name, item in view['files'].items():
                budget(deadline)
                fd, info = _regular(root, _parts(name))
                with os.fdopen(fd, 'rb', buffering=0) as stream:
                    require(list(_source_signature(info)) == manifest[name] and info.st_size == item['size'])
                    if hash_bytes:
                        digest = hashlib.sha256()
                        while chunk := stream.read(1 << 20):
                            budget(deadline)
                            digest.update(chunk)
                        require(digest.hexdigest() == item['sha256'])
                    require(list(_source_signature(os.fstat(stream.fileno()))) == manifest[name])
            require(entries(root, view, deadline) == manifest)
        finally:
            os.close(root)
    except (ExportError, ValueError, KeyError, TypeError):
        raise SafeError('normal_current_changed') from None
    finally:
        os.close(base)


def materialize(source, path, view):
    """Caller holds controller + export lock and validates publication provenance.

    Failure intentionally leaves the partial UUID tree for reviewed recovery.
    Never expose a partial tree to rclone; return only after complete readback.
    """
    deadline = time.monotonic() + SECONDS
    require(len(view['files']) + len(view['directories']) <= MAX_ROWS
            and len(json.dumps(view).encode()) <= MAX_BYTES)
    base = parent(path)
    history = root = None
    try:
        history = _directory(source / 'History')
        os.mkdir(path.name, mode=0o700, dir_fd=base)
        root = os.open(path.name, DIRECTORY_FLAGS, dir_fd=base)
        for name in sorted(view['directories'], key=lambda p: (p.count('/'), p)):
            budget(deadline)
            parts = _parts(name)
            directory = os.dup(root)
            try:
                for component in parts[:-1]:
                    child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
                    os.close(directory)
                    directory = child
                os.mkdir(parts[-1], mode=0o700, dir_fd=directory)
            finally:
                os.close(directory)
        for name, item in view['files'].items():
            budget(deadline)
            parts = _parts(name)
            fd, info = _regular(history, [item['capture_id'], 'files', *parts])
            with os.fdopen(fd, 'rb', buffering=0) as incoming:
                require(not info.st_mode & 0o222 and info.st_size == item['size']
                        and list(_source_signature(info)) == item['fingerprint'])
                directory = os.dup(root)
                try:
                    for component in parts[:-1]:
                        child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
                        os.close(directory)
                        directory = child
                    out = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                  0o600, dir_fd=directory)
                    with os.fdopen(out, 'wb', buffering=0) as outgoing:
                        digest = hashlib.sha256()
                        while chunk := incoming.read(1 << 20):
                            budget(deadline)
                            require(outgoing.write(chunk) == len(chunk))
                            digest.update(chunk)
                        require(digest.hexdigest() == item['sha256']
                                and _source_signature(info) == _source_signature(os.fstat(incoming.fileno())))
                        os.fchmod(outgoing.fileno(), 0o400)
                        os.fsync(outgoing.fileno())
                finally:
                    os.close(directory)
        for name in sorted(view['directories'], key=lambda p: -p.count('/')):
            directory = os.dup(root)
            try:
                for component in _parts(name):
                    child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
                    os.close(directory)
                    directory = child
                os.fchmod(directory, 0o500)
                os.fsync(directory)
            finally:
                os.close(directory)
        os.fchmod(root, 0o500)
        os.fsync(root)
        os.fsync(base)
        manifest = entries(root, view, deadline)
        validate(path, view, manifest, deadline=deadline)
        return manifest
    except (ExportError, ValueError, KeyError, TypeError):
        raise SafeError('normal_current_changed') from None
    finally:
        if root is not None:
            os.close(root)
        if history is not None:
            os.close(history)
        os.close(base)


def retire(state, record, pinned):
    """Delete one explicitly retired complete tree; refuse all unexpected objects.

    Never call while any in-flight attempt exists. A partial cleanup is evidence
    requiring review, rather than a reason to relax descriptor checks or recurse.
    """
    path = Path(record['source_fs'])
    require(path.parent == state / 'attempts' and str(path) not in pinned)
    view, manifest = record['view'], record['current_manifest']
    validate(path, view, manifest, hash_bytes=False)
    deadline = time.monotonic() + SECONDS
    base = parent(path)
    root = None
    try:
        root = os.open(path.name, DIRECTORY_FLAGS, dir_fd=base)
        def remove(fd, prefix):
            budget(deadline)
            require(list(_source_signature(os.fstat(fd))) == manifest[prefix])
            os.fchmod(fd, 0o700)
            for name in os.listdir(fd):
                budget(deadline)
                relative = prefix + '/' + name if prefix else name
                require(relative in manifest)
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                require(list(_source_signature(info)) == manifest[relative])
                if relative in view['directories']:
                    child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
                    try:
                        remove(child, relative)
                    finally:
                        os.close(child)
                    os.rmdir(name, dir_fd=fd)
                else:
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                    os.unlink(name, dir_fd=fd)
            os.fsync(fd)
        remove(root, '')
        require(os.stat(path.name, dir_fd=base, follow_symlinks=False).st_ino == os.fstat(root).st_ino)
        os.rmdir(path.name, dir_fd=base)
        os.fsync(base)
    finally:
        if root is not None:
            os.close(root)
        os.close(base)
