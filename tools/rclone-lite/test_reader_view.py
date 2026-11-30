"""Synthetic namespace records and protected manager layouts for live readers."""
import contextlib
import os
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import live_export as bridge
import reader_view as view
import unit_guard
from export_committed import ExportError, _directory


class ReaderTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.pub = self.root / "published"
        self.pub.mkdir(mode=0o750)
        self.history = self.pub / "History"
        self.history.mkdir(mode=0o755)
        for module, key, value in ((view, "PUBLISHED", self.pub), (view, "HISTORY", self.history),
                                   (view, "SYSTEM", self.root), (bridge, "BASE_UNIT", self.root / unit_guard.UNIT)):
            stack.enter_context(patch.object(module, key, value))

    def test_gui_archives_at_inspection_and_creation(self):
        base = self.root / view.READERS[0]
        base.touch()
        drop = self.root / (base.name + ".d") / view.READER_DROP
        drop.parent.mkdir()
        canonical = Path("/etc/systemd/system/cloudstick-lite-gui.service.d")
        self.assertEqual(unit_guard.GUI_DROPIN_DIRECTORY, canonical)
        self.stack.enter_context(patch.object(unit_guard, "GUI_DROPIN_DIRECTORY", drop.parent))
        self.stack.enter_context(patch.object(bridge, "private_parent", side_effect=lambda p: _directory(p.parent)))
        meta = {"Id": base.name, "Names": base.name, "FragmentPath": str(base), "DropInPaths": ""}
        self.stack.enter_context(patch.object(unit_guard, "show", side_effect=lambda unit, fields:
                                             meta if unit else {"UnitPath": str(self.root)}))
        owner = 0
        real_stat = os.stat
        def archive_stat(name, *, dir_fd, follow_symlinks):
            self.assertIs(follow_symlinks, False)
            info = real_stat(name, dir_fd=dir_fd, follow_symlinks=False)
            return SimpleNamespace(st_mode=info.st_mode, st_nlink=info.st_nlink, st_uid=owner)
        # Only ownership is simulated. Directory-FD lookups, modes and links are real.
        self.stack.enter_context(patch.object(unit_guard, "os", SimpleNamespace(
            stat=archive_stat, scandir=os.scandir, close=os.close)))
        def inspect():
            unit_guard.inspect(base, drop, lambda *_: self.fail("archive content read"),
                               lambda path: _directory(path.parent))
        def reject():
            with self.assertRaises(ExportError):
                inspect()
            with self.assertRaises(ExportError):
                bridge.write_dropin(drop, view.VIEW)
            self.assertFalse(drop.exists())

        names = ("cloud-config-probe", "diagnostic-successor", "diagnostic",
                 "gui-failure-probe", "invocation-probe")
        archives = [drop.parent / (name + ".conf.saved") for name in names]
        for path in archives:
            path.write_bytes(b"synthetic archive")
            path.chmod(0o644)
        inspect()
        path = archives[0]
        owner = 1001
        reject()
        owner = 0
        for mode in (0o600, 0o664, 0o4644):
            path.chmod(mode)
            reject()
        path.chmod(0o644)
        link = self.root / "other-link"
        os.link(path, link)
        reject()
        link.unlink()
        path.unlink()
        path.symlink_to(archives[1])
        reject()
        path.unlink()
        path.mkdir()
        reject()
        path.rmdir()
        path.write_bytes(b"synthetic archive")
        path.chmod(0o644)
        for name in ("unknown.conf.saved", "diagnostic.conf"):
            other = drop.parent / name
            other.touch()
            reject()
            other.unlink()
        meta["DropInPaths"] = str(path)
        with self.assertRaises(ExportError):
            inspect()
        meta["DropInPaths"] = ""
        # An identical name in a prefix override directory or a reader's other
        # manager load path must not inherit the canonical GUI exception.
        for directory in (self.root / "cloudstick-.service.d", self.root / "cloudstick-lite-backup.service.d"):
            directory.mkdir()
            misplaced = directory / path.name
            misplaced.touch(mode=0o644)
            with self.assertRaises(ExportError):
                bridge.write_dropin(directory / view.READER_DROP, view.VIEW)
            if directory.name == "cloudstick-.service.d":
                with self.assertRaises(ExportError):
                    inspect()
            misplaced.unlink()
            directory.rmdir()
        inspect()
        bridge.write_dropin(drop, view.VIEW)
        self.assertEqual(drop.read_text(), view.VIEW)
        self.assertTrue(all(a.read_bytes() == b"synthetic archive" for a in archives))

    def test_raw_preview_and_guarded_actual_reader(self):
        for unit in view.READERS:
            guard = self.root / (unit + ".d") / view.READER_DROP
            view.check_reader(unit, str(self.pub))
            stage = self.pub / view.TRANSACTIONS
            stage.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "guard required"):
                view.check_reader(unit, str(self.pub))
            stage.rmdir()
            guard.parent.mkdir()
            guard.write_text(view.VIEW)
            records = (f"21 8 0:9 / {self.pub} ro - tmpfs tmpfs ro\n"
                       f"22 21 8:1 /source/History {self.history} ro - ext4 /dev/test rw\n")
            with patch.object(Path, "read_text", return_value=records):
                view.check_reader(unit, str(self.pub))
                with self.assertRaises(ValueError):
                    view.check_reader(unit, str(self.root))
                stage.mkdir(mode=0o700)
                with self.assertRaises(ValueError):
                    view.check_reader(unit, str(self.pub))
                stage.rmdir()
            for bad in ("", records.splitlines()[0], records.replace(" ro -", " rw -"),
                        records.replace("tmpfs tmpfs", "ext4 disk"), records + records):
                with patch.object(Path, "read_text", return_value=bad), self.assertRaises(ValueError):
                    view.check_reader(unit, str(self.pub))

    def test_reset_refuses_additional_readonly_path_even_if_base_pin_is_updated(self):
        published = bridge.PUBLISHED
        base = self.root / view.READERS[0]
        text = (Path(__file__).with_name("systemd") / base.name).read_text()
        for directive in ("ReadOnlyPaths=/extra", "  ReadOnlyPaths = /extra", f"ReadOnlyPaths={published}"):
            changed = text + directive + "\n"
            base.write_text(changed.replace("ProtectHome=yes\n",
                                            "ProtectHome=yes\nInaccessiblePaths=-/test.img\n"))
            pin = bridge.hashlib.sha256(changed.encode()).hexdigest()
            with patch.dict(bridge.READER_HASHES, {base.name: pin}), \
                    patch.object(bridge, "root_file", side_effect=lambda p, mode: p.read_bytes()), \
                    patch.object(unit_guard, "inspect") as inspect, self.assertRaises(ExportError):
                bridge.reader_units(preparing=True)
            inspect.assert_not_called()

    def test_loaded_and_disk_reader_contracts_with_and_without_exact_fence(self):
        published = bridge.PUBLISHED
        history = published / "History"
        self.assertEqual(view.VIEW.splitlines(), ["[Service]", "ReadOnlyPaths=",
                         f"TemporaryFileSystem={published}:ro", f"BindReadOnlyPaths={history}"])
        paths = {}
        expected = {}
        for unit in view.READERS:
            base = self.root / unit
            source = Path(__file__).with_name("systemd") / unit
            text = source.read_text().replace("ProtectHome=yes\n", "ProtectHome=yes\nInaccessiblePaths=-/test.img\n")
            base.write_text(text)
            drop = base.with_name(unit + ".d") / view.READER_DROP
            drop.parent.mkdir()
            drop.write_text(view.VIEW)
            paths[unit] = [drop]
            expected[unit] = {
                "Id": unit, "Names": unit, "Following": "", "SourcePath": "", "FragmentPath": str(base),
                "ActiveState": "inactive", "TemporaryFileSystem": f"{published}:ro",
                "BindReadOnlyPaths": f"{history}:{history}:rbind", "BindPaths": "",
                "ReadOnlyPaths": "", "User": "cloudstick-lite", "Group": "cloudstick-lite",
                "CapabilityBoundingSet": "", "NoNewPrivileges": "yes", "ProtectSystem": "strict", "NeedDaemonReload": "no"}
            for key in ("ReadWritePaths", "InaccessiblePaths"):
                expected[unit][key] = " ".join(line.split("=", 1)[1] for line in text.splitlines()
                                                if line.startswith(key + "="))

        def metadata(unit, fields):
            if unit is None:
                return {"UnitPath": str(self.root)}
            return dict(expected[unit], DropInPaths=" ".join(map(str, paths[unit])))

        self.stack.enter_context(patch.object(bridge, "private_parent", side_effect=lambda path: _directory(path.parent)))
        self.stack.enter_context(patch.object(bridge, "root_file", side_effect=lambda path, mode: path.read_bytes()))
        self.stack.enter_context(patch.object(unit_guard, "show", side_effect=metadata))
        bridge.verify_readers()
        for unit in view.READERS:
            expected[unit]["ReadOnlyPaths"] = str(published)
            with self.assertRaises(ExportError):
                bridge.verify_readers()
            expected[unit]["ReadOnlyPaths"] = ""
        backup = view.READERS[1]
        fence = paths[backup][0].with_name("automatic-qualification.conf")
        fence.write_text(bridge.FENCE)
        with self.assertRaises(ExportError):
            bridge.verify_readers()  # Unloaded condition.
        paths[backup].append(fence)
        bridge.verify_readers()
        fence.write_text(bridge.FENCE + "[Service]\nReadWritePaths=/\n")
        with self.assertRaises(ExportError):
            bridge.verify_readers()
        paths[backup].pop()
        fence.unlink()
        for unit in view.READERS:
            expected[unit]["BindReadOnlyPaths"] = ""
            with self.assertRaises(ExportError):
                bridge.verify_readers()
            expected[unit]["BindReadOnlyPaths"] = f"{history}:{history}:rbind"
        paths[backup][0].unlink()
        with self.assertRaises(ExportError):
            bridge.verify_readers()
