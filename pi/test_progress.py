import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from progress import clean_stats, copy_measured, hashes_measured, measured_command


class ProgressTests(unittest.TestCase):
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
