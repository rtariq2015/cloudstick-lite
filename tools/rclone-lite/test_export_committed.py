"""Synthetic-only qualification of the retained-copy/Rclone handoff."""

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest import mock


SPEC = importlib.util.spec_from_file_location(
    "export_committed", Path(__file__).with_name("export_committed.py"))
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "retained"
        self.source.mkdir()
        self.published = self.root / "published"
        self.staging = self.root / "staging"
        self.database = self.root / "state.db"
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE versions(capture_id text, path text, n integer, "
                        "local text, size integer, sha256 text)")
        self.db.commit()

    def retained(self, capture="capture-one", path="folder/report.bin", n=1,
                 content=b"synthetic retained bytes", *, commit=True, digest=None,
                 local=None):
        local = Path(local or self.source / (capture or "orphan"))
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(content)
        local.chmod(0o444)
        self.db.execute("INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?)",
                        (capture, path, n, str(local), len(content),
                         digest or hashlib.sha256(content).hexdigest()))
        if commit:
            self.db.commit()
        return local

    def run_batch(self, **options):
        return exporter.export_batch(self.database, self.source, self.published,
                                     self.staging, **options)

    def publication(self, capture="capture-one", path="folder/report.bin"):
        return self.published / "History" / capture / "files" / path

    def assert_unpublished(self, capture="capture-one"):
        self.assertFalse((self.published / "History" / capture).exists())
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_catalog_as_lock_or_hardlink_alias_never_writes_catalog(self):
        self.retained()
        before = self.database.read_bytes()
        wal = Path(str(self.database) + "-wal")
        wal_before = wal.read_bytes()
        aliases = [self.database, self.root / "catalog-alias.lock"]
        os.link(self.database, aliases[1])
        for lock in aliases:
            with self.subTest(lock=lock.name), mock.patch.object(exporter.os, "ftruncate") as truncate:
                with self.assertRaisesRegex(exporter.ExportError, "catalog and lock must be separate"):
                    self.run_batch(lock_file=lock)
                truncate.assert_not_called()
            self.assertEqual(self.database.read_bytes(), before)
            self.assertEqual(wal.read_bytes(), wal_before)
            self.assertFalse(self.published.exists())
            self.assertFalse(self.staging.exists())
        self.assertEqual(self.db.execute("SELECT count(*) FROM versions").fetchone()[0], 1)

    def test_persistent_failed_rows_rotate_and_retry_without_starving_later_capture(self):
        missing = self.retained("first")
        missing.unlink()
        self.retained("second")
        self.assertEqual(self.run_batch(limit=1)["failed"], 1)
        self.assertEqual(self.run_batch(limit=1)["published"], 1)
        self.assertTrue(self.publication("second").exists())
        self.assertEqual(self.run_batch(limit=1)["failed"], 1)
        missing.write_bytes(b"synthetic retained bytes")
        missing.chmod(0o444)
        self.assertEqual(self.run_batch(limit=1)["published"], 1)
        self.assertTrue(self.publication("first").exists())

    def test_abandoned_staging_blocks_growth_and_preserves_evidence(self):
        self.retained()
        self.staging.mkdir(mode=0o700)
        abandoned = self.staging / "capture-interrupted"
        abandoned.mkdir(mode=0o700)
        marker = abandoned / "partial"
        marker.write_bytes(b"recovery evidence")
        with self.assertRaisesRegex(exporter.ExportError, "abandoned staging requires review"):
            self.run_batch()
        self.assertEqual(marker.read_bytes(), b"recovery evidence")
        self.assertEqual(list(self.staging.iterdir()), [abandoned])
        self.assertFalse(self.publication().exists())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = exporter.main(["--database", str(self.database), "--source-root", str(self.source),
                                    "--published-root", str(self.published), "--staging-root", str(self.staging)])
        self.assertEqual(result, 2)
        self.assertEqual(json.loads(output.getvalue()), {"error": "abandoned_staging_requires_review"})

    def test_committed_wal_row_copy_is_verified_and_source_unchanged(self):
        content = b"synthetic data\x00" * 200000
        source = self.retained(content=content)
        before = source.stat()
        # The writer stays open: the committed row can still be in the WAL.
        self.assertTrue(Path(str(self.database) + "-wal").exists())
        self.assertEqual(self.run_batch(), {"published": 1, "skipped": 0, "failed": 0})
        output = self.publication()
        self.assertEqual(output.read_bytes(), content)
        self.assertEqual(source.read_bytes(), content)
        self.assertEqual((source.stat().st_ino, source.stat().st_mtime_ns,
                          source.stat().st_mode, source.stat().st_nlink),
                         (before.st_ino, before.st_mtime_ns, before.st_mode, before.st_nlink))
        self.assertNotEqual(output.stat().st_ino, source.stat().st_ino)
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o444)
        metadata = json.loads(output.parents[2].joinpath("metadata.json").read_text())
        self.assertEqual(metadata["capture_confidence"], exporter.CONFIDENCE)
        self.assertEqual(metadata["sha256"], hashlib.sha256(content).hexdigest())
        self.assertNotIn("local", metadata)
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_overwrites_keep_distinct_history_and_no_delete_propagation(self):
        first = self.retained("old", n=1, content=b"first")
        second = self.retained("new", n=2, content=b"second")
        self.assertEqual(self.run_batch()["published"], 2)
        first.unlink()
        second.unlink()
        # Repeated exports do not need the originals once valid copies exist.
        self.assertEqual(self.run_batch(), {"published": 0, "skipped": 2, "failed": 0})
        self.assertEqual(self.publication("old").read_bytes(), b"first")
        self.assertEqual(self.publication("new").read_bytes(), b"second")

    def test_uncommitted_rows_null_ids_and_orphan_files_are_not_observed(self):
        self.retained("committed")
        self.retained(None)
        self.retained("uncommitted", commit=False)
        orphan = self.source / "not-in-database"
        orphan.write_bytes(b"never inspect")
        self.assertEqual(self.run_batch(), {"published": 1, "skipped": 0, "failed": 0})
        self.assertEqual({p.name for p in (self.published / "History").iterdir()}, {"committed"})
        self.db.rollback()

    def test_hash_and_size_mismatch_fail_without_publication(self):
        self.retained("wrong-hash", digest="0" * 64)
        self.retained("wrong-size")
        self.db.execute("UPDATE versions SET size=size+1 WHERE capture_id='wrong-size'")
        self.db.commit()
        self.assertEqual(self.run_batch(), {"published": 0, "skipped": 0, "failed": 2})
        self.assert_unpublished("wrong-hash")
        self.assert_unpublished("wrong-size")

    def test_catalog_path_escapes_are_refused(self):
        self.retained("escape-output", path="../escape.bin")
        self.retained("absolute-output", path="/escape.bin")
        self.retained("escape-source", local=self.root / "outside.bin")
        self.db.execute("UPDATE versions SET local=? WHERE capture_id='escape-source'",
                        (str(self.source / ".." / "outside.bin"),))
        self.db.commit()
        self.assertEqual(self.run_batch()["failed"], 3)
        self.assertEqual(list((self.published / "History").iterdir()), [])
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_symlink_parent_symlink_leaf_hardlink_and_fifo_are_refused(self):
        payload = b"synthetic data"
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "file").write_bytes(payload)
        (self.source / "parent-link").symlink_to(outside, target_is_directory=True)
        (self.source / "leaf-link").symlink_to(outside / "file")
        os.link(outside / "file", self.source / "hard-link")
        os.mkfifo(self.source / "fifo")
        for capture, local in (("parent", "parent-link/file"), ("leaf", "leaf-link"),
                               ("hard", "hard-link"), ("pipe", "fifo")):
            self.db.execute("INSERT INTO versions VALUES (?, 'file', 1, ?, ?, ?)",
                            (capture, str(self.source / local), len(payload),
                             hashlib.sha256(payload).hexdigest()))
        self.db.commit()
        self.assertEqual(self.run_batch(), {"published": 0, "skipped": 0, "failed": 4})
        self.assertEqual(list((self.published / "History").iterdir()), [])
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_failure_before_rename_keeps_everything_unpublished(self):
        self.retained()
        with mock.patch.object(exporter, "_rename_no_replace", side_effect=OSError("private detail")):
            self.assertEqual(self.run_batch(), {"published": 0, "skipped": 0, "failed": 1})
        self.assert_unpublished()
        self.assertEqual(self.run_batch()["published"], 1)

    def test_conflicting_manifest_is_never_overwritten(self):
        self.retained()
        self.run_batch()
        manifest = self.published / "History" / "capture-one" / "metadata.json"
        manifest.chmod(0o644)
        different = json.loads(manifest.read_text())
        different["sha256"] = "0" * 64
        manifest.write_text(json.dumps(different))
        manifest.chmod(0o444)
        before = manifest.read_bytes()
        self.assertEqual(self.run_batch(), {"published": 0, "skipped": 0, "failed": 1})
        self.assertEqual(manifest.read_bytes(), before)

    def test_empty_destination_is_not_replaced_even_if_created_during_publish(self):
        self.retained()
        original = exporter._rename_no_replace
        destination = self.published / "History" / "capture-one"

        def race(*args):
            destination.mkdir()
            original(*args)

        with mock.patch.object(exporter, "_rename_no_replace", side_effect=race):
            self.assertEqual(self.run_batch()["failed"], 1)
        self.assertTrue(destination.is_dir())
        self.assertEqual(list(destination.iterdir()), [])
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_published_symlinks_extra_files_and_writable_payload_conflict(self):
        for name in ("linked", "extra", "writable"):
            self.retained(name)
        self.run_batch()
        linked = self.publication("linked")
        linked.unlink()
        linked.symlink_to(self.source / "linked")
        extra = self.published / "History" / "extra" / "extra-file"
        extra.write_bytes(b"not a committed export")
        self.publication("writable").chmod(0o644)
        self.assertEqual(self.run_batch(), {"published": 0, "skipped": 0, "failed": 3})
        self.assertTrue(linked.is_symlink())
        self.assertTrue(extra.exists())

    def test_batch_limit_progresses_past_previous_publications(self):
        for number in range(3):
            self.retained("capture-" + str(number))
        self.assertEqual(self.run_batch(limit=1), {"published": 1, "skipped": 0, "failed": 0})
        self.assertEqual(self.run_batch(limit=1), {"published": 1, "skipped": 0, "failed": 0})
        self.assertEqual(self.run_batch(limit=1), {"published": 1, "skipped": 0, "failed": 0})
        self.assertEqual(self.run_batch(limit=1), {"published": 0, "skipped": 3, "failed": 0})

    def test_public_staging_overlap_and_root_symlink_are_refused(self):
        self.retained()
        with self.assertRaises(exporter.ExportError):
            exporter.export_batch(self.database, self.source, self.published,
                                  self.published / "staging")
        alias = self.root / "alias"
        alias.symlink_to(self.source, target_is_directory=True)
        with self.assertRaises(exporter.ExportError):
            exporter.export_batch(self.database, alias, self.published, self.staging)
        self.staging.mkdir(exist_ok=True)
        self.staging.chmod(0o755)
        with self.assertRaises(exporter.ExportError):
            self.run_batch()

    def test_lock_blocks_export_and_cli_errors_never_print_private_paths(self):
        self.retained()
        lock = self.root / "control" / "export.lock"
        lock.parent.mkdir()
        with lock.open("w") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            with self.assertRaises(exporter.ExportError):
                self.run_batch(lock_file=lock)
        output = io.StringIO()
        args = ["--database", str(self.root / "private-missing-database"),
                "--source-root", str(self.source), "--published-root", str(self.published),
                "--staging-root", str(self.staging)]
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = exporter.main(args)
        self.assertEqual(result, 2)
        self.assertEqual(output.getvalue(), '{"error":"export_unavailable"}\n')


if __name__ == "__main__":
    unittest.main()
