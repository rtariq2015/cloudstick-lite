#!/usr/bin/env python3
"""Stage an isolated synthetic preview on the existing Pi. Never wipe or cut over."""

import argparse
import configparser
import grp
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import subprocess
import tempfile
import zipfile

from download_rclone import VERSION, SHA256, archive_name, digest
from export_committed import export_batch, ExportError
from preflight import inspect
from binary_receipt import write_receipt
from synthetic_fixture import create as create_fixture

HERE = Path(__file__).resolve().parent
APP = Path("/opt/cloudstick-lite")
DATA = Path("/var/lib/cloudstick-lite")
SETTINGS = Path("/etc/cloudstick-lite")
UNIT_DIRECTORY = Path("/etc/systemd/system")
IDENTITY = "cloudstick-lite"
FILES = ("reader_view.py", "live_export.py", "live_launcher.py", "unit_guard.py", "live-export.conf.in", "binary_receipt.py", "backup.py", "gui.py", "file_server.py", "check_bind_guard.py", "export_committed.py", "preflight.py", "synthetic_fixture.py")
UNITS = ("cloudstick-lite-gui.service", "cloudstick-lite-backup.service",
         "cloudstick-lite-backup.timer", "cloudstick-lite-export.service", "cloudstick-lite-export.timer")


def known_image_path():
    # Read only the image setting; never print configuration or inspect image bytes.
    config = configparser.ConfigParser(interpolation=None)
    try:
        with Path("/etc/cloudstick/cloudstick.conf").open(encoding="utf-8") as stream:
            config.read_file(stream)
        image = config.get("cloudstick", "image", fallback="/piusb.img")
    except (OSError, UnicodeError, configparser.Error):
        raise ValueError("Existing image configuration is unreadable.") from None
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", image) or ".." in Path(image).parts:
        raise ValueError("Image path needs explicit systemd escaping before staging.")
    return image


def extract_binary(archive, architecture, destination):
    if digest(archive) != SHA256[architecture]:
        raise ValueError("Archive does not match the pinned official checksum.")
    member = f"rclone-v{VERSION}-linux-{architecture}/rclone"
    with zipfile.ZipFile(archive) as package:
        info = package.getinfo(member)
        if not 1_000_000 < info.file_size < 200_000_000:
            raise ValueError("Unexpected binary size.")
        with package.open(member) as source, destination.open("xb") as target:
            shutil.copyfileobj(source, target, 1024 * 1024)
    destination.chmod(0o755)


def write_private(path, content, gid):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
    path.chmod(0o640)
    os.chown(path, 0, gid)


def stage(archive):
    facts = inspect()
    if os.geteuid() != 0:
        raise ValueError("Staging needs sudo on the physical Pi.")
    if not facts["supported_target"]:
        raise ValueError("Refusing installation: this is not a detected Pi Zero 2 W with supported Pi OS architecture.")
    architecture = {"arm64": "arm64", "armhf": "arm-v7"}[facts["debian_architecture"]]
    if facts["free_bytes_on_var"] < 512 * 1024 * 1024:
        raise ValueError("At least 512 MiB of free staging space is required; real retained-copy capacity is a later check.")
    reserved = [APP, DATA, SETTINGS] + [UNIT_DIRECTORY / unit for unit in UNITS]
    if any(path.exists() or path.is_symlink() for path in reserved):
        raise ValueError("A staging path already exists. Left intact; inspect partial/previous installation before retrying.")
    try:
        pwd.getpwnam(IDENTITY)
    except KeyError:
        pass
    else:
        raise ValueError("Reserved service identity already exists; refusing to reuse unknown privileges.")
    try:
        grp.getgrnam(IDENTITY)
    except KeyError:
        pass
    else:
        raise ValueError("Reserved service group already exists; refusing to reuse unknown membership.")
    image = known_image_path()
    for name in FILES:
        if not (HERE / name).is_file() or (HERE / name).is_symlink():
            raise ValueError("Incomplete source package.")
    # Validate every unit before creating the identity or any staging paths.
    units = {}
    for unit in UNITS:
        source = HERE / "systemd" / unit
        if source.is_symlink() or not source.is_file():
            raise ValueError("Incomplete unit package.")
        content = source.read_text(encoding="utf-8")
        if unit.endswith(".service"):
            if content.count("ProtectHome=yes\n") != 1:
                raise ValueError("Unit is missing its image isolation insertion point.")
            content = content.replace("ProtectHome=yes\n", f"ProtectHome=yes\nInaccessiblePaths=-{image}\n", 1)
        units[unit] = content
    # Copy to a private root-owned location before verifying/extracting. The working
    # system binary, original config, USB image, services and retained data stay intact.
    with tempfile.TemporaryDirectory(prefix="cloudstick-lite-stage-", dir="/opt") as temporary:
        private_archive = Path(temporary) / archive_name(architecture)
        shutil.copyfile(archive, private_archive)
        private_archive.chmod(0o600)
        binary = Path(temporary) / "rclone"
        extract_binary(private_archive, architecture, binary)
        version = subprocess.check_output([str(binary), "version"], text=True, timeout=10).splitlines()[0]
        if version != "rclone v1.76.0":
            raise ValueError("Unexpected binary version.")
        verified_checksum = digest(binary)
        subprocess.run(["useradd", "--system", "--user-group", "--home-dir", str(DATA / "config"),
                        "--no-create-home", "--shell", "/usr/sbin/nologin", IDENTITY], check=True)
        account = pwd.getpwnam(IDENTITY)
        uid, gid = account.pw_uid, account.pw_gid
        APP.mkdir(mode=0o755)
        APP.chmod(0o755)
        (APP / "bin").mkdir(mode=0o755)
        (APP / "bin").chmod(0o755)
        shutil.copyfile(binary, APP / "bin/rclone")
        (APP / "bin/rclone").chmod(0o755)
        write_receipt(APP / "bin/rclone", verified_checksum)
        for name in FILES:
            shutil.copyfile(HERE / name, APP / name)
            (APP / name).chmod(0o644)
    DATA.mkdir(mode=0o750)
    DATA.chmod(0o750)
    os.chown(DATA, 0, gid)
    for name, mode, owner in (("published", 0o750, 0), ("staging", 0o700, 0), ("locks", 0o750, 0),
                              ("control", 0o700, uid), ("config", 0o700, uid)):
        path = DATA / name
        path.mkdir(mode=mode)
        path.chmod(mode)
        os.chown(path, owner, gid)
    lock = DATA / "locks/export.lock"
    lock.touch(mode=0o660)
    lock.chmod(0o660)
    os.chown(lock, 0, gid)
    SETTINGS.mkdir(mode=0o750)
    SETTINGS.chmod(0o750)
    os.chown(SETTINGS, 0, gid)
    controller = {"enabled": False, "destination": "", "api_url": "http://127.0.0.1:5572",
                  "user": "cloudstick-owner", "password": secrets.token_urlsafe(32),
                  "source_root": str(DATA / "published"), "state_dir": str(DATA / "control"),
                  "export_lock": str(lock)}
    write_private(SETTINGS / "controller.json", json.dumps(controller, indent=2) + "\n", gid)
    remote_config = DATA / "config/rclone.conf"
    remote_config.write_text("[SavedCopies]\ntype = alias\nremote = /var/lib/cloudstick-lite/published\n")
    remote_config.chmod(0o600)
    os.chown(remote_config, uid, gid)
    create_fixture(DATA / "fixtures")
    result = export_batch(DATA / "fixtures/state.db", DATA / "fixtures/versions", DATA / "published",
                          DATA / "staging", lock_file=lock)
    if result != {"published": 3, "skipped": 0, "failed": 0}:
        raise ValueError("Synthetic publication did not pass; services remain stopped.")
    for unit in UNITS:
        content = units[unit]
        target = UNIT_DIRECTORY / unit
        with target.open("x") as stream:
            stream.write(content)
        target.chmod(0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    print(json.dumps({"result": "staged_synthetic_only", "services_started": False,
                      "scheduled_backups_enabled": False, "old_installation_changed": False,
                      "synthetic_versions_published": 3}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    try:
        stage(args.archive)
    except (OSError, ValueError, ExportError, subprocess.SubprocessError, zipfile.BadZipFile):
        raise SystemExit("Staging stopped. No existing installation was removed. Inspect the local preflight and any new cloudstick-lite paths before retrying.")


if __name__ == "__main__":
    main()
