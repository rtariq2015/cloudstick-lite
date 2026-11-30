import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import oauth_setup as setup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import folder_backup as runtime


def encode(value):
    return json.dumps(value).encode()


def read(path, **kw):
    return path.read_bytes(), [os.geteuid(), os.getegid(), 0o600]


class Installer:
    uid, gid = os.geteuid(), os.getegid()

    def installed_module(self, name):
        return runtime

    def index(self):
        return self.indexes


class SetupTests(unittest.TestCase):
    def test_replace_only_target(self):
        other = b'[SavedCopies]\r\ntype = alias\r\n'
        raw = other + b'[Drive]\r\ntype = drive\r\ntoken = old\r\n'
        self.assertEqual(setup.replace_token(raw, 'Drive', 'new'), raw.replace(b'old', b'new'))
        with self.assertRaises(ValueError):
            setup.replace_token(raw + b'TOKEN=x', 'Drive', 'new')

    def test_native_workflow_stages_before_writes(self):
        global STORE, BINDING
        with tempfile.TemporaryDirectory() as tmp:
            STORE = Path(tmp)
            BINDING = STORE/'binding'
            config = STORE/'live'
            config.write_bytes(b'')
            client = Installer()
            client.indexes = {}
            section = {'type': 'drive', 'scope': 'drive', 'token': json.dumps(
                {'refresh_token': 'synthetic-refresh', 'access_token': 'synthetic-access'})}
            def consent(binary, path, name, fresh):
                self.assertTrue(fresh)
                runtime.private_config(path, name, section)
            def native_run(self, *args, output=False):
                if args[1].endswith(':'):
                    return encode([dict(Name=setup.FOLDER, Path=setup.FOLDER, IsDir=True, ID='folder')])
                return b'[]'
            cfg = dict(enabled=False, destination='', source_root='/test')
            with patch.object(runtime, 'CONFIG', config), patch.object(runtime.binary_receipt, 'verify'), \
                 patch.object(setup, 'consent', consent), patch.object(runtime.Native, 'run', native_run), \
                 patch.object(runtime, 'principal', return_value='owner'), \
                 patch.object(runtime, 'protected_bytes', side_effect=lambda p,*args:p.read_bytes()):
                policy, writes = setup.prepare(client, cfg)
                self.assertEqual(config.read_bytes(), b'')
                self.assertFalse(BINDING.exists())
                binding = json.loads(writes[BINDING][0])
                indexes = json.loads(writes[runtime.STATE/'verified.json'][0])
                runtime.check_binding(policy, binding, section, indexes)
                client.indexes = {'other': {'history': {}}}
                with self.assertRaises(ValueError):
                    setup.prepare(client, cfg)


if __name__ == '__main__':
    unittest.main()
