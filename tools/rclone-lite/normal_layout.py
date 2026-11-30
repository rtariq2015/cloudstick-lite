"""Explicit mutable Files phase for backup.Controller's existing RC job/lock.

No archive index is reused. Unknown submissions and partial operations retain
in-flight custody, the previous verified map, ordinary Current trees and batch history.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from backup import SafeError, RCError, atomic_json, read_json, utc_now
from current_inventory import MAX_BYTES, MAX_ROWS, SECONDS
from export_committed import _directory, _identity, _parts, _regular, _source_signature, DIRECTORY_FLAGS, ExportError
from normal_source import ROOT, QUALIFICATION_MARKER, QUALIFICATION_FILES, QUALIFICATION_DIRECTORIES
import current_folder


def require(ok, reason='normal_layout_unavailable'):
    if not ok:
        raise SafeError(reason)


def configuration(config):
    value = config.get('normal_layout', {'enabled': False})
    require(type(value) is dict and type(value.get('enabled')) is bool, 'normal_config_invalid')
    if not value['enabled']:
        require(set(value) == {'enabled'}, 'normal_config_invalid')
        return value
    require(set(value) == {'enabled', 'destination_identity', 'folder_id', 'files_id', 'changes_id'},
            'normal_config_invalid')
    require(type(value['destination_identity']) is str and
            re.fullmatch('[a-f0-9]{64}', value['destination_identity']) is not None,
            'normal_config_invalid')
    for key in ('folder_id', 'files_id', 'changes_id'):
        require(type(value[key]) is str and re.fullmatch('[A-Za-z0-9_-]{1,256}', value[key]) is not None,
                'normal_config_invalid')
    require(len({value[k] for k in ('folder_id', 'files_id', 'changes_id')}) == 3, 'normal_config_invalid')
    return value


def read_view():
    # The installed worker writes only here, not into the reader's publication tree.
    import live_export
    parent = None
    try:
        parent = live_export.private_parent(ROOT / 'current.json')
        fd = os.open('current.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                    and not info.st_mode & 0o022 and info.st_size <= MAX_BYTES)
            data = stream.read(MAX_BYTES + 1)
            require(len(data) <= MAX_BYTES)
            return json.loads(data)
    except (ValueError, OSError, ExportError):
        raise SafeError('normal_source_unavailable') from None
    finally:
        if parent is not None:
            os.close(parent)


def validate_view(view, source, *, hash_bytes=True):
    """Continuously bound source validation; no active image or retained payload reads."""
    deadline = time.monotonic() + SECONDS
    require(type(view) is dict and set(view) == {'generation', 'observed_at', 'selection', 'files', 'directories', 'excluded', 'inventory_identity'})
    require(type(view['generation']) is str and bool(view['generation'])
            and type(view['files']) is dict and type(view['directories']) is list
            and len(view['files']) + len(view['directories']) <= MAX_ROWS
            and len(json.dumps(view).encode()) <= MAX_BYTES)
    require(type(view['inventory_identity']) is list and len(view['inventory_identity']) == 2
            and all(type(n) is int and n >= 0 for n in view['inventory_identity']))
    excluded = view['excluded']
    require(type(excluded) is dict and set(excluded) == {'files', 'bytes', 'reasons'}
            and type(excluded['reasons']) is dict
            and set(excluded['reasons']) == {'dot_basename', 'system_volume_prefix'}
            and all(type(n) is int and n >= 0 for n in
                    (excluded['files'], excluded['bytes'], *excluded['reasons'].values()))
            and sum(excluded['reasons'].values()) == excluded['files']
            and len(view['files']) + len(view['directories']) + excluded['files'] <= MAX_ROWS)
    selection = view['selection']
    require(type(selection) is dict)
    if 'qualification' in selection:
        require(selection['qualification'] == QUALIFICATION_MARKER
                and set(view['files']) <= set(QUALIFICATION_FILES)
                and set(view['directories']) <= set(QUALIFICATION_DIRECTORIES), 'normal_qualification_scope_invalid')
    require(selection.get('mode') == 'production' and type(selection.get('after_rowid')) is int)
    kinds = dict.fromkeys(view['directories'], 'directory')
    require(len(kinds) == len(view['directories']) and not set(kinds) & set(view['files']))
    kinds.update(dict.fromkeys(view['files'], 'file'))
    try:
        for name in kinds:
            _parts(name)
            parent = name.rpartition('/')[0]
            require(not parent or kinds.get(parent) == 'directory')
        root = _directory(source / 'History')
        try:
            captures = set()
            for path, item in view['files'].items():
                require(time.monotonic() < deadline, 'normal_source_deadline')
                identity = _identity(item)
                require(identity['path'] == path and identity['capture_id'] not in captures)
                captures.add(identity['capture_id'])
                # Recheck the exporter's complete single-file publication,
                # not just the selected payload descriptor.
                directory = os.open(identity['capture_id'], DIRECTORY_FLAGS, dir_fd=root)
                try:
                    require(set(os.listdir(directory)) == {'files', 'metadata.json'}, 'normal_source_changed')
                    metadata, meta_info = _regular(directory, ['metadata.json'])
                    with os.fdopen(metadata, 'rb') as stream:
                        require(not meta_info.st_mode & 0o222 and meta_info.st_size <= 4096
                                and json.loads(stream.read(4097)) == identity, 'normal_source_changed')
                    child = os.open('files', DIRECTORY_FLAGS, dir_fd=directory)
                    os.close(directory)
                    directory = child
                    for component in _parts(path)[:-1]:
                        require(set(os.listdir(directory)) == {component}, 'normal_source_changed')
                        child = os.open(component, DIRECTORY_FLAGS, dir_fd=directory)
                        os.close(directory)
                        directory = child
                    require(set(os.listdir(directory)) == {_parts(path)[-1]}, 'normal_source_changed')
                finally:
                    os.close(directory)
                fd, info = _regular(root, [identity['capture_id'], 'files', *_parts(path)])
                with os.fdopen(fd, 'rb', buffering=0) as stream:
                    require(not info.st_mode & 0o222 and info.st_size == identity['size']
                            and list(_source_signature(info)) == item['fingerprint'], 'normal_source_changed')
                    if hash_bytes:
                        digest = hashlib.sha256()
                        while chunk := stream.read(1 << 20):
                            require(time.monotonic() < deadline, 'normal_source_deadline')
                            digest.update(chunk)
                        require(digest.hexdigest() == identity['sha256'], 'normal_source_changed')
                    require(_source_signature(info) == _source_signature(os.fstat(stream.fileno())),
                            'normal_source_changed')
        finally:
            os.close(root)
    except (ValueError, TypeError, KeyError, ExportError):
        raise SafeError('normal_source_unavailable') from None


def effective_view(view):
    """Observation metadata is not a new transfer selection or verification mark."""
    return {key: view[key] for key in ('selection', 'inventory_identity', 'files', 'directories')}


def displaced_view(previous, current):
    files = {path: item for path, item in previous['files'].items()
             if path not in current['files'] or any(item[k] != current['files'][path][k]
                                                   for k in ('size', 'sha256'))}
    directories = set()
    for path in files:
        parent = path.rpartition('/')[0]
        while parent:
            directories.add(parent)
            parent = parent.rpartition('/')[0]
    return dict(previous, files=files, directories=sorted(directories))


# Version 3 pins ordinary copied Current trees; union-era evidence is not migrated.
NORMAL_SCHEMA = 3
WIRE_BUDGET = (1 << 20) - 4096


def supported_view(view):
    """Prospective bound for reduced native list JSON, including Path + Name.

    At most 2048 rows / 4 MiB metadata; additionally reserve 1024 wire bytes per
    row (including an ASCII provider ID <=256, hashes and mtime) plus twice
    the escaped path. Only unused MIME metadata is suppressed; current Files
    retain hash/mtime/ID comparison as well as downloaded-byte checks.
    This intentionally refuses long/deep views before any mutable submission.
    It bounds supported views, not a daemon's construction of foreign listings.
    """
    paths = [*view['directories'], *view['files']]
    require(len(paths) <= MAX_ROWS and len(json.dumps(view).encode()) <= MAX_BYTES
            and sum(1024 + 2 * len(json.dumps(p).encode()) for p in paths)
            <= WIRE_BUDGET, 'normal_selection_unsupported_reduce_rows_or_path_depth')


def batch_stat(controller, attempt):
    # Existing, identity-bound FS root; item:null is native v1.76.0 not-found.
    result = controller.call('operations/stat', {
        'fs': controller.config['destination'] + '/History/Changes', 'remote': attempt,
        'opt': {'noModTime': True, 'noMimeType': True}})
    require('item' in result, 'normal_remote_inventory_unsupported')
    row = result['item']
    if row is None:
        return None
    require(type(row) is dict and type(row.get('ID')) is str
            and type(row.get('IsDir')) is bool
            and re.fullmatch(r'[\x20-\x7e]{0,256}', row['ID']) is not None,
            'normal_remote_inventory_unsupported')
    return {key: row.get(key) for key in ('ID', 'IsDir')}


def listing(controller, suffix):
    result = controller.call('operations/list', {'fs': controller.config['destination'] + '/' + suffix,
                                               'remote': '', 'opt': {'recurse': True, 'showHash': True, 'noMimeType': True}})
    rows = result.get('list')
    require(type(rows) is list and len(rows) <= MAX_ROWS and len(json.dumps(rows).encode()) <= MAX_BYTES,
            'normal_remote_inventory_unsupported')
    entries = {}
    for row in rows:
        path = row.get('Path')
        try:
            _parts(path)
        except ExportError:
            raise SafeError('normal_remote_inventory_unsupported') from None
        require(path not in entries and type(row.get('IsDir')) is bool
                and type(row.get('Size')) is int and type(row.get('ID')) is str
                and re.fullmatch(r'[\x20-\x7e]{0,256}', row['ID']) is not None,
                'normal_remote_inventory_unsupported')
        entries[path] = {key: row.get(key) for key in ('ID', 'IsDir', 'Size', 'Hashes', 'ModTime')}
    return entries


def expected_listing(view, actual):
    require(set(actual) == set(view['files']) | set(view['directories']), 'normal_foreign_files_state')
    for path, row in actual.items():
        require(row['IsDir'] == (path in view['directories']), 'normal_foreign_files_state')
        if not row['IsDir']:
            require(row['Size'] == view['files'][path]['size'], 'normal_foreign_files_state')


class Layout:
    def __init__(self, controller):
        self.c = controller
        self.options = configuration(controller.config)

    def check_binding(self):
        c = self.c
        require(self.options['enabled'], 'normal_mode_changed')
        require(c.destination_identity == self.options['destination_identity'], 'normal_destination_changed')
        try:
            (c.source / 'History/Changes').lstat()
        except FileNotFoundError:
            pass
        else:
            raise SafeError('normal_reserved_archive_namespace')
        # Stat actual backend entries: an Fs-root stat synthesizes a dir without ID.
        named, root = c.config['destination'].split(':', 1)
        try:
            _parts(root)
        except ExportError:
            raise SafeError('normal_destination_path_unsupported') from None
        for suffix, key in (('', 'folder_id'), ('/Files', 'files_id'), ('/History/Changes', 'changes_id')):
            result = c.call('operations/stat', {'fs': named + ':', 'remote': root + suffix})
            require(type(result) is dict, 'normal_root_identity_changed')
            row = result.get('item')
            require(type(row) is dict and row.get('IsDir') is True and row.get('ID') == self.options[key],
                    'normal_root_identity_changed')

    def custody(self):
        c = self.c
        require(c.active.get('normal_schema') == NORMAL_SCHEMA, 'normal_state_schema_requires_review')
        require(c.active.get('normal_layout') == self.options, 'normal_mode_changed')
        c.ensure_destination_identity()
        self.check_binding()

    def start(self):
        c = self.c
        fd = os.open(c.config['export_lock'], os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r+') as lock:
            info = os.fstat(lock.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'normal_export_lock_unsafe')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return c.report('deferred', 'export_busy')
            # Original archive index, exact fingerprints and namespace identity.
            # No selected or intermediate publication may bypass archive verification.
            if c._snapshot_locked():
                return c.report('deferred', 'normal_archive_pending')
            result = self._prepare_locked()
            if result is not None:
                return result
        return self.submit('normal_precheck' if c.active['previous'] else 'normal_copy')

    def _prepare_locked(self):
        c = self.c
        # No operation may infer an empty USB from an absent/refused metadata pointer.
        view = read_view()
        validate_view(view, c.source)
        supported_view(view)
        previous = read_json(c.state / 'normal-verified.json')
        if previous is not None:
            require(previous.get('normal_schema') == NORMAL_SCHEMA, 'normal_state_schema_requires_review')
            require(previous['view']['selection'].get('qualification') ==
                    view['selection'].get('qualification'), 'normal_scope_changed_requires_dedicated_files')
            supported_view(previous['view'])
            self.cleanup(previous)
            current_folder.validate(Path(previous['source_fs']), previous['view'],
                                    previous['current_manifest'])
        if previous is not None and effective_view(previous['view']) == effective_view(view):
            require(previous['destination_identity'] == c.destination_identity
                    and previous['normal_layout'] == self.options, 'normal_destination_changed')
            require(listing(c, 'Files') == previous['files_listing'],
                    'normal_foreign_state_requires_review')
            previous['view'] = view
            atomic_json(c.state / 'normal-verified.json', previous)
            return c.report('up_to_date')
        history_view = displaced_view(previous['view'], view) if previous else None
        if history_view:
            supported_view(history_view)
        attempt = uuid.uuid4().hex
        require(batch_stat(c, attempt) is None, 'normal_history_collision')
        source_fs = str(c.state / 'attempts' / (attempt + '.current'))
        history_source_fs = str(c.state / 'attempts' / (attempt + '.history-current'))
        c.active = {'normal_schema': NORMAL_SCHEMA, 'attempt': attempt, 'started_at': utc_now(), 'execute_id': c.process_identity,
                    'source_root': str(c.source), 'destination': c.config['destination'],
                    'destination_identity': c.destination_identity, 'normal_layout': self.options,
                    'view': view, 'source_fs': source_fs, 'previous': previous,
                    'files': len(view['files']), 'bytes': sum(i['size'] for i in view['files'].values()),
                    'history_view': history_view, 'history_source_fs': history_source_fs,
                    'phase': 'normal_preparing', 'job_id': None}
        c.save_active()  # Existing desktop exclusion sees non-null work throughout.
        self.custody()
        files = listing(c, 'Files')
        if previous is None:
            require(not files, 'normal_foreign_state_requires_review')
        else:
            require(previous['destination_identity'] == c.destination_identity
                    and previous['normal_layout'] == self.options, 'normal_destination_changed')
            expected_listing(previous['view'], files)
            require(files == previous['files_listing'],
                    'normal_foreign_state_requires_review')
            validate_view(previous['view'], c.source)
        validate_view(view, c.source)
        c.active['current_manifest'] = current_folder.materialize(c.source, Path(source_fs), view)
        if history_view and history_view['files']:
            validate_view(history_view, c.source)
            c.active['history_manifest'] = current_folder.materialize(
                c.source, Path(history_source_fs), history_view)
        validate_view(view, c.source)
        c.active['files_before'] = files
        c.save_active()
        return None

    def validate_sources(self, *, hash_bytes=True):
        active = self.c.active
        current_folder.validate(Path(active['source_fs']), active['view'],
                                active['current_manifest'], hash_bytes=hash_bytes)
        if active['previous']:
            previous = active['previous']
            current_folder.validate(Path(previous['source_fs']), previous['view'],
                                    previous['current_manifest'], hash_bytes=hash_bytes)
        if active.get('history_manifest'):
            current_folder.validate(Path(active['history_source_fs']), active['history_view'],
                                    active['history_manifest'], hash_bytes=hash_bytes)

    def submit(self, phase):
        c, active = self.c, self.c.active
        self.custody()
        if c.reload_config:
            from backup import validate_config
            fresh = validate_config(c.reload_config())
            if not fresh['enabled']:
                c.config = fresh
                return c.cancel_off()
            require(fresh == c.config, 'configuration_changed')
        validate_view(active['view'], c.source)
        self.validate_sources()
        # A new capture scan/refused export requires a fresh attempt before removal.
        if phase == 'normal_copy':
            try:
                latest = read_view()
                validate_view(latest, c.source)
            except SafeError:
                latest = None
            if latest is None or effective_view(latest) != effective_view(active['view']):
                # Only a positively finished successful read-only job permits release.
                require(active.get('precheck_completed') is True
                        and active['phase'] == 'normal_precheck', 'normal_inventory_changed')
                active['deferred_reason'] = 'normal_inventory_changed'
                c.save_active()
                return c.finish('deferred', 'normal_inventory_changed')
            active['view'] = latest
            require(listing(c, 'Files') == active['files_before'], 'normal_foreign_state_requires_review')
            require(batch_stat(c, active['attempt']) is None, 'normal_history_collision')
            supported_view(active['view'])
            if active['history_view']:
                supported_view(active['history_view'])
        if phase == 'normal_history_verify':
            active['history_check_listing'] = self.check_history()
            validate_view(active['history_view'], c.source)
        active.update(phase=phase + '_submitting', job_id=None)
        c.save_active()
        parameters = {'srcFs': active['source_fs'], 'dstFs': active['destination'] + '/Files',
                      '_async': True, '_group': 'cloudstick/' + active['attempt'],
                      '_config': {'Immutable': True, 'Transfers': 1, 'Checkers': 2, 'BufferSize': '1M',
                                  'MultiThreadStreams': 0, 'SizeOnly': False, 'CheckSum': True}}
        endpoint = 'operations/check'
        if phase == 'normal_copy':
            endpoint = 'sync/sync'
            parameters.update(createEmptySrcDirs=True)
            # Only this request weakens Immutable; legacy archive copy is unchanged.
            parameters['_config'].update(Immutable=False, BackupDir=active['destination'] +
                '/History/Changes/' + active['attempt'], CheckFirst=True, MaxDelete=MAX_ROWS,
                IgnoreErrors=False)
        else:
            if phase == 'normal_precheck':
                parameters['srcFs'] = active['previous']['source_fs']
            if phase == 'normal_history_verify':
                parameters['srcFs'] = active['history_source_fs']
                parameters['dstFs'] = active['destination'] + '/History/Changes/' + active['attempt']
            parameters.update(download=True, oneWay=False, combined=False, missingOnSrc=False,
                              missingOnDst=False, match=False, differ=False, error=False)
        try:
            result = c.call(endpoint, parameters)
        except RCError:
            return c.blocked('submission_outcome_unknown')
        job = result.get('jobid')
        if type(job) is not int or job < 0 or result.get('executeId') != active['execute_id']:
            return c.blocked('submission_identity_unknown')
        active.update(phase=phase, job_id=job)
        c.save_active()

    def cleanup(self, record):
        # Receipt is durable and no native job/active source may remain. Never
        # enumerate attempts: failed/unknown/deferred trees are reviewed evidence.
        require(self.c.active is None, 'normal_cleanup_active')
        retired = record.get('retired_sources', [])
        while retired:
            current_folder.retire(self.c.state, retired[0], {record['source_fs']})
            retired.pop(0)
            atomic_json(self.c.state / 'normal-verified.json', record)

    def check_history(self):
        c, active = self.c, self.c.active
        batch = active['attempt']
        root = batch_stat(c, batch)
        history = active['history_view']
        if root is None:
            require(not history or not history['files'], 'normal_history_missing')
            return {'root': None, 'entries': {}}
        require(root['IsDir'], 'normal_foreign_history_state')
        entries = listing(c, 'History/Changes/' + batch)
        if not history or not history['files']:
            require(not entries, 'normal_foreign_history_state')
        else:
            expected_listing(history, entries)
        require(batch_stat(c, batch) == root, 'normal_history_changed')
        return {'root': root, 'entries': entries}

    def poll(self):
        c = self.c
        while c.remaining() > 0:
            active = c.active
            if c.reload_config:
                from backup import validate_config
                fresh = validate_config(c.reload_config())
                if not fresh['enabled']:
                    c.config = fresh
                    return c.cancel_off()
                require(fresh == c.config, 'configuration_changed')
            self.custody()
            self.validate_sources(hash_bytes=False)
            try:
                job = c.call('job/status', {'jobid': active['job_id']})
            except RCError as error:
                if error.http_status == 404:
                    return c.blocked('job_lost_reconcile_required')
                return c.report('running', 'local_api_temporarily_unavailable')
            require(job.get('executeId') == active['execute_id'], 'daemon_changed_reconcile_required')
            if job.get('finished') is False:
                c.sleep(min(1, max(0, c.remaining())))
                continue
            require(job.get('finished') is True, 'job_response_invalid')
            if job.get('success') is not True:
                return c.blocked('normal_job_failed_reconcile_required')
            phase = active['phase']
            if phase != 'normal_copy':
                require(job.get('output', {}).get('success') is True, 'normal_verification_failed')
            if phase == 'normal_precheck':
                active['precheck_completed'] = True
                c.save_active()
                result = self.submit('normal_copy')
            elif phase == 'normal_copy':
                result = self.submit('normal_verify')
            elif phase == 'normal_verify' and active['history_view'] and active['history_view']['files']:
                result = self.submit('normal_history_verify')
            else:
                require(phase in ('normal_verify', 'normal_history_verify'))
                self.custody()
                validate_view(active['view'], c.source)
                self.validate_sources()
                files = listing(c, 'Files')
                expected_listing(active['view'], files)
                changes = self.check_history()
                if phase == 'normal_history_verify':
                    validate_view(active['history_view'], c.source)
                    require(changes == active['history_check_listing'], 'normal_history_changed')
                record = {key: active[key] for key in ('attempt', 'view', 'source_fs', 'current_manifest', 'normal_layout',
                                                       'destination_identity')}
                retired = []
                if active['previous']:
                    retired.append({key: active['previous'][key]
                                    for key in ('source_fs', 'view', 'current_manifest')})
                if active.get('history_manifest'):
                    retired.append({'source_fs': active['history_source_fs'], 'view': active['history_view'],
                                    'current_manifest': active['history_manifest']})
                record.update(normal_schema=NORMAL_SCHEMA, files_listing=files, history_receipt=changes,
                              retired_sources=retired)
                # Old verified map remains embedded in the durable attempt journal.
                # A crash before/after this commit resumes the SAME completed job.
                atomic_json(c.state / 'normal-verified.json', record)
                result = c.finish('verified', counters={'verified_files': active['files'],
                                                      'verified_bytes': active['bytes']})
                self.cleanup(record)
                return result
            if result:
                return result
        return c.report('running', 'continued_on_next_timer')
