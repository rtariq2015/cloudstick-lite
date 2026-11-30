"""Transactional software-only installer. Never changes USB, cloud config or queue data."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import uuid
from release import validate_directory
import upload_guard

SERVICES = ("cloudstick.service", "cloudstick-remote.service", "cloudstick-health.service")
MAPPING = {
    "desktop_mode.py": "opt/cloudstick/desktop_mode.py",
    "cloudstick_service.py": "opt/cloudstick/cloudstick_service.py",
    "progress.py": "opt/cloudstick/progress.py",
    "remote_agent.py": "opt/cloudstick-remote/remote_agent.py",
    "release.py": "opt/cloudstick-remote/release.py",
    "installer.py": "opt/cloudstick-remote/installer.py",
    "update_agent.py": "opt/cloudstick-remote/update_agent.py",
    "health_agent.py": "opt/cloudstick-health/health_agent.py",
    "health_checks.py": "opt/cloudstick-health/health_checks.py",
    "cloudstick-remote.service": "etc/systemd/system/cloudstick-remote.service",
    "cloudstick-health.service": "etc/systemd/system/cloudstick-health.service",
}
MAPPING['remote/desktop_mode.py'] = 'opt/cloudstick-remote/desktop_mode.py'
for _name in ("release.py", "installer.py", "update_agent.py", "VERSION"):
    MAPPING["updater/" + _name] = "opt/cloudstick-update/" + _name
BACKUP_UNIT = """[Unit]
Description=CloudStick backup service
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=root
WorkingDirectory=/opt/cloudstick
ExecCondition=/usr/bin/python3 -B /opt/cloudstick/desktop_mode.py --allow-service-start
ExecStart=/usr/bin/python3 /opt/cloudstick/cloudstick_service.py
Restart=on-failure
RestartSec=15
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
[Install]
WantedBy=multi-user.target
"""
UPDATE_UNIT = """[Unit]
Description=CloudStick software update %i
After=network-online.target
[Service]
Type=oneshot
User=root
ExecStart=/usr/bin/python3 /opt/cloudstick-update/update_agent.py %i
UMask=0077
# Service calls and downloads have individual limits; do not kill journal recovery mid-transaction.
TimeoutStartSec=infinity
Environment=PYTHONDONTWRITEBYTECODE=1
"""
OWNED = set(MAPPING.values()) | {
    "etc/systemd/system/cloudstick-gadget.service.d/desktop-pause.conf",
    "etc/systemd/system/cloudstick.service", "etc/systemd/system/cloudstick-update@.service",
    "var/cloudstick/installed-release.json",
}
LEGACY_OWNED = OWNED - {'opt/cloudstick/desktop_mode.py', 'opt/cloudstick-remote/desktop_mode.py',
                      'etc/systemd/system/cloudstick-gadget.service.d/desktop-pause.conf'}

PREVIOUS_OWNED = set(OWNED)
PREVIOUS_SERVICES = SERVICES
SERVICES = (*SERVICES, "cloudstick-retained.service")
MAPPING.update({
    "appliance_runtime.py": "opt/cloudstick/appliance_runtime.py",
    "inventory_catalog.py": "opt/cloudstick/inventory_catalog.py",
    "retained_agent.py": "opt/cloudstick-retained/retained_agent.py",
    "retained_transfer.py": "opt/cloudstick-retained/retained_transfer.py",
    "retained/inventory_catalog.py": "opt/cloudstick-retained/inventory_catalog.py",
    "retained/appliance_runtime.py": "opt/cloudstick-retained/appliance_runtime.py",
    "cloudstick-retained.service": "etc/systemd/system/cloudstick-retained.service",
    "remote/upload_guard.py": "opt/cloudstick-remote/upload_guard.py",
    "updater/upload_guard.py": "opt/cloudstick-update/upload_guard.py",
})
OWNED |= set(MAPPING.values())
INTEGRATED_PREVIOUS_OWNED = set(OWNED)
MAPPING['upload_guard.py'] = 'opt/cloudstick/upload_guard.py'
OWNED.add(MAPPING['upload_guard.py'])



def sync_path(path, directory=False):
    fd = os.open(path, os.O_RDONLY | (os.O_DIRECTORY if directory else 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_mkdir(path):
    """Persist every newly created ancestor before relying on its contents."""
    path = Path(path)
    if path.is_dir():
        return
    durable_mkdir(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)
    sync_path(path.parent, directory=True)


def atomic_write(path, data, mode=0o600):
    path = Path(path)
    durable_mkdir(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_path(path.parent, directory=True)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save_json(path, value):
    atomic_write(path, (json.dumps(value, sort_keys=True) + "\n").encode())


def atomic_create(path, data):
    """Publish a complete new private file without replacing an existing identity."""
    path = Path(path)
    durable_mkdir(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)  # Exclusive publication preserves existing configuration.
        sync_path(path.parent, directory=True)
    finally:
        os.unlink(temporary)


@contextmanager
def setup_deployment_lock(path):
    durable_mkdir(Path(path).parent)
    with Path(path).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def service_run(*args):
    return subprocess.run(["systemctl", *args], check=True, capture_output=True, timeout=60)


def checked_path(root, relative):
    path = root / relative
    if relative not in OWNED:
        raise ValueError("Unknown software recovery path")
    if any(p.is_symlink() for p in (path, *path.parents) if p != root.parent):
        raise ValueError("Linked installation paths require manual review")
    return path


def service_snapshot(run, service, unit_exists):
    try:
        result = run("show", "--property=ActiveState,SubState,UnitFileState,LoadState", service)
    except subprocess.CalledProcessError as error:
        output = error.stdout.decode() if isinstance(error.stdout, bytes) else error.stdout or ""
        if unit_exists or "LoadState=not-found" not in output.splitlines():
            raise
        return {"active": False, "enabled": "", "unit_exists": False, "loaded": False}
    output = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
    values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    active, sub = values.get("ActiveState"), values.get("SubState")
    if not active or not sub or not values.get("LoadState"):
        raise ValueError("Could not determine managed service state")
    return {"active": active in ("active", "activating", "reloading")
                      or sub in ("auto-restart", "auto-restart-queued"),
            "active_state": active, "sub_state": sub,
            "enabled": values.get("UnitFileState", ""), "unit_exists": unit_exists,
            "loaded": values["LoadState"] != "not-found"}


def restore_enablement(run, service, previous):
    # Boolean states support journals produced by the first 0.2.0 implementation.
    enabled = previous["enabled"]
    if enabled is True or enabled == "enabled":
        run("enable", service)
    elif enabled == "enabled-runtime":
        run("enable", "--runtime", service)
    elif enabled is False or enabled == "disabled":
        run("disable", service)


class UploadsOffRollbackBlocked(RuntimeError):
    pass


def rollback(transaction, root, run):
    record_path = transaction / "transaction.json"
    record = json.loads(record_path.read_text())
    inventory = set(record['files'])
    known_legacy = record.get('version') in ('0.3.0', '0.3.1') and inventory == LEGACY_OWNED
    if (inventory not in (OWNED, PREVIOUS_OWNED, INTEGRATED_PREVIOUS_OWNED) and not known_legacy) or set(record["services"]) not in (set(SERVICES), set(PREVIOUS_SERVICES)):
        raise ValueError("Incomplete software recovery record")
    # Check the entire rollback resource before changing any installed file.
    for relative, old in record["files"].items():
        checked_path(root, relative)
        if old is not None:
            data = (transaction / "files" / relative).read_bytes()
            if hashlib.sha256(data).hexdigest() != old["sha256"]:
                raise ValueError("Recovery backup checksum mismatch")
    proposed = {relative: old['sha256'] if old else None for relative, old in record['files'].items()}
    if not upload_guard.allowed(root, proposed):
        raise UploadsOffRollbackBlocked('Rollback target cannot enforce uploads-Off; current software preserved')
    record["status"] = "rolling_back"
    save_json(record_path, record)
    for service in SERVICES:
        if (root / "etc/systemd/system" / service).exists() or record["services"].get(service, {}).get("loaded"):
            run("stop", service)
        previous = record["services"].get(service)
        if previous is None:
            if (root / "etc/systemd/system" / service).exists():
                run("disable", service)
            continue
        if not previous["unit_exists"] and (root / "etc/systemd/system" / service).exists():
            run("disable", service)
    for relative, old in record["files"].items():
        target = checked_path(root, relative)
        if old is None:
            if target.exists():
                target.unlink()
                sync_path(target.parent, directory=True)
        else:
            atomic_write(target, (transaction / "files" / relative).read_bytes(), old["mode"])
            os.chown(target, old["uid"], old["gid"])
            sync_path(target)
    run("daemon-reload")
    for service, previous in record["services"].items():
        if previous["unit_exists"] or previous["active"]:
            restore_enablement(run, service, previous)
        if previous["active"]:
            run("start", service)
            run("is-active", "--quiet", service)
    record["status"] = "rolled_back"
    save_json(record_path, record)


def installation_payload(source, metadata, transaction):
    payload = {destination: (source / name.rsplit('/', 1)[-1]).read_bytes()
               for name, destination in MAPPING.items()}
    payload["etc/systemd/system/cloudstick.service"] = BACKUP_UNIT.encode()
    payload["etc/systemd/system/cloudstick-gadget.service.d/desktop-pause.conf"] = (
        '[Service]\nExecCondition=/usr/bin/python3 -B /opt/cloudstick/desktop_mode.py --allow-service-start\n').encode()
    payload["etc/systemd/system/cloudstick-update@.service"] = UPDATE_UNIT.encode()
    payload["var/cloudstick/installed-release.json"] = json.dumps({
        "version": metadata["version"], "manifest": metadata["files"], "transaction": transaction.name,
    }, sort_keys=True).encode()
    return payload


def forward_repair(transaction, source, root, run, metadata):
    """Finish with reviewed policy-aware software; retain original rollback evidence."""
    record_path=transaction/'transaction.json'
    record=json.loads(record_path.read_text())
    if set(record['files'])!=OWNED or set(record['services'])!=set(SERVICES):
        raise RuntimeError('Legacy incomplete transaction needs explicit recovery review')
    attempts=record.get('forward_repair',{}).get('attempts',0)
    if type(attempts) is not int or attempts>=2:
        raise RuntimeError('Forward repair retry limit; preservation retained for review')
    repair=transaction/('repair-release-'+uuid.uuid4().hex)
    record['forward_repair']={'attempts':attempts+1,'version':metadata['version'],
                              'manifest':metadata['files'],'source':repair.name}
    record['status']='forward_repair_preparing'
    save_json(record_path,record)
    for name in (*metadata['files'],'manifest.json'):
        atomic_write(repair/name,(source/name).read_bytes())
    validate_directory(repair)
    # The trusted, manifest-validated release is registered before any start.
    # Neither the durable policy nor original software/database/image is reset.
    upload_guard.prepare(repair,root,atomic_write)
    payload=installation_payload(repair,metadata,transaction)
    record['status']='forward_repairing'
    save_json(record_path,record)
    try:
        for service in SERVICES:
            if (root/'etc/systemd/system'/service).exists() or record['services'][service]['loaded']:
                run('stop',service)
        for relative,data in payload.items():
            atomic_write(checked_path(root,relative),data,0o644 if relative.endswith('.service') else 0o600)
        run('daemon-reload')
        for service,previous in record['services'].items():
            if not previous['unit_exists']:run('enable',service)
            if not previous['unit_exists'] or previous['active']:
                run('start',service);run('is-active','--quiet',service)
        record['status']='complete'
        record['forward_repair']['status']='complete'
        save_json(record_path,record)
        return {'status':'complete','version':metadata['version'],'backup':transaction.name,'recovery':'forward_repair'}
    except Exception as error:
        record['status']='forward_repair_failed'
        if 'failure_type' in record:
            record.setdefault('initial_failure_type',record['failure_type'])
        record['failure_type']=type(error).__name__
        record['forward_repair']['failure_type']=type(error).__name__
        try:
            save_json(record_path,record)
        except OSError:
            pass  # Preserve the actual repair cause if recording hits the same failed storage.
        raise RuntimeError('Forward repair failed ('+type(error).__name__+'); uploads-Off and recovery evidence retained') from error


def install(source, root=Path("/"), run=service_run, restore=None, transaction_id=None, expected_current=None):
    root, source = Path(root), Path(source)
    if root != Path("/") and run is service_run:
        raise ValueError("A simulated root requires an injected service runner")
    metadata = validate_directory(source) if restore is None else None
    if not (root / "etc/cloudstick/cloudstick.conf").is_file():
        raise ValueError("Device configuration missing; finish setup first")
    state = root / "var/cloudstick"
    durable_mkdir(state)
    with (state / "software-install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another software installation is running")
        # Fixed qualification callers pin the entire current payload inside this
        # lock, closing the gap between their preflight and installation/recovery.
        if expected_current is not None:
            if (not isinstance(expected_current, dict) or set(expected_current) != set(OWNED)
                    or any(value is not None and (not isinstance(value, str) or len(value) != 64
                           or any(c not in '0123456789abcdef' for c in value))
                           for value in expected_current.values())):
                raise ValueError('Complete expected software identity required')
            for relative, expected in expected_current.items():
                path = checked_path(root, relative)
                if path.exists():
                    if not path.is_file() or path.stat().st_size > 1048576:
                        raise ValueError('Current software identity bound')
                    actual = hashlib.sha256(path.read_bytes()).hexdigest()
                else:
                    actual = None
                if actual != expected:
                    raise ValueError('Current software changed; explicit review required')
        if restore is not None and transaction_id is not None:
            raise ValueError('Choose one exact update or recovery transaction')
        if transaction_id is not None and str(uuid.UUID(transaction_id)) != transaction_id:
            raise ValueError('Invalid update transaction identifier')
        if (root / 'var/lib/cloudstick-desktop/paused').exists():
            raise RuntimeError('Desktop maintenance is paused; review recovery and return to CloudStick before updating')
        backups = state / "software-backups"
        durable_mkdir(backups)
        requested = None
        if restore is not None:
            requested = backups / restore
            if requested.parent != backups or not (requested / "transaction.json").is_file():
                raise ValueError("Unknown recovery transaction")
        recovered = set()
        pending = [transaction for transaction in sorted(backups.iterdir())
                   if (transaction / "transaction.json").is_file() and
                   json.loads((transaction / "transaction.json").read_text())["status"] in
                   ("applying", "checking", "rolling_back", "forward_repair_preparing", "forward_repairing", "forward_repair_failed")]
        if ((expected_current is not None and any(p != requested for p in pending))
                or (transaction_id is not None and pending)):
            raise RuntimeError('Unrelated or unfinished transaction needs explicit recovery review')
        if len(pending) > 1:
            raise RuntimeError('Multiple unfinished software transactions need recovery review')
        for transaction in pending:
            record = transaction / "transaction.json"
            if record.is_file():
                try:
                    rollback(transaction, root, run)
                except UploadsOffRollbackBlocked:
                    if restore is not None:
                        raise
                    return forward_repair(transaction, source, root, run, metadata)
                recovered.add(transaction)
        if requested is not None:
            if requested not in recovered:
                rollback(requested, root, run)
            return {"status": "rolled_back", "backup": requested.name}
        if transaction_id is not None:
            if str(uuid.UUID(transaction_id)) != transaction_id:
                raise ValueError("Invalid update transaction identifier")
            transaction = backups / ("update-" + transaction_id)
        else:
            transaction = backups / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:8])
        # Permanent safety resources deliberately survive software-only rollback.
        upload_guard.prepare(source, root, atomic_write)
        durable_mkdir(state / 'transfer-runtime')
        transaction.mkdir(mode=0o700)
        sync_path(backups, directory=True)
        # Preserve a verified, credential-free repair source even if a downgrade is
        # refused by uploads-Off protection. Never restore an old database/image.
        for name in (*metadata['files'], 'manifest.json'):
            atomic_write(transaction / 'release' / name, (source / name).read_bytes())
        validate_directory(transaction / 'release')
        payload = installation_payload(source, metadata, transaction)
        record = {"status": "prepared", "version": metadata["version"], "files": {}, "services": {}}
        for service in SERVICES:
            record["services"][service] = service_snapshot(
                run, service, (root / "etc/systemd/system" / service).exists())
        for relative in payload:
            target = checked_path(root, relative)
            if target.exists():
                info = target.stat()
                data = target.read_bytes()
                atomic_write(transaction / "files" / relative, data)
                record["files"][relative] = {"mode": stat.S_IMODE(info.st_mode),
                    "uid": info.st_uid, "gid": info.st_gid, "sha256": hashlib.sha256(data).hexdigest()}
            else:
                record["files"][relative] = None
        save_json(transaction / "transaction.json", record)
        record["status"] = "applying"
        save_json(transaction / "transaction.json", record)
        try:
            for service in SERVICES:
                if record["services"][service]["unit_exists"] or record["services"][service]["loaded"]:
                    run("stop", service)
            for relative, data in payload.items():
                atomic_write(checked_path(root, relative), data, 0o644 if relative.endswith(".service") else 0o600)
            run("daemon-reload")
            record["status"] = "checking"
            save_json(transaction / "transaction.json", record)
            for service, previous in record["services"].items():
                if not previous["unit_exists"]:
                    run("enable", service)
                if not previous["unit_exists"] or previous["active"]:
                    run("start", service)
                    run("is-active", "--quiet", service)
            record["status"] = "complete"
            save_json(transaction / "transaction.json", record)
        except Exception as error:
            record["failure_type"] = type(error).__name__
            try:
                save_json(transaction / "transaction.json", record)
            except OSError:
                pass  # Still attempt recovery if recording the cause hits the same disk error.
            try:
                rollback(transaction, root, run)
            except Exception as recovery_error:
                raise RuntimeError("Software installation failed (" + type(error).__name__
                    + "); rollback failed (" + type(recovery_error).__name__
                    + "). Recovery transaction: " + transaction.name) from error
            raise RuntimeError("Software installation failed (" + type(error).__name__
                + "); previous software restored. Recovery transaction: " + transaction.name) from error
        return {"status": "complete", "version": metadata["version"], "backup": transaction.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--restore", help="A software-backups transaction name; never restores queue or USB data")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run with sudo")
    try:
        print(json.dumps(install(args.source, restore=args.restore)))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("Installation stopped: " + (str(error) if isinstance(error, (ValueError, RuntimeError)) else type(error).__name__))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
