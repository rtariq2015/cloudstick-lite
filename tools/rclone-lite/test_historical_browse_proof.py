import contextlib
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import historical_browse_proof as proof


class HistoricalBrowseTests(unittest.TestCase):
    def setUp(self):
        self.assertNotEqual(os.geteuid(), 0, "unprivileged fixtures only")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "versions"
        self.root.mkdir(mode=0o700)
        self.basefd = os.open(self.base, proof.PATH_FLAGS | os.O_DIRECTORY)
        self.addCleanup(os.close, self.basefd)
        self.catalog = self.base / "state.db"
        self.db = sqlite3.connect(self.catalog)
        self.addCleanup(self.db.close)
        self.db.execute("""create table versions(path text,n int,captured_at real,size int,
            sha256 text,md5 text,local text,status text default 'queued',attempts int default 0,
            next_retry real default 0,last_error text,capture_id text,primary key(path,n))""")
        self.catalog.chmod(0o600)
        self.pins = (proof.identity(self.catalog.stat()), proof.identity(self.root.stat()))

    def add(self, n):
        rel = Path("Synthetic Folder") / "sample.bin"
        leaf = self.root / rel.parent / f"v{n}_20260101-120000_12345_sample.bin"
        leaf.parent.mkdir(mode=0o700, exist_ok=True)
        data = str(n).encode()
        leaf.write_bytes(data)
        leaf.chmod(0o444)
        self.db.execute("insert into versions(path,n,captured_at,size,sha256,local,capture_id) "
                        "values(?,?,?,?,?,?,?)", (str(rel), n, 100.5+n, len(data),
                        hashlib.sha256(data).hexdigest(), str(leaf), f"id{n}"))
        self.db.commit()
        return leaf

    def view(self):
        return proof.historical_view(self.basefd, *self.pins, self.root)

    def test_listing_opens_only_metadata_handles_and_selection_reads_exact_version(self):
        self.add(1)
        leaf = self.add(2)
        (leaf.parent / "orphan").touch()
        with contextlib.ExitStack() as stack:
            def catalog_only(name, mode):
                self.assertEqual(os.readlink(name), str(self.catalog))
                return open(name, mode)
            original = os.open
            def metadata_only(name, flags, **kwargs):
                self.assertTrue(flags & os.O_PATH)
                return original(name, flags, **kwargs)
            with patch.object(proof, "open", side_effect=catalog_only, create=True), \
                    patch.object(os, "open", side_effect=metadata_only):
                view = stack.enter_context(self.view())
                listing = sorted(view.listing(), key=lambda entry: entry.version)
            self.assertEqual([v.path for v in listing], ["Synthetic Folder/sample.bin"] * 2)
            self.assertEqual([v.version for v in listing], [1, 2])
            self.assertEqual(listing[1].captured_at, 102.5)
            self.assertEqual(listing[1].retained_mtime_ns, leaf.stat().st_mtime_ns)
            with view.open_selected(listing[1]) as stream:
                self.assertEqual(stream.read(), b"2")
                self.assertFalse(stream.writable())
        self.assertEqual(view.listing(), ())

    def test_stale_pin_and_changed_source(self):
        leaf = self.add(1)
        with self.view() as view:
            leaf.chmod(0o644)
            with self.assertRaises(ValueError), view.open_selected(view.listing()[0]):
                pass
        leaf.chmod(0o444)
        self.root.rename(self.base / "former")
        self.root.mkdir(mode=0o700)
        with self.assertRaises(ValueError), self.view():
            pass

    def test_reject_symlinks_and_close_fds_after_partial_build(self):
        self.add(1)
        leaf = self.add(2)
        leaf.unlink()
        leaf.symlink_to(self.catalog)
        before = set(os.listdir("/proc/self/fd"))
        with self.assertRaises(ValueError), self.view():
            pass
        self.assertEqual(set(os.listdir("/proc/self/fd")), before)

    def test_reject_stale_catalog_and_wal(self):
        self.add(1)
        self.assertEqual(self.db.execute("pragma journal_mode=wal").fetchone()[0], "wal")
        with self.assertRaises(ValueError), self.view():
            pass
        self.db.close()
        self.catalog.rename(self.base / "original")
        self.catalog.touch(mode=0o600)
        with self.assertRaises(ValueError), self.view():
            pass

    def test_cap_and_unexpected_retained_name(self):
        self.add(1)
        self.add(2)
        with patch.object(proof, "MAX_ROWS", 1), self.assertRaises(ValueError), self.view():
            pass
        self.db.execute("update versions set local=? where n=2", (str(self.catalog),))
        self.db.commit()
        with self.assertRaises(ValueError), self.view():
            pass

    def test_duplicate_capture_id_and_aliased_ancestor(self):
        self.add(1)
        leaf = self.add(2)
        self.db.execute("update versions set capture_id='id1' where n=2")
        self.db.commit()
        with self.assertRaises(ValueError), self.view():
            pass
        self.db.execute("update versions set capture_id='id2' where n=2")
        self.db.commit()
        moved = self.root / "other"
        leaf.parent.rename(moved)
        leaf.parent.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(OSError), self.view():
            pass

    def test_teardown_closes_selected_handle(self):
        self.add(1)
        with contextlib.ExitStack() as reader:
            with self.view() as view:
                selected, = view.listing()
                stream = reader.enter_context(view.open_selected(selected))
                with self.assertRaises(ValueError), view.open_selected(selected):
                    pass
            self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
