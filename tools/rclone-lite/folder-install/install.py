#!/usr/bin/env python3
"""Offline folder-edition management. Run from an independently sealed source kit.

One timer activates one oneshot every 60 seconds; an already running oneshot is
never overlapped or killed for maintenance. Fresh provisioning belongs exclusively
to folder_fresh.provision. Existing data, provider credentials and verified maps
are never restored from a stale software backup.
"""
from contextlib import contextmanager
import argparse
import base64
import configparser
import ctypes
import fcntl
import hashlib
import http.client
import importlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
import types
import uuid

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
APP = Path('/opt/cloudstick-lite')
DATA = Path('/var/lib/cloudstick-lite')
CONF = Path('/etc/cloudstick-lite')
SYSTEM = Path('/etc/systemd/system')
STORE = Path('/var/backups/cloudstick-folder-install')
POLICY = CONF / 'controller.json'
BINDING = CONF / 'folder-backup-binding.json'
READY = CONF / 'folder-install-ready'
SERVICE = 'cloudstick-folder-backup.service'
TIMER = 'cloudstick-folder-backup.timer'
GUI = 'cloudstick-lite-gui.service'
OLD = 'cloudstick-lite-backup.service'
OLD_TIMER = 'cloudstick-lite-backup.timer'
CAPTURE = 'cloudstick.service'
CAPTURE_SHA = '296239299fbcb8dfc3c96bb13a35d655d424fb9ad2c7cab0fdc30e0b8b6604b9'
CAPTURE_ENV = b'[Service]\nEnvironment=CLOUDSTICK_CAPTURE_ONLY=1\n'
MANAGED = (APP/'folder_backup.py', SYSTEM/SERVICE, SYSTEM/TIMER)
REQUIRED = ('tools/rclone-lite/folder-install/install.py',
            'tools/rclone-lite/folder-install/units/'+SERVICE,
            'tools/rclone-lite/folder-install/units/'+TIMER,
            *('tools/rclone-lite/'+n for n in ('folder_backup.py','backup.py','binary_receipt.py',
                'live_export.py','live_launcher.py','reader_view.py','export_committed.py','unit_guard.py',
                'live-export.conf.in','folder_fresh.py')),
            'pi/cloudstick_service.py')
REQUIRED += ('pi/installer.py','pi/release.py','pi/setup_wizard.py','pi/cloud_setup.py',
             'pi/upload_guard.py','pi/appliance_runtime.py','pi/inventory_catalog.py','pi/progress.py',
             'pi/desktop_mode.py','tools/rclone-lite/install.py','tools/rclone-lite/download_rclone.py',
             'tools/rclone-lite/preflight.py','tools/rclone-lite/synthetic_fixture.py',
             'tools/rclone-lite/folder-install/oauth_setup.py')


class Refused(ValueError):
    """Only fixed codes leave the privileged installer."""


def need(value, code='management_needs_review'):
    if not value:
        raise Refused(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(',', ':'))+'\n').encode()


def decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            need(key not in result)
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def sync(directory):
    fd = os.open(directory, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def parents(path):
    for parent in reversed(path.parents):
        s = parent.lstat()
        if parent in (DATA/'control', DATA/'config'):
            account = pwd.getpwnam('cloudstick-lite')
            need(stat.S_ISDIR(s.st_mode) and (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode))
                 == (account.pw_uid,account.pw_gid,0o700))
        else:
            need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)


def read(path, *, owner=0, mode=None, cap=8<<20):
    parents(path)
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW), 'rb') as stream:
        s = os.fstat(stream.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == owner
             and not s.st_mode & 0o022 and s.st_size <= cap
             and (mode is None or stat.S_IMODE(s.st_mode) == mode))
        raw = stream.read(cap+1)
        t = os.fstat(stream.fileno())
        need(len(raw) == s.st_size and t.st_ctime_ns == s.st_ctime_ns and os.path.samestat(t, path.lstat()))
        return raw, [s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)]


def exclusive_rename(source, target):
    libc = ctypes.CDLL(None,use_errno=True)
    if libc.renameat2(-100,os.fsencode(source),-100,os.fsencode(target),1):
        raise OSError(ctypes.get_errno(),'exclusive publication refused')


def put(path, raw, attrs, *, replace=False, staged=None):
    parents(path)
    fd, temporary = tempfile.mkstemp(prefix='.folder-install-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fchown(stream.fileno(), attrs[0], attrs[1])
            os.fchmod(stream.fileno(), attrs[2])
            os.fsync(stream.fileno())
            s = os.fstat(stream.fileno())
        if staged is not None:
            staged(Path(temporary),[s.st_dev,s.st_ino])
        if replace:
            os.replace(temporary, path)
        else:
            exclusive_rename(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)
        sync(path.parent)
    need(read(path, owner=attrs[0]) == (raw, list(attrs)))


def source_bytes(path):
    """Content trust comes from the externally approved manifest digest."""
    parents(path)
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW), 'rb') as stream:
        s = os.fstat(stream.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == 0
             and not s.st_mode & 0o022 and s.st_size <= 8<<20)
        raw = stream.read((8<<20)+1)
        t = os.fstat(stream.fileno())
        need(len(raw) == s.st_size and os.path.samestat(t, path.lstat()) and t.st_ctime_ns == s.st_ctime_ns)
        return raw


def verify_sources(source_root, manifest, expected):
    need(re.fullmatch('[a-f0-9]{64}', expected or '') is not None, 'source_digest_required')
    raw = source_bytes(manifest)
    need(sha(raw) == expected, 'source_digest_mismatch')
    entries = decode(raw)
    need(set(entries) == {'schema_version','files'} and entries['schema_version'] == 1
         and isinstance(entries['files'], dict) and set(REQUIRED) <= entries['files'].keys())
    repository = Path(source_root).resolve().parents[1]
    sealed = {}
    for name, pin in entries['files'].items():
        need(isinstance(name, str) and name.startswith(('tools/rclone-lite/', 'pi/'))
             and all(p not in ('','.','..') for p in name.split('/'))
             and re.fullmatch('[a-f0-9]{64}', pin or '') is not None)
        path = repository/name
        need(path.resolve() == path)
        data = source_bytes(path)
        need(sha(data) == pin, 'source_member_mismatch')
        sealed[name] = data
    return sealed


class Systemd:
    def command(self, *args):
        return subprocess.run(args, check=True, capture_output=True, text=True, timeout=40,
                              env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C'}).stdout.strip()

    def prop(self, unit, key):
        result = subprocess.run(['systemctl','show',unit,'-p',key,'--value'],
                                capture_output=True,text=True,timeout=10,
                                env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C'})
        need(result.returncode in (0,4), 'manager_unavailable')
        return result.stdout.strip()

    def action(self, verb, unit):
        self.command('systemctl','--job-mode=fail',verb,unit)

    def reload(self):
        self.command('systemctl','daemon-reload')

    def jobs(self, units):
        iface = 'org.freedesktop.systemd1'
        value = decode(self.command('busctl','--json=short','call',iface,
                     '/org/freedesktop/systemd1',iface+'.Manager','ListJobs'))
        need(value['type'] == 'a(usssoo)' and isinstance(value['data'], list) and len(value['data']) == 1)
        for row in value['data'][0]:
            need(isinstance(row, list) and len(row) == 6 and row[1] not in units, 'pending_manager_job')


class Installer:
    def __init__(self, source_root=SOURCE, sealed=None, manager=None):
        self.source = Path(source_root)
        self.sealed = sealed or {}
        self.manager = manager or Systemd()
        self.uid = pwd.getpwnam('cloudstick-lite').pw_uid
        self.gid = pwd.getpwnam('cloudstick-lite').pw_gid

    def stopped(self, unit, *, absent=True):
        m = self.manager
        if m.prop(unit,'LoadState') == 'not-found':
            need(absent)
            return
        need(m.prop(unit,'ActiveState') in ('inactive','failed'))
        if unit.endswith('.service'):
            need(m.prop(unit,'MainPID') == m.prop(unit,'ControlPID') == '0')
        group = m.prop(unit,'ControlGroup')
        need(group in ('','/system.slice/'+unit))
        cgroup = Path('/sys/fs/cgroup/system.slice')/unit/'cgroup.events'
        need(not cgroup.exists() or 'populated 0' in cgroup.read_text().splitlines())

    def no_flight(self):
        path = DATA/'control/in-flight.json'
        if os.path.lexists(path):
            need(decode(read(path, owner=self.uid, mode=0o600, cap=8192)[0]) is None, 'inflight_needs_review')

    def capture_only(self):
        m = self.manager
        need(sha(read(Path('/opt/cloudstick/cloudstick_service.py'), mode=0o644)[0]) == CAPTURE_SHA)
        need(read(SYSTEM/'cloudstick.service.d/capture-only.conf', mode=0o644)[0] == CAPTURE_ENV)
        need(m.prop(CAPTURE,'ActiveState') == 'active' and m.prop(CAPTURE,'NeedDaemonReload') == 'no')
        need(not m.prop(CAPTURE,'ExecStartPost') and not m.prop(CAPTURE,'ExecStopPost'))
        need('CLOUDSTICK_CAPTURE_ONLY=1' in m.prop(CAPTURE,'Environment').split())
        starts = re.findall(r'argv\[\]=(.*?) ;',m.prop(CAPTURE,'ExecStart'))
        need(starts == ['/usr/bin/python3 /opt/cloudstick/cloudstick_service.py'])
        pre = re.findall(r'argv\[\]=(.*?) ;',m.prop(CAPTURE,'ExecStartPre'))
        need(pre in ([],['/usr/bin/python3 -B /var/lib/cloudstick-policy/guard.py'],
                     ['/usr/bin/python3 /var/lib/cloudstick-policy/guard.py']))
        condition = re.findall(r'argv\[\]=(.*?) ;',m.prop(CAPTURE,'ExecCondition'))
        need(condition in ([],['/usr/bin/python3 -B /opt/cloudstick/desktop_mode.py --allow-service-start']))
        pid = m.prop(CAPTURE,'MainPID')
        need(pid.isdecimal() and int(pid) > 1 and m.prop(CAPTURE,'ControlPID') == '0')
        proc = Path('/proc')/pid
        need((proc/'cmdline').read_bytes().split(b'\0') in
             ([b'/usr/bin/python3',b'/opt/cloudstick/cloudstick_service.py',b''],
              [b'/usr/bin/python3',b'-B',b'/opt/cloudstick/cloudstick_service.py',b'']))
        need([v for v in (proc/'environ').read_bytes().split(b'\0') if v.startswith(b'CLOUDSTICK_CAPTURE_ONLY=')]
             == [b'CLOUDSTICK_CAPTURE_ONLY=1'])
        need(m.prop(CAPTURE,'ControlGroup') == '/system.slice/'+CAPTURE)
        group = Path('/sys/fs/cgroup/system.slice')/CAPTURE
        need((group/'cgroup.procs').read_text().split() == [pid] and not any(p.is_dir() for p in group.iterdir()))
        for unit in ('cloudstick-retained.service','cloudstick-remote.service','cloudstick-health.service',
                     'cloudstick-setup.service','cloudflared.service','cloudstick-lite-catalog.socket'):
            self.stopped(unit)
            need(m.prop(unit,'UnitFileState') in ('','disabled','not-found','static','masked'))

    def installed_module(self, name):
        expected = self.sealed['tools/rclone-lite/'+name+'.py']
        need(read(APP/(name+'.py'), mode=0o644)[0] == expected)
        sys.path.insert(0, str(APP))
        try:
            module = importlib.import_module(name)
            need(Path(module.__file__) == APP/(name+'.py'))
            return module
        finally:
            sys.path.pop(0)

    def publisher(self):
        for name in ('backup','binary_receipt','live_export','live_launcher','reader_view','export_committed','unit_guard'):
            need(read(APP/(name+'.py'), mode=0o644)[0] == self.sealed['tools/rclone-lite/'+name+'.py'])
        need(read(APP/'live-export.conf.in', mode=0o644)[0] == self.sealed['tools/rclone-lite/live-export.conf.in'])
        live = self.installed_module('live_export')
        live.verify_unit()
        need(live.load()['mode'] == 'production')
        need(self.manager.prop('cloudstick-lite-export.timer','ActiveState') == 'active'
             and self.manager.prop('cloudstick-lite-export.timer','UnitFileState') == 'enabled')
        self.capture_only()
        return live

    def rc_idle(self):
        """Authenticate only after proving ownership of the fixed loopback listeners."""
        m = self.manager
        need(m.prop(GUI,'ControlGroup') == '/system.slice/'+GUI)
        pids = (Path('/sys/fs/cgroup/system.slice')/GUI/'cgroup.procs').read_text().split()
        pid = m.prop(GUI,'MainPID')
        need(pid.isdecimal() and int(pid)>1 and pids == [pid])
        receipt = self.installed_module('binary_receipt')
        receipt.verify(APP/'bin/rclone')
        need((Path('/proc')/pid/'exe').samefile(APP/'bin/rclone'))
        sockets = set()
        for pid in pids:
            for fd in (Path('/proc')/pid/'fd').iterdir():
                try: sockets.add(os.readlink(fd))
                except FileNotFoundError: pass
        ports = set()
        for table in ('tcp','tcp6'):
            for line in Path('/proc/net',table).read_text().splitlines()[1:]:
                row = line.split()
                if row[3] == '0A' and 'socket:['+row[9]+']' in sockets:
                    host, port = row[1].split(':')
                    need(table == 'tcp' and host == '0100007F')
                    ports.add(int(port,16))
        need(ports == {5572,5580,5581})
        cfg = decode(read(POLICY, mode=0o640)[0])
        header = 'Basic '+base64.b64encode((cfg['user']+':'+cfg['password']).encode()).decode()
        for op in ('job/list','core/stats','core/pid'):
            c = http.client.HTTPConnection('127.0.0.1',5572,timeout=4)
            try:
                c.request('POST','/'+op,'{}',{'Authorization':header,'Content-Type':'application/json'})
                r = c.getresponse()
                need(r.status == 200)
                raw = r.read(65537)
                need(len(raw) <= 65536)
                obj = decode(raw)
                if op == 'job/list':
                    ids, own = obj['runningIds'], r.getheader('x-rclone-jobid')
                    need(not ids or (isinstance(own,str) and own.isdecimal() and ids == [int(own)]))
                elif op == 'core/stats': need(not obj.get('transferring') and not obj.get('checking'))
                else: need(type(obj['pid']) is int and str(obj['pid']) == pid
                           and m.prop(GUI,'MainPID') == pid)
            finally:
                c.close()

    @contextmanager
    def locks(self):
        handles = []
        try:
            for path, owner, mode in ((DATA/'control/controller.lock',self.uid,0o600),
                                      (DATA/'locks/export.lock',0,0o660)):
                parents(path)
                fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                handles.append(fd)
                s = os.fstat(fd)
                need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == owner
                     and stat.S_IMODE(s.st_mode) == mode)
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                need(os.path.samestat(s,path.lstat()))
            yield
        finally:
            for fd in reversed(handles): os.close(fd)

    def unit_state(self, unit):
        m = self.manager
        load = m.prop(unit,'LoadState')
        if load == 'not-found': return {'active':False,'enabled':False,'absent':True}
        active, enabled = m.prop(unit,'ActiveState'), m.prop(unit,'UnitFileState')
        need(active in ('active','inactive','failed') and enabled in ('enabled','disabled','static'))
        return {'active':active == 'active','enabled':enabled == 'enabled','absent':False}

    def quiet(self):
        self.manager.jobs((SERVICE,TIMER,GUI,OLD,OLD_TIMER))
        self.stopped(SERVICE)
        self.stopped(OLD)
        need(self.manager.prop(OLD,'ActiveState') == 'inactive', 'old_backup_failure_needs_review')
        self.no_flight()

    def hold_timers(self):
        for unit in (TIMER,OLD_TIMER):
            if self.manager.prop(unit,'LoadState') != 'not-found':
                self.manager.action('stop',unit)
                self.manager.action('disable',unit)
        self.quiet()

    def policy(self):
        raw, attrs = read(POLICY, mode=0o640)
        cfg = decode(raw)
        need(type(cfg.get('enabled')) is bool and cfg.get('source_root') == str(DATA/'published')
             and cfg.get('state_dir') == str(DATA/'control')
             and cfg.get('export_lock') == str(DATA/'locks/export.lock'))
        need(attrs == [0,self.gid,0o640])
        return cfg

    def preservation(self):
        result = {}
        for path, owner, cap in ((DATA/'config/rclone.conf',self.uid,1<<20),
                                 (DATA/'control/verified.json',self.uid,4<<20),
                                 (CONF/'live-export.json',0,8192)):
            if os.path.lexists(path):
                result[str(path)] = sha(read(path, owner=owner, mode=0o600, cap=cap)[0])
            else:
                need(path.name == 'verified.json')
                result[str(path)] = None
        return result

    def index(self):
        path = DATA/'control/verified.json'
        return decode(read(path, owner=self.uid, mode=0o600, cap=4<<20)[0]) if os.path.lexists(path) else {}

    def binding_check(self, cfg, binding=None):
        runtime = self.installed_module('folder_backup')
        binding = binding if binding is not None else decode(read(BINDING, mode=0o640)[0])
        section = runtime.parse_section(read(DATA/'config/rclone.conf',owner=self.uid,mode=0o600)[0],
                                        cfg['destination'].split(':',1)[0])
        runtime.check_binding(cfg,binding,section,self.index())

    def render(self):
        live = self.publisher()
        base = live.checked_base(live.BASE_UNIT, live.BASE_UNIT_SHA256)
        images = re.findall(r'(?<=ProtectHome=yes\n)InaccessiblePaths=-(/[A-Za-z0-9_./-]+)\n',base)
        need(len(images) == 1)
        image = Path(images[0])
        need(image.is_absolute() and image.resolve() == image and stat.S_ISREG(image.lstat().st_mode))
        original = configparser.ConfigParser(interpolation=None)
        original.read_string(read(Path('/etc/cloudstick/cloudstick.conf'),mode=0o600,cap=65536)[0].decode())
        need(original.get('cloudstick','image',fallback='/piusb.img') == str(image), 'capture_image_deny_mismatch')
        service = self.sealed['tools/rclone-lite/folder-install/units/'+SERVICE]
        need(service.count(b'@IMAGE_DENY@') == 1)
        return {APP/'folder_backup.py':self.sealed['tools/rclone-lite/folder_backup.py'],
                SYSTEM/SERVICE:service.replace(b'@IMAGE_DENY@',os.fsencode(image)),
                SYSTEM/TIMER:self.sealed['tools/rclone-lite/folder-install/units/'+TIMER]}

    def installed(self):
        for path, data in self.render().items():
            need(read(path,mode=0o644) == (data,[0,0,0o644]))
        for unit in (SERVICE,TIMER):
            m = self.manager
            need(m.prop(unit,'FragmentPath') == str(SYSTEM/unit) and not m.prop(unit,'DropInPaths')
                 and m.prop(unit,'NeedDaemonReload') == 'no' and m.prop(unit,'Names').split() == [unit])

    def prepare_store(self):
        parents(STORE/'entry') if STORE.exists() else parents(STORE)
        if not STORE.exists():
            STORE.mkdir(mode=0o700)
            sync(STORE.parent)
        s = STORE.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o700)

    @contextmanager
    def management_lock(self):
        self.prepare_store()
        path = STORE/'manager.lock'
        fd = os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        try:
            s = os.fstat(fd)
            need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                 and (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode)) == (0,0,0o600))
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            need(os.path.samestat(s,path.lstat()))
            yield
        finally:
            os.close(fd)

    def recognized(self, *, repair=False):
        registry = STORE/'installed.json'
        if not os.path.lexists(registry):
            need(not any(os.path.lexists(p) for p in (*MANAGED,READY,BINDING)), 'unowned_target_preserved')
            need(all(self.manager.prop(u,'LoadState') == 'not-found' for u in (SERVICE,TIMER)),
                 'unknown_manager_unit')
            return False
        obj = decode(read(registry,mode=0o600)[0])
        need(set(obj) == {'schema_version','files'} and obj['schema_version'] == 1
             and set(obj['files']) == set(map(str,(*MANAGED,READY))))
        for path in (*MANAGED,READY):
            if not os.path.lexists(path):
                need(repair, 'registered_file_missing')
                continue
            raw, attrs = read(path,mode=0o640 if path == READY else 0o644)
            need(sha(raw) == obj['files'][str(path)] and attrs[:2] == [0,self.gid if path == READY else 0],
                 'unrecognized_installed_file')
        if os.path.lexists(BINDING):
            need(read(BINDING,mode=0o640)[1] == [0,self.gid,0o640])
        for unit in (SERVICE,TIMER):
            missing = not os.path.lexists(SYSTEM/unit)
            fragment = self.manager.prop(unit,'FragmentPath')
            need(not self.manager.prop(unit,'DropInPaths'))
            if repair and missing and self.manager.prop(unit,'LoadState') == 'not-found':
                need(fragment == '')
                continue
            need(fragment == str(SYSTEM/unit) and self.manager.prop(unit,'Names').split() == [unit]
                 and (repair and missing or self.manager.prop(unit,'NeedDaemonReload') == 'no'))
        return True

    def snapshot(self, path, directory, slot):
        if not os.path.lexists(path): return None
        owner = self.uid if path in (DATA/'config/rclone.conf',DATA/'control/verified.json') else 0
        raw, attrs = read(path,owner=owner)
        put(directory/slot,raw,[0,0,0o600])
        s = path.lstat()
        return {'slot':slot,'attrs':attrs,'sha256':sha(raw),'identity':[s.st_dev,s.st_ino]}

    def change(self, directory, record, path, data, attrs):
        need(str(path) not in record['changes'])
        before = self.snapshot(path,directory,'before-'+str(len(record['changes'])))
        record['changes'][str(path)] = {'before':before,'after':sha(data),'attrs':attrs}
        put(directory/'record.json',encode(record),[0,0,0o600],replace=True)
        def staged(temporary,identity):
            entry = record['changes'][str(path)]
            entry['identity'] = identity
            entry.setdefault('stages',[]).append({'name':temporary.name,'identity':identity,
                                                'sha256':sha(data),'attrs':attrs})
            put(directory/'record.json',encode(record),[0,0,0o600],replace=True)
        put(path,data,attrs,replace=before is not None,staged=staged)

    def restore_files(self, directory, record):
        self.validate_restore(directory,record)
        allowed = {*MANAGED,POLICY,BINDING,READY,STORE/'installed.json',STORE/'last',
                   DATA/'config/rclone.conf',DATA/'control/verified.json'}
        need(set(map(Path,record['changes'])) <= allowed)
        for name, entry in reversed(tuple(record['changes'].items())):
            path = Path(name)
            before = entry['before']
            if os.path.lexists(path):
                owner = self.uid if path in (DATA/'config/rclone.conf',DATA/'control/verified.json') else 0
                raw, attrs = read(path,owner=owner)
                permitted = {entry['after']}
                if before: permitted.add(before['sha256'])
                need(sha(raw) in permitted and attrs in (entry['attrs'],before['attrs'] if before else entry['attrs']),
                     'changed_target_preserved')
                s = path.lstat()
                ids = [entry['identity']] if 'identity' in entry else []
                if before: ids.append(before['identity'])
                if 'restored_identity' in entry: ids.append(entry['restored_identity'])
                need([s.st_dev,s.st_ino] in ids, 'unsealed_target_preserved')
            elif before:
                raise Refused('missing_target_preserved')
            if before:
                raw, _ = read(directory/before['slot'],mode=0o600)
                need(sha(raw) == before['sha256'])
                def staged(temporary,identity):
                    entry['restored_identity'] = identity
                    stages = entry.setdefault('stages',[])
                    need(len(stages)<8, 'recovery_attempts_need_review')
                    stages.append({'name':temporary.name,'identity':identity,
                                   'sha256':sha(raw),'attrs':before['attrs']})
                    put(directory/'record.json',encode(record),[0,0,0o600],replace=True)
                put(path,raw,before['attrs'],replace=True,staged=staged)
            elif os.path.lexists(path):
                path.unlink()
                sync(path.parent)

    def validate_restore(self, directory, record):
        allowed = {*MANAGED,POLICY,BINDING,READY,STORE/'installed.json',STORE/'last',
                   DATA/'config/rclone.conf',DATA/'control/verified.json'}
        need(set(map(Path,record['changes'])) <= allowed)
        for name, entry in record['changes'].items():
            path, before = Path(name), entry['before']
            if os.path.lexists(path):
                owner = self.uid if path in (DATA/'config/rclone.conf',DATA/'control/verified.json') else 0
                raw, attrs = read(path,owner=owner)
                pins = {entry['after']}
                ids = [entry['identity']] if 'identity' in entry else []
                if before:
                    pins.add(before['sha256'])
                    ids.append(before['identity'])
                if 'restored_identity' in entry: ids.append(entry['restored_identity'])
                s = path.lstat()
                need(sha(raw) in pins and [s.st_dev,s.st_ino] in ids
                     and attrs in (entry['attrs'],before['attrs'] if before else entry['attrs']),
                     'changed_target_preserved')
            else:
                need(before is None, 'missing_target_preserved')
            if before:
                need(re.fullmatch(r'before-[0-9]+',before['slot']) is not None)
                need(sha(read(directory/before['slot'],mode=0o600)[0]) == before['sha256'])
        self.retire_stages(record,retire=False)

    def retire_stages(self, record, *, retire):
        for name, entry in record['changes'].items():
            for stage in entry.get('stages',[]):
                need(re.fullmatch(r'\.folder-install-[A-Za-z0-9_-]{1,80}',stage['name']) is not None)
                path = Path(name).parent/stage['name']
                if os.path.lexists(path):
                    raw, attrs = read(path,owner=stage['attrs'][0])
                    s = path.lstat()
                    need([s.st_dev,s.st_ino] == stage['identity'] and sha(raw) == stage['sha256']
                         and attrs == stage['attrs'], 'unknown_staged_file_preserved')
                    if retire:
                        path.unlink()
                        sync(path.parent)

    def resume(self, states):
        """Called only after old/new scheduler exclusion and checked file restore."""
        need(not (states[OLD_TIMER]['active'] and states[TIMER]['active']))
        for unit in (GUI,OLD_TIMER,TIMER):
            state = states[unit]
            if state['absent']: continue
            self.manager.action('enable' if state['enabled'] else 'disable',unit)
            if state['active'] and self.manager.prop(unit,'ActiveState') != 'active':
                self.manager.action('start',unit)
                if unit == GUI: self.rc_idle()

    def load_setup(self):
        name = 'tools/rclone-lite/folder-install/oauth_setup.py'
        module = types.ModuleType('folder_oauth_setup')
        module.__file__ = str(HERE/'oauth_setup.py')
        exec(compile(self.sealed[name],module.__file__,'exec'),module.__dict__)
        return module

    def transaction(self, action, *, migrate_off=False):
        with self.management_lock():
            return self._transaction(action,migrate_off=migrate_off)

    def _transaction(self, action, *, migrate_off=False):
        need(not os.path.lexists(STORE/'active'), 'incomplete_transaction_use_recover')
        self.publisher()
        managed = self.recognized(repair=action == 'repair')
        cfg = self.policy()
        if action in ('setup','reconnect'):
            need(managed and not cfg['enabled'], 'setup_requires_off')
        need(managed or not cfg['enabled'] or migrate_off, 'migration_into_off_requires_explicit_choice')
        need(managed or action == 'install', 'install_required')
        states = {u:self.unit_state(u) for u in (GUI,OLD_TIMER,TIMER)}
        need(not (states[OLD_TIMER]['active'] and states[TIMER]['active']))
        directory = STORE/('txn-'+uuid.uuid4().hex)
        directory.mkdir(mode=0o700)
        record = {'schema_version':1,'action':action,'states':states,'changes':{},'phase':'prepared'}
        put(directory/'record.json',encode(record),[0,0,0o600])
        put(STORE/'active',directory.name.encode(),[0,0,0o600])
        try:
            self.hold_timers()
            with self.locks():
                self.quiet()
                if states[GUI]['active']:
                    self.rc_idle()
                    self.manager.action('stop',GUI)
                self.stopped(GUI)
                self.manager.action('disable',GUI)
                self.manager.action('disable',OLD_TIMER)
                before = self.preservation()
                cfg = self.policy()
                if action in ('install','repair'):
                    for path, data in self.render().items():
                        self.change(directory,record,path,data,[0,0,0o644])
                else:
                    self.installed()
                if action in ('setup','reconnect'):
                    cfg, updates = self.load_setup().prepare(self,cfg,reconnect=action == 'reconnect')
                    need(set(updates) <= {BINDING,DATA/'config/rclone.conf',DATA/'control/verified.json'})
                    for path, (raw,attrs) in updates.items():
                        expected = [self.uid,self.gid,0o600] if path != BINDING else [0,self.gid,0o640]
                        need(attrs == expected)
                        if path == DATA/'control/verified.json':
                            new_binding = decode(updates[BINDING][0])
                            need(before[str(path)] is None and decode(raw) == {new_binding['verified_key']:{}},
                                 'existing_history_preserved')
                        self.change(directory,record,path,raw,attrs)
                        if str(path) in before: before[str(path)] = sha(raw)
                if action in ('on','off'): cfg['enabled'] = action == 'on'
                elif not managed: cfg['enabled'] = False
                if cfg['enabled'] or action in ('setup','reconnect'): self.binding_check(cfg)
                self.change(directory,record,POLICY,encode(cfg),[0,self.gid,0o640])
                self.manager.reload()
                self.installed()
                self.quiet()
                need(self.preservation() == before, 'preservation_changed')
                ready = encode({'schema_version':1,'files':{str(p):sha(b) for p,b in self.render().items()}})
                self.change(directory,record,READY,ready,[0,self.gid,0o640])
                registry = encode({'schema_version':1,'files':{str(p):sha(read(p)[0]) for p in (*MANAGED,READY)}})
                self.change(directory,record,STORE/'installed.json',registry,[0,0,0o600])
                record['phase'] = 'committed'
                put(directory/'record.json',encode(record),[0,0,0o600],replace=True)
            self.change(directory,record,STORE/'last',directory.name.encode(),[0,0,0o600])
            (STORE/'active').unlink()
            sync(STORE)
            if cfg['enabled']:
                self.manager.action('enable',TIMER)
                self.manager.action('start',TIMER)
            return {'result':'folder_'+action,'enabled':cfg['enabled']}
        except BaseException:
            try:
                if not os.path.lexists(STORE/'active'):
                    put(STORE/'active',directory.name.encode(),[0,0,0o600])
                self._recover(directory,record)
            except BaseException:
                # Never cancel a copy, overwrite unknown bytes, or rewind maps.
                pass
            raise

    def recover(self, *, last=False):
        with self.management_lock():
            return self._load_recovery(last=last)

    def _load_recovery(self, *, last=False):
        need(not last or not os.path.lexists(STORE/'active'), 'active_transaction_needs_recover')
        pointer = STORE/('last' if last else 'active')
        name = read(pointer,mode=0o600,cap=64)[0].decode()
        need(re.fullmatch('txn-[a-f0-9]{32}',name) is not None)
        directory = STORE/name
        record = decode(read(directory/'record.json',mode=0o600)[0])
        if os.path.lexists(directory/'restored'):
            need(not last and read(directory/'restored',mode=0o600)[0] == b'1\n', 'already_restored')
            # An interrupted completion tail never rewinds configuration/maps.
            # The marker was durable only after checked file restore and resume.
            self.capture_only()
            self.resume(record['states'])
            (STORE/'active').unlink()
            sync(STORE)
            self.rearm(record['states'])
            return {'result':'folder_restored'}
        self.validate_restore(directory,record)
        if last: put(STORE/'active',name.encode(),[0,0,0o600])
        return self._recover(directory,record)

    def _recover(self, directory, record):
        if not record['changes']:
            self.resume(record['states'])
            put(directory/'restored',b'1\n',[0,0,0o600])
            (STORE/'active').unlink()
            sync(STORE)
            self.rearm(record['states'])
            return {'result':'folder_restored'}
        self.hold_timers()
        with self.locks():
            self.quiet()
            self.capture_only()
            if self.manager.prop(GUI,'ActiveState') == 'active':
                self.rc_idle()
                self.manager.action('stop',GUI)
            frozen = self.preservation()
            expected = dict(frozen)
            for name, entry in record['changes'].items():
                if name in expected:
                    expected[name] = entry['before']['sha256'] if entry['before'] else None
            self.stopped(GUI)
            self.restore_files(directory,record)
            self.retire_stages(record,retire=True)
            self.manager.reload()
            need(self.preservation() == expected)
        self.resume(record['states'])
        put(directory/'restored',b'1\n',[0,0,0o600])
        (STORE/'active').unlink()
        sync(STORE)
        self.rearm(record['states'])
        return {'result':'folder_restored'}

    def rearm(self, states):
        if states[TIMER]['active']:
            # Only the timer is restarted. The single worker/locks still prevent
            # overlap; never stop or restart an active transfer service.
            self.manager.action('restart',TIMER)


def install_baseline(source_root, *, sealed=None):
    """Fresh provisioner interface; source bytes must already be verified by CLI."""
    need(sealed is not None, 'source_digest_required')
    return Installer(source_root,sealed).transaction('install')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('fresh','install','repair','setup','reconnect','on','off','recover','rollback','status'))
    parser.add_argument('--manifest',type=Path,default=HERE/'release.json')
    parser.add_argument('--manifest-sha256',required=True)
    parser.add_argument('--archive',type=Path)
    parser.add_argument('--migrate-off',action='store_true')
    args = parser.parse_args(argv)
    need(os.geteuid() == 0, 'root_required')
    os.umask(0o077)
    sealed = verify_sources(SOURCE,args.manifest,args.manifest_sha256)
    if args.action == 'fresh':
        sys.path.insert(0,str(SOURCE))
        import folder_fresh
        need(Path(folder_fresh.__file__) == SOURCE/'folder_fresh.py')
        folder_fresh.provision(archive=args.archive)
        # Provisioning necessarily imported checkout modules. Do not let those
        # cached modules stand in for the trusted installed namespace checks.
        os.execv('/usr/bin/python3',['/usr/bin/python3','-IBS',str(HERE/'install.py'),'install',
                  '--manifest',str(args.manifest),'--manifest-sha256',args.manifest_sha256])
        raise Refused('fresh_exec_failed')
    else:
        installer = Installer(SOURCE,sealed)
        if args.action in ('recover','rollback'):
            result = installer.recover(last=args.action == 'rollback')
        elif args.action == 'status':
            installer.publisher()
            result = {'result':'folder_status','enabled':installer.policy()['enabled'],
                      'incomplete_transaction':os.path.lexists(STORE/'active')}
        else:
            result = installer.transaction(args.action,migrate_off=args.migrate_off)
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit('FOLDER_MANAGEMENT_REFUSED: preserve the journal; do not restart an uploader or retry blindly') from None
