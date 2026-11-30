#!/usr/bin/python3 -I
"""Explicit owner-approved, copy-only synthetic Drive test on the existing Pi.

Not an installer or automatic inventory integration. Never changes live config,
policy, verification records or existing cloud objects. Leaves its cloud test
folder for owner inspection. No live execution is authorized by this file.
"""
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import resource
import selectors
import signal
import stat
import subprocess
import tempfile
import time
import urllib.request
import uuid

WRAPPER = Path('/usr/local/libexec/cloudstick-desktop/desktop-rclone')
WRAPPER_SHA = 'fb6b641bce15cf0d99db7d1141ad43ce80cc3f0d99944e4a0c01f343ffb3dabf'
BINARY = Path('/opt/cloudstick-lite/bin/rclone')
BINARY_SHA = 'ee07f4d157b53d7b3e4f428aa292b30c1958525eb43afa49291b9b6e988a0ea3'
BROKER = Path('/usr/local/libexec/cloudstick-desktop/acquire.py')
BROKER_SHA = 'c47243954d0e0cc9e469ba37cf3bab6a08fc7973090eb490a9cdbf7192e39ba8'
FLOOR_KIB = 131072
UNIT = 'cloudstick-drive-layout-smoke-r1.service'


def execution_scope():
    """Require independent manager containment for all descendants, including new sessions."""
    groups = [line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines()
              if line.startswith('0::')]
    require(len(groups) == 1 and groups[0].endswith('/' + UNIT), 'manager_scope_required')
    result = subprocess.run(['/usr/bin/systemctl', '--user', 'show', UNIT,
                             '-p', 'KillMode', '-p', 'MainPID', '-p', 'ControlGroup',
                             '-p', 'RuntimeMaxUSec', '-p', 'TimeoutStopUSec'],
                            capture_output=True, timeout=3,
                            env={'PATH': os.defpath, 'HOME': '/home/pi', 'LANG': 'C',
                                 'XDG_RUNTIME_DIR': '/run/user/' + str(os.getuid()),
                                 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/' +
                                 str(os.getuid()) + '/bus'})
    require(result.returncode == 0 and len(result.stdout) < 4096, 'manager_properties')
    values = dict(line.split('=', 1) for line in result.stdout.decode().splitlines())
    require(values.get('KillMode') == 'control-group' and values.get('MainPID') == str(os.getpid())
            and values.get('ControlGroup') == groups[0]
            and values.get('RuntimeMaxUSec', '').replace(' ', '') in ('4min20s', '260s')
            and values.get('TimeoutStopUSec') == '5s', 'manager_properties')


def retire(process):
    """Retire the owned session's group even after its immediate leader exits."""
    def exists():
        try:
            os.killpg(process.pid, 0)
            return True
        except ProcessLookupError:
            return False

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if exists():
            os.killpg(process.pid, sig)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            process.poll()  # Reap the direct child independently of group lifetime.
            if not exists():
                return
            time.sleep(0.05)
    require(not exists(), 'group_cleanup_unconfirmed')


def collect(process, limit, headroom):
    """Cap stdout as bytes arrive rather than after communicate accumulates it."""
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            headroom()
            require(time.monotonic() < limit, 'native_deadline')
            for key, events in selector.select(0.1):
                chunk = os.read(key.fd, min(4096, 65537 - len(output)))
                if not chunk:
                    selector.unregister(process.stdout)
                else:
                    output.extend(chunk)
                    require(len(output) <= 65536, 'native_output_limit')
            if not selector.get_map() and process.poll() is not None:
                return bytes(output)


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def trusted_executable(path, expected):
    require(path.resolve() == path, 'executable_path')
    for parent in path.parents:
        info = parent.stat()
        require(info.st_uid == 0 and not info.st_mode & 0o022, 'executable_parent')
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022 and checksum(path) == expected, 'executable_pin')


def profile(path):
    require(path.resolve() == path, 'profile_path')
    for parent in path.parents:
        info = parent.stat()
        require(info.st_uid in (0, os.getuid()) and not info.st_mode & 0o022, 'profile_parent')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.getuid()
                and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600
                and 0 < before.st_size <= 65536, 'profile_attributes')
        raw = stream.read(65537)
        after = os.fstat(stream.fileno())
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink',
                  'st_size', 'st_mtime_ns', 'st_ctime_ns')
        require(len(raw) == before.st_size and all(getattr(before, field) == getattr(after, field)
                for field in fields) and os.path.samestat(before, path.stat()), 'profile_changed')
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.read_string(raw.decode())
    require(not parser.defaults() and parser.sections() == ['DesktopDrive'], 'profile_sections')
    section = dict(parser['DesktopDrive'])
    require(section.get('type') == 'drive' and section.get('scope') == 'drive'
            and section.keys() <= {'type', 'scope', 'token', 'client_id', 'client_secret', 'team_drive'},
            'profile_options')
    # Native setup can retain an empty optional Shared Drive selector for My Drive.
    # Preserve that exact value; a nonempty selector would change the destination boundary.
    require(section.get('team_drive', '') == '', 'profile_shared_drive')
    return raw, section


def manifest(root):
    return {p.relative_to(root).as_posix(): (p.stat().st_size, checksum(p))
            for p in root.rglob('*') if p.is_file()}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def identity(config, expected):
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.read_string(config.read_text())
    token = json.loads(parser['DesktopDrive']['token'])['access_token']
    require(isinstance(token, str) and 0 < len(token) < 8192, 'identity_token')
    request = urllib.request.Request(
        'https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)',
        headers={'Authorization': 'Bearer ' + token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=8) as response:
        raw = response.read(4097)
        require(len(raw) <= 4096 and json.loads(raw)['user']['emailAddress'].casefold()
                == expected.casefold(), 'account_mismatch')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--account', required=True)
    parser.add_argument('--execute-approved-test', action='store_true', required=True)
    args = parser.parse_args()
    require(os.getuid() != 0 and Path.home() == Path('/home/pi'), 'desktop_user_required')
    execution_scope()
    trusted_executable(WRAPPER, WRAPPER_SHA)
    trusted_executable(BINARY, BINARY_SHA)
    trusted_executable(BROKER, BROKER_SHA)
    original = Path.home() / '.cloudstick-desktop/rclone.conf'
    original_bytes, section = profile(original)
    start = time.monotonic()
    end = start + 240
    calls = 0
    minimum = None
    cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    cloud_name = 'CloudStick-Lite-Layout-Test-' + uuid.uuid4().hex
    destination = 'DesktopDrive:' + cloud_name
    # The name is a new, random synthetic namespace. Never sync, move or delete.
    print(json.dumps({'test_folder': cloud_name, 'state': 'preflight'}), flush=True)
    with tempfile.TemporaryDirectory(prefix='cloudstick-drive-layout-') as temporary:
        root = Path(temporary)
        config = root / 'rclone.conf'
        with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            selected = configparser.ConfigParser(interpolation=None)
            selected['DesktopDrive'] = section
            selected.write(stream)

        def native(*command):
            nonlocal calls, minimum
            def headroom():
                nonlocal minimum
                mem = {line.split(':', 1)[0]: line.split(':', 1)[1].split()[0]
                       for line in Path('/proc/meminfo').read_text().splitlines()}
                available = int(mem['MemAvailable'])
                minimum = available if minimum is None else min(minimum, available)
                require(available > FLOOR_KIB, 'memory_floor')
            headroom()
            require(time.monotonic() < end, 'native_deadline')
            calls += 1
            env = {'PATH': os.defpath, 'HOME': '/home/pi', 'LANG': 'C.UTF-8'}
            process = subprocess.Popen(
                [str(WRAPPER), '--config', str(config), '--transfers', '1', '--checkers', '1',
                 '--buffer-size', '1M', '--multi-thread-streams', '0', '--retries', '1',
                 '--low-level-retries', '1', *map(str, command)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            limit = min(end, time.monotonic() + 40)
            try:
                output = collect(process, limit, headroom)
                code = ('signal_' + str(-process.returncode) if process.returncode < 0
                        else 'exit_' + str(process.returncode))
                require(process.returncode == 0, 'native_' + str(calls) + '_' + code)
                return output
            finally:
                try:
                    retire(process)
                finally:
                    process.stdout.close()

        # Native Rclone may refresh only this disposable config before identity proof.
        native('about', 'DesktopDrive:', '--json')
        identity(config, args.account)
        source = root / 'source'
        samples = {
            'Files/USB template/Group A/scan résumé [1].txt': b'synthetic current version two\n',
            'Files/USB template/Group B/scan résumé [1].txt': b'synthetic independent folder\n',
            'History/earlier-version/USB template/Group A/scan résumé [1].txt': b'synthetic older version one\n'}
        for relative, content in samples.items():
            path = source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        empty = 'Files/USB template/Empty folder'
        (source / empty).mkdir()
        expected = manifest(source)
        native('copy', source, destination, '--immutable', '--checksum', '--create-empty-src-dirs')
        native('check', source, destination, '--download')
        rows = json.loads(native('lsjson', destination, '--recursive'))
        directories = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_dir()}
        require({row['Path'] for row in rows if not row['IsDir']} == set(expected)
                and {row['Path'] for row in rows if row['IsDir']} == directories, 'cloud_layout')
        downloaded = root / 'downloaded'
        native('copy', destination, downloaded, '--immutable', '--checksum', '--create-empty-src-dirs')
        require(manifest(downloaded) == expected and (downloaded / empty).is_dir(), 'download_sha256')
        identity(config, args.account)
        require(profile(original)[0] == original_bytes, 'live_profile_changed')
        cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        print(json.dumps({'state': 'passed', 'test_folder': cloud_name, 'file_count': len(expected),
                          'bytes': sum(size for size, sha in expected.values()),
                          'sha256_match': True, 'folder_layout_match': True, 'account_match': True,
                          'minimum_available_kib': minimum, 'native_calls': calls,
                          'peak_child_rss_kib': cpu_after.ru_maxrss,
                          'child_cpu_seconds': round(cpu_after.ru_utime + cpu_after.ru_stime -
                                                     cpu_before.ru_utime - cpu_before.ru_stime, 3),
                          'elapsed_seconds': round(time.monotonic() - start, 3)}), flush=True)


def interrupted(signum, frame):
    raise RuntimeError('interrupted')


if __name__ == '__main__':
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, interrupted)
    signal.alarm(240)
    try:
        main()
    except Exception as error:
        code = str(error) if type(error) is RuntimeError and str(error).replace('_', '').isalnum() else 'test_refused'
        print(json.dumps({'state': 'stopped', 'code': code}), flush=True)
        raise SystemExit(1)
