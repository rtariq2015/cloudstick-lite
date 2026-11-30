"""Fresh-card provisioning for the folder edition. Called by folder-install/install.py."""
import grp
import json
import os
from pathlib import Path
import pwd
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

from binary_receipt import write_receipt
from download_rclone import VERSION, digest
import live_export

HERE = Path(__file__).resolve().parent
PI = HERE.parents[1] / "pi"
CAPTURE = Path("/opt/cloudstick")
APP = Path("/opt/cloudstick-lite")
DATA = Path("/var/lib/cloudstick-lite")
CONF = Path("/etc/cloudstick-lite")
UNITS = Path("/etc/systemd/system")
IMAGE = Path("/piusb.img")
RECOVERY = Path("/var/backups/cloudstick-folder-fresh")
ENGINE = ("cloudstick_service.py", "appliance_runtime.py", "inventory_catalog.py",
          "progress.py", "desktop_mode.py", "upload_guard.py")
PUBLISHER = ("live_export.py", "live_launcher.py", "export_committed.py", "reader_view.py",
             "unit_guard.py", "binary_receipt.py", "backup.py", "live-export.conf.in")
BASE_UNITS = ("cloudstick-lite-export.service", "cloudstick-lite-export.timer",
              "cloudstick-lite-gui.service", "cloudstick-lite-backup.service",
              "cloudstick-lite-backup.timer")
CAPTURE_UNIT = "cloudstick.service"
GADGET_UNIT = "cloudstick-gadget.service"
ACCOUNT = "cloudstick-lite"
ARM64_EXEC_SHA = "ee07f4d157b53d7b3e4f428aa292b30c1958525eb43afa49291b9b6e988a0ea3"
GADGET = """[Unit]
Description=CloudStick USB mass storage
After=local-fs.target
Before=cloudstick.service
ConditionPathExists=/piusb.img
[Service]
Type=oneshot
RemainAfterExit=yes
ExecCondition=/usr/bin/python3 -B /opt/cloudstick/desktop_mode.py --allow-service-start
ExecStart=/sbin/modprobe dwc2
ExecStart=/sbin/modprobe g_mass_storage file=/piusb.img removable=1 stall=0
[Install]
WantedBy=multi-user.target
"""


def empty_target(paths):
    for path in paths:
        if os.path.lexists(path):
            raise ValueError(f"Fresh setup stopped at existing target {path}; use upgrade or recovery.")


def create_file(path, data, mode, uid=0, gid=0):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fchown(f.fileno(), uid, gid)
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())


def directory(path, mode, uid=0, gid=0):
    path.mkdir(mode=mode)
    os.chown(path, uid, gid)
    path.chmod(mode)


def manager(*args):
    subprocess.run(["systemctl", *args], check=True, timeout=120)


def stage_binary(destination, arch, archive, existing):
    if archive is None and existing and arch == "arm64" and digest(existing) == ARM64_EXEC_SHA:
        shutil.copyfile(existing, destination)
        destination.chmod(0o755)
        if digest(destination) != ARM64_EXEC_SHA:
            raise ValueError("Rclone binary changed during staging")
    else:
        from download_rclone import archive_name
        from install import extract_binary
        with tempfile.TemporaryDirectory() as scratch:
            sealed = Path(scratch) / archive_name(arch)
            if archive:
                shutil.copyfile(archive, sealed)
            else:
                subprocess.run([sys.executable, "-IB", str(HERE / "download_rclone.py"),
                                "--arch", arch, "--directory", scratch], check=True, timeout=200)
            extract_binary(sealed, arch, destination)
    version = subprocess.check_output([destination, "version"], text=True, timeout=10).splitlines()[0]
    if version != "rclone v" + VERSION:
        raise ValueError("Rclone version differs from the pinned release")


def prepare_layout(uid, gid):
    directory(APP, 0o755)
    directory(APP / "bin", 0o755)
    directory(DATA, 0o750, gid=gid)
    for name, mode, owner in (("published", 0o750, 0), ("staging", 0o700, 0),
                              ("locks", 0o750, 0), ("config", 0o700, uid), ("control", 0o700, uid)):
        directory(DATA / name, mode, owner, gid)
    directory(DATA / "published/History", 0o750, gid=gid)
    directory(CONF, 0o750, gid=gid)
    create_file(DATA / "locks/export.lock", b"", 0o660, gid=gid)
    create_file(DATA / "control/controller.lock", b"", 0o600, uid, gid)
    create_file(DATA / "config/rclone.conf", b"", 0o600, uid, gid)
    policy = dict(enabled=False, destination="", source_root=str(DATA / "published"),
                  state_dir=str(DATA / "control"), export_lock=str(DATA / "locks/export.lock"))
    create_file(CONF / "controller.json", json.dumps(policy).encode(), 0o640, gid=gid)
    for name in PUBLISHER:
        create_file(APP / name, (HERE / name).read_bytes(), 0o644)


def install_capture_and_units(backup_unit):
    directory(CAPTURE, 0o755)
    for name in ENGINE:
        create_file(CAPTURE / name, (PI / name).read_bytes(), 0o644)
    directory(Path("/etc/cloudstick"), 0o700)
    create_file(Path("/etc/cloudstick/cloudstick.conf"),
                b"[cloudstick]\nimage=/piusb.img\nquiet_seconds=15\npoll_seconds=10\n"
                b"rclone_remote=\ncloud_uploads_enabled=no\nremote_downloads_enabled=no\n", 0o600)
    directory(Path("/var/cloudstick"), 0o700)
    directory(Path("/var/cloudstick/versions"), 0o700)
    directory(Path("/mnt/cloudstick_ro"), 0o755)
    create_file(UNITS / CAPTURE_UNIT, backup_unit.encode(), 0o644)
    directory(UNITS / (CAPTURE_UNIT + ".d"), 0o755)
    create_file(UNITS / (CAPTURE_UNIT + ".d/capture-only.conf"),
                b"[Service]\nEnvironment=CLOUDSTICK_CAPTURE_ONLY=1\n", 0o644)
    create_file(UNITS / GADGET_UNIT, GADGET.encode(), 0o644)
    for name in BASE_UNITS:
        content = (HERE / "systemd" / name).read_text()
        if name.endswith(".service"):
            content = content.replace("ProtectHome=yes\n", "ProtectHome=yes\nInaccessiblePaths=-/piusb.img\n")
        create_file(UNITS / name, content.encode(), 0o644)
    # The publisher attests the historical reader fragments. Never enable either reader.
    fence = UNITS / "cloudstick-lite-backup.service.d"
    directory(fence, 0o755)
    create_file(fence / "automatic-qualification.conf", live_export.FENCE.encode(), 0o644)


def publisher(*args):
    # live_export attests its sibling template and every ancestor as root-owned.
    # Run the installed copy whose manifests and effective unit it will check.
    subprocess.run(["/usr/bin/python3", "-IBS", "-c",
                    "import sys;sys.path.insert(0,'/opt/cloudstick-lite');"
                    "import live_export;raise SystemExit(live_export.main())", *args],
                   check=True, timeout=60)


def wait_empty_catalog():
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            db = sqlite3.connect("file:/var/cloudstick/state.db?mode=ro", uri=True, timeout=.25)
            try:
                columns = {row[1] for row in db.execute("pragma table_info(versions)")}
                if "capture_id" in columns:
                    if db.execute("select 1 from versions limit 1").fetchone():
                        raise ValueError("Unexpected captured file before fresh USB exposure")
                    return
            finally:
                db.close()
        except sqlite3.OperationalError:
            pass
        time.sleep(.25)
    raise ValueError("Capture engine did not initialize its empty catalog")


def provision(archive=None):
    from preflight import inspect
    if os.geteuid() != 0 or not inspect()["supported_target"] or not Path("/etc/rpi-issue").is_file():
        raise ValueError("Fresh setup requires root on a Raspberry Pi Zero 2 W with Raspberry Pi OS")
    manager_version = subprocess.check_output(["systemctl", "--version"], text=True, timeout=10)
    if int(manager_version.splitlines()[0].split()[1]) < 253:
        raise ValueError("The existing isolated publisher needs systemd with OpenFile support (253+)")
    sys.path.insert(0, str(PI))
    import installer as original
    from setup_wizard import boot_configuration, create_image, IMAGE_BYTES, RESERVE_BYTES
    targets = [CAPTURE, APP, DATA, CONF, IMAGE, RECOVERY, Path("/etc/cloudstick"), Path("/var/cloudstick"),
               Path("/mnt/cloudstick_ro"), Path("/sys/module/g_mass_storage"),
               Path("/var/lib/cloudstick-desktop"), Path("/opt/cloudstick-setup")]
    units = (*BASE_UNITS, CAPTURE_UNIT, GADGET_UNIT, "cloudstick-remote.service",
             "cloudstick-health.service", "cloudstick-retained.service", "cloudstick-setup.service",
             "cloudstick-folder-backup.service", "cloudstick-folder-backup.timer")
    # All writes below start in root-controlled system directories.
    for parent in (CAPTURE.parent, DATA.parent, CONF.parent, UNITS, IMAGE.parent,
                   RECOVERY.parent, Path("/mnt"), Path("/var")):
        os.close(live_export.private_parent(parent / "new-entry"))
    empty_target(targets + [UNITS / name for name in units] + [UNITS / (name + ".d") for name in units])
    if any(Path("/sys/kernel/config/usb_gadget").glob("*")):
        raise ValueError("Existing USB gadget configuration requires review")
    for name in units:
        result = subprocess.run(["systemctl", "show", "-p", "LoadState", "--value", name],
                                capture_output=True, text=True, timeout=10)
        if result.stdout.strip() != "not-found" or result.returncode not in (0, 4):
            raise ValueError("Fresh service name is already reserved or manager is unavailable")
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(ACCOUNT)
        except KeyError:
            continue
        raise ValueError("Existing service identity requires upgrade review")
    arch = {"arm64":"arm64", "armhf":"arm-v7"}[subprocess.check_output(
        ["dpkg", "--print-architecture"], text=True, timeout=10).strip()]
    boot = Path("/boot/firmware/config.txt")
    if not boot.is_file():
        boot = Path("/boot/config.txt")
    if boot.is_symlink() or not boot.is_file() or boot.stat().st_uid != 0:
        raise ValueError("Missing or untrusted Raspberry Pi boot configuration")
    os.close(live_export.private_parent(boot))
    initial = boot.read_bytes()
    updated = boot_configuration(initial.decode()).encode()
    if shutil.disk_usage(IMAGE.parent).free < IMAGE_BYTES + RESERVE_BYTES:
        raise ValueError("Fresh 4 GiB image needs 8 GiB of free space")
    if input("Clean spare SD, USB data cable disconnected and independent power. Type FRESH to proceed: ") != "FRESH":
        raise ValueError("Fresh provisioning cancelled")
    with tempfile.TemporaryDirectory(prefix=".cloudstick-binary-", dir=APP.parent) as scratch:
        binary = Path(scratch) / "rclone"
        stage_binary(binary, arch, archive, shutil.which("rclone"))
        if not shutil.which("mkfs.vfat"):
            subprocess.run(["apt-get", "install", "-y", "dosfstools"], check=True, timeout=300)
        directory(RECOVERY, 0o700)
        create_file(RECOVERY / "boot.before", initial, 0o600)
        create_file(RECOVERY / "boot.path", str(boot).encode(), 0o600)
        subprocess.run(["useradd", "--system", "--user-group", "--no-create-home", "--shell",
                        "/usr/sbin/nologin", "--home-dir", str(DATA / "config"), ACCOUNT], check=True)
        account = pwd.getpwnam(ACCOUNT)
        prepare_layout(account.pw_uid, account.pw_gid)
        shutil.copyfile(binary, APP / "bin/rclone")
        (APP / "bin/rclone").chmod(0o755)
        write_receipt(APP / "bin/rclone", digest(binary))
    install_capture_and_units(original.BACKUP_UNIT)
    create_image(IMAGE, shutil.disk_usage(IMAGE.parent).free, subprocess.run)
    manager("daemon-reload")
    publisher("--prepare-readers")
    publisher("--prepare-unit")
    manager("daemon-reload")
    publisher("--prepare-transactions")
    boot_changed = False
    try:
        manager("start", CAPTURE_UNIT)
        wait_empty_catalog()
        publisher("--initialize", "production")
        if live_export.load()["after_rowid"] != 0:
            raise ValueError("Fresh publication cutoff is not zero")
        manager("start", "cloudstick-lite-export.service")
        if boot.read_bytes() != initial:
            raise ValueError("Boot settings changed during provisioning")
        if updated != initial:
            original.atomic_write(boot, updated, stat.S_IMODE(boot.stat().st_mode))
            boot_changed = True
        manager("enable", GADGET_UNIT, CAPTURE_UNIT, "cloudstick-lite-export.timer")
        manager("start", "cloudstick-lite-export.timer")
        create_file(RECOVERY / "capture-ready", b"Reconnect USB only after planned reboot.\n", 0o600)
        os.sync()
    except BaseException:
        # Only units acquired on this previously empty card can be retired.
        manager("stop", "cloudstick-lite-export.timer", CAPTURE_UNIT)
        manager("disable", GADGET_UNIT, CAPTURE_UNIT, "cloudstick-lite-export.timer")
        if boot_changed:
            if boot.read_bytes() != updated:
                raise ValueError("Boot settings changed externally; preserved preimage requires reconciliation")
            original.atomic_write(boot, initial, stat.S_IMODE(boot.stat().st_mode))
        raise
