import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


helper = load('settings_helper', 'backup-controls-helper.py')
ui = load('settings_ui', 'backup-controls.py')


class ControlsTests(unittest.TestCase):
    def test_invalid_email_does_not_change_backup_policy(self):
        with mock.patch.object(helper, 'turn_off') as off:
            with self.assertRaises(ValueError):
                helper.account({}, {}, {}, 'not an email; command')
            off.assert_not_called()

    def test_existing_account_reuses_destination_without_creating_remote_or_copying_history(self):
        record = {'state': 'verified', 'principal': 'test-principal', 'account': 'owner@example.com',
                  'destination': 'CloudStickDrive_test:CloudStick-Lite'}
        desktop = {'type': 'drive', 'scope': 'drive', 'token': 'fake'}
        library = {'EXPECTED_EMAIL': '', 'DESKTOP': Path('/synthetic'),
                   'protected': mock.Mock(return_value=(b'fake', None)),
                   'sections': mock.Mock(return_value={'DesktopDrive': desktop}),
                   'identity': mock.Mock(return_value='test-principal')}
        cfg = {'enabled': False, 'destination': record['destination']}
        env = {'call': mock.Mock()}
        with mock.patch.object(helper, 'turn_off', return_value=cfg), \
             mock.patch.object(helper, 'desktop_identity', return_value={
                 'permissionId': 'test-principal', 'emailAddress': 'owner@example.com'}), \
             mock.patch.object(helper, 'verify_record') as verify, \
             mock.patch.object(helper, 'publish') as publish:
            result = helper.account(library, env, {'accounts': {'test-principal': record}}, 'owner@example.com')
        self.assertEqual(result['result'], 'account_selected')
        verify.assert_called_once_with(library, env, record)
        publish.assert_called_once_with(library, env, cfg, record['destination'])
        env['call'].assert_not_called()

    def test_wrong_account_proof_prevents_folder_acceptance(self):
        library = {'EXPECTED_EMAIL': '', 'identity': mock.Mock(return_value='wrong-principal'),
                   'folder': mock.Mock()}
        env = {'call': mock.Mock(return_value={'type': 'drive', 'scope': 'drive', 'token': 'fake'})}
        record = {'account': 'owner@example.com', 'principal': 'right-principal',
                  'destination': 'CloudStickDrive_test:CloudStick-Lite', 'folder_id': 'target'}
        with self.assertRaises(ValueError):
            helper.verify_record(library, env, record)
        library['folder'].assert_not_called()

    def test_ambiguous_registry_destination_refuses(self):
        record = {'destination': 'Drive:CloudStick-Lite', 'state': 'verified'}
        with self.assertRaises(ValueError):
            helper.current_record(record, {'accounts': {'one': record, 'two': record}})

    def test_on_waiting_for_scheduler_is_distinct_from_paused(self):
        value = {'enabled': True, 'account': 'owner@example.com', 'folder': 'CloudStick-Lite',
                 'outcome': 'off', 'updated_at': ''}
        self.assertIn('Waiting for the next scheduled backup', ui.summary(value))
        value['enabled'] = False
        self.assertIn('Automatic backup is paused', ui.summary(value))

    def test_publication_contention_explains_the_automatic_retry(self):
        value = {'enabled': True, 'account': 'owner@example.com', 'folder': 'CloudStick-Lite',
                 'outcome': 'blocked', 'reason': 'export_busy', 'updated_at': ''}
        self.assertIn('Backup will retry', ui.summary(value))
        self.assertNotIn('needs attention', ui.summary(value))

    def test_cancelled_native_auth_does_not_report_success(self):
        result = mock.Mock(returncode=126, stdout='')
        with mock.patch.object(ui.subprocess, 'run', return_value=result), \
             mock.patch.object(ui, 'message') as message:
            self.assertIsNone(ui.control('on'))
            message.assert_not_called()

    def test_declining_reconnect_never_starts_terminal(self):
        entry = mock.Mock(returncode=0, stdout='new@example.com\n')
        approve = mock.Mock(returncode=0)
        decline = mock.Mock(returncode=1)
        with mock.patch.object(ui, 'dialog', side_effect=[entry, approve, decline]), \
             mock.patch.object(ui, 'control', side_effect=[{'result': 'off'}, {'result': 'login_required'}]), \
             mock.patch.object(ui.subprocess, 'run', return_value=mock.Mock(returncode=0)), \
             mock.patch.object(ui.subprocess, 'Popen') as launch:
            ui.choose_account('owner@example.com')
        launch.assert_not_called()

    def test_opening_browser_closes_controls_to_avoid_two_graphical_apps(self):
        status = {'enabled': True, 'account': 'owner@example.com', 'folder': 'CloudStick-Lite',
                  'outcome': 'up_to_date', 'updated_at': ''}
        with mock.patch.object(ui.os, 'geteuid', return_value=1000), \
             mock.patch.object(ui, 'control', return_value=status) as control, \
             mock.patch.object(ui, 'dialog', return_value=mock.Mock(returncode=0, stdout='Open Rclone Browser\n')), \
             mock.patch.object(ui.subprocess, 'Popen') as launch:
            self.assertEqual(ui.main(), 0)
        self.assertEqual(control.call_count, 1)
        launch.assert_called_once_with(['/usr/bin/rclone-browser'], start_new_session=True)

    def test_native_folder_redirect_refuses_even_when_google_root_folder_exists(self):
        library = {'EXPECTED_EMAIL': '', 'identity': mock.Mock(return_value='right-principal'),
                   'folder': mock.Mock(return_value='expected-folder')}
        env = {'call': mock.Mock(side_effect=[{}, {'type': 'drive', 'scope': 'drive', 'token': 'fake'},
                                             {'item': {'IsDir': True, 'ID': 'different-folder'}}])}
        record = {'account': 'owner@example.com', 'principal': 'right-principal',
                  'destination': 'CloudStickDrive_test:CloudStick-Lite', 'folder_id': 'expected-folder'}
        with self.assertRaises(ValueError):
            helper.verify_record(library, env, record)

    def test_previous_accounts_success_is_hidden_after_selection(self):
        old = {'outcome': 'up_to_date', 'updated_at': '2026-11-29T10:00:00Z'}
        record = {'selected_at': 1795950001.0}
        # Use a timestamp derived from the status, then select an account later.
        import datetime
        record['selected_at'] = datetime.datetime.fromisoformat('2026-11-29T10:00:01+00:00').timestamp()
        self.assertEqual(helper.status_for_record(old, record)['outcome'], 'waiting')
        fresh = dict(old, updated_at='2026-11-29T10:00:02Z')
        self.assertEqual(helper.status_for_record(fresh, record)['outcome'], 'waiting')

    def test_registry_seed_matches_actual_completed_recovery_proof(self):
        proof = {'schema': 1, 'principal': 'principal', 'folder_id': 'folder',
                 'destination': 'CloudStickDrive2026:CloudStick-Lite', 'account': 'owner@example.com',
                 'original_index_sha256': '0' * 64}
        library = {'protected': mock.Mock(return_value=(json.dumps(proof).encode(), None))}
        registry = mock.Mock()
        registry.exists.return_value = False
        initial = mock.Mock()
        initial.stat.return_value.st_mtime = 100.0
        with mock.patch.object(helper, 'REGISTRY', registry), mock.patch.object(helper, 'INITIAL', initial), \
             mock.patch.object(helper, 'save_registry'):
            value = helper.registry(library)
        self.assertEqual(value['accounts']['principal']['account'], 'owner@example.com')
        self.assertEqual(value['accounts']['principal']['selected_at'], 100.0)

    def test_new_account_creates_one_target_and_retains_old_index(self):
        desktop = {'type': 'drive', 'scope': 'drive', 'token': 'fake'}
        cfg = {'enabled': False, 'destination': 'CloudStickDrive_old:CloudStick-Lite'}
        index = b'{"old-partition":{"saved-file":[1,2,3,4,5]}}'
        state = mock.Mock()
        state.__truediv__ = mock.Mock(return_value=mock.Mock())
        (state / 'controller.lock').stat.return_value.st_uid = 1234
        provider_reads = 0
        def protected(path, *args):
            nonlocal provider_reads
            if path == 'desktop':
                return b'desktop', None
            if path == 'provider':
                provider_reads += 1
                return (b'before' if provider_reads == 1 else b'after'), None
            if path == helper.CONFIG:
                return json.dumps(cfg).encode(), (0, 1234, 0o640)
            return index, None
        original = {'OldRemote': {'type': 'drive', 'token': 'old-fake'}}
        def sections(raw):
            if raw == b'desktop':
                return {'DesktopDrive': desktop}
            if raw == b'before':
                return original
            return dict(original, Candidate=desktop)
        def call(endpoint, parameters):
            if endpoint == 'config/get':
                return desktop
            if endpoint == 'operations/stat':
                return {'item': {'IsDir': True, 'ID': 'target-folder'}}
            return {}
        library = {'DESKTOP': 'desktop', 'PROVIDER': 'provider', 'protected': protected,
                   'sections': sections, 'stable': lambda value: value,
                   'drive_equivalent': lambda value: value,
                   'identity': mock.Mock(return_value='new-principal'),
                   'folder': mock.Mock(side_effect=[None, 'target-folder', 'target-folder']),
                   'write_private': mock.Mock(), 'json_bytes': lambda value: json.dumps(value).encode(),
                   'publish_commit': mock.Mock()}
        env = {'state': state, 'archive': Path('/synthetic-archive'), 'call': mock.Mock(side_effect=call)}
        records = {'schema': 1, 'accounts': {}}
        with mock.patch.object(helper, 'turn_off', return_value=cfg), \
             mock.patch.object(helper, 'desktop_identity', return_value={
                 'permissionId': 'new-principal', 'emailAddress': 'new@example.com'}), \
             mock.patch.object(helper, 'locked', return_value={'done': False}), \
             mock.patch.object(helper, 'save_registry'):
            result = helper.account(library, env, records, 'new@example.com')
        self.assertEqual(result['result'], 'account_selected')
        calls = env['call'].call_args_list
        self.assertEqual(sum(c.args[0] == 'config/create' for c in calls), 1)
        self.assertEqual(sum(c.args[0] == 'operations/mkdir' for c in calls), 1)
        self.assertFalse(any(c.args[0] in ('sync/copy', 'sync/sync', 'operations/delete') for c in calls))
        self.assertEqual(records['accounts']['new-principal']['state'], 'verified')
        self.assertTrue(library['publish_commit'].call_args.args[1]['enabled'])


class StatusEvidenceTests(unittest.TestCase):
    def value(self, outcome, **extra):
        return dict(enabled=True, account='owner@example.com', folder='CloudStick-Lite',
                    outcome=outcome, updated_at='', **extra)

    def test_cloud_success_cannot_confirm_local_bytes_or_writer_completion(self):
        status = {'outcome': 'verified', 'evidence': {
            'local_snapshot_integrity': 'verified', 'host_save_completion': 'confirmed'}}
        evidence = helper.status_evidence(status)
        self.assertEqual(evidence['cloud_verification'], 'account_binding_unconfirmed')
        self.assertEqual(evidence['local_snapshot_integrity'], 'not_observed_by_this_view')
        self.assertEqual(evidence['host_save_completion'], 'unknown')
        rendered = ui.summary(self.value('verified', evidence=status['evidence']))
        self.assertIn('unconfirmed for this account', rendered)
        self.assertIn('Local snapshot integrity: Not checked by this view', rendered)
        self.assertIn('Host save completion: Unknown', rendered)
        self.assertNotIn('completion: Confirmed', rendered)

    def test_up_to_date_is_not_a_new_verification(self):
        evidence = helper.status_evidence({'outcome': 'up_to_date'})
        self.assertEqual(evidence['cloud_verification'], 'account_binding_unconfirmed')
        rendered = ui.summary(self.value('up_to_date'))
        self.assertIn('unconfirmed for this account', rendered)
        self.assertNotIn('passed verification', rendered)

    def test_previous_account_success_cannot_become_current_evidence(self):
        import datetime
        status = helper.status_for_record(
            {'outcome': 'verified', 'updated_at': '2026-11-29T10:00:00Z'},
            {'selected_at': datetime.datetime.fromisoformat('2026-11-29T10:00:01+00:00').timestamp()})
        self.assertEqual(status['outcome'], 'waiting')
        self.assertEqual(helper.status_evidence(status)['cloud_verification'],
                         'not_confirmed_by_last_result')
        rendered = ui.summary(self.value(status['outcome']))
        self.assertNotIn('passed verification', rendered)
        self.assertIn('Host save completion: Unknown', rendered)

    def test_missing_unknown_or_malformed_outcomes_do_not_create_success(self):
        for outcome in (None, 'unknown', 'unexpected', ['verified']):
            with self.subTest(outcome=outcome):
                status = {} if outcome is None else {'outcome': outcome}
                self.assertEqual(helper.status_evidence(status)['cloud_verification'],
                                 'not_confirmed_by_last_result')
                rendered = ui.summary(self.value(outcome))
                self.assertNotIn('passed verification', rendered)
                self.assertIn('Host save completion: Unknown', rendered)

    def test_projection_and_render_do_not_collect_or_expose_more_data(self):
        private = 'PRIVATE_SYNTHETIC_DETAIL'
        value = self.value('blocked', reason=private, job_id=private, path=private)
        with (mock.patch.object(helper.subprocess, 'run', side_effect=AssertionError('no process')),
              mock.patch.object(helper, 'load', side_effect=AssertionError('no private library'))):
            evidence = helper.status_evidence(value)
            rendered = ui.summary(value)
        self.assertNotIn(private, json.dumps(evidence))
        self.assertNotIn(private, rendered)

    def test_status_reply_uses_selected_account_result_without_more_IO(self):
        import datetime
        record = {'account': 'owner@example.com', 'destination': 'Drive:CloudStick-Lite',
                  'state': 'verified', 'selected_at': datetime.datetime.fromisoformat(
                      '2026-11-29T10:00:01+00:00').timestamp()}
        for checked, expected in [('2026-11-29T10:00:00Z', 'not_confirmed_by_last_result'),
                                  ('2026-11-29T10:00:02Z', 'account_binding_unconfirmed')]:
            with self.subTest(checked=checked):
                env = {'cfg': {'enabled': True, 'destination': record['destination']},
                       'state': Path('/synthetic'), 'read': mock.Mock(return_value={
                           'outcome': 'verified', 'updated_at': checked})}
                with (mock.patch.object(helper.resource, 'setrlimit'),
                      mock.patch.object(helper, 'load', return_value=({}, env)),
                      mock.patch.object(helper, 'registry', return_value={'accounts': {'id': record}}),
                      mock.patch.object(helper.sys, 'argv', ['helper', 'status']),
                      mock.patch.object(helper.subprocess, 'run', side_effect=AssertionError('no process'))):
                    response = helper.main()
                self.assertEqual(response['evidence']['cloud_verification'], expected)
                self.assertEqual(response['evidence']['host_save_completion'], 'unknown')
                env['read'].assert_called_once_with(Path('/synthetic/last-status.json'))

    def test_review_late_prior_account_result_is_not_attributed_by_timestamp(self):
        import datetime
        record = {'selected_at': datetime.datetime.fromisoformat(
            '2026-11-29T10:00:01+00:00').timestamp(), 'destination': 'New:CloudStick-Lite'}
        late = {'outcome': 'verified', 'updated_at': '2026-11-29T10:00:02Z',
                'destination': 'Old:CloudStick-Lite'}
        filtered = helper.status_for_record(late, record)
        self.assertEqual(filtered['outcome'], 'waiting')
        self.assertEqual(filtered['reason'], 'account_binding_unconfirmed')
        # Arbitrary extra fields are not a qualified producer binding either.
        late['destination'] = record['destination']
        self.assertEqual(helper.status_for_record(late, record)['outcome'], 'waiting')

    def test_review_malformed_timestamp_returns_safe_status_through_helper(self):
        record = {'account': 'owner@example.com', 'destination': 'Drive:CloudStick-Lite',
                  'state': 'verified', 'selected_at': 1.0}
        for checked in (None, 123, 1.5, [], {}):
            with self.subTest(checked=checked):
                env = {'cfg': {'enabled': True, 'destination': record['destination']},
                       'state': Path('/synthetic'), 'read': mock.Mock(return_value={
                           'outcome': 'verified', 'updated_at': checked})}
                with (mock.patch.object(helper.resource, 'setrlimit'),
                      mock.patch.object(helper, 'load', return_value=({}, env)),
                      mock.patch.object(helper, 'registry', return_value={'accounts': {'id': record}}),
                      mock.patch.object(helper.sys, 'argv', ['helper', 'status']),
                      mock.patch.object(helper.subprocess, 'run', side_effect=AssertionError('no process'))):
                    response = helper.main()
                self.assertEqual(response['outcome'], 'waiting')
                self.assertEqual(response['evidence']['host_save_completion'], 'unknown')


if __name__ == '__main__':
    unittest.main()
