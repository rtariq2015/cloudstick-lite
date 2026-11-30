import hashlib
import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from progress import CopyCleanupError, clean_stats, copy_measured, hashes_measured, measured_command


class ProgressTests(unittest.TestCase):
    def test_replacement_at_cleanup_boundary_is_never_unlinked(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source', Path(d)/'copy'
            src.write_bytes(b'synthetic')
            unlink = os.unlink
            def replace_then_unlink(name, *args, **kw):
                if name == dst.name and kw.get('dir_fd') is not None:
                    unlink(dst)
                    dst.write_bytes(b'preserve replacement')
                return unlink(name, *args, **kw)
            def fail(done, total):
                if done:
                    if not dst.exists(): dst.write_bytes(b'preserve replacement')
                    raise RuntimeError('synthetic rejected copy')
            with patch('progress.os.unlink', side_effect=replace_then_unlink):
                with self.assertRaises(RuntimeError): copy_measured(src, dst, fail)
            self.assertEqual(dst.read_bytes(), b'preserve replacement')

    def test_read_bytes_and_checksum_match_actual_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'qa.csv'; p.write_bytes(b'QA' * 100)
            seen = []
            sha, md5 = hashes_measured(p, lambda done, total: seen.append((done, total)))
            self.assertEqual(seen[-1], (200, 200))
            self.assertEqual(sha, hashlib.sha256(p.read_bytes()).hexdigest())
            self.assertEqual(md5, hashlib.md5(p.read_bytes()).hexdigest())

    def test_local_copy_never_overwrites_existing_version(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'source', Path(d) / 'version'
            src.write_bytes(b'new QA'); dst.write_bytes(b'old QA')
            with self.assertRaises(FileExistsError): copy_measured(src, dst, lambda a, b: None)
            self.assertEqual(dst.read_bytes(), b'old QA')

    def test_copy_reports_actual_written_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'source', Path(d) / 'version'
            src.write_bytes(b'QA' * 100); seen = []
            copy_measured(src, dst, lambda done, total: seen.append((done, total)))
            self.assertEqual(seen[-1], (200, 200)); self.assertEqual(dst.read_bytes(), src.read_bytes())

    def test_created_receipt_precedes_callbacks_and_failed_copy_is_removed(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source', Path(d)/'copy'
            src.write_bytes(b'synthetic bytes')
            receipts = []
            def progress(done, total):
                self.assertEqual(len(receipts), 1)
                s = os.fstat(receipts[0].fd)
                self.assertEqual(receipts[0].identity, (s.st_dev, s.st_ino))
                self.assertEqual(s.st_nlink, 0)
                self.assertFalse(dst.exists())
                if done:
                    raise OSError(errno.ESTALE, 'synthetic mid-copy failure')
            with self.assertRaises(OSError):
                copy_measured(src, dst, progress, on_created=receipts.append)
            self.assertFalse(dst.exists())
            self.assertEqual(src.read_bytes(), b'synthetic bytes')

    def test_exception_in_initial_callback_removes_empty_owned_file(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source', Path(d)/'copy'
            src.write_bytes(b'synthetic')
            def fail(*args): raise RuntimeError('synthetic callback failure')
            with self.assertRaises(RuntimeError): copy_measured(src, dst, fail)
            self.assertFalse(dst.exists())

    def test_changed_inode_or_hardlink_is_preserved_on_failure(self):
        for replace in (False, True):
            with self.subTest(replace=replace), tempfile.TemporaryDirectory() as d:
                src, dst, alias = (Path(d)/n for n in ('source', 'copy', 'alias'))
                src.write_bytes(b'synthetic')
                receipts = []
                def fail(done, total):
                    if done:
                        if replace:
                            dst.write_bytes(b'preserve replacement')
                        else:
                            directory = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
                            try:
                                os.link('/proc/self/fd/'+str(receipts[0].fd), alias.name,
                                        dst_dir_fd=directory, follow_symlinks=True)
                            finally: os.close(directory)
                        raise OSError(errno.ESTALE, 'synthetic failure')
                with self.assertRaises(OSError if replace else CopyCleanupError):
                    copy_measured(src, dst, fail, on_created=receipts.append)
                if replace: self.assertEqual(dst.read_bytes(), b'preserve replacement')
                else:
                    self.assertFalse(dst.exists())
                    self.assertEqual(alias.read_bytes(), b'synthetic')

    def test_changed_parent_is_preserved_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); parent = root/'parent'; parent.mkdir()
            src, dst = root/'source', parent/'copy'
            src.write_bytes(b'synthetic')
            def fail(done, total):
                if done:
                    parent.rename(root/'moved'); parent.mkdir()
                    dst.write_bytes(b'preserve new parent')
                    raise OSError(errno.ESTALE, 'synthetic failure')
            with self.assertRaises(OSError): copy_measured(src, dst, fail)
            self.assertEqual(dst.read_bytes(), b'preserve new parent')
            self.assertEqual(list((root/'moved').iterdir()), [])

    def test_rejection_never_uses_name_based_unlink(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source', Path(d)/'copy'
            src.write_bytes(b'synthetic')
            def fail(done, total):
                if done: raise OSError(errno.ESTALE, 'synthetic failure')
            with patch('progress.os.unlink', side_effect=AssertionError('must not unlink a pathname')) as unlink:
                with self.assertRaises(OSError): copy_measured(src, dst, fail)
                unlink.assert_not_called()
            self.assertFalse(dst.exists())

    def test_unsupported_anonymous_files_fail_without_named_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'source', Path(d)/'copy'
            src.write_bytes(b'synthetic')
            original_open = os.open
            def unsupported(path, flags, *args, **kw):
                if flags & os.O_TMPFILE == os.O_TMPFILE:
                    raise OSError(errno.EOPNOTSUPP, 'synthetic unsupported filesystem')
                return original_open(path, flags, *args, **kw)
            with patch('progress.os.open', side_effect=unsupported):
                with self.assertRaises(OSError): copy_measured(src, dst, lambda *a: None)
            self.assertFalse(dst.exists())

    def test_rclone_stats_are_measured_not_invented(self):
        values, heartbeats = [], []
        code, output = measured_command([sys.executable, '-c', 'import sys,time; print(\'{"stats":{"bytes":64,"totalBytes":100,"speed":32,"eta":2}}\',file=sys.stderr,flush=True); time.sleep(0.3); print("checksum")'], values.append, lambda: heartbeats.append(True), timeout=5)
        self.assertEqual(code, 0)
        self.assertEqual(values[0], {'bytes': 64, 'totalBytes': 100, 'speed': 32, 'eta': 2})
        self.assertEqual(output.strip(), 'checksum'); self.assertTrue(heartbeats)

    def test_unknown_stats_stay_unknown(self):
        self.assertEqual(clean_stats({'bytes': -1, 'speed': float('inf'), 'eta': None}), {})

    def test_timeout_terminates_hung_process(self):
        with self.assertRaises(TimeoutError):
            measured_command([sys.executable, '-c', 'import time; time.sleep(10)'], lambda stats: None, lambda: None, timeout=0.1)


if __name__ == '__main__': unittest.main()
