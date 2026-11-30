#!/usr/bin/env python3
"""Interactive first installation. Never formats an existing image or replaces config."""
import configparser
import getpass
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse
from cloud_setup import configure_cloud

LEGACY_REPORT_URL = "https://project--682a9086-ede5-4419-8158-93966b9531d6-dev.lovable.app/api/public/device/report"
DEFAULT_REPORT_URL = os.environ.get("CLOUDSTICK_REPORT_URL") or LEGACY_REPORT_URL
IMAGE_BYTES = 4 * 1024 ** 3
RESERVE_BYTES = 4 * 1024 ** 3


def valid_key(value):
    return bool(re.fullmatch(r"csk_[a-f0-9]{40,128}", value))


def valid_url(value):
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        return False
    parsed = urlparse(value)
    return (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
            and not parsed.password and not parsed.query and not parsed.fragment
            and parsed.path == "/api/public/device/report")


def boot_configuration(text):
    """Preserve unrelated boot options; enable dwc2 globally, without host-only mode."""
    lines = text.splitlines()
    section = ""
    enabled = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
        if re.match(r"^dtoverlay=dwc2(?:,|$)", stripped):
            lines[i] = line.replace(",dr_mode=host", "")
            if section in ("", "[all]"):
                enabled = True
    if not enabled:
        lines.extend(["", "[all]", "dtoverlay=dwc2"])
    return "\n".join(lines) + "\n"


def write_new_config(path, key, url, remote=None):
    if not valid_key(key) or not valid_url(url) or (remote is not None and not re.fullmatch(r"[A-Za-z0-9_-]+:", remote)):
        raise ValueError("Invalid device key, reporting address or cloud remote")
    config = configparser.ConfigParser()
    config["cloudstick"] = {
        "image": "/piusb.img", "quiet_seconds": "15", "poll_seconds": "10",
        "rclone_remote": remote + "CloudStick" if remote else "", "dashboard_url": url, "device_key": key,
        "cloud_uploads_enabled": "yes" if remote else "no",
        "remote_downloads_enabled": "yes", "remote_access_origin": urlparse(url).scheme + "://" + urlparse(url).netloc,
        "max_attempts": "8", "retry_base_seconds": "30",
    }
    # Publish only complete, synced configuration; never overwrite an existing identity.
    from installer import atomic_create
    stream = io.StringIO()
    config.write(stream)
    atomic_create(path, stream.getvalue().encode())


def create_image(path, free_bytes, formatter):
    if path.exists():
        raise FileExistsError("Existing USB image preserved; fresh setup stopped")
    if free_bytes < IMAGE_BYTES + RESERVE_BYTES:
        raise ValueError("At least 8 GB free is needed for a 4 GB USB drive and backup space")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    identity = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.truncate(IMAGE_BYTES)
            stream.flush()
            os.fsync(stream.fileno())
        formatter(["mkfs.vfat", "-F", "32", "-n", "CLOUDSTICK", str(path)], check=True,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        from installer import sync_path
        sync_path(path)
        sync_path(path.parent, directory=True)
    except Exception:
        remove_created_image(path, identity.st_dev, identity.st_ino)
        raise


def remove_created_image(path, device, inode):
    """Clean up only this invocation's new, unexposed image after an ordinary failure."""
    from installer import sync_path
    if not path.is_symlink() and path.exists():
        info = path.stat()
        if (info.st_dev, info.st_ino) == (device, inode):
            path.unlink()
            sync_path(path.parent, directory=True)


def wait_for_setup(opener=urllib.request.urlopen, sleep=time.sleep, attempts=30):
    for _ in range(attempts):
        try:
            with opener("http://127.0.0.1:8765/", timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        sleep(0.5)
    raise RuntimeError("Local Setup did not become ready. Check cloudstick-setup.service before continuing.")


def deploy_setup(source, root=Path('/'), run=subprocess.run):
    """Stage and validate the full Setup release before stopping/replacing its files."""
    from installer import atomic_write, durable_mkdir, setup_deployment_lock
    from release import FILES, validate_directory
    root, source = Path(root), Path(source)
    if root != Path('/') and run is subprocess.run:
        raise ValueError('A simulated root requires an injected service runner')
    validate_directory(source)
    destination = root/'opt/cloudstick-setup'
    durable_mkdir(destination.parent)
    with tempfile.TemporaryDirectory(prefix='.cloudstick-setup-', dir=destination.parent) as folder:
        staged = Path(folder)
        for name in (*FILES, 'manifest.json'):
            atomic_write(staged/name,(source/name).read_bytes())
        validate_directory(staged)
        # Finish holds the same lock until its installer and saved result are complete.
        with setup_deployment_lock(root/'etc/cloudstick/setup-deploy.lock'):
            if (root/'etc/systemd/system/cloudstick-setup.service').exists():
                run(['systemctl','stop','cloudstick-setup.service'],check=True,capture_output=True,timeout=60)
            for name in (*FILES, 'manifest.json'):
                atomic_write(destination/name,(staged/name).read_bytes(), 0o644 if name == 'setup_desktop.py' else 0o600)
            # Only credential-free frontend code is readable by the desktop user.
            destination.chmod(0o755)
            validate_directory(destination)


SETUP_FIELDS = ("code", "paired", "remote", "cloud_label", "tested", "done", "phase", "image_identity", "local_only", "report_url")
SETUP_PHASES = ("provisioning", "pairing", "cloud", "installing", "complete")


def validate_setup_state(saved, provisioning=False):
    """Shared acceptance boundary for inventory and saved-state loading."""
    fields = set(SETUP_FIELDS)
    if provisioning and isinstance(saved, dict) and saved.get("phase") == "provisioning":
        fields.update(("boot_path", "boot_backup_sha256"))
    if (not isinstance(saved, dict) or saved.get("phase") not in SETUP_PHASES
            or any(k not in fields for k in saved)
            or any(k in saved and type(saved[k]) is not bool for k in ("paired", "tested", "done", "local_only"))
            or (saved.get("code") is not None and not isinstance(saved["code"], str))
            or (saved.get("remote") is not None and (not isinstance(saved["remote"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+:", saved["remote"])))
            or (saved.get("report_url") is not None and not valid_url(saved["report_url"]))
            or (saved.get("cloud_label") is not None and not isinstance(saved["cloud_label"], str))):
        raise ValueError("Saved setup progress needs manual review; nothing was reset")
    identity = saved.get("image_identity")
    if (not isinstance(identity, dict) or set(identity) != {"device", "inode", "bytes"}
            or any(type(value) is not int or value < 0 for value in identity.values())):
        raise ValueError("Saved image identity needs manual review")
    if saved.get("phase") == "provisioning":
        if (not provisioning or saved.get("boot_path") not in ("boot/firmware/config.txt", "boot/config.txt")
                or not isinstance(saved.get("boot_backup_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", saved["boot_backup_sha256"])):
            raise ValueError("Saved boot recovery fields need manual review")


def installation_mode(root):
    import json
    config = root / "etc/cloudstick/cloudstick.conf"
    progress = root / "etc/cloudstick/setup-state.json"
    image = root / "piusb.img"
    if progress.exists():
        saved = json.loads(progress.read_text())
        validate_setup_state(saved, provisioning=True)
        if saved["phase"] == "provisioning":
            boot = root / saved["boot_path"]
            backup = boot.with_name(boot.name + ".cloudstick-before-setup")
            if boot.is_symlink() or backup.is_symlink():
                raise ValueError("Linked boot recovery files need manual review")
            original = backup.read_bytes()
            if (hashlib.sha256(original).hexdigest() != saved["boot_backup_sha256"]
                    or boot.read_bytes() not in (original, boot_configuration(original.decode()).encode())):
                raise ValueError("Boot recovery data changed; nothing was replaced")
        if not saved.get("done"):
            identity = saved.get("image_identity")
            if image.is_symlink() or not image.is_file() or not identity or identity != image_identity(image):
                raise ValueError("Setup image identity changed; existing data was preserved")
            return "resume"
    if config.exists():
        return "update"
    if image.exists() or (root / "sys/module/g_mass_storage").exists():
        raise ValueError("An existing USB image or gadget was found without recognized setup progress. Nothing was replaced.")
    return "fresh"


def image_identity(path):
    info = path.stat()
    return {"device": info.st_dev, "inode": info.st_ino, "bytes": info.st_size}


def provision_desktop(root, formatter=subprocess.run, free_bytes=None):
    from installer import atomic_write, save_json
    if installation_mode(root) != "fresh":
        raise ValueError("Fresh provisioning refused for an existing installation")
    free = shutil.disk_usage(root).free if free_bytes is None else free_bytes
    if free < IMAGE_BYTES + RESERVE_BYTES:
        raise ValueError("At least 8 GB free is required")
    boot = root / "boot/firmware/config.txt"
    if not boot.exists(): boot = root / "boot/config.txt"
    original = boot.read_bytes()
    backup = boot.with_name(boot.name + ".cloudstick-before-setup")
    if backup.exists():
        raise ValueError("A previous boot backup needs review; nothing was replaced")
    image = root / "piusb.img"
    create_image(image, free, formatter)
    created = image.stat()
    # Unrecorded images remain preservation stops; persist ownership before boot changes.
    try:
        atomic_write(backup, original, 0o644)
    except Exception:
        remove_created_image(image, created.st_dev, created.st_ino)
        raise
    save_json(root / "etc/cloudstick/setup-state.json", {
        "phase": "provisioning", "done": False, "paired": False, "tested": False,
        "image_identity": image_identity(image), "boot_path": str(boot.relative_to(root)),
        "boot_backup_sha256": hashlib.sha256(original).hexdigest(),
    })
    resume_provision(root)


def resume_provision(root):
    import json
    from installer import atomic_write, save_json, setup_deployment_lock
    with setup_deployment_lock(root / "etc/cloudstick/setup-deploy.lock"):
        progress = root / "etc/cloudstick/setup-state.json"
        saved = json.loads(progress.read_text())
        if saved.get('phase') != 'provisioning':
            return
        if installation_mode(root) != 'resume' or saved.get('boot_path') not in ('boot/firmware/config.txt', 'boot/config.txt'):
            raise ValueError('Provisioning record needs manual review')
        boot = root / saved['boot_path']
        backup = boot.with_name(boot.name + '.cloudstick-before-setup')
        if boot.is_symlink() or backup.is_symlink():
            raise ValueError('Linked boot configuration needs manual review')
        original = backup.read_bytes()
        if hashlib.sha256(original).hexdigest() != saved.get('boot_backup_sha256'):
            raise ValueError('Boot backup changed; provisioning stopped')
        updated = boot_configuration(original.decode()).encode()
        if boot.read_bytes() not in (original, updated):
            raise ValueError('Boot settings changed outside setup; nothing was replaced')
        atomic_write(boot, updated, 0o644)
        modules = root / "etc/modules"
        current = modules.read_text() if modules.exists() else ""
        if "dwc2" not in current.splitlines():
            atomic_write(modules, (current.rstrip() + "\ndwc2\n").encode(), 0o644)
        unit = """[Unit]
    Description=CloudStick USB mass-storage drive
    After=local-fs.target
    Before=cloudstick.service
    ConditionPathExists=/piusb.img
    [Service]
    Type=oneshot
    RemainAfterExit=yes
    ExecStart=/sbin/modprobe dwc2
    ExecStart=/sbin/modprobe g_mass_storage file=/piusb.img removable=1 stall=0
    [Install]
    WantedBy=multi-user.target
    """
        atomic_write(root / "etc/systemd/system/cloudstick-gadget.service", unit.encode(), 0o644)
        saved['phase'] = 'pairing'
        # Setup accepts only its persisted state fields after provisioning finishes.
        saved.pop('boot_path')
        saved.pop('boot_backup_sha256')
        save_json(progress, saved)

# Fixed package names only; no arbitrary package or command comes from the browser.
DEPENDENCIES = (("rclone", "rclone"), ("curl", "curl"), ("unzip", "unzip"),
                ("iw", "iw"), ("iwgetid", "wireless-tools"), ("mkfs.vfat", "dosfstools"))


def installation_check(root=Path("/"), which=shutil.which, free_bytes=None, graphical=True, native=None, remote=False):
    """Read-only inventory. Never read keys, cloud tokens, queue rows or captured files."""
    import json
    root = Path(root)
    checks, blockers = [], []
    def check(label, ok, detail):
        checks.append({"label": label, "ok": bool(ok), "detail": detail})
        if not ok:
            blockers.append(detail)
    mode = "blocked"
    try:
        for relative in ("etc/cloudstick/cloudstick.conf", "etc/cloudstick/setup-state.json", "piusb.img"):
            if (root / relative).is_symlink():
                raise ValueError("Linked installation data needs manual review; nothing was replaced")
        mode = installation_mode(root)
        check("Saved installation", True, {"fresh": "New installation; no existing USB image found.",
              "resume": "Recognized setup can resume with its existing image and identity.",
              "update": "Existing installation; software-only update or repair."}[mode])
    except (OSError, ValueError):
        check("Saved installation", False, "Existing installation needs manual review. Keep the USB image, settings and backups.")
    model_path = root / "proc/device-tree/model"
    model = model_path.read_text().strip("\x00") if model_path.exists() else ""
    check("Raspberry Pi", "Raspberry Pi Zero 2" in model,
          "Raspberry Pi Zero 2 W detected." if "Raspberry Pi Zero 2" in model else "This installer requires a Raspberry Pi Zero 2 W.")
    os_path = root / "etc/os-release"
    os_text = os_path.read_text() if os_path.exists() else ""
    check("Operating system", bool(re.search(r'^ID=[\"\']?(?:debian|raspbian)[\"\']?$', os_text, re.M)),
          "Raspberry Pi OS (Debian based) is required; use the Desktop edition.")
    check("Python", sys.version_info >= (3, 11), "Python 3.11 or newer is required.")
    from setup_desktop import has_tk, window_command
    native = has_tk() if native is None else native
    ui_required = not remote and (graphical or mode != "update")
    ui = window_command(8766, which, native)
    check("Setup window", True,
          "Setup runs in your computer's browser through the SSH connection." if remote else
          "No graphical component is required for a console software update." if not ui_required else
          "Small native setup window is available; no Chromium required." if native else
          "Existing compatible browser can show the review. A small native window will be added for new setup." if ui else
          "The terminal will show the review before installing the small native setup-window component.")
    helper_names = ("systemctl", "modprobe", "sudo", "getent", "apt-get") + (("systemd-run",) if remote else ())
    helpers = all(which(name) for name in helper_names)
    check("System tools", helpers, "Systemd, module loading, sudo and the Debian package manager are required.")
    free = shutil.disk_usage(root).free if free_bytes is None else free_bytes
    required = IMAGE_BYTES + RESERVE_BYTES if mode == "fresh" else 128 * 1024 ** 2
    check("Free storage", free >= required,
          ("At least 8 GB free is required for a new 4 GB USB drive and backups." if mode == "fresh" else "At least 128 MB free is required for software staging."))
    if mode == "fresh":
        boot = root / "boot/firmware/config.txt"
        if not boot.exists(): boot = root / "boot/config.txt"
        check("Boot configuration", boot.is_file() and not boot.is_symlink() and not boot.with_name(boot.name + ".cloudstick-before-setup").exists(),
              "A regular boot configuration without an earlier setup backup is required.")
    missing = [package for command, package in DEPENDENCIES if not which(command)]
    if ui_required and not native and (mode != "update" or not ui):
        missing.append("python3-tk")
    if mode in ("fresh", "resume") and not which("netsurf-gtk"):
        missing.append("netsurf-gtk")
    installed = "Not reported"
    metadata = root / "var/cloudstick/installed-release.json"
    try:
        version = json.loads(metadata.read_text()).get("version", "")
        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.]+)?", version): installed = version
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return {"mode": mode, "checks": checks, "blockers": blockers, "ready": not blockers,
            "missingPackages": missing, "installedVersion": installed,
            "setupInterface": "computer" if remote else "native" if native else "browser" if ui else "terminal-review",
            "availableVersion": (Path(__file__).parent / "VERSION").read_text().strip()}


def confirm(message):
    return input(message + " [yes/no]: ").strip().lower() == "yes"


def main():
    if os.geteuid() != 0:
        raise ValueError("Run sudo bash install-fresh.sh")
    model_path = Path("/proc/device-tree/model")
    model = model_path.read_text().strip("\x00") if model_path.exists() else ""
    if "Raspberry Pi Zero 2" not in model:
        raise ValueError("This first-setup installer supports Raspberry Pi Zero 2 W only")
    config_path = Path("/etc/cloudstick/cloudstick.conf")
    image = Path("/piusb.img")
    if config_path.exists() or image.exists():
        raise ValueError("An existing CloudStick configuration or USB image was found. Nothing was replaced. Use install-bundle.sh to update.")
    if Path("/sys/module/g_mass_storage").exists():
        raise ValueError("USB storage is already configured on this Pi. Fresh setup will not replace it.")
    print("\n1 / 5 · Prepare the Pi")
    print("Synthetic QA only. No-eject capture is not proven safe for all hosts.")
    print("Disconnect the Pi's USB data port nearest HDMI from the computer. Keep separate power connected.")
    if not confirm("Is the USB data cable disconnected, with the Pi still powered?"):
        raise ValueError("Setup cancelled; disconnect the data cable before trying again")
    free = shutil.disk_usage("/").free
    if free < IMAGE_BYTES + RESERVE_BYTES:
        raise ValueError("At least 8 GB free is required")
    remote = configure_cloud(sys.argv[1] if len(sys.argv) > 1 else None) if confirm("Enable automatic cloud backup now? Choose no for local storage and website access only") else None
    print("\n3 / 5 · Connect this Pi to the dashboard")
    print("On Devices, add this Raspberry Pi and copy its one-time device key.")
    key = getpass.getpass("Device key (hidden): ").strip()
    if not valid_key(key):
        raise ValueError("Device key is not valid; copy the complete csk_ key")
    url = input("Reporting address [Enter for this CloudStick dashboard]: ").strip() or DEFAULT_REPORT_URL
    if not valid_url(url):
        raise ValueError("Use an HTTPS reporting address ending /api/public/device/report")
    print("\n4 / 5 · Create a new 4 GB CLOUDSTICK USB drive")
    print("Only a new /piusb.img file will be formatted. Existing images are never formatted.")
    if not confirm("Create the new drive and enable USB drive mode?"):
        raise ValueError("Setup cancelled before USB or device configuration changes")
    boot = Path("/boot/firmware/config.txt")
    if not boot.exists():
        boot = Path("/boot/config.txt")
    original = boot.read_text()
    updated = boot_configuration(original)
    backup = boot.with_name(boot.name + ".cloudstick-before-setup")
    if original != updated and backup.exists():
        raise ValueError("A previous setup boot backup exists. Review it before attempting first setup again.")
    create_image(image, free, subprocess.run)
    config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_new_config(config_path, key, url, remote)
    if original != updated:
        with backup.open("x") as stream:
            stream.write(original)
        boot.write_text(updated)
        print("[OK] USB boot setting saved; previous settings backed up")
    print("[OK] New drive created; device key saved privately")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        # Never print arbitrary process output, keys or remote credentials.
        print("Setup stopped: " + (str(error) if isinstance(error, ValueError) else type(error).__name__))
        print("Do not delete an existing drive or configuration to retry. Review the stopped step first.")
        sys.exit(1)
