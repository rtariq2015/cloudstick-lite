import configparser
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from cloud_setup import configure_cloud, save_webdav, valid_webdav_url
from setup_wizard import write_new_config


class CloudSetupTests(unittest.TestCase):
    def test_each_requested_provider_uses_correct_remote_and_type(self):
        for destination, name, kind in [('google', 'gdrive', 'drive'), ('dropbox', 'dropbox', 'dropbox'), ('onedrive', 'onedrive', 'onedrive'), ('webdav', 'webdav', 'webdav'), ('synology', 'synology', 'webdav')]:
            with self.subTest(destination=destination):
                calls = []
                def run(args, **kwargs):
                    calls.append(args)
                    output = name + ':\n' if args[1] == 'listremotes' else f'[{name}]\ntype = {kind}\n'
                    return subprocess.CompletedProcess(args, 0, output, '')
                with patch('cloud_setup.subprocess.run', run): remote = configure_cloud(destination)
                self.assertEqual(remote, name + ':')
                self.assertFalse(any('create' in args for args in calls))
                with tempfile.TemporaryDirectory() as folder:
                    config_path = Path(folder) / 'device.conf'
                    write_new_config(config_path, 'csk_' + 'a' * 48, 'https://example.org/api/public/device/report', remote)
                    saved = configparser.ConfigParser(); saved.read(config_path)
                    self.assertEqual(saved['cloudstick']['rclone_remote'], name + ':CloudStick')

    def test_oauth_creation_preselects_provider(self):
        for destination, name, kind in [('google', 'gdrive', 'drive'), ('dropbox', 'dropbox', 'dropbox'), ('onedrive', 'onedrive', 'onedrive')]:
            def run(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, f'[{name}]\ntype = {kind}\n' if 'show' in args else '', '')
            with patch('cloud_setup.subprocess.run', side_effect=run) as mocked:
                self.assertEqual(configure_cloud(destination), name + ':')
                mocked.assert_any_call(['rclone', 'config', 'create', name, kind, '--no-output'], check=True)

    def test_webdav_keeps_other_connections_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rclone.conf'
            path.write_text('[gdrive]\ntype = drive\ntoken = synthetic-token\n')
            save_webdav(path, 'synology', 'https://nas.example.org:5006/QA', 'qa-user', 'synthetic-obscured')
            config = configparser.RawConfigParser(); config.read(path)
            self.assertEqual(config['gdrive']['token'], 'synthetic-token')
            self.assertEqual(config['synology']['url'], 'https://nas.example.org:5006/QA')
            self.assertEqual(config['synology']['vendor'], 'other')
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            original = path.read_bytes()
            with self.assertRaises(ValueError): save_webdav(path, 'synology', 'https://other.example.org/', 'other', 'other')
            self.assertEqual(path.read_bytes(), original)

    def test_webdav_rejects_insecure_or_embedded_credentials(self):
        for address in ['http://nas.example.org/QA', 'https://user:password@nas.example.org/QA', 'https://nas.example.org/QA?token=secret']:
            self.assertFalse(valid_webdav_url(address))
        self.assertTrue(valid_webdav_url('https://nas.example.org:5006/QA'))

    def test_existing_wrong_provider_stops_without_creation(self):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, 'dropbox:\n' if 'listremotes' in args else '[dropbox]\ntype = drive\n', '')
        with patch('cloud_setup.subprocess.run', side_effect=run) as mocked:
            with self.assertRaises(ValueError): configure_cloud('dropbox')
            self.assertFalse(any('create' in call.args[0] for call in mocked.call_args_list))

    def test_webdav_password_is_hidden_and_passed_only_through_stdin(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rclone.conf'
            calls = []
            def run(args, **kwargs):
                calls.append((args, kwargs))
                if args[1] == 'obscure':
                    self.assertEqual(kwargs['input'], 'synthetic-password')
                    output = 'synthetic-obscured\n'
                elif args[1:3] == ['config', 'file']: output = 'Config file:\n' + str(path) + '\n'
                elif args[1:3] == ['config', 'show']: output = path.read_text()
                else: output = ''
                return subprocess.CompletedProcess(args, 0, output, '')
            with patch('cloud_setup.input', side_effect=['https://nas.example.org:5006/QA', 'qa-user']), patch('cloud_setup.getpass.getpass', return_value='synthetic-password'), patch('cloud_setup.subprocess.run', side_effect=run):
                self.assertEqual(configure_cloud('synology'), 'synology:')
            self.assertNotIn('synthetic-password', path.read_text())
            self.assertTrue(all('synthetic-password' not in args for args, _ in calls))


if __name__ == '__main__': unittest.main()