#!/usr/bin/python3 -I
"""Owner-authenticated desktop controls for the existing private backup service."""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import stat
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.request

LIBRARY = Path('/var/backups/cloudstick/account-switch-code-20261129-r1')
INITIAL = Path('/var/backups/cloudstick/account-switch-20261129-r1/verified-destination.json')
REGISTRY = Path('/etc/cloudstick-lite/desktop-accounts.json')
CONFIG = Path('/etc/cloudstick-lite/controller.json')
ACCOUNT_PATTERN = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\Z')
PINS = {'switch.py': '958af8f6692accdaa76e314cfa7ed08a50c095567ee7e06cf78bb86912cff146',
        'support.py': 'edefa25390263b4e0aa599a657bffa4780d53fd4ecd22a67afb4d775325d56bb'}


def require(value):
    if not value:
        raise ValueError('settings_refused')


def load():
    require(os.geteuid() == 0)
    source = {}
    for name, digest in PINS.items():
        path = LIBRARY / name
        require(path.stat().st_uid == 0 and not path.stat().st_mode & 0o022)
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == digest)
        source[name] = raw
    library = {'__name__': 'desktop_backup_library', '__file__': str(LIBRARY / 'switch.py')}
    exec(compile(source['switch.py'], str(LIBRARY / 'switch.py'), 'exec'), library)
    for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT, signal.SIGXCPU):
        signal.signal(sig, library['interrupted'])
    env = {'__name__': 'desktop_backup_support'}
    exec(compile(source['support.py'], str(LIBRARY / 'support.py'), 'exec'), env)
    require(env['cfg']['source_root'] == '/var/lib/cloudstick-lite/published')
    return library, env


def save_registry(value):
    path = REGISTRY.with_name('.desktop-accounts-' + uuid.uuid4().hex)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write((json.dumps(value, sort_keys=True) + '\n').encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(path, REGISTRY)
        directory = os.open(REGISTRY.parent, os.O_RDONLY | os.O_DIRECTORY)
        os.fsync(directory)
        os.close(directory)
    finally:
        path.unlink(missing_ok=True)


def registry(library):
    if REGISTRY.exists():
        raw, _ = library['protected'](REGISTRY, 0, 0o600, 65536)
        value = json.loads(raw)
    else:
        raw, _ = library['protected'](INITIAL, 0, 0o600, 65536)
        proof = json.loads(raw)
        require(isinstance(proof.get('account'), str) and ACCOUNT_PATTERN.fullmatch(proof['account'])
                and isinstance(proof.get('principal'), str) and isinstance(proof.get('folder_id'), str)
                and isinstance(proof.get('destination'), str))
        value = {'schema': 1, 'accounts': {proof['principal']: dict(
            proof, state='verified', selected_at=INITIAL.stat().st_mtime)}}
        save_registry(value)
    require(value.get('schema') == 1 and isinstance(value.get('accounts'), dict)
            and len(value['accounts']) <= 16)
    return value


def current_record(cfg, records):
    matches = [v for v in records['accounts'].values() if v.get('destination') == cfg['destination']]
    require(len(matches) == 1 and matches[0].get('state') == 'verified')
    return matches[0]


def locked(library, env, stack):
    path = env['state'] / 'controller.lock'
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and info.st_uid == env['state'].stat().st_uid and stat.S_IMODE(info.st_mode) == 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    require(env['read'](env['state'] / 'in-flight.json') is None)
    commit = {'done': False}
    stack.callback(library['keep_off_unless_committed'], commit)
    return commit


def select_context(library, cfg, destination):
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}:CloudStick-Lite', destination))
    library['OLD_DESTINATION'] = cfg['destination']
    library['NEW_DESTINATION'] = destination


def archive_config(library, env, raw):
    if 'archive' not in env:
        path = Path('/var/backups/cloudstick') / ('desktop-controls-' + uuid.uuid4().hex)
        path.mkdir(mode=0o700, exist_ok=False)
        library['write_private'](path / 'controller.before', raw)
        env['archive'] = path
    return env['archive']


def verify_record(library, env, record):
    remote = record['destination'].split(':', 1)[0]
    library['EXPECTED_EMAIL'] = record['account']
    # Construct the native filesystem so Rclone may refresh an expired token.
    env['call']('operations/fsinfo', {'fs': remote + ':'})
    config = env['call']('config/get', {'name': remote})
    require(config.get('type') == 'drive' and config.get('scope') == 'drive'
            and not any(config.get(k) for k in ('team_drive', 'service_account_file',
                'service_account_credentials', 'remote', 'inherit', 'config'))
            and config.get('env_auth', '').lower() in ('', 'false', '0'))
    require(library['identity'](env, config['token']) == record['principal'])
    require(library['folder'](env, config['token']) == record['folder_id'])
    item = env['call']('operations/stat', {'fs': remote + ':', 'remote': 'CloudStick-Lite'}).get('item', {})
    require(item.get('IsDir') is True and item.get('ID') == record['folder_id'])


def desktop_identity(env, token):
    value = json.loads(token)
    require(isinstance(value.get('access_token'), str) and len(value['access_token']) < 8192)
    request = urllib.request.Request(
        'https://www.googleapis.com/drive/v3/about?fields=user(permissionId,emailAddress)',
        headers={'Authorization': 'Bearer ' + value['access_token']})
    with env['opener'].open(request, timeout=6) as response:
        raw = response.read(16385)
        require(len(raw) <= 16384)
        user = json.loads(raw)['user']
    require(isinstance(user.get('permissionId'), str) and isinstance(user.get('emailAddress'), str))
    return user


def status_for_record(status, record):
    try:
        require(isinstance(status, dict) and isinstance(status.get('updated_at'), str))
        checked = datetime.datetime.fromisoformat(status['updated_at'].replace('Z', '+00:00')).timestamp()
        require(checked > record['selected_at'])
    except (ValueError, KeyError, TypeError):
        return {'outcome': 'waiting', 'updated_at': '', 'reason': ''}
    # The existing producer supplies no qualified account/destination binding.
    # A late result from the prior account can be newer than selected_at.
    if status.get('outcome') in ('verified', 'up_to_date'):
        return {'outcome': 'waiting', 'updated_at': status['updated_at'],
                'reason': 'account_binding_unconfirmed'}
    return status


def status_evidence(status):
    """Describe this status view's evidence; do not collect or infer more."""
    outcome = status.get('outcome') if isinstance(status, dict) else None
    unbound = (outcome in ('verified', 'up_to_date') or
               (isinstance(status, dict) and status.get('reason') == 'account_binding_unconfirmed'))
    cloud_result = 'account_binding_unconfirmed' if unbound else None
    return {'local_snapshot_integrity': 'not_observed_by_this_view',
            'cloud_verification': cloud_result or 'not_confirmed_by_last_result',
            'host_save_completion': 'unknown'}


def turn_off(library, env):
    raw, attrs = library['protected'](CONFIG, 0, 0o640, 65536)
    cfg = json.loads(raw)
    archive_config(library, env, raw)
    cfg['enabled'] = False
    library['replace_config'](raw, library['json_bytes'](cfg), attrs)
    subprocess.run(['systemctl', 'start', '--no-block', 'cloudstick-lite-backup.service'],
                   check=True, timeout=5)
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        if env['read'](env['state'] / 'in-flight.json') is None:
            env['cfg'] = cfg
            return cfg
        time.sleep(1)
    raise ValueError('transfer_stop_unconfirmed')


def publish(library, env, cfg, destination):
    select_context(library, cfg, destination)
    with contextlib.ExitStack() as stack:
        commit = locked(library, env, stack)
        raw, attrs = library['protected'](CONFIG, 0, 0o640, 65536)
        require(json.loads(raw) == cfg and cfg['enabled'] is False)
        archive_config(library, env, raw)
        library['publish_commit'](raw, dict(cfg, destination=destination, enabled=True), attrs, commit)


def account(library, env, records, email):
    require(isinstance(email, str) and len(email) <= 254 and ACCOUNT_PATTERN.fullmatch(email))
    cfg = turn_off(library, env)
    library['EXPECTED_EMAIL'] = email
    desktop = library['sections'](library['protected'](library['DESKTOP'], 1000, 0o600, 65536)[0])['DesktopDrive']
    allowed = {'type', 'client_id', 'client_secret', 'scope', 'token', 'root_folder_id', 'team_drive'}
    require(set(desktop) <= allowed and desktop.get('type') == 'drive' and desktop.get('scope') == 'drive'
            and not desktop.get('team_drive') and desktop.get('root_folder_id', '') in ('', 'root'))
    try:
        user = desktop_identity(env, desktop['token'])
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        return {'result': 'login_required', 'account': email}
    if user['emailAddress'].lower() != email:
        return {'result': 'login_required', 'account': email}
    principal = user['permissionId']
    record = records['accounts'].get(principal)
    if record and record.get('state') == 'verified':
        # Reuse a valid existing grant and verification partition, even if the
        # desktop has obtained another grant for this same Google account.
        verify_record(library, env, record)
        if cfg['destination'] != record['destination']:
            record['selected_at'] = time.time()
            save_registry(records)
        publish(library, env, cfg, record['destination'])
        return {'result': 'account_selected', 'account': record['account']}
    with contextlib.ExitStack() as stack:
        select_context(library, cfg, cfg['destination'])
        commit = locked(library, env, stack)
        remote = 'CloudStickDrive_' + hashlib.sha256(principal.encode()).hexdigest()[:16]
        destination = remote + ':CloudStick-Lite'
        select_context(library, cfg, destination)
        provider_raw = library['protected'](
            library['PROVIDER'], (env['state'] / 'controller.lock').stat().st_uid, 0o600)[0]
        provider = library['sections'](provider_raw)
        uid = (env['state'] / 'controller.lock').stat().st_uid
        original_index = library['protected'](env['state'] / 'verified.json', uid, 0o600, 4 << 20)[0]
        archive = env['archive']
        library['write_private'](archive / 'provider.before', provider_raw)
        library['write_private'](archive / 'verified.before', original_index)
        library['write_private'](archive / 'desktop.before', library['protected'](
            library['DESKTOP'], 1000, 0o600, 65536)[0])
        if record is None:
            require(remote not in provider and len(records['accounts']) < 16)
            record = {'account': email, 'principal': principal, 'destination': destination, 'state': 'pending'}
            records['accounts'][principal] = record
            save_registry(records)
        else:
            require(record.get('state') == 'pending' and record['destination'] == destination)
        if remote not in provider:
            parameters = {k: v for k, v in desktop.items() if k != 'type'}
            parameters.update(config_refresh_token='false', config_change_team_drive='false')
            result = env['call']('config/create', {'name': remote, 'type': 'drive', 'parameters': parameters,
                'opt': {'nonInteractive': True, 'noOutput': True, 'noObscure': True}})
            require(not result.get('State') and not result.get('Option') and not result.get('Error'))
        config = env['call']('config/get', {'name': remote})
        require(library['drive_equivalent'](config) == library['drive_equivalent'](desktop))
        require(library['identity'](env, config['token']) == principal)
        folder = library['folder'](env, config['token'])
        if folder is None:
            env['call']('operations/mkdir', {'fs': remote + ':', 'remote': 'CloudStick-Lite'})
            config = env['call']('config/get', {'name': remote})
            folder = library['folder'](env, config['token'])
        require(folder)
        item = env['call']('operations/stat', {'fs': remote + ':', 'remote': 'CloudStick-Lite'}).get('item', {})
        require(item.get('IsDir') is True and item.get('ID') == folder)
        after = library['sections'](library['protected'](library['PROVIDER'], uid, 0o600)[0])
        require(all(library['stable'](value) == library['stable'](after[name])
                    for name, value in provider.items() if name != remote))
        require(library['protected'](env['state'] / 'verified.json', uid, 0o600, 4 << 20)[0] == original_index)
        record.update(folder_id=folder, state='verified', selected_at=time.time())
        save_registry(records)
        verify_record(library, env, record)
        raw, attrs = library['protected'](CONFIG, 0, 0o640, 65536)
        require(json.loads(raw) == cfg)
        library['publish_commit'](raw, dict(cfg, destination=destination, enabled=True), attrs, commit)
        return {'result': 'account_selected', 'account': email}


def main():
    resource.setrlimit(resource.RLIMIT_AS, (96 << 20, 96 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 22))
    require(len(sys.argv) == 2 and sys.argv[1] in ('status', 'on', 'off', 'account'))
    library, env = load()
    records = registry(library)
    action = sys.argv[1]
    cfg = env['cfg']
    if action == 'status':
        record = current_record(cfg, records)
        status = env['read'](env['state'] / 'last-status.json')
        status = status_for_record(status, record)
        return {'result': 'status', 'account': record['account'], 'folder': 'CloudStick-Lite',
                'enabled': cfg['enabled'], 'outcome': status.get('outcome', 'unknown'),
                'updated_at': status.get('updated_at', ''), 'reason': status.get('reason', ''),
                'evidence': status_evidence(status)}
    if action == 'off':
        turn_off(library, env)
        return {'result': 'off'}
    if action == 'on':
        record = current_record(cfg, records)
        verify_record(library, env, record)
        if not cfg['enabled']:
            publish(library, env, cfg, cfg['destination'])
        return {'result': 'on'}
    request = sys.stdin.buffer.read(2049)
    require(len(request) <= 2048)
    value = json.loads(request)
    require(set(value) == {'email'})
    return account(library, env, records, value['email'].strip().lower())


if __name__ == '__main__':
    try:
        require(os.geteuid() == 0)
        lock = os.open('/run/cloudstick-desktop-settings.lock',
                       os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(lock)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                    and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(json.dumps(main(), sort_keys=True))
        finally:
            os.close(lock)
    except Exception:
        print(json.dumps({'result': 'error', 'message': 'The setting was not confirmed. Check backup status before retrying.'}))
        sys.exit(1)
