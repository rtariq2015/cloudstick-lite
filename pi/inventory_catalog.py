"""Bounded metadata observer/publisher for the integrated appliance preview.

The existing capture observer supplies stat observations. This module never mounts,
opens or writes a USB image and never reads file contents. Source is now wired into
capture and the retained sidecar; live activation requires validated installation.
"""
import hashlib
import json
from pathlib import PurePosixPath
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PAGE_BYTES = 16384
PAGE_ENTRIES = 64


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


class InventoryCatalog:
    def __init__(self, database):
        self.db = sqlite3.connect(database)
        self.db.execute('pragma cache_size=-1024')
        self.db.executescript('''
          create table if not exists snapshots(id text primary key,observed_at integer,complete integer);
          create table if not exists entries(generation text,path text,data text,primary key(generation,path));
        ''')
        self.pending = 0
        self.accepting = False

    def begin(self, observed_at=None):
        self.accepting = True
        self.generation = str(uuid.uuid4())
        self.db.execute('insert into snapshots values(?,?,null)',
                        (self.generation, observed_at or int(time.time() * 1000)))
        self.db.commit()
        return self.generation

    def add(self, path, kind='file', size=0, modified_at=None, settled=False, captured_n=None):
        if not self.accepting:
            raise ValueError('begin an uncommitted snapshot first')
        if (not isinstance(path, str) or not path or path.startswith('/') or '\\' in path
                or any(part in ('', '.', '..') for part in path.split('/'))
                or len(path.encode('utf-8')) > 4096 or '\x00' in path):
            raise ValueError('invalid inventory metadata path')
        if kind not in ('file', 'directory') or not isinstance(size, int) or size < 0:
            raise ValueError('invalid inventory metadata')
        for parent in reversed(PurePosixPath(path).parents):
            if str(parent) != '.':
                self._insert({'path': str(parent), 'kind': 'directory', 'size': 0,
                              'modifiedAt': None, 'settled': True, 'capturedN': None}, replace=False)
        self._insert({'path': path, 'kind': kind, 'size': size, 'modifiedAt': modified_at,
                      'settled': bool(settled), 'capturedN': captured_n})

    def _insert(self, entry, replace=True):
        encoded = wire(entry)
        if len(encoded) + 2 > PAGE_BYTES:
            raise ValueError('inventory entry too large')
        self.db.execute('insert or ' + ('replace' if replace else 'ignore') + ' into entries values(?,?,?)',
                        (self.generation, entry['path'], encoded.decode('utf-8')))
        self.pending += 1
        if self.pending >= PAGE_ENTRIES:
            self.db.commit()
            self.pending = 0

    def finish(self, complete=True):
        if not self.accepting:
            raise ValueError('no open snapshot')
        self.accepting = False
        self.db.execute('update snapshots set complete=? where id=?', (bool(complete), self.generation))
        self.db.commit()
        # Keep two metadata snapshots; this database contains no retained files/history.
        keep = [r[0] for r in self.db.execute('select id from snapshots order by rowid desc limit 2')]
        self.db.execute('delete from entries where generation not in (?,?)', (keep + keep)[:2])
        self.db.execute('delete from snapshots where id not in (?,?)', (keep + keep)[:2])
        self.db.commit()
        return self.generation

    def pages(self, generation):
        entries, used = [], 2
        for (text,) in self.db.execute('select data from entries where generation=? order by path', (generation,)):
            value = json.loads(text)
            cost = len(wire(value)) + (1 if entries else 0)
            if entries and (len(entries) >= PAGE_ENTRIES or used + cost > PAGE_BYTES):
                yield entries
                entries, used = [], 2
            entries.append(value)
            used += cost
        if entries:
            yield entries

    def publish(self, generation, base, device, key):
        parsed = urllib.parse.urlsplit(base)
        if (parsed.username or parsed.password or parsed.query or parsed.fragment
                or not (parsed.scheme == 'https' or parsed.scheme == 'http' and parsed.hostname == '127.0.0.1')):
            raise ValueError('HTTPS or loopback staging API required')
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                raise ValueError('inventory redirects forbidden')
        opener = urllib.request.build_opener(NoRedirect)
        def send(action, value):
            for attempt in range(3):
                try:
                    request = urllib.request.Request(base + '/devices/' + device + '/inventory/' + action,
                        data=wire(value), headers={'Authorization': 'Bearer ' + key,
                        'Content-Type': 'application/json', 'User-Agent': 'CloudStick-Inventory-Publisher/0.1'})
                    with opener.open(request, timeout=5) as response:
                        return json.loads(response.read(8192))
                except urllib.error.URLError as error:
                    if isinstance(error, urllib.error.HTTPError) and error.code < 500:
                        raise
                    if attempt == 2:
                        raise
                    time.sleep(.1 * 2 ** attempt)
        row = self.db.execute('select observed_at,complete from snapshots where id=?', (generation,)).fetchone()
        if not row or row[1] is None:
            raise ValueError('uncommitted metadata snapshot')
        if send('begin', {'generation': generation, 'observedAt': row[0]}).get('committed'):
            return
        count = pages = 0
        for entries in self.pages(generation):
            send('page', {'generation': generation, 'page': pages, 'entries': entries,
                          'sha256': hashlib.sha256(wire(entries)).hexdigest()})
            count += len(entries)
            pages += 1
        send('commit', {'generation': generation, 'pages': pages, 'entries': count, 'complete': bool(row[1])})

    def close(self):
        self.db.close()
