from contextlib import ExitStack, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import historical_eligibility as h
import synthetic_fixture
from selected_transfer import stream_capture


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = self.base/"versions"
        self.history = self.base/"History"
        for p in self.root, self.history:
            p.mkdir(mode=0o700)
        self.db = sqlite3.connect(":memory:")
        self.stack.callback(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE versions(path TEXT,n INTEGER,local TEXT,size INTEGER,"
                        "sha256 TEXT,capture_id TEXT,captured_at REAL, PRIMARY KEY(path,n))")
        self.stack.enter_context(patch.object(h.live, "RETAINED", self.root))
        self.stack.enter_context(patch.object(os, "fstatvfs", return_value=Mock(f_flag=os.ST_RDONLY)))
        self.root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        self.history_fd = os.open(self.history, os.O_RDONLY | os.O_DIRECTORY)
        for fd in self.root_fd, self.history_fd:
            self.stack.callback(os.close, fd)
        self.fixtures = {}

    def add(self, n, name, stamp=1.0):
        leaf = self.root/name
        leaf.touch(mode=0o444)
        self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                        ("private.bin", n, str(leaf), 0, "a"*64, "private-"+str(n), stamp))
        return leaf

    def run_check(self, **kwargs):
        cutoff = {"retained_identity": list(h.identity(self.root.stat())), "after_rowid": 1}
        return h.inspect(self.db, self.history_fd, cutoff, self.root_fd, self.fixtures,
                         time.monotonic()+10, held=self.stack, **kwargs)

    def test_snapshot_fits_existing_262_version_catalog(self):
        for n in range(1, 263):
            self.add(n, f"v{n}_private.bin")
        projection = []
        self.run_check(projection=projection)
        self.assertEqual(len(projection), 262)

    def test_layouts_and_private_listing_without_payload_open(self):
        self.add(1, "v1_20261127-120000_12345_private.bin")
        self.add(2, "v2_private.bin", None)
        self.add(3, "v3_20261127-120000_private.bin")
        self.add(4, "unknown-private-name")
        entries = []
        original = os.open
        def metadata_only(path, flags, *args, **kwargs):
            self.assertTrue(flags & os.O_PATH)
            return original(path, flags, *args, **kwargs)
        with patch.object(os, "open", side_effect=metadata_only):
            report, selected = self.run_check(listing=entries, wanted="private-1")
        self.assertEqual(report["pre_cutoff"]["current"], 1)
        for group in ("version_timestamp_prefixed", "version_prefixed", "unconfirmed_layout"):
            self.assertEqual(report["post_cutoff"][group], 1)
        self.assertEqual(report["capture_time_absent"], 1)
        self.assertEqual([e.version for e in entries], [1, 2, 3])
        self.assertNotIn("private", json.dumps(report))
        with self.assertRaises(OSError) as ex:
            os.read(selected[1], 1)
        self.assertEqual(ex.exception.errno, errno.EBADF)
        with self.assertRaises(h.ExportError):
            self.run_check(wanted="private-4")

    def test_ambiguous_unsafe_and_missing(self):
        self.add(1, "v1_private.bin")
        self.add(2, "v2_private.bin")
        self.db.execute("UPDATE versions SET local=(SELECT local FROM versions WHERE n=1) WHERE n=2")
        leaf = self.add(3, "v3_private.bin")
        leaf.unlink()
        leaf.symlink_to(self.root/"v1_private.bin")
        self.add(4, "v4_private.bin").unlink()
        self.add(5, "v5_private.bin").chmod(0o644)
        report, _ = self.run_check()
        self.assertEqual(report["pre_cutoff"]["ambiguous"], 1)
        self.assertEqual(report["post_cutoff"]["ambiguous"], 1)
        self.assertEqual(report["post_cutoff"]["unavailable"], 2)
        self.assertEqual(report["post_cutoff"]["missing"], 1)
        with self.assertRaises(h.ExportError):
            self.run_check(wanted="private-1")

    def test_installer_receipt_and_unknown_entries(self):
        self.add(1, "v1_private.bin")
        raw = synthetic_fixture.create(self.base/"fixture")
        self.fixtures = h.fixture_ids(json.dumps(raw))
        for row in raw:
            capture = self.history/row["capture_id"]
            capture.mkdir(mode=0o755)
            leaf = capture/"files"/row["path"]
            leaf.parent.mkdir(parents=True)
            for parent in leaf.parents:
                if parent == capture:
                    break
                parent.chmod(0o755)
            # Sparse synthetic file. Classifier reads manifest and stat only.
            with leaf.open("wb") as f:
                f.truncate(row["size"])
            leaf.chmod(0o444)
            manifest = capture/"metadata.json"
            manifest.write_text(json.dumps(self.fixtures[row["capture_id"]]))
            manifest.chmod(0o444)
        (self.history/"unrelated").mkdir()
        report, _ = self.run_check()
        self.assertEqual((report["installer_metadata_matched"], report["unmatched_unclassified"]), (3, 1))
        (self.history/raw[0]["capture_id"]/"metadata.json").unlink()
        report, _ = self.run_check()
        self.assertEqual((report["installer_metadata_matched"], report["unmatched_unclassified"]), (2, 2))
        self.fixtures = {}
        report, _ = self.run_check()
        self.assertEqual(report["unmatched_unclassified"], 4)
        raw[0]["sha256"] = "a"*64
        with self.assertRaises(h.ExportError):
            h.fixture_ids(json.dumps(raw))

    def setup_wal_fixture(self):
        self.db.commit()
        catalog = self.base/"state.db"
        writer = sqlite3.connect(catalog)
        self.stack.callback(writer.close)
        self.db.backup(writer)
        self.assertEqual(writer.execute("pragma journal_mode=WAL").fetchone()[0], "wal")
        selection = dict(schema_version=1, mode="production", database=str(catalog),
                         retained_root=str(self.root), retained_identity=list(h.identity(self.root.stat())),
                         catalog_identity=list(h.identity(catalog.stat())), after_rowid=1)
        self.stack.enter_context(patch.object(h.live, "DATABASE", catalog))
        self.stack.enter_context(patch.object(h.audit, "HISTORY", self.history))
        self.stack.enter_context(patch.object(h, "fixture_receipt", return_value={}))
        self.stack.enter_context(patch.object(h.live, "root_file", return_value=json.dumps(selection)))
        return writer

    def test_entry_points_in_readonly_wal_fixture(self):
        self.add(1, "v1_private.bin")
        self.setup_wal_fixture()
        self.assertEqual([e.path for e in h.private_listing()], ["private.bin"])
        with h.selected("private-1") as (version, fd):
            self.assertEqual(version.version, 1)
            self.assertEqual(os.fstat(fd).st_ino, (self.root/"v1_private.bin").stat().st_ino)
        with self.assertRaises(OSError):
            os.fstat(fd)
        with patch.object(h.signal, "signal"), patch.object(h.signal, "alarm"), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(h.main(), 0)
        self.assertNotIn("private", out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["pre_cutoff"]["version_prefixed"], 1)

    def test_catalog_files_use_real_selected_source_in_wal_fixture(self):
        from catalog_files import CatalogFiles
        from current_inventory import Capture, Entry, Snapshot
        payload = b"fixture bytes"
        digest = hashlib.sha256(payload).hexdigest()
        leaf = self.root / "v1_private.bin"
        leaf.write_bytes(payload)
        leaf.chmod(0o444)
        self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                        ("private.bin", 1, str(leaf), len(payload), digest, "private-1", 1000))
        writer = self.setup_wal_fixture()
        ref = Capture("private-1", 1, len(payload), digest)
        entry = Entry("private.bin", "file", len(payload), 2000, True, ref)
        view = CatalogFiles.from_snapshot(Snapshot("fixture", 2000, False, False, (entry,)))
        for key in ("Current/private.bin", "History/v1/private.bin"):
            chunks = []
            view.download(key, lambda size: self.assertEqual(size, len(payload)), chunks.append)
            self.assertEqual(b"".join(chunks), payload)
        writer.execute("UPDATE versions SET sha256=?", ("0"*64,))
        writer.commit()
        with self.assertRaises(ValueError):
            view.download("Current/private.bin", self.fail, self.fail)

    def test_stream_capture_from_single_wal_selection(self):
        payload = b"a" * 65536 + b"tail"
        digest = hashlib.sha256(payload).hexdigest()
        leaf = self.root / "v1_private.bin"
        leaf.write_bytes(payload)
        leaf.chmod(0o444)
        self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                        ("private.bin", 1, str(leaf), len(payload), digest, "private-1", None))
        writer = self.setup_wal_fixture()
        job = dict(capture="private-1", size=len(payload), sha256=digest)
        ack = Mock(side_effect=lambda seq, chunk: seq + 1)
        credit = Mock(return_value=True)
        # A differing job digest must be rejected before credit or any payload access.
        with patch.dict(job, sha256="0"*64), self.assertRaises(ValueError):
            stream_capture(job, wait_for_credit=credit, send_and_ack=ack)
        credit.assert_not_called()
        ack.assert_not_called()

        def grant():
            # A later catalog transaction changes the digest without altering the inode.
            writer.execute("UPDATE versions SET sha256=? WHERE capture_id=?", ("0"*64, "private-1"))
            writer.commit()
            return True

        with patch.object(h.audit, "collect", wraps=h.audit.collect) as collect:
            self.assertEqual(stream_capture(job, wait_for_credit=grant, send_and_ack=ack), len(payload))
            collect.assert_called_once()
        self.assertEqual([call.args for call in ack.call_args_list], [(0, payload[:65536]), (1, b"tail")])
        # A fresh selection must see the changed digest.
        with self.assertRaises(ValueError):
            stream_capture(job, wait_for_credit=credit, send_and_ack=ack)
        credit.assert_not_called()

    def test_selected_source_rejects_raw_collisions_and_caps(self):
        self.add(1, "v1_private.bin")
        self.add(2, "v2_private.bin")
        writer = self.setup_wal_fixture()

        def refused():
            with self.assertRaises(h.ExportError), h.selected_source("private-1"):
                self.fail("unexpected selection")

        for limit in ("MAX_ENTRIES", "MAX_METADATA"):
            with patch.object(h, limit, 1):
                refused()
        writer.execute("UPDATE versions SET capture_id='private-1' WHERE n=2")
        writer.commit()
        refused()
        writer.execute("UPDATE versions SET capture_id='other',size=-1,"
                       "local=(SELECT local FROM versions WHERE n=1) WHERE n=2")
        writer.commit()
        refused()

    def test_selected_source_checks_inode_before_releasing_sibling(self):
        self.add(1, "v1_private.bin")
        self.add(2, "v2_private.bin")
        self.setup_wal_fixture()
        original = h.retained_file

        def alias(stack, root, mount, row):
            if row["n"] == 2:
                # Simulate a second filesystem spelling resolving to the selected inode.
                row = dict(row, local=str(self.root / "v1_private.bin"))
            return original(stack, root, mount, row)

        with patch.object(h, "retained_file", alias), self.assertRaises(h.ExportError), h.selected_source("private-1"):
            self.fail("unexpected inode alias")

    def test_limits_refuse_partial_report(self):
        self.add(1, "v1_private.bin")
        self.add(2, "v2_private.bin")
        for limit in ("MAX_ENTRIES", "MAX_METADATA"):
            with patch.object(h,limit,1), self.assertRaises(h.ExportError):
                self.run_check()
        with patch.object(h.time,"monotonic",side_effect=[0,20]), self.assertRaises(TimeoutError):
            self.run_check()


if __name__ == "__main__":
    unittest.main()
