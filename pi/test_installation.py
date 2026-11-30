"""Installation/recovery tests: synthetic filesystem roots and fake systemd only."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile
import installer
import release
import build_bundle
import setup_app
from setup_wizard import installation_mode, image_identity, deploy_setup
import update_agent

PI = Path(__file__).parent


class Services:
    def __init__(self, active=(), enabled=(), missing=()):
        self.active, self.enabled = set(active), set(enabled)
        self.runtime, self.restarting = set(), set()
        self.missing=set(missing)
        self.calls = []
        self.fail = None

    def __call__(self, *args):
        self.calls.append(args)
        if self.fail == args:
            self.fail = None
            raise subprocess.CalledProcessError(1, args)
        verb = args[0]
        service = args[-1]
        if verb == 'show':
            if service in self.missing:
                return subprocess.CompletedProcess(args,0,stdout='ActiveState=inactive\nSubState=dead\nUnitFileState=\nLoadState=not-found\n')
            state = 'activating' if service in self.restarting else ('active' if service in self.active else 'inactive')
            sub = 'auto-restart' if service in self.restarting else ('running' if service in self.active else 'dead')
            enabled = 'enabled-runtime' if service in self.runtime else ('enabled' if service in self.enabled else 'disabled')
            return subprocess.CompletedProcess(args, 0, stdout=f'ActiveState={state}\nSubState={sub}\nUnitFileState={enabled}\nLoadState=loaded\n')
        if verb == 'is-active' and service not in self.active:
            raise subprocess.CalledProcessError(3, args)
        if verb == 'is-enabled' and service not in self.enabled:
            raise subprocess.CalledProcessError(1, args)
        if verb == 'stop': self.active.discard(service); self.restarting.discard(service)
        if verb == 'start': self.active.add(service)
        if verb == 'enable':
            (self.runtime if '--runtime' in args else self.enabled).add(service)
        if verb == 'disable': self.enabled.discard(service); self.runtime.discard(service)


class InstallationTests(unittest.TestCase):
    def test_known_legacy_recovery_inventory_keeps_checksum_and_path_guards(self):
        result = installer.install(self.source, self.root, self.run)
        transaction = self.root / 'var/cloudstick/software-backups' / result['backup']
        record_path = transaction / 'transaction.json'
        record = json.loads(record_path.read_text())
        record['version'] = '0.3.1'
        record['files'] = {k: v for k, v in record['files'].items() if k in installer.LEGACY_OWNED}
        record_path.write_text(json.dumps(record))
        first = next(k for k, v in record['files'].items() if v is not None)
        backup_file = transaction / 'files' / first
        original = backup_file.read_bytes(); backup_file.write_bytes(b'corrupted')
        before = {n: (self.root / n).read_bytes() for n in installer.OWNED}
        with self.assertRaisesRegex(ValueError, 'checksum'): installer.rollback(transaction, self.root, self.run)
        self.assertEqual(before, {n: (self.root / n).read_bytes() for n in installer.OWNED})
        backup_file.write_bytes(original)
        installer.rollback(transaction, self.root, self.run)
        for name in installer.LEGACY_OWNED: self.assertEqual((self.root / name).read_bytes(), b'old software')
        self.assert_protected()
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'root'; self.root.mkdir()
        self.source = Path(self.temp.name) / 'source'; self.source.mkdir()
        for name in release.FILES:
            shutil.copyfile(PI / name, self.source / name)
        self.metadata=release.manifest_for(self.source)
        (self.source / 'manifest.json').write_text(json.dumps(self.metadata))
        self.protected = {
            'piusb.img': b'USB original bytes',
            'etc/cloudstick/cloudstick.conf': b'[cloudstick]\ndevice_key=synthetic\n',
            'root/.config/rclone/rclone.conf': b'synthetic cloud credentials',
            'var/cloudstick/state.db': b'queue bytes',
            'var/cloudstick/state.db-wal': b'newer queue writes',
            'var/cloudstick/versions/retained.txt': b'preserved version',
            'etc/systemd/system/cloudstick-gadget.service': b'original gadget unit',
            'boot/firmware/config.txt': b'original boot settings',
        }
        for name, data in self.protected.items():
            path = self.root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
        self.run = Services(installer.SERVICES, installer.SERVICES)
        for name in installer.OWNED:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'old software'); path.chmod(0o640)

    def assert_protected(self):
        for name, data in self.protected.items():
            self.assertEqual((self.root / name).read_bytes(), data, name)
        for args in self.run.calls:
            self.assertFalse(any('gadget' in a or 'reboot' in a or 'mount' in a for a in args))

    def software_identity(self):
        return {name: hashlib.sha256((self.root/name).read_bytes()).hexdigest()
                if (self.root/name).exists() else None for name in installer.OWNED}

    def test_exact_software_pin_is_rechecked_after_installer_lock_acquisition(self):
        import fcntl
        expected = self.software_identity();original = fcntl.flock
        target = self.root / next(iter(installer.OWNED))
        def changed_after_lock(fd, operation):
            result = original(fd, operation)
            target.write_bytes(b'later unrelated software')
            return result
        with patch('installer.fcntl.flock', side_effect=changed_after_lock):
            with self.assertRaisesRegex(ValueError, 'Current software changed'):
                installer.install(self.source, self.root, self.run, expected_current=expected)
        self.assertEqual(target.read_bytes(), b'later unrelated software')
        self.assertEqual(self.run.calls, []);self.assert_protected()

    def test_exact_pins_allow_update_and_only_its_requested_rollback(self):
        result = installer.install(self.source, self.root, self.run, expected_current=self.software_identity())
        restored = installer.install(Path('/unused'), self.root, self.run, restore=result['backup'],
                                     expected_current=self.software_identity())
        self.assertEqual(restored['status'], 'rolled_back');self.assert_protected()

    def test_scoped_restore_never_recovers_an_unrelated_pending_transaction(self):
        result = installer.install(self.source, self.root, self.run)
        pending = self.root / 'var/cloudstick/software-backups/unrelated'
        pending.mkdir();(pending/'transaction.json').write_text('{"status":"applying"}')
        before = self.software_identity();self.run.calls.clear()
        with self.assertRaisesRegex(RuntimeError, 'explicit recovery review'):
            installer.install(Path('/unused'), self.root, self.run, restore=result['backup'], expected_current=before)
        self.assertEqual(self.software_identity(), before);self.assertEqual(self.run.calls, [])
        self.assertEqual(json.loads((pending/'transaction.json').read_text())['status'], 'applying')
        self.assert_protected()

    def test_scoped_new_update_refuses_pending_recovery_and_invalid_early_pins(self):
        import uuid
        pending = self.root / 'var/cloudstick/software-backups/unrelated'
        pending.mkdir(parents=True);(pending/'transaction.json').write_text('{"status":"applying"}')
        before = self.software_identity()
        with self.assertRaisesRegex(RuntimeError, 'explicit recovery review'):
            installer.install(self.source, self.root, self.run, transaction_id=str(uuid.uuid4()), expected_current=before)
        with self.assertRaises(ValueError):
            installer.install(self.source, self.root, self.run, transaction_id='invalid', expected_current=before)
        with self.assertRaisesRegex(ValueError, 'Complete expected'):
            installer.install(self.source, self.root, self.run, expected_current={})
        self.assertEqual(self.software_identity(), before);self.assertEqual(self.run.calls, [])
        self.assert_protected()

    def test_update_preserves_data_and_records_version(self):
        result = installer.install(self.source, self.root, self.run)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(json.loads((self.root / 'var/cloudstick/installed-release.json').read_text())['version'], self.metadata['version'])
        self.assert_protected()
        self.assertEqual(self.run.active, set(installer.SERVICES))

    def test_failed_start_restores_every_file_and_unit(self):
        before = {n: (self.root / n).read_bytes() for n in installer.OWNED}
        self.run.fail = ('start', 'cloudstick-health.service')
        with self.assertRaisesRegex(RuntimeError, 'previous software restored'):
            installer.install(self.source, self.root, self.run)
        for name, data in before.items():
            self.assertEqual((self.root / name).read_bytes(), data, name)
            self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o640)
        self.assert_protected()
        self.assertEqual(self.run.active, set(installer.SERVICES))

    def test_failure_at_each_replacement_rolls_back(self):
        original = installer.atomic_write
        for name in sorted(installer.OWNED):
          for after in (False, True):
            with self.subTest(path=name, after=after):
                before = {n: ((self.root/n).read_bytes(), (self.root/n).stat().st_mode & 0o777)
                          for n in installer.OWNED}
                fired = []
                def fail_once(path, data, mode=0o600):
                    if Path(path) == self.root / name and not fired:
                        if after: original(path, data, mode)
                        fired.append(True); raise OSError('synthetic disk full')
                    return original(path, data, mode)
                with patch('installer.atomic_write', fail_once):
                    with self.assertRaises(RuntimeError):
                        installer.install(self.source, self.root, self.run)
                self.assertTrue(fired)
                for relative, (data, mode) in before.items():
                    self.assertEqual((self.root/relative).read_bytes(), data, relative)
                    self.assertEqual((self.root/relative).stat().st_mode & 0o777, mode, relative)
                self.assert_protected()

    def test_bad_manifest_never_stops_a_service(self):
        (self.source / 'progress.py').write_text('corrupt')
        with self.assertRaises(ValueError): installer.install(self.source, self.root, self.run)
        self.assertEqual(self.run.calls, [])
        self.assert_protected()

    def test_disabled_services_stay_disabled(self):
        self.run.active.clear(); self.run.enabled.clear()
        installer.install(self.source, self.root, self.run)
        self.assertEqual(self.run.active, set()); self.assertEqual(self.run.enabled, set())
        self.assert_protected()

    def test_pending_restart_is_stopped_before_writes_then_started(self):
        service = 'cloudstick-remote.service'
        self.run.active.discard(service); self.run.restarting.add(service)
        original = installer.atomic_write
        def check_stopped(path, data, mode=0o600):
            if Path(path) == self.root/'opt/cloudstick/progress.py':
                self.assertFalse(self.run.active); self.assertFalse(self.run.restarting)
            return original(path,data,mode)
        with patch('installer.atomic_write',check_stopped):
            installer.install(self.source,self.root,self.run)
        self.assertIn(service,self.run.active)

    def test_missing_helper_is_enabled_and_started(self):
        service = 'cloudstick-remote.service'
        (self.root/'etc/systemd/system'/service).unlink()
        self.run.active.discard(service); self.run.enabled.discard(service)
        self.run.missing.add(service)
        installer.install(self.source,self.root,self.run)
        self.assertIn(service,self.run.active);self.assertIn(service,self.run.enabled)
        self.assertNotIn(('stop',service),self.run.calls)

    def test_rollback_preserves_runtime_enablement(self):
        service = 'cloudstick-remote.service'
        self.run.enabled.discard(service);self.run.runtime.add(service)
        self.run.fail=('start','cloudstick-health.service')
        with self.assertRaises(RuntimeError):installer.install(self.source,self.root,self.run)
        self.assertIn(service,self.run.runtime);self.assertNotIn(service,self.run.enabled)
        self.assertIn(('enable','--runtime',service),self.run.calls)

    def test_backups_and_ancestor_entries_synced_before_first_replacement(self):
        original=installer.atomic_write;events=[]
        sync=installer.sync_path
        def note_sync(path,directory=False):
            events.append((Path(path),directory));return sync(path,directory)
        def check(path,data,mode=0o600):
            if Path(path)==self.root/'opt/cloudstick/cloudstick_service.py':
                backups=self.root/'var/cloudstick/software-backups'
                transaction=next(backups.iterdir())
                for parent in (backups,transaction,transaction/'files',transaction/'files/opt'):
                    self.assertIn((parent,True),events)
            return original(path,data,mode)
        with patch('installer.sync_path',note_sync),patch('installer.atomic_write',check):
            installer.install(self.source,self.root,self.run)

    def test_rollback_syncs_deletions_and_restored_ownership_before_completion(self):
        target=self.root/'opt/cloudstick/progress.py'; target.unlink()
        result=installer.install(self.source,self.root,self.run)
        sync=installer.sync_path;events=[];chown=installer.os.chown;save=installer.save_json
        def note_sync(path,directory=False):events.append(('sync',Path(path),directory));return sync(path,directory)
        def note_chown(path,*args):events.append(('chown',Path(path)));return chown(path,*args)
        def check_complete(path,value):
            if value.get('status')=='rolled_back':
                self.assertIn(('sync',target.parent,True),events)
                for i,event in enumerate(events):
                    if event[0]=='chown': self.assertIn(('sync',event[1],False),events[i+1:])
            return save(path,value)
        with patch('installer.sync_path',note_sync),patch('installer.os.chown',note_chown),patch('installer.save_json',check_complete):
            installer.install(Path('/unused'),self.root,self.run,restore=result['backup'])
        self.assertFalse(target.exists())

    def test_manual_restore_reconciles_other_interrupted_install_first(self):
        first=installer.install(self.source,self.root,self.run)
        original=installer.atomic_write
        def interrupted(path,data,mode=0o600):
            original(path,data,mode)
            if Path(path)==self.root/'opt/cloudstick/progress.py':raise SystemExit('power loss')
        with patch('installer.atomic_write',interrupted):
            with self.assertRaises(SystemExit):installer.install(self.source,self.root,self.run)
        installer.install(Path('/unused'),self.root,self.run,restore=first['backup'])
        for name in installer.OWNED:self.assertEqual((self.root/name).read_bytes(),b'old software',name)
        records=list((self.root/'var/cloudstick/software-backups').glob('*/transaction.json'))
        self.assertTrue(all(json.loads(p.read_text())['status']=='rolled_back' for p in records))

    def test_failure_keeps_original_cause_and_recovery_identifier(self):
        self.run.fail=('start','cloudstick-health.service')
        with self.assertRaisesRegex(RuntimeError,'Recovery transaction:') as caught:
            installer.install(self.source,self.root,self.run)
        self.assertIsInstance(caught.exception.__cause__,subprocess.CalledProcessError)
        record=next((self.root/'var/cloudstick/software-backups').glob('*/transaction.json'))
        self.assertEqual(json.loads(record.read_text())['failure_type'],'CalledProcessError')

    def test_first_install_starts_services_but_never_gadget(self):
        for name in installer.OWNED: (self.root/name).unlink()
        self.run.active.clear(); self.run.enabled.clear()
        self.run.missing.update(installer.SERVICES)
        installer.install(self.source,self.root,self.run)
        self.assertEqual(self.run.active,set(installer.SERVICES))
        self.assertEqual(self.run.enabled,set(installer.SERVICES))
        self.assertFalse(any(c[0]=='stop' for c in self.run.calls))
        self.assert_protected()

    def test_failed_first_install_removes_only_new_software(self):
        for name in installer.OWNED: (self.root/name).unlink()
        self.run.active.clear(); self.run.enabled.clear()
        self.run.missing.update(installer.SERVICES)
        self.run.fail=('start','cloudstick-health.service')
        with self.assertRaises(RuntimeError):installer.install(self.source,self.root,self.run)
        self.assertTrue(all(not (self.root/n).exists() for n in installer.OWNED))
        self.assertEqual(self.run.active,set());self.assertEqual(self.run.enabled,set())
        self.assert_protected()

    def test_interrupted_manual_rollback_is_recorded_and_recovered(self):
        result=installer.install(self.source,self.root,self.run)
        record=self.root/'var/cloudstick/software-backups'/result['backup']/'transaction.json'
        original=installer.atomic_write;fired=[]
        def power_loss(path,data,mode=0o600):
            original(path,data,mode)
            if Path(path)==self.root/'opt/cloudstick/progress.py' and not fired:
                fired.append(True);raise SystemExit('synthetic power loss')
        with patch('installer.atomic_write',power_loss):
            with self.assertRaises(SystemExit):
                installer.install(Path('/unused'),self.root,self.run,restore=result['backup'])
        self.assertEqual(json.loads(record.read_text())['status'],'rolling_back')
        installer.install(self.source,self.root,self.run)
        self.assertEqual(json.loads(record.read_text())['status'],'rolled_back')
        self.assertEqual((self.root/'opt/cloudstick/progress.py').read_bytes(),(self.source/'progress.py').read_bytes())
        self.assert_protected()

    def test_manual_rollback_does_not_require_a_source_bundle(self):
        result = installer.install(self.source, self.root, self.run)
        installer.install(Path('/nonexistent-source'), self.root, self.run, restore=result['backup'])
        self.assertEqual((self.root / 'opt/cloudstick/progress.py').read_bytes(), b'old software')
        self.assert_protected()

    def test_recovery_rejects_damaged_backup_before_changes(self):
        result = installer.install(self.source, self.root, self.run)
        backup = self.root / 'var/cloudstick/software-backups' / result['backup']
        (backup / 'files/opt/cloudstick/progress.py').write_bytes(b'broken rollback')
        before = (self.root / 'opt/cloudstick/progress.py').read_bytes()
        self.run.calls.clear()
        with self.assertRaisesRegex(ValueError, 'backup checksum'):
            installer.install(Path('/unused'), self.root, self.run, restore=result['backup'])
        self.assertEqual((self.root / 'opt/cloudstick/progress.py').read_bytes(), before)
        self.assertEqual(self.run.calls, [])

    def test_simulated_root_cannot_run_real_systemd(self):
        with self.assertRaises(ValueError): installer.install(self.source, self.root)

    def test_setup_deployment_waits_for_finish_before_replacing_live_files(self):
        destination=self.root/'opt/cloudstick-setup'
        destination.mkdir();(destination/'VERSION').write_bytes(b'old setup')
        (self.root/'etc/systemd/system/cloudstick-setup.service').write_bytes(b'old unit')
        staged=threading.Event();finished=threading.Event();errors=[];calls=[]
        validate=release.validate_directory
        def note_validation(path):
            result=validate(path)
            if Path(path).name.startswith('.cloudstick-setup-'):staged.set()
            return result
        def deploy():
            try:deploy_setup(self.source,self.root,lambda *a,**k:calls.append(a))
            except Exception as error:errors.append(error)
            finally:finished.set()
        with patch('release.validate_directory',note_validation):
            with installer.setup_deployment_lock(self.root/'etc/cloudstick/setup-deploy.lock'):
                worker=threading.Thread(target=deploy);worker.start()
                self.assertTrue(staged.wait(5));self.assertFalse(finished.is_set())
                self.assertEqual((destination/'VERSION').read_bytes(),b'old setup');self.assertEqual(calls,[])
            worker.join(5)
        self.assertTrue(finished.is_set());self.assertEqual(errors,[])
        self.assertEqual(calls[0][0],['systemctl','stop','cloudstick-setup.service'])
        self.assertEqual(release.validate_directory(destination)['version'],self.metadata['version'])
        self.assert_protected()

    def test_corrupt_setup_staging_does_not_stop_or_replace_live_setup(self):
        destination=self.root/'opt/cloudstick-setup'
        destination.mkdir();(destination/'VERSION').write_bytes(b'old setup')
        write=installer.atomic_write;calls=[]
        def corrupt(path,data,mode=0o600):
            if Path(path).name=='progress.py' and Path(path).parent.name.startswith('.cloudstick-setup-'):data=b'corrupt'
            return write(path,data,mode)
        with patch('installer.atomic_write',corrupt):
            with self.assertRaises(ValueError):deploy_setup(self.source,self.root,lambda *a,**k:calls.append(a))
        self.assertEqual(calls,[]);self.assertEqual((destination/'VERSION').read_bytes(),b'old setup')

    def test_image_without_configuration_is_not_adopted(self):
        (self.root / 'etc/cloudstick/cloudstick.conf').unlink()
        with self.assertRaises(ValueError): installation_mode(self.root)
        self.assertEqual((self.root / 'piusb.img').read_bytes(), self.protected['piusb.img'])

    def test_owned_setup_resumes_after_configuration_creation(self):
        state = self.root / 'etc/cloudstick/setup-state.json'
        state.write_text(json.dumps({'phase':'installing','done':False,'image_identity':image_identity(self.root/'piusb.img')}))
        self.assertEqual(installation_mode(self.root), 'resume')
        (self.root/'piusb.img').write_bytes(b'changed image')
        with self.assertRaises(ValueError): installation_mode(self.root)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.data, self.meta = build_bundle.build(PI)

    def test_build_is_reproducible_and_all_members_verified(self):
        self.assertEqual(self.data, build_bundle.build(PI)[0])
        self.assertEqual(build_bundle.build_health(PI),build_bundle.build_health(PI))
        with tempfile.TemporaryDirectory() as folder:
            root = release.extract_bundle(self.data, Path(folder)/'bundle', self.meta['sha256'])
            self.assertEqual(release.validate_directory(root)['version'], self.meta['version'])

    def test_corrupt_download_creates_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/'bundle'
            with self.assertRaises(ValueError): release.extract_bundle(self.data+b'x', target, self.meta['sha256'])
            self.assertFalse(target.exists())

    def test_extra_duplicate_or_linked_member_is_rejected(self):
        for member, mode in [('cloudstick-bundle/../escape',0o100600), ('cloudstick-bundle/VERSION',0o100600), ('cloudstick-bundle/link',0o120777)]:
            with self.subTest(member=member):
                buffer=io.BytesIO(self.data)
                with zipfile.ZipFile(buffer,'a') as archive:
                    info=zipfile.ZipInfo(member);info.external_attr=mode<<16;archive.writestr(info,b'bad')
                value=buffer.getvalue()
                with tempfile.TemporaryDirectory() as folder:
                    with self.assertRaises(ValueError):
                        release.extract_bundle(value,Path(folder)/'out',hashlib.sha256(value).hexdigest())
                    self.assertFalse((Path(folder)/'out').exists())


class SetupRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        for name in ('CONFIG','PENDING_KEY','SETUP_STATE','IMAGE'):
            self.patch(patch.object(setup_app,name,root/name.lower()))
        self.old=dict(setup_app.STATE);self.addCleanup(lambda: (setup_app.STATE.clear(),setup_app.STATE.update(self.old)))
        setup_app.STATE.update(code='AB3K7Q',paired=True,remote='gdrive:',cloud_label='Google Drive',tested=True,done=False,phase='cloud')
        setup_app.IMAGE.write_bytes(b'synthetic owned image')
        setup_app.STATE['image_identity']=image_identity(setup_app.IMAGE)
        self.key='csk_'+'a'*48;setup_app.PENDING_KEY.write_text(self.key)
        self.handler=object.__new__(setup_app.Handler)

    def patch(self,p):
        p.start();self.addCleanup(p.stop)

    def test_failed_finish_keeps_identity_and_progress(self):
        self.handler.path='/api/finish'
        with patch('setup_app.subprocess.run',side_effect=subprocess.CalledProcessError(1,'installer')):
            with self.assertRaises(subprocess.CalledProcessError):self.handler.route({})
        self.assertEqual(setup_app.PENDING_KEY.read_text(),self.key)
        self.assertEqual(setup_app.device_key(),self.key)
        self.assertFalse(json.loads(setup_app.SETUP_STATE.read_text())['done'])
        setup_app.STATE.update(paired=False,remote=None,tested=False)
        setup_app.resume_state(setup_app.SETUP_STATE)
        self.assertTrue(setup_app.STATE['paired']);self.assertTrue(setup_app.STATE['tested'])
        with patch('setup_app.subprocess.run'):
            self.handler.route({})
        self.assertTrue(setup_app.STATE['done']);self.assertFalse(setup_app.PENDING_KEY.exists())
        self.assertEqual(setup_app.device_key(),self.key)

    def test_invalid_pending_identity_is_never_replaced(self):
        for value in ('broken-key',''):
            setup_app.PENDING_KEY.write_text(value)
            with self.assertRaises(ValueError):setup_app.load_or_create_key(setup_app.PENDING_KEY)
            self.assertEqual(setup_app.PENDING_KEY.read_text(),value)

    def test_interrupted_key_creation_leaves_no_partial_identity(self):
        setup_app.PENDING_KEY.unlink()
        with patch('installer.os.replace',side_effect=OSError('synthetic write failure')):
            with self.assertRaises(OSError):setup_app.load_or_create_key(setup_app.PENDING_KEY)
        self.assertFalse(setup_app.PENDING_KEY.exists())
        key=setup_app.load_or_create_key(setup_app.PENDING_KEY)
        self.assertEqual(setup_app.load_or_create_key(setup_app.PENDING_KEY),key)
        self.assertEqual(setup_app.PENDING_KEY.stat().st_mode & 0o777,0o600)

    def test_missing_or_replaced_image_blocks_finish_before_config(self):
        self.handler.path='/api/finish'
        for missing in (False,True):
            with self.subTest(missing=missing):
                if missing:setup_app.IMAGE.unlink()
                else:setup_app.IMAGE.write_bytes(b'different image')
                with patch('setup_app.subprocess.run') as run:
                    with self.assertRaises(ValueError):self.handler.route({})
                    run.assert_not_called()
                self.assertFalse(setup_app.CONFIG.exists());self.assertFalse(setup_app.STATE['done'])

    def test_automatic_resume_checks_owned_image(self):
        setup_app.persist();setup_app.IMAGE.unlink()
        with self.assertRaises(ValueError):setup_app.resume_state(setup_app.SETUP_STATE)

    def test_oauth_failure_clears_busy_and_does_not_expose_error(self):
        setup_app.STATE['cloud_busy']=True
        with patch('setup_app.subprocess.run',side_effect=RuntimeError('secret-token')):
            setup_app.connect_oauth('google')
        self.assertFalse(setup_app.STATE['cloud_busy'])
        self.assertNotIn('secret-token',setup_app.STATE['cloud_error'])


class UpdateJobTests(unittest.TestCase):
    def test_reconcile_interrupted_and_completed_transactions(self):
        identifier='12345678-1234-4234-8234-123456789012'
        for phase,ok in ((None,False),('applying',False),('rolling_back',False),('rolled_back',False),('complete',True)):
            with self.subTest(phase=phase),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);jobs=root/'jobs'
                update_agent.schedule('https://example.org/api/public/device',identifier,jobs,lambda *a,**k:None)
                record=update_agent.job_path(identifier,jobs)
                value=json.loads(record.read_text());value.update(status='running',createdAt=0)
                installer.save_json(record,value)
                if phase:
                    journal=root/'var/cloudstick/software-backups'/('update-'+identifier)/'transaction.json'
                    installer.save_json(journal,{'status':phase,'version':'0.2.0'})
                update_agent.reconcile(jobs,root,active=lambda _:False,now=100)
                self.assertEqual(update_agent.completed(jobs)[0]['ok'],ok)
                message=update_agent.completed(jobs)[0]['result']
                if phase is None:self.assertIn('before software changes',message)
                elif phase=='applying':self.assertIn('recover',message)

    def test_reconcile_never_replays_an_active_update(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);jobs=root/'jobs';identifier='12345678-1234-4234-8234-123456789012'
            update_agent.schedule('https://example.org/api/public/device',identifier,jobs,lambda *a,**k:None)
            update_agent.reconcile(jobs,root,active=lambda _:True,now=10**12)
            self.assertEqual(update_agent.completed(jobs),[])

    def test_durable_result_is_not_success_until_installation_finishes(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs=Path(folder);identifier='12345678-1234-4234-8234-123456789012';calls=[]
            run=lambda *a,**k:calls.append(a)
            update_agent.schedule('https://example.org/api/public/device',identifier,jobs,run)
            update_agent.schedule('https://example.org/api/public/device',identifier,jobs,run)
            self.assertEqual(len(calls),1);self.assertEqual(update_agent.completed(jobs),[])
            update_agent.execute(identifier,jobs,download=lambda *a:Path('unused'),apply=lambda p,**kw:{'version':'0.2.0','backup':'synthetic-backup'})
            results=update_agent.completed(jobs)
            self.assertEqual(results[0]['ok'],True)
            update_agent.acknowledge(results,jobs)
            self.assertEqual(update_agent.completed(jobs),[])

    def test_failed_update_retains_a_reportable_safe_error(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs=Path(folder);identifier='12345678-1234-4234-8234-123456789012'
            update_agent.schedule('https://example.org/api/public/device',identifier,jobs,lambda *a,**k:None)
            def fail(*a):raise RuntimeError('secret-token')
            update_agent.execute(identifier,jobs,download=fail)
            result=update_agent.completed(jobs)[0]
            self.assertFalse(result['ok']);self.assertNotIn('secret-token',result['result'])


if __name__=='__main__':unittest.main()


class UploadsOffRecoveryTests(unittest.TestCase):
    setUp = InstallationTests.setUp
    assert_protected = InstallationTests.assert_protected
    def test_off_refuses_unaware_rollback_before_stopping_or_replacing_anything(self):
        from appliance_runtime import UploadPolicy
        import upload_guard
        result = installer.install(self.source, self.root, self.run)
        policy = UploadPolicy(self.root/'var/cloudstick/upload-policy.json')
        policy.request(False,1);policy.acknowledge_idle()
        before={name:(self.root/name).read_bytes() for name in installer.OWNED}
        self.run.calls.clear()
        with self.assertRaisesRegex(RuntimeError,'cannot enforce uploads-Off'):
            installer.install(Path('/unused'),self.root,self.run,restore=result['backup'])
        self.assertFalse(any(c[0]=='stop' for c in self.run.calls))
        self.assertEqual(before,{name:(self.root/name).read_bytes() for name in installer.OWNED})
        self.assertTrue(upload_guard.allowed(self.root))
        self.assert_protected()

    def test_off_allows_known_policy_aware_baseline_and_keeps_off(self):
        from appliance_runtime import UploadPolicy
        import upload_guard
        installer.install(self.source,self.root,self.run)
        baseline=(self.source/'cloudstick_service.py').read_bytes()
        policy=UploadPolicy(self.root/'var/cloudstick/upload-policy.json')
        policy.request(False,1);policy.acknowledge_idle()
        (self.source/'cloudstick_service.py').write_bytes(baseline+b'\n# synthetic later revision\n')
        (self.source/'manifest.json').write_text(json.dumps(release.manifest_for(self.source)))
        result=installer.install(self.source,self.root,self.run)
        self.assertTrue(upload_guard.allowed(self.root))
        installer.install(Path('/unused'),self.root,self.run,restore=result['backup'])
        self.assertEqual((self.root/'opt/cloudstick/cloudstick_service.py').read_bytes(),baseline)
        self.assertFalse(policy.allowed());self.assertTrue(upload_guard.allowed(self.root))
        self.assertTrue((self.root/upload_guard.DROPIN).exists())
        self.assertTrue((self.root/'var/cloudstick/software-backups'/result['backup']/'release/manifest.json').exists())
        self.assert_protected()

    def test_old_installer_cannot_bypass_persistent_start_guard(self):
        from appliance_runtime import UploadPolicy
        import upload_guard
        installer.install(self.source,self.root,self.run)
        p=UploadPolicy(self.root/'var/cloudstick/upload-policy.json');p.request(False,1)
        (self.root/'opt/cloudstick/cloudstick_service.py').write_bytes(b'old uploader ignoring policy')
        self.assertFalse(upload_guard.allowed(self.root))
        for invalid in ('[]','{}','{"schema":1,"desired_enabled":true}', '{broken'):
            p.path.write_text(invalid);self.assertFalse(upload_guard.allowed(self.root))


class FreshOffFailureRecoveryTests(unittest.TestCase):
    setUp = InstallationTests.setUp
    assert_protected = InstallationTests.assert_protected
    def test_failed_first_off_install_can_remove_new_uploader(self):
        import upload_guard
        config = self.root/'etc/cloudstick/cloudstick.conf'
        config.write_text(config.read_text()+'\ncloud_uploads_enabled=no\n')
        for relative in installer.OWNED:
            path=self.root/relative
            if path.is_file(): path.unlink()
        self.run=Services(missing=installer.SERVICES)
        self.run.fail=('start','cloudstick.service')
        with self.assertRaisesRegex(RuntimeError,'Software installation failed'):
            installer.install(self.source,self.root,self.run)
        self.assertFalse((self.root/'opt/cloudstick/cloudstick_service.py').exists())
        journals=list((self.root/'var/cloudstick/software-backups').glob('*/transaction.json'))
        self.assertEqual(json.loads(journals[-1].read_text())['status'],'rolled_back')
        self.assertTrue((self.root/upload_guard.DROPIN).exists())
        self.assertFalse(upload_guard.allowed(self.root))


class OffForwardRepairTests(unittest.TestCase):
    setUp = InstallationTests.setUp
    assert_protected = InstallationTests.assert_protected
    def blocked(self):
        from appliance_runtime import UploadPolicy
        self.policy=UploadPolicy(self.root/'var/cloudstick/upload-policy.json')
        self.policy.request(False,1);self.policy.acknowledge_idle()
        self.run.fail=('start','cloudstick-health.service')
        with self.assertRaisesRegex(RuntimeError,'rollback failed'):
            installer.install(self.source,self.root,self.run)
        records=list((self.root/'var/cloudstick/software-backups').glob('*/transaction.json'))
        self.record=records[-1];self.assertEqual(json.loads(self.record.read_text())['status'],'checking')
    def test_validated_forward_repair_completes_without_old_uploader_or_data_restore(self):
        self.blocked()
        original=(self.record.parent/'files/opt/cloudstick/cloudstick_service.py').read_bytes()
        result=installer.install(self.source,self.root,self.run)
        self.assertEqual(result['recovery'],'forward_repair')
        record=json.loads(self.record.read_text());self.assertEqual(record['status'],'complete')
        self.assertEqual(record['forward_repair']['attempts'],1)
        self.assertEqual((self.record.parent/'files/opt/cloudstick/cloudstick_service.py').read_bytes(),original)
        self.assertTrue((self.record.parent/'release/manifest.json').exists())
        self.assertFalse(self.policy.allowed());self.assert_protected()
    def test_interrupted_forward_repair_resumes_with_original_evidence_and_off(self):
        self.blocked();original=installer.atomic_write;fired=[]
        def interrupted(path,data,mode=0o600):
            original(path,data,mode)
            if Path(path)==self.root/'opt/cloudstick/cloudstick_service.py' and not fired:
                fired.append(True);raise SystemExit('synthetic interruption')
        with patch.object(installer,'atomic_write',side_effect=interrupted):
            with self.assertRaises(SystemExit):installer.install(self.source,self.root,self.run)
        self.assertEqual(json.loads(self.record.read_text())['status'],'forward_repairing')
        result=installer.install(self.source,self.root,self.run)
        self.assertEqual(result['recovery'],'forward_repair')
        self.assertEqual(json.loads(self.record.read_text())['forward_repair']['attempts'],2)
        self.assertFalse(self.policy.allowed());self.assert_protected()
    def test_repeated_interruption_stops_at_persistent_retry_cap(self):
        self.blocked();original=installer.atomic_write
        def interrupted(path,data,mode=0o600):
            original(path,data,mode)
            if Path(path)==self.root/'opt/cloudstick/cloudstick_service.py':raise SystemExit('synthetic interruption')
        for _ in range(2):
            with patch.object(installer,'atomic_write',side_effect=interrupted):
                with self.assertRaises(SystemExit):installer.install(self.source,self.root,self.run)
        self.run.calls.clear()
        with self.assertRaisesRegex(RuntimeError,'retry limit'):
            installer.install(self.source,self.root,self.run)
        self.assertFalse(any(call[0]=='stop' for call in self.run.calls))
        self.assertFalse(self.policy.allowed());self.assert_protected()

    def test_multiple_unfinished_transactions_require_review_before_changes(self):
        self.blocked()
        second=self.record.parent.parent/'synthetic-unexpected-second';second.mkdir()
        (second/'transaction.json').write_bytes(self.record.read_bytes())
        self.run.calls.clear()
        with self.assertRaisesRegex(RuntimeError,'Multiple unfinished'):
            installer.install(self.source,self.root,self.run)
        self.assertFalse(any(call[0]=='stop' for call in self.run.calls))
        self.assertFalse(self.policy.allowed());self.assert_protected()

    def test_forward_repair_records_sanitized_failure_and_preserves_cause(self):
        self.blocked();original=installer.atomic_write;cause=OSError('synthetic replacement failure')
        def failed(path,data,mode=0o600):
            if Path(path)==self.root/'opt/cloudstick/cloudstick_service.py':raise cause
            return original(path,data,mode)
        with patch.object(installer,'atomic_write',side_effect=failed):
            with self.assertRaisesRegex(RuntimeError,'Forward repair failed') as error:
                installer.install(self.source,self.root,self.run)
        self.assertIs(error.exception.__cause__,cause)
        record=json.loads(self.record.read_text())
        self.assertEqual(record['failure_type'],'OSError')
        self.assertEqual(record['forward_repair']['failure_type'],'OSError')
        self.assertNotIn('synthetic replacement failure',self.record.read_text())
        self.assertFalse(self.policy.allowed());self.assert_protected()
    def test_failed_journal_write_does_not_mask_forward_repair_cause(self):
        self.blocked();write=installer.atomic_write;save=installer.save_json;cause=OSError('synthetic source write failure')
        def failed(path,data,mode=0o600):
            if Path(path)==self.root/'opt/cloudstick/cloudstick_service.py':raise cause
            return write(path,data,mode)
        def record_failed(path,value):
            if value.get('status')=='forward_repair_failed':raise OSError('synthetic journal write failure')
            return save(path,value)
        with patch.object(installer,'atomic_write',side_effect=failed),patch.object(installer,'save_json',side_effect=record_failed):
            with self.assertRaises(RuntimeError) as error:installer.install(self.source,self.root,self.run)
        self.assertIs(error.exception.__cause__,cause)
        self.assertFalse(self.policy.allowed());self.assert_protected()
