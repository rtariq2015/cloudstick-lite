"""Stage native Drive consent and prove the destination before returning journal writes."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

PROOF = Path('/var/backups/cloudstick/drive-original-binding-r1/binding.json')
PREIMAGE = Path('/var/backups/cloudstick/drive-reauth-preservation-r1/provider.before')
FRESH_REMOTE = 'CloudStickDrive'
FOLDER = 'CloudStick-Lite'


def require(value):
    if not value:
        raise ValueError('drive_setup_refused')


def replace_token(raw, remote, token):
    """Preserve every byte outside the sole selected remote's token value."""
    section = None
    hits = 0
    seen = set()
    lines = raw.split(b'\n')
    for i, line in enumerate(lines):
        body = line.removesuffix(b'\r')
        require(b'\r' not in body and b'\x00' not in body)
        stripped = body.strip()
        if stripped.startswith(b'['):
            match = re.fullmatch(rb'\[([^\[\]]+)\]', stripped)
            require(match)
            section = match[1].decode().casefold()
            require(section not in seen)
            seen.add(section)
        elif section == remote.casefold():
            match = re.fullmatch(rb'([ \t]*token[ \t]*=[ \t]*)(.*)', body, re.I)
            if match:
                hits += 1
                lines[i] = match[1] + token.encode('ascii') + line[len(body):]
    require(hits == 1)
    return b'\n'.join(lines)


def consent(binary, candidate, name, fresh):
    # Owner uses the private local terminal and opens the loopback login URL
    # in their existing desktop browser. Never print a finished config stanza.
    require(os.isatty(0) and os.isatty(1) and os.isatty(2))
    args = (['config', 'create', name, 'drive', 'scope', 'drive', '--no-output']
            if fresh else ['config', 'reconnect', name + ':'])
    subprocess.run([str(binary), '--config', str(candidate), *args],
                   env={'PATH': '/usr/bin:/bin', 'HOME': str(candidate.parent)},
                   cwd=candidate.parent, timeout=300, check=True)


def rows(native, remote):
    value = json.loads(native.run('lsjson', remote + ':', '--max-depth', '1',
                                  '--include', '/' + FOLDER, '--include', '/' + FOLDER + '/**',
                                  '--no-modtime', '--no-mimetype', output=True))
    require(isinstance(value, list) and len(value) <= 1)
    if not value:
        return None
    row = value[0]
    require(row['IsDir'] is True and row['Name'] == row['Path'] == FOLDER
            and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', row['ID']))
    return row['ID']


def prepare(installer, cfg, *, reconnect=False):
    """Caller holds management/controller/export locks with scheduling and GUI stopped."""
    import sys
    management = sys.modules[type(installer).__module__]
    read, encode = management.read, management.encode
    runtime = installer.installed_module('folder_backup')
    require(cfg['enabled'] is False)
    binary = runtime.BINARY
    runtime.binary_receipt.verify(binary)
    raw, attrs = read(runtime.CONFIG, owner=installer.uid, mode=0o600, cap=1 << 20)
    indexes = installer.index()
    old_binding = None
    if os.path.lexists(management.BINDING):
        data, permissions = read(management.BINDING, mode=0o640)
        require(permissions == [0, installer.gid, 0o640])
        old_binding = runtime.decode(data)
    initial = cfg['destination'] == ''
    require(not initial or (not raw and not indexes and old_binding is None and not reconnect))
    cfg = dict(cfg)
    if initial:
        cfg['destination'] = FRESH_REMOTE + ':' + FOLDER
    name, folder = cfg['destination'].split(':')
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}', name) and folder == FOLDER)
    old = None if initial else runtime.parse_section(raw, name)
    if old_binding is not None:
        runtime.check_binding(cfg, old_binding, old, indexes)
    elif not initial:
        # An already populated installation must demonstrate custody of its old
        # account/folder proof and verified namespace before any new consent.
        proof = runtime.decode(read(PROOF, mode=0o600)[0])
        pre = read(PREIMAGE, mode=0o600, cap=1 << 20)[0]
        key = runtime.composite(cfg, old)
        require(proof['before_sha256'] == hashlib.sha256(pre).hexdigest()
                and runtime.composite(cfg, runtime.parse_section(pre, name)) == key)
        old_binding = dict(schema_version=1, source_root=cfg['source_root'], destination=cfg['destination'],
                           verified_key=key, authorized_key=key, folder_id=proof['folder'],
                           principal_id=proof['principal'])
        runtime.check_binding(cfg, old_binding, old, indexes)
    with tempfile.TemporaryDirectory(prefix='drive-', dir=management.STORE) as temp:
        candidate = Path(temp) / 'rclone.conf'
        if old:
            runtime.private_config(candidate, name, old)
        if initial or reconnect:
            consent(binary, candidate, name, initial)
        native = runtime.Native(binary, candidate, time.monotonic() + 90)
        if initial:
            folder_id = rows(native, name)
            if folder_id is None:
                native.run('mkdir', cfg['destination'])
                folder_id = rows(native, name)
            require(folder_id)
            # Fresh enrollment cannot adopt a populated cloud history.
            require(runtime.decode(native.run('lsjson', cfg['destination'], '--max-depth', '1',
                                             '--no-modtime', '--no-mimetype', output=True)) == [])
            section = runtime.scratch_section(native, name)
            key = runtime.composite(cfg, section)
            old_binding = dict(schema_version=1, source_root=cfg['source_root'], destination=cfg['destination'],
                               verified_key=key, authorized_key=key, folder_id=folder_id,
                               principal_id=runtime.principal(native, section))
            indexes = {key: {}}
        section = runtime.scratch_section(native, name)
        if reconnect:
            binding = runtime.rebind_candidate(cfg, old_binding, old, section, indexes, native)
        else:
            binding = old_binding
            section = runtime.verify_drive(native, name, binding)
            runtime.check_binding(cfg, binding, section, indexes)
        updates = {management.BINDING: (encode(binding), [0, installer.gid, 0o640])}
        if initial:
            config = runtime.protected_bytes(candidate, os.geteuid(), 0o600, 1 << 20)
            require(runtime.parse_section(config, name) == section)
            updates[runtime.STATE / 'verified.json'] = (encode(indexes), [installer.uid, installer.gid, 0o600])
        elif reconnect:
            config = replace_token(raw, name, section['token'])
            require(runtime.parse_section(config, name) == section)
        else:
            config = raw
        if config != raw:
            updates[runtime.CONFIG] = (config, attrs)
        return cfg, updates
