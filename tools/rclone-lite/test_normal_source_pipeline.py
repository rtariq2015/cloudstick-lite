"""Synthetic capture inventory -> publications -> actual Controller callers.

RC responses are a deterministic fake, not native/provider acceptance. Fixtures
are temporary; the existing native contract remains separately isolation-gated.
"""
from contextlib import ExitStack
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import backup
import current_inventory
from export_committed import export_batch, ExportError
import normal_layout
import normal_source
from normal_source import projection
from test_backup import FakeClock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'pi'))
try:
    from inventory_catalog import InventoryCatalog
finally:
    sys.path.pop(0)


class RC:
    def __init__(self):
        self.calls, self.jobs = [], {}
        self.identity = 'synthetic-daemon'
        self.remote_config = {'type': 'drive', 'root_folder_id': 'synthetic-root',
                              'token': json.dumps({'refresh_token': 'synthetic-only'})}
        self.files, self.changes = {}, {}
        self.target_view = None
        self.running = False
        self.unknown = False
        self.check_success = True
        self.fail_job = False
        self.history_fault = None

    def call(self, endpoint, args, timeout):
        self.calls.append((endpoint, copy.deepcopy(args)))
        if endpoint == 'job/list':
            return {'executeId': self.identity}
        if endpoint == 'config/listremotes':
            return {'remotes': ['fixture:']}
        if endpoint == 'config/get':
            return self.remote_config
        if endpoint == 'operations/fsinfo':
            return {'Features': {'IsLocal': False}}
        if endpoint == 'operations/stat':
            assert args.get('remote'), 'synthetic Fs-root stat has no backend ID'
            if args['fs'] == 'fixture:CloudStick-Lite/History/Changes':
                normal_layout._parts(args['remote'])
                row = self.changes.get(args['remote'])
                return {'item': dict(row, Path=args['remote']) if row else None}
            assert args['fs'] == 'fixture:', 'binding must stat named-remote child entries'
            return {'item': {'IsDir': True, 'ID': {'CloudStick-Lite': 'root',
                'CloudStick-Lite/Files': 'files', 'CloudStick-Lite/History/Changes': 'changes'}[args['remote']]}}
        if endpoint == 'operations/list':
            if '/History/Changes/' in args['fs']:
                prefix = args['fs'].split('/History/Changes/', 1)[1] + '/'
                rows = {p[len(prefix):]: row for p, row in self.changes.items() if p.startswith(prefix)}
            else:
                assert not args['fs'].endswith('/History/Changes'), 'lifetime history enumeration'
                rows = self.files
            return {'list': [dict(row, Path=path) for path, row in rows.items()]}
        if endpoint in ('sync/copy', 'sync/sync', 'operations/check'):
            if self.unknown:
                raise backup.RCError()
            job = len(self.jobs) + 1
            self.jobs[job] = (endpoint, copy.deepcopy(args))
            return {'executeId': self.identity, 'jobid': job}
        if endpoint == 'job/status':
            endpoint, args = self.jobs[args['jobid']]
            if not self.running and endpoint == 'sync/sync' and not self.fail_job:
                batch = args['_config']['BackupDir'].rsplit('/', 1)[1]
                desired = self.view_listing(self.target_view)
                for name, row in self.files.items():
                    new = desired.get(name, {})
                    if not row['IsDir'] and (new.get('IsDir') is not False or
                            (new.get('Size'), new.get('Hashes')) != (row['Size'], row['Hashes'])):
                        self.changes[batch + '/' + name] = row
                        for directory in [batch, *[batch + '/' + '/'.join(name.split('/')[:i])
                                                   for i in range(1, len(name.split('/')))]]:
                            self.changes[directory] = {'IsDir': True, 'Size': -1, 'ID': directory,
                                                       'Hashes': {}, 'ModTime': 'synthetic-fixed'}
                if self.history_fault == 'extra':
                    self.changes[batch + '/foreign'] = {'IsDir': False, 'ID': 'foreign', 'Size': 1}
                if self.history_fault == 'missing':
                    self.changes = {}
                self.files = desired
            if (not self.running and endpoint == 'operations/check'
                    and '/History/Changes/' in args['dstFs'] and self.history_fault == 'replace-root'):
                batch = args['dstFs'].rsplit('/', 1)[1]
                self.changes[batch]['ID'] += '-replaced'
            return {'executeId': self.identity, 'finished': not self.running,
                    'success': not self.fail_job, 'output': {'success': self.check_success and not (
                        self.history_fault == 'corrupt' and '/History/Changes/' in args['dstFs'])}}
        if endpoint == 'job/stop':
            self.running = False
            return {}
        raise AssertionError(endpoint)

    @staticmethod
    def view_listing(view):
        result = {path: {'IsDir': True, 'Size': -1, 'ID': 'dir-' + path,
                         'Hashes': {}, 'ModTime': 'synthetic-fixed'} for path in view['directories']}
        result.update({path: {'IsDir': False, 'Size': item['size'], 'ID': item['capture_id'],
                             'Hashes': {'sha256': item['sha256']}, 'ModTime': 'synthetic-fixed'}
                       for path, item in view['files'].items()})
        return result

    def count(self, endpoint):
        return sum(e == endpoint for e, _ in self.calls)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.writable_trees)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.retained, self.published = self.root/'retained', self.root/'published'
        self.retained.mkdir()
        self.state = self.root/'control'
        self.state.mkdir(mode=0o700)
        self.inventory = InventoryCatalog(self.root/'inventory.db')
        self.stack.callback(self.inventory.close)
        self.catalog = sqlite3.connect(self.root/'state.db')
        self.stack.callback(self.catalog.close)
        self.catalog.execute('CREATE TABLE versions(path,n,size,sha256,capture_id,local)')
        self.catalog.commit()
        self.selection = {'schema_version': 1, 'database': '/var/cloudstick/state.db',
                          'retained_root': '/var/cloudstick/versions', 'catalog_identity': [1,2],
                          'retained_identity': [1,3], 'after_rowid': 0, 'mode': 'production'}
        self.readers = []
        for path in (self.root/'inventory.db', self.root/'state.db'):
            db = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)
            self.readers.append(db)
            self.stack.callback(db.close)
        # match_capture requires the fixed retained prefix; exporter still consumes
        # actual temporary bytes by temporarily substituting only the adapter root.
        self.stack.enter_context(patch.object(current_inventory, 'RETAINED', self.retained))
        self.rc = RC()
        self.config = {'enabled': True, 'destination': 'fixture:CloudStick-Lite',
                       'source_root': str(self.published), 'state_dir': str(self.state),
                       'user': 'synthetic', 'password': 'synthetic-only',
                       'normal_layout': {'enabled': True,
                           'destination_identity': backup.destination_fingerprint(self.rc.remote_config),
                           'folder_id': 'root', 'files_id': 'files', 'changes_id': 'changes'}}
        self.pointer = self.stack.enter_context(patch.object(normal_layout, 'read_view'))
        self.number = 0

    def writable_trees(self):
        for directory, dirs, files in os.walk(self.state / 'attempts', followlinks=False):
            if not Path(directory).is_symlink():
                Path(directory).chmod(0o700)

    def capture(self, path, payload=b'synthetic', n=1):
        self.number += 1
        capture = 'fixture-' + str(self.number)
        leaf = self.retained/capture
        leaf.write_bytes(payload)
        leaf.chmod(0o444)
        self.catalog.execute('INSERT INTO versions VALUES(?,?,?,?,?,?)',
                             (path,n,len(payload),hashlib.sha256(payload).hexdigest(),capture,str(leaf)))
        self.catalog.commit()
        return path, len(payload), n

    def generation(self, entries, *, complete=True, settled=True):
        self.inventory.begin()
        self.inventory.add('Empty folder', kind='directory', settled=True)
        for path, size, version in entries:
            self.inventory.add(path, size=size, captured_n=version, settled=settled)
        if complete is not None:
            self.inventory.finish(complete)
        export_batch(self.root/'state.db', self.retained, self.published, self.root/'staging')

    def view(self):
        view = projection(*self.readers, self.selection, self.published, inventory_identity=[1, 4])
        self.pointer.return_value = view
        self.rc.target_view = view
        return view

    def run_controller(self, **kwargs):
        clock = FakeClock()
        return backup.Controller(self.config, self.rc, deadline=2,
                                 clock=clock, sleep=clock.sleep, **kwargs).run()

    def archive_then_layout(self):
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(self.run_controller()['outcome'], 'verified')

    def active(self):
        return backup.read_json(self.state/'in-flight.json')

    def binding_controller(self):
        return SimpleNamespace(config=self.config, source=self.published,
            destination_identity=self.config['normal_layout']['destination_identity'],
            call=lambda endpoint, args: self.rc.call(endpoint, args, 1))

    def test_publication_after_empty_snapshot_defers_before_custody(self):
        item = self.capture('a.txt'); self.generation([item]); self.view()
        self.archive_then_layout()
        before = (self.state/'normal-verified.json').read_bytes()
        archive_before = (self.state/'verified.json').read_bytes()
        original = backup.Controller.snapshot
        def publish_after_snapshot(controller):
            pending = original(controller)
            self.assertFalse(pending)
            for n in (2, 3):
                newer = self.capture('a.txt', str(n).encode(), n)
                self.generation([newer])
            self.view()
            return pending
        copies = self.rc.count('sync/sync')
        with patch.object(backup.Controller, 'snapshot', publish_after_snapshot):
            result = self.run_controller()
        self.assertEqual(result['outcome'], 'deferred')
        self.assertEqual(result['reason'], 'normal_archive_pending')
        self.assertIsNone(self.active())
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), before)
        self.assertEqual((self.state/'verified.json').read_bytes(), archive_before)
        self.assertEqual(self.rc.count('sync/sync'), copies)
        self.archive_then_layout()
        index = backup.read_json(self.state/'verified.json')
        self.assertEqual(len(next(iter(index.values()))), 6)  # all three payloads + metadata

    def test_lock_busy_between_archive_and_layout_is_untouched_deferred(self):
        item = self.capture('a.txt'); self.generation([item]); self.view()
        self.run_controller()  # archive only
        original = backup.Controller.snapshot
        held = []
        def contend(controller):
            pending = original(controller)
            lock = open(controller.config['export_lock'], 'r+')
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(lock)
            return pending
        try:
            with patch.object(backup.Controller, 'snapshot', contend):
                result = self.run_controller()
            self.assertEqual(result['outcome'], 'deferred')
            self.assertEqual(result['reason'], 'export_busy')
            self.assertIsNone(self.active())
            self.assertEqual(list((self.state/'attempts').glob('*.current')), [])
            self.assertEqual(self.rc.count('sync/sync'), 0)
        finally:
            for lock in held: lock.close()
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(self.rc.count('sync/sync'), 1)

    def test_scope_marker_changes_refuse_existing_map_before_any_effect(self):
        self.generation([])
        self.view()
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        before = (self.state/'normal-verified.json').read_bytes()
        changed = copy.deepcopy(self.pointer.return_value)
        changed['directories'] = []
        changed['selection']['qualification'] = copy.deepcopy(normal_source.QUALIFICATION_MARKER)
        self.pointer.return_value = changed
        with patch.object(normal_layout.current_folder, 'materialize') as materialize:
            result = self.run_controller()
        self.assertEqual(result['reason'], 'normal_scope_changed_requires_dedicated_files')
        self.assertIsNone(self.active())
        materialize.assert_not_called()
        self.assertEqual(self.rc.count('sync/sync'), 1)
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), before)
        # Reverse direction also refuses, even when both selections are empty.
        previous = backup.read_json(self.state/'normal-verified.json')
        previous['view'] = changed
        backup.atomic_json(self.state/'normal-verified.json', previous)
        self.pointer.return_value = self.view()
        result = self.run_controller()
        self.assertEqual(result['reason'], 'normal_scope_changed_requires_dedicated_files')
        self.assertEqual(self.rc.count('sync/sync'), 1)

    def test_qualification_marker_cannot_admit_unrelated_paths(self):
        item = self.capture('unrelated.txt'); self.generation([item]); view = self.view()
        view['selection']['qualification'] = copy.deepcopy(normal_source.QUALIFICATION_MARKER)
        with self.assertRaisesRegex(backup.SafeError, 'normal_qualification_scope_invalid'):
            normal_layout.validate_view(view, self.published)
        view['files'] = {}; view['directories'] = []
        for marker in (None, {}, {'mode': 'QUALIFICATION', 'files': ['unrelated.txt']},
                       dict(normal_source.QUALIFICATION_MARKER, extra=True)):
            view['selection']['qualification'] = marker
            with self.assertRaisesRegex(backup.SafeError, 'normal_qualification_scope_invalid'):
                normal_layout.validate_view(view, self.published)

    def qualification_view(self):
        view = projection(*self.readers, self.selection, self.published,
                          inventory_identity=[1, 4], qualification=True)
        self.pointer.return_value = view
        self.rc.target_view = view
        return view

    def test_qualification_filters_before_unrelated_catalog_and_payload_reads(self):
        approved = self.capture(normal_source.QUALIFICATION_FILES[0], b'approved synthetic')
        unrelated = self.capture('unrelated.txt', b'unrelated synthetic stand-in')
        self.generation([approved, unrelated])
        # Tripwires reject unrelated catalog matching or payload access.
        match = current_inventory.match_capture
        regular = normal_source._regular
        def selected_match(db, path, *args):
            self.assertNotEqual(path, unrelated[0], 'unrelated catalog content accessed')
            return match(db, path, *args)
        def selected_regular(root, parts):
            self.assertNotIn(unrelated[0], parts, 'unrelated payload accessed')
            return regular(root, parts)
        with patch.object(current_inventory, 'match_capture', side_effect=selected_match), \
                patch.object(normal_source, '_regular', side_effect=selected_regular):
            view = self.qualification_view()
        self.assertEqual(set(view['files']), {approved[0]})
        self.assertEqual(set(view['directories']), set(normal_source.QUALIFICATION_DIRECTORIES))
        self.assertEqual(view['selection']['qualification'], normal_source.QUALIFICATION_MARKER)
        normal_layout.validate_view(view, self.published)
        attempts = self.state/'attempts'
        attempts.mkdir(mode=0o700)
        source = attempts/('0'*32 + '.current')
        normal_layout.current_folder.materialize(self.published, source, view)
        self.assertEqual((source/approved[0]).read_bytes(), b'approved synthetic')
        self.assertFalse((source/unrelated[0]).exists())
        production = self.view()
        self.assertEqual(set(production['files']), {approved[0], unrelated[0]})
        self.assertNotIn('qualification', production['selection'])
        self.selection['after_rowid'] = 1
        with self.assertRaises(ExportError): self.qualification_view()  # selected capture cutoff

    def test_qualification_keeps_selected_settlement_and_hash_guards(self):
        item = self.capture(normal_source.QUALIFICATION_FILES[0])
        self.generation([item], settled=False)
        with self.assertRaises(ExportError): self.qualification_view()
        self.generation([(item[0], item[1], None)])
        with self.assertRaises(ExportError): self.qualification_view()
        self.generation([item])
        view = self.qualification_view()
        payload = self.published/'History'/view['files'][item[0]]['capture_id']/'files'/item[0]
        payload.chmod(0o600); payload.write_bytes(b'corrupted')
        with self.assertRaises(ExportError): self.qualification_view()

    def test_qualification_empty_vs_unavailable_and_global_guards(self):
        unrelated = self.capture('unrelated.txt')
        self.generation([unrelated])
        self.selection['after_rowid'] = 1
        with self.assertRaises(ExportError): self.view()  # ordinary cutoff unchanged
        qualified = self.qualification_view()
        self.assertEqual(qualified['files'], {})
        self.assertEqual(qualified['directories'], [])
        normal_layout.validate_view(qualified, self.published)
        for complete in (None, False):
            self.generation([unrelated], complete=complete)
            with self.assertRaises(ExportError): self.qualification_view()
            if self.inventory.accepting: self.inventory.finish(False)
        self.generation([], complete=True)
        self.assertEqual(self.qualification_view()['files'], {})
        with self.assertRaises(backup.SafeError):
            normal_layout.validate_view({'unavailable': True}, self.published)

    def test_binding_stats_named_remote_children(self):
        normal_layout.Layout(self.binding_controller()).check_binding()
        self.assertEqual(self.rc.calls, [('operations/stat', {'fs': 'fixture:', 'remote': path})
            for path in ('CloudStick-Lite', 'CloudStick-Lite/Files', 'CloudStick-Lite/History/Changes')])

    def test_binding_adapter_rejects_old_empty_root_requests(self):
        for suffix in ('', '/Files', '/History/Changes'):
            with self.subTest(suffix=suffix), self.assertRaises(AssertionError):
                self.rc.call('operations/stat', {'fs': 'fixture:CloudStick-Lite' + suffix, 'remote': ''}, 1)
        with self.assertRaises(AssertionError):
            self.rc.call('operations/stat', {'fs': 'wrong:', 'remote': 'CloudStick-Lite'}, 1)

    def test_binding_refuses_malformed_results_and_changed_ids(self):
        good = [{'item': {'IsDir': True, 'ID': value}} for value in ('root', 'files', 'changes')]
        bad = [None, [], {}, {'item': None}, {'item': []}, {'item': 'root'},
               {'item': {'IsDir': True}}, {'item': {'IsDir': True, 'ID': None}},
               {'item': {'IsDir': True, 'ID': ''}}, {'item': {'IsDir': True, 'ID': 'wrong'}},
               {'item': {'IsDir': True, 'ID': 1}}]
        for index in range(3):
            for result in bad + [{'item': {'ID': good[index]['item']['ID'], 'IsDir': kind}}
                                 for kind in (False, None, 1, 'true')]:
                with self.subTest(index=index, result=result):
                    controller = self.binding_controller()
                    controller.call = unittest.mock.Mock(side_effect=good[:index] + [result])
                    with self.assertRaisesRegex(backup.SafeError, 'normal_root_identity_changed'):
                        normal_layout.Layout(controller).check_binding()
                    self.assertEqual(controller.call.call_count, index + 1)

    def test_binding_refuses_unsafe_configured_root_before_stat(self):
        for root in ('', '/Root', 'Root/', 'Root//child', '.', '..', 'Root/../child',
                     'Root/./child', 'Root\\child', 'Root\nchild', 'Root\x7fchild',
                     'a' * 4097, '/'.join(['a'] * 129)):
            with self.subTest(root=root):
                self.config['destination'] = 'fixture:' + root
                with self.assertRaisesRegex(backup.SafeError, 'normal_destination_path_unsupported'):
                    normal_layout.Layout(self.binding_controller()).check_binding()
        self.assertEqual(self.rc.calls, [])

    def test_full_callers_lifecycle_partition_and_repeat_tick(self):
        a = self.capture('Original folder/scan résumé.txt')
        gone = self.capture('gone.txt')
        self.generation([a, gone]); first = self.view()
        self.archive_then_layout()
        old_archive_index = copy.deepcopy(backup.read_json(self.state/'verified.json'))
        for path, payload in [('Original folder/scan résumé.txt', b'changed synthetic'),
                              ('Renamed folder/renamed.txt', b'synthetic')]:
            n = 2 if path == a[0] else 1
            item = self.capture(path, payload, n)
            self.generation([item]); self.view()
            self.archive_then_layout()
        self.assertTrue(self.rc.changes)
        self.assertTrue(any(name.endswith('/gone.txt') for name in self.rc.changes))
        self.generation([]); self.view()  # Explicit complete empty inventory may remove Files payloads.
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(set(self.rc.files), {'Empty folder'})
        before = self.rc.count('sync/sync')
        attempts_before = set((self.state/'attempts').iterdir())
        self.assertEqual(self.run_controller()['outcome'], 'up_to_date')
        self.assertEqual(set((self.state/'attempts').iterdir()), attempts_before)
        self.assertEqual(self.rc.count('sync/sync'), before)
        for key, values in old_archive_index.items():
            current = backup.read_json(self.state/'verified.json')[key]
            self.assertTrue(all(current[k] == v for k,v in values.items()))
        for endpoint, args in self.rc.calls:
            if endpoint == 'sync/copy':
                self.assertTrue(args['_config']['Immutable'])
                self.assertNotIn('BackupDir', args['_config'])
            if endpoint == 'sync/sync':
                self.assertFalse(args['_config']['Immutable'])
                self.assertTrue(args['dstFs'].endswith('/Files'))
                self.assertIn('/History/Changes/', args['_config']['BackupDir'])
                self.assertNotIn('_filter', args)
                self.assertTrue(Path(args['srcFs']).is_absolute())
                self.assertTrue(args['srcFs'].endswith('.current'))
        self.assertTrue((self.published/'History'/first['files'][a[0]]['capture_id']).is_dir())
        self.assertFalse((self.published/'current.json').exists())

    def test_pending_incomplete_unsettled_uncaptured_missing_and_cutoff_refuse(self):
        item = self.capture('a.txt')
        self.generation([item]); view = self.view()
        for complete in (None, False):
            self.generation([item], complete=complete)
            with self.assertRaises(ExportError): self.view()
            if self.inventory.accepting: self.inventory.finish(False)
        self.generation([item], settled=False)
        with self.assertRaises(ExportError): self.view()
        self.generation([('uncaptured.txt', 1, None)])
        with self.assertRaises(ExportError): self.view()
        self.generation([item]); self.selection['after_rowid'] = 1
        with self.assertRaises(ExportError): self.view()
        self.selection['after_rowid'] = 0
        payload = self.published/'History'/view['files']['a.txt']['capture_id']/'files/a.txt'
        payload.unlink()
        with self.assertRaises(ExportError): self.view()
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_metadata_bounds_and_source_rotation_guard(self):
        item = self.capture('a.txt'); self.generation([item])
        with patch.object(current_inventory, 'MAX_ROWS', 1), self.assertRaises(ValueError): self.view()
        with patch.object(current_inventory, 'MAX_BYTES', 1), self.assertRaises(ValueError): self.view()
        with self.assertRaisesRegex(ValueError, 'rotated'):
            projection(*self.readers, self.selection, self.published,
                       guard=lambda: (_ for _ in ()).throw(ValueError('rotated')), inventory_identity=[1, 4])

    def test_absent_and_refused_metadata_never_syncs(self):
        item = self.capture('a.txt'); self.generation([item]); self.view()
        self.run_controller()  # archive
        for value in (None, {'unavailable': True}):
            self.pointer.return_value = value
            self.assertEqual(self.run_controller()['outcome'], 'blocked')
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_foreign_preexisting_state_keeps_nonnull_protection(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.files = {'foreign.txt': {'IsDir': False,'ID':'foreign','Size':1}}
        self.assertEqual(self.run_controller()['reason'], 'normal_foreign_state_requires_review')
        self.assertIsNotNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_timeout_after_submit_never_resubmits_even_after_daemon_restart(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.unknown = True
        self.assertEqual(self.run_controller()['reason'], 'submission_outcome_unknown')
        active = self.active()
        self.rc.unknown = False
        self.assertEqual(self.run_controller()['reason'], 'reconcile_required')
        self.rc.identity = 'new-daemon'
        clock = FakeClock()
        result = backup.Controller(self.config, self.rc, clock=clock, sleep=clock.sleep).run(reconcile=True)
        self.assertEqual(result['reason'], 'normal_reconcile_requires_review')
        self.assertEqual(self.active()['attempt'], active['attempt'])
        self.assertEqual(self.rc.count('sync/sync'), 1)
        self.assertTrue(list((self.state/'attempts').glob('*.current')))

    def test_running_job_resume_and_off_preserve_custody(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True
        self.assertEqual(self.run_controller()['outcome'], 'running')
        attempt = self.active()['attempt']
        self.config['enabled'] = False
        self.assertEqual(self.run_controller()['outcome'], 'off_stop_requested')
        self.assertEqual(self.run_controller()['reason'], 'normal_off_reconcile_required')
        self.assertEqual(self.active()['attempt'], attempt)
        self.assertFalse((self.state/'normal-verified.json').exists())

    def test_byte_verification_failure_retains_old_map_and_history(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        previous = (self.state/'normal-verified.json').read_bytes()
        item = self.capture('a.txt', b'new synthetic', 2)
        self.generation([item]); self.view(); self.run_controller()  # new archive
        self.rc.check_success = False
        self.assertEqual(self.run_controller()['reason'], 'normal_verification_failed')
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), previous)
        self.assertIsNotNone(self.active())

    def test_state_commit_failure_resumes_same_job_preserving_prior_map(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        real = normal_layout.atomic_json
        def fail(path, value):
            if path.name == 'normal-verified.json': raise OSError('synthetic commit failure')
            real(path, value)
        with patch.object(normal_layout, 'atomic_json', side_effect=fail):
            self.assertEqual(self.run_controller()['reason'], 'local_io_error')
        # Existing controller blocks safely, preserving unknown completion evidence.
        self.assertIsNotNone(self.active())
        self.assertFalse((self.state/'normal-verified.json').exists())
        count = self.rc.count('sync/sync')
        self.assertEqual(self.run_controller()['reason'], 'reconcile_required')
        self.assertEqual(self.rc.count('sync/sync'), count)

    def test_identity_and_mode_changes_never_use_previous_verification(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.config['normal_layout']['destination_identity'] = '0'*64
        self.assertEqual(self.run_controller()['reason'], 'normal_destination_changed')
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_reserved_archive_namespace_cannot_be_repurposed(self):
        item = self.capture('a.txt'); self.generation([item]); self.view()
        (self.published/'History/Changes').mkdir()
        self.assertEqual(self.run_controller()['reason'], 'normal_reserved_archive_namespace')
        self.assertEqual(self.rc.count('sync/copy'), 0)
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_changed_source_after_native_completion_never_marks_verified(self):
        item = self.capture('a.txt'); self.generation([item]); view = self.view(); self.run_controller()
        self.rc.running = True
        self.run_controller()
        path = self.published/'History'/view['files']['a.txt']['capture_id']/'files/a.txt'
        path.chmod(0o644); path.write_bytes(b'synthetic tampering'); path.chmod(0o444)
        self.rc.running = False
        self.assertEqual(self.run_controller()['reason'], 'normal_source_changed')
        self.assertFalse((self.state/'normal-verified.json').exists())
        self.assertIsNotNone(self.active())

    def test_partial_native_failure_preserves_history_and_previous_maps(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        old = (self.state/'normal-verified.json').read_bytes()
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()  # precheck running
        # Finish precheck and submit copy, then simulate a native partial failure.
        self.rc.running = False
        original = self.rc.call
        def fail_after_precheck(endpoint, args, timeout):
            if endpoint == 'sync/sync': self.rc.fail_job = True
            return original(endpoint, args, timeout)
        self.rc.call = fail_after_precheck
        self.assertEqual(self.run_controller()['reason'], 'normal_job_failed_reconcile_required')
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), old)
        self.assertEqual(self.active()['previous']['view']['files'].keys(), {'a.txt'})

    def test_inventory_changes_between_precheck_and_sync_refuse_removal(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        prior_syncs = self.rc.count('sync/sync')
        self.pointer.return_value = {'unavailable': True}
        self.rc.running = False
        self.assertEqual(self.run_controller()['outcome'], 'deferred')
        self.assertIsNone(self.active())
        journal = list((self.state/'attempts').glob('*.json'))
        self.assertTrue(any(backup.read_json(p).get('deferred_reason') == 'normal_inventory_changed' for p in journal))
        self.assertEqual(self.rc.count('sync/sync'), prior_syncs)
        self.assertIn('a.txt', self.rc.files)
        self.view()  # producer completes its next coherent projection
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertIsNone(self.active())

    def test_off_before_mutable_submission_can_finish_without_unknown_work(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        result = self.run_controller(reload_config=lambda: dict(self.config, enabled=False))
        self.assertEqual(result['outcome'], 'off')
        self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_lost_job_or_daemon_cannot_release_native_source_lifetime(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        self.rc.identity = 'different-daemon'
        self.assertEqual(self.run_controller()['reason'], 'daemon_changed_reconcile_required')
        active = self.active()
        self.assertTrue(Path(active['source_fs']).is_dir())
        self.assertFalse((self.state/'normal-verified.json').exists())

    def test_postcommit_failure_keeps_old_map_in_attempt_and_does_not_resubmit(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        old = backup.read_json(self.state/'normal-verified.json')
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        with patch.object(backup.Controller, 'finish', side_effect=OSError('synthetic postcommit')):
            self.assertEqual(self.run_controller()['reason'], 'local_io_error')
        self.assertEqual(self.active()['previous'], old)
        committed = backup.read_json(self.state/'normal-verified.json')
        self.assertEqual(set(committed['view']['files']), {'b.txt'})
        copies = self.rc.count('sync/sync')
        self.assertEqual(self.run_controller()['reason'], 'reconcile_required')
        self.assertEqual(self.rc.count('sync/sync'), copies)

    def test_publication_cannot_contain_an_unselected_extra_file(self):
        item = self.capture('a.txt'); self.generation([item]); view = self.view(); self.run_controller()
        extra = self.published/'History'/view['files']['a.txt']['capture_id']/'files/extra.txt'
        extra.write_bytes(b'synthetic unselected payload'); extra.chmod(0o444)
        self.run_controller()  # Existing archive scanning remains independent.
        self.assertEqual(self.run_controller()['reason'], 'normal_source_changed')
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_current_cannot_inject_payloads(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        skeleton = Path(self.active()['source_fs'])
        skeleton.chmod(0o700)
        (skeleton/'injected.txt').write_bytes(b'synthetic foreign payload')
        self.rc.running = False
        self.assertEqual(self.run_controller()['reason'], 'normal_current_changed')
        self.assertFalse((self.state/'normal-verified.json').exists())

    def test_fresh_generation_same_selection_updates_observation_without_attempt(self):
        item = self.capture('a.txt'); self.generation([item]); first = self.view()
        self.archive_then_layout()
        before = set((self.state/'attempts').iterdir())
        syncs = self.rc.count('sync/sync')
        self.generation([item]); latest = self.view()
        self.assertNotEqual(first['generation'], latest['generation'])
        self.assertEqual(self.run_controller()['outcome'], 'up_to_date')
        self.assertEqual(self.rc.count('sync/sync'), syncs)
        self.assertEqual(set((self.state/'attempts').iterdir()), before)
        self.assertEqual(backup.read_json(self.state/'normal-verified.json')['view'], latest)
        changed = copy.deepcopy(latest)
        changed['selection']['catalog_identity'] = [99, 100]
        self.assertNotEqual(normal_layout.effective_view(changed), normal_layout.effective_view(latest))
        changed = copy.deepcopy(latest)
        changed['inventory_identity'] = [99, 100]
        self.assertNotEqual(normal_layout.effective_view(changed), normal_layout.effective_view(latest))
        changed = copy.deepcopy(latest)
        changed['files']['a.txt']['capture_id'] = 'another-capture'
        self.assertNotEqual(normal_layout.effective_view(changed), normal_layout.effective_view(latest))

    def test_same_content_refresh_at_precheck_copy_boundary_continues(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        self.generation([item]); latest = self.view()
        self.rc.running = False
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(backup.read_json(self.state/'normal-verified.json')['view'], latest)
        self.assertIsNone(self.active())

    def test_missing_history_never_commits_or_releases_custody(self):
        self.history_failure('missing', 'normal_foreign_files_state')

    def test_corrupt_history_never_commits_or_releases_custody(self):
        self.history_failure('corrupt', 'normal_verification_failed')

    def history_failure(self, fault, reason):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        previous = (self.state/'normal-verified.json').read_bytes()
        item = self.capture('a.txt', b'changed synthetic', 2)
        self.generation([item]); self.view(); self.run_controller()
        self.rc.history_fault = fault
        result = self.run_controller()
        self.assertIn(result['reason'], (reason, 'normal_history_missing'))
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), previous)
        self.assertIsNotNone(self.active())
        checks = [args for endpoint, args in self.rc.calls if endpoint == 'operations/check'
                  and '/History/Changes/' in args['dstFs']]
        if fault == 'corrupt':
            self.assertEqual(len(checks), 1)
            self.assertTrue(checks[0]['download'])
            self.assertFalse(checks[0]['oneWay'])
            self.assertTrue(checks[0]['_config']['Immutable'])
            self.assertTrue(checks[0]['srcFs'].endswith('.history-current'))
            self.assertEqual((Path(checks[0]['srcFs'])/'a.txt').read_bytes(), b'synthetic')

    def test_capture_exclusions_are_explicit_and_hidden_parent_is_eligible(self):
        eligible = self.capture('.parent/eligible.txt')
        self.inventory.begin()
        self.inventory.add('.parent', kind='directory', settled=True)
        self.inventory.add('System Volume Information', kind='directory', settled=True)
        self.inventory.add('Empty folder', kind='directory', settled=True)
        self.inventory.add(eligible[0], size=eligible[1], captured_n=eligible[2], settled=True)
        for path in ('.hidden', 'System Volume Information/index', 'System VolumeSuffix'):
            self.inventory.add(path, size=3, captured_n=None, settled=False)
        self.inventory.finish(True)
        export_batch(self.root/'state.db', self.retained, self.published, self.root/'staging')
        view = self.view()
        self.assertEqual(set(view['files']), {'.parent/eligible.txt'})
        normal_layout.validate_view(view, self.published)
        self.assertEqual(view['excluded'], {'files': 3, 'bytes': 9,
                         'reasons': {'dot_basename': 1, 'system_volume_prefix': 2}})
        self.archive_then_layout()
        self.assertIn('.parent/eligible.txt', self.rc.files)

    def test_no_history_phase_for_initial_or_unchanged_selection(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        self.generation([item]); self.view()
        self.assertEqual(self.run_controller()['outcome'], 'up_to_date')
        self.assertFalse(any('/History/Changes/' in args.get('dstFs', '')
                             for endpoint, args in self.rc.calls if endpoint == 'operations/check'))

    def test_eligible_uncaptured_under_hidden_parent_still_refuses(self):
        self.inventory.begin()
        self.inventory.add('.parent', kind='directory', settled=True)
        self.inventory.add('.parent/eligible.txt', size=3, captured_n=None, settled=True)
        self.inventory.finish(True)
        (self.published/'History').mkdir(parents=True)
        with self.assertRaises(ExportError): self.view()
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_changed_content_at_precheck_boundary_defers_without_sync(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        count = self.rc.count('sync/sync')
        self.generation([]); self.view()
        self.rc.running = False
        self.assertEqual(self.run_controller()['outcome'], 'deferred')
        self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), count)
        self.assertIn('a.txt', self.rc.files)

    def test_retained_history_over_lifetime_cap_is_never_enumerated(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        old = {f'old-{n}': {'ID': f'old-{n}', 'IsDir': True, 'Size': -1}
               for n in range(2050)}
        self.rc.changes.update(copy.deepcopy(old))
        item = self.capture('a.txt', b'new synthetic', 2)
        self.generation([item]); self.view(); self.run_controller()
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertTrue(all(self.rc.changes[k] == v for k, v in old.items()))
        record = backup.read_json(self.state/'normal-verified.json')
        self.assertNotIn('changes_listing', record)
        self.assertEqual(set(record['history_receipt']['entries']), {'a.txt'})
        self.assertEqual(self.run_controller()['outcome'], 'up_to_date')
        self.assertFalse(any(e == 'operations/list' and a['fs'].endswith('/History/Changes')
                             for e, a in self.rc.calls))

    def test_new_batch_collision_file_or_directory_never_submits(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        for is_dir in (False, True):
            self.rc.changes['collision'] = {'ID': 'foreign', 'IsDir': is_dir, 'Size': 0}
            with patch.object(normal_layout.uuid, 'uuid4') as uid:
                uid.return_value.hex = 'collision'
                self.assertEqual(self.run_controller()['reason'], 'normal_history_collision')
            self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_wire_bound_refuses_before_custody_or_sync(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        with patch.object(normal_layout, 'WIRE_BUDGET', 512):
            self.assertEqual(self.run_controller()['reason'],
                             'normal_selection_unsupported_reduce_rows_or_path_depth')
        self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), 0)
        for paths in ([str(i) for i in range(2049)],
                      [('a' * 500 + '/' + str(i)) for i in range(700)]):
            with self.assertRaisesRegex(backup.SafeError, 'normal_selection_unsupported'):
                normal_layout.supported_view({'files': {}, 'directories': paths})

    def test_actual_current_wire_boundary_refuses_before_mutation(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.run_controller()
        view = copy.deepcopy(self.pointer.return_value)
        view['files'] = {}
        view['directories'] = [f'd{n:04d}' for n in range(1006)]
        normal_layout.supported_view(view)
        view['directories'].append('d1006')
        self.pointer.return_value = view
        self.assertEqual(self.run_controller()['reason'],
                         'normal_selection_unsupported_reduce_rows_or_path_depth')
        self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), 0)

    def test_displaced_parent_rows_are_bounded_before_custody(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        item = self.capture('b.txt'); self.generation([item]); self.view(); self.run_controller()
        real = normal_layout.displaced_view
        def oversized(previous, current):
            result = real(previous, current)
            result['directories'] = [str(i) for i in range(2048)]
            return result
        count = self.rc.count('sync/sync')
        with patch.object(normal_layout, 'displaced_view', side_effect=oversized):
            self.assertEqual(self.run_controller()['reason'],
                             'normal_selection_unsupported_reduce_rows_or_path_depth')
        self.assertIsNone(self.active())
        self.assertEqual(self.rc.count('sync/sync'), count)

    def test_batch_identity_change_during_byte_check_never_commits(self):
        self.history_failure('replace-root', 'normal_history_changed')

    def test_extra_history_never_commits(self):
        self.history_failure('extra', 'normal_foreign_files_state')

    def test_old_candidate_schema_is_refused_without_reinterpretation(self):
        item = self.capture('a.txt'); self.generation([item]); self.view(); self.archive_then_layout()
        path = self.state/'normal-verified.json'
        record = backup.read_json(path); record.pop('normal_schema')
        backup.atomic_json(path, record)
        before = path.read_bytes()
        self.assertEqual(self.run_controller()['reason'], 'normal_state_schema_requires_review')
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNone(self.active())

    def test_ordinary_copies_pin_bytes_across_pointer_refresh_and_cleanup(self):
        a = self.capture('One folder/same résumé.txt', b'aaaa')
        b = self.capture('Two folder/same résumé.txt', b'bbbb')
        self.generation([a, b]); view = self.view(); self.run_controller()
        archive_before = (self.state/'verified.json').read_bytes()
        self.rc.running = True; self.run_controller()
        active = self.active()
        current = Path(active['source_fs'])
        self.assertEqual((current/a[0]).read_bytes(), b'aaaa')
        self.assertEqual((current/b[0]).read_bytes(), b'bbbb')
        self.assertEqual(current.stat().st_mode & 0o777, 0o500)
        self.assertEqual((current/a[0]).stat().st_mode & 0o777, 0o400)
        published = self.published/'History'/view['files'][a[0]]['capture_id']/'files'/a[0]
        self.assertNotEqual((current/a[0]).stat().st_ino, published.stat().st_ino)
        self.assertEqual((current/a[0]).stat().st_nlink, 1)
        # Export may advance while the native job is using the old source.
        newer = self.capture(a[0], b'cccc', 2)
        self.generation([newer]); self.view()
        self.assertEqual(self.run_controller()['outcome'], 'running')
        self.assertEqual((current/a[0]).read_bytes(), b'aaaa')
        self.rc.target_view = view  # native submitted job, not later pointer
        self.rc.running = False
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertTrue(current.is_dir())
        self.assertEqual((self.state/'verified.json').read_bytes(), archive_before)
        self.rc.target_view = self.pointer.return_value
        self.archive_then_layout()
        latest = backup.read_json(self.state/'normal-verified.json')
        self.assertFalse(current.exists())
        self.assertTrue(Path(latest['source_fs']).is_dir())
        self.assertEqual(latest['retired_sources'], [])
        self.assertFalse(list((self.state/'attempts').glob('*.history-current')))
        self.assertEqual(len(list((self.state/'attempts').glob('*.current'))), 1)
        self.assertEqual(published.read_bytes(), b'aaaa')

    def test_partial_rebuild_keeps_old_map_and_blocks_resubmit(self):
        import current_folder
        a = self.capture('a.txt'); self.generation([a]); self.view(); self.archive_then_layout()
        previous = (self.state/'normal-verified.json').read_bytes()
        b = self.capture('b.txt'); self.generation([b]); self.view(); self.run_controller()
        def interrupted(source, path, view):
            path.mkdir(mode=0o700)
            (path/'partial').write_bytes(b'partial')
            raise OSError('synthetic interrupted copy')
        count = self.rc.count('sync/sync')
        with patch.object(current_folder, 'materialize', side_effect=interrupted):
            self.assertEqual(self.run_controller()['reason'], 'local_io_error')
        self.assertEqual((self.state/'normal-verified.json').read_bytes(), previous)
        self.assertTrue((Path(self.active()['source_fs'])/'partial').exists())
        self.assertEqual(self.run_controller()['reason'], 'reconcile_required')
        self.assertEqual(self.rc.count('sync/sync'), count)

    def test_replaced_or_linked_current_cannot_commit(self):
        a = self.capture('a.txt'); self.generation([a]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        path = Path(self.active()['source_fs'])/'a.txt'
        path.parent.chmod(0o700)
        path.unlink()
        path.write_bytes(b'synthetic')
        path.chmod(0o400)
        path.parent.chmod(0o500)
        self.rc.running = False
        self.assertEqual(self.run_controller()['reason'], 'normal_current_changed')
        self.assertIsNotNone(self.active())
        self.assertFalse((self.state/'normal-verified.json').exists())

    def test_previous_current_is_pinned_through_async_precheck(self):
        a = self.capture('a.txt'); self.generation([a]); self.view(); self.archive_then_layout()
        old = backup.read_json(self.state/'normal-verified.json')
        b = self.capture('b.txt'); self.generation([b]); self.view(); self.run_controller()
        self.rc.running = True; self.run_controller()
        self.assertEqual(self.active()['phase'], 'normal_precheck')
        file = Path(old['source_fs'])/'a.txt'
        file.chmod(0o600); file.write_bytes(b'synthetic'); file.chmod(0o400)
        before = self.rc.count('sync/sync')
        self.rc.running = False
        self.assertEqual(self.run_controller()['reason'], 'normal_current_changed')
        self.assertEqual(self.rc.count('sync/sync'), before)
        self.assertTrue(Path(old['source_fs']).is_dir())

    def test_history_current_is_pinned_through_async_download_check(self):
        a = self.capture('a.txt'); self.generation([a]); self.view(); self.archive_then_layout()
        b = self.capture('b.txt'); self.generation([b]); self.view(); self.run_controller()
        original = self.rc.call
        def hold_history(endpoint, args, timeout):
            if endpoint == 'job/status':
                job_endpoint, parameters = self.rc.jobs[args['jobid']]
                self.rc.running = (job_endpoint == 'operations/check'
                                   and '/History/Changes/' in parameters['dstFs'])
            return original(endpoint, args, timeout)
        with patch.object(self.rc, 'call', side_effect=hold_history):
            self.assertEqual(self.run_controller()['outcome'], 'running')
        self.assertEqual(self.active()['phase'], 'normal_history_verify')
        path = Path(self.active()['history_source_fs'])/'a.txt'
        path.chmod(0o600); path.write_bytes(b'synthetic'); path.chmod(0o400)
        self.rc.running = False
        self.assertEqual(self.run_controller()['reason'], 'normal_current_changed')
        self.assertTrue(path.is_file())

    def test_three_rapid_versions_archive_before_current_and_same_size(self):
        first = self.capture('a.txt', b'1111')
        self.generation([first]); self.view(); self.archive_then_layout()
        self.capture('a.txt', b'2222', 2)
        third = self.capture('a.txt', b'3333', 3)
        self.generation([third]); view = self.view()
        before = self.rc.count('sync/sync')
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(self.rc.count('sync/sync'), before)
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        record = backup.read_json(self.state/'normal-verified.json')
        self.assertEqual((Path(record['source_fs'])/'a.txt').read_bytes(), b'3333')
        self.assertEqual(len(list((self.published/'History').iterdir())), 3)
        self.assertNotIn('fixture-2', {i['capture_id'] for i in view['files'].values()})
        self.assertEqual(self.rc.files['a.txt']['Hashes']['sha256'], hashlib.sha256(b'3333').hexdigest())

    def test_legacy_default_uses_only_original_archive_partition(self):
        item = self.capture('a.txt'); self.generation([item]); self.view()
        del self.config['normal_layout']
        self.assertEqual(self.run_controller()['outcome'], 'verified')
        self.assertEqual(self.run_controller()['outcome'], 'up_to_date')
        self.assertEqual(self.rc.count('sync/sync'), 0)
        self.assertFalse((self.state/'normal-verified.json').exists())


if __name__ == '__main__':
    unittest.main()
