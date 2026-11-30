"""Synthetic roots/SQLite/provider stubs only; no Pi, cloud, mounts or credentials."""
import ast
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import sys
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock, patch

import upload_guard
from upload_guard import UploadQualification, QualificationRefused, SCOPE_FILES, QUALIFICATION
from appliance_runtime import UploadPolicy, UploadsDisabled


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.directory = self.root / QUALIFICATION
        self.directory.mkdir(parents=True, mode=0o700)
        self.local = self.root / 'var/cloudstick/versions/CloudStick-Qualification-UnitTest01/v1_a.pdf'
        self.local.parent.mkdir(parents=True)
        self.data = b'%PDF-1.7\nsynthetic retained version\n'
        self.local.write_bytes(self.data); self.local.chmod(0o444)
        self.file = {'path': 'CloudStick-Qualification-UnitTest01/a.pdf', 'n': 1,
                     'size': len(self.data), 'sha256': hashlib.sha256(self.data).hexdigest()}
        self.row = dict(self.file, local=str(self.local), md5=hashlib.md5(self.data).hexdigest(),
                        status='queued', attempts=0, next_retry=0)
        source = self.root / 'opt/cloudstick'; source.mkdir(parents=True)
        for name in SCOPE_FILES:
            (source/name).write_bytes(('synthetic source ' + name).encode())
        config = self.root / 'etc/cloudstick/cloudstick.conf'; config.parent.mkdir(parents=True)
        config.write_text('[cloudstick]\ncloud_uploads_enabled=yes\n')
        now = int(time.time())
        self.scope = {'schema': 1, 'id': 'CS-UPLOAD-SCOPE-UnitTest01', 'created': now-1,
                      'expires': now+120, 'files': [self.file], 'max_commands': 6, 'max_bytes': 6*1024*1024,
                      'source_hashes': {n: hashlib.sha256((source/n).read_bytes()).hexdigest() for n in SCOPE_FILES},
                      'config_sha256': hashlib.sha256(config.read_bytes()).hexdigest()}
        self.seal()
        for path in self.root.rglob('*'):
            path.chmod(0o755 if path.is_dir() else (0o444 if path == self.local else 0o644))
        self.gate = UploadQualification(self.root, uid=os.getuid())
        self.execute = Mock(return_value=(0, ''))
        self.db = sqlite3.connect(':memory:'); self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        tree = ast.parse(Path(__file__).with_name('cloudstick_service.py').read_text())
        self.schema = next(n.value.args[0].value for n in tree.body if isinstance(n, ast.Expr)
                           and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute)
                           and n.value.func.attr == 'executescript')
        self.db.executescript(self.schema)
        self.insert(self.row)
        self.other = dict(self.row, path='unrelated.pdf', sha256='d'*64, attempts=3, next_retry=1)
        self.insert(self.other)
        self.ns = {'qualification': self.gate, 'qualification_error': None,
                   'QualificationRefused': QualificationRefused, 'UploadsDisabled': UploadsDisabled,
                   'policy': UploadPolicy(self.root/'policy.json'), 'db': self.db,
                   'MAX_ATTEMPTS': 8, 'BASE': 30, 'REMOTE': 'synthetic:unchanged',
                   'time': time, 'os': os, 'receive_policy': lambda: None, 'paused': lambda: False,
                   'maybe_report': Mock(), 'pulse': Mock(), 'event': Mock(), 'telemetry': {},
                   'policy_channel_error': None}
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in
                     ('qualification_call', 'upload_command', 'upload_heartbeat', 'upload', 'upload_policy_state', 'qualification_policy_error')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'actual-uploader', 'exec'), self.ns)

    def seal(self):
        raw = json.dumps(self.scope).encode()
        (self.directory/'scope.json').write_bytes(raw)
        (self.directory/'budget.json').write_text(json.dumps({'scope_sha256': hashlib.sha256(raw).hexdigest(),
            'commands': 0, 'bytes': 0, 'last_time': self.scope['created']}))

    def insert(self, row):
        fields = tuple(row)
        self.db.execute('insert into versions('+','.join(fields)+') values('+','.join('?' for _ in fields)+')',
                        tuple(row[k] for k in fields)); self.db.commit()

    def run_command(self, gate=None, row=None, args=None, heartbeat=None):
        return (gate or self.gate).command(row or self.row, args or ['rclone', 'copyto', str(self.local), 'synthetic:target'],
            Mock(), heartbeat or self.gate.check, 1800, self.execute)

    def test_actual_uploader_verifies_only_exact_version_and_leaves_new_due_rows_unchanged(self):
        before = tuple(self.db.execute("select * from versions where path='unrelated.pdf'").fetchone())
        def provider(args, progress, heartbeat, timeout):
            heartbeat()
            self.assertLessEqual(timeout, 120)
            self.assertEqual(args[-4:], ['--retries','1','--low-level-retries','1'])
            if args[1] == 'copyto':
                self.insert(dict(self.other, path='newly-captured.pdf'))
                return 0, ''
            return 0, self.row['md5'] + ' synthetic'
        self.ns['measured_command'] = Mock(side_effect=provider)
        self.ns['upload'](); self.ns['upload']()
        self.assertEqual(self.ns['measured_command'].call_count, 2)
        self.assertEqual(self.db.execute('select status from versions where path=?', (self.file['path'],)).fetchone()[0], 'verified')
        self.assertEqual(tuple(self.db.execute("select * from versions where path='unrelated.pdf'").fetchone()), before)
        self.assertEqual(tuple(self.db.execute("select status,attempts,next_retry from versions where path='newly-captured.pdf'").fetchone()), ('queued',3,1))

    def test_same_path_historical_or_changed_metadata_cannot_be_selected(self):
        self.insert(dict(self.row, n=2))
        self.assertEqual(self.gate.candidates(self.db,8,time.time())[0]['n'], 1)
        self.db.execute('update versions set size=size+1 where path=? and n=1', (self.file['path'],))
        with self.assertRaises(QualificationRefused): self.gate.candidates(self.db,8,time.time())

    def test_outside_retained_root_and_traversal_paths_are_rejected(self):
        outside = self.root/'outside.pdf'; outside.write_bytes(self.data); outside.chmod(0o444)
        for local in (str(outside), str(self.local.parent/'..'/'..'/'..'/'..'/'outside.pdf')):
            with self.assertRaises(QualificationRefused): self.run_command(row=dict(self.row,local=local))
        self.execute.assert_not_called()

    def test_missing_changed_writable_and_linked_retained_copy_refuse_before_provider(self):
        for variant in ('missing', 'changed', 'writable', 'symlink'):
            with self.subTest(variant=variant):
                self.local.unlink(missing_ok=True)
                if variant == 'symlink': self.local.symlink_to(self.root/'etc/cloudstick/cloudstick.conf')
                elif variant != 'missing':
                    self.local.write_bytes(b'x'*len(self.data) if variant == 'changed' else self.data)
                    self.local.chmod(0o644 if variant == 'writable' else 0o444)
                with self.assertRaises(QualificationRefused): self.run_command()
        self.execute.assert_not_called()

    def test_expiry_before_and_during_provider_and_monotonic_deadline(self):
        self.gate.check()
        with patch('upload_guard.time.time', return_value=self.scope['expires']):
            with self.assertRaises(QualificationRefused): self.run_command()
        self.execute.assert_not_called()
        def child(*args, **kwargs):
            with patch('upload_guard.time.time', return_value=self.scope['expires']):
                args[2]()
        self.execute.side_effect = child
        with self.assertRaises(QualificationRefused): self.run_command()
        with patch('upload_guard.time.monotonic', return_value=self.gate.deadline+1):
            with self.assertRaises(QualificationRefused): self.gate.check()

    def test_budget_and_source_pins_survive_restart_and_refuse_downgrade_even_on(self):
        self.scope['max_commands'] = 1; self.seal()
        self.run_command()
        restarted = UploadQualification(self.root,uid=os.getuid())
        with self.assertRaises(QualificationRefused): self.run_command(restarted)
        self.assertEqual(self.execute.call_count, 1)
        self.assertTrue(restarted.compatible())
        self.assertFalse(restarted.compatible({'opt/cloudstick/cloudstick_service.py': '0'*64}))
        factory = lambda root: UploadQualification(root,uid=os.getuid())
        with patch.object(upload_guard, 'UploadQualification', side_effect=factory):
            self.assertTrue(upload_guard.allowed(self.root))
            self.assertFalse(upload_guard.allowed(self.root, {'opt/cloudstick/cloudstick_service.py': '0'*64}))
            self.assertFalse(upload_guard.allowed(self.root, {'opt/cloudstick/cloudstick_service.py': None}))
            with patch('upload_guard.time.time',return_value=self.scope['expires']+1):
                self.assertTrue(upload_guard.allowed(self.root))  # Compatible Off recovery, not provider permission.
        (self.root/'opt/cloudstick/progress.py').write_bytes(b'changed')
        with self.assertRaises(QualificationRefused): self.run_command(restarted)

    def test_missing_changed_scope_or_journal_never_becomes_unrestricted(self):
        self.gate.check()
        original = (self.directory/'scope.json').read_bytes()
        for path, replacement in ((self.directory/'scope.json', b'{}'), (self.directory/'budget.json', b'{}')):
            old = path.read_bytes(); path.write_bytes(replacement)
            with self.assertRaises(QualificationRefused): self.gate.check()
            path.unlink()
            with self.assertRaises(QualificationRefused): self.gate.check()
            path.write_bytes(old); path.chmod(0o644)
        self.assertEqual((self.directory/'scope.json').read_bytes(), original)
        self.directory.rename(self.directory.with_name('preserved'))
        with self.assertRaises(QualificationRefused): self.gate.check()

    def test_unknown_scope_added_to_running_normal_service_requires_restart(self):
        another = self.root/'normal'; another.mkdir()
        gate = UploadQualification(another,uid=os.getuid()); self.assertIsNone(gate.check())
        (another/QUALIFICATION).mkdir(parents=True)
        with self.assertRaises(QualificationRefused): gate.check()

    def test_restart_requeue_changes_only_selected_intermediate_rows(self):
        self.db.execute("update versions set status='uploading'")
        self.gate.requeue(self.db)
        rows = self.db.execute('select path,status from versions order by path').fetchall()
        self.assertEqual([row['status'] for row in rows], ['queued','uploading'])
        self.db.execute("update versions set status='uploaded'")
        (self.directory/'scope.json').write_text('{}')
        self.gate.requeue(self.db)
        self.assertEqual([r[0] for r in self.db.execute('select status from versions')], ['uploaded','uploaded'])

    def test_scope_failure_is_sticky_and_cannot_acknowledge_on_but_off_can_drain(self):
        self.ns['policy'].request(True, 1)
        (self.directory/'scope.json').unlink()
        with self.assertRaises(UploadsDisabled): self.ns['upload']()
        error = self.ns['qualification_error']; self.assertEqual(error,'qualification_needs_review')
        self.ns['policy'].acknowledge_idle(error=self.ns['qualification_policy_error']())
        state = self.ns['upload_policy_state']()
        self.assertFalse(state['applied_enabled']); self.assertIsNone(state['applied_revision'])
        self.assertEqual(state['error'], 'policy_needs_review')
        self.seal()
        with self.assertRaises(UploadsDisabled): self.ns['upload']()
        self.ns['policy'].request(False,2); self.ns['policy'].acknowledge_idle(error=error)
        state = self.ns['upload_policy_state']()
        self.assertFalse(state['applied_enabled']); self.assertEqual(state['applied_revision'],2)
        self.assertIsNone(state['error'])

    def test_byte_budget_is_reserved_before_work_and_not_reset_after_child_failure(self):
        self.scope['max_bytes'] = len(self.data); self.seal()
        self.execute.side_effect = TimeoutError('synthetic')
        with self.assertRaises(TimeoutError): self.run_command()
        with self.assertRaises(QualificationRefused): self.run_command(UploadQualification(self.root,uid=os.getuid()))
        self.assertEqual(self.execute.call_count,1)

    def test_parallel_reservations_cannot_exceed_one_command(self):
        self.scope['max_commands'] = 1; self.seal()
        def reserve(_):
            gate = UploadQualification(self.root, uid=os.getuid())
            try:
                self.run_command(gate, heartbeat=gate.check)
                return True
            except QualificationRefused:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(reserve, range(2))), [False, True])
        self.assertEqual(self.execute.call_count, 1)
        self.assertEqual(json.loads((self.directory/'budget.json').read_text())['commands'], 1)

    def test_scope_loss_reaps_real_synthetic_child_before_off_acknowledgement(self):
        from progress import measured_command
        pid = self.root/'child.pid'
        def heartbeat():
            if pid.exists():
                (self.directory/'budget.json').unlink(missing_ok=True)
            self.ns['upload_heartbeat']()
        def command(args, progress, ignored, timeout):
            return measured_command([sys.executable, '-c',
                "import os,time,pathlib;pathlib.Path("+repr(str(pid))+").write_text(str(os.getpid()));time.sleep(10)"],
                progress, heartbeat, timeout=3)
        self.ns['measured_command'] = command
        before = tuple(self.db.execute("select * from versions where path='unrelated.pdf'").fetchone())
        self.ns['upload']()
        self.assertTrue(pid.exists())
        with self.assertRaises(ProcessLookupError): os.kill(int(pid.read_text()), 0)
        self.assertEqual(self.ns['qualification_error'], 'qualification_needs_review')
        self.assertEqual(tuple(self.db.execute("select * from versions where path='unrelated.pdf'").fetchone()), before)
        self.ns['policy'].request(False, 2)
        self.ns['policy'].acknowledge_idle(error=self.ns['qualification_error'])
        self.assertEqual(self.ns['policy'].snapshot()['applied_revision'], 2)

    def test_invalid_or_unprotected_manifest_is_refused_and_update_does_not_overwrite_guard(self):
        original = json.loads(json.dumps(self.scope))
        for mutate in (lambda p:p.update(schema=True), lambda p:p.update(max_commands=7),
                       lambda p:p.update(expires=p['created']+601), lambda p:p['files'][0].update(n=True),
                       lambda p:p['files'][0].update(path='CloudStick-Qualification-test/../private'),
                       lambda p:p['files'][0].update(size=1024*1024+1)):
            self.scope = json.loads(json.dumps(original)); mutate(self.scope); self.seal()
            with self.assertRaises(QualificationRefused): UploadQualification(self.root,uid=os.getuid()).check()
        self.scope = original; self.seal()
        (self.directory/'scope.json').chmod(0o666)
        with self.assertRaises(QualificationRefused): self.gate.check()
        (self.directory/'scope.json').chmod(0o644)
        other = self.root/'candidate'; other.mkdir()
        for name in SCOPE_FILES: (other/name).write_bytes(b'older incompatible software')
        factory = lambda root: UploadQualification(root,uid=os.getuid())
        write = Mock()
        with patch.object(upload_guard, 'UploadQualification', side_effect=factory):
            with self.assertRaisesRegex(ValueError, 'Qualification software needs review'):
                upload_guard.prepare(other,self.root,write)
        write.assert_not_called()


if __name__ == '__main__': unittest.main()
