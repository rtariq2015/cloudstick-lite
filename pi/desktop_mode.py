"""Explicit maintenance USB transitions. No hardware access on import.

Disabled until this device's role-switch interface and recovery have been qualified.
Never mounts or replaces storage, edits credentials, resets queue rows or reboots.
"""
from contextlib import contextmanager
import configparser
import fcntl
import json
from pathlib import Path
import subprocess
import time

PAUSED = Path('/var/lib/cloudstick-desktop/paused')
BACKUP_LOCK = Path('/run/cloudstick-backup.lock')
POLICY = Path('/etc/cloudstick/desktop-mode.json')
RETURN_PERMIT = Path('/run/cloudstick-desktop-return')


class OtgRole:
    """Observe cable-driven DWC2 OTG; never write debug registers or force mode."""
    def __init__(self, directory):
        self.directory = directory

    def read_text(self):
        import re
        if (self.directory / 'dr_mode').read_text().strip() != 'otg':
            raise ValueError('Qualified controller is no longer in automatic OTG mode')
        registers = (self.directory / 'regdump').read_text()
        match = re.search(r'^\s*GINTSTS\s*=\s*0x([0-9a-fA-F]+)\s*$', registers, re.M)
        if not match:
            raise ValueError('Cannot confirm current OTG role')
        # Linux dwc2_is_host_mode uses GINTSTS_CURMODE_HOST, bit zero.
        return 'host' if int(match[1], 16) & 1 else 'device'

    def write_text(self, target):
        if target == 'device' and self.read_text() != 'device':
            raise ValueError('Remove the OTG hub/adapter before returning to CloudStick')
        # Host selection happens only when the physical OTG adapter is connected.


def paused():
    return PAUSED.exists()


def service_start_allowed(root=Path('/')):
    """A paused start requires a permit still locked by its live transition.

    Process death releases flock in the kernel, even when SIGKILL leaves the
    private permit file behind. File existence alone never authorizes a start.
    """
    root = Path(root)
    marker = root / str(PAUSED).lstrip('/')
    permit = root / str(RETURN_PERMIT).lstrip('/')
    if not marker.exists():
        return True
    try:
        if permit.is_symlink():
            return False
        with permit.open('rb') as stream:
            if json.load(stream) != json.loads(marker.read_text()):
                return False
            try:
                # Probes must coexist: only the transition's exclusive lock
                # may cause contention, never another startup checker.
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
    except (OSError, ValueError, TypeError):
        return False


@contextmanager
def backup_cycle():
    """Hold across an entire scan/upload cycle, including all child processes."""
    with BACKUP_LOCK.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield not paused()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class DesktopMode:
    def __init__(self, root=Path('/'), run=subprocess.run):
        self.root, self.run = Path(root), run
        self.operator_disconnect = False
        if self.root != Path('/') and run is subprocess.run:
            raise ValueError('Test roots require an injected runner')

    def path(self, path):
        return self.root / str(path).lstrip('/')

    def command(self, *args):
        return self.run(list(args), check=True, capture_output=True, text=True, timeout=30)

    def role_path(self):
        # The policy is installed only after exact-device hardware acceptance.
        policy = json.loads(self.path(POLICY).read_text())
        if (not isinstance(policy, dict) or set(policy) - {'qualified', 'controller', 'backend', 'disconnect'}
                or policy.get('qualified') is not True):
            raise ValueError('Desktop switching has not been qualified on this Pi')
        name = policy.get('controller')
        import re
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]+', name):
            raise ValueError('Invalid qualified USB controller')
        backend = policy.get('backend', 'usb-role')
        detection = policy.get('disconnect', 'udc')
        if detection not in ('udc', 'operator') or (detection == 'operator' and backend != 'dwc2-otg'):
            raise ValueError('Unsupported disconnect-verification policy')
        self.operator_disconnect = detection == 'operator'
        if backend == 'dwc2-otg':
            path = OtgRole(self.path('/sys/kernel/debug/usb') / name)
            path.read_text()
            return path
        if backend != 'usb-role':
            raise ValueError('Unsupported qualified USB backend')
        path = self.path('/sys/class/usb_role') / name / 'role'
        if not path.is_file() or path.read_text().strip() not in ('host', 'device', 'none'):
            raise ValueError('Qualified USB role interface is unavailable')
        return path

    def status(self):
        marker = self.path(PAUSED)
        try:
            role = self.role_path().read_text().strip()
            supported, reason = True, ''
        except (OSError, ValueError, TypeError):
            role, supported = 'unknown', False
            reason = 'Desktop switching is not qualified or supported on this Pi yet.'
        gadget = self.path('/sys/module/g_mass_storage').exists()
        mode = ('desktop' if marker.exists() and role == 'host' and not gadget else
                'desktop_ready' if marker.exists() and role == 'device' and not gadget else
                'cloudstick' if not marker.exists() and role == 'device' and gadget else 'unknown')
        return {'schemaVersion': 1, 'mode': mode, 'supported': supported,
                'paused': marker.exists(), 'reason': reason,
                'operatorDisconnectRequired': self.operator_disconnect,
                'checkedAt': int(time.time() * 1000)}

    def transition(self, target, operator_confirmed_disconnected=False):
        from installer import atomic_write, sync_path
        if target not in ('desktop', 'cloudstick'):
            raise ValueError('Invalid target')
        role = self.role_path()  # Refuse unsupported hardware before ANY changes.
        marker = self.path(PAUSED)
        permit = self.path(RETURN_PERMIT)
        if self.status()['mode'] == target or (target == 'desktop' and self.status()['mode'] == 'desktop_ready'):
            return self.status()
        lock_path = self.path(BACKUP_LOCK)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        install_lock = self.path('/var/cloudstick/software-install.lock')
        install_lock.parent.mkdir(parents=True, exist_ok=True)
        with install_lock.open('a') as software_lock, lock_path.open('a') as lock:
            return_lock = None
            try:
                fcntl.flock(software_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('A software update is active. Wait for it to finish.')
            for job in self.path('/var/cloudstick/updates').glob('*/job.json'):
                try:
                    job_status = json.loads(job.read_text())['status']
                except (OSError, ValueError, KeyError, TypeError):
                    raise ValueError('Software update state needs review.') from None
                if job_status not in ('complete', 'failed'):
                    raise ValueError('A software update is queued or running. Wait for it to finish.')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError('Backup work is active. Wait for it to finish and try again.')
            # Unplugging first is mandatory: scanner writes cannot be inferred idle.
            controllers = list(self.path('/sys/class/udc').glob('*/state'))
            states = [p.read_text().strip() for p in controllers]
            if self.operator_disconnect and operator_confirmed_disconnected is not True:
                raise ValueError('Explicit physical cable-removal confirmation is required on this Pi.')
            # Some DWC2 boards retain configured after physical cable removal.
            # Only an explicitly approved OTG policy plus an authenticated operator
            # attestation can use that path. This is not automatic unplug detection.
            disconnected = bool(states) and all(s == 'not attached' for s in states)
            if self.operator_disconnect and operator_confirmed_disconnected is True:
                devices = self.path('/sys/bus/usb/devices')
                empty = devices.is_dir() and not any(':' not in p.name and not p.name.startswith('usb') for p in devices.iterdir())
                disconnected = bool(states) and all(s in ('configured', 'not attached') for s in states) and empty
            if not disconnected:
                raise ValueError('Safely disconnect the computer/scanner USB cable first.')
            if target == 'cloudstick':
                devices = self.path('/sys/bus/usb/devices')
                if not devices.is_dir() or any(':' not in p.name and not p.name.startswith('usb') for p in devices.iterdir()):
                    raise ValueError('Disconnect the USB hub and all USB input devices first.')
                if not marker.exists():
                    raise ValueError('No saved desktop maintenance state; manual review required.')
                saved = json.loads(marker.read_text())
            else:
                if self.status()['mode'] != 'cloudstick':
                    raise ValueError('USB mode is uncertain; manual review required.')
                # Capture exact image identity; do not read image contents or cloud settings.
                cfg = configparser.ConfigParser()
                cfg.read(self.path('/etc/cloudstick/cloudstick.conf'))
                if cfg.get('cloudstick', 'image', fallback='') != '/piusb.img':
                    raise ValueError('Only the qualified existing image path is supported.')
                image = self.path('/piusb.img')
                if image.is_symlink() or not image.is_file():
                    raise ValueError('Existing USB image needs review.')
                info = image.stat()
                saved = {'device': info.st_dev, 'inode': info.st_ino, 'bytes': info.st_size}
                atomic_write(marker, json.dumps(saved).encode())
            # Any failure from here leaves the durable pause in place. Never guess rollback.
            try:
                self.command('systemctl', 'stop', 'cloudstick.service')
                self.command('systemctl', 'stop', 'cloudstick-gadget.service')
                if self.path('/sys/module/g_mass_storage').exists():
                    self.command('/sbin/modprobe', '-r', 'g_mass_storage')
                if self.path('/sys/module/g_mass_storage').exists():
                    raise ValueError('USB drive did not detach')
                if target == 'desktop':
                    role.write_text('host')
                else:
                    image = self.path('/piusb.img')
                    info = image.stat()
                    if image.is_symlink() or saved != {'device': info.st_dev, 'inode': info.st_ino, 'bytes': info.st_size}:
                        raise ValueError('Existing image identity changed')
                    role.write_text('device')
                    # Service guards accept the permit only while this transition
                    # holds its lock. SIGKILL releases that lock without cleanup.
                    # Backup cycles still refuse work until the pause is cleared.
                    atomic_write(permit, json.dumps(saved).encode())
                    return_lock = permit.open('rb')
                    fcntl.flock(return_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.command('systemctl', 'start', 'cloudstick-gadget.service')
                    if not self.path('/sys/module/g_mass_storage').exists():
                        raise ValueError('USB drive did not start')
                if target == 'cloudstick':
                    if role.read_text().strip() != 'device':
                        raise ValueError('USB device mode confirmation failed')
                    self.command('systemctl', 'start', 'cloudstick.service')
                    self.command('systemctl', 'is-active', '--quiet', 'cloudstick.service')
                    marker.unlink()
                    sync_path(marker.parent, directory=True)
                result = self.status()
                if result['mode'] != target and not (target == 'desktop' and result['mode'] == 'desktop_ready'):
                    raise ValueError('USB mode confirmation failed')
                return result
            except Exception:
                # Retain/recreate the identity marker to block automatic capture on reboot.
                if not marker.exists():
                    atomic_write(marker, json.dumps(saved).encode())
                raise ValueError('Switch did not finish. Backups remain paused; use recovery guidance.') from None
            finally:
                if permit.exists():
                    permit.unlink()
                    sync_path(permit.parent, directory=True)
                if return_lock is not None:
                    return_lock.close()


if __name__ == '__main__':
    import sys
    if sys.argv[1:] != ['--allow-service-start']:
        raise SystemExit(2)
    raise SystemExit(0 if service_start_allowed() else 1)
