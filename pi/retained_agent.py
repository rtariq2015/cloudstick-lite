#!/usr/bin/env python3
"""Outbound retained access. Disabled without explicit HTTPS backend configuration.

Never mounts, scans, syncs, restarts capture, or opens the active USB backing image.
Only committed metadata and retained files enter the existing transfer core.
"""
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from inventory_catalog import InventoryCatalog
from appliance_runtime import durable_json

CONFIG = Path('/etc/cloudstick/cloudstick.conf')
STATE = Path('/var/cloudstick')
RUNTIME = STATE / 'transfer-runtime'
POLL = 10  # Safely below the existing 30-second initial relay idle deadline.


def origin(value):
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        raise ValueError('Invalid HTTPS origin')
    u = urllib.parse.urlsplit(value)
    if (u.scheme != 'https' or not u.hostname or u.username or u.password
            or u.query or u.fragment or u.path not in ('', '/')):
        raise ValueError('Explicit HTTPS origin required')
    return value.rstrip('/')


def configuration(path=CONFIG):
    cfg = configparser.ConfigParser()
    cfg.read(path)
    c = cfg['cloudstick']
    if not c.getboolean('remote_downloads_enabled', fallback=False):
        return None
    api = origin(c['remote_access_origin']) + '/api/staging/downloads'
    relay = origin(c['download_relay_origin']) if c.get('download_relay_origin') else None
    key = c['device_key']
    if not re.fullmatch(r'csk_[a-f0-9]{48}', key):
        raise ValueError('Existing device identity required')
    return api, relay, key


def identity(api, relay, key):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            raise ValueError('Identity redirects forbidden')
    req = urllib.request.Request(api + '/identity', headers={
        'Authorization': 'Bearer ' + key, 'User-Agent': 'CloudStick-Retained-Agent/0.1'})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=5) as response:
        value = json.loads(response.read(8192))
    device = value.get('device')
    if (not isinstance(device, str) or not re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', device)
            or (relay is not None and value.get('relay') != relay) or value.get('maxDownloadBytes') != 50 * 1024 * 1024):
        raise ValueError('Backend identity/qualification mismatch')
    # Discovery is authenticated only to the already configured dashboard origin;
    # the returned relay receives scoped grants, never the Pi key. Redirects are forbidden.
    return device, origin(value['relay'])


def metadata_copy(source, destination):
    """Short consistent backup of metadata only; publication never pins live WAL."""
    if source.is_symlink() or not source.is_file():
        raise ValueError('Metadata catalog unavailable')
    reader = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    writer = sqlite3.connect(destination)
    try:
        deadline = time.monotonic() + 5
        def bounded(*_):
            if time.monotonic() > deadline:
                raise TimeoutError('Metadata backup timed out')
        reader.backup(writer, pages=64, progress=bounded, sleep=.05)
    finally:
        reader.close()
        writer.close()


def publish_latest(api, device, key, previous=None, now=None, state=STATE, runtime=RUNTIME, prefix=''):
    now = time.monotonic() if now is None else now
    with tempfile.TemporaryDirectory(prefix='inventory-', dir=runtime) as folder:
        copy = Path(folder) / 'inventory.db'
        metadata_copy(state / 'inventory.db', copy)
        catalog = InventoryCatalog(copy)
        try:
            if prefix:
                # The qualification view excludes unrelated names/history, not retained files.
                catalog.db.execute("delete from entries where path != :prefix and instr(path,:prefix||'/') != 1 and instr(:prefix,path||'/') != 1", {'prefix': prefix})
                # Preserve NULL: an in-progress scan must never become publishable.
                catalog.db.execute('update snapshots set complete=0 where complete is not null')
                catalog.db.commit()
            row = catalog.db.execute('select id,complete from snapshots where complete is not null order by rowid desc limit 1').fetchone()
            if not row:
                return previous
            digest = hashlib.sha256(str(row[1]).encode())
            for (data,) in catalog.db.execute('select data from entries where generation=? order by path', (row[0],)):
                digest.update(data.encode())
                digest.update(b'\n')
            fingerprint = digest.hexdigest()
            if previous and previous[0] == fingerprint and now - previous[1] < 300:
                return previous
            catalog.publish(row[0], api, device, key)
            return fingerprint, now
        finally:
            catalog.close()


def connection_reuse(path=CONFIG):
    """Advanced opt-in; absent/old configurations retain the qualified baseline."""
    cfg = configparser.ConfigParser()
    cfg.read(path)
    value = cfg.get('cloudstick', 'remote_download_connection_reuse', fallback='false').strip()
    if value.startswith('until:'):
        if not re.fullmatch(r'until:[0-9]{10}', value):
            raise ValueError('Invalid comparison lease')
        remaining = int(value[6:]) - time.time()
        # A lost observer/power cycle must not leave qualification opt-in effective.
        # A clock rollback or implausibly distant deadline also uses the baseline.
        return 0 < remaining <= 300
    return cfg.getboolean('cloudstick', 'remote_download_connection_reuse', fallback=False)


def configured_chunk_bytes(path=CONFIG):
    """Bounded opt-in, optionally leased for qualification; absent/expired uses64KiB."""
    cfg = configparser.ConfigParser();cfg.read(path)
    value = cfg.get('cloudstick', 'remote_download_chunk_bytes', fallback='65536').strip()
    if value.startswith('until:'):
        match = re.fullmatch(r'until:([0-9]{10}):(65536|131072|262144|524288|1048576)', value)
        if not match:
            raise ValueError('Invalid chunk comparison lease')
        if not 0 < int(match[1]) - time.time() <= 300:
            return 65536
        value = match[2]
    if value not in ('65536', '131072', '262144', '524288', '1048576'):
        raise ValueError('Unsupported configured chunk size')
    return int(value)


def transfer_once(api, relay, device, key, state=STATE, runtime=RUNTIME, run=subprocess.run,
                  reuse_connections=False, max_chunk_bytes=65536):
    if type(reuse_connections) is not bool:
        raise ValueError('Explicit transfer mode required')
    if type(max_chunk_bytes) is not int or max_chunk_bytes not in (65536, 131072, 262144, 524288, 1048576):
        raise ValueError('Bounded transfer chunk size required')
    stats = runtime / 'producer.json'
    stats.unlink(missing_ok=True)
    run(['/usr/bin/python3', str(Path(__file__).with_name('retained_transfer.py')),
         '--root', str(state / 'versions'), '--catalog', str(state / 'state.db'),
         '--url', api, '--relay-url', relay, '--device', device, '--stats', str(stats),
         '--appliance', '--single-claim', *(['--reuse-connections'] if reuse_connections else []),
         *(['--negotiate-chunks', '--chunk-bytes', str(max_chunk_bytes)] if max_chunk_bytes != 65536 else [])],
        env={'PATH': '/usr/bin:/bin', 'CLOUDSTICK_DEVICE_KEY': key},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=930)
    if stats.stat().st_size > 8192:
        raise ValueError('Invalid transfer result')
    return json.loads(stats.read_text())


def in_prefix(path, prefix):
    return path == prefix or path.startswith(prefix + '/')


def qualification_prefix(path=CONFIG):
    config = configparser.ConfigParser(); config.read(path)
    prefix = config['cloudstick'].get('remote_access_prefix', '').strip('/')
    if prefix and (any(part in ('', '.', '..') for part in prefix.split('/')) or '\\' in prefix or '\x00' in prefix):
        raise ValueError('Invalid qualification prefix')
    return prefix


def forward_state(api, key, prefix='', snapshot=Path('/run/cloudstick/latest-state.json'), runtime=RUNTIME):
    if snapshot.is_symlink() or snapshot.stat().st_size > 1000000:
        raise ValueError('Reporting snapshot unavailable')
    value = json.loads(snapshot.read_text())
    observed = value.get('observedAt')
    if type(observed) is not int or not -30000 <= time.time() * 1000 - observed <= 60000:
        raise ValueError('Backup-state observation is stale')
    if prefix:
        state = value['state']
        state['files'] = [f for f in state.get('files', []) if in_prefix(f['id'].lstrip('/'), prefix)]
        state['events'] = []
        state['writing'] = [f for f in state.get('writing', []) if in_prefix((f.get('folder', '').strip('/') + '/' + f['name']).lstrip('/'), prefix)]
        state.pop('activity', None)
        inventory = state.get('usbInventory')
        if inventory:
            inventory['entries'] = [f for f in inventory.get('entries', []) if in_prefix(f['path'], prefix) or prefix.startswith(f['path'] + '/')]
            inventory['complete'] = False
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            raise ValueError('Reporting redirects forbidden')
    base = api.removesuffix('/api/staging/downloads')
    request = urllib.request.Request(base + '/api/public/device/report', data=json.dumps(value).encode(),
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                 'User-Agent': 'CloudStick-Retained-Reporter/0.1'})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
        result = json.loads(response.read(8192))
    desired = result.get('uploadPolicy')
    if desired:
        if type(desired.get('enabled')) is not bool or type(desired.get('revision')) is not int or desired['revision'] < 0:
            raise ValueError('Invalid server policy')
        durable_json(runtime / 'desired-policy.json', {**desired, 'origin': base,
                     'key_hash': hashlib.sha256(key.encode()).hexdigest()})


def worker(inventory=False, reporting=False):
    active = None
    previous = None
    device = None
    delay = POLL
    while True:
        try:
            profile = configuration()
            if profile:
                if profile != active:
                    device, discovered_relay = identity(*profile)
                    active, previous = profile, None
                api, _, key = profile
                relay = discovered_relay
                if reporting:
                    cfg = configparser.ConfigParser(); cfg.read(CONFIG)
                    if cfg['cloudstick'].get('dashboard_url') != api.removesuffix('/api/staging/downloads') + '/api/public/device/report':
                        forward_state(api, key, qualification_prefix())
                elif inventory:
                    previous = publish_latest(api, device, key, previous, prefix=qualification_prefix())
                else:
                    result = transfer_once(api, relay, device, key, reuse_connections=connection_reuse(),
                                           max_chunk_bytes=configured_chunk_bytes())
                    if result.get("result") == "failed":
                        raise RuntimeError("Retained transfer failed")
            else:
                active, previous, device = None, None, None
            delay = POLL
        except Exception as error:
            # Never log server text, file paths, credentials, URLs or payloads.
            print('retained inventory' if inventory else 'retained transfer', type(error).__name__, flush=True)
            active = None
            delay = min(300, max(POLL, delay * 2))
        time.sleep(delay)


def main():
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    threading.Thread(target=worker, kwargs={'inventory': True}, daemon=True).start()
    threading.Thread(target=worker, kwargs={'reporting': True}, daemon=True).start()
    worker()


if __name__ == '__main__':
    main()
