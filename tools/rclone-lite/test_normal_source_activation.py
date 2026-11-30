"""Offline activation contracts; no installed unit, live pin or configuration reads."""
from contextlib import ExitStack, nullcontext
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import backup
import live_export
import live_launcher
import normal_layout
import normal_source
import normal_source_launcher as launcher
import reader_view
import unit_guard
from export_committed import ExportError


class ReaderCurrentContract(unittest.TestCase):
    """Real guard chain with synthetic installed files and manager metadata only."""

    ATTEMPTS = '/var/lib/cloudstick-lite/control/attempts'
    CURRENT_LINE = 'BindReadOnlyPaths=' + ATTEMPTS + '\n'

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        source = Path(__file__).parent
        self.drops = {}
        for unit in (unit_guard.UNIT, *reader_view.READERS):
            base = self.root / unit
            base.write_text((source / 'systemd' / unit).read_text().replace(
                'ProtectHome=yes\n', 'ProtectHome=yes\nInaccessiblePaths=-/synthetic.img\n'))
            drop = self.root / (unit + '.d') / (
                'live-export.conf' if unit == unit_guard.UNIT else reader_view.READER_DROP)
            drop.parent.mkdir()
            self.drops[unit] = drop
        for name in ('live-export.conf.in', 'normal-source.conf.in'):
            (self.root / name).write_bytes((source / name).read_bytes())
        self.stack.enter_context(patch.object(live_export, 'BASE_UNIT', self.root / unit_guard.UNIT))
        self.stack.enter_context(patch.object(live_export, 'UNIT_DROPIN', self.drops[unit_guard.UNIT]))
        self.stack.enter_context(patch.object(live_export, 'UNIT_TEMPLATE', self.root / 'live-export.conf.in'))
        # Emulate trusted root-file access, retaining actual hashes and strict
        # manager load-path/drop-in inspection over these temporary files.
        self.stack.enter_context(patch.object(live_export, 'root_file', side_effect=lambda p, mode: p.read_bytes()))
        self.stack.enter_context(patch.object(live_export, 'private_parent',
                                             side_effect=lambda p: os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)))
        self.stack.enter_context(patch.object(unit_guard, 'show', side_effect=self.show))
        self.stack.enter_context(patch.object(unit_guard.subprocess, 'run',
                                             side_effect=AssertionError('no real systemctl permitted')))
        self.overrides = {}
        self.install(normal=True)

    def install(self, *, normal):
        self.drops[unit_guard.UNIT].write_text(live_export.unit_definition(normal_source=normal))
        for unit in reader_view.READERS:
            self.drops[unit].write_text(reader_view.VIEW + (
                self.CURRENT_LINE if normal and unit == reader_view.READERS[0] else ''))

    def show(self, unit, fields):
        if unit is None:
            return {'UnitPath': str(self.root)}
        drop = self.drops[unit]
        if 'Id' in fields:
            return dict(Id=unit, Names=unit, Following='', SourcePath='',
                        FragmentPath=str(self.root / unit), DropInPaths=str(drop), ActiveState='inactive')
        value = dict(User='', AmbientCapabilities='', BindPaths='', ReadOnlyPaths='',
                     BindReadOnlyPaths='', ExecStartPre='', ExecStartPost='', NeedDaemonReload='no',
                     KillMode='control-group')
        lists = {'ReadWritePaths', 'ReadOnlyPaths', 'InaccessiblePaths', 'BindReadOnlyPaths'}
        for text in ((self.root / unit).read_text(), drop.read_text()):
            for line in text.splitlines():
                if '=' not in line or line.startswith('#'):
                    continue
                key, content = line.split('=', 1)
                value[key] = (' '.join(filter(None, (value.get(key, ''), content)))
                              if key in lists and content else content)
        value['BindReadOnlyPaths'] = ' '.join(
            f'{p}:{p.lstrip("-")}:rbind' for p in value['BindReadOnlyPaths'].split())
        command = value['ExecStart']
        value['ExecStart'] = '{ path=/usr/bin/python3 ; argv[]=' + command + ' ; ignore_errors=no ; }'
        for key in ('LimitAS', 'MemoryMax'):
            if value.get(key) == '96M':
                value[key] = '100663296'
        value.update(self.overrides.get(unit, {}))
        return value

    def test_normal_existing_dropin_and_effective_mounts_pass_actual_guard_chain(self):
        live_export.verify_unit(normal_source=True)
        units = live_export.reader_units(normal_source=True)
        self.assertEqual([row[0] for row in units], list(reader_view.READERS))
        gui, backup_unit = reader_view.READERS
        self.assertEqual(self.drops[gui].read_text(), reader_view.VIEW + self.CURRENT_LINE)
        self.assertEqual(self.drops[backup_unit].read_text(), reader_view.VIEW)
        backup_mounts = self.show(backup_unit, ())
        self.assertNotIn(self.ATTEMPTS, backup_mounts['BindReadOnlyPaths'])
        self.assertIn('/var/lib/cloudstick-lite/control', backup_mounts['ReadWritePaths'].split())
        exporter_mounts = self.show(unit_guard.UNIT, ())
        self.assertNotIn(self.ATTEMPTS, exporter_mounts['BindReadOnlyPaths'])
        self.assertIn('/var/lib/cloudstick-lite/control', exporter_mounts['InaccessiblePaths'].split())

    def test_legacy_default_stays_history_only_and_modes_cannot_be_mixed(self):
        with self.assertRaises(ExportError):
            live_export.verify_unit()
        self.install(normal=False)
        live_export.verify_unit()
        live_export.verify_unit(normal_source=False)
        live_export.reader_units()
        live_export.verify_readers()
        with self.assertRaises(ExportError):
            live_export.verify_unit(normal_source=True)
        # Normal exporter with the old History-only readers reproduces the
        # missing Current contract, rather than failing at the exporter first.
        self.drops[unit_guard.UNIT].write_text(live_export.unit_definition(normal_source=True))
        with self.assertRaises(ExportError):
            live_export.verify_unit(normal_source=True)
        # Even with a legacy exporter, Current must remain opt-in for readers.
        self.drops[unit_guard.UNIT].write_text(live_export.unit_definition())
        self.drops[reader_view.READERS[0]].write_text(reader_view.VIEW + self.CURRENT_LINE)
        with self.assertRaises(ExportError):
            live_export.verify_unit()

    def test_normal_generated_dropin_rejects_missing_wrong_extra_and_writable_binds(self):
        gui, backup_unit = reader_view.READERS
        good = reader_view.VIEW + self.CURRENT_LINE
        for bad in (reader_view.VIEW,
                    good.replace(self.ATTEMPTS, self.ATTEMPTS + '-other'),
                    good + 'BindReadOnlyPaths=/unexpected\n',
                    good.replace(self.CURRENT_LINE, 'BindPaths=' + self.ATTEMPTS + '\n'),
                    good + 'ReadWritePaths=' + self.ATTEMPTS + '\n'):
            with self.subTest(dropin=bad):
                self.drops[gui].write_text(bad)
                with self.assertRaises(ExportError):
                    live_export.verify_unit(normal_source=True)
        self.drops[gui].write_text(good)
        self.drops[backup_unit].write_text(good)
        with self.assertRaises(ExportError):
            live_export.verify_unit(normal_source=True)

    def test_normal_effective_mounts_and_existing_security_guards_are_exact(self):
        gui = reader_view.READERS[0]
        value = self.show(gui, ())
        binds = value['BindReadOnlyPaths']
        for key, bad in (
                ('BindReadOnlyPaths', binds.split()[0]),
                ('BindReadOnlyPaths', binds.split()[1]),
                ('BindReadOnlyPaths', binds.replace(self.ATTEMPTS, self.ATTEMPTS + '-other')),
                ('BindReadOnlyPaths', binds.replace(':' + self.ATTEMPTS + ':', ':/alias:')),
                ('BindReadOnlyPaths', binds + ' /unexpected:/unexpected:rbind'),
                ('BindReadOnlyPaths', binds + ' ' + binds.split()[1]),
                ('BindPaths', f'{self.ATTEMPTS}:{self.ATTEMPTS}:rbind'),
                ('ReadWritePaths', value['ReadWritePaths'] + ' ' + self.ATTEMPTS),
                ('InaccessiblePaths', ''), ('ReadOnlyPaths', '/unexpected'),
                ('TemporaryFileSystem', ''), ('User', 'root'), ('Group', 'root'),
                ('CapabilityBoundingSet', 'cap_sys_admin'), ('NoNewPrivileges', 'no'),
                ('ProtectSystem', 'no'), ('NeedDaemonReload', 'yes')):
            with self.subTest(field=key, bad=bad):
                self.overrides[gui] = {key: bad}
                with self.assertRaises(ExportError):
                    live_export.verify_unit(normal_source=True)
        self.overrides.clear()
        self.overrides[reader_view.READERS[1]] = {'BindReadOnlyPaths': binds}
        with self.assertRaises(ExportError):
            live_export.verify_unit(normal_source=True)

    def test_arbitrary_loaded_or_unloaded_extra_dropins_remain_refused(self):
        for unit in reader_view.READERS:
            extra = self.drops[unit].with_name('current.conf')
            extra.write_text('[Service]\n' + self.CURRENT_LINE)
            with self.subTest(unit=unit, loaded=False), self.assertRaises(ExportError):
                live_export.verify_unit(normal_source=True)
            original = self.show
            def loaded(name, fields):
                value = original(name, fields)
                if name == unit and 'DropInPaths' in value:
                    value['DropInPaths'] += ' ' + str(extra)
                return value
            with patch.object(unit_guard, 'show', side_effect=loaded):
                with self.subTest(unit=unit, loaded=True), self.assertRaises(ExportError):
                    live_export.verify_unit(normal_source=True)
            extra.unlink()


class Activation(unittest.TestCase):
    def entry(self, *, compare_error=None, final_error=None):
        watch = Mock(fd=97)
        watch.check.side_effect = [None, final_error] if final_error else None
        selection = {'mode': 'production'}
        env = {'LISTEN_PID': '123', 'LISTEN_FDS': '1', 'LISTEN_FDNAMES': 'host-var'}
        with patch.dict(os.environ, env, clear=True), patch.object(os, 'getpid', return_value=123), \
                patch.object(launcher, 'open_fds', return_value={0,1,2,3}), \
                patch.object(launcher, 'invalidate') as invalidate, \
                patch.object(launcher, 'compare_sources', side_effect=compare_error) as compare, \
                patch.object(launcher, 'SourceWatch', return_value=watch), \
                patch.object(launcher.os, 'close') as close, \
                patch.object(Path, 'exists', return_value=False), \
                patch.object(launcher, 'readonly') as readonly, \
                patch.object(live_export, 'verify_unit') as unit, \
                patch.object(live_export, 'unit_definition', return_value='candidate unit'), \
                patch.object(live_launcher, 'self_check') as check, \
                patch.object(live_export, 'load', return_value=selection), \
                patch.object(live_export, 'export_batch', return_value={'failed':0}) as export, \
                patch.object(normal_source, 'prepare') as prepare:
            if compare_error or final_error:
                with self.assertRaises(ValueError): launcher.main()
                self.assertEqual(invalidate.call_count, 2)
                if compare_error: export.assert_not_called()
            else:
                result = launcher.main()
                self.assertEqual(result['current_view'], 'prepared')
                prepare.assert_called_once_with(selection, live_export.PUBLISHED, watch.check)
                check.assert_called_once_with('candidate unit', sources=launcher.SOURCES,
                                               writable=launcher.WRITABLE, extra_fds=(97,))
                self.assertEqual(invalidate.call_count, 1)
                readonly.assert_called_once_with(str(normal_source.CONFIG))
            compare.assert_called_once_with(3, launcher.SOURCES, launcher.OPTIONAL, launcher.DATABASES)
            close.assert_called_once_with(3)
            watch.close.assert_called_once()
            self.assertFalse(any(k.startswith('LISTEN_') for k in os.environ))

    def test_actual_root_export_caller_keeps_watch_through_projection(self):
        self.entry()

    def test_provenance_failure_invalidates_previous_view(self):
        self.entry(compare_error=ValueError('synthetic provenance refusal'))

    def test_postpublication_watch_failure_invalidates_successful_view(self):
        self.entry(final_error=ValueError('synthetic rotation'))

    def test_normal_unit_explicitly_adds_inventory_metadata_and_bounds(self):
        template = Path(__file__).with_name('normal-source.conf.in').read_bytes()
        with patch.object(live_export, 'checked_base', return_value='InaccessiblePaths=-/var/cloudstick -/synthetic.img\n'), \
                patch.object(live_export, 'root_file', return_value=template):
            unit = live_export.unit_definition(normal_source=True)
        self.assertIn('ExecStart=/usr/bin/python3 -I -S /opt/cloudstick-lite/normal_source_launcher.py', unit)
        for name in ('inventory.db', 'inventory.db-wal', 'inventory.db-shm', 'inventory.db-journal'):
            self.assertIn('/var/cloudstick/' + name, unit)
            self.assertIn(name, launcher.SOURCES)
        self.assertIn(str(normal_source.ROOT), unit)
        self.assertIn(str(normal_source.CONFIG), unit)
        self.assertIn('LimitAS=96M', unit)
        self.assertIn('LimitCPU=15', unit)
        self.assertIn('-/synthetic.img', unit)
        self.assertIn('/var/lib/cloudstick-lite/control', unit)
        self.assertNotIn(str(normal_source.ROOT), str(live_export.PUBLISHED))

    def test_optin_requires_full_reviewed_binding_even_when_backup_off(self):
        for options in ({}, {'enabled':True}, {'enabled':1}, {'enabled':False, 'folder_id':'x'},
                        {'enabled':True,'destination_identity':1,'folder_id':'r','files_id':'f','changes_id':'h'}):
            with self.subTest(options=options), self.assertRaises(backup.SafeError):
                backup.validate_config({'enabled':False, 'normal_layout': options})
        self.assertEqual(normal_layout.configuration({}), {'enabled':False})

    def test_preparation_requires_inventory_pin_and_invalidates_older_pointer(self):
        import catalog_endpoint
        from export_committed import ExportError
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pin = SimpleNamespace(stat=lambda **kw: SimpleNamespace(st_dev=7, st_ino=8))
            for identity, accepted, qualification in (([7,8], True, False), ([7,8], True, True), ([7,9], False, True)):
                parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                real_stat = os.fstat
                def info(fd):
                    return SimpleNamespace(st_uid=0, st_mode=0o40750) if fd == parent else real_stat(fd)
                with patch.object(normal_source, 'ROOT', root), patch.object(normal_source, 'INVENTORY', pin), \
                        patch.object(live_export, 'root_file', return_value=json.dumps(
                            {'enabled':True, 'inventory_identity':identity, 'qualification':qualification}).encode()), \
                        patch.object(live_export, 'private_parent', return_value=parent), \
                        patch.object(os, 'fstat', side_effect=info), \
                        patch.object(catalog_endpoint, 'databases', return_value=nullcontext(('inventory', 'catalog'))), \
                        patch.object(normal_source, 'projection', return_value={'synthetic':'complete'}) as project:
                    guard = Mock()
                    if accepted:
                        normal_source.prepare({'mode':'production'}, Path('/synthetic-published'), guard)
                        self.assertEqual(json.loads((root/'current.json').read_text()), {'synthetic':'complete'})
                        project.assert_called_once_with('inventory', 'catalog', {'mode':'production'},
                                                        Path('/synthetic-published'), guard,
                                                        inventory_identity=[7, 8],
                                                        **({'qualification': True} if qualification else {}))
                    else:
                        with self.assertRaises(ExportError):
                            normal_source.prepare({'mode':'production'}, Path('/synthetic-published'), guard)
                        self.assertEqual(json.loads((root/'current.json').read_text()), {'unavailable':True})
                        project.assert_not_called()
                self.assertEqual((root/'current.json').stat().st_mode & 0o777, 0o640)

    def test_root_qualification_config_is_closed_and_defaults_off(self):
        from export_committed import ExportError
        base = {'enabled': True, 'inventory_identity': [7, 8]}
        self.assertFalse(normal_source.configuration(base).get('qualification', False))
        for flag in (True, False):
            self.assertIs(normal_source.configuration(dict(base, qualification=flag))['qualification'], flag)
        for extra in ({'qualification': 1}, {'qualification': None}, {'qualification': 'true'},
                      {'qualification': []}, {'paths': []}, {'prefix': 'qualification/'},
                      {'qualification': True, 'files': list(normal_source.QUALIFICATION_FILES)},
                      {'enabled': 1}, {'inventory_identity': [True, 8]}):
            with self.subTest(extra=extra), self.assertRaises(ExportError):
                normal_source.configuration(dict(base, **extra))

    def test_read_view_converts_protected_parent_refusal_to_fixed_status(self):
        from export_committed import ExportError
        with patch.object(live_export, 'private_parent', side_effect=ExportError('synthetic')):
            with self.assertRaisesRegex(backup.SafeError, 'normal_source_unavailable'):
                normal_layout.read_view()


if __name__ == '__main__':
    unittest.main()
