"""Synthetic role-controller tests; never operate the real Pi or USB hardware."""
import fcntl
from concurrent.futures import ThreadPoolExecutor
import json
import select
import subprocess
import sys
import threading
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from desktop_mode import DesktopMode, PAUSED, POLICY, BACKUP_LOCK, RETURN_PERMIT, backup_cycle, service_start_allowed


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.calls = []
        self.manager = DesktopMode(self.root, self.runner)

    def put(self, path, data=''):
        p = self.manager.path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
        return p

    def runner(self, command, **kwargs):
        self.calls.append(command)
        module = self.manager.path('/sys/module/g_mass_storage')
        if command == ['/sbin/modprobe', '-r', 'g_mass_storage']:
            module.rmdir()
        if command == ['systemctl', 'start', 'cloudstick-gadget.service']:
            module.mkdir()

    def qualify(self):
        self.put(POLICY, json.dumps({'qualified': True, 'controller': 'test'}))
        self.put('/sys/class/usb_role/test/role', 'device')
        self.put('/sys/class/udc/test/state', 'not attached')
        self.manager.path('/sys/module/g_mass_storage').mkdir(parents=True)
        self.manager.path('/sys/bus/usb/devices').mkdir(parents=True)
        self.put('/etc/cloudstick/cloudstick.conf', '[cloudstick]\nimage=/piusb.img\n')
        self.put('/piusb.img', 'original image bytes')
        self.put('/var/cloudstick/state.db', 'retained queue sentinel')

    def test_unsupported_device_never_mutates(self):
        self.assertFalse(self.manager.status()['supported'])
        with self.assertRaises((OSError, ValueError)):
            self.manager.transition('desktop')
        self.assertEqual(self.calls, [])
        self.assertFalse(self.manager.path(PAUSED).exists())

    def test_attached_host_and_busy_backup_refuse_without_stopping(self):
        self.qualify()
        self.put('/sys/class/udc/test/state', 'configured')
        with self.assertRaisesRegex(ValueError, 'disconnect'):
            self.manager.transition('desktop')
        self.put('/sys/class/udc/test/state', 'not attached')
        with self.manager.path(BACKUP_LOCK).open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, 'active'):
                self.manager.transition('desktop')
        self.assertEqual(self.calls, [])

    def test_round_trip_preserves_image_queue_and_settings(self):
        self.qualify()
        paths = ['/piusb.img', '/var/cloudstick/state.db', '/etc/cloudstick/cloudstick.conf']
        before = {p: self.manager.path(p).read_bytes() for p in paths}
        self.assertEqual(self.manager.transition('desktop')['mode'], 'desktop')
        self.assertTrue(self.manager.path(PAUSED).exists())
        # A hub still attached prevents switching back.
        hub = self.manager.path('/sys/bus/usb/devices/1-1'); hub.mkdir()
        with self.assertRaisesRegex(ValueError, 'hub'):
            self.manager.transition('cloudstick')
        hub.rmdir()
        self.assertEqual(self.manager.transition('cloudstick')['mode'], 'cloudstick')
        self.assertFalse(self.manager.path(PAUSED).exists())
        self.assertEqual(before, {p: self.manager.path(p).read_bytes() for p in paths})

    def test_failure_stays_paused_without_automatic_rollback(self):
        self.qualify()
        self.manager.run = Mock(side_effect=RuntimeError('private process output'))
        with self.assertRaisesRegex(ValueError, 'remain paused') as error:
            self.manager.transition('desktop')
        self.assertNotIn('private', str(error.exception))
        self.assertTrue(self.manager.path(PAUSED).exists())

    def test_automatic_otg_waits_for_adapter_without_writing_registers(self):
        self.qualify()
        self.put(POLICY, json.dumps({'qualified': True, 'controller': 'test', 'backend': 'dwc2-otg'}))
        self.put('/sys/kernel/debug/usb/test/dr_mode', 'otg')
        register = self.put('/sys/kernel/debug/usb/test/regdump', 'GINTSTS = 0x04408028\n')
        self.assertEqual(self.manager.transition('desktop')['mode'], 'desktop_ready')
        self.assertEqual(register.read_text(), 'GINTSTS = 0x04408028\n')
        register.write_text('GINTSTS = 0x04408029\n')  # synthetic physical adapter connection
        self.assertEqual(self.manager.status()['mode'], 'desktop')
        with self.assertRaises(ValueError): self.manager.transition('cloudstick')
        self.assertTrue(self.manager.path(PAUSED).exists())
        register.write_text('GINTSTS = 0x04408028\n')  # synthetic adapter removal
        self.assertEqual(self.manager.transition('cloudstick')['mode'], 'cloudstick')

    def test_unreadable_otg_evidence_refuses_before_stopping_services(self):
        self.qualify()
        self.put(POLICY, json.dumps({'qualified': True, 'controller': 'test', 'backend': 'dwc2-otg'}))
        self.put('/sys/kernel/debug/usb/test/dr_mode', 'host')
        with self.assertRaises(ValueError): self.manager.transition('desktop')
        self.assertEqual(self.calls, [])

    def test_stale_configured_needs_both_approved_policy_and_operator_attestation(self):
        self.qualify()
        self.put('/sys/class/udc/test/state', 'configured')
        self.put('/sys/kernel/debug/usb/test/dr_mode', 'otg')
        self.put('/sys/kernel/debug/usb/test/regdump', 'GINTSTS = 0x04408028\n')
        policy = {'qualified': True, 'controller': 'test', 'backend': 'dwc2-otg'}
        self.put(POLICY, json.dumps(policy))
        with self.assertRaises(ValueError):
            self.manager.transition('desktop', operator_confirmed_disconnected=True)
        policy['disconnect'] = 'operator'
        self.put(POLICY, json.dumps(policy))
        with self.assertRaisesRegex(ValueError, 'confirmation'):
            self.manager.transition('desktop')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.manager.transition('desktop', operator_confirmed_disconnected=True)['mode'], 'desktop_ready')

    def test_operator_attestation_does_not_allow_an_attached_hub(self):
        self.qualify()
        self.put(POLICY, json.dumps({'qualified': True, 'controller': 'test', 'backend': 'dwc2-otg', 'disconnect': 'operator'}))
        self.put('/sys/class/udc/test/state', 'configured')
        self.put('/sys/kernel/debug/usb/test/dr_mode', 'otg')
        self.put('/sys/kernel/debug/usb/test/regdump', 'GINTSTS = 0x04408028\n')
        self.manager.path('/sys/bus/usb/devices/1-1').mkdir()
        with self.assertRaises(ValueError):
            self.manager.transition('desktop', operator_confirmed_disconnected=True)
        self.assertEqual(self.calls, [])

    def test_changed_image_refuses_resume_and_keeps_marker(self):
        self.qualify(); self.manager.transition('desktop')
        self.put('/piusb.img', 'unexpected replacement')
        with self.assertRaises(ValueError):
            self.manager.transition('cloudstick')
        self.assertTrue(self.manager.path(PAUSED).exists())
        self.assertNotIn(['systemctl', 'start', 'cloudstick.service'], self.calls)

    def test_backup_cycle_respects_pause_and_exclusive_lock(self):
        lock_path = self.root / 'backup.lock'; marker = self.root / 'paused'
        with patch('desktop_mode.BACKUP_LOCK', lock_path), patch('desktop_mode.PAUSED', marker):
            with backup_cycle() as allowed:
                self.assertTrue(allowed)
                with backup_cycle() as competing: self.assertFalse(competing)
            marker.touch()
            with backup_cycle() as allowed: self.assertFalse(allowed)

    def test_active_software_update_prevents_usb_transition(self):
        self.qualify()
        with self.manager.path('/var/cloudstick/software-install.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, 'software update'):
                self.manager.transition('desktop')
        self.assertFalse(self.manager.path(PAUSED).exists())
        self.assertEqual(self.calls, [])

    def test_queued_update_is_rejected_before_any_pause_or_service_change(self):
        self.qualify()
        self.put('/var/cloudstick/updates/synthetic/job.json', '{"status":"queued"}')
        with self.assertRaisesRegex(ValueError, 'queued'):
            self.manager.transition('desktop')
        self.assertFalse(self.manager.path(PAUSED).exists())
        self.assertEqual(self.calls, [])

    def test_pause_survives_failure_at_every_explicit_return_start(self):
        self.qualify(); self.manager.transition('desktop')
        original = self.manager.run
        seen = []
        def runner(command, **kwargs):
            if command[0] == 'systemctl' and command[1] in ('start', 'is-active'):
                self.assertTrue(self.manager.path(PAUSED).exists())
                self.assertTrue(self.manager.path(RETURN_PERMIT).exists())
                seen.append(command)
            if command == ['systemctl', 'is-active', '--quiet', 'cloudstick.service']:
                raise RuntimeError('synthetic startup failure')
            return original(command, **kwargs)
        self.manager.run = runner
        with self.assertRaisesRegex(ValueError, 'remain paused'):
            self.manager.transition('cloudstick')
        self.assertEqual(len(seen), 3)
        self.assertTrue(self.manager.path(PAUSED).exists())
        self.assertFalse(self.manager.path(RETURN_PERMIT).exists())

    def test_process_loss_during_return_retains_durable_pause(self):
        class ProcessLost(BaseException): pass
        self.qualify(); self.manager.transition('desktop')
        original = self.manager.run
        def runner(command, **kwargs):
            if command == ['systemctl', 'start', 'cloudstick.service']:
                self.assertTrue(self.manager.path(PAUSED).exists())
                raise ProcessLost()
            return original(command, **kwargs)
        self.manager.run = runner
        with self.assertRaises(ProcessLost): self.manager.transition('cloudstick')
        self.assertTrue(self.manager.path(PAUSED).exists())

    def test_service_guard_requires_live_lock_and_refuses_after_sigkill(self):
        self.assertTrue(service_start_allowed(self.root))
        self.put(PAUSED, '{"inode":123}')
        permit = self.put(RETURN_PERMIT, '{"inode":123}')
        self.assertFalse(service_start_allowed(self.root))
        child = subprocess.Popen([sys.executable, '-c',
            'import fcntl,signal,sys; f=open(sys.argv[1],"rb"); '
            'fcntl.flock(f,fcntl.LOCK_EX); print("ready",flush=True); signal.pause()', str(permit)],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 5)[0])
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            self.assertTrue(service_start_allowed(self.root))
            # Real SIGKILL skips every Python finally block. The file survives,
            # but the kernel releases its lock and both service guards refuse.
            child.kill(); child.wait(timeout=5)
            self.assertTrue(permit.exists())
            self.assertFalse(service_start_allowed(self.root))
        finally:
            if child.poll() is None:
                child.kill(); child.wait(timeout=5)
            child.stdout.close()

    def test_service_guard_rejects_mismatched_or_malformed_permit(self):
        self.put(PAUSED, '{"inode":123}')
        permit = self.put(RETURN_PERMIT, '{"inode":456}')
        with permit.open('rb') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertFalse(service_start_allowed(self.root))
        permit.write_text('invalid')
        self.assertFalse(service_start_allowed(self.root))

    def test_overlapping_startup_probes_cannot_authorize_each_other(self):
        self.put(PAUSED, '{"inode":123}')
        self.put(RETURN_PERMIT, '{"inode":123}')
        real_flock = fcntl.flock
        entered = threading.Event(); release = threading.Event()
        def hold_first_probe(stream, operation):
            real_flock(stream, operation)
            if not entered.is_set():
                entered.set()
                if not release.wait(3): raise RuntimeError('Synthetic probe timed out')
        with patch('desktop_mode.fcntl.flock', side_effect=hold_first_probe), ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(service_start_allowed, self.root)
            try:
                self.assertTrue(entered.wait(3))
                # No transition owns the permit; both overlapping checks must
                # refuse. This reproduced false/true with exclusive probes.
                self.assertFalse(service_start_allowed(self.root))
            finally:
                release.set()
            self.assertFalse(first.result(timeout=3))

    def test_service_guards_allow_starts_only_during_live_return(self):
        self.qualify(); self.manager.transition('desktop')
        original = self.manager.run
        def runner(command, **kwargs):
            if command[:2] == ['systemctl', 'start']:
                self.assertTrue(self.manager.path(PAUSED).exists())
                self.assertTrue(service_start_allowed(self.root))
                with patch('desktop_mode.BACKUP_LOCK', self.manager.path(BACKUP_LOCK)), patch('desktop_mode.PAUSED', self.manager.path(PAUSED)):
                    with backup_cycle() as allowed: self.assertFalse(allowed)
            return original(command, **kwargs)
        self.manager.run = runner
        self.assertEqual(self.manager.transition('cloudstick')['mode'], 'cloudstick')
        self.assertFalse(self.manager.path(RETURN_PERMIT).exists())

if __name__ == '__main__':
    unittest.main()
