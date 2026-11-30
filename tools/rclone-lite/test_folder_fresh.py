"""Exercise fresh-only preservation and file layout without installing on the host."""
import os
import sqlite3
import types
from contextlib import ExitStack, closing
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import folder_fresh as fresh


class FreshTests(unittest.TestCase):
    def test_existing_or_dangling_target_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            image = root / "piusb.img"
            image.write_bytes(b"previous image")
            link = root / "dangling"
            link.symlink_to(root / "missing")
            for item in (image, link):
                with self.assertRaises(ValueError):
                    fresh.empty_target([item])
            self.assertEqual(image.read_bytes(), b"previous image")
            self.assertTrue(link.is_symlink())

    def test_wrong_hardware_stops_before_mutation(self):
        with patch("preflight.inspect", return_value={"supported_target":False}), \
                patch.object(fresh, "manager") as manager, patch.object(fresh, "directory") as directory:
            with self.assertRaises(ValueError):
                fresh.provision()
            manager.assert_not_called()
            directory.assert_not_called()

    @unittest.skipUnless(shutil.which("bwrap") and os.geteuid() != 0, "requires unprivileged Linux user namespaces")
    def test_fresh_file_layout_inside_private_root(self):
        checkout = Path(__file__).resolve().parents[2]
        args = ["bwrap", "--unshare-all", "--die-with-parent", "--uid", "0", "--gid", "0",
                "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
                "--proc", "/proc", "--dev", "/dev", "--dir", "/var/lib", "--dir", "/etc/systemd/system",
                "--dir", "/opt", "--dir", "/mnt", "--dir", "/tmp", "--ro-bind", str(checkout), "/src",
                "--chdir", "/src/tools/rclone-lite", "/usr/bin/python3", "-B", "test_folder_fresh.py", "--layout"]
        subprocess.run(args, check=True, timeout=15)
        args[-1] = "--provision"
        subprocess.run(args, check=True, timeout=15)


def layout():
    assert os.getuid() == 0 and Path("/proc/self/uid_map").read_text().split()[2] == "1"
    sys.path.insert(0, str(fresh.PI))
    import installer
    fresh.prepare_layout(0, 0)
    fresh.install_capture_and_units(installer.BACKUP_UNIT)
    assert (fresh.CAPTURE / "cloudstick_service.py").read_bytes() == (fresh.PI / "cloudstick_service.py").read_bytes()
    assert (fresh.UNITS / "cloudstick.service.d/capture-only.conf").read_text() == (
        "[Service]\nEnvironment=CLOUDSTICK_CAPTURE_ONLY=1\n")
    subprocess.run([sys.executable, "-IBS", "-c", "import sys;sys.path.insert(0,'/opt/cloudstick-lite');"
                    "import live_export;assert 'OpenFile=/var:host-var:read-only' in live_export.unit_definition()"],
                   check=True)
    for unit, pin in fresh.live_export.READER_HASHES.items():
        fresh.live_export.checked_base(fresh.UNITS / unit, pin)
    assert (fresh.DATA / "config/rclone.conf").read_bytes() == b""
    assert not (fresh.APP / "gui.py").exists()
    assert not (fresh.APP / "catalog_launcher.py").exists()
    assert not list((fresh.DATA / "published/History").iterdir())
    with unittest.TestCase().assertRaises(FileExistsError):
        fresh.prepare_layout(0, 0)


def provision_simulation():
    # Namespace contains no host devices, boot files, manager, network or accounts.
    assert os.getuid() == 0 and Path("/proc/self/uid_map").read_text().split()[2] == "1"
    sys.path.insert(0, str(fresh.PI))
    import setup_wizard
    for d in ("/boot/firmware", "/var/backups"):
        Path(d).mkdir(parents=True)
    for d in ("/", "/var", "/var/lib", "/var/backups", "/etc", "/etc/systemd", "/etc/systemd/system",
              "/opt", "/mnt", "/boot", "/boot/firmware"):
        Path(d).chmod(0o755)
    Path("/etc/rpi-issue").write_text("synthetic Raspberry Pi OS")
    boot = Path("/boot/firmware/config.txt")
    boot.write_text("# synthetic boot settings\n")
    actions = []
    def manager(*args):
        actions.append(args)
        if args == ("start", fresh.CAPTURE_UNIT):
            with closing(sqlite3.connect(fresh.live_export.DATABASE)) as db:
                db.execute("create table versions(capture_id text)")
    def publisher(*args):
        actions.append(args)
        if args == ("--initialize", "production"):
            fresh.live_export.initialize(fresh.live_export.CUTOFF, "production")
    def lookup(kind):
        if ("useradd",) not in actions:
            raise KeyError(kind)
        return types.SimpleNamespace(pw_uid=0, pw_gid=0)
    def simulate(cmd, **kwargs):
        if cmd[0] == "systemctl" and cmd[1] == "show":
            return types.SimpleNamespace(returncode=4, stdout="not-found")
        if cmd[0] in ("useradd", "mkfs.vfat"):
            actions.append((cmd[0],))
            return types.SimpleNamespace(returncode=0)
        raise AssertionError(cmd)
    with ExitStack() as stack:
        mock = lambda *args, **kw: stack.enter_context(patch(*args, **kw))
        mock("preflight.inspect", return_value={"supported_target":True})
        mock("folder_fresh.subprocess.check_output", side_effect=["systemd 257", "arm64"])
        mock("folder_fresh.subprocess.run", side_effect=simulate)
        mock("folder_fresh.shutil.which", return_value="/synthetic-tool")
        mock("folder_fresh.pwd.getpwnam", side_effect=lookup)
        mock("folder_fresh.grp.getgrnam", side_effect=lookup)
        mock("builtins.input", return_value="FRESH")
        mock("setup_wizard.IMAGE_BYTES", 64 * 1024)
        mock("setup_wizard.RESERVE_BYTES", 4096)
        mock("folder_fresh.stage_binary", side_effect=lambda dest,*_: dest.write_bytes(b"synthetic binary"))
        mock("folder_fresh.manager", side_effect=manager)
        mock("folder_fresh.publisher", side_effect=publisher)
        mock("folder_fresh.os.sync")
        fresh.provision()
    assert fresh.IMAGE.stat().st_size == 65536
    assert (fresh.RECOVERY / "boot.before").read_bytes() == b"# synthetic boot settings\n"
    assert "dtoverlay=dwc2" in boot.read_text()
    assert fresh.live_export.load()["after_rowid"] == 0
    assert (fresh.RECOVERY / "capture-ready").exists()
    assert not (fresh.DATA / "published/History").is_symlink()
    assert ("enable", fresh.GADGET_UNIT, fresh.CAPTURE_UNIT, "cloudstick-lite-export.timer") in actions
    assert all("cloudstick-lite-gui.service" not in a and "cloudstick-lite-backup.timer" not in a
               for a in actions)
    with unittest.TestCase().assertRaises(ValueError):
        fresh.empty_target([fresh.IMAGE])


if __name__ == "__main__":
    if sys.argv[1:] == ["--layout"]:
        layout()
    elif sys.argv[1:] == ["--provision"]:
        provision_simulation()
    else:
        unittest.main()
