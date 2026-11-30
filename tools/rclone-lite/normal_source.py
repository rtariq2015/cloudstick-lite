"""Bounded current-inventory projection. Metadata only; never copies payloads.

The root export worker calls prepare only under its watched, pinned read-only
SQLite namespace. A missing/refused projection invalidates the prior pointer.
"""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import time

from current_inventory import MAX_BYTES, MAX_ROWS, SECONDS, current_snapshot
from export_committed import (ExportError, _already_published, _directory, _identity,
                              _regular, _source_signature)

ROOT = Path('/var/lib/cloudstick-lite/current-view')
CONFIG = Path('/etc/cloudstick-lite/normal-source.json')
INVENTORY = Path('/var/cloudstick/inventory.db')

# Closed root-controlled pilot scope. Never accept caller-supplied path lists.
QUALIFICATION_FILES = (
    'qualification/CloudStickLiteNormalCurrentR1/scan.txt',
    'qualification/CloudStickLiteNormalCurrentR1/renamed.txt',
)
QUALIFICATION_DIRECTORIES = ('qualification', 'qualification/CloudStickLiteNormalCurrentR1')
QUALIFICATION_MARKER = {'mode': 'QUALIFICATION', 'files': list(QUALIFICATION_FILES)}


def configuration(config):
    require(type(config) is dict and set(config) in (
        {'enabled', 'inventory_identity'}, {'enabled', 'inventory_identity', 'qualification'}))
    require(type(config['enabled']) is bool and config['enabled'] is True
            and type(config.get('qualification', False)) is bool
            and type(config['inventory_identity']) is list and len(config['inventory_identity']) == 2
            and all(type(n) is int and n >= 0 for n in config['inventory_identity']))
    return config


def require(value):
    if not value:
        raise ExportError('normal source unavailable')


def projection(inventory, catalog, selection, published, guard=lambda: None, *, inventory_identity, qualification=False):
    """Project eligible captures; report only the capture engine's pinned exclusions."""
    deadline = time.monotonic() + SECONDS
    def budget():
        guard()
        require(time.monotonic() < deadline)
    budget()
    require(type(inventory_identity) is list and len(inventory_identity) == 2
            and all(type(n) is int and n >= 0 for n in inventory_identity))
    require(type(qualification) is bool)
    require('qualification' not in selection)
    selection = dict(selection)
    if qualification:
        selection['qualification'] = dict(QUALIFICATION_MARKER)
    def snapshot_now():
        if not qualification:
            return current_snapshot(inventory, catalog)
        try:
            return current_snapshot(inventory, catalog, capture_paths=QUALIFICATION_FILES)
        except TypeError:
            # A mismatched installed dependency must refuse before publication.
            raise ExportError('normal source unavailable') from None
    snapshot = snapshot_now()
    require(selection['mode'] == 'production' and snapshot.generation is not None
            and not snapshot.newer_pending and not snapshot.newer_incomplete)
    result = {'generation': snapshot.generation, 'observed_at': snapshot.observed_at,
              'selection': selection, 'inventory_identity': inventory_identity, 'files': {}, 'directories': [],
              'excluded': {'files': 0, 'bytes': 0, 'reasons': {'dot_basename': 0, 'system_volume_prefix': 0}}}
    with ExitStack() as stack:
        history = _directory(published / 'History')
        stack.callback(os.close, history)
        catalog.execute('BEGIN')
        stack.callback(catalog.rollback)
        for entry in snapshot.entries:
            budget()
            if qualification and entry.path not in (
                    QUALIFICATION_FILES if entry.kind == 'file' else QUALIFICATION_DIRECTORIES):
                continue
            if entry.kind == 'file':
                reason = ('system_volume_prefix' if entry.path.startswith('System Volume') else
                          'dot_basename' if entry.path.rsplit('/', 1)[-1].startswith('.') else None)
                if reason:
                    result['excluded']['files'] += 1
                    result['excluded']['bytes'] += entry.size
                    result['excluded']['reasons'][reason] += 1
                    continue
            require(entry.settled)
            if entry.kind == 'directory':
                result['directories'].append(entry.path)
                continue
            require(entry.capture is not None)
            rows = catalog.execute('SELECT rowid AS position,* FROM versions WHERE path=? AND n=? LIMIT 2',
                                   (entry.path, entry.capture.version)).fetchall()
            require(len(rows) == 1 and rows[0]['position'] > selection['after_rowid'])
            identity = _identity(rows[0])
            require(identity['capture_id'] == entry.capture.capture_id
                    and identity['size'] == entry.capture.size
                    and identity['sha256'] == entry.capture.sha256.lower()
                    and _already_published(history, identity))
            relative = identity['capture_id'] + '/files/' + entry.path
            fd, info = _regular(history, relative.split('/'))
            with os.fdopen(fd, 'rb', buffering=0) as stream:
                digest = hashlib.sha256()
                while chunk := stream.read(1 << 20):
                    budget()
                    digest.update(chunk)
                require(digest.hexdigest() == identity['sha256']
                        and _source_signature(info) == _source_signature(os.fstat(stream.fileno())))
            result['files'][entry.path] = dict(identity, fingerprint=list(_source_signature(info)))
        catalog.rollback()
        # An overlapping inventory/catalog commit requires a fresh preparation.
        require(snapshot_now() == snapshot)
    budget()
    require(len(snapshot.entries) <= MAX_ROWS and len(json.dumps(result).encode()) <= MAX_BYTES)
    return result


def prepare(selection, published, guard):
    """Production caller; no fixture bypass for pins or protected root ownership."""
    import live_export as live
    from catalog_endpoint import databases
    from backup import atomic_json
    config = configuration(json.loads(live.root_file(CONFIG)))
    with ExitStack() as stack:
        directory = live.private_parent(ROOT / 'current.json')
        stack.callback(os.close, directory)
        info = os.fstat(directory)
        require(info.st_uid == 0 and not info.st_mode & 0o022)
        # Refusal or a killed preparation cannot leave an earlier view eligible.
        atomic_json(ROOT / 'current.json', {'unavailable': True})
        os.chmod(ROOT / 'current.json', 0o640)
        guard()
        info = INVENTORY.stat(follow_symlinks=False)
        require(config['inventory_identity'] == [info.st_dev, info.st_ino])
        with databases() as pair:
            view = projection(*pair, selection, published, guard,
                              inventory_identity=config['inventory_identity'],
                              **({'qualification': True} if config.get('qualification', False) else {}))
        guard()
        atomic_json(ROOT / 'current.json', view)
        os.chmod(ROOT / 'current.json', 0o640)
