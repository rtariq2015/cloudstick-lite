#!/usr/bin/env python3
"""Bounded outbound retained-file producer. Never mounts or opens a USB image."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import resource
import sqlite3
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

CHUNK = 65536
CHUNK_CHOICES = (65536, 131072, 262144, 524288, 1048576)


def negotiated_chunk_bytes(job, maximum):
    selected = job.get('chunkBytes', CHUNK)
    if type(selected) is not int or selected not in CHUNK_CHOICES or selected > maximum:
        raise ValueError('Relay selected an unsupported chunk size')
    return selected


class ReusableJSONTransport:
    """One sequential connection per configured origin, no redirects or hidden replay.

    Opt-in comparison only. TLS verification uses Python's default HTTPSConnection
    context. Responses are small acknowledgements, never downloaded file bodies.
    The caller owns retry/sequence semantics, including an ambiguous lost ACK.
    """
    def __init__(self, endpoints):
        self.allowed = {self.origin(endpoint) for endpoint in endpoints}
        if not 1 <= len(self.allowed) <= 2:
            raise ValueError('At most two configured origins required')
        self.connections = {}
        self.opened = 0

    @staticmethod
    def origin(endpoint):
        url = urllib.parse.urlsplit(endpoint)
        if (url.username or url.password or url.query or url.fragment or
                not url.hostname or not (url.scheme == 'https' or
                (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1')))):
            raise ValueError('HTTPS or loopback-only addresses required')
        return url.scheme, url.hostname, url.port

    def close(self):
        for connection in self.connections.values():
            connection.close()
        self.connections.clear()

    def request(self, endpoint, data, headers):
        origin = self.origin(endpoint)
        if origin not in self.allowed:
            raise ValueError('Unconfigured transfer origin')
        url = urllib.parse.urlsplit(endpoint)
        connection = self.connections.get(origin)
        if connection is None:
            cls = http.client.HTTPSConnection if origin[0] == 'https' else http.client.HTTPConnection
            connection = cls(origin[1], origin[2], timeout=5)
            self.connections[origin] = connection
        try:
            if connection.sock is None:
                self.opened += 1
            connection.request('GET' if data is None else 'POST', url.path or '/', body=data, headers=headers)
            response = connection.getresponse()
            try:
                if 300 <= response.status < 400:
                    raise ValueError('transfer redirects are forbidden')
                if response.status >= 400:
                    raise urllib.error.HTTPError(endpoint, response.status, response.reason, response.headers, None)
                raw = response.read(8193)
                if len(raw) > 8192:
                    raise ValueError('Acknowledgement exceeds bound')
                value = json.loads(raw)
                if response.will_close:
                    connection.close()
                return value
            finally:
                response.close()
        except Exception as error:
            connection.close()
            self.connections.pop(origin, None)
            if not isinstance(error, (urllib.error.HTTPError, http.client.RemoteDisconnected)) and isinstance(error, (OSError, http.client.HTTPException)):
                raise urllib.error.URLError(error) from error
            raise


def open_retained(root, relative):
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(p in ('.', '..') for p in parts):
        raise ValueError('unsafe catalog path')
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            os.close(fd)
            raise ValueError('not an owned regular retained file')
        return os.fdopen(fd, 'rb'), info
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--catalog', required=True)
    parser.add_argument('--url', required=True)
    parser.add_argument('--relay-url')
    parser.add_argument('--appliance', action='store_true')
    parser.add_argument('--single-claim', action='store_true')
    parser.add_argument('--device', default='pi-a')
    parser.add_argument('--stats', required=True)
    parser.add_argument('--latency-ms', type=int, default=0)
    parser.add_argument('--drop-ack', type=int, default=-1)
    parser.add_argument('--reuse-connections', action='store_true',
                        help='Opt-in bounded connection-reuse comparison; default remains unchanged')
    parser.add_argument('--chunk-bytes', type=int, choices=CHUNK_CHOICES, default=CHUNK,
                        help='Maximum offered chunk size; missing/older peer falls back to64KiB')
    parser.add_argument('--negotiate-chunks', action='store_true',
                        help='Explicit appliance comparison opt-in; peer must also allow it')
    args = parser.parse_args()
    if args.appliance and args.chunk_bytes != CHUNK and not args.negotiate_chunks:
        parser.error('Larger chunks are not qualified for appliance operation')
    url = urllib.parse.urlsplit(args.url)
    def permitted(value):
        parsed = urllib.parse.urlsplit(value)
        return not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and (parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1')))
    if not permitted(args.url) or (args.relay_url and not permitted(args.relay_url)):
        raise ValueError('HTTPS or loopback-only test addresses required')
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise ValueError('transfer redirects are forbidden')
    opener = urllib.request.build_opener(NoRedirect)
    transport = ReusableJSONTransport([args.url] + ([args.relay_url] if args.relay_url else [])) if args.reuse_connections else None
    key = os.environ.get('CLOUDSTICK_DEVICE_KEY') or os.environ['CLOUDSTICK_TEST_DEVICE_KEY']
    stats = {'reads': 0, 'bytesRead': 0, 'requests': 0, 'retries': 0, 'maxRead': 0}
    started = time.monotonic()
    transfer_base = args.url

    def publish():
        # ru_maxrss can include a pre-exec high-water mark from the spawning harness.
        # /proc samples describe this Python process after exec, separately.
        status = Path('/proc/self/status').read_text()
        current = int(next(line.split()[1] for line in status.splitlines() if line.startswith('VmRSS:')))
        stats.update(elapsed=time.monotonic() - started, rssKiB=max(stats.get('rssKiB', 0), current),
                     resourceHighWaterKiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        target = Path(args.stats)
        temporary = target.with_name(target.name + '.tmp')
        temporary.write_text(json.dumps(stats))
        os.replace(temporary, target)

    def request(action, data=None, auth=key, headers=None):
        stats['requests'] += 1
        if args.latency_ms:
            time.sleep(args.latency_ms / 1000)
        if data is not None and not isinstance(data, bytes):
            data = json.dumps(data).encode()
        endpoint = args.url if action == 'claim' else transfer_base
        req = urllib.request.Request(endpoint + '/devices/' + args.device + '/' + action,
            data=data, headers={'Authorization': 'Bearer ' + auth,
            'Content-Type': 'application/json',
            'User-Agent': 'CloudStick-Retained-Producer/0.1', **(headers or {})})
        requested = time.monotonic()
        try:
            # Keep control/claim semantics on the unchanged path. Only chunk
            # POSTs have sequence-bound duplicate handling for a lost/stale socket.
            if transport is not None and action == 'chunk':
                return transport.request(req.full_url, data, dict(req.header_items()))
            with opener.open(req, timeout=5) as response:
                return json.loads(response.read(8192))
        except Exception as error:
            # One bounded diagnostic record, without URLs, tokens, paths or bodies.
            # Keep transient failures visible even if a later retry succeeds.
            reason = getattr(error, 'reason', error)
            stats['lastRequestFailure'] = {
                'action': action,
                'sequence': (headers or {}).get('X-Sequence'),
                'seconds': time.monotonic() - requested,
                'type': type(error).__name__,
                'httpStatus': getattr(error, 'code', None),
                'errno': getattr(reason, 'errno', None),
            }
            raise
        finally:
            stats['longestRequestSeconds'] = max(
                stats.get('longestRequestSeconds', 0), time.monotonic() - requested)

    job = None
    claim_id = str(uuid.uuid4())
    claim_errors = 0
    try:
        # One process/claim. A restarted producer never guesses a lost lease.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                job = request('claim', {'device': args.device, 'claimId': claim_id, 'maxChunkBytes': args.chunk_bytes})
            except (TimeoutError, urllib.error.URLError, http.client.RemoteDisconnected) as error:
                if isinstance(error, urllib.error.HTTPError) and error.code not in (409, 425, 503):
                    raise
                claim_errors += 1
                if claim_errors >= 3:
                    raise
                stats['retries'] += 1
                time.sleep(.1 * 2 ** (claim_errors - 1))
                continue
            if job:
                break
            if args.single_claim:
                stats['result'] = 'idle'
                return
            time.sleep(.1)
        if not job:
            raise ValueError('no claimable job')
        token = job['producer']
        chunk_bytes = negotiated_chunk_bytes(job, args.chunk_bytes)
        stats['chunkBytes'] = chunk_bytes
        if args.appliance and (type(job.get('size')) is not int or not 0 <= job['size'] <= 50 * 1024 * 1024):
            raise ValueError('Outside provisional remote-download qualification')
        if 'relay_url' in job:
            if not args.relay_url or job['relay_url'] != args.relay_url:
                raise ValueError('relay does not match the explicitly configured address')
            transfer_base = args.relay_url
        db = sqlite3.connect(Path(args.catalog).resolve().as_uri() + '?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        if args.appliance:
            row = db.execute('select * from versions where capture_id=?', (job['capture'],)).fetchone()
        else:
            row = db.execute('select * from versions where capture_id=? and device=?',
                             (job['capture'], args.device)).fetchone()
        if not row or row['size'] != job['size'] or row['sha256'] != job['sha256']:
            raise ValueError('unknown committed version')
        relative = str(Path(row['local']).relative_to(Path(args.root))) if args.appliance else row['local']
        stream, info = open_retained(args.root, relative)
        with stream:
            if info.st_size != row['size']:
                raise ValueError('retained size mismatch')
            request('ready', {}, token)
            seq = 0
            while True:
                # Initial credit waits for a browser. Thereafter each committed ACK
                # grants exactly one next read; a stalled ACK stops source reads.
                if seq == 0:
                    wait = time.monotonic() + 5
                    while not request('credit', auth=token)['ready']:
                        if time.monotonic() > wait:
                            raise TimeoutError('consumer did not start')
                        time.sleep(.05)
                chunk = stream.read(chunk_bytes)
                stats['reads'] += 1
                stats['bytesRead'] += len(chunk)
                stats['maxRead'] = max(stats['maxRead'], len(chunk))
                publish()
                headers = {'X-Sequence': str(seq), 'X-Chunk-Sha256': hashlib.sha256(chunk).hexdigest(),
                           'Content-Type': 'application/octet-stream'}
                for attempt in range(3):
                    try:
                        ack = request('chunk', chunk, token, headers)
                        if seq == args.drop_ack and attempt == 0:
                            raise TimeoutError('injected lost acknowledgement after server accepted bytes')
                        if ack['next'] != seq + 1:
                            raise ValueError('invalid acknowledgement')
                        if transport is not None and attempt > 0:
                            # Duplicate ACK paths may intentionally leave the POST
                            # body unread. Never reuse that ambiguous HTTP socket.
                            transport.close()
                        break
                    except (TimeoutError, urllib.error.URLError, http.client.RemoteDisconnected) as error:
                        if isinstance(error, urllib.error.HTTPError) and error.code not in (409, 425, 503):
                            raise
                        if attempt == 2:
                            raise
                        stats['retries'] += 1
                        time.sleep(.05 * 2 ** attempt)
                seq += 1
                if stats['bytesRead'] == row['size']:
                    break
            stats['result'] = 'response-served'
    except Exception as error:
        stats.update(result='failed', error=type(error).__name__ + ': ' + str(error))
        if job:
            try:
                request('fail', {'error': str(error)}, job['producer'])
            except Exception:
                pass
    finally:
        if transport is not None:
            transport.close()
            stats['connectionsOpened'] = transport.opened
        publish()


if __name__ == '__main__':
    main()
