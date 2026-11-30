"""Tests for the remote command agent's config parsing and command safety."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import remote_agent


class ConfigTests(unittest.TestCase):
    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", delete=False)
        f.write(text)
        f.close()
        return f.name

    def test_valid_config_derives_base(self):
        path = self.write(
            "[cloudstick]\n"
            "dashboard_url = https://example.lovable.app/api/public/device/report\n"
            "device_key = csk_" + "a" * 48 + "\n"
        )
        base, key = remote_agent.configuration(path)
        self.assertEqual(base, "https://example.lovable.app/api/public/device")
        self.assertTrue(key.startswith("csk_"))

    def test_rejects_bad_key(self):
        path = self.write(
            "dashboard_url = https://example.lovable.app/api/public/device/report\n"
            "device_key = not-a-key\n"
        )
        with self.assertRaises(ValueError):
            remote_agent.configuration(path)

    def test_rejects_non_https(self):
        path = self.write(
            "dashboard_url = http://example.lovable.app/api/public/device/report\n"
            "device_key = csk_" + "a" * 48 + "\n"
        )
        with self.assertRaises(ValueError):
            remote_agent.configuration(path)


class CommandTests(unittest.TestCase):
    def test_transition_confirmation_is_only_true_for_a_boolean_true(self):
        for command, target in (('desktop_enter', 'desktop'), ('desktop_exit', 'cloudstick')):
            for value in (True, 'true', 1, None):
                with self.subTest(command=command, value=value), patch('desktop_mode.DesktopMode') as manager:
                    manager.return_value.transition.return_value = {'mode': 'unknown'}
                    body = {'command': command}
                    if value is not None: body['disconnectedConfirmed'] = value
                    self.assertTrue(remote_agent.run(body)[0])
                    manager.return_value.transition.assert_called_once_with(target, operator_confirmed_disconnected=value is True)
    def test_mixed_desktop_batch_is_refused_before_any_action(self):
        with patch.object(remote_agent.subprocess, 'run') as runner, patch.object(remote_agent.subprocess, 'Popen') as popen:
            for name in ('desktop_enter', 'desktop_exit', 'reboot', 'sync_now'):
                ok, _ = remote_agent.run({'command': name, '_desktop_batch_conflict': True})
                self.assertFalse(ok)
            runner.assert_not_called(); popen.assert_not_called()
    def test_maintenance_blocks_commands_that_could_restart_backup_or_usb(self):
        with patch('desktop_mode.paused', return_value=True), patch.object(remote_agent.subprocess, 'run') as runner:
            for name in ('sync_now', 'restart_service', 'update', 'reboot', 'shutdown'):
                ok, message = remote_agent.run({'command': name})
                self.assertFalse(ok)
                self.assertIn('maintenance', message)
            runner.assert_not_called()

    def test_status_remains_available_during_recovery(self):
        with patch('desktop_mode.paused', return_value=True), patch('desktop_mode.DesktopMode') as manager:
            manager.return_value.status.return_value = {'mode': 'unknown', 'paused': True}
            ok, message = remote_agent.run({'command': 'desktop_status'})
            self.assertTrue(ok)
            self.assertEqual(__import__('json').loads(message)['mode'], 'unknown')

    def test_successful_post_is_not_retried_when_local_acknowledgement_fails(self):
        api=Mock();ack=Mock(side_effect=OSError('local disk full'))
        with self.assertRaises(OSError):remote_agent.deliver_results(api,[{'id':'synthetic'}],ack,sleep=Mock())
        self.assertEqual(api.call_count,1);self.assertEqual(ack.call_count,1)

    def test_delivery_retries_post_before_acknowledgement(self):
        api=Mock(side_effect=[OSError(),None]);ack=Mock();sleep=Mock()
        remote_agent.deliver_results(api,[{'id':'synthetic'}],ack,sleep)
        self.assertEqual(api.call_count,2);self.assertEqual(ack.call_count,1);sleep.assert_called_once_with(10)
        api=Mock(side_effect=OSError());ack=Mock()
        with self.assertRaises(OSError):remote_agent.deliver_results(api,[{'id':'synthetic'}],ack,sleep=Mock())
        self.assertEqual(api.call_count,3);ack.assert_not_called()

    def test_every_result_is_reported_in_bounded_batches_without_truncation(self):
        results = [{'id': 'synthetic-' + str(i), 'ok': True, 'result': 'done'} for i in range(123)]
        api = Mock(); ack = Mock()
        remote_agent.deliver_results(api, results, ack, sleep=Mock())
        batches = [call.args[1]['results'] for call in api.call_args_list]
        self.assertEqual([len(batch) for batch in batches], [50, 50, 23])
        self.assertEqual([row for batch in batches for row in batch], results)
        self.assertEqual([call.args[0] for call in ack.call_args_list], batches)

    def test_failed_batch_is_not_acknowledged_or_followed_by_more_batches(self):
        results = [{'id': 'synthetic-' + str(i)} for i in range(101)]
        api = Mock(side_effect=[None, OSError(), OSError(), OSError()]); ack = Mock()
        with self.assertRaises(OSError):
            remote_agent.deliver_results(api, results, ack, sleep=Mock())
        ack.assert_called_once_with(results[:50])
        self.assertEqual(api.call_count, 4)

    def test_unknown_command_fails_safely(self):
        ok, result = remote_agent.run({"command": "format_drive"})
        self.assertFalse(ok)
        self.assertIn("Unknown command", result)

    def test_update_without_base_fails_safely(self):
        ok, result = remote_agent.run({"command": "update"})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
