import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from types import SimpleNamespace

from release import FILES, manifest_for
from setup_app import close_idle_remote_session, remote_installer
from setup_wizard import installation_check


class RemoteInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)/'pi'; self.root.mkdir()
        self.source = Path(self.temp.name)/'release'; self.source.mkdir()
        for name in FILES:
            shutil.copyfile(Path(__file__).parent/name, self.source/name)
        self.manifest()
        self.calls, self.active, self.description = [], False, ''

    def manifest(self):
        (self.source/'manifest.json').write_text(json.dumps(manifest_for(self.source)))

    def run_command(self, args, **kwargs):
        self.calls.append(args)
        if args[:2] == ['systemctl', 'is-active']:
            return SimpleNamespace(returncode=0 if self.active else 3, stdout='')
        if args[:2] == ['systemctl', 'show']:
            return SimpleNamespace(returncode=0, stdout=self.description)
        if args[0] == 'systemd-run':
            self.active = True
            self.description = next(a.split('=', 1)[1] for a in args if a.startswith('--description='))
        return SimpleNamespace(returncode=0, stdout='')

    def finish_wait(self, _):
        self.active = False

    def test_validated_candidate_survives_connection_waiter_and_is_reused(self):
        # Model the SSH waiter ending; it must not delete its service's source.
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        directories = [p for p in (self.root/'var/cloudstick/installer-sessions').iterdir() if p.is_dir()]
        self.assertEqual(len(directories), 1)
        saved = directories[0]
        self.assertEqual((saved/'setup_app.py').read_bytes(), (self.source/'setup_app.py').read_bytes())
        self.assertEqual(saved.stat().st_mode & 0o777, 0o700)
        command = next(c for c in self.calls if c[0] == 'systemd-run')
        self.assertIn('--property=Type=exec', command)
        self.assertIn('--setenv=SUDO_USER=fixture-user', command)
        self.assertEqual(command[-1], '--remote-ui')
        self.assertNotIn('--scope', command) # separate service lifetime, not SSH's scope
        self.active = True
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertEqual(sum(c[0] == 'systemd-run' for c in self.calls), 1)
        self.assertTrue((saved/'manifest.json').is_file())
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_different_active_installer_is_never_replaced_or_stopped(self):
        self.active, self.description = True, 'Unrelated installer'
        with self.assertRaisesRegex(ValueError, 'Another installer'):
            remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertFalse(any(c[0] == 'systemd-run' or 'stop' in c for c in self.calls))

    def test_corrupt_persisted_source_is_preserved_as_a_stop(self):
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        saved = next(p for p in (self.root/'var/cloudstick/installer-sessions').iterdir() if p.is_dir())
        (saved/'setup_app.py').write_text('corrupt fixture')
        self.calls.clear()
        with self.assertRaises(ValueError): remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertEqual((saved/'setup_app.py').read_text(), 'corrupt fixture')
        self.assertFalse(any(c[0] == 'systemd-run' for c in self.calls))

    def test_partial_staging_is_retained_but_does_not_block_a_clean_retry(self):
        from unittest.mock import patch
        from installer import atomic_write
        def fail(path, data, *args):
            if Path(path).name == 'setup_app.py':
                raise OSError('synthetic interruption')
            return atomic_write(path, data, *args)
        with patch('setup_app.atomic_write', side_effect=fail):
            with self.assertRaises(OSError): remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        parent = self.root/'var/cloudstick/installer-sessions'
        partial = list(parent.glob('.staging-*'))
        self.assertEqual(len(partial), 1)
        self.assertFalse(any(c[0] == 'systemd-run' for c in self.calls))
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertTrue(partial[0].exists())
        self.assertEqual(len([p for p in parent.iterdir() if p.is_dir() and not p.name.startswith('.')]), 1)

    def test_new_download_reconnects_to_valid_active_release_without_replacing_it(self):
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        before = self.description
        self.active = True
        (self.source/'VERSION').write_text('0.3.3-installer.preview99\n'); self.manifest()
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertEqual(self.description, before)
        self.assertEqual(sum(c[0] == 'systemd-run' for c in self.calls), 1)

    def test_bad_download_does_not_start_service_or_create_session(self):
        (self.source/'setup_app.py').write_text('unreviewed fixture')
        with self.assertRaises(ValueError): remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.root/'var').exists())

    def test_old_unauthenticated_active_protocol_is_not_reused(self):
        remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        parent = self.root/'var/cloudstick/installer-sessions'
        saved = next(p for p in parent.iterdir() if p.is_dir())
        source = saved/'setup_app.py'
        source.write_bytes(source.read_bytes().replace(b'\nACCESS_PROTOCOL = 1\n', b'\n'))
        manifest = manifest_for(saved)
        (saved/'manifest.json').write_text(json.dumps(manifest))
        identity = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        saved = saved.rename(parent/identity)
        self.description = 'CloudStick installer ' + identity; self.active = True
        with self.assertRaisesRegex(ValueError, 'older access protocol'):
            remote_installer(self.source, self.root, self.run_command, self.finish_wait)
        self.assertTrue(saved.exists())
        self.assertEqual(sum(c[0] == 'systemd-run' for c in self.calls), 1)

    def test_remote_preflight_needs_no_pi_browser_tk_or_display(self):
        for name, value in {'proc/device-tree/model': 'Raspberry Pi Zero 2 W', 'etc/os-release': 'ID=debian',
                            'boot/firmware/config.txt': '[all]\n'}.items():
            p = self.root/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(value)
        which = lambda c: None if c in ('netsurf-gtk', 'chromium', 'chromium-browser', 'firefox') else '/usr/bin/'+c
        report = installation_check(self.root, which, 10*1024**3, remote=True, native=False)
        self.assertTrue(report['ready']); self.assertEqual(report['setupInterface'], 'computer')
        self.assertEqual(report['missingPackages'], ['netsurf-gtk'])

    def test_disconnect_keeps_running_install_and_unfinished_cloud_setup(self):
        from unittest.mock import Mock
        client = Mock()
        client.request.return_value = {'status': 'running', 'operationMode': 'fresh'}
        self.assertFalse(close_idle_remote_session(client, self.root/'progress'))
        self.assertEqual(client.request.call_count, 1)
        progress = self.root/'progress'
        saved = {'phase': 'cloud', 'done': False, 'image_identity': {'device': 1, 'inode': 2, 'bytes': 4096}}
        progress.write_text(json.dumps(saved))
        client.reset_mock(); client.request.return_value = {'status': 'complete', 'operationMode': 'fresh'}
        self.assertFalse(close_idle_remote_session(client, progress))
        self.assertEqual(client.request.call_count, 1)
        saved.update(done=True, phase='complete'); progress.write_text(json.dumps(saved))
        client.reset_mock()
        self.assertTrue(close_idle_remote_session(client, progress))
        client.request.assert_called_with('/api/close', {'endSession': True})


if __name__ == '__main__':
    unittest.main()
