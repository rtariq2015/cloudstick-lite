"""Production transaction on temporary disk; controlled OS adapters, no live I/O."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import activate as a


class Crash(Exception):
    pass


class Kit(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='normal-kit-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_frozen_closure_and_deterministic_build(self):
        one, two = self.root / 'one.tar', self.root / 'two.tar'
        receipt = a.build(one)
        self.assertEqual(receipt, a.build(two))
        self.assertEqual(one.read_bytes(), two.read_bytes())
        self.assertEqual(receipt, a.inspect_bytes(a.read(one)))
        self.assertFalse(receipt['enabled'])
        self.assertTrue(receipt['live_stage_supported'])
        with self.assertRaises(FileExistsError):
            a.build(one)

    def test_frozen_source_changed_before_output(self):
        original = a.read

        def changed(path):
            raw = original(path)
            return raw + b'# foreign\n' if Path(path).name == 'backup.py' else raw

        with patch.object(a, 'read', changed), self.assertRaises(a.Refused):
            a.build(self.root / 'kit.tar')
        self.assertFalse((self.root / 'kit.tar').exists())

    def unsafe_tar(self, name, kind=tarfile.REGTYPE):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w') as tar:
            item = tarfile.TarInfo(name)
            item.type, item.mode = kind, 0o644
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                item.linkname = 'backup.py'
            tar.addfile(item, io.BytesIO())
        return buf.getvalue()

    def test_unsafe_names_links_trees_and_missing_members(self):
        for name, kind in (('../escape', tarfile.REGTYPE), ('/backup.py', tarfile.REGTYPE),
                           ('normal_source.py', tarfile.SYMTYPE), ('backup.py', tarfile.LNKTYPE),
                           ('tests/test.py', tarfile.REGTYPE), ('secrets', tarfile.REGTYPE),
                           ('backup.py', tarfile.DIRTYPE), ('backup.py', tarfile.REGTYPE)):
            with self.subTest(name=name, kind=kind), self.assertRaises(a.Refused):
                a.inspect_bytes(self.unsafe_tar(name, kind))

    def test_duplicate_or_changed_archive_member(self):
        kit = self.root / 'kit.tar'
        a.build(kit)
        for duplicate in (False, True):
            buf = io.BytesIO()
            with tarfile.open(fileobj=io.BytesIO(kit.read_bytes())) as source:
                with tarfile.open(fileobj=buf, mode='w') as output:
                    for info in source:
                        raw = source.extractfile(info).read()
                        if info.name == 'backup.py' and not duplicate:
                            raw = b'foreign'
                            info.size = len(raw)
                        output.addfile(info, io.BytesIO(raw))
                        if info.name == 'backup.py' and duplicate:
                            output.addfile(info, io.BytesIO(raw))
            with self.assertRaises(a.Refused):
                a.inspect_bytes(buf.getvalue())

    def test_symlink_inputs_refused(self):
        link = self.root / 'link'
        link.symlink_to(a.HERE / 'release.json')
        with self.assertRaises((a.Refused, OSError)):
            a.read(link)

    def test_live_commands_refuse_without_any_io(self):
        for command in ('stage', 'recover', 'recover-lease', 'enable'):
            with patch.object(a, 'read', side_effect=AssertionError('live read')), \
                    patch.object(a.os, 'replace', side_effect=AssertionError('live mutation')), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(a.main([command]), 2)
                self.assertIn('normal_install_refused', output.getvalue())


class ControlledManager:
    def __init__(self):
        self.states = {a.TIMERS[0]: {'enabled': 'enabled', 'active': 'active'},
                       a.TIMERS[1]: {'enabled': 'disabled', 'active': 'inactive'}}
        self.original = json.loads(json.dumps(self.states))
        self.events = []
        self.arm_error = None
        self.service_error = None
        self.restore_error = None
        self.stopped_error = None
        self.armed = False

    def inactive_services(self):
        if self.service_error:
            raise a.Refused(self.service_error)

    def timer(self, t, *, resumed=False):
        return dict(self.states[t])

    def arm(self):
        self.events.append('arm')
        if self.arm_error:
            raise a.Refused(self.arm_error)
        self.armed = True

    def verify_lease(self, minimum=125):
        a.require(self.armed, 'not_armed')

    def stop(self, t):
        self.events.append('stop:'+t)
        self.states[t]['active'] = 'inactive'
        if self.stopped_error:
            raise a.Refused(self.stopped_error)

    def restore(self, t, prior):
        self.events.append('restore:'+t)
        if self.restore_error:
            raise a.Refused(self.restore_error)
        a.require(self.states[t]['enabled'] == prior['enabled'], 'enabled_changed')
        self.states[t] = dict(prior)


class ControlledNative:
    def __init__(self):
        self.observed = {'pid': 42, 'start': '17', 'controller_sha': a.sha(b'controller')}
        self.error = None

    def preserved(self, expected, *, running=False):
        a.require(self.observed == expected, 'native_or_controller_changed')

    def idle(self):
        if self.error:
            raise a.Refused(self.error)
        return dict(self.observed)


class ControlledLocks:
    def release(self):
        self.check()

    def __init__(self):
        self.error = None

    def check(self):
        if self.error:
            raise a.Refused(self.error)


class ProductionTransaction(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='normal-production-disk-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.app = self.root/'app'
        self.app.mkdir()
        self.journal = self.root/'journal'
        self.manager = ControlledManager()
        self.native = ControlledNative()
        self.locks = ControlledLocks()
        self.members = {n: ('new:'+n).encode() for n in a.ALLOWLIST}
        self.baseline = dict.fromkeys(a.ALLOWLIST)
        for name in a.OLD:
            raw = ('original:'+name).encode()
            (self.app/name).write_bytes(raw)
            (self.app/name).chmod(0o644)
            self.baseline[name] = a.sha(raw)
        # Include genuinely unchanged installed runtime bytes.
        self.members['export_committed.py'] = (self.app/'export_committed.py').read_bytes()
        self.sentinels = ('controller.json', 'cutoff.json', 'verified.json', 'retained',
                          'archive', 'maps', 'skeletons', 'history')
        for name in self.sentinels:
            (self.root/name).write_bytes(('preserve:'+name).encode())
        self.preserved = {n: a.identity(self.root/n) for n in self.sentinels}
        self.old = {n: a.identity(self.app/n, absent=True) for n in a.ALLOWLIST}
        self.tx = self.reload()

    def reload(self):
        return a.Transaction(self.app, self.journal, self.manager, self.native, self.locks,
                             owner=(os.getuid(), os.getgid()))

    def prepare(self):
        self.tx.prepare(self.members, self.baseline)

    def stage(self, crash=lambda p: None):
        self.prepare()
        return self.tx.stage(crash)

    def fail_at(self, point):
        def crash(observed):
            if point == observed:
                raise Crash(point)
        return crash

    def assert_preserved(self):
        self.assertEqual(self.preserved, {n: a.identity(self.root/n) for n in self.sentinels})
        self.assertTrue(self.journal.exists())

    def restored(self):
        for n, info in self.old.items():
            now = a.identity(self.app/n, absent=True)
            if info is None:
                self.assertIsNone(now)
            else:
                self.assertEqual({k: v for k, v in now.items() if k not in ('dev', 'ino')},
                                 {k: v for k, v in info.items() if k not in ('dev', 'ino')})
        self.assertFalse((self.app/'catalog-units').exists())
        self.assertEqual(self.manager.states, self.manager.original)
        self.assert_preserved()

    def test_stage_and_actual_manager_recovery_orchestration(self):
        result = self.stage()
        self.assertEqual(result['state'], 'staged_awaiting_manager_collection')
        self.assertEqual(self.manager.events[0], 'arm')
        self.assertTrue(all(v['active'] == 'inactive' for v in self.manager.states.values()))
        self.assertEqual(self.reload().recover(lease=True)['state'], 'stage_complete')
        self.assertEqual(self.manager.states, self.manager.original)
        for n in a.ALLOWLIST:
            self.assertEqual((self.app/n).read_bytes(), self.members[n])
        self.assertEqual(self.reload().recover()['state'], 'restored')
        self.restored()

    def test_apply_intent_direct_undo_fresh_reload_before_rename(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('apply:intent'))
        self.assertEqual(self.reload().recover()['state'], 'restored')
        self.restored()

    def test_apply_intent_direct_undo_fresh_reload_after_rename(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('apply:renamed'))
        self.reload().recover()
        self.restored()

    def test_restore_intent_before_rename_reload(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(crash=self.fail_at('restore:intent'))
        self.reload().recover()
        self.restored()

    def test_restore_intent_after_rename_reload(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(crash=self.fail_at('restore:renamed'))
        self.reload().recover()
        self.restored()

    def test_absent_target_undo_intent_and_postrename(self):
        self.stage()
        with self.assertRaises(Crash):
            def crash(point):
                if point == 'restore:renamed' and self.tx.state['intent']['remove']:
                    raise Crash()
            self.tx.recover(crash=crash)
        state = self.reload().state
        self.assertTrue(state['intent']['remove'])
        self.reload().recover()
        self.restored()

    def test_absent_directory_intent_reload(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('directory:intent'))
        self.reload().recover()
        self.restored()

    def test_caller_loss_after_timer_stop_bookkeeping(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('timer:stopped'))
        self.assertIsNotNone(self.reload().state['timer_intent'])
        self.reload().recover(lease=True)
        self.restored()

    def test_caller_loss_before_timer_stop(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('timer:intent'))
        self.reload().recover(lease=True)
        self.restored()

    def test_foreign_same_byte_inode_refused(self):
        self.stage()
        path = self.app/'backup.py'
        foreign = self.app/'foreign'
        foreign.write_bytes(path.read_bytes())
        os.replace(foreign, path)
        journal = (self.journal/'state.json').read_bytes()
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(journal, (self.journal/'state.json').read_bytes())

    def test_foreign_appearance_on_fresh_target(self):
        self.prepare()
        (self.app/'normal_source.py').write_bytes(self.members['normal_source.py'])
        with self.assertRaises(a.Refused):
            self.tx.stage()
        self.assertEqual((self.app/'normal_source.py').read_bytes(), self.members['normal_source.py'])

    def test_damaged_preimage_blocks_any_undo(self):
        self.stage()
        (self.journal/'backup.py.before').write_bytes(b'damaged')
        before = a.identity(self.app/'backup.py')
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(a.identity(self.app/'backup.py'), before)

    def test_foreign_temporary_never_adopted(self):
        self.prepare()
        foreign = self.app/'.normal-backup.py-apply'
        foreign.write_bytes(b'foreign')
        with self.assertRaises(a.Refused):
            self.tx.stage()
        self.assertEqual(foreign.read_bytes(), b'foreign')
        self.assertEqual(a.identity(self.app/'backup.py'), self.old['backup.py'])

    def test_unknown_existing_preimage_refused(self):
        (self.app/'backup.py').write_bytes(b'unknown')
        with self.assertRaises(a.Refused):
            self.prepare()
        self.assertFalse(self.journal.exists())

    def test_scheduling_failures_before_replacement(self):
        self.prepare()
        for error in ('refused', 'timeout', 'ambiguous', 'wrongpin', 'deadline'):
            with self.subTest(error=error):
                self.manager.arm_error = error
                with self.assertRaises(a.Refused):
                    self.tx.stage()
                self.assertEqual(self.old, {n: a.identity(self.app/n, absent=True) for n in a.ALLOWLIST})
                self.assertEqual(self.manager.states, self.manager.original)

    def test_service_lock_native_failures_before_replacement(self):
        for obj, attr, errors in ((self.manager, 'service_error', ('active', 'pending', 'failed', 'cgroup')),
                                  (self.native, 'error', ('listener', 'busy', 'job_unknown')),
                                  (self.locks, 'error', ('contention', 'inode'))):
            for error in errors:
                setattr(obj, attr, error)
                with self.subTest(error=error), self.assertRaises(a.Refused):
                    self.prepare()
                setattr(obj, attr, None)
                self.assertFalse(self.journal.exists())

    def test_daemon_or_controller_changes_during_recovery(self):
        self.stage()
        for field in ('pid', 'start', 'controller_sha'):
            old = self.native.observed[field]
            self.native.observed[field] = 'foreign'
            with self.subTest(field=field), self.assertRaises(a.Refused):
                self.reload().recover()
            self.native.observed[field] = old
        self.assertNotEqual(self.reload().state['phase'], 'restored')
        self.assert_preserved()

    def test_restore_timer_failure_retains_incomplete_journal(self):
        self.stage()
        self.manager.restore_error = 'timeout'
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(self.reload().state['phase'], 'resuming')
        self.assertIsNotNone(self.reload().state['timer_intent'])
        self.manager.restore_error = None
        self.reload().recover()
        self.restored()

    def test_external_enabled_change_refused(self):
        self.stage()
        self.manager.states[a.TIMERS[0]]['enabled'] = 'disabled'
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(self.reload().state['phase'], 'staged')

    def test_unknown_journal_incomplete_refused(self):
        self.prepare()
        (self.journal/'state.json').write_bytes(b'{"schema": 0}')
        with self.assertRaises(a.Refused):
            self.reload().recover()

    def test_absent_target_apply_noreplace_foreign_race(self):
        self.prepare()
        original = self.tx.finish_intent
        def finish(crash):
            if self.tx.state['intent']['old'] is None:
                name = self.tx.state['intent']['name']
                (self.app/name).write_bytes(b'appeared')
            original(crash)
        with patch.object(self.tx, 'finish_intent', finish), self.assertRaises(a.Refused):
            self.tx.stage()
        self.assertTrue(self.reload().state['intent'])

    def test_directory_postrename_disk_recovery(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('directory:renamed'))
        self.reload().recover()
        self.restored()

    def test_directory_retirement_disk_recovery(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(crash=self.fail_at('directory:retired'))
        self.reload().recover()
        self.restored()

    def test_foreign_preimage_same_bytes_refused(self):
        self.stage()
        path = self.journal/'backup.py.before'
        other = self.root/'other'
        other.write_bytes(path.read_bytes())
        os.replace(other, path)
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertNotEqual(self.reload().state['phase'], 'restored')

    def test_orphan_temp_after_unjournaled_creation_refuses_recovery(self):
        self.prepare()
        (self.app/'.normal-backup.py-apply').write_bytes(b'unknown')
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(self.old, {n: a.identity(self.app/n, absent=True) for n in a.ALLOWLIST})

    def test_foreign_object_in_owned_directory_retained(self):
        self.stage()
        foreign = self.app/'catalog-units'/'foreign'
        foreign.write_bytes(b'foreign')
        with self.assertRaises(OSError):
            self.reload().recover()
        self.assertEqual(foreign.read_bytes(), b'foreign')
        self.assertEqual(self.reload().state['phase'], 'restoring')

    def test_damaged_intent_path_refused_before_manager_calls(self):
        with self.assertRaises(Crash):
            self.stage(self.fail_at('apply:intent'))
        state = json.loads((self.journal/'state.json').read_bytes())
        state['intent']['temporary'] = '../foreign'
        (self.journal/'state.json').write_bytes(a.encode(state))
        events = list(self.manager.events)
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(self.manager.events, events)

    def test_fresh_apply_pre_rename_intent_recovery(self):
        def crash(point):
            if point == 'apply:intent' and self.tx.state['intent']['old'] is None:
                raise Crash()
        with self.assertRaises(Crash):
            self.stage(crash)
        self.reload().recover()
        self.restored()

    def test_fresh_apply_post_rename_intent_recovery(self):
        def crash(point):
            if point == 'apply:renamed' and self.tx.state['intent']['old'] is None:
                raise Crash()
        with self.assertRaises(Crash):
            self.stage(crash)
        self.reload().recover()
        self.restored()

    def test_fresh_undo_pre_rename_intent_recovery(self):
        self.stage()
        tx = self.reload()
        def crash(point):
            if point == 'restore:intent' and tx.state['intent']['remove']:
                raise Crash()
        with self.assertRaises(Crash):
            tx.recover(crash=crash)
        self.reload().recover()
        self.restored()

    def test_only_allowlisted_inert_code_ships_to_target(self):
        self.stage()
        files = {str(p.relative_to(self.app)) for p in self.app.rglob('*') if p.is_file()}
        self.assertEqual(files, set(a.ALLOWLIST))
        self.assertFalse(any(n.endswith('.json') or n.endswith('.conf') for n in files))
        self.assert_preserved()

    def test_partial_resume_reload_never_stops_or_changes_code(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(lease=True, crash=self.fail_at('timer:resume_saved'))
        state = self.reload().state
        self.assertEqual(state['resume']['done'], [a.TIMERS[0]])
        self.assertEqual(state['resume']['final'], 'stage_complete')
        self.manager.service_error = 'legitimate_backup_running'
        self.native.error = 'legitimate_native_busy'
        tx = self.reload()
        events = len(self.manager.events)
        identities = {n: a.identity(self.app/n) for n in a.ALLOWLIST}
        with patch.object(tx, 'change', side_effect=AssertionError('code change')), \
                patch.object(self.manager, 'stop', side_effect=AssertionError('stop')), \
                patch.object(self.native, 'idle', side_effect=AssertionError('idle')):
            self.assertEqual(tx.recover(lease=True)['state'], 'stage_complete')
        self.assertEqual(self.manager.events[events:], ['restore:'+a.TIMERS[1]])
        self.assertEqual(identities, {n: a.identity(self.app/n) for n in a.ALLOWLIST})

    def test_resume_crash_after_start_before_record(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(lease=True, crash=self.fail_at('timer:restored'))
        self.assertEqual(self.reload().state['resume']['done'], [])
        self.manager.service_error = 'busy'
        self.native.error = 'busy'
        with patch.object(self.manager, 'stop', side_effect=AssertionError('stop')):
            self.assertEqual(self.reload().recover()['state'], 'stage_complete')
        self.assertEqual(self.manager.states, self.manager.original)

    def test_completed_replay_preserves_operator_pause_without_idle_or_credentials(self):
        self.stage()
        for terminal in ('stage_complete', 'restored'):
            self.reload().recover(lease=terminal == 'stage_complete')
            self.manager.states[a.TIMERS[0]]['active'] = 'inactive'
            tx = self.reload()
            before = (self.journal/'state.json').read_bytes()
            with patch.object(self.manager, 'stop', side_effect=AssertionError('stop')), \
                    patch.object(self.manager, 'restore', side_effect=AssertionError('restore')), \
                    patch.object(self.native, 'idle', side_effect=AssertionError('idle')), \
                    patch.object(self.manager, 'inactive_services', side_effect=AssertionError('services')):
                self.assertEqual(tx.recover(lease=True)['state'], terminal)
                if terminal == 'restored':
                    self.assertEqual(tx.recover()['state'], terminal)
            self.assertEqual(before, (self.journal/'state.json').read_bytes())
            self.assertEqual(self.manager.states[a.TIMERS[0]]['active'], 'inactive')

    def test_manual_rollback_journaled_with_current_operator_policy(self):
        self.stage()
        self.reload().recover(lease=True)
        self.manager.states[a.TIMERS[0]]['active'] = 'inactive'
        events = list(self.manager.events)
        with self.assertRaises(Crash):
            self.reload().recover(crash=self.fail_at('rollback:journaled'))
        self.assertEqual(events, self.manager.events)
        self.assertEqual(self.reload().state['phase'], 'restoring')
        self.assertEqual(self.reload().state['timers'][a.TIMERS[0]]['active'], 'inactive')
        self.reload().recover()
        self.assertEqual(self.manager.states[a.TIMERS[0]]['active'], 'inactive')
        for n, prior in self.old.items():
            self.assertEqual(a.identity(self.app/n, absent=True) is None, prior is None)
            if prior:
                self.assertEqual(a.identity(self.app/n)['sha256'], prior['sha256'])

    def test_resume_unknown_state_never_completes_or_undoes(self):
        self.stage()
        with self.assertRaises(Crash):
            self.reload().recover(lease=True, crash=self.fail_at('timer:resume_saved'))
        self.manager.states[a.TIMERS[0]]['active'] = 'unknown'
        with self.assertRaises(a.Refused):
            self.reload().recover()
        self.assertEqual(self.reload().state['phase'], 'resuming')
        self.assertEqual((self.app/'backup.py').read_bytes(), self.members['backup.py'])

    def test_completed_noop_still_refuses_foreign_code_and_policy(self):
        self.stage()
        self.reload().recover(lease=True)
        self.native.observed['controller_sha'] = 'changed'
        with self.assertRaises(a.Refused):
            self.reload().recover(lease=True)
        self.native.observed['controller_sha'] = a.sha(b'controller')
        target = self.app/'backup.py'
        other = self.root/'foreign'
        other.write_bytes(target.read_bytes())
        os.replace(other, target)
        with self.assertRaises(a.Refused):
            self.reload().recover(lease=True)


class RealAdapterContracts(unittest.TestCase):
    def test_manager_property_query_is_typed_collection_safe(self):
        with patch.object(a, 'command', return_value='{"type":"s","data":"inactive"}') as run:
            self.assertEqual(a.Manager().get(a.SERVICES[0], 'Unit', 'ActiveState', 's'), 'inactive')
        argv = run.call_args.args[0]
        self.assertIn('get-property', argv)
        self.assertNotIn('GetUnit', argv)
        self.assertIn('/org/freedesktop/systemd1/unit/cloudstick_2dlite_2dbackup_2eservice', argv)
        with patch.object(a, 'command', return_value='{"type":"u","data":0}'), self.assertRaises(a.Refused):
            a.Manager().get(a.SERVICES[0], 'Unit', 'ActiveState', 's')

    def test_command_failures_never_become_inactive(self):
        for error in ('nonzero', 'signal', 'timeout', 'missing'):
            with patch.object(a, 'command', side_effect=a.Refused(error)), self.assertRaises(a.Refused):
                a.Manager().timer(a.TIMERS[0])

    def test_no_arbitrary_units_or_rc_methods(self):
        with patch.object(a, 'command', side_effect=AssertionError('command')), self.assertRaises(a.Refused):
            a.Manager().get('foreign.service', 'Unit', 'ActiveState', 's')
        native = a.Native(a.Manager())
        for endpoint in ('config/dump', 'config/get', 'operations/list', 'job/stop'):
            with self.subTest(endpoint=endpoint), patch.object(native, 'config', side_effect=AssertionError('config')), self.assertRaises(a.Refused):
                native.call(endpoint, {})

    def test_credentials_not_read_before_custody(self):
        native = a.Native(a.Manager())
        with patch.object(native, 'custody', side_effect=a.Refused('listener')), \
                patch.object(a, 'read', side_effect=AssertionError('credential read')), self.assertRaises(a.Refused):
            native.config()

    def test_real_manager_deadline_wrongpin_and_state_refusal(self):
        import time
        manager = a.Manager()
        props = {'Type': 'exec', 'Transient': True, 'User': 'root', 'Environment': [], 'EnvironmentFiles': [],
                 'PassEnvironment': [], 'UnsetEnvironment': [], 'ExecStartPre': [], 'ExecStartPost': [],
                 'ExecStop': [], 'ExecStopPost': [], 'RootDirectory': '', 'RootImage': '', 'RuntimeMaxUSec': 120000000,
                 'TimeoutStopUSec': 5000000, 'ExecStartEx': [[a.recovery_argv()[0], a.recovery_argv(), [], 0, 0, 0, 0, 0, 0, 0]],
                 'ActiveState': 'active', 'SubState': 'waiting', 'Triggers': [a.LEASE+'.service'],
                 'NextElapseUSecMonotonic': int((time.monotonic()+175)*1e6)}
        def get(unit, interface, name, kind):
            if unit.endswith('.service') and name in ('ActiveState', 'SubState', 'MainPID', 'ControlPID', 'Job'):
                return {'ActiveState': 'inactive', 'SubState': 'dead', 'MainPID': 0,
                        'ControlPID': 0, 'Job': [0, '/']}[name]
            return props[name]
        with patch.object(manager, 'get', side_effect=get):
            manager.verify_lease()
            for key, bad in (('ExecStartEx', [['/evil', ['/evil'], [], 0, 0, 0, 0, 0, 0, 0]]),
                             ('NextElapseUSecMonotonic', 0), ('ActiveState', 'inactive'),
                             ('RuntimeMaxUSec', 0), ('Transient', False), ('ExecStop', [['unknown']]),
                             ('RootDirectory', '/foreign')):
                old = props[key]
                props[key] = bad
                with self.subTest(key=key), self.assertRaises(a.Refused):
                    manager.verify_lease()
                props[key] = old

    def test_arm_exact_fixed_command_and_ack(self):
        manager = a.Manager()
        with patch.object(a, 'command', return_value='') as run, patch.object(manager, 'verify_lease') as ack:
            manager.arm()
        self.assertEqual(run.call_args.args[0][-6:], a.recovery_argv())
        ack.assert_called_once()

    def test_locks_real_contention_on_temp_regular_files(self):
        import fcntl
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'lock'
            path.write_bytes(b'')
            with path.open() as first, path.open() as second:
                fcntl.flock(first, fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(second, fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_no_noreplace_clobber(self):
        with tempfile.TemporaryDirectory() as root:
            one, two = Path(root)/'one', Path(root)/'two'
            one.write_bytes(b'new')
            two.write_bytes(b'foreign')
            with self.assertRaises(OSError):
                a.noreplace(one, two)
            self.assertEqual(two.read_bytes(), b'foreign')


    def test_real_native_idle_finished_and_job_changes(self):
        native = a.Native(a.Manager())
        native.pid, native.start, native.cfg_raw = 42, b'17', b'controller'
        for responses, good in (([{'jobids': [7]}, {'finished': True}, {'jobids': [7]}], True),
                                 ([{'jobids': [7]}, {'finished': False}], False),
                                 ([{'jobids': [7]}, {'finished': True}, {'jobids': [8]}], False),
                                 ([{'jobids': [True]}], False),
                                 ([{'jobids': [1]*65}], False)):
            with self.subTest(responses=responses), patch.object(native, 'config'), patch.object(native, 'custody'), \
                    patch.object(native, 'call', side_effect=responses) as call:
                if good:
                    self.assertEqual(native.idle()['pid'], 42)
                else:
                    with self.assertRaises(a.Refused):
                        native.idle()
                self.assertTrue(all(c.args[0] in ('job/list', 'job/status') for c in call.call_args_list))

    def test_real_native_checks_after_response_and_no_output(self):
        native = a.Native(a.Manager())
        from unittest.mock import MagicMock
        response = MagicMock(status=200)
        response.read.return_value = b'{"jobids":[]}'
        connection = MagicMock()
        connection.getresponse.return_value = response
        with patch.object(native, 'config', return_value={'user': 'fixture', 'password': 'synthetic'}), \
                patch.object(native, 'custody', side_effect=a.Refused('daemon_changed')) as custody, \
                patch('http.client.HTTPConnection', return_value=connection), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(a.Refused):
                native.call('job/list', {})
            custody.assert_called_once()
            self.assertEqual(output.getvalue(), '')
            connection.close.assert_called_once()

    def test_real_timer_running_only_during_resume_and_second_timer_completed(self):
        manager = a.Manager()
        props = {t: {'LoadState': 'loaded', 'Job': [0, '/'], 'UnitFileState': 'enabled',
                     'ActiveState': 'inactive', 'SubState': 'dead'} for t in a.TIMERS}
        def command(argv):
            props[argv[-1]].update(ActiveState='active', SubState='running')
            return ''
        with patch.object(manager, 'get', side_effect=lambda u, i, k, t: props[u][k]), \
                patch.object(a, 'command', side_effect=command) as run:
            for t in a.TIMERS:
                manager.restore(t, {'enabled': 'enabled', 'active': 'active'})
            self.assertEqual(run.call_count, 2)
            with self.assertRaises(a.Refused):
                manager.timer(a.TIMERS[0])
            self.assertEqual(manager.timer(a.TIMERS[0], resumed=True)['active'], 'active')
            for key, value in (('SubState', 'unknown'), ('Job', [1, '/pending']),
                               ('ActiveState', 'failed'), ('UnitFileState', 'masked')):
                old = props[a.TIMERS[0]][key]
                props[a.TIMERS[0]][key] = value
                with self.subTest(key=key), self.assertRaises(a.Refused):
                    manager.timer(a.TIMERS[0], resumed=True)
                props[a.TIMERS[0]][key] = old

    def test_real_call_guaranteed_post_close_custody_all_response_paths(self):
        from unittest.mock import MagicMock
        import http.client
        for outcome in ('success', 'http', 'oversize', 'json', 'transport', 'close'):
            for custody_failure in (False, True):
                native = a.Native(a.Manager())
                events = []
                response = MagicMock(status=503 if outcome == 'http' else 200)
                response.read.return_value = (b'x'*262145 if outcome == 'oversize' else
                                              b'invalid' if outcome == 'json' else b'{}')
                conn = MagicMock()
                conn.getresponse.return_value = response
                if outcome == 'transport':
                    conn.request.side_effect = http.client.HTTPException('synthetic-secret')
                def close():
                    events.append('close')
                    if outcome == 'close':
                        raise OSError('fixture')
                conn.close.side_effect = close
                def custody():
                    events.append('custody')
                    if custody_failure:
                        raise a.Refused('custody_changed')
                with self.subTest(outcome=outcome, custody_failure=custody_failure), \
                        patch.object(native, 'config', return_value={'user': 'fixture', 'password': 'synthetic'}), \
                        patch.object(native, 'custody', side_effect=custody), \
                        patch('http.client.HTTPConnection', return_value=conn), \
                        contextlib.redirect_stdout(io.StringIO()) as output:
                    if outcome == 'success' and not custody_failure:
                        self.assertEqual(native.call('job/list', {}), {})
                    else:
                        with self.assertRaises((a.Refused, OSError)) as error:
                            native.call('job/list', {})
                        self.assertNotIn('synthetic-secret', str(error.exception))
                    self.assertEqual(events, ['close', 'custody'])
                    self.assertEqual(output.getvalue(), '')

    def test_real_manager_active_failed_pending_service_classifications(self):
        manager = a.Manager()
        props = {'LoadState': 'loaded', 'ActiveState': 'inactive', 'SubState': 'dead',
                 'Result': 'success', 'MainPID': 0, 'ControlPID': 0, 'Job': [0, '/'],
                 'ControlGroup': ''}
        with patch.object(manager, 'jobs'), patch.object(manager, 'get', side_effect=lambda u, i, n, k: props[n]), \
                patch.object(Path, 'lstat', side_effect=FileNotFoundError):
            manager.inactive_services()
            for key, value in (('LoadState', 'not-found'), ('ActiveState', 'active'), ('ActiveState', 'failed'),
                               ('Result', 'exit-code'), ('MainPID', 99), ('Job', [12, '/job']),
                               ('ControlGroup', '/foreign')):
                old = props[key]
                props[key] = value
                with self.subTest(key=key, value=value), self.assertRaises(a.Refused):
                    manager.inactive_services()
                props[key] = old

    def test_real_manager_listjobs_refuses_pending_target(self):
        manager = a.Manager()
        good = {'type': 'a(usssoo)', 'data': [[[1, 'unrelated.service', 'start', 'running', '/job/1', '/unit/1']]]}
        with patch.object(a, 'command', return_value=json.dumps(good)):
            manager.jobs()
        good['data'][0][0][1] = a.SERVICES[0]
        with patch.object(a, 'command', return_value=json.dumps(good)), self.assertRaises(a.Refused):
            manager.jobs()

    def test_real_lock_adapter_controller_contention_and_mode(self):
        import fcntl
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            control = Path(root)/'control'
            control.mkdir(mode=0o700)
            lock = control/'controller.lock'
            lock.write_bytes(b'')
            lock.chmod(0o600)
            with patch.object(a, 'CONTROL', control), patch.object(a, 'protected_parents'), \
                    patch('pwd.getpwnam', return_value=SimpleNamespace(pw_uid=os.getuid())), \
                    patch('grp.getgrnam', return_value=SimpleNamespace(gr_gid=os.getgid())):
                with lock.open() as held:
                    fcntl.flock(held, fcntl.LOCK_EX|fcntl.LOCK_NB)
                    with self.assertRaises(BlockingIOError):
                        with a.Locks():
                            self.fail('contention was ignored')
                lock.chmod(0o644)
                with self.assertRaises(a.Refused):
                    with a.Locks():
                        self.fail('wrong mode was ignored')

    def test_real_lock_release_allows_busy_resume_without_inflight_read(self):
        import fcntl
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'controller.lock'
            path.write_bytes(b'')
            path.chmod(0o600)
            with path.open() as held, path.open() as worker:
                fcntl.flock(held, fcntl.LOCK_EX|fcntl.LOCK_NB)
                info = os.fstat(held.fileno())
                locks = a.Locks()
                locks.fds = [(held.fileno(), path, (info.st_uid, info.st_gid, 0o600),
                              (info.st_dev, info.st_ino))]
                # Initial quiescence check stays required before release.
                with patch.object(locks, 'check') as initial:
                    locks.release()
                initial.assert_called_once()
                fcntl.flock(worker, fcntl.LOCK_EX|fcntl.LOCK_NB)
                with patch.object(a, 'protected_parents'), \
                        patch.object(a, 'read', side_effect=AssertionError('busy flight read')):
                    locks.check()
                    path.chmod(0o644)
                    with self.assertRaises(a.Refused):
                        locks.check()

    def test_real_preserved_terminal_no_credentials_resume_custody_only(self):
        from types import SimpleNamespace
        native = a.Native(a.Manager())
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'controller.json'
            path.write_bytes(b'synthetic-policy')
            info = SimpleNamespace(st_uid=0, st_gid=19, st_mode=0o100640)
            expected = {'pid': 42, 'start': '17', 'controller_sha': a.sha(path.read_bytes())}
            native.pid, native.start = 42, b'17'
            raw = path.read_bytes()
            with patch.object(a, 'CONFIG', path), patch.object(a, 'protected_parents'), \
                    patch.object(Path, 'lstat', return_value=info), \
                    patch('grp.getgrnam', return_value=SimpleNamespace(gr_gid=19)), \
                    patch.object(a, 'read', return_value=raw), \
                    patch.object(native, 'config', side_effect=AssertionError('credentials')), \
                    patch.object(native, 'idle', side_effect=AssertionError('idle')), \
                    patch.object(native, 'call', side_effect=AssertionError('RC')), \
                    patch.object(native, 'custody') as custody:
                native.preserved(expected)
                custody.assert_not_called()
                native.preserved(expected, running=True)
                custody.assert_called_once()
                with self.assertRaises(a.Refused):
                    native.preserved(dict(expected, controller_sha='foreign'))

    def test_protected_ancestry_does_not_relax_service_account_globally(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'data'
            path.write_bytes(b'')
            with self.assertRaises(a.Refused):
                a.protected_parents(path)



class DiagnosticAttribution(unittest.TestCase):
    def fields(self, action):
        with self.assertRaises(a.Refused) as caught:
            action()
        return a.failure_fields(caught.exception, 'stage')

    def test_real_startup_lock_native_journal_sites_are_distinct(self):
        with patch.object(a, 'HERE', Path('/synthetic-not-package')):
            startup = self.fields(lambda: a.production('stage'))
        locks = a.Locks()
        locks.fds = [(13, Path('/synthetic-lock'), (0, 0, 0o600), (1, 1))]
        with patch.object(a, 'protected_parents', side_effect=a.Refused('unsafe_parent')):
            lock = self.fields(locks.check)
        manager = a.Manager()
        with patch.object(manager, 'get', return_value='inactive'):
            native = self.fields(a.Native(manager).custody)
        with tempfile.TemporaryDirectory() as root:
            tx = a.Transaction(Path(root)/'app', Path(root)/'absent', None, None, None)
            journal = self.fields(tx.validate_disk)
        self.assertEqual([f['site'] for f in (startup, lock, native, journal)],
                         ['production', 'Locks.check', 'Native.custody', 'Transaction.validate_disk'])
        self.assertEqual([f['phase'] for f in (startup, lock, native, journal)],
                         ['startup', 'lock', 'native', 'journal'])
        self.assertEqual([f['reason'] for f in (startup, lock, native, journal)],
                         ['fixed_root_bootstrap_required', 'unsafe_parent', 'native_inactive', 'incomplete_journal'])

    def test_unknown_strings_and_forged_sites_never_become_output(self):
        secret = 'SYNTHETIC_PASSWORD_/account/config?token=secret'
        for error in (a.Refused(secret, secret), a.Refused({'code': secret}),
                      OSError(secret), ValueError(secret), KeyError(secret), TypeError(secret),
                      json.JSONDecodeError(secret, secret, 0), tarfile.ReadError(secret)):
            with self.subTest(error=type(error).__name__):
                fields = a.failure_fields(error, 'stage')
                self.assertNotIn(secret, json.dumps(fields))
                self.assertEqual(fields['site'], 'fallback')
                self.assertEqual(fields['reason'], 'unknown_refusal' if isinstance(error, a.Refused) else 'caught_exception')
        known = a.Refused('native_busy', 'execution.Environment')
        self.assertEqual(a.failure_fields(known, 'stage')['reason'], 'native_busy')
        self.assertEqual(str(known), 'native_busy')
        self.assertEqual(known.args, ('native_busy',))

    def test_main_exit_two_and_sanitized_output_for_existing_caught_types(self):
        secret = 'SYNTHETIC_CREDENTIAL_never_emit'
        for error in (a.Refused(secret), OSError(secret), ValueError(secret), KeyError(secret),
                      TypeError(secret), tarfile.ReadError(secret)):
            with self.subTest(error=type(error).__name__), \
                    patch.object(a, 'production', side_effect=error), \
                    patch.object(a, 'diagnostic_boot', side_effect=AssertionError('untrusted boot read')), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(a.main(['stage']), 2)
                lines = output.getvalue().splitlines()
                self.assertEqual(lines[0], a.BLOCK)
                self.assertNotIn(secret, output.getvalue())
                self.assertEqual(json.loads(lines[1])['operation'], 'stage')
                self.assertIsNone(json.loads(lines[1])['source_sha256'])

    def test_previously_uncaught_errors_still_propagate(self):
        import http.client
        for error in (RuntimeError('synthetic'), http.client.HTTPException('synthetic')):
            with patch.object(a, 'production', side_effect=error), self.assertRaises(type(error)):
                a.main(['stage'])

    def test_native_json_http_os_failures_never_expose_payload_or_auth(self):
        import http.client
        from unittest.mock import MagicMock
        secret = 'SYNTHETIC_BODY_AND_PASSWORD'
        native = a.Native(a.Manager())
        for error in (None, OSError(secret), http.client.HTTPException(secret)):
            conn = MagicMock()
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = ('{"'+secret+'":').encode()
            if error is not None:
                conn.request.side_effect = error
            with patch.object(native, 'config', return_value={'user': secret, 'password': secret}), \
                    patch.object(native, 'custody'), \
                    patch.object(http.client, 'HTTPConnection', return_value=conn):
                fields = self.fields(lambda: native.call('job/list', {}))
            self.assertEqual(fields['reason'], 'rc_request_failed')
            self.assertEqual(fields['site'], 'Native.call')
            self.assertNotIn(secret, json.dumps(fields))
            conn.close.assert_called_once()

    def test_execution_operands_short_circuit_in_original_query_order(self):
        argv = a.recovery_argv()
        ordered = [('Type', 'exec', 'bad'), ('Transient', True, False), ('User', 'root', 'bad'),
                   ('Environment', [], ['SYNTHETIC_SECRET']), ('EnvironmentFiles', [], ['bad']),
                   ('PassEnvironment', [], ['bad']), ('UnsetEnvironment', [], ['bad']),
                   ('RuntimeMaxUSec', 120000000, 0), ('TimeoutStopUSec', 5000000, 0),
                   ('ExecStartPre', [], ['bad']), ('ExecStartPost', [], ['bad']),
                   ('ExecStop', [], ['bad']), ('ExecStopPost', [], ['bad']),
                   ('RootDirectory', '', '/synthetic'), ('RootImage', '', '/synthetic'),
                   ('ExecStartEx', [[argv[0], argv, [], 0, 0, 0, 0, 0, 0, 0]], [])]
        manager = a.Manager()
        for index, (bad_name, _, bad) in enumerate(ordered):
            values = {name: good for name, good, _ in ordered}
            values[bad_name] = bad
            trace = []
            def get(unit, interface, name, kind):
                trace.append(name)
                return values[name]
            with self.subTest(field=bad_name), patch.object(manager, 'get', side_effect=get):
                fields = self.fields(lambda: manager.verify_execution(a.LEASE+'.service', argv))
            self.assertEqual(trace, [name for name, _, _ in ordered[:index+1]])
            self.assertEqual(fields['site'], 'execution.'+bad_name)
            self.assertEqual(fields['reason'], 'execution_contract' if index < 9 else
                             'execution_hook' if index < 13 else 'execution_root' if index < 15 else 'execution_command')
            self.assertNotIn('SYNTHETIC_SECRET', json.dumps(fields))
        trace = []
        values = {name: good for name, good, _ in ordered}
        with patch.object(manager, 'get', side_effect=lambda unit, iface, name, kind: (trace.append(name), values[name])[1]):
            manager.verify_execution(a.LEASE+'.service', argv)
        self.assertEqual(trace, [name for name, _, _ in ordered])

    def test_query_errors_keep_original_exception_and_no_later_queries(self):
        manager = a.Manager()
        error = OSError('SYNTHETIC_PROPERTY_VALUE')
        with patch.object(manager, 'get', side_effect=error) as get:
            with self.assertRaises(OSError) as caught:
                manager.verify_execution(a.LEASE+'.service', a.recovery_argv())
        self.assertIs(caught.exception, error)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(a.failure_fields(error, 'stage')['reason'], 'caught_exception')

    def test_logger_failure_does_not_change_original_exit_or_guard(self):
        original = a.Refused('native_busy', 'Native.idle')
        with patch.object(a, 'production', side_effect=original), \
                patch.object(a, 'retain_failure', side_effect=OSError('SYNTHETIC_LOG_SECRET')), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(a.main(['stage']), 2)
        record = json.loads(output.getvalue().splitlines()[1])
        self.assertEqual(record['reason'], 'native_busy')
        self.assertNotIn('SYNTHETIC_LOG_SECRET', output.getvalue())
        self.assertEqual(str(original), 'native_busy')


class DiagnosticRetention(unittest.TestCase):
    """Real temporary disk, with root identity/ancestry as the controlled OS boundary."""
    def setUp(self):
        import types
        self.temp = tempfile.TemporaryDirectory(prefix='normal-diagnostic-')
        self.addCleanup(self.temp.cleanup)
        self.pkg = Path(self.temp.name)/'package'
        self.pkg.mkdir(mode=0o700)
        self.receipt = {'activate': a.sha(b'synthetic source'), 'release': a.sha(b'synthetic release'),
                        'archive': a.sha(b'synthetic archive')}
        for name, raw in (('activate.py', b'synthetic source'), ('release.json', b'synthetic release'),
                          ('normal.tar', b'synthetic archive'), ('receipt.json', a.encode(self.receipt))):
            (self.pkg/name).write_bytes(raw)
            (self.pkg/name).chmod(0o600)
        original_fstat, original_directory = os.fstat, a.directory_identity
        def root_fstat(fd):
            info = original_fstat(fd)
            attrs = {k: getattr(info, k) for k in dir(info) if k.startswith('st_')}
            attrs.update(st_uid=0, st_gid=0)
            return types.SimpleNamespace(**attrs)
        def root_directory(path):
            ident = original_directory(path)
            return ident[:2]+[0, 0]+ident[4:]
        for patcher in (patch.object(a, 'PKG', self.pkg), patch.object(a, 'HERE', self.pkg),
                        patch.object(a.os, 'geteuid', return_value=0),
                        patch.object(a, 'protected_parents'), patch.object(a, 'directory_identity', side_effect=root_directory),
                        patch.object(a.os, 'fstat', side_effect=root_fstat),
                        patch.object(a, '_DIAGNOSTIC_TRUST', None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = 10_000_000_000
        self.record = {'schema': 1, 'reason': 'execution_contract', 'site': 'execution.Environment',
                       'phase': 'execution', 'operation': 'stage',
                       'boot': '11111111-2222-4333-8444-555555555555', 'invocation': '1'*32,
                       'started_ns': self.now-1_000_000_000, 'failed_ns': self.now,
                       'source_sha256': self.receipt['activate']}
        a.trust_diagnostics(self.receipt)
        self.assertIsNotNone(a._DIAGNOSTIC_TRUST)

    def parse(self, record=None, **changes):
        args = dict(boot=self.record['boot'], invocation=self.record['invocation'], operation='stage',
                    source_sha256=self.receipt['activate'], earliest_ns=self.record['started_ns'], now_ns=self.now)
        args.update(changes)
        return a.parse_failure(a.encode(self.record if record is None else record), **args)

    def retain(self):
        with patch.object(a.time, 'monotonic_ns', return_value=self.now):
            return a.retain_failure(self.record)

    def test_private_exclusive_bounded_record_and_no_overwrite(self):
        self.assertTrue(self.retain())
        path = self.pkg/'failure.json'
        info = path.lstat()
        self.assertEqual(info.st_mode & 0o777, 0o600)
        self.assertEqual(info.st_nlink, 1)
        self.assertLessEqual(info.st_size, 2048)
        before = path.read_bytes()
        self.record['reason'] = 'native_busy'
        self.assertFalse(self.retain())
        self.assertEqual(path.read_bytes(), before)

    def test_unverified_package_has_stdout_only_and_no_files(self):
        a._DIAGNOSTIC_TRUST = None
        self.assertFalse(self.retain())
        self.assertFalse((self.pkg/'failure.json').exists())
        with patch.object(a, 'diagnostic_boot', side_effect=AssertionError('kernel read')), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            a.report_failure(a.Refused('native_busy', 'Native.idle'), 'stage', a.diagnostic_identity())
        self.assertEqual(json.loads(output.getvalue())['reason'], 'native_busy')
        self.assertFalse((self.pkg/'failure.json').exists())

    def test_changed_source_receipt_and_directory_mode_refuse_writes(self):
        for path in (self.pkg/'activate.py', self.pkg/'release.json', self.pkg/'normal.tar', self.pkg/'receipt.json'):
            original = path.read_bytes()
            path.write_bytes(original+b'foreign')
            self.assertFalse(self.retain())
            self.assertFalse((self.pkg/'failure.json').exists())
            path.write_bytes(original)
            a.trust_diagnostics(self.receipt)
        self.pkg.chmod(0o755)
        self.assertFalse(self.retain())
        self.assertFalse((self.pkg/'failure.json').exists())

    def test_same_bytes_foreign_inode_source_is_refused(self):
        source = self.pkg/'activate.py'
        original = self.pkg/'saved-source'
        source.rename(original)
        source.write_bytes(original.read_bytes())
        source.chmod(0o600)
        self.assertFalse(self.retain())
        self.assertFalse((self.pkg/'failure.json').exists())

    def test_wrong_package_file_mode_owner_and_hardlink_refused(self):
        path = self.pkg/'activate.py'
        path.chmod(0o644)
        self.assertIsNone(a.diagnostic_package(self.receipt))
        path.chmod(0o600)
        os.link(path, self.pkg/'extra-link')
        with self.assertRaises(a.Refused):
            a.diagnostic_package(self.receipt)
        (self.pkg/'extra-link').unlink()
        original = a.snapshot
        def foreign_owner(path):
            raw, info = original(path)
            info.st_uid = 12345
            return raw, info
        with patch.object(a, 'snapshot', side_effect=foreign_owner):
            self.assertIsNone(a.diagnostic_package(self.receipt))

    def test_symlink_or_hardlink_output_not_followed_or_overwritten(self):
        target = self.pkg/'synthetic-sentinel'
        target.write_bytes(b'preserved')
        path = self.pkg/'failure.json'
        path.symlink_to(target)
        self.assertFalse(self.retain())
        self.assertEqual(target.read_bytes(), b'preserved')
        path.unlink()
        os.link(target, path)
        self.assertFalse(self.retain())
        self.assertEqual(target.read_bytes(), b'preserved')

    def test_record_foreign_identity_or_schema_refused_before_creation(self):
        for key, bad in (('source_sha256', 'f'*64), ('schema', 2), ('site', 'synthetic_secret'),
                         ('phase', 'synthetic_secret'), ('reason', 'synthetic_secret'),
                         ('boot', 'foreign'), ('invocation', 'foreign'), ('failed_ns', self.now+1)):
            with self.subTest(key=key):
                original = self.record[key]
                self.record[key] = bad
                self.assertFalse(self.retain())
                self.assertFalse((self.pkg/'failure.json').exists())
                self.record[key] = original

    def test_parser_rejects_foreign_stale_future_and_malformed_records(self):
        self.assertEqual(self.parse(), self.record)
        for changes in ({'boot': '99999999-2222-4333-8444-555555555555'}, {'invocation': '2'*32},
                        {'operation': 'recover'}, {'source_sha256': 'f'*64},
                        {'now_ns': self.now+301_000_000_000}, {'earliest_ns': self.now},
                        {'now_ns': self.now-1}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.parse(**changes))
        for key, bad in (('schema', True), ('started_ns', True), ('failed_ns', 'secret'),
                         ('reason', 'secret'), ('site', 'secret'), ('phase', 'secret'), ('extra', 'secret')):
            altered = dict(self.record, **{key: bad})
            self.assertIsNone(self.parse(altered))
        altered = dict(self.record, started_ns=1, failed_ns=121_000_000_001)
        self.assertIsNone(self.parse(altered, earliest_ns=1, now_ns=altered['failed_ns']))
        args = dict(boot=self.record['boot'], invocation=self.record['invocation'], operation='stage',
                    source_sha256=self.receipt['activate'], earliest_ns=1, now_ns=self.now)
        for raw in (b'{}', b'[]', b'x'*2049, b'{"schema":1,"schema":1}', b'['*1020+b']'*1020, b'\xff'):
            self.assertIsNone(a.parse_failure(raw, **args))

    def test_disk_error_keeps_original_failure_and_does_not_recover(self):
        with patch.object(a.os, 'open', side_effect=OSError('SYNTHETIC_DISK_SECRET')):
            self.assertFalse(self.retain())
        with patch.object(a, 'retain_failure', side_effect=OSError('SYNTHETIC_DISK_SECRET')), \
                patch.object(a, 'diagnostic_boot', return_value=self.record['boot']), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            a.report_failure(a.Refused('native_busy', 'Native.idle'), 'stage', a.diagnostic_identity())
        self.assertNotIn('SYNTHETIC_DISK_SECRET', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['reason'], 'native_busy')
        self.assertFalse((self.pkg/'journal').exists())

    def test_observer_keeps_exact_record_after_simulated_service_collection(self):
        self.assertTrue(self.retain())
        unit_objects = {'synthetic-stage.service': {'active': 'failed', 'exit': 2}}
        captured = self.parse(json.loads((self.pkg/'failure.json').read_bytes()))
        self.assertIsNotNone(captured)
        unit_objects.clear()  # Manager collection removes the service object.
        self.assertEqual(captured, self.record)
        self.assertEqual(a.encode(captured), (self.pkg/'failure.json').read_bytes())
        self.assertEqual(self.parse(), captured)

    def test_unavailable_logger_trust_never_masks_startup_failure(self):
        a._DIAGNOSTIC_TRUST = None
        with patch.object(a, 'diagnostic_package', side_effect=OSError('SYNTHETIC_SECRET')):
            a.trust_diagnostics(self.receipt)
        self.assertIsNone(a._DIAGNOSTIC_TRUST)
        self.assertFalse(self.retain())


if __name__ == '__main__':
    unittest.main()
