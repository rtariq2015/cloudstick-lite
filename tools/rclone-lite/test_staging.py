"""Reproducible unprivileged staging qualification; no real binary or systemd.

Run: python3 -m unittest discover -s tools/rclone-lite -p test_staging.py -v
This qualifies orchestration and preservation only, not Pi isolation or recovery.
"""

from contextlib import ExitStack, redirect_stdout
import io
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import install


class StagingTests(unittest.TestCase):
    def sandbox(self, root, stack):
        for name in ("APP", "DATA", "SETTINGS", "UNIT_DIRECTORY"):
            stack.enter_context(patch.object(install, name, root / name))
        install.UNIT_DIRECTORY.mkdir()
        stack.enter_context(patch.object(install, "inspect", return_value={
            "supported_target": True, "debian_architecture": "arm64",
            "free_bytes_on_var": 1024 ** 3}))
        fake_os = SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
        fake_os.geteuid = lambda: 0
        fake_os.chown = lambda *args: None
        stack.enter_context(patch.object(install, "os", fake_os))
        account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        stack.enter_context(patch.object(install.pwd, "getpwnam", side_effect=[KeyError(), account]))
        stack.enter_context(patch.object(install.grp, "getgrnam", side_effect=KeyError))
        stack.enter_context(patch.object(install, "known_image_path", return_value="/synthetic-image.img"))
        temporary_directory = tempfile.TemporaryDirectory
        stack.enter_context(patch.object(install.tempfile, "TemporaryDirectory",
            side_effect=lambda **kwargs: temporary_directory(dir=root)))
        stack.enter_context(patch.object(install, "extract_binary",
            side_effect=lambda archive, architecture, destination: destination.write_bytes(b"fake binary")))
        stack.enter_context(patch.object(install.subprocess, "check_output", return_value="rclone v1.76.0\n"))
        return stack.enter_context(patch.object(install.subprocess, "run"))

    def test_synthetic_stage_and_retry_preserve_existing_state(self):
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary)
            execute = self.sandbox(root, stack)
            archive = root / "fake.zip"
            archive.write_bytes(b"not an official archive; extraction is stubbed")
            output = io.StringIO()
            with redirect_stdout(output):
                install.stage(archive)
            self.assertEqual(json.loads(output.getvalue())["synthetic_versions_published"], 3)
            settings = install.SETTINGS / "controller.json"
            original = settings.read_bytes()
            self.assertFalse(json.loads(original)["enabled"])
            receipt_path = install.APP / "bin/rclone.receipt.json"
            receipt = json.loads(receipt_path.read_text())
            self.assertEqual(receipt, {"schema_version": 1, "version": "rclone v1.76.0",
                                      "size": len(b"fake binary"),
                                      "sha256": hashlib.sha256(b"fake binary").hexdigest()})
            self.assertEqual(receipt_path.stat().st_mode & 0o777, 0o644)

            self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
            self.assertEqual(len(list(install.UNIT_DIRECTORY.iterdir())), 5)
            for unit in install.UNITS:
                if unit.endswith(".service"):
                    self.assertIn("InaccessiblePaths=-/synthetic-image.img", (install.UNIT_DIRECTORY / unit).read_text())
            calls = [call.args[0] for call in execute.call_args_list]
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[-1], ["systemctl", "daemon-reload"])
            execute.reset_mock()
            with self.assertRaisesRegex(ValueError, "already exists"):
                install.stage(archive)
            execute.assert_not_called()
            self.assertEqual(settings.read_bytes(), original)

    def test_restrictive_umask_preserves_service_access_and_private_directories(self):
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary)
            self.sandbox(root, stack)
            archive = root / "fake.zip"
            archive.write_bytes(b"stubbed archive")
            previous = os.umask(0o077)
            try:
                with redirect_stdout(io.StringIO()):
                    install.stage(archive)
            finally:
                os.umask(previous)
            expected = {install.APP: 0o755, install.APP / "bin": 0o755,
                        install.DATA: 0o750, install.SETTINGS: 0o750}
            for name in ("published", "locks"):
                expected[install.DATA / name] = 0o750
            for name in ("staging", "control", "config", "fixtures"):
                expected[install.DATA / name] = 0o700
            for path, mode in expected.items():
                self.assertEqual(path.stat().st_mode & 0o777, mode, str(path))
            published = install.DATA / "published"
            for path in published.rglob("*"):
                if path.is_dir():
                    self.assertEqual(path.stat().st_mode & 0o777, 0o755, str(path))
            self.assertEqual((install.SETTINGS / "controller.json").stat().st_mode & 0o777, 0o640)
            self.assertEqual((install.DATA / "config/rclone.conf").stat().st_mode & 0o777, 0o600)

    def test_missing_unit_refused_before_identity_or_paths(self):
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary)
            execute = self.sandbox(root, stack)
            stack.enter_context(patch.object(install, "HERE", root))
            stack.enter_context(patch.object(install, "FILES", ()))
            with self.assertRaisesRegex(ValueError, "Incomplete unit"):
                install.stage(root / "unused.zip")
            execute.assert_not_called()
            self.assertFalse(install.APP.exists())
            self.assertFalse(install.DATA.exists())


if __name__ == "__main__":
    unittest.main()
