"""Protected receipt tests use synthetic bytes and simulated root ownership."""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import binary_receipt
import gui
from backup import SafeError


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.binary = self.root / "app/bin/rclone"
        self.binary.parent.mkdir(parents=True)
        self.binary.parent.parent.chmod(0o755)
        self.binary.parent.chmod(0o755)
        self.binary.write_bytes(b"synthetic executable bytes; never executed")
        self.binary.chmod(0o755)
        self.digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        binary_receipt.write_receipt(self.binary, self.digest)
        self.receipt = self.binary.with_name(binary_receipt.RECEIPT)
        # Model a protected filesystem namespace rooted in this temporary tree.
        # Real no-follow opens, permissions, checksums and link counts still run.
        actual_open, actual_fstat = os.open, os.fstat
        self.untrusted_inode = None
        def opened(path, flags, *args, **kwargs):
            if path == "/":
                path = self.root
            return actual_open(path, flags, *args, **kwargs)
        def info(fd):
            result = actual_fstat(fd)
            values = {name: getattr(result, name) for name in dir(result) if name.startswith("st_")}
            values["st_uid"] = 1001 if result.st_ino == self.untrusted_inode else 0
            return SimpleNamespace(**values)
        proxy = SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
        proxy.open, proxy.fstat = opened, info
        self.os_patch = patch.object(binary_receipt, "os", proxy)
        self.os_patch.start()
        self.addCleanup(self.os_patch.stop)

    def verify(self):
        binary_receipt.verify(Path("/app/bin/rclone"))

    def test_valid_receipt_replaces_startup_version_subprocess(self):
        config = {"user": "synthetic", "password": "x" * 32, "source_root": "/var/lib/cloudstick-lite/published"}
        with patch.object(gui, "load_config", return_value=config), \
                patch.object(gui.subprocess, "run") as execute:
            command, environment = gui.invocation(Path("/app/bin/rclone"), Path("unused"), Path("/config/rclone.conf"))
        execute.assert_not_called()
        self.assertEqual(command[:2], ["/app/bin/rclone", "gui"])
        self.assertEqual(environment["RCLONE_RC_PASS"], config["password"])

    def test_modified_binary_and_receipt_digest_are_rejected(self):
        self.binary.write_bytes(b"tampered executable")
        with self.assertRaises(SafeError):
            self.verify()
        value = json.loads(self.receipt.read_text())
        value.update(size=self.binary.stat().st_size, sha256="0" * 64)
        self.receipt.write_text(json.dumps(value))
        with self.assertRaises(SafeError):
            self.verify()

    def test_missing_or_malformed_receipt_is_fail_closed(self):
        for content in (b"not json", b"{}", b"x" * 4097):
            self.receipt.write_bytes(content)
            with self.assertRaises(SafeError):
                self.verify()
        self.receipt.unlink()
        with self.assertRaises(SafeError):
            self.verify()

    def test_writable_files_directories_and_wrong_ownership_are_rejected(self):
        for path in (self.binary, self.receipt, self.binary.parent):
            mode = path.stat().st_mode & 0o777
            path.chmod(mode | 0o020)
            with self.assertRaises(SafeError):
                self.verify()
            path.chmod(mode)
            self.untrusted_inode = path.stat().st_ino
            with self.assertRaises(SafeError):
                self.verify()
            self.untrusted_inode = None

    def test_leaf_and_ancestor_symlinks_and_hardlinks_are_rejected(self):
        for path in (self.binary, self.receipt):
            saved = path.with_name(path.name + ".saved")
            path.rename(saved)
            path.symlink_to(saved.name)
            with self.assertRaises(SafeError):
                self.verify()
            path.unlink()
            saved.rename(path)
            link = path.with_name(path.name + ".link")
            os.link(path, link)
            with self.assertRaises(SafeError):
                self.verify()
            link.unlink()
        (self.root / "alias").symlink_to("app", target_is_directory=True)
        with self.assertRaises(SafeError):
            binary_receipt.verify(Path("/alias/bin/rclone"))

    def test_installer_receipt_refuses_unverified_copy_and_overwrite(self):
        with self.assertRaises(ValueError):
            binary_receipt.write_receipt(self.binary, "0" * 64)
        original = self.receipt.read_bytes()
        with self.assertRaises(FileExistsError):
            binary_receipt.write_receipt(self.binary, self.digest)
        self.assertEqual(self.receipt.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
