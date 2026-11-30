"""Bounded appliance coordination; no USB/image or cloud-provider operations."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import uuid

POLICY_CAPABILITY = 'CLOUDSTICK_UPLOAD_POLICY_V1'


class ThreadDatabase:
    """One short-transaction SQLite connection/cache per worker thread."""
    def __init__(self, path):
        self.path = path
        self.local = threading.local()

    def connection(self):
        if not hasattr(self.local, 'connection'):
            db = sqlite3.connect(self.path, timeout=2)
            db.row_factory = sqlite3.Row
            db.execute('pragma cache_size=-1024')
            self.local.connection = db
        return self.local.connection

    def __getattr__(self, name):
        return getattr(self.connection(), name)


def committed_ids(db):
    """Add stable IDs without replacing rows, paths, queues or historical hashes."""
    if 'capture_id' not in {r[1] for r in db.execute('pragma table_info(versions)')}:
        db.execute('alter table versions add column capture_id text')
    for row in db.execute('select rowid from versions where capture_id is null'):
        db.execute('update versions set capture_id=? where rowid=? and capture_id is null',
                   (str(uuid.uuid4()), row[0]))
    db.execute('create unique index if not exists committed_capture_id on versions(capture_id)')
    db.commit()


class SeenCatalog:
    """Disk-backed quiet-window observations; does not retain a whole inventory in RAM."""
    def __init__(self, db):
        self.db = db
        db.execute('create table if not exists capture_observations(path text primary key,size int,mtime real,changed real,stable real,generation text)')
        db.commit()
        # Monotonic timestamps from a previous process/boot are never reused.
        self.generation = str(uuid.uuid4())
        self.pending = 0
        db.execute('delete from capture_observations')
        db.commit()

    def begin_scan(self):
        self.generation = str(uuid.uuid4())

    def get(self, path):
        row = self.db.execute('select size,mtime,changed,stable from capture_observations where path=?', (path,)).fetchone()
        self.db.execute('update capture_observations set generation=? where path=?', (self.generation, path))
        self.flush_batch()
        return tuple(row) if row else None

    def __setitem__(self, path, value):
        self.db.execute('insert or replace into capture_observations values(?,?,?,?,?,?)',
                        (path, *value, self.generation))
        self.flush_batch()

    def flush_batch(self):
        self.pending += 1
        if self.pending >= 64:
            self.db.commit()
            self.pending = 0

    def items(self):
        for row in self.db.execute('select path,size,mtime,changed,stable from capture_observations'):
            yield row[0], tuple(row[1:])

    def finish_scan(self, complete):
        if complete:
            self.db.execute('delete from capture_observations where generation!=?', (self.generation,))
        self.db.commit()


def durable_json(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class UploadsDisabled(RuntimeError):
    pass


class UploadPolicy:
    """Off is durable before cancellation; Applied follows uploader drain, not receipt."""
    def __init__(self, path, default=True, configured=True):
        self.path = Path(path)
        self.default = bool(default)
        self.configured = bool(configured)
        self.thread_lock = threading.Lock()

    @contextmanager
    def locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.thread_lock, self.path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def read(self):
        if not self.path.exists():
            return {'schema': 1, 'desired_enabled': self.default, 'desired_revision': 0,
                    'applied_enabled': None, 'applied_revision': None}
        if self.path.is_symlink() or self.path.stat().st_size > 4096:
            raise ValueError('Upload policy needs review')
        value = json.loads(self.path.read_text())
        if (not isinstance(value, dict) or type(value.get('schema')) is not int or value.get('schema') != 1 or type(value.get('desired_enabled')) is not bool
                or type(value.get('desired_revision')) is not int or value['desired_revision'] < 0
                or not (value.get('applied_enabled') is None or type(value['applied_enabled']) is bool)
                or not (value.get('applied_revision') is None or
                        type(value['applied_revision']) is int and 0 <= value['applied_revision'] <= value['desired_revision'])):
            raise ValueError('Upload policy needs review')
        return value

    def snapshot(self):
        with self.locked():
            return {**self.read(), 'cloud_configured': self.configured, 'capability': POLICY_CAPABILITY}

    def allowed(self):
        try:
            return self.snapshot()['desired_enabled'] and self.configured
        except (OSError, ValueError, TypeError):
            return False

    def request(self, enabled, revision):
        if type(enabled) is not bool or type(revision) is not int or revision < 0:
            raise ValueError('Invalid desired upload policy')
        with self.locked():
            value = self.read()
            if revision < value['desired_revision']:
                return
            if revision == value['desired_revision']:
                if enabled != value['desired_enabled']:
                    raise ValueError('Conflicting upload revision')
                return
            value.update(desired_enabled=enabled, desired_revision=revision)
            durable_json(self.path, value)

    def acknowledge_idle(self, error=None):
        with self.locked():
            value = self.read()
            # Called only by the uploader after all provider children have stopped.
            if value['desired_enabled'] and error:
                value.update(applied_enabled=False, applied_revision=None, error=error)
            elif value['desired_enabled'] and not self.configured:
                value.update(applied_enabled=False, applied_revision=None, error='cloud_unconfigured')
            else:
                value.update(applied_enabled=value['desired_enabled'],
                             applied_revision=value['desired_revision'], error=None)
            if self.read() != value:
                durable_json(self.path, value)


def apply_policy_mailbox(policy, path, origin, key_hash):
    """Only a configured authenticated reporting channel may supply desired state."""
    path = Path(path)
    if not origin or not path.exists():
        return
    if path.is_symlink() or path.stat().st_size > 4096:
        raise ValueError('Policy mailbox needs review')
    value = json.loads(path.read_text())
    if value.get('origin') != origin or value.get('key_hash') != key_hash:
        raise ValueError('Policy channel mismatch')
    policy.request(value['enabled'], value['revision'])
