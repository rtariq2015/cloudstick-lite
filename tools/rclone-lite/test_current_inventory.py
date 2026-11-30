from contextlib import ExitStack
import hashlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import current_inventory as adapter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pi"))
try:
    from inventory_catalog import InventoryCatalog
finally:
    sys.path.pop(0)


class CurrentInventoryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        inv = root / "inventory.db"
        state = root / "state.db"
        self.writer = InventoryCatalog(inv)
        self.stack.callback(self.writer.close)
        self.catalog = sqlite3.connect(state)
        self.stack.callback(self.catalog.close)
        self.catalog.execute("CREATE TABLE versions(path TEXT,n INTEGER,size INTEGER,sha256 TEXT,"
                             "capture_id TEXT,local TEXT)")
        self.catalog.commit()
        self.readers = []
        for path in (inv, state):
            reader = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
            self.stack.callback(reader.close)
            self.readers.append(reader)

    def add(self, path, capture, local=None):
        self.catalog.execute("INSERT INTO versions VALUES(?,1,7,?,?,?)",
                             (path, hashlib.sha256(b"fixture").hexdigest(), capture, local or "/var/cloudstick/versions/v1_"+path))
        self.catalog.commit()

    def record(self, *paths):
        self.writer.begin()
        for path in paths:
            self.writer.add(path, size=7, modified_at=1234, settled=True, captured_n=1)
        self.writer.finish()

    def view(self):
        return adapter.current_snapshot(*self.readers)

    def test_held_generation_rename_delete_and_original_folders(self):
        old, gone, new = "first/a.bin", "gone.bin", "next/a.bin"
        for path, capture in ((old,"old"), (gone,"gone"), (new,"new")):
            self.add(path, capture)
        self.record(old, gone)
        held = self.view()
        self.record(new)
        current = self.view()
        self.assertNotEqual(held.generation,current.generation)
        self.assertEqual([e.path for e in held.entries], ["first",old,gone])
        self.assertEqual([e.path for e in current.entries], ["next",new])
        self.assertEqual(held.entries[1].capture.capture_id,"old")
        self.assertEqual(current.entries[1].capture.capture_id,"new")
        self.assertEqual(self.catalog.execute("SELECT count(*) FROM versions").fetchone()[0],3)

    def test_same_name_update_preserves_settled_state_and_retained_v1(self):
        path = "Folder & notes/scan #1 [résumé].bin"
        versions = self.stack.enter_context(tempfile.TemporaryDirectory())

        def commit_version(number, payload):
            leaf = Path(versions) / f"v{number}_sample"
            leaf.write_bytes(payload)
            leaf.chmod(0o444)
            digest = hashlib.sha256(payload).hexdigest()
            self.catalog.execute("INSERT INTO versions VALUES(?,?,?,?,?,?)",
                                 (path, number, len(payload), digest, f"capture-{number}",
                                  f"/var/cloudstick/versions/{leaf.name}"))
            self.catalog.commit()
            return leaf, digest

        def observe(settled, number):
            self.writer.begin()
            self.writer.add(path, size=7, settled=settled, captured_n=number)
            self.writer.finish()
            return next(entry for entry in self.view().entries if entry.path == path)

        original, first_digest = commit_version(1, b"first!!")
        first = observe(True, 1)
        pending = observe(False, None)
        unmatched = observe(True, None)
        _, second_digest = commit_version(2, b"second!")
        second = observe(True, 2)

        self.assertEqual((pending.settled, pending.capture), (False, None))
        self.assertEqual((unmatched.settled, unmatched.capture), (True, None))
        self.assertEqual((first.settled, first.capture), (True, adapter.Capture("capture-1", 1, 7, first_digest)))
        self.assertEqual((second.settled, second.capture), (True, adapter.Capture("capture-2", 2, 7, second_digest)))
        self.assertNotEqual(first_digest, second_digest)
        self.assertEqual(self.catalog.execute("SELECT sha256 FROM versions WHERE path=? AND n=1",
                                              (path,)).fetchone()[0], first_digest)
        self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), first_digest)

    def test_newer_incomplete_and_pending_are_not_selected(self):
        self.record("first")
        generation = self.writer.generation
        self.writer.begin(); self.writer.add("partial"); self.writer.finish(False)
        self.writer.begin(); self.writer.add("pending"); self.writer.db.commit()
        result = self.view()
        self.assertTrue(result.newer_pending and result.newer_incomplete)
        self.assertEqual(result.generation,generation)
        self.assertEqual([e.path for e in result.entries],["first"])
        self.writer.finish(False)  # capture producer now prunes the previous complete generation
        result = self.view()
        self.assertIsNone(result.generation)
        self.assertFalse(result.entries)

    def test_missing_ambiguous_or_size_mismatch_has_no_capture(self):
        self.record("absent","duplicate","shared-id","shared-local","size","unsafe","valid")
        self.add("duplicate","dup1"); self.add("duplicate","dup2")
        self.add("shared-id","id"); self.add("historical","id")
        self.add("shared-local","alias","/var/cloudstick/versions/shared"); self.add("older","another","/var/cloudstick/versions/shared")
        self.add("size","changed"); self.add("unsafe","/invalid"); self.add("valid","valid")
        self.catalog.execute("UPDATE versions SET size=6 WHERE path='size'")
        self.catalog.commit()
        result={e.path:e.capture for e in self.view().entries}
        self.assertEqual([p for p,v in result.items() if v is not None],["valid"])

    def test_unsettled_and_uncaptured_do_not_select(self):
        self.writer.begin()
        for path,n,settled in (("pending",1,False),("uncaptured",None,True)):
            self.add(path,path)
            self.writer.add(path,size=7,captured_n=n,settled=settled)
        self.writer.finish()
        self.assertTrue(all(e.capture is None for e in self.view().entries))

    def test_concurrent_catalog_change_refuses_mixed_snapshot(self):
        self.catalog.execute("PRAGMA journal_mode=WAL")
        self.add("first","one")
        self.record("first")
        match = adapter.match_capture

        def changing(*args):
            capture = match(*args)
            self.catalog.execute("UPDATE versions SET capture_id='two'")
            self.catalog.commit()
            return capture

        with patch.object(adapter,"match_capture",changing), self.assertRaises(ValueError):
            self.view()
        self.assertEqual(self.view().entries[0].capture.capture_id,"two")

    def test_corrupt_inventory_and_limits_refuse(self):
        self.record("nested/a")
        for limit in ("MAX_BYTES","MAX_ROWS","SECONDS"):
            with patch.object(adapter,limit,0), self.assertRaises((ValueError,TimeoutError,sqlite3.Error)):
                self.view()
        self.writer.db.execute("DELETE FROM entries WHERE path='nested'")
        self.writer.db.commit()
        with self.assertRaises(ValueError):
            self.view()
        self.assertTrue(all(not db.in_transaction for db in self.readers))
