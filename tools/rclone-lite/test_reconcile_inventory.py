import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import reconcile_inventory as audit


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.history = self.root / "published/History"
        self.history.mkdir(parents=True)
        self.history.chmod(0o755)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE versions(path text,n int,captured_at real,size int,
            sha256 text,md5 text,local text,status text default 'queued',attempts int default 0,
            next_retry real default 0,last_error text,capture_id text,primary key(path,n))""")

    def insert(self, capture, n):
        row = dict(path="Synthetic/Private.bin", n=n, size=3, sha256="a"*64, capture_id=capture)
        self.db.execute("INSERT INTO versions(path,n,size,sha256,capture_id) "
                        "VALUES(:path,:n,:size,:sha256,:capture_id)", row)
        return row

    def publish(self, row):
        capture = self.history / row["capture_id"]
        leaf = capture / "files" / row["path"]
        leaf.parent.mkdir(parents=True)
        for directory in (capture, capture / "files", leaf.parent):
            directory.chmod(0o755)
        leaf.write_bytes(b"abc")
        leaf.chmod(0o444)
        manifest = capture / "metadata.json"
        manifest.write_text(json.dumps(audit._identity(row)))
        manifest.chmod(0o444)
        return leaf

    def report(self, cutoff=0):
        self.db.execute("PRAGMA query_only=ON")
        fd = audit._directory(self.history)
        try:
            return audit.reconcile(self.db, fd, cutoff)
        finally:
            os.close(fd)

    def test_count_partitions_without_opening_payload_or_emitting_names(self):
        self.insert("old-private-id", 1)
        self.publish(self.insert("published-private-id", 2))
        self.insert("new-private-id", 3)
        (self.history / "unreferenced-private-id").mkdir()
        original = os.open
        def metadata_only(name, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_DIRECTORY or name == "metadata.json")
            return original(name, flags, *args, **kwargs)
        with mock.patch.object(os, "open", side_effect=metadata_only):
            report = self.report(1)
        self.assertEqual(report["pre_cutoff"]["catalog_only"], 1)
        self.assertEqual(report["post_cutoff"]["catalog_only"], 1)
        self.assertEqual(report["post_cutoff"]["matched"], 1)
        self.assertEqual((report["published_entries"], report["published_only"]), (2, 1))
        output = json.dumps(report)
        for private in ("private-id", "Private.bin", "Synthetic", "aaaa"):
            self.assertNotIn(private, output)

    def test_mismatch_ambiguity_and_missing_identity(self):
        changed = self.insert("changed", 1)
        self.publish(dict(changed, sha256="b"*64))
        self.insert("dup", 2)
        self.insert("dup", 3)
        self.insert(None, 4)
        self.assertEqual(self.report()["post_cutoff"],
                         dict(matched=0, catalog_only=0, conflict=1, ambiguous=2, invalid=1))

    def test_unsafe_manifest_payload_and_extra_files(self):
        leaf = self.publish(self.insert("symlink", 1))
        leaf.unlink()
        leaf.symlink_to(self.root / "absent")
        leaf = self.publish(self.insert("extra", 2))
        leaf.with_suffix(".other").touch()
        leaf = self.publish(self.insert("linked", 3))
        meta = self.history / "linked/metadata.json"
        meta.unlink()
        os.link(leaf, meta)
        leaf = self.publish(self.insert("size", 4))
        leaf.chmod(0o600)
        leaf.write_bytes(b"")
        leaf.chmod(0o444)
        self.assertEqual(self.report()["post_cutoff"]["conflict"], 4)

    def test_catalog_regression_refused(self):
        with self.assertRaises(audit.ExportError):
            self.report(1)

    def test_wal_reader_sees_only_committed_rows(self):
        catalog = self.root / "state.db"
        retained = self.root / "versions"
        retained.mkdir()
        with contextlib.closing(sqlite3.connect(catalog)) as writer:
            self.db.backup(writer)
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            insert = "INSERT INTO versions(path,n,size,sha256,capture_id) VALUES(?,?,?,?,?)"
            writer.execute(insert, ("Private", 1, 3, "a"*64, "s1"))
            writer.commit()
            writer.execute(insert, ("Private", 2, 3, "a"*64, "s2"))
            def identity(path):
                info = path.stat()
                return [info.st_dev, info.st_ino]
            selection = dict(schema_version=1, database=str(catalog), retained_root=str(retained),
                             mode="production", after_rowid=1, catalog_identity=identity(catalog),
                             retained_identity=identity(retained))
            with mock.patch.object(audit.live, "DATABASE", catalog), \
                    mock.patch.object(audit.live, "RETAINED", retained), \
                    mock.patch.object(audit, "HISTORY", self.history), \
                    mock.patch.object(audit.live, "root_file", return_value=json.dumps(selection)), \
                    mock.patch.object(os, "fstatvfs", return_value=mock.Mock(f_flag=os.ST_RDONLY)):
                report = audit.collect()
                reconcile = audit.reconcile

                def commit_during_check(*args):
                    result = reconcile(*args)
                    writer.commit()
                    return result

                with mock.patch.object(audit, "reconcile", side_effect=commit_during_check):
                    with self.assertRaises(audit.ExportError):
                        audit.collect()
            self.assertEqual(report["pre_cutoff"]["catalog_only"], 1)
            self.assertEqual(sum(report["post_cutoff"].values()), 0)

    def test_writable_catalog_mount_refused_before_sqlite_open(self):
        with mock.patch.object(audit.live, "DATABASE", self.root / "fixture.db"), \
                mock.patch.object(sqlite3, "connect") as connect, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(audit.main(), 1)
        connect.assert_not_called()
        self.assertEqual(json.loads(out.getvalue()), {"error": "inventory_unavailable"})


if __name__ == "__main__":
    unittest.main()
