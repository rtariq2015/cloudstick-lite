"""Exercise actual service functions without requiring Pi mounts or credentials."""
import ast
import uuid
from appliance_runtime import committed_ids, UploadPolicy, UploadsDisabled
from inventory_catalog import InventoryCatalog
from upload_guard import UploadQualification, QualificationRefused
from contextlib import contextmanager
import os
import sqlite3
import time
import unittest
import hashlib
import json
import shutil
import tempfile
import types
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import Mock
from pathlib import Path

SOURCE = ast.parse(Path(__file__).with_name('cloudstick_service.py').read_text())
SCHEMA = next(n.value.args[0].value for n in SOURCE.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == 'executescript')


class SeenDict(dict):
    def begin_scan(self): pass
    def finish_scan(self, complete): self.last_complete = complete


class BackupCycleReportingTests(unittest.TestCase):
    def iteration(self, allowed):
        @contextmanager
        def cycle(): yield allowed
        ns = {'backup_cycle': cycle, 'scan': Mock(side_effect=OSError('synthetic scan failure')),
              'upload': Mock(), 'maybe_report': Mock(), 'observed': types.SimpleNamespace(accepting=False)}
        node = next(n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'backup_iteration')
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'cloudstick_service.py', 'exec'), ns)
        ns['backup_iteration']()
        return ns

    def test_failed_allowed_scan_still_reports_and_does_not_upload(self):
        ns = self.iteration(True)
        ns['maybe_report'].assert_called_once_with(); ns['upload'].assert_not_called()

    def test_paused_cycle_does_not_scan_upload_or_report(self):
        ns = self.iteration(False)
        for name in ('scan', 'upload', 'maybe_report'): ns[name].assert_not_called()


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:'); self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("insert into versions(path,n,captured_at,size,sha256,md5,local) values('qa.csv',1,0,100,'sha','matching','/local/qa.csv')"); self.db.commit()
        committed_ids(self.db)
        self.directory = tempfile.TemporaryDirectory()
        self.observed = InventoryCatalog(str(Path(self.directory.name) / 'inventory.db'))
        self.snapshots = []
        self.ns = {'db': self.db, 'time': time, 'os': os, 'json': json, 'usb_inventory': None, 'online': lambda: True, 'MAX_ATTEMPTS': 8, 'BASE': 30, 'REMOTE': 'test:QA', 'activity': None, 'telemetry': {}, 'last_report': 0, 'observed': self.observed, 'uuid': uuid,
                   'policy': UploadPolicy(Path(self.directory.name)/'policy.json'),
                   'qualification': UploadQualification(Path(self.directory.name)), 'qualification_error': None,
                   'QualificationRefused': QualificationRefused,
                   'paused': lambda: False, 'UploadsDisabled': UploadsDisabled, 'receive_policy': lambda: None}
        functions = [n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name in ('pulse', 'maybe_report', 'event', 'upload', 'upload_heartbeat', 'qualification_call', 'upload_command')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'cloudstick_service.py', 'exec'), self.ns)
        def report():
            row = self.db.execute('select status from versions').fetchone()
            self.snapshots.append((row['status'], dict(self.ns['telemetry'].get(('qa.csv', 1), {}))))
        self.ns['report'] = report
        self.ns['report_signal'] = types.SimpleNamespace(set=lambda: self.ns['report']())

    def tearDown(self):
        self.db.close(); self.observed.close(); self.directory.cleanup()

    def run_upload(self, checksum):
        def command(args, progress, heartbeat, timeout):
            if args[1] == 'copyto':
                progress({'bytes': 64, 'totalBytes': 100, 'speed': 32, 'eta': 2}); heartbeat()
                return 0, ''
            self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], 'uploaded')
            return 0, checksum + ' qa.csv'
        self.ns['measured_command'] = command
        self.ns['upload']()

    def test_transient_uploaded_write_failure_is_retried_without_restart(self):
        actual=self.db
        class FailOnce:
            pending=True
            def execute(self,sql,*args):
                if "set status='uploaded'" in sql and self.pending:
                    self.pending=False
                    raise sqlite3.OperationalError('synthetic database busy')
                return actual.execute(sql,*args)
            def __getattr__(self,key):return getattr(actual,key)
        self.ns['db']=FailOnce()
        with self.assertRaises(sqlite3.OperationalError): self.run_upload('matching')
        self.assertEqual(actual.execute('select status from versions').fetchone()[0],'uploading')
        self.run_upload('matching')
        row=actual.execute('select status,attempts from versions').fetchone()
        self.assertEqual(tuple(row),('verified',0))

    def test_measured_transfer_checks_checksum_before_verified(self):
        self.run_upload('matching')
        self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], 'verified')
        self.assertTrue(any(status == 'uploaded' and t.get('stage') == 'verifying' for status, t in self.snapshots))
        self.assertEqual(self.ns['telemetry'][('qa.csv', 1)]['bytesDone'], 100)

    def test_failed_network_probe_does_not_gate_provider_upload(self):
        self.ns['online'] = Mock(return_value=False)
        self.run_upload('matching')
        self.ns['online'].assert_not_called()
        self.assertEqual(self.db.execute('select status from versions').fetchone()[0], 'verified')

    def test_provider_failure_schedules_retry_and_preserves_capture(self):
        self.ns['measured_command'] = Mock(return_value=(1, 'private provider details'))
        before = time.time()
        self.ns['upload']()
        row = self.db.execute('select * from versions').fetchone()
        self.assertEqual((row['status'], row['attempts'], row['sha256'], row['local']), ('failed', 1, 'sha', '/local/qa.csv'))
        self.assertGreaterEqual(row['next_retry'], before + 30)
        self.assertNotIn('private', row['last_error'])
        self.ns['measured_command'].reset_mock()
        self.ns['upload']()
        self.ns['measured_command'].assert_not_called()
        self.db.execute('update versions set next_retry=0')
        self.run_upload('matching')
        self.assertEqual(self.db.execute('select status,attempts from versions').fetchone()[:], ('verified', 1))

    def test_retry_limit_and_verified_rows_are_not_reuploaded(self):
        self.ns['measured_command'] = Mock()
        for status, attempts in [('failed', 8), ('verified', 0)]:
            self.db.execute('update versions set status=?,attempts=?', (status, attempts))
            self.ns['upload']()
        self.ns['measured_command'].assert_not_called()

    def test_upload_off_kills_active_child_and_keeps_queue_attempts_and_history(self):
        import sys
        from progress import measured_command
        pidfile=Path(self.directory.name)/'child.pid'
        def command(args, progress, heartbeat, timeout):
            def tick():
                if pidfile.exists():
                    self.ns['policy'].request(False,1)
                heartbeat()
            return measured_command([sys.executable,'-c',
                'import os,sys,time;open(sys.argv[1],"w").write(str(os.getpid()));time.sleep(30)',str(pidfile)],
                progress,tick,timeout=3)
        before=tuple(self.db.execute('select sha256,local,attempts,next_retry from versions').fetchone())
        self.ns['measured_command']=command
        self.ns['upload']()
        after=tuple(self.db.execute('select sha256,local,attempts,next_retry from versions').fetchone())
        self.assertEqual(before,after)
        self.assertEqual(self.db.execute('select status from versions').fetchone()[0],'queued')
        self.assertIsNone(self.ns['policy'].snapshot()['applied_revision'])
        with self.assertRaises(ProcessLookupError):os.kill(int(pidfile.read_text()),0)
        self.ns['policy'].acknowledge_idle()
        self.assertEqual(self.ns['policy'].snapshot()['applied_revision'],1)

    def test_wrong_checksum_is_failed_not_verified(self):
        self.run_upload('wrong')
        row = self.db.execute('select status, attempts from versions').fetchone()
        self.assertEqual(tuple(row), ('failed', 1))

    def test_startup_requeues_interrupted_upload_but_keeps_verified(self):
        for old, expected in [('uploading', 'queued'), ('uploaded', 'queued'), ('verified', 'verified')]:
            self.db.execute('update versions set status=?', (old,))
            self.ns['qualification'].requeue(self.db)
            self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], expected)

    def test_provider_without_md5_downloads_before_verified(self):
        calls = []
        def command(args, progress, heartbeat, timeout):
            calls.append(args)
            if args[1] == 'copyto': return 0, ''
            return (0, 'matching qa.csv') if '--download' in args else (0, '- qa.csv')
        self.ns['measured_command'] = command
        self.ns['upload']()
        self.assertEqual(calls[-1], ['rclone', 'md5sum', '--download', 'test:QA/qa.csv'])
        self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], 'verified')

    def test_failed_download_checksum_is_not_verified(self):
        def command(args, progress, heartbeat, timeout):
            if args[1] == 'copyto': return 0, ''
            return (1, '') if '--download' in args else (0, '- qa.csv')
        self.ns['measured_command'] = command
        self.ns['upload']()
        self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], 'failed')

    def test_downloaded_checksum_mismatch_is_not_verified(self):
        def command(args, progress, heartbeat, timeout):
            if args[1] == 'copyto': return 0, ''
            return (0, 'wrong qa.csv') if '--download' in args else (0, '- qa.csv')
        self.ns['measured_command'] = command
        self.ns['upload']()
        self.assertEqual(self.db.execute('select status from versions').fetchone()['status'], 'failed')

    def test_clock_step_does_not_shorten_or_extend_quiet_window(self):
        functions = [n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'scan']
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=Mock(return_value=1000), monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        def hashes(path, progress):
            data=Path(path).read_bytes()
            return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); mount=root/'usb'; store=root/'versions'
            mount.mkdir(); store.mkdir(); (mount/'synthetic.bin').write_bytes(b'synthetic')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=15,
                           remount=lambda: True, seen=SeenDict(), hashes_measured=hashes,
                           copy_measured=lambda src,dst,progress: shutil.copyfile(src,dst),
                           pulse=lambda *a,**kw: None, maybe_report=lambda **kw: None,
                           event=lambda *a: None)
            self.ns['scan']()
            # A forward wall-clock correction must not capture early.
            clock.time.return_value=7000; clock.monotonic.return_value=55
            self.ns['scan']()
            self.assertEqual(self.db.execute("select count(*) from versions where path='synthetic.bin'").fetchone()[0],0)
            # A backward correction must not defer an otherwise stable capture.
            clock.time.return_value=500; clock.monotonic.return_value=65
            self.ns['scan']()
            row=self.db.execute("select * from versions where path='synthetic.bin'").fetchone()
            self.assertEqual(row['captured_at'],500)
            self.assertEqual(Path(row['local']).read_bytes(),b'synthetic')
            self.assertEqual(Path(row['local']).stat().st_mode & 0o777,0o444)

    def test_usb_inventory_tracks_uncaptured_files_and_removal_preserves_history(self):
        functions = [n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'scan']
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=lambda: 1000, monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        def hashes(path, progress):
            data = Path(path).read_bytes()
            return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); mount = root/'usb'; store = root/'versions'
            mount.mkdir(); store.mkdir(); sample = mount/'synthetic.txt'; sample.write_bytes(b'fixture')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=15, remount=lambda: True,
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=lambda s,d,p: shutil.copyfile(s,d),
                           pulse=lambda *a,**kw: None, maybe_report=lambda **kw: None, event=lambda *a: None)
            self.ns['scan']()
            inventory = self.ns['usb_inventory']
            self.assertTrue(inventory['complete'])
            self.assertEqual(inventory['entries'][0]['path'], 'synthetic.txt')
            self.assertFalse(inventory['entries'][0]['settled'])
            self.assertIsNone(self.db.execute("select * from versions where path='synthetic.txt'").fetchone())
            clock.monotonic.return_value = 66; self.ns['scan']()
            self.assertTrue(self.ns['usb_inventory']['entries'][0]['settled'])
            retained = self.db.execute("select local from versions where path='synthetic.txt'").fetchone()[0]
            self.ns['remount'] = lambda: False; self.ns['scan']()
            self.assertFalse(self.ns['usb_inventory']['complete'])
            self.assertEqual(len(self.ns['usb_inventory']['entries']), 1)
            self.ns['remount'] = lambda: True; sample.unlink(); self.ns['scan']()
            self.assertEqual(self.ns['usb_inventory']['entries'], [])
            self.assertTrue(self.ns['usb_inventory']['complete'])
            self.assertEqual(Path(retained).read_bytes(), b'fixture')
            self.assertEqual(self.db.execute("select count(*) from versions where path='synthetic.txt'").fetchone()[0], 1)

    def test_inventory_exclusions_and_budget_do_not_exclude_backup_captures(self):
        functions = [n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'scan']
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        def hashes(path, progress):
            data = Path(path).read_bytes()
            return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); mount = root/'usb'; store = root/'versions'
            mount.mkdir(); store.mkdir()
            deep = mount
            for _ in range(6):
                deep = deep/('nested' * 30); deep.mkdir()
            (deep/'long-path.txt').write_bytes(b'retain long path')
            (mount/'unsupported\\metadata.txt').write_bytes(b'retain unsupported metadata')
            for n in range(300):
                (mount/(f'{n:03d}-' + 'x'*195 + '.txt')).write_bytes(b'budget fixture')
            self.ns.update(MNT=str(mount), VERS=str(store), QUIET=0, remount=lambda: True,
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=lambda s,d,p: shutil.copyfile(s,d),
                           pulse=lambda *a,**kw: None, maybe_report=lambda **kw: None, event=lambda *a: None)
            self.ns['scan'](); self.ns['scan']()
            inventory = self.ns['usb_inventory']
            self.assertFalse(inventory['complete'])
            self.assertTrue(self.ns['seen'].last_complete)
            self.assertLess(len(inventory['entries']), 300)
            rows = self.db.execute("select path,local,sha256 from versions where path != 'qa.csv'").fetchall()
            self.assertEqual(len(rows), 302)
            self.assertTrue(any(len(row['path']) > 1024 for row in rows))
            self.assertTrue(any('\\' in row['path'] for row in rows))
            for row in rows:
                self.assertEqual(hashlib.sha256(Path(row['local']).read_bytes()).hexdigest(), row['sha256'])

    def test_slow_scan_keeps_conservative_time_and_publishes_completed_inventory(self):
        functions = [n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'scan']
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=Mock(return_value=1000), monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        reports = []
        def hashes(path, progress):
            clock.time.return_value += 240; clock.monotonic.return_value += 240
            self.ns['maybe_report']()
            data = Path(path).read_bytes()
            return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); mount = root/'usb'; store = root/'versions'
            mount.mkdir(); store.mkdir(); (mount/'fixture.txt').write_bytes(b'fixture')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=0, remount=lambda: True,
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=lambda s,d,p: shutil.copyfile(s,d),
                           pulse=lambda *a,**kw: None, event=lambda *a: None,
                           report=lambda: reports.append(json.loads(json.dumps(self.ns['usb_inventory']))))
            self.ns['scan'](); self.ns['scan']()
            self.assertTrue(any(not report['complete'] for report in reports))
            self.assertTrue(reports[-1]['complete'])
            self.assertEqual(reports[-1]['observedAt'], 1000000)
            self.assertGreater(clock.time.return_value * 1000 - reports[-1]['observedAt'], 180000)


class ConnectivityTests(unittest.TestCase):
    def setUp(self):
        self.urlopen=Mock()
        self.clock=Mock(return_value=100)
        self.ns={'time':types.SimpleNamespace(monotonic=self.clock,time=lambda:100),'network_status':(None,False),
                 'URL':'https://dashboard.example/api/public/device/report',
                 'urllib':types.SimpleNamespace(request=types.SimpleNamespace(Request=urllib.request.Request,urlopen=self.urlopen),
                                               error=urllib.error,parse=urllib.parse)}
        functions=[n for n in SOURCE.body if isinstance(n,ast.FunctionDef) and n.name in ('online','dashboard_origin','report')]
        exec(compile(ast.Module(body=functions,type_ignores=[]),'service','exec'),self.ns)

    def test_https_response_with_no_credentials_and_cached_result(self):
        error=urllib.error.HTTPError(self.ns['URL'],405,'method',{},None)
        self.urlopen.side_effect=error
        self.assertTrue(self.ns['online']())
        request=self.urlopen.call_args.args[0]
        self.assertEqual(request.get_method(),'HEAD')
        self.assertNotIn('Authorization',request.headers)
        self.clock.return_value=120
        self.assertTrue(self.ns['online']())
        self.assertEqual(self.urlopen.call_count,1)

    def test_network_failure_expires_and_can_recover(self):
        self.urlopen.side_effect=urllib.error.URLError('blocked')
        self.assertFalse(self.ns['online']())
        response=Mock();response.geturl.return_value=self.ns['URL']
        self.urlopen.side_effect=None
        self.urlopen.return_value.__enter__=Mock(return_value=response)
        self.urlopen.return_value.__exit__=Mock(return_value=False)
        self.clock.return_value=131
        self.assertTrue(self.ns['online']())

    def test_redirected_error_and_plain_http_are_not_online(self):
        self.urlopen.side_effect=urllib.error.HTTPError('http://portal.example/',401,'portal',{},None)
        self.assertFalse(self.ns['online']())
        self.ns.update(URL='http://dashboard.example/',network_status=(None,False))
        self.urlopen.reset_mock()
        self.assertFalse(self.ns['online']())
        self.urlopen.assert_not_called()

    def test_report_cache_requires_matching_https_origin(self):
        self.ns.update(json=__import__('json'),state=lambda:{},KEY='synthetic-key',durable_json=lambda *a: None)
        self.ns['urllib'].request.build_opener=lambda *a:types.SimpleNamespace(open=self.urlopen)
        self.ns['urllib'].request.HTTPRedirectHandler=urllib.request.HTTPRedirectHandler
        for configured,final,expected in [(self.ns['URL'],self.ns['URL'],True),
                                          (self.ns['URL'],'https://other.example/',False),
                                          ('http://dashboard.example/','http://dashboard.example/',False)]:
            self.ns['URL']=configured
            response=Mock();response.geturl.return_value=final;response.read.return_value=b'{}'
            self.urlopen.return_value.__enter__=Mock(return_value=response)
            self.urlopen.return_value.__exit__=Mock(return_value=False)
            self.ns['report']()
            self.assertEqual(self.ns['network_status'],(100,expected))

    def test_https_gate_and_snapshot_failure_are_independent(self):
        self.ns.update(json=json, KEY='synthetic-key', state=lambda:{'files':[]},
                       durable_json=Mock(side_effect=OSError('synthetic tmpfs full')))
        self.ns['urllib'].request.build_opener=lambda *a:types.SimpleNamespace(open=self.urlopen)
        self.ns['urllib'].request.HTTPRedirectHandler=urllib.request.HTTPRedirectHandler
        response=Mock();response.geturl.return_value=self.ns['URL'];response.read.return_value=b'{}'
        self.urlopen.return_value.__enter__=Mock(return_value=response)
        self.urlopen.return_value.__exit__=Mock(return_value=False)
        self.ns['report']();self.urlopen.assert_called_once()
        self.urlopen.reset_mock();self.ns['URL']='http://dashboard.example/report'
        self.ns['report']();self.urlopen.assert_not_called()

    def test_optional_library_metadata_never_displaces_backup_versions(self):
        self.ns.update(json=json, KEY='synthetic-key', durable_json=lambda *a: None)
        self.ns['urllib'].request.build_opener=lambda *a:types.SimpleNamespace(open=self.urlopen)
        self.ns['urllib'].request.HTTPRedirectHandler=urllib.request.HTTPRedirectHandler
        response = Mock(); response.geturl.return_value = self.ns['URL']; response.read.return_value=b'{}'
        self.urlopen.return_value.__enter__ = Mock(return_value=response)
        self.urlopen.return_value.__exit__ = Mock(return_value=False)
        versions = [{'n': n, 'checksum': 'kept', 'localPresence': {'present': True, 'observedAt': 1000}}
                    for n in range(100)]
        payload = {'original': 'x' * 945000, 'files': [{'versions': versions}],
                   'usbInventory': {'padding': 'x' * 960000}}
        self.ns['state'] = lambda: json.loads(json.dumps(payload))
        self.ns['report']()
        sent = json.loads(self.urlopen.call_args.args[0].data)['state']
        self.assertNotIn('usbInventory', sent)
        self.assertEqual(sent['original'], payload['original'])
        self.assertEqual([v['n'] for v in sent['files'][0]['versions']], list(range(100)))
        self.assertTrue(all(v['checksum'] == 'kept' and 'localPresence' not in v for v in sent['files'][0]['versions']))


if __name__ == '__main__': unittest.main()
