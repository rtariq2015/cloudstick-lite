"""Opt-in HOST-native source/phase contract, never provider acceptance.

Coordinator invocation from an ordinary host supporting unshare -Urn:
NORMAL_SOURCE_NATIVE_RCLONE=/home/home/.local/state/cloudstick/rclone-lite-r1/downloads/rclone-amd64 \
python3 -m unittest discover -s tools/rclone-lite -p test_normal_source_native.py -v

Do not enable inside the restricted child. No retry or isolation fallback.
"""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from normal_layout import displaced_view
from current_folder import materialize
from export_committed import _source_signature
import uuid


class NativeSource(unittest.TestCase):
    def test_ordinary_current_empty_source_and_downloaded_history_phases(self):
        binary = os.environ.get('NORMAL_SOURCE_NATIVE_RCLONE')
        if not binary:
            self.skipTest('requires explicit coordinator host-native opt-in')
        self.assertEqual(binary, '/home/home/.local/state/cloudstick/rclone-lite-r1/downloads/rclone-amd64')
        self.assertEqual(hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
                         '62e4d3e5432f2c685f1834b8bb342058ff0611c99d048aeb44bb8d8fd611527e')
        with tempfile.TemporaryDirectory(prefix='normal-source-native-') as temporary:
            root = Path(temporary)
            source, files, changes = root/'published', root/'Files', root/'Changes'
            config = root/'empty.conf'
            config.write_text('')

            def native(*args, success=True):
                result = subprocess.run(['unshare', '-Urn', binary, '--config', str(config),
                                         '--transfers', '1', '--checkers', '2', '--buffer-size', '1M',
                                         '--multi-thread-streams', '0', '--retries', '1', '--low-level-retries', '1',
                                         *map(str, args)],
                                        env={'PATH': os.defpath, 'HOME': str(root), 'LANG': 'C.UTF-8'},
                                        capture_output=True, text=True, timeout=15)
                if success:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0, result.stderr)

            def view(capture, data):
                path = source/'History'/capture/'files'/'Original folder'/'a.txt'
                path.parent.mkdir(parents=True)
                path.write_bytes(data)
                path.chmod(0o444)
                return {'files': {'Original folder/a.txt': {'capture_id': capture,
                        'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                        'fingerprint': list(_source_signature(path.stat()))}},
                        'directories': ['Empty folder', 'Original folder']}

            def fs(record, name):
                attempts = root/'attempts'
                attempts.mkdir(mode=0o700, exist_ok=True)
                path = attempts/(uuid.uuid4().hex + '.current')
                materialize(source, path, record)
                return str(path)

            old = view('old', b'synthetic old')
            old_fs = fs(old, 'old-directories')
            native('sync', old_fs, files, '--checksum', '--create-empty-src-dirs', '--backup-dir', changes/'initial')
            native('check', old_fs, files, '--download')
            self.assertTrue((files/'Empty folder').is_dir())
            new = view('new', b'synthetic new')
            new_fs = fs(new, 'new-directories')
            native('check', old_fs, files, '--download')  # read-only precheck
            native('sync', new_fs, files, '--checksum', '--create-empty-src-dirs', '--backup-dir', changes/'changed')
            native('check', new_fs, files, '--download')
            history_fs = fs(displaced_view(old, new), 'history-directories')
            native('check', history_fs, changes/'changed', '--download')
            retained = changes/'changed'/'Original folder'/'a.txt'
            retained.write_bytes(b'synthetic bad')  # same-size corruption must fail
            native('check', history_fs, changes/'changed', '--download', success=False)
            retained.unlink()
            native('check', history_fs, changes/'changed', '--download', success=False)
            empty_fs = fs({'files': {}, 'directories': ['Empty folder']}, 'empty-directories')
            self.assertFalse(empty_fs.startswith(':union'))
            native('sync', empty_fs, files, '--checksum', '--create-empty-src-dirs', '--backup-dir', changes/'deleted')
            native('check', empty_fs, files, '--download')
            native('check', fs(displaced_view(new, {'files': {}}), 'deleted-directories'),
                   changes/'deleted', '--download')
            self.assertEqual((source/'History/old/files/Original folder/a.txt').read_bytes(), b'synthetic old')
            self.assertEqual((source/'History/new/files/Original folder/a.txt').read_bytes(), b'synthetic new')


if __name__ == '__main__':
    unittest.main()
