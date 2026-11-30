import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from catalog_watch import SourceChanged, SourceWatch


class RotationTests(unittest.TestCase):
    def test_rotation_away_and_back_stays_invalid_after_host_handle_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cloudstick"
            root.mkdir()
            sidecar = root / "state.db-wal"
            sidecar.touch()
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                watch = SourceWatch(fd, ("inventory.db-journal", sidecar.name))
                self.addCleanup(watch.close)
            finally:
                os.close(fd)
            (root / "unrelated").touch()
            sidecar.write_bytes(b"synthetic normal WAL write")
            watch.check()
            sidecar.rename(root / "old")
            (root / "old").rename(sidecar)
            for _ in range(2):
                with self.assertRaises(SourceChanged):
                    watch.check()

    def test_transient_journal_refuses_without_reading_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cloudstick"
            root.mkdir()
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                watch = SourceWatch(fd, ("inventory.db-journal",))
                self.addCleanup(watch.close)
            finally:
                os.close(fd)
            journal = root / "inventory.db-journal"
            journal.touch()
            journal.unlink()
            with self.assertRaises(SourceChanged):
                watch.check()

    def test_native_wal_commit_allowed_but_last_writer_retirement_invalidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cloudstick"
            root.mkdir()
            db = sqlite3.connect(root / "state.db")
            self.addCleanup(db.close)
            self.assertEqual(db.execute("pragma journal_mode=wal").fetchone()[0], "wal")
            db.execute("create table items(n integer)")
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                watch = SourceWatch(fd, ("state.db", "state.db-wal", "state.db-shm"))
                self.addCleanup(watch.close)
            finally:
                os.close(fd)
            db.execute("insert into items values (1)")
            db.commit()
            watch.check()
            db.close()
            self.assertFalse((root / "state.db-wal").exists())
            with self.assertRaises(SourceChanged):
                watch.check()
