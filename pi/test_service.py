"""Exercise actual service functions without requiring Pi mounts or credentials."""
import ast
import uuid
from appliance_runtime import committed_ids, UploadPolicy, UploadsDisabled
from inventory_catalog import InventoryCatalog
from upload_guard import UploadQualification, QualificationRefused
from progress import copy_measured, hashes_measured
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
from unittest.mock import Mock, patch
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
                   'QualificationRefused': QualificationRefused, 'DB': str(Path(self.directory.name)/'state.db'),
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
        functions = [n for n in SOURCE.body if (isinstance(n, ast.FunctionDef) and n.name == 'scan')
                     or (isinstance(n, ast.ClassDef) and n.name == 'CaptureHold')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=Mock(return_value=1000), monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        def hashes(path, progress):
            return hashes_measured(path, progress)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); mount=root/'usb'; store=root/'versions'
            mount.mkdir(); store.mkdir(); (mount/'synthetic.bin').write_bytes(b'synthetic')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=15,
                           remount=lambda: True, seen=SeenDict(), hashes_measured=hashes,
                           copy_measured=copy_measured,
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
        functions = [n for n in SOURCE.body if (isinstance(n, ast.FunctionDef) and n.name == 'scan')
                     or (isinstance(n, ast.ClassDef) and n.name == 'CaptureHold')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=lambda: 1000, monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        def hashes(path, progress):
            return hashes_measured(path, progress)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); mount = root/'usb'; store = root/'versions'
            mount.mkdir(); store.mkdir(); sample = mount/'synthetic.txt'; sample.write_bytes(b'fixture')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=15, remount=lambda: True,
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=copy_measured,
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
        functions = [n for n in SOURCE.body if (isinstance(n, ast.FunctionDef) and n.name == 'scan')
                     or (isinstance(n, ast.ClassDef) and n.name == 'CaptureHold')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        def hashes(path, progress):
            return hashes_measured(path, progress)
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
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=copy_measured,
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
        functions = [n for n in SOURCE.body if (isinstance(n, ast.FunctionDef) and n.name == 'scan')
                     or (isinstance(n, ast.ClassDef) and n.name == 'CaptureHold')]
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'service', 'exec'), self.ns)
        clock = types.SimpleNamespace(time=Mock(return_value=1000), monotonic=Mock(return_value=50),
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        reports = []
        def hashes(path, progress):
            clock.time.return_value += 240; clock.monotonic.return_value += 240
            self.ns['maybe_report']()
            return hashes_measured(path, progress)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); mount = root/'usb'; store = root/'versions'
            mount.mkdir(); store.mkdir(); (mount/'fixture.txt').write_bytes(b'fixture')
            self.ns.update(time=clock, MNT=str(mount), VERS=str(store), QUIET=0, remount=lambda: True,
                           seen=SeenDict(), hashes_measured=hashes, copy_measured=copy_measured,
                           pulse=lambda *a,**kw: None, event=lambda *a: None,
                           report=lambda: reports.append(json.loads(json.dumps(self.ns['usb_inventory']))))
            self.ns['scan'](); self.ns['scan']()
            self.assertTrue(any(not report['complete'] for report in reports))
            self.assertTrue(reports[-1]['complete'])
            self.assertEqual(reports[-1]['observedAt'], 1000000)
            self.assertGreater(clock.time.return_value * 1000 - reports[-1]['observedAt'], 180000)


class CaptureReliabilityTests(unittest.TestCase):
    """Actual scan/copy logic with synthetic files; no service startup or mounts."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.usb, self.store = self.root/'usb', self.root/'versions'
        self.usb.mkdir(); self.store.mkdir()
        self.db = sqlite3.connect(':memory:'); self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA); committed_ids(self.db)
        self.inventory = InventoryCatalog(str(self.root/'inventory.db'))
        self.addCleanup(self.inventory.close)
        clock = types.SimpleNamespace(time=lambda: 1000, monotonic=lambda: 100,
                                      strftime=lambda _: 'test', time_ns=lambda: 123)
        self.ns = dict(db=self.db, observed=self.inventory, time=clock, os=os,
                       json=json, uuid=uuid, MNT=str(self.usb), VERS=str(self.store),
                       DB=str(self.root/'state.db'),
                       QUIET=0, seen=SeenDict(), usb_inventory=None, last_report=0,
                       remount=lambda: True, copy_measured=copy_measured,
                       hashes_measured=hashes_measured, pulse=lambda *a, **kw: None,
                       maybe_report=lambda **kw: None, event=lambda *a: None)
        scan = next(n for n in SOURCE.body if isinstance(n, ast.FunctionDef) and n.name == 'scan')
        hold = next(n for n in SOURCE.body if isinstance(n, ast.ClassDef) and n.name == 'CaptureHold')
        exec(compile(ast.Module(body=[hold, scan], type_ignores=[]), 'capture', 'exec'), self.ns)
        real_walk = os.walk
        def ordered_walk(*a, **kw):
            for root, dirs, files in real_walk(*a, **kw):
                dirs.sort()
                yield root, dirs, sorted(files)
        walk = patch('os.walk', ordered_walk)
        walk.start(); self.addCleanup(walk.stop)

    def prepare(self, first='a.txt'):
        (self.usb/first).write_bytes(b'synthetic first')
        (self.usb/'z-next.txt').write_bytes(b'synthetic next')
        self.ns['scan']()  # First observation only; second scan may capture.

    def rows(self):
        return self.db.execute('select * from versions order by path').fetchall()

    def assert_incomplete(self):
        self.assertNotEqual(self.inventory.db.execute(
            'select complete from snapshots where id=?', (self.inventory.generation,)).fetchone()[0], 1)

    def test_long_multibyte_name_captures_and_keeps_original_metadata(self):
        name = 'a' + '\u00e9'*120 + '.bin'
        self.prepare(name)
        self.ns['scan']()
        rows = self.rows()
        self.assertEqual([r['path'] for r in rows], [name, 'z-next.txt'])
        for row in rows:
            local = Path(row['local'])
            self.assertLessEqual(len(os.fsencode(local.name)), os.pathconf(self.store, 'PC_NAME_MAX'))
            self.assertEqual(local.read_bytes(), (self.usb/row['path']).read_bytes())
            self.assertEqual(row['sha256'], hashlib.sha256(local.read_bytes()).hexdigest())
            self.assertEqual(row['md5'], hashlib.md5(local.read_bytes()).hexdigest())
            self.assertEqual(row['n'], 1)
            self.assertTrue(row['capture_id'])
        self.assertEqual(Path(rows[1]['local']).name, 'v1_test_123_z-next.txt')

    def test_hardlink_during_verification_is_refused_without_mode_change(self):
        from progress import CopyCleanupError
        self.prepare()
        alias, modes = self.root/'foreign-alias', []
        def aliased(path, progress):
            if isinstance(path, int) and not alias.exists():
                parent = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try: os.link('/proc/self/fd/'+str(path), alias.name, dst_dir_fd=parent, follow_symlinks=True)
                finally: os.close(parent)
                modes.append(alias.stat().st_mode)
            elif str(path).endswith('_a.txt') and not alias.exists():
                os.link(path, alias); modes.append(alias.stat().st_mode)
            return hashes_measured(path, progress)
        self.ns['hashes_measured'] = aliased
        with self.assertRaises(CopyCleanupError): self.ns['scan']()
        self.assertEqual(alias.stat().st_mode, modes[0])
        self.assertEqual(self.rows(), [])

    def test_destination_disappearing_after_naming_stops_scan(self):
        self.prepare()
        pathconf = os.pathconf
        moved = False
        def vanished(parent, key):
            nonlocal moved
            limit = pathconf(parent, key)
            if Path(parent) == self.store and not moved:
                self.store.rename(self.root/'lost-store'); moved = True
            return limit
        with patch('os.pathconf', side_effect=vanished):
            with self.assertRaises(FileNotFoundError): self.ns['scan']()
        self.assertEqual(self.rows(), [])
        self.assert_incomplete()

    def test_post_copy_rejection_removes_only_uncommitted_copy(self):
        self.prepare()
        rejected = False
        def changed(path, progress):
            nonlocal rejected
            result = hashes_measured(path, progress)
            if type(path) is int and not rejected:
                rejected = True
                return '0'*64, result[1]
            return result
        self.ns['hashes_measured'] = changed
        self.ns['scan']()
        self.assertEqual([r['path'] for r in self.rows()], ['z-next.txt'])
        self.assertEqual([p.name for p in self.store.iterdir()], ['v1_test_123_z-next.txt'])
        self.assert_incomplete()
        self.assertTrue(self.ns['seen'].last_complete)  # Traversal itself succeeded.

    def test_grown_copy_with_restored_source_metadata_is_rejected_then_retried(self):
        self.prepare()
        source = self.usb/'a.txt'
        original, before = source.read_bytes(), source.stat()
        grown, restored = False, False
        def changing(path, progress):
            nonlocal grown, restored
            if type(path) is not int and str(path) == str(source) and not grown:
                source.write_bytes(original + b'-grown')
                grown = True
            result = hashes_measured(path, progress)
            if type(path) is int and grown and not restored:
                source.write_bytes(original)
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
                restored = True
            return result
        self.ns['hashes_measured'] = changing
        self.ns['scan']()
        self.assertTrue(grown and restored)
        self.assertEqual([r['path'] for r in self.rows()], ['z-next.txt'])
        self.assertEqual([p.name for p in self.store.iterdir()], ['v1_test_123_z-next.txt'])
        self.assertEqual((self.root/'state.db.capture-hold').read_bytes(), b'C')
        self.assertFalse(self.ns['usb_inventory']['complete'])
        self.assert_incomplete()
        self.ns['hashes_measured'] = hashes_measured
        self.ns['scan']()  # The genuinely stable original can now be captured.
        self.assertEqual(len(list(self.store.iterdir())), 2)
        row = next(r for r in self.rows() if r['path'] == 'a.txt')
        payload = Path(row['local'])
        self.assertEqual(payload.read_bytes(), original)
        self.assertEqual(row['size'], payload.stat().st_size)
        self.assertEqual(row['sha256'], hashlib.sha256(original).hexdigest())

    def test_mid_copy_file_local_failure_cleans_up_and_continues(self):
        import errno
        self.prepare()
        original_open, source_opens = open, 0
        def source_open(path, *args, **kw):
            nonlocal source_opens
            stream = original_open(path, *args, **kw)
            if str(path) != str(self.usb/'a.txt'): return stream
            source_opens += 1
            if source_opens != 2: return stream  # First open hashes; second copies.
            class VanishingSource:
                read_once = False
                def __enter__(self): return self
                def __exit__(self, *args): stream.close()
                def fileno(self): return stream.fileno()
                def read(self, count):
                    if self.read_once:
                        raise OSError(errno.ESTALE, 'synthetic source read failure')
                    self.read_once = True
                    return stream.read(count)
            return VanishingSource()
        with patch('progress.open', side_effect=source_open, create=True):
            self.ns['scan']()
        self.assertEqual([r['path'] for r in self.rows()], ['z-next.txt'])
        self.assertEqual([p.name for p in self.store.iterdir()], ['v1_test_123_z-next.txt'])
        self.assert_incomplete()
        self.assertFalse(self.ns['usb_inventory']['complete'])
        self.assertTrue(self.ns['seen'].last_complete)

    def test_callback_error_is_not_misclassified_as_source_failure(self):
        import errno
        self.prepare()
        def fail(stage, done, total, **kw):
            if stage == 'capturing' and done:
                raise OSError(errno.ESTALE, 'synthetic callback failure, not a read')
        self.ns['pulse'] = fail
        with self.assertRaises(OSError): self.ns['scan']()
        self.assertEqual(self.rows(), [])
        self.assertEqual(list(self.store.iterdir()), [])
        self.assert_incomplete()

    def test_shared_storage_error_stops_without_false_completion(self):
        import errno
        self.prepare()
        def out_of_space(stage, done, total, **kw):
            if stage == 'capturing' and done:
                raise OSError(errno.ENOSPC, 'synthetic storage full')
        self.ns['pulse'] = out_of_space
        with self.assertRaises(OSError):
            self.ns['scan']()
        self.assertEqual(self.rows(), [])
        self.assertEqual(list(self.store.iterdir()), [])
        self.assert_incomplete()

    def test_existing_collision_is_preserved_and_surfaced(self):
        self.prepare()
        old = self.store/'v1_test_123_a.txt'
        old.write_bytes(b'preserve existing version')
        with self.assertRaises(FileExistsError):
            self.ns['scan']()
        self.assertEqual(old.read_bytes(), b'preserve existing version')
        self.assertEqual(self.rows(), [])
        self.assert_incomplete()

    def test_post_commit_reporting_failure_preserves_row_and_payload(self):
        self.prepare()
        self.ns['event'] = Mock(side_effect=RuntimeError('synthetic report failure'))
        with self.assertRaises(RuntimeError):
            self.ns['scan']()
        row = self.rows()[0]
        self.assertEqual(row['path'], 'a.txt')
        self.assertEqual(Path(row['local']).read_bytes(), b'synthetic first')
        self.assertEqual(Path(row['local']).stat().st_mode & 0o777, 0o444)

    def test_replaced_copy_is_not_adopted_even_with_matching_bytes(self):
        self.prepare()
        def replaced(path, progress):
            if type(path) is int:
                target = self.store/'v1_test_123_a.txt'
                target.write_bytes(b'synthetic first')
            return hashes_measured(path, progress)
        self.ns['hashes_measured'] = replaced
        with self.assertRaises(FileExistsError):
            self.ns['scan']()
        self.assertEqual(self.rows(), [])
        replacement = self.store/'v1_test_123_a.txt'
        self.assertEqual(replacement.read_bytes(), b'synthetic first')
        self.assertNotEqual(replacement.stat().st_mode & 0o222, 0)
        self.assert_incomplete()

    def test_uncertain_insert_or_commit_preserves_copy_for_review(self):
        self.prepare()
        actual = self.db
        for committed in (False, True):
            with self.subTest(committed=committed):
                class UncertainDatabase:
                    def __getattr__(self, name): return getattr(actual, name)
                    def execute(self, sql, *args):
                        if not committed and sql.startswith('insert into versions'):
                            raise sqlite3.OperationalError('synthetic uncertain insert')
                        return actual.execute(sql, *args)
                    def commit(self):
                        actual.commit()
                        raise sqlite3.OperationalError('synthetic uncertain commit')
                self.ns['db'] = UncertainDatabase()
                with self.assertRaises(sqlite3.OperationalError):
                    self.ns['scan']()
                copy = self.store/'v1_test_123_a.txt'
                self.assertEqual(copy.read_bytes(), b'synthetic first')
                self.assertEqual(len(self.rows()), int(committed))
                # Fixture reset only; production never removes an uncertain file.
                copy.unlink()
                (self.root/'state.db.capture-hold').write_bytes(b'C')  # Synthetic fixture reset.

    def test_repeated_insert_failure_does_not_publish_another_copy(self):
        self.prepare()
        actual = self.db
        class RejectInserts:
            def __getattr__(self, name): return getattr(actual, name)
            def execute(self, sql, *args):
                if sql.startswith('insert into versions'):
                    raise sqlite3.OperationalError('synthetic insert failure')
                return actual.execute(sql, *args)
        self.ns['db'] = RejectInserts()
        for stamp in (123, 124, 125):
            self.ns['time'].time_ns = lambda stamp=stamp: stamp
            with self.assertRaises(Exception): self.ns['scan']()
        self.assertEqual(len(list(self.store.iterdir())), 1)
        self.assertEqual(self.rows(), [])
        self.assert_held_across_restart()

    def assert_held_across_restart(self):
        self.assertEqual((self.root/'state.db.capture-hold').read_bytes(), b'H')
        before = {p.name: p.read_bytes() for p in self.store.iterdir()}
        # New globals/classes: no in-memory latch or original guard survives.
        fresh = dict(self.ns)
        nodes = [n for n in SOURCE.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
                 and n.name in ('CaptureHold', 'scan')]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'restart', 'exec'), fresh)
        fresh['remount'] = Mock(); fresh['copy_measured'] = Mock()
        for _ in range(3):
            with self.assertRaisesRegex(RuntimeError, 'capture held'): fresh['scan']()
        fresh['remount'].assert_not_called(); fresh['copy_measured'].assert_not_called()
        self.assertEqual({p.name: p.read_bytes() for p in self.store.iterdir()}, before)
        self.assert_incomplete()
        if fresh['usb_inventory']:
            self.assertFalse(fresh['usb_inventory']['complete'])

    def commit_failure(self, after_commit):
        self.prepare()
        actual = self.db
        class UncertainCommit:
            def __getattr__(self, name): return getattr(actual, name)
            def execute(self, *args): return actual.execute(*args)
            def commit(self):
                if after_commit: actual.commit()
                raise sqlite3.OperationalError('synthetic commit failure')
        self.ns['db'] = UncertainCommit()
        with self.assertRaises(sqlite3.OperationalError): self.ns['scan']()
        self.assertFalse(actual.in_transaction)  # Service cleanup, not fixture rollback.
        self.assertEqual(len(self.rows()), int(after_commit))
        self.assertEqual(len(list(self.store.iterdir())), 1)
        self.assert_held_across_restart()

    def test_commit_failure_before_commit_holds_capture(self):
        self.commit_failure(False)

    def test_commit_failure_after_commit_holds_capture(self):
        self.commit_failure(True)

    def transaction_failure(self, failure, *, rollback_refused=False):
        actual = sqlite3.connect(self.root/'state.db', timeout=0)
        actual.row_factory = sqlite3.Row
        self.addCleanup(actual.close)
        actual.executescript(SCHEMA); committed_ids(actual)
        actual.execute('pragma journal_mode=WAL')
        self.db = actual
        self.ns['db'] = actual
        other = sqlite3.connect(self.root/'state.db', timeout=0)
        self.addCleanup(other.close)
        self.prepare()
        closed = []
        class FailingDatabase:
            def execute(self, sql, *args):
                result = actual.execute(sql, *args)
                if failure == 'insert' and sql.startswith('insert into versions'):
                    raise sqlite3.OperationalError('synthetic uncertain INSERT')
                return result
            def commit(self):
                if failure == 'after_commit': actual.commit()
                raise sqlite3.OperationalError('synthetic uncertain commit')
            def rollback(self):
                if rollback_refused: raise sqlite3.OperationalError('synthetic rollback refusal')
                actual.rollback()
            def close(self):
                actual.close(); closed.append(True)
            def __getattr__(self, name): return getattr(actual, name)
        self.ns['db'] = FailingDatabase()
        with self.assertRaises(sqlite3.OperationalError): self.ns['scan']()
        # No fixture rollback: production cleanup must free the writer lock.
        other.execute("insert into events values(0,'synthetic','second writer')")
        other.commit()
        self.assertEqual(other.execute('select count(*) from versions').fetchone()[0],
                         int(failure == 'after_commit'))
        self.assertEqual(bool(closed), rollback_refused)
        if not closed: self.assertFalse(actual.in_transaction)
        self.assertEqual(len(list(self.store.iterdir())), 1)
        self.assert_held_across_restart()

    def test_failed_commit_releases_transaction_for_second_writer(self):
        self.transaction_failure('before_commit')

    def test_committed_then_failed_commit_preserves_row_and_releases_writer(self):
        self.transaction_failure('after_commit')

    def test_uncertain_insert_releases_transaction_for_second_writer(self):
        self.transaction_failure('insert')

    def test_rollback_refusal_closes_only_capture_connection(self):
        self.transaction_failure('before_commit', rollback_refused=True)

    def test_uncertain_publication_holds_capture(self):
        from progress import _CreatedCopy
        self.prepare()
        publish = _CreatedCopy.publish
        def uncertain(copy):
            publish(copy)
            raise OSError('synthetic failure after publication')
        with patch.object(_CreatedCopy, 'publish', uncertain):
            with self.assertRaises(Exception): self.ns['scan']()
        self.assertEqual(len(list(self.store.iterdir())), 1)
        self.assertEqual(self.rows(), [])
        self.assert_held_across_restart()

    def test_hold_creation_failure_prevents_remount_or_copy(self):
        path = self.root/'state.db.capture-hold'
        path.mkdir()  # Unexpected preexisting object: must not replace or remove it.
        self.ns['remount'] = Mock(); self.ns['copy_measured'] = Mock()
        with self.assertRaises(OSError): self.ns['scan']()
        self.ns['remount'].assert_not_called(); self.ns['copy_measured'].assert_not_called()
        self.assertTrue(path.is_dir())
        self.assert_incomplete()

    def test_hold_write_failure_prevents_publication(self):
        self.prepare()
        real_write = os.pwrite
        def failed(fd, value, offset):
            if value == b'H': raise OSError('synthetic hold write failure')
            return real_write(fd, value, offset)
        with patch('os.pwrite', side_effect=failed):
            with self.assertRaises(OSError): self.ns['scan']()
        self.assertEqual(list(self.store.iterdir()), [])
        self.assertEqual(self.rows(), [])
        self.assert_incomplete()

    def test_hold_sync_failure_prevents_publication(self):
        self.prepare()
        real_sync = os.fsync
        def failed(fd):
            if os.path.isfile('/proc/self/fd/'+str(fd)) and os.pread(fd, 2, 0) == b'H':
                raise OSError('synthetic hold sync failure')
            return real_sync(fd)
        with patch('os.fsync', side_effect=failed):
            with self.assertRaises(OSError): self.ns['scan']()
        self.assertEqual(list(self.store.iterdir()), [])
        self.assert_held_across_restart()

    def test_hold_directory_sync_failure_prevents_publication(self):
        self.prepare()
        real_sync = os.fsync
        def failed(fd):
            if os.fstat(fd).st_ino == self.root.stat().st_ino:
                raise OSError('synthetic directory sync failure')
            return real_sync(fd)
        with patch('os.fsync', side_effect=failed):
            with self.assertRaises(OSError): self.ns['scan']()
        self.assertEqual(list(self.store.iterdir()), [])
        self.assert_held_across_restart()

    def test_failed_clear_preserves_committed_payload_and_hold(self):
        self.prepare()
        real_write = os.pwrite
        def failed(fd, value, offset):
            if value == b'C': raise OSError('synthetic hold clear failure')
            return real_write(fd, value, offset)
        with patch('os.pwrite', side_effect=failed):
            with self.assertRaises(OSError): self.ns['scan']()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(list(self.store.iterdir())), 1)
        self.assert_held_across_restart()

    def test_replaced_hold_is_preserved_and_never_cleared(self):
        self.prepare()
        path = self.root/'state.db.capture-hold'
        moved = self.root/'owned-hold'
        actual = self.db
        class ReplaceAtCommit:
            def __getattr__(self, name): return getattr(actual, name)
            def execute(self, *args): return actual.execute(*args)
            def commit(self):
                actual.commit()
                path.rename(moved)
                path.write_bytes(b'foreign hold')
        self.ns['db'] = ReplaceAtCommit()
        with self.assertRaisesRegex(RuntimeError, 'identity uncertain'): self.ns['scan']()
        self.assertEqual(path.read_bytes(), b'foreign hold')
        self.assertEqual((self.root/'owned-hold').read_bytes(), b'H')
        self.assertEqual(len(self.rows()), 1)
        self.ns['copy_measured'] = Mock()
        with self.assertRaisesRegex(RuntimeError, 'capture held'): self.ns['scan']()
        self.ns['copy_measured'].assert_not_called()

    def test_hold_alias_and_symlink_are_preserved(self):
        self.prepare()
        path = self.root/'state.db.capture-hold'
        alias = self.root/'alias'
        os.link(path, alias)
        with self.assertRaisesRegex(RuntimeError, 'identity uncertain'): self.ns['scan']()
        self.assertEqual(alias.read_bytes(), b'C')
        path.unlink()  # Fixture only: replace with a synthetic symlink.
        path.symlink_to(alias)
        with self.assertRaises(OSError): self.ns['scan']()
        self.assertTrue(path.is_symlink())
        self.assertEqual(alias.read_bytes(), b'C')

    def test_hold_lock_excludes_another_capture(self):
        self.prepare()
        hold = self.ns['CaptureHold']
        with hold(str(self.root/'state.db.capture-hold')):
            self.ns['remount'] = Mock()
            with self.assertRaises(BlockingIOError): self.ns['scan']()
            self.ns['remount'].assert_not_called()

    def test_success_clears_hold_without_unlinking_control_inode(self):
        self.prepare()
        path = self.root/'state.db.capture-hold'
        identity = path.stat().st_ino
        self.ns['scan']()
        self.assertEqual(path.read_bytes(), b'C')
        self.assertEqual(path.stat().st_ino, identity)
        self.assertEqual(len(self.rows()), 2)

    def test_initial_hold_sync_failure_retains_blocking_state(self):
        real_sync = os.fsync
        def failed(fd):
            if os.fstat(fd).st_ino == self.root.stat().st_ino:
                raise OSError('synthetic initial directory sync failure')
            return real_sync(fd)
        self.ns['remount'] = Mock()
        with patch('os.fsync', side_effect=failed):
            with self.assertRaises(OSError): self.ns['scan']()
        self.ns['remount'].assert_not_called()
        self.assert_held_across_restart()

    def test_later_scan_preserves_old_version_identity(self):
        self.prepare()
        self.ns['scan']()
        before = [dict(r) for r in self.rows()]
        (self.usb/'a.txt').write_bytes(b'synthetic changed bytes')
        self.ns['scan'](); self.ns['scan']()
        after = self.db.execute('select * from versions where n=1 order by path').fetchall()
        self.assertEqual([dict(r) for r in after], before)
        for row in before:
            self.assertEqual(hashlib.sha256(Path(row['local']).read_bytes()).hexdigest(), row['sha256'])
        self.assertEqual(self.db.execute('select max(n) from versions where path=?', ('a.txt',)).fetchone()[0], 2)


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
