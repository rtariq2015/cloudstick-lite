"""Synthetic ordinary-copy descriptor, bounds and exact-retirement checks."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

import current_folder
from backup import SafeError
from export_committed import _source_signature, _identity, ExportError
from normal_layout import supported_view, validate_view


def publication(root, sizes):
    """Stream synthetic publications, without making a large in-memory payload."""
    view = {'generation': 'synthetic', 'observed_at': 1,
            'selection': {'mode': 'production', 'after_rowid': 0},
            'inventory_identity': [1, 2], 'files': {}, 'directories': [],
            'excluded': {'files': 0, 'bytes': 0,
                         'reasons': {'dot_basename': 0, 'system_volume_prefix': 0}}}
    (root/'History').mkdir(parents=True, exist_ok=True)
    directories = {'Empty directory'}
    for index, (name, size) in enumerate(sizes):
        path = root/'History'/('synthetic-' + str(index))/'files'/name
        path.parent.mkdir(parents=True)
        digest = hashlib.sha256()
        with path.open('wb') as stream:
            remaining = size
            while remaining:
                chunk = b'x' * min(1 << 20, remaining)
                stream.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
        path.chmod(0o444)
        item = _identity({'capture_id': 'synthetic-' + str(index), 'path': name,
                'n': 1, 'size': size, 'sha256': digest.hexdigest()})
        meta = path.parents[len(Path(name).parts)-1].parent/'metadata.json'
        meta.write_text(json.dumps(item))
        meta.chmod(0o444)
        view['files'][name] = dict(item, fingerprint=list(_source_signature(path.stat())))
        parent = name.rpartition('/')[0]
        while parent:
            directories.add(parent)
            parent = parent.rpartition('/')[0]
    view['directories'] = sorted(directories)
    return view


class CurrentFolder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root/'state'
        self.attempts = self.state/'attempts'
        self.attempts.mkdir(mode=0o700, parents=True)
        self.source = self.root/'published'
        self.view = publication(self.source, [('Folder/é same.txt', 17), ('Other/same.txt', 32)])
        validate_view(self.view, self.source)
        self.path = self.attempts/(uuid.uuid4().hex + '.current')

    def build(self):
        return current_folder.materialize(self.source, self.path, self.view)

    def test_copies_readback_and_exact_retirement_leave_archive_unchanged(self):
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        manifest = self.build()
        current_folder.validate(self.path, self.view, manifest)
        record = {'source_fs': str(self.path), 'view': self.view, 'current_manifest': manifest}
        with self.assertRaises(SafeError):
            current_folder.retire(self.state, record, {str(self.path)})
        current_folder.retire(self.state, record, set())
        self.assertFalse(self.path.exists())
        self.assertEqual({str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}, before)

    def test_source_hardlink_and_symlink_are_refused(self):
        path = self.source/'History/synthetic-0/files/Folder/é same.txt'
        linked = self.root/'linked'
        os.link(path, linked)
        with self.assertRaises((SafeError, OSError, ExportError)):
            self.build()
        linked.unlink()
        target = path.with_name('other')
        path.rename(target)
        path.symlink_to(target)
        # A new attempt because a refused partial tree is never reused.
        self.path = self.attempts/(uuid.uuid4().hex + '.current')
        with self.assertRaises(OSError):
            self.build()

    def test_current_hardlink_symlink_and_foreign_entry_block_retirement(self):
        manifest = self.build()
        file = self.path/'Folder/é same.txt'
        linked = self.root/'linked'
        os.link(file, linked)
        with self.assertRaises((SafeError, OSError, ExportError)):
            current_folder.validate(self.path, self.view, manifest)
        linked.unlink()
        # Removing a hardlink also changes ctime; never silently accept it again.
        with self.assertRaises(SafeError):
            current_folder.retire(self.state, {'source_fs': str(self.path), 'view': self.view,
                                   'current_manifest': manifest}, set())
        self.assertTrue(self.path.is_dir())
        self.path.chmod(0o700)
        (self.path/'foreign').symlink_to(self.root)
        with self.assertRaises(SafeError):
            current_folder.validate(self.path, self.view, manifest)
        self.assertTrue(self.source.is_dir())

    def test_source_descriptor_replaced_or_mutated_during_stream_is_refused(self):
        item = self.view['files']['Folder/é same.txt']
        item['fingerprint'][1] += 1
        with self.assertRaises(SafeError):
            self.build()
        self.assertTrue(self.path.is_dir())

    def test_path_escape_unsafe_attempt_parent_and_deadline_refuse(self):
        view = copy.deepcopy(self.view)
        view['directories'].append('../escape')
        with self.assertRaises((SafeError, OSError, ExportError)):
            current_folder.materialize(self.source, self.path, view)
        self.assertFalse((self.root/'escape').exists())
        self.path = self.attempts/(uuid.uuid4().hex + '.current')
        self.attempts.chmod(0o755)
        with self.assertRaises(SafeError):
            self.build()
        self.attempts.chmod(0o700)
        with patch.object(current_folder.time, 'monotonic', side_effect=[0, 16]):
            with self.assertRaisesRegex(SafeError, 'normal_source_deadline'):
                self.build()

    def test_retirement_cannot_target_other_storage_or_follow_replaced_root(self):
        manifest = self.build()
        record = {'source_fs': str(self.source), 'view': self.view, 'current_manifest': manifest}
        with self.assertRaises(SafeError):
            current_folder.retire(self.state, record, set())
        self.path.rename(self.path.with_suffix('.saved'))
        self.path.symlink_to(self.source, target_is_directory=True)
        record['source_fs'] = str(self.path)
        with self.assertRaises(OSError):
            current_folder.retire(self.state, record, set())
        self.assertTrue(self.source.exists())

    def test_metadata_caps_refuse_without_creating_current(self):
        view = copy.deepcopy(self.view)
        view['directories'] = [str(n) for n in range(2049)]
        with self.assertRaises(SafeError):
            current_folder.materialize(self.source, self.path, view)
        self.assertFalse(self.path.exists())
        # Existing reduced native listing budget is intentionally stricter than
        # the inventory's 2048-row ceiling; do not raise either limit.
        view['directories'] = [str(n) for n in range(2046)]
        with self.assertRaisesRegex(SafeError, 'normal_selection_unsupported'):
            supported_view(view)


if __name__ == '__main__':
    unittest.main()
