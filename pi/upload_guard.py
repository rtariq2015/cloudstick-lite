"""Persistent uploads-Off start/downgrade guard, independent of restored software.

This guard never edits configuration, databases, USB images or retained files.
The installer retains it across software rollback; only known policy-aware source
hash sets can start while uploads are Off or policy integrity is uncertain.
"""
import configparser
import hashlib
import json
import re
from pathlib import Path
import sys
import os
import stat
import time
import fcntl

FILES = ('cloudstick_service.py', 'appliance_runtime.py', 'progress.py')
BASE = 'var/lib/cloudstick-policy'
DROPIN = 'etc/systemd/system/cloudstick.service.d/upload-policy.conf'
UNIT = '[Service]\nExecStartPre=/usr/bin/python3 -B /var/lib/cloudstick-policy/guard.py\n'
QUALIFICATION = 'var/lib/cloudstick-policy/qualification'
SCOPE_FILES = (*FILES, 'upload_guard.py')


class QualificationRefused(ValueError):
    """Fixed diagnostic only; never include a path, provider output or credential."""


class UploadQualification:
    """Optional root-armed, fail-closed synthetic gate. Never arms itself.

    Directory presence is the durable marker, including an empty/invalid directory.
    Removing it while this process runs cannot silently enable unrestricted work.
    Journal reservations survive restart and are charged before spawning a child.
    """
    def __init__(self, root=Path('/'), *, uid=0):
        self.root = Path(root)
        self.uid = uid
        self.directory = self.root / QUALIFICATION
        self.armed = os.path.lexists(self.directory)
        self.digest = None
        self.deadline = None

    def protected(self, path, limit):
        for p in (path, *path.parents):
            info = p.lstat()
            if stat.S_ISLNK(info.st_mode) or info.st_uid != self.uid or info.st_mode & 0o022:
                raise QualificationRefused('qualification_needs_review')
            if p == self.root:
                break
        with path.open('rb') as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise QualificationRefused('qualification_needs_review')
            data = source.read(limit + 1)
        if len(data) > limit:
            raise QualificationRefused('qualification_needs_review')
        return data

    def read(self, *, check_time=True):
        try:
            if os.path.lexists(self.directory) != self.armed:
                raise QualificationRefused('qualification_needs_review')
            if not self.armed:
                return None
            raw = self.protected(self.directory / 'scope.json', 16384)
            digest = hashlib.sha256(raw).hexdigest()
            if self.digest is not None and self.digest != digest:
                raise QualificationRefused('qualification_needs_review')
            p = json.loads(raw)
            if (not isinstance(p, dict) or set(p) != {'schema', 'id', 'created', 'expires',
                    'source_hashes', 'config_sha256', 'files', 'max_commands', 'max_bytes'}
                    or type(p['schema']) is not int or p['schema'] != 1
                    or not isinstance(p['id'], str) or not re.fullmatch(r'CS-UPLOAD-SCOPE-[A-Za-z0-9_-]{8,48}', p['id'])
                    or any(type(p[k]) is not int for k in ('created', 'expires', 'max_commands', 'max_bytes'))
                    or not 0 < p['expires'] - p['created'] <= 600
                    or not 1 <= p['max_commands'] <= 6 or not 1 <= p['max_bytes'] <= 6*1024*1024
                    or not isinstance(p['source_hashes'], dict) or set(p['source_hashes']) != set(SCOPE_FILES)
                    or any(not isinstance(v, str) or not re.fullmatch('[a-f0-9]{64}', v)
                           for v in (*p['source_hashes'].values(), p['config_sha256']))
                    or not isinstance(p['files'], list) or not 1 <= len(p['files']) <= 2):
                raise QualificationRefused('qualification_needs_review')
            seen = set()
            for row in p['files']:
                if (not isinstance(row, dict) or set(row) != {'path', 'n', 'size', 'sha256'}
                        or not isinstance(row['path'], str) or len(row['path']) > 512
                        or not row['path'].startswith('CloudStick-Qualification-')
                        or '\\' in row['path'] or any(ord(c) < 32 or ord(c) == 127 for c in row['path'])
                        or any(c in ('', '.', '..') for c in row['path'].split('/'))
                        or type(row['n']) is not int or row['n'] < 1
                        or type(row['size']) is not int or not 0 < row['size'] <= 1024*1024
                        or not isinstance(row['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', row['sha256'])
                        or (row['path'], row['n']) in seen):
                    raise QualificationRefused('qualification_needs_review')
                seen.add((row['path'], row['n']))
            if check_time and not p['created'] <= time.time() < p['expires']:
                raise QualificationRefused('qualification_expired')
            if check_time:
                if self.deadline is None:
                    self.deadline = time.monotonic() + p['expires'] - time.time()
                if time.monotonic() >= self.deadline:
                    raise QualificationRefused('qualification_expired')
            self.digest = digest
            if check_time:
                self.budget(p)
            return p
        except QualificationRefused:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            raise QualificationRefused('qualification_needs_review') from None

    def compatible(self, proposed=None):
        """Expiry blocks provider work, but compatible Off recovery can still start."""
        p = self.read(check_time=False)
        for name, expected in p['source_hashes'].items():
            relative = 'opt/cloudstick/' + name
            actual = (proposed[relative] if proposed is not None and relative in proposed else
                      hashlib.sha256(self.protected(self.root / relative, 2*1024*1024)).hexdigest())
            if actual != expected:
                return False
        return hashlib.sha256(self.protected(self.root / 'etc/cloudstick/cloudstick.conf', 65536)).hexdigest() == p['config_sha256']

    def check(self):
        return self.read()

    def budget(self, scope):
        journal = json.loads(self.protected(self.directory / 'budget.json', 4096))
        if (not isinstance(journal, dict) or set(journal) != {'scope_sha256', 'commands', 'bytes', 'last_time'}
                or journal['scope_sha256'] != self.digest
                or any(type(journal[k]) is not int for k in ('commands', 'bytes', 'last_time'))
                or not 0 <= journal['commands'] <= scope['max_commands']
                or not 0 <= journal['bytes'] <= scope['max_bytes']
                or not scope['created'] <= journal['last_time'] <= time.time()):
            raise QualificationRefused('qualification_needs_review')
        return journal

    def error(self):
        try:
            self.check()
            return None
        except QualificationRefused as error:
            return str(error)

    def candidates(self, db, attempts, now):
        p = self.check()
        if p is None:
            return db.execute("select * from versions where status in ('queued','failed','uploading','uploaded') and attempts<? and next_retry<=? limit 1",
                              (attempts, now)).fetchall()
        for expected in p['files']:
            row = db.execute('select * from versions where path=? and n=?', (expected['path'], expected['n'])).fetchone()
            if row is None or any(row[k] != expected[k] for k in expected):
                raise QualificationRefused('qualification_capture_changed')
            if row['status'] in ('queued', 'failed', 'uploading', 'uploaded') and row['attempts'] < attempts and row['next_retry'] <= now:
                return [row]
        return []

    def requeue(self, db):
        if not self.armed:
            db.execute("update versions set status='queued' where status in ('uploading','uploaded')")
        else:
            # Invalid scope leaves unrelated and selected rows unchanged, capture can start.
            try:
                p = self.check()
            except QualificationRefused:
                return
            for row in p['files']:
                db.execute("update versions set status='queued' where path=? and n=? and size=? and sha256=? and status in ('uploading','uploaded')",
                           (row['path'], row['n'], row['size'], row['sha256']))

    def command(self, row, args, progress, heartbeat, timeout, execute):
        p = self.check()
        if p is None:
            return execute(args, progress, heartbeat, timeout=timeout)
        try:
            if not self.compatible():
                raise QualificationRefused('qualification_needs_review')
            if not any(all(row[k] == expected[k] for k in expected) for expected in p['files']):
                raise QualificationRefused('qualification_capture_changed')
            local = Path(row['local'])
            resolved = local.resolve(strict=True)
            resolved.relative_to((self.root / 'var/cloudstick/versions').resolve(strict=True))
            if local != resolved:
                raise QualificationRefused('qualification_capture_changed')
            # Verify only a committed retained copy, with bounded reads; never the image.
            for path in (local, *local.parents):
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode) or info.st_uid != self.uid or info.st_mode & 0o022:
                    raise QualificationRefused('qualification_capture_changed')
                if path == self.root:
                    break
            sha, md5, size = hashlib.sha256(), hashlib.md5(), 0
            with local.open('rb') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != row['size'] or info.st_mode & 0o222:
                    raise QualificationRefused('qualification_capture_changed')
                for chunk in iter(lambda: source.read(65536), b''):
                    size += len(chunk)
                    if size > row['size']:
                        raise QualificationRefused('qualification_capture_changed')
                    sha.update(chunk); md5.update(chunk); heartbeat()
            if size != row['size'] or sha.hexdigest() != row['sha256'] or md5.hexdigest() != row['md5']:
                raise QualificationRefused('qualification_capture_changed')
            if args[:2] not in (['rclone', 'copyto'], ['rclone', 'md5sum']):
                raise QualificationRefused('qualification_command_refused')
            cost = row['size'] if args[1] == 'copyto' or '--download' in args else 0
            # Lock/journal is separate from the main queue; reserve before child launch.
            lock_path = self.directory / 'budget.lock'
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.protected(lock_path, 0)
                self.check()
                journal = self.budget(p)
                if journal['commands'] >= p['max_commands'] or journal['bytes'] + cost > p['max_bytes']:
                    raise QualificationRefused('qualification_budget_exhausted')
                journal.update(commands=journal['commands']+1, bytes=journal['bytes']+cost, last_time=int(time.time()))
                temporary = self.directory / 'budget.next'
                with temporary.open('xb') as destination:
                    os.chmod(temporary, 0o600)
                    destination.write(json.dumps(journal).encode()); destination.flush(); os.fsync(destination.fileno())
                os.replace(temporary, self.directory / 'budget.json')
                directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            heartbeat()
            remaining = p['expires'] - time.time()
            if remaining <= 0:
                raise QualificationRefused('qualification_expired')
        except QualificationRefused:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            raise QualificationRefused('qualification_needs_review') from None
        # Provider failures retain ordinary queue/retry semantics; a scope refusal
        # from heartbeat is separately converted to an operator pause by the service.
        return execute([*args, '--retries', '1', '--low-level-retries', '1'], progress, heartbeat,
                       timeout=min(timeout, remaining))


def uploads_may_run(root):
    root = Path(root)
    policy = root / 'var/cloudstick/upload-policy.json'
    try:
        config = configparser.ConfigParser()
        config.read(root / 'etc/cloudstick/cloudstick.conf')
        configured_on = 'cloudstick' in config and config.getboolean('cloudstick', 'cloud_uploads_enabled', fallback=True)
        if not configured_on:
            return False
        if policy.exists():
            if policy.is_symlink() or policy.stat().st_size > 4096:
                return False
            value = json.loads(policy.read_text())
            return (isinstance(value, dict) and type(value.get('schema')) is int and value.get('schema') == 1
                    and value.get('desired_enabled') is True
                    and type(value.get('desired_revision')) is int and value['desired_revision'] >= 0
                    and (value.get('applied_enabled') is None or type(value['applied_enabled']) is bool)
                    and (value.get('applied_revision') is None or type(value['applied_revision']) is int
                         and 0 <= value['applied_revision'] <= value['desired_revision']))
        config = configparser.ConfigParser()
        config.read(root / 'etc/cloudstick/cloudstick.conf')
        return 'cloudstick' in config and config.getboolean('cloudstick', 'cloud_uploads_enabled', fallback=True)
    except (OSError, ValueError, configparser.Error):
        return False


def compatible(root, proposed=None):
    root = Path(root)
    try:
        path = root / BASE / 'compatible.json'
        if path.is_symlink() or path.stat().st_size > 65536:
            return False
        manifest = json.loads(path.read_text())
        sets = manifest['sets']
        if (manifest['schema'] != 1 or not isinstance(sets, list) or len(sets) > 32
                or any(not isinstance(entry, dict) or set(entry) != set(FILES)
                       or any(not isinstance(v, str) or not re.fullmatch('[0-9a-f]{64}', v) for v in entry.values())
                       for entry in sets)):
            return False
        actual = {}
        for name in FILES:
            relative = 'opt/cloudstick/' + name
            if proposed is not None and relative in proposed:
                actual[name] = proposed[relative]
            else:
                p = root / relative
                actual[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink() else None
        return actual in sets
    except (OSError, ValueError, KeyError, TypeError):
        return False


def allowed(root=Path('/'), proposed=None):
    qualification = UploadQualification(root)
    if qualification.armed:
        try:
            return qualification.compatible(proposed)
        except (QualificationRefused, OSError, ValueError, KeyError, TypeError):
            return False
    # Restoring no uploader cannot silently resume cloud writes.
    absent = (proposed is not None and "opt/cloudstick/cloudstick_service.py" in proposed
              and proposed["opt/cloudstick/cloudstick_service.py"] is None)
    return absent or uploads_may_run(root) or compatible(root, proposed)


def prepare(source, root, write):
    """Install the permanent guard before new software can acknowledge Off."""
    source, root = Path(source), Path(root)
    qualification = UploadQualification(root)
    if qualification.armed:
        proposed = {'opt/cloudstick/' + name: hashlib.sha256((source / name).read_bytes()).hexdigest()
                    for name in SCOPE_FILES}
        if not qualification.compatible(proposed):
            raise ValueError('Qualification software needs review before update')
    directory = root / BASE
    manifest = directory / 'compatible.json'
    if manifest.exists():
        old = json.loads(manifest.read_text())
        if old.get('schema') != 1 or not isinstance(old.get('sets'), list) or len(old['sets']) > 32:
            raise ValueError('Existing upload guard needs review')
        sets = old['sets']
    else:
        sets = []
    hashes = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in FILES}
    if hashes not in sets:
        sets = (sets + [hashes])[-32:]
    for relative, contents in ((BASE + '/compatible.json', json.dumps({'schema': 1, 'sets': sets}).encode()),
                                (BASE + '/guard.py', (source / 'upload_guard.py').read_bytes()),
                                (DROPIN, UNIT.encode())):
        destination = root / relative
        if destination.is_symlink():
            raise ValueError('Linked upload guard needs review')
        if destination.exists():
            original = destination.read_bytes()
            if original == contents:
                continue
            digest = hashlib.sha256(original).hexdigest()
            write(directory / 'backups' / (destination.name + '-' + digest), original)
        write(destination, contents)


if __name__ == '__main__':
    if not allowed():
        print('Uploads-Off protection: incompatible software start refused. Use reviewed recovery software.', file=sys.stderr)
        raise SystemExit(1)
