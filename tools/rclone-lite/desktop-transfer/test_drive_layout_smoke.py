import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import drive_layout_smoke as smoke


class DriveLayoutProof(unittest.TestCase):
    def setUp(self):
        # Avoid /tmp's intentionally writable parent: exercise the real parent guard.
        self.temporary = tempfile.TemporaryDirectory(prefix='cloudstick-smoke-test-', dir=Path.home())
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / 'rclone.conf'
        self.config.write_text('[DesktopDrive]\ntype = drive\nscope = drive\ntoken = synthetic\n')
        self.config.chmod(0o600)

    def test_private_profile_accepted_without_modification(self):
        before = self.config.read_bytes()
        self.assertEqual(smoke.profile(self.config)[0], before)
        self.assertEqual(smoke.profile(self.config)[1]['type'], 'drive')
        self.assertEqual(self.config.read_bytes(), before)

    def test_native_empty_shared_drive_selector_preserved_without_live_write(self):
        self.config.write_text(self.config.read_text() + 'team_drive =\n')
        before = self.config.read_bytes()
        raw, section = smoke.profile(self.config)
        self.assertEqual(raw, before)
        self.assertEqual(section['team_drive'], '')
        self.assertEqual(section['scope'], 'drive')
        self.assertEqual(self.config.read_bytes(), before)

    def test_nonempty_shared_drive_selector_still_refuses(self):
        self.config.write_text(self.config.read_text() + 'team_drive = synthetic-shared-drive\n')
        before = self.config.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'profile_shared_drive'):
            smoke.profile(self.config)
        self.assertEqual(self.config.read_bytes(), before)

    def test_loose_permissions_symlink_and_backend_overrides_refuse(self):
        self.config.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, 'profile_attributes'):
            smoke.profile(self.config)
        self.config.chmod(0o600)
        link = self.root / 'linked.conf'
        link.symlink_to(self.config)
        with self.assertRaisesRegex(RuntimeError, 'profile_path'):
            smoke.profile(link)
        self.config.write_text(self.config.read_text() + 'root_folder_id = synthetic-other\n')
        with self.assertRaisesRegex(RuntimeError, 'profile_options'):
            smoke.profile(self.config)

    def test_other_remote_is_not_silently_selected(self):
        self.config.write_text(self.config.read_text() + '\n[OtherDrive]\ntype = drive\n')
        with self.assertRaisesRegex(RuntimeError, 'profile_sections'):
            smoke.profile(self.config)

    def test_account_mismatch_and_redirect_refuse(self):
        self.config.write_text('[DesktopDrive]\ntoken = ' + json.dumps({'access_token': 'synthetic'}) + '\n')
        reply = Mock()
        reply.__enter__ = Mock(return_value=reply)
        reply.__exit__ = Mock(return_value=False)
        reply.read.return_value = b'{"user":{"emailAddress":"owner@example.com"}}'
        opener = Mock()
        opener.open.return_value = reply
        with patch.object(smoke.urllib.request, 'build_opener', return_value=opener):
            smoke.identity(self.config, 'owner@example.com')
            with self.assertRaisesRegex(RuntimeError, 'account_mismatch'):
                smoke.identity(self.config, 'other@example.com')
        self.assertIsNone(smoke.NoRedirect().redirect_request(None, None, None, None, None, None))

    def test_output_is_bounded_while_child_is_still_running(self):
        process = subprocess.Popen([sys.executable, '-c',
            'import os,time; os.write(1,b"x"*70000); time.sleep(10)'],
            stdout=subprocess.PIPE, start_new_session=True)
        try:
            with self.assertRaisesRegex(RuntimeError, 'native_output_limit'):
                smoke.collect(process, time.monotonic()+3, lambda: None)
        finally:
            smoke.retire(process)
            process.stdout.close()
        self.assertIsNotNone(process.returncode)

    def test_group_cleanup_runs_after_leader_already_exited(self):
        process = Mock(pid=123456789)
        process.poll.return_value = 0
        # Leader has already exited; another member survives TERM until KILL.
        alive = [True]
        signals = []
        def killpg(pid, sig):
            self.assertEqual(pid, process.pid)
            if not alive[0]:
                raise ProcessLookupError()
            if sig:
                signals.append(sig)
            if sig == signal.SIGKILL:
                alive[0] = False
        with patch.object(smoke.os, 'killpg', side_effect=killpg), \
             patch.object(smoke.time, 'monotonic', side_effect=range(20)), \
             patch.object(smoke.time, 'sleep'):
            smoke.retire(process)
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGKILL])

    def test_manager_containment_properties_are_checked_before_credentials(self):
        group = '/user.slice/test/' + smoke.UNIT
        properties = ('KillMode=control-group\nMainPID=' + str(os.getpid()) + '\nControlGroup=' + group +
                      '\nRuntimeMaxUSec=4min 20s\nTimeoutStopUSec=5s\n').encode()
        result = Mock(returncode=0, stdout=properties)
        with patch.object(Path, 'read_text', return_value='0::' + group + '\n'), \
             patch.object(smoke.subprocess, 'run', return_value=result):
            smoke.execution_scope()
            result.stdout = properties.replace(b'KillMode=control-group', b'KillMode=process')
            with self.assertRaisesRegex(RuntimeError, 'manager_properties'):
                smoke.execution_scope()

    def test_uncontained_launch_refuses_without_manager_or_credentials(self):
        with patch.object(Path, 'read_text', return_value='0::/unrelated\n'), \
             patch.object(smoke.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'manager_scope_required'):
                smoke.execution_scope()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
