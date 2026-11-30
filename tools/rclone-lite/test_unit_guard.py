"""Manager load-path and effective security regression tests, no real systemctl."""

from pathlib import Path
from unittest.mock import patch
import unittest

import live_export
import unit_guard
from export_committed import ExportError
import test_live_export as bridge_tests


class UnitGuardTests(unittest.TestCase):
    def fixture(self):
        case = bridge_tests.LiveExportTests("test_generated_unit_preserves_custom_image_and_other_denials")
        case.setUp()
        self.addCleanup(case.doCleanups)
        base, dropin, command = case.unit_fixture()
        return case, base, dropin, command

    def test_unloaded_type_prefix_and_exact_overrides_in_any_manager_path_are_refused(self):
        case, _, dropin, _ = self.fixture()
        extra = case.root / "other-load-path"
        extra.mkdir(mode=0o755)
        show = unit_guard.show
        def metadata(unit, fields):
            if unit is None:
                return {"UnitPath": str(case.root) + " " + str(extra)}
            return show(unit, fields)
        with patch.object(unit_guard, "show", side_effect=metadata):
            for name in unit_guard.dropin_directories(unit_guard.UNIT):
                directory = extra / name
                directory.mkdir(mode=0o755)
                override = directory / "unloaded.conf"
                override.write_text("[Service]\nReadWritePaths=/unexpected\n")
                with self.subTest(directory=name), self.assertRaises(ExportError):
                    live_export.prepare_unit()
                self.assertFalse(dropin.exists())
                override.unlink()
                directory.rmdir()

    def test_aliases_and_alternate_fragments_are_refused(self):
        case, base, _, command = self.fixture()
        alias = case.root / "other-name.service"
        alias.symlink_to(base)
        with self.assertRaises(ExportError):
            live_export.prepare_unit()
        alias.unlink()
        command.return_value.stdout = command.return_value.stdout.replace(
            "Names=cloudstick-lite-export.service", "Names=cloudstick-lite-export.service other-name.service")
        with self.assertRaises(ExportError):
            live_export.prepare_unit()
        self.assertIn("foo-bar@.service.d", unit_guard.dropin_directories("foo-bar@one.service"))
        self.assertIn("foo-.service.d", unit_guard.dropin_directories("foo-bar@one.service"))

    def test_alternate_fragment_in_lower_priority_path_is_not_silently_ignored(self):
        case, _, _, _ = self.fixture()
        extra = case.root / "alternate-path"
        extra.mkdir(mode=0o755)
        (extra / unit_guard.UNIT).write_text("[Service]\nExecStart=/bin/false\n")
        show = unit_guard.show
        with patch.object(unit_guard, "show", side_effect=lambda unit, fields:
                          {"UnitPath": str(case.root) + " " + str(extra)} if unit is None else show(unit, fields)):
            with self.assertRaises(ExportError):
                live_export.prepare_unit()

    def test_post_reload_verification_rechecks_unloaded_changes_before_effective_security(self):
        case, _, dropin, command = self.fixture()
        live_export.prepare_unit()
        command.return_value.stdout = command.return_value.stdout.replace("DropInPaths=", "DropInPaths=" + str(dropin))
        with patch.object(unit_guard, "effective") as effective, patch.object(live_export, "verify_readers"):
            live_export.verify_unit()
            effective.assert_called_once()
            effective.reset_mock()
            directory = case.root / "service.d"
            directory.mkdir(mode=0o755)
            (directory / "later.conf").write_text("[Service]\nNoNewPrivileges=no\n")
            with self.assertRaises(ExportError):
                live_export.verify_unit()
            effective.assert_not_called()

    def effective_fixture(self):
        return {"NoNewPrivileges": "yes", "PrivateNetwork": "yes", "PrivateDevices": "yes",
                 "PrivateTmp": "yes", "ProtectSystem": "strict", "ProtectHome": "yes",
                 "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes", "ProtectControlGroups": "yes",
                 "CapabilityBoundingSet": "", "AmbientCapabilities": "", "Group": "cloudstick-lite",
                 "KillMode": "control-group", "BindPaths": "", "User": "", "ExecStartPre": "", "ExecStartPost": "",
                 "ExecStart": "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I -S /opt/cloudstick-lite/live_launcher.py ; ignore_errors=no ; }",
                 "InaccessiblePaths": "/synthetic-private", "ReadWritePaths": " ".join((
                     "/var/lib/cloudstick-lite/published", "/var/lib/cloudstick-lite/locks/export.lock")),
                 "ReadOnlyPaths": "/etc/cloudstick-lite/live-export.json /tmp /var/tmp /var/lib/cloudstick-lite/staging", "OpenFile": "/var:host-var:read-only",
                 "TemporaryFileSystem": "/var/cloudstick:ro", "BindReadOnlyPaths": " ".join((
                     "/var/cloudstick/state.db:/var/cloudstick/state.db:rbind",
                     "-/var/cloudstick/state.db-wal:/var/cloudstick/state.db-wal:rbind",
                     "-/var/cloudstick/state.db-shm:/var/cloudstick/state.db-shm:rbind",
                     "/var/cloudstick/versions:/var/cloudstick/versions:rbind"))}
    def test_effective_command_caps_and_mount_guards_are_required(self):
        value = self.effective_fixture()
        with patch.object(unit_guard, "show", return_value=value):
            unit_guard.effective(["/synthetic-private"])
        for key, bad in (("CapabilityBoundingSet", "cap_sys_admin"), ("PrivateNetwork", "no"),
                         ("BindReadOnlyPaths", value["BindReadOnlyPaths"].replace(":/var/cloudstick/state.db:rbind", ":/tmp/catalog:rbind")),
                         ("ReadWritePaths", "/var/cloudstick"), ("OpenFile", "/:host-var:read-only"),
                         ("ExecStart", "{ path=/bin/false ; argv[]=/usr/bin/python3 -I -S /opt/cloudstick-lite/live_launcher.py ; ignore_errors=no ; }")):
            with self.subTest(key=key), patch.object(unit_guard, "show", return_value=dict(value, **{key: bad})):
                with self.assertRaises(ExportError):
                    unit_guard.effective(["/synthetic-private"])

    def test_normal_effective_contract_exact_sets_command_and_mode(self):
        value = self.effective_fixture()
        template = Path(__file__).with_name('normal-source.conf.in').read_text()
        for directive in ('ReadWritePaths', 'ReadOnlyPaths', 'BindReadOnlyPaths'):
            tokens = []
            for line in template.splitlines():
                if line.startswith(directive + '='):
                    content = line.split('=', 1)[1].split()
                    if not content:
                        tokens = []
                    else:
                        tokens.extend(content)
            if directive == 'BindReadOnlyPaths':
                tokens = [f"{p}:{p.lstrip('-')}:rbind" for p in tokens]
            value[directive] = ' '.join(tokens)
        value['ExecStart'] = value['ExecStart'].replace('live_launcher.py', 'normal_source_launcher.py')
        value.update(LimitAS='100663296', MemoryMax='100663296', LimitCPU='15',
                     LimitNOFILE='1024', LimitCORE='0', TasksMax='4')
        with patch.object(unit_guard, 'show', return_value=value):
            unit_guard.effective(['/synthetic-private'], normal_source=True)
            with self.assertRaises(ExportError): unit_guard.effective(['/synthetic-private'])
        with patch.object(unit_guard, 'show', return_value=self.effective_fixture()):
            with self.assertRaises(ExportError):
                unit_guard.effective(['/synthetic-private'], normal_source=True)
        for key in ('ReadWritePaths', 'ReadOnlyPaths', 'BindReadOnlyPaths', 'InaccessiblePaths'):
            for token in value[key].split():
                bad = dict(value, **{key: ' '.join(p for p in value[key].split() if p != token)})
                with self.subTest(key=key, missing=token), patch.object(unit_guard, 'show', return_value=bad):
                    with self.assertRaises(ExportError):
                        unit_guard.effective(['/synthetic-private'], normal_source=True)
            with self.subTest(key=key, added=True), patch.object(unit_guard, 'show', return_value=dict(
                    value, **{key: value[key] + ' /unexpected'})):
                with self.assertRaises(ExportError):
                    unit_guard.effective(['/synthetic-private'], normal_source=True)
        for key in ('LimitAS', 'MemoryMax', 'LimitCPU', 'LimitNOFILE', 'LimitCORE', 'TasksMax',
                    'PrivateNetwork', 'BindPaths', 'OpenFile', 'TemporaryFileSystem', 'ExecStart'):
            with self.subTest(key=key), patch.object(unit_guard, 'show', return_value=dict(value, **{key: 'bad'})):
                with self.assertRaises(ExportError):
                    unit_guard.effective(['/synthetic-private'], normal_source=True)

    def test_verify_unit_propagates_mode_to_effective_checker(self):
        with patch.object(live_export, 'unit_definition', return_value='InaccessiblePaths=/synthetic-private'), \
                patch.object(unit_guard, 'inspect'), patch.object(unit_guard, 'effective') as effective, \
                patch.object(live_export, 'verify_readers'):
            live_export.verify_unit(normal_source=True)
            effective.assert_called_once_with(['/synthetic-private'], normal_source=True)


if __name__ == "__main__":
    unittest.main()
