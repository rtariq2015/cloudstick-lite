"""New-only bridge tests: synthetic SQLite/WAL and retained files, no devices."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import export_committed as exporter
import live_export as bridge
import reader_view


class LiveExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "state.db"
        self.retained = self.root / "retained"
        self.retained.mkdir()
        self.cutoff = self.root / "cutoff.json"
        self.published = self.root / "published"
        self.published.mkdir(mode=0o750)
        (self.published / "History").mkdir(mode=0o755)
        self.staging = self.published / reader_view.TRANSACTIONS
        self.staging.mkdir(mode=0o700)
        self.old = self.root / "staging"
        self.old.mkdir(mode=0o700)
        self.lock = self.root / "locks/export.lock"
        self.lock.parent.mkdir(mode=0o750)
        self.lock.touch(mode=0o660)
        self.db = sqlite3.connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE versions(capture_id text, path text, n integer, local text, size integer, sha256 text)")
        self.db.commit()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for module in (bridge, reader_view):
            for key, value in (("PUBLISHED", self.published), ("OLD_STAGE", self.old), ("LOCK", self.lock)):
                self.stack.enter_context(patch.object(module, key, value))
        self.stack.enter_context(patch.object(bridge, "DATABASE", self.database))
        self.stack.enter_context(patch.object(bridge, "RETAINED", self.retained))
        self.stack.enter_context(patch.object(bridge, "CUTOFF", self.cutoff))
        # Only root ownership/protected namespace is simulated; no-follow file
        # opens, modes, SQLite transactions, fsync and publication remain real.
        self.stack.enter_context(patch.object(bridge, "private_parent", side_effect=lambda path: exporter._directory(path.parent)))
        real_fstat = os.fstat
        proxy = SimpleNamespace(**{key: getattr(os, key) for key in dir(os)})
        def info(fd):
            result = real_fstat(fd)
            values = {key: getattr(result, key) for key in dir(result) if key.startswith("st_")}
            values["st_uid"] = 0
            return SimpleNamespace(**values)
        proxy.fstat, proxy.geteuid = info, lambda: 0
        self.stack.enter_context(patch.object(bridge, "os", proxy))

    def insert(self, capture, path, payload=b"SYNTHETIC ONLY"):
        retained = self.retained / capture
        retained.write_bytes(payload)
        retained.chmod(0o444)
        self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?)", (
            capture, path, 1, str(retained), len(payload), hashlib.sha256(payload).hexdigest()))
        self.db.commit()
        return retained

    def batch(self):
        selection = bridge.load(self.cutoff)
        return exporter.export_batch(self.database, self.retained, self.published, self.staging,
                                     selection=selection, lock_file=self.lock, limit=20)

    def test_cutoff_excludes_historic_payloads_and_later_ticks_publish_automatically(self):
        historical = self.insert("historic", "synthetic-old.bin")
        historical.unlink()  # Would fail if old rows were attempted.
        initial = bridge.initialize(self.cutoff, "production")
        self.assertEqual(initial["after_rowid"], 1)
        self.assertEqual(self.cutoff.stat().st_mode & 0o777, 0o600)
        self.insert("first", "synthetic-new.bin")
        self.assertEqual(self.batch(), {"published": 1, "skipped": 0, "failed": 0})
        self.insert("second", "nested/synthetic-next.bin")
        self.assertEqual(self.batch(), {"published": 1, "skipped": 1, "failed": 0})
        self.assertEqual({path.name for path in (self.published / "History").iterdir()}, {"first", "second"})
        self.assertEqual(bridge.load(self.cutoff), initial)

    def test_qualification_filters_two_exact_paths_in_sql_before_row_fetch(self):
        self.insert("historic", "synthetic-before.bin")
        bridge.initialize(self.cutoff, "qualification")
        for number, path in enumerate(bridge.QUALIFICATION_PATHS):
            self.insert("allowed-" + str(number), path)
        ignored = self.insert("excluded", "synthetic-other-new.bin")
        ignored.unlink()
        traces = []
        connect = exporter.sqlite3.connect
        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(traces.append)
            return db
        with patch.object(exporter.sqlite3, "connect", side_effect=traced):
            self.assertEqual(self.batch(), {"published": 2, "skipped": 0, "failed": 0})
        query = next(sql for sql in traces if "AS export_rowid" in sql)
        self.assertIn("rowid > 1", query)
        self.assertIn("path IN (", query)
        for path in bridge.QUALIFICATION_PATHS:
            self.assertIn(path, query)
        self.assertEqual({path.name for path in (self.published / "History").iterdir()}, {"allowed-0", "allowed-1"})

    def test_replaced_catalog_or_retained_root_stops_before_publication(self):
        bridge.initialize(self.cutoff, "production")
        original = self.database.with_suffix(".saved")
        self.database.rename(original)
        self.database.write_bytes(b"replacement catalog")
        with self.assertRaises(exporter.ExportError):
            self.batch()
        self.assertEqual(list((self.published / "History").iterdir()), [])
        self.database.unlink()
        original.rename(self.database)
        self.retained.rename(self.root / "retained-saved")
        self.retained.mkdir()
        with self.assertRaises(exporter.ExportError):
            self.batch()
        self.assertEqual(list((self.published / "History").iterdir()), [])

    def test_missing_invalid_writable_or_symlink_cutoff_never_resets(self):
        with self.assertRaises(OSError):
            bridge.load(self.cutoff)
        bridge.initialize(self.cutoff, "production")
        original = self.cutoff.read_bytes()
        with self.assertRaises(FileExistsError):
            bridge.initialize(self.cutoff, "qualification")
        self.assertEqual(self.cutoff.read_bytes(), original)
        for value in ({}, dict(json.loads(original), after_rowid=-1), dict(json.loads(original), mode="other")):
            self.cutoff.write_text(json.dumps(value))
            with self.assertRaises(exporter.ExportError):
                bridge.load(self.cutoff)
        self.cutoff.write_bytes(original)
        self.cutoff.chmod(0o640)
        with self.assertRaises(exporter.ExportError):
            bridge.load(self.cutoff)
        self.cutoff.chmod(0o600)
        saved = self.root / "saved-cutoff"
        self.cutoff.rename(saved)
        self.cutoff.symlink_to(saved)
        with self.assertRaises(OSError):
            bridge.load(self.cutoff)

    def test_catalog_regression_and_retained_symlinks_fail_closed(self):
        self.insert("old", "old.bin")
        bridge.initialize(self.cutoff, "production")
        self.db.execute("DELETE FROM versions")
        self.db.commit()
        with self.assertRaisesRegex(exporter.ExportError, "regressed"):
            self.batch()
        self.insert("new", "new.bin")
        payload = self.insert("newer", "newer.bin")
        payload.unlink()
        payload.symlink_to(self.retained / "new")
        self.assertEqual(self.batch()["failed"], 1)

    def test_new_publications_flow_into_existing_backup_snapshot(self):
        from backup import Controller
        from test_backup import FakeRC, FakeClock
        bridge.initialize(self.cutoff, "qualification")
        for number, path in enumerate(bridge.QUALIFICATION_PATHS):
            self.insert("capture-" + str(number), path)
        self.batch()
        clock = FakeClock()
        rc = FakeRC()
        state = self.root / "backup-state"
        state.mkdir(mode=0o700)
        # Local unprivileged stand-in for the independently qualified History bind.
        view = self.root / "reader"
        shutil.copytree(self.published / "History", view / "History")
        config = {"enabled": True, "destination": "drive:CloudStick-Lite", "user": "synthetic", "password": "synthetic",
                  "source_root": str(view), "state_dir": str(state)}
        result = Controller(config, rc, clock=clock, sleep=clock.sleep).run()
        self.assertEqual(result["outcome"], "verified")
        self.assertEqual(result["counters"]["verified_files"], 4)

    def test_mismatched_mount_ids_stop_before_payload_or_cursor(self):
        bridge.initialize(self.cutoff, "production")
        self.insert("synthetic", "new.bin")
        with patch.object(exporter, "_mount_id", side_effect=[1, 2]), patch.object(exporter, "_publish") as copy:
            with self.assertRaisesRegex(exporter.ExportError, "mount identities"):
                self.batch()
            copy.assert_not_called()
        self.assertEqual(self.lock.read_bytes(), b"")

    def test_legacy_and_private_staging_evidence_survives(self):
        bridge.initialize(self.cutoff, "production")
        for directory in (self.old, self.staging):
            evidence = directory / "capture-interrupted"
            evidence.mkdir()
            with self.assertRaisesRegex(exporter.ExportError, "staging requires review"):
                self.batch()
            self.assertTrue(evidence.is_dir())
            evidence.rmdir()

    def test_prepare_private_directory_requires_loaded_guards_and_empty_old_stage(self):
        self.staging.rmdir()
        history_inode = (self.published / "History").stat().st_ino
        with patch.object(bridge, "stopped_for_layout") as stopped, patch.object(bridge, "verify_unit") as verify:
            verify.side_effect = exporter.ExportError("missing reader")
            with self.assertRaises(exporter.ExportError):
                bridge.prepare_transactions()
            self.assertFalse(self.staging.exists())
            verify.side_effect = None
            evidence = self.old / "capture-previous"
            evidence.mkdir()
            with self.assertRaises(exporter.ExportError):
                bridge.prepare_transactions()
            self.assertTrue(evidence.exists())
            evidence.rmdir()
            bridge.prepare_transactions()
            self.assertEqual(self.staging.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.published / "History").stat().st_ino, history_inode)
            with self.assertRaises(exporter.ExportError):
                bridge.prepare_transactions()
            self.assertEqual(stopped.call_count, 4)

    def unit_fixture(self):
        base = self.root / "cloudstick-lite-export.service"
        original = Path(__file__).with_name("systemd").joinpath("cloudstick-lite-export.service").read_text()
        base.write_text(original.replace("ProtectHome=yes\n", "ProtectHome=yes\nInaccessiblePaths=-/srv/scanner/active.img\n"))
        base.chmod(0o644)
        dropin = self.root / "cloudstick-lite-export.service.d/live-export.conf"
        self.stack.enter_context(patch.object(bridge, "BASE_UNIT", base))
        self.stack.enter_context(patch.object(bridge, "UNIT_DROPIN", dropin))
        # Template source permissions in a checkout depend on developer umask.
        template = self.root / "live-export.conf.in"
        template.write_bytes(Path(__file__).with_name("live-export.conf.in").read_bytes())
        template.chmod(0o644)
        self.stack.enter_context(patch.object(bridge, "UNIT_TEMPLATE", template))
        command = self.stack.enter_context(patch.object(bridge.subprocess, "run", return_value=SimpleNamespace(
            returncode=0, stdout="Id=cloudstick-lite-export.service\nNames=cloudstick-lite-export.service\nFollowing=\nSourcePath=\nFragmentPath=" + str(base) + "\nDropInPaths=\nActiveState=inactive\n")))
        def metadata(args, **kwargs):
            if "--property=UnitPath" in args:
                return SimpleNamespace(returncode=0, stdout="UnitPath=" + str(self.root))
            if args[2].endswith(".timer"):
                return SimpleNamespace(returncode=0, stdout="ActiveState=inactive")
            return command.return_value
        command.side_effect = metadata
        return base, dropin, command

    def test_generated_unit_preserves_custom_image_and_other_denials(self):
        _, dropin, command = self.unit_fixture()
        bridge.prepare_unit()
        content = dropin.read_text()
        self.assertIn("-/srv/scanner/active.img", content)
        for token in ("-/etc/cloudstick", "-/run/cloudstick", "-/mnt", "-/media", "-/piusb.img"):
            self.assertIn(token, content)
        for token in ("-/var/backups/cloudstick", "/etc/cloudstick-lite/controller.json",
                      "/var/lib/cloudstick-lite/config", "/var/lib/cloudstick-lite/control"):
            self.assertIn(token, content)
        self.assertNotIn("-/var/cloudstick ", content)
        self.assertIn("TemporaryFileSystem=/var/cloudstick:ro", content)
        self.assertIn("BindReadOnlyPaths=/var/cloudstick/state.db", content)
        self.assertIn("BindReadOnlyPaths=/var/cloudstick/versions", content)
        self.assertNotIn("BindPaths=", content)
        self.assertEqual(dropin.stat().st_mode & 0o777, 0o644)
        self.assertEqual(command.call_count, 3)  # Unit, manager paths, timer; never activation.

    def test_unknown_base_or_loaded_or_unloaded_overrides_are_refused(self):
        base, dropin, command = self.unit_fixture()
        original = base.read_bytes()
        base.write_bytes(original + b"ReadWritePaths=/unexpected\n")
        with self.assertRaises(exporter.ExportError):
            bridge.prepare_unit()
        self.assertFalse(dropin.exists())
        base.write_bytes(original)
        original_info = command.return_value.stdout
        command.return_value.stdout = original_info.replace("DropInPaths=", "DropInPaths=/unexpected.conf")
        with self.assertRaises(exporter.ExportError):
            bridge.prepare_unit()
        command.return_value.stdout = original_info
        dropin.parent.mkdir(mode=0o755)
        marker = dropin.parent / "unloaded.conf"
        marker.write_text("preserve")
        with self.assertRaises(exporter.ExportError):
            bridge.prepare_unit()
        self.assertEqual(marker.read_text(), "preserve")
        self.assertFalse(dropin.exists())

    def test_wal_symlink_and_unapproved_cutoff_location_are_refused(self):
        with self.assertRaises(exporter.ExportError):
            bridge.initialize(self.root / "other-cutoff", "production")
        wal = Path(str(self.database) + "-wal")
        saved = self.root / "saved-wal"
        wal.rename(saved)
        wal.symlink_to(saved)
        with self.assertRaises(OSError):
            bridge.initialize(self.cutoff, "production")
        wal.unlink()
        saved.rename(wal)


if __name__ == "__main__":
    unittest.main()
