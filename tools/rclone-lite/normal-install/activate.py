#!/usr/bin/env python3
"""Pinned default-Off code staging and manager-owned disk recovery.

Physical execution requires a separate owner-approved fixed bootstrap package.
"""
import argparse
import ast
import ctypes
import contextlib
import time
import uuid
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
MODULES = (
    'backup', 'catalog_endpoint', 'catalog_files', 'catalog_launcher',
    'catalog_watch', 'current_inventory', 'export_committed',
    'historical_browse_proof', 'historical_eligibility', 'live_export',
    'live_launcher', 'normal_layout', 'normal_source', 'normal_source_launcher',
    'reader_view', 'reconcile_inventory', 'selected_transfer', 'unit_guard',
)
ALLOWLIST = tuple(n + '.py' for n in MODULES) + (
    'live-export.conf.in', 'normal-source.conf.in',
    'catalog-units/cloudstick-lite-catalog@.service.in',
    'catalog-units/cloudstick-lite-catalog.socket',
)
CAP = 4 << 20
BLOCK = 'normal_install_refused: evidence retained; no enable authority'


class Refused(ValueError):
    def __init__(self, code, site=None):
        super().__init__(code)  # Preserve the existing reason-string API.
        self._normal_site = site


def require(ok, code, site=None):
    if not ok:
        raise Refused(code, site)


# Closed diagnostic vocabulary. Values and exception text are never identifiers.
_CAUGHT = (Refused, OSError, ValueError, KeyError, TypeError, tarfile.TarError)
_REASON_CODES = frozenset(('already_started',
 'ambiguous_promotion',
 'app_directory',
 'app_directory_changed',
 'bad_digest',
 'bad_manifest',
 'bad_plan',
 'changed_input',
 'command_nonzero',
 'command_output_bound',
 'command_timeout',
 'controller_changed',
 'controller_mode',
 'damaged_preimage',
 'damaged_preimage_or_code',
 'directory_intent_unknown',
 'directory_journal_shape',
 'directory_retire_shape',
 'duplicate_key',
 'enable_requires_separate_qualification',
 'execution_command',
 'execution_contract',
 'execution_hook',
 'execution_root',
 'fixed_root_bootstrap_required',
 'forbidden_rc_method',
 'foreign_directory',
 'foreign_existing_directory',
 'foreign_listener',
 'foreign_or_unknown_target',
 'foreign_target',
 'foreign_undo_temporary',
 'frozen_source_changed',
 'in_flight',
 'incomplete_journal',
 'incomplete_kit',
 'incomplete_or_extra_journal',
 'job_row',
 'jobs_bound',
 'jobs_type',
 'journal_changed',
 'journal_directory',
 'journal_file_mode',
 'journal_intent',
 'journal_mode_changed',
 'journal_record',
 'journal_shape',
 'journal_temporary',
 'journal_timer',
 'kernel_output_bound',
 'listener_custody',
 'lock_changed',
 'lock_custody',
 'management_pin_changed',
 'management_source_pin',
 'manager_process_custody',
 'manifest_mismatch',
 'member_mismatch',
 'missing_journal',
 'missing_member',
 'native_binary',
 'native_binary_changed',
 'native_binary_mode',
 'native_busy',
 'native_cgroup',
 'native_changed',
 'native_inactive',
 'native_job_id',
 'native_jobs_changed',
 'native_jobs_unknown',
 'native_or_controller_changed',
 'native_pid',
 'normal_config_present',
 'normal_not_off',
 'not_directory',
 'original_unit_changed',
 'oversize_kit',
 'package_directory',
 'package_mode',
 'pending_job',
 'populated_service',
 'preimage_changed',
 'private_parent',
 'promotion_target_changed',
 'property_type',
 'property_value_type',
 'rc_bound',
 'rc_close_failed',
 'rc_http',
 'rc_request_failed',
 'reader_dropin_present',
 'recovery_deadline',
 'recovery_service_not_waiting',
 'recovery_timer_unknown',
 'resume_not_journaled',
 'resume_pending_code',
 'resume_shape',
 'resumed_timer_changed',
 'scheduling_already_resuming',
 'service_cgroup',
 'service_not_quiescent',
 'stop_not_allowed',
 'temporary_owner',
 'timer_enabled_changed',
 'timer_not_allowed',
 'timer_not_stopped',
 'timer_restore_unknown',
 'timer_state',
 'timer_stop_unknown',
 'timer_unknown',
 'transaction_lock',
 'transaction_lock_changed',
 'undo_evidence_missing',
 'undo_target_changed',
 'unexpected_absence',
 'unit_not_allowed',
 'unknown_directory_temporary',
 'unknown_temporary',
 'unprotected_parent',
 'unrecognized_baseline',
 'unsafe_archive_member',
 'unsafe_file',
 'unsafe_parent',
 'unsafe_template_directory',
 'unsealed_local_import'))
_SITE_PHASE = {'build': 'offline',
 'inspect_bytes': 'offline',
 'production': 'startup',
 'Manager.get': 'execution',
 'Manager.jobs': 'execution',
 'Manager.inactive_services': 'execution',
 'Manager.timer': 'execution',
 'Manager.stop': 'execution',
 'Manager.restore': 'execution',
 'Manager.verify_execution': 'execution',
 'Manager.arm': 'execution',
 'Manager.verify_lease': 'execution',
 'Native.__init__': 'native',
 'Native.custody': 'native',
 'Native.config': 'native',
 'Native.call': 'native',
 'Native.preserved': 'native',
 'Native.idle': 'native',
 'Locks.__init__': 'lock',
 'Locks.__enter__': 'lock',
 'Locks.check': 'lock',
 'Locks.release': 'lock',
 'Locks.__exit__': 'lock',
 'Transaction.__init__': 'journal',
 'Transaction.save': 'journal',
 'Transaction.check': 'journal',
 'Transaction.validate_disk': 'journal',
 'Transaction.prepare': 'journal',
 'Transaction.stop_timers': 'journal',
 'Transaction.ensure_directory': 'journal',
 'Transaction.finish_intent': 'journal',
 'Transaction.change': 'journal',
 'Transaction.preserve': 'journal',
 'Transaction.mutation_required': 'journal',
 'Transaction.restore_timers': 'journal',
 'Transaction.stage': 'journal',
 'Transaction.recover': 'journal',
 'fallback': 'unknown',
 'lock.transaction': 'lock',
 'execution.Type': 'execution',
 'execution.Transient': 'execution',
 'execution.User': 'execution',
 'execution.Environment': 'execution',
 'execution.EnvironmentFiles': 'execution',
 'execution.PassEnvironment': 'execution',
 'execution.UnsetEnvironment': 'execution',
 'execution.RuntimeMaxUSec': 'execution',
 'execution.TimeoutStopUSec': 'execution',
 'execution.ExecStartPre': 'execution',
 'execution.ExecStartPost': 'execution',
 'execution.ExecStop': 'execution',
 'execution.ExecStopPost': 'execution',
 'execution.RootDirectory': 'execution',
 'execution.RootImage': 'execution',
 'execution.ExecStartEx': 'execution'}
_OPERATIONS = frozenset(('build', 'inspect', 'stage', 'recover', 'recover-lease', 'enable'))
_DIAGNOSTIC_CAP = 2048
_DIAGNOSTIC_AGE_NS = 300_000_000_000
_DIAGNOSTIC_RUNTIME_NS = 120_000_000_000
_DIAGNOSTIC_TRUST = None


@contextlib.contextmanager
def diagnostic_site(site):
    """Annotate only exceptions already handled by main; preserve propagation."""
    try:
        yield
    except _CAUGHT as error:
        try:
            if getattr(error, '_normal_site', None) is None:
                error._normal_site = site
        except Exception:
            pass
        raise


def failure_fields(error, operation):
    site = getattr(error, '_normal_site', None)
    if type(site) is not str or site not in _SITE_PHASE:
        site = 'fallback'
    reason = 'caught_exception'
    if isinstance(error, Refused):
        reason = 'unknown_refusal'
        if len(error.args) == 1 and type(error.args[0]) is str and error.args[0] in _REASON_CODES:
            reason = error.args[0]
    return {'reason': reason, 'site': site, 'phase': _SITE_PHASE[site],
            'operation': operation if operation in _OPERATIONS else 'unknown'}


def diagnostic_identity():
    # No config, environment or kernel reads before package trust exists.
    try:
        return {'boot': None, 'invocation': uuid.uuid4().hex, 'started_ns': time.monotonic_ns()}
    except Exception:
        return None


def diagnostic_boot():
    try:
        with open('/proc/sys/kernel/random/boot_id', 'rb') as stream:
            boot = stream.read(38).decode('ascii').strip()
        return boot if str(uuid.UUID(boot)) == boot else None
    except Exception:
        return None


def parse_failure(raw, *, boot, invocation, operation, source_sha256, earliest_ns, now_ns):
    """Pure bounded observer: no unit lookup and no configuration or filesystem I/O.

    The caller supplies the approved attempt identity/window and trusted source pin.
    A returned dict can be retained after the manager has collected its unit.
    """
    try:
        if type(raw) is not bytes or len(raw) > _DIAGNOSTIC_CAP:
            return None
        record = decode(raw)
        keys = {'schema', 'reason', 'site', 'phase', 'operation', 'boot', 'invocation',
                'started_ns', 'failed_ns', 'source_sha256'}
        if type(record) is not dict or set(record) != keys or type(record['schema']) is not int or record['schema'] != 1:
            return None
        if any(type(record[k]) is not str for k in keys - {'schema', 'started_ns', 'failed_ns'}):
            return None
        if record['reason'] not in _REASON_CODES | {'unknown_refusal', 'caught_exception'}:
            return None
        if record['site'] not in _SITE_PHASE or record['phase'] != _SITE_PHASE[record['site']]:
            return None
        if record['operation'] not in _OPERATIONS or record['operation'] != operation:
            return None
        if (record['boot'], record['invocation'], record['source_sha256']) != (boot, invocation, source_sha256):
            return None
        if str(uuid.UUID(boot)) != boot or len(invocation) != 32 or any(c not in '0123456789abcdef' for c in invocation):
            return None
        if len(source_sha256) != 64 or any(c not in '0123456789abcdef' for c in source_sha256):
            return None
        start, failed = record['started_ns'], record['failed_ns']
        if any(type(n) is not int for n in (start, failed, earliest_ns, now_ns)):
            return None
        if not (0 < earliest_ns <= start <= failed <= now_ns and
                failed-start <= _DIAGNOSTIC_RUNTIME_NS and now_ns-start <= _DIAGNOSTIC_AGE_NS):
            return None
        return record
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def diagnostic_package(receipt):
    """Read-only revalidation, used only after original startup pins succeeded.

    The existing exclusive-administrator contract applies. No trust-on-first-use,
    arbitrary directory, receipt rewrite, journal creation, or recovery action.
    """
    if os.geteuid() != 0 or HERE != PKG:
        return None
    protected_parents(PKG/'placeholder')
    directory = directory_identity(PKG)
    if directory[2:] != [0, 0, 0o700]:
        return None
    identities = {}
    for name in ('activate.py', 'release.json', 'normal.tar', 'receipt.json'):
        raw, info = snapshot(PKG/name)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o600):
            return None
        if name == 'receipt.json':
            if decode(raw) != receipt:
                return None
        elif sha(raw) != receipt[{'activate.py': 'activate', 'release.json': 'release', 'normal.tar': 'archive'}[name]]:
            return None
        identities[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return (directory, identities)


def trust_diagnostics(receipt):
    global _DIAGNOSTIC_TRUST
    try:
        stable = diagnostic_package(receipt)
        if stable is not None:
            _DIAGNOSTIC_TRUST = (dict(receipt), stable)
    except Exception:
        pass


def retain_failure(record):
    """One fixed 0600 exclusive slot; existing evidence is never overwritten.

    Best effort only. Any partial write is retained as invalid evidence, not repaired.
    Open relative to the verified held directory to avoid path substitution.
    """
    try:
        if _DIAGNOSTIC_TRUST is None:
            return False
        receipt, stable = _DIAGNOSTIC_TRUST
        if diagnostic_package(receipt) != stable or record['source_sha256'] != receipt['activate']:
            return False
        raw = encode(record)
        if parse_failure(raw, boot=record['boot'], invocation=record['invocation'],
                         operation=record['operation'], source_sha256=receipt['activate'],
                         earliest_ns=record['started_ns'], now_ns=time.monotonic_ns()) is None:
            return False
        fd = os.open(PKG, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if [info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)] != stable[0]:
                return False
            out = os.open('failure.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=fd)
            with os.fdopen(out, 'wb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                info = os.fstat(stream.fileno())
                if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == info.st_gid == 0):
                    return False
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
            return True
        finally:
            os.close(fd)
    except Exception:
        return False


def report_failure(error, operation, identity):
    # This boundary catches logger errors only, never additional application errors.
    try:
        record = {'schema': 1, **failure_fields(error, operation),
                  'boot': None, 'invocation': None, 'started_ns': None,
                  'failed_ns': time.monotonic_ns(), 'source_sha256': None}
        if identity is not None:
            record.update(identity)
        if _DIAGNOSTIC_TRUST is not None:
            record['boot'] = diagnostic_boot()
            record['source_sha256'] = _DIAGNOSTIC_TRUST[0]['activate']
        print(encode(record).decode('ascii').rstrip())
        retain_failure(record)
    except Exception:
        pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()


def decode(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            require(k not in result, 'duplicate_key')
            result[k] = v
        return result
    return json.loads(raw, object_pairs_hook=unique)


def snapshot(path):
    """Bounded regular single-link input, with no symlink ancestors."""
    path = Path(path).absolute()
    for parent in reversed(path.parents):
        require(stat.S_ISDIR(parent.lstat().st_mode), 'unsafe_parent')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= CAP,
                'unsafe_file')
        data = stream.read(CAP + 1)
        after = os.fstat(stream.fileno())
        require(len(data) == info.st_size and info.st_ctime_ns == after.st_ctime_ns
                and os.path.samestat(after, path.lstat()), 'changed_input')
        return data, after


def read(path):
    return snapshot(path)[0]


def manifest():
    data = decode(read(HERE / 'release.json'))
    require(set(data) == {'schema', 'enabled', 'files'} and data['schema'] == 1
            and data['enabled'] is False and set(data['files']) == set(ALLOWLIST), 'bad_manifest')
    require(all(isinstance(v, str) and len(v) == 64 and all(c in '0123456789abcdef' for c in v)
                for v in data['files'].values()), 'bad_digest')
    return data


def sources():
    pins = manifest()['files']
    result = {n: read(SOURCE / n) for n in ALLOWLIST}
    require(all(sha(result[n]) == pins[n] for n in ALLOWLIST), 'frozen_source_changed')
    # Include all local imports, including imports inside functions, without
    # importing runtime code or executing its provider/namespace entry points.
    for name in MODULES:
        for node in ast.walk(ast.parse(result[name + '.py'])):
            imports = ([node.module] if isinstance(node, ast.ImportFrom) else
                       [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            for dependency in imports:
                if dependency and (SOURCE / (dependency + '.py')).exists():
                    require(dependency in MODULES, 'unsealed_local_import')
    return result


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fresh(path, data, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    sync(Path(path).parent)


def noreplace(source, target):
    libc = ctypes.CDLL(None, use_errno=True)
    call = libc.renameat2
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if call(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        raise OSError(ctypes.get_errno(), 'exclusive rename refused')
    sync(Path(target).parent)


@diagnostic_site('build')
def build(output):
    members = sources()
    members['release.json'] = encode(manifest())
    # Entire tar is constructed before any output is created. No extraction.
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name, data in sorted(members.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = info.uid = info.gid = 0
            archive.addfile(info, io.BytesIO(data))
    raw = buffer.getvalue()
    require(len(raw) <= CAP, 'oversize_kit')
    inspect_bytes(raw)
    fresh(Path(output), raw)
    return {'sha256': sha(raw), 'members': len(members), 'enabled': False,
            'live_stage_supported': True}


@diagnostic_site('inspect_bytes')
def inspect_bytes(raw):
    require(len(raw) <= CAP, 'oversize_kit')
    expected = manifest()
    members = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for item in archive:
            require(item.name in (*ALLOWLIST, 'release.json') and item.name not in members
                    and item.isfile() and not item.issparse() and not item.linkname
                    and not item.pax_headers and item.mode == 0o644
                    and item.uid == item.gid == 0 and 0 <= item.size <= CAP,
                    'unsafe_archive_member')
            stream = archive.extractfile(item)
            require(stream is not None, 'missing_member')
            members[item.name] = stream.read(CAP + 1)
    require(set(members) == set(ALLOWLIST) | {'release.json'}, 'incomplete_kit')
    require(members['release.json'] == encode(expected), 'manifest_mismatch')
    require(all(sha(members[n]) == expected['files'][n] for n in ALLOWLIST), 'member_mismatch')
    return {'sha256': sha(raw), 'members': len(members), 'enabled': False,
            'live_stage_supported': True}


# Fixed production paths. No path/config/provider callbacks are accepted by CLI.
APP = Path('/opt/cloudstick-lite')
PKG = Path('/var/backups/cloudstick/normal-install-r1')
JOURNAL = PKG / 'journal'
CONTROL = Path('/var/lib/cloudstick-lite/control')
CONFIG = Path('/etc/cloudstick-lite/controller.json')
EXPORT_LOCK = Path('/var/lib/cloudstick-lite/locks/export.lock')
LEASE = 'cloudstick-normal-r1-recovery'
STAGER = 'cloudstick-normal-r1-stage.service'
MANUAL_RECOVERY = 'cloudstick-normal-r1-manual-recovery.service'
TIMERS = ('cloudstick-lite-backup.timer', 'cloudstick-lite-export.timer')
SERVICES = ('cloudstick-lite-backup.service', 'cloudstick-lite-export.service')
GUI = 'cloudstick-lite-gui.service'
IFACE = 'org.freedesktop.systemd1'
# Literal old-file receipts, NOT candidate pins or normalized unit hashes.
OLD = {
    'backup.py': '6a4d55e642eb5b452dccb84699817a61db8a860872d132c21abd4f3352abc6e8',
    'export_committed.py': '63e05141e62b278f641cd28a167f7a4dd37b88a2976e62392c40ba3c7adbe481',
    'live-export.conf.in': '5e75be24f15472a230ecb0fd2c8f186877eee655d794dd5252dea9c4ddbd1755',
    'live_export.py': '39b79934d2b3a14befe042cbb5b9ea2c310beb579e0125183c2a8a1652d27c2c',
    'live_launcher.py': 'b9cc518184c2d59dc04c8f69d42d519224f0c587c3cf0ed007ab069261972ea7',
    'reader_view.py': 'a27b5152a6dd9394b23126c311a640826c766f3010ec0d58dd55e3bf6a4f22cc',
    'unit_guard.py': 'c788bb44a9e2248d2b588c5cbb81a5b45a7377a8bfcddb4b24f4b9257c22ae2e',
}
# Receipt did not collect these three paths. An explicit absence-only plan is
# conservative: existing bytes at any of them are refused, never adopted.
ABSENCE_ONLY_UNCOLLECTED = ('catalog_launcher.py',
    'catalog-units/cloudstick-lite-catalog@.service.in',
    'catalog-units/cloudstick-lite-catalog.socket')
UNIT_PINS = {'/etc/systemd/system/cloudstick-lite-backup.service': 'ee6c3ac57b5c0d99cf7226333126c5123f43a93c69561ae0dfb7efa6bf8e527e', '/etc/systemd/system/cloudstick-lite-backup.timer': 'fbf272d23af90e4ecadcd7a66b228ad107a09918db4a2b4fd98b0628deb87c4d', '/etc/systemd/system/cloudstick-lite-export.service': '79c41de842af73d5fa214daa45f179b6380480d29db907998d006658b14a80fd', '/etc/systemd/system/cloudstick-lite-export.service.d/live-export.conf': 'd61dad2d57fe41008789246c71fffd27d91fd97a848c8a273aabdb180c542914', '/etc/systemd/system/cloudstick-lite-export.timer': '197d539de045800d07a5d1ec206658a60712da848d7d12f1515f0d090716c4bf', '/etc/systemd/system/cloudstick-lite-gui.service': '68c809871e9a589d225d69b9e9d3415a12a13147f82b472ae050d925128c2b16', '/etc/systemd/system/cloudstick.service': 'cb08b75f1bcff000cfde0613e9c1b0d0ebfadbc7d481e679af4e577e56c9c28c'}
BINARY_SHA = 'ee07f4d157b53d7b3e4f428aa292b30c1958525eb43afa49291b9b6e988a0ea3'


def protected_parents(path, exceptions=None):
    exceptions = exceptions or {}
    for parent in reversed(Path(path).absolute().parents):
        s = parent.lstat()
        expected = exceptions.get(parent)
        require(stat.S_ISDIR(s.st_mode), 'unsafe_parent')
        if expected:
            require((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == expected, 'private_parent')
        else:
            require(s.st_uid == 0 and not s.st_mode & 0o022, 'unprotected_parent')


def identity(path, absent=False):
    try:
        raw, s = snapshot(path)
    except FileNotFoundError:
        require(absent and not os.path.lexists(path), 'unexpected_absence')
        return None
    return dict(dev=s.st_dev, ino=s.st_ino, uid=s.st_uid, gid=s.st_gid,
                mode=stat.S_IMODE(s.st_mode), sha256=sha(raw))


def directory_identity(path):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode), 'not_directory')
    return [s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)]


def command(argv, seconds=5):
    """Bound output while reading, distinguish timeout/nonzero/signal from data."""
    import selectors
    import subprocess
    import time
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, start_new_session=True)
    out = bytearray()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(p.stdout, selectors.EVENT_READ)
            until = time.monotonic() + seconds
            while selector.get_map():
                require(time.monotonic() < until, 'command_timeout')
                for key, _ in selector.select(min(.1, max(0, until-time.monotonic()))):
                    data = os.read(key.fd, 8192)
                    if not data:
                        selector.unregister(key.fileobj)
                    out.extend(data)
                    require(len(out) <= 65536, 'command_output_bound')
            require(p.wait(timeout=max(.01, until-time.monotonic())) == 0, 'command_nonzero')
        return out.decode('utf-8').strip()
    finally:
        if p.poll() is None:
            p.kill()  # ONLY our bounded external query/command, never a service/job.
        p.wait()
        p.stdout.close()


class Manager:
    UNITS = (*TIMERS, *SERVICES, GUI, LEASE+'.timer', LEASE+'.service', STAGER, MANUAL_RECOVERY)

    @diagnostic_site('Manager.get')
    def get(self, unit, interface, name, kind):
        require(unit in self.UNITS, 'unit_not_allowed')
        # Direct known object path: no GetUnit reference to collectible units.
        obj = '/org/freedesktop/systemd1/unit/' + ''.join(
            c if c.isascii() and c.isalnum() else '_%02x' % ord(c) for c in unit)
        value = decode(command(['/usr/bin/busctl', '--json=short', 'get-property',
            IFACE, obj, IFACE+'.'+interface, name]))
        require(value.get('type') == kind and 'data' in value, 'property_type')
        data = value['data']
        types = {'s': str, 'o': str, 'b': bool, 't': int, 'u': int, 'as': list}
        if kind in types:
            require(type(data) is types[kind], 'property_value_type')
        return data

    @diagnostic_site('Manager.jobs')
    def jobs(self):
        value = decode(command(['/usr/bin/busctl', '--json=short', 'call', IFACE,
            '/org/freedesktop/systemd1', IFACE+'.Manager', 'ListJobs']))
        require(value.get('type') == 'a(usssoo)' and type(value.get('data')) is list
                and len(value['data']) == 1, 'jobs_type')
        rows = value['data'][0]
        require(type(rows) is list and len(rows) <= 256, 'jobs_bound')
        for row in rows:
            require(type(row) is list and len(row) == 6 and type(row[0]) is int
                    and all(type(c) is str for c in row[1:]), 'job_row')
            require(row[1] not in (*TIMERS, *SERVICES), 'pending_job')

    @diagnostic_site('Manager.inactive_services')
    def inactive_services(self):
        self.jobs()
        for unit in SERVICES:
            g = lambda iface, key, kind: self.get(unit, iface, key, kind)
            require(g('Unit', 'LoadState', 's') == 'loaded'
                    and g('Unit', 'ActiveState', 's') == 'inactive'
                    and g('Unit', 'SubState', 's') == 'dead'
                    and g('Service', 'Result', 's') == 'success'
                    and g('Service', 'MainPID', 'u') == g('Service', 'ControlPID', 'u') == 0
                    and g('Unit', 'Job', '(uo)') == [0, '/'], 'service_not_quiescent')
            group = g('Service', 'ControlGroup', 's')
            require(group in ('', '/system.slice/'+unit), 'service_cgroup')
            cg = Path('/sys/fs/cgroup/system.slice') / unit
            try:
                cg.lstat()
            except FileNotFoundError:
                pass
            else:
                require('populated 0' in read_kernel(cg/'cgroup.events').decode().splitlines(),
                        'populated_service')

    @diagnostic_site('Manager.timer')
    def timer(self, unit, *, resumed=False):
        require(unit in TIMERS, 'timer_not_allowed')
        require(self.get(unit, 'Unit', 'LoadState', 's') == 'loaded'
                and self.get(unit, 'Unit', 'Job', '(uo)') == [0, '/'], 'timer_unknown')
        enabled = self.get(unit, 'Unit', 'UnitFileState', 's')
        active = self.get(unit, 'Unit', 'ActiveState', 's')
        sub = self.get(unit, 'Unit', 'SubState', 's')
        require(enabled in ('enabled', 'disabled')
                and ((active, sub) in (('active', 'waiting'), ('inactive', 'dead'))
                     or (resumed and (active, sub) == ('active', 'running'))), 'timer_state')
        return {'enabled': enabled, 'active': active}

    @diagnostic_site('Manager.stop')
    def stop(self, unit):
        require(unit in TIMERS, 'stop_not_allowed')
        command(['/usr/bin/systemctl', '--job-mode=fail', 'stop', unit])
        require(self.timer(unit)['active'] == 'inactive', 'timer_stop_unknown')

    @diagnostic_site('Manager.restore')
    def restore(self, unit, prior):
        # We never enable/disable; those states must remain exactly as captured.
        require(self.timer(unit, resumed=True)['enabled'] == prior['enabled'], 'timer_enabled_changed')
        command(['/usr/bin/systemctl', '--job-mode=fail',
                 'start' if prior['active'] == 'active' else 'stop', unit])
        require(self.timer(unit, resumed=True) == prior, 'timer_restore_unknown')

    @diagnostic_site('Manager.verify_execution')
    def verify_execution(self, unit, argv, running=False):
        import time
        require(self.get(unit, 'Service', 'Type', 's') == 'exec',
                'execution_contract', 'execution.Type')
        require(self.get(unit, 'Unit', 'Transient', 'b') is True,
                'execution_contract', 'execution.Transient')
        require(self.get(unit, 'Service', 'User', 's') in ('', 'root'),
                'execution_contract', 'execution.User')
        require(self.get(unit, 'Service', 'Environment', 'as') == [],
                'execution_contract', 'execution.Environment')
        require(self.get(unit, 'Service', 'EnvironmentFiles', 'a(sb)') == [],
                'execution_contract', 'execution.EnvironmentFiles')
        require(self.get(unit, 'Service', 'PassEnvironment', 'as') == [],
                'execution_contract', 'execution.PassEnvironment')
        require(self.get(unit, 'Service', 'UnsetEnvironment', 'as') == [],
                'execution_contract', 'execution.UnsetEnvironment')
        require(self.get(unit, 'Service', 'RuntimeMaxUSec', 't') == 120000000,
                'execution_contract', 'execution.RuntimeMaxUSec')
        require(self.get(unit, 'Service', 'TimeoutStopUSec', 't') == 5000000,
                'execution_contract', 'execution.TimeoutStopUSec')
        for hook in ('ExecStartPre', 'ExecStartPost', 'ExecStop', 'ExecStopPost'):
            require(self.get(unit, 'Service', hook, 'a(sasbttttuii)') == [], 'execution_hook',
                    'execution.'+hook)
        require(self.get(unit, 'Service', 'RootDirectory', 's') == '',
                'execution_root', 'execution.RootDirectory')
        require(self.get(unit, 'Service', 'RootImage', 's') == '',
                'execution_root', 'execution.RootImage')
        rows = self.get(unit, 'Service', 'ExecStartEx', 'a(sasasttttuii)')
        require(type(rows) is list and len(rows) == 1 and len(rows[0]) == 10
                and rows[0][:3] == [argv[0], argv, []], 'execution_command', 'execution.ExecStartEx')
        if running:
            pid = self.get(unit, 'Service', 'MainPID', 'u')
            require(pid == os.getpid()
                    and self.get(unit, 'Service', 'ControlGroup', 's') == '/system.slice/'+unit
                    and read_kernel(Path('/proc/self/cmdline')).split(b'\0')[:-1]
                    == [s.encode() for s in argv]
                    and read_kernel(Path('/sys/fs/cgroup/system.slice')/unit/'cgroup.procs').split()
                    == [str(pid).encode()], 'manager_process_custody')

    @diagnostic_site('Manager.arm')
    def arm(self):
        import time
        # Missing lookup/command outcomes are errors, never interpreted inactive.
        # systemd-run refuses any preexisting fixed unit; it cannot replace one.
        command(['/usr/bin/systemd-run', '--unit='+LEASE, '--on-active=180s',
                 '--timer-property=AccuracySec=1s', '--timer-property=RemainAfterElapse=no', '--collect', '--property=Type=exec',
                 '--property=RuntimeMaxSec=120s', '--property=TimeoutStopSec=5s',
                 '/usr/bin/python3', '-I', '-B', '-S', str(PKG/'activate.py'), 'recover-lease'])
        self.verify_lease()

    @diagnostic_site('Manager.verify_lease')
    def verify_lease(self, minimum=125):
        import time
        self.verify_execution(LEASE+'.service', recovery_argv())
        require(self.get(LEASE+'.service', 'Unit', 'ActiveState', 's') == 'inactive'
                and self.get(LEASE+'.service', 'Unit', 'SubState', 's') == 'dead'
                and self.get(LEASE+'.service', 'Service', 'MainPID', 'u') == 0
                and self.get(LEASE+'.service', 'Service', 'ControlPID', 'u') == 0
                and self.get(LEASE+'.service', 'Unit', 'Job', '(uo)') == [0, '/'],
                'recovery_service_not_waiting')
        require(self.get(LEASE+'.timer', 'Unit', 'Transient', 'b') is True
                and self.get(LEASE+'.timer', 'Unit', 'ActiveState', 's') == 'active'
                and self.get(LEASE+'.timer', 'Unit', 'SubState', 's') == 'waiting'
                and self.get(LEASE+'.timer', 'Unit', 'Triggers', 'as') == [LEASE+'.service'],
                'recovery_timer_unknown')
        deadline = self.get(LEASE+'.timer', 'Timer', 'NextElapseUSecMonotonic', 't') / 1e6
        require(minimum < deadline-time.monotonic() <= 182, 'recovery_deadline')


def recovery_argv():
    return ['/usr/bin/python3', '-I', '-B', '-S', str(PKG/'activate.py'), 'recover-lease']


def read_kernel(path):
    # proc/cgroup pseudo-files have st_size=0 and cannot use regular read().
    with open(path, 'rb') as stream:
        data = stream.read(262145)
    require(len(data) <= 262144, 'kernel_output_bound')
    return data


class Native:
    @diagnostic_site('Native.__init__')
    def __init__(self, manager):
        self.manager = manager
        self.pid = None
        self.start = None
        self.cfg_raw = None
        self.binary_identity = None

    @diagnostic_site('Native.custody')
    def custody(self):
        m = self.manager
        require(m.get(GUI, 'Unit', 'ActiveState', 's') == 'active', 'native_inactive')
        pid = m.get(GUI, 'Service', 'MainPID', 'u')
        require(type(pid) is int and pid > 1, 'native_pid')
        proc = Path('/proc')/str(pid)
        binary = APP/'bin/rclone'
        protected_parents(binary)
        b = binary.lstat()
        require(stat.S_ISREG(b.st_mode) and b.st_uid == 0 and b.st_nlink == 1
                and stat.S_IMODE(b.st_mode) == 0o755, 'native_binary_mode')
        pinned = (b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns, b.st_ctime_ns)
        if self.binary_identity is None:
            with open(binary, 'rb') as f:
                before = os.fstat(f.fileno())
                digest = hashlib.file_digest(f, 'sha256').hexdigest()
                after = os.fstat(f.fileno())
            require(digest == BINARY_SHA and all(getattr(before, k) == getattr(after, k) for k in
                    ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns', 'st_ctime_ns'))
                    and os.path.samestat(before, binary.lstat()),
                    'native_binary_changed')
            self.binary_identity = pinned
        require(self.binary_identity == pinned and (proc/'exe').samefile(binary), 'native_binary')
        start = read_kernel(proc/'stat').rsplit(b')', 1)[1].split()[19]
        require(self.pid in (None, pid) and self.start in (None, start), 'native_changed')
        require(m.get(GUI, 'Service', 'ControlGroup', 's') == '/system.slice/'+GUI
                and read_kernel(Path('/sys/fs/cgroup/system.slice')/GUI/'cgroup.procs').split()
                == [str(pid).encode()], 'native_cgroup')
        listeners = []
        for table in ('tcp', 'tcp6'):
            for line in read_kernel(Path('/proc/net')/table).decode().splitlines()[1:]:
                row = line.split()
                if row[1].split(':')[1] == '15C4' and row[3] == '0A':
                    require(table == 'tcp' and row[1] == '0100007F:15C4', 'foreign_listener')
                    listeners.append(row[9])
        require(len(listeners) == 1 and 'socket:['+listeners[0]+']' in
                {os.readlink(p) for p in (proc/'fd').iterdir()}, 'listener_custody')
        self.pid, self.start = pid, start

    @diagnostic_site('Native.config')
    def config(self):
        self.custody()  # No credential read before listener/executable proof.
        protected_parents(CONFIG)
        s = CONFIG.lstat()
        import grp
        require((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) ==
                (0, grp.getgrnam('cloudstick-lite').gr_gid, 0o640), 'controller_mode')
        raw = read(CONFIG)
        cfg = decode(raw)
        require(cfg.get('state_dir') == str(CONTROL)
                and cfg.get('export_lock') == str(EXPORT_LOCK)
                and cfg.get('api_url') == 'http://127.0.0.1:5572'
                and ('normal_layout' not in cfg or
                     (type(cfg['normal_layout']) is dict and set(cfg['normal_layout']) == {'enabled'}
                      and cfg['normal_layout']['enabled'] is False)),
                'normal_not_off')
        require(self.cfg_raw in (None, raw), 'controller_changed')
        self.cfg_raw = raw
        return cfg

    @diagnostic_site('Native.call')
    def call(self, endpoint, body):
        import base64
        import http.client
        require(endpoint in ('job/list', 'job/status'), 'forbidden_rc_method')
        cfg = self.config()
        conn = http.client.HTTPConnection('127.0.0.1', 5572, timeout=4)
        try:
            auth = base64.b64encode((cfg['user']+':'+cfg['password']).encode()).decode()
            conn.request('POST', '/'+endpoint, encode(body),
                         {'Authorization': 'Basic '+auth, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            require(response.status == 200, 'rc_http')
            raw = response.read(262145)
            require(len(raw) <= 262144, 'rc_bound')
            result = decode(raw)
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            raise Refused('rc_request_failed') from None
        finally:
            try:
                conn.close()
            except (OSError, http.client.HTTPException):
                raise Refused('rc_close_failed') from None
            finally:
                self.custody()
        return result

    @diagnostic_site('Native.preserved')
    def preserved(self, expected, *, running=False):
        # Completed no-ops inspect policy bytes without credentials or RC calls.
        if running:
            self.custody()
            require((self.pid, self.start.decode()) == (expected['pid'], expected['start']),
                    'native_changed')
        protected_parents(CONFIG)
        import grp
        info = CONFIG.lstat()
        require((info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) ==
                (0, grp.getgrnam('cloudstick-lite').gr_gid, 0o640), 'controller_mode')
        require(sha(read(CONFIG)) == expected['controller_sha'], 'controller_changed')

    @diagnostic_site('Native.idle')
    def idle(self):
        self.config()
        jobs = self.call('job/list', {}).get('jobids')
        require(type(jobs) is list and len(jobs) <= 64
                and all(type(job) is int and job >= 0 for job in jobs)
                and len(set(jobs)) == len(jobs), 'native_jobs_unknown')
        for job in jobs:
            require(type(job) is int and job >= 0, 'native_job_id')
            require(self.call('job/status', {'jobid': job}).get('finished') is True, 'native_busy')
        require(self.call('job/list', {}).get('jobids') == jobs, 'native_jobs_changed')
        self.custody()
        return {'pid': self.pid, 'start': self.start.decode(), 'controller_sha': sha(self.cfg_raw)}


class Locks:
    @diagnostic_site('Locks.__init__')
    def __init__(self, *, quiescent=True):
        self.quiescent = quiescent
        self.fds = []
        self.parents = {}

    @diagnostic_site('Locks.__enter__')
    def __enter__(self):
        import fcntl
        import pwd
        import grp
        uid, gid = pwd.getpwnam('cloudstick-lite').pw_uid, grp.getgrnam('cloudstick-lite').gr_gid
        self.parents = {CONTROL: (uid, gid, 0o700), CONTROL.parent: (0, gid, 0o750),
                        EXPORT_LOCK.parent: (0, gid, 0o750)}
        try:
            for path, attrs in ((CONTROL/'controller.lock', (uid, gid, 0o600)),
                                (EXPORT_LOCK, (0, gid, 0o660))):
                protected_parents(path, self.parents)
                fd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                self.fds.append((fd, path, attrs, None))
                s = os.fstat(fd)
                require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1
                        and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == attrs
                        and os.path.samestat(s, path.lstat()), 'lock_custody')
                if self.quiescent:
                    fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
                self.fds[-1] = (fd, path, attrs, (s.st_dev, s.st_ino))
            self.check()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    @diagnostic_site('Locks.check')
    def check(self):
        for fd, path, attrs, ident in self.fds:
            protected_parents(path, self.parents)
            s = os.fstat(fd)
            require(os.path.samestat(s, path.lstat()) and (s.st_dev, s.st_ino) == ident
                    and (s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == attrs, 'lock_changed')
        if not self.quiescent:
            return
        flight = CONTROL/'in-flight.json'
        protected_parents(flight, self.parents)
        s = flight.lstat()
        require((s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) == self.parents[CONTROL][:2]+(0o600,)
                and read(flight).strip() == b'null', 'in_flight')

    @diagnostic_site('Locks.release')
    def release(self):
        import fcntl
        self.check()
        for fd, _, _, _ in self.fds:
            fcntl.flock(fd, fcntl.LOCK_UN)
        self.quiescent = False

    @diagnostic_site('Locks.__exit__')
    def __exit__(self, *args):
        for fd, _, _, _ in reversed(self.fds):
            os.close(fd)
        self.fds.clear()


class Transaction:
    """Production disk transaction; adapters replace only OS boundaries in tests.

    Exclusive administrator maintenance is required in addition to the locks.
    Renames are conditional on identity checks under that contract, not Linux CAS.
    """
    @diagnostic_site('Transaction.__init__')
    def __init__(self, app, journal, manager, native, locks, *, owner=(0, 0)):
        self.app, self.journal = Path(app), Path(journal)
        self.owner = owner
        self.manager, self.native, self.locks = manager, native, locks
        self.enforce_lease = False
        self.state = decode(read(self.journal/'state.json')) if self.journal.exists() else None

    @diagnostic_site('Transaction.save')
    def save(self):
        fresh(self.journal/'state.next', encode(self.state))
        os.replace(self.journal/'state.next', self.journal/'state.json')
        sync(self.journal)

    @diagnostic_site('Transaction.check')
    def check(self, stopped=True):
        self.locks.check()
        if self.enforce_lease:
            self.manager.verify_lease(minimum=5)
        self.manager.inactive_services()
        observed = self.native.idle()
        if self.state:
            require(observed == self.state['native'], 'native_or_controller_changed')
        if stopped:
            for t in TIMERS:
                require(self.manager.timer(t)['active'] == 'inactive', 'timer_not_stopped')
        return observed

    @diagnostic_site('Transaction.validate_disk')
    def validate_disk(self):
        require(self.state is not None and self.state.get('schema') == 2
                and set(self.state['records']) == set(ALLOWLIST), 'incomplete_journal')
        required = {'schema', 'phase', 'native', 'records', 'timers', 'timer_intent', 'intent',
                    'directories', 'directory_intent', 'directory_retire', 'existing_directory'}
        extras = set(self.state) - required
        require(not (extras - {'lease_observed', 'resume'}) and required <= set(self.state)
                and self.state['phase'] in ('prepared', 'armed', 'applying', 'staged',
                                           'stage_complete', 'restoring', 'restored', 'resuming')
                and set(self.state['timers']) == set(TIMERS)
                and self.state['timer_intent'] in (None, *TIMERS)
                and set(self.state['directories']) <= {'catalog-units'}, 'journal_shape')
        resume = self.state.get('resume')
        if resume is not None:
            require(set(resume) == {'final', 'done', 'lease'}
                    and resume['final'] in ('stage_complete', 'restored')
                    and type(resume['lease']) is bool and type(resume['done']) is list
                    and resume['done'] == list(TIMERS[:len(resume['done'])])
                    and len(resume['done']) <= len(TIMERS), 'resume_shape')
        if self.state['phase'] == 'resuming':
            require(resume is not None and self.state['intent'] is None
                    and self.state['directory_intent'] is None
                    and self.state['directory_retire'] is None, 'resume_pending_code')
        for timer in self.state['timers'].values():
            require(set(timer) == {'enabled', 'active'} and timer['enabled'] in ('enabled', 'disabled')
                    and timer['active'] in ('active', 'inactive'), 'journal_timer')
        intent = self.state['intent']
        if intent:
            require(set(intent) == {'name', 'direction', 'old', 'new', 'temporary', 'remove'}
                    and intent['name'] in ALLOWLIST and intent['direction'] in ('apply', 'restore')
                    and type(intent['remove']) is bool, 'journal_intent')
            target = Path(intent['name'])
            require(intent['temporary'] == str(target.with_name('.normal-'+target.name+'-'+intent['direction']))
                    and (not intent['remove'] or (intent['direction'] == 'restore' and intent['new'] is None)),
                    'journal_temporary')
        expected_files = {'state.json'}
        for name, rec in self.state['records'].items():
            keys = {'before', 'current', 'after_sha', 'after_identity'}
            if rec['before'] is not None:
                keys.add('before_identity')
            require(set(rec) == keys, 'journal_record')
            for suffix in ('before', 'after') if rec['before'] is not None else ('after',):
                expected_files.add(name.replace('/', '_')+'.'+suffix)
            for direction in ('apply', 'restore'):
                temp = (self.app/name).with_name('.normal-'+Path(name).name+'-'+direction)
                if os.path.lexists(temp):
                    require(intent is not None and intent['temporary'] == str(temp.relative_to(self.app)),
                            'unknown_temporary')
        require({p.name for p in self.journal.iterdir()} == expected_files, 'incomplete_or_extra_journal')
        di = self.state['directory_intent']
        if di:
            require(set(di) == {'temporary', 'identity'} and di['temporary'] == '.normal-directory'
                    and not self.state['directories'] and self.state['existing_directory'] is None,
                    'directory_journal_shape')
        elif os.path.lexists(self.app/'.normal-directory'):
            raise Refused('unknown_directory_temporary')
        retire = self.state['directory_retire']
        require(retire is None or (set(retire) == {'name', 'identity'}
                and retire['name'] == 'catalog-units'
                and self.state['directories'].get(retire['name']) == retire['identity']), 'directory_retire_shape')
        for name, rec in self.state['records'].items():
            for suffix, expected in (('after', rec['after_sha']),
                                     ('before', rec['before']['sha256'] if rec['before'] else None)):
                if expected is not None:
                    require(identity(self.journal/(name.replace('/', '_')+'.'+suffix)) == rec[suffix+'_identity']
                            and rec[suffix+'_identity']['sha256'] == expected, 'damaged_preimage_or_code')
            intent = self.state['intent']
            accepted = [rec['current']]
            if intent and intent['name'] == name:
                accepted = [intent['old'], intent['new']]
            require(identity(self.app/name, absent=True) in accepted, 'foreign_target')
        if self.state['existing_directory'] is not None:
            require(directory_identity(self.app/'catalog-units') == self.state['existing_directory'],
                    'foreign_existing_directory')
        for relative, ident in self.state['directories'].items():
            path = self.app/relative
            if not path.exists() and retire is not None and retire['name'] == relative:
                continue
            require(directory_identity(path) == ident, 'foreign_directory')

    @diagnostic_site('Transaction.prepare')
    def prepare(self, members, baseline):
        require(self.state is None and set(members) == set(baseline) == set(ALLOWLIST), 'bad_plan')
        observed = self.check(stopped=False)
        records = {}
        for name in ALLOWLIST:
            current = identity(self.app/name, absent=True)
            require((current is None and baseline[name] is None) or
                    (current is not None and current['sha256'] == baseline[name]
                     and (current['uid'], current['gid'], current['mode']) == (*self.owner, 0o644)),
                    'unrecognized_baseline')
            records[name] = {'before': current, 'current': current, 'after_sha': sha(members[name])}
        prior = {t: self.manager.timer(t) for t in TIMERS}
        self.journal.mkdir(mode=0o700)
        sync(self.journal.parent)
        for name, rec in records.items():
            key = name.replace('/', '_')
            if rec['before']:
                fresh(self.journal/(key+'.before'), read(self.app/name))
                rec['before_identity'] = identity(self.journal/(key+'.before'))
                require(identity(self.app/name) == rec['before'], 'preimage_changed')
            fresh(self.journal/(key+'.after'), members[name])
            rec['after_identity'] = identity(self.journal/(key+'.after'))
        self.state = {'schema': 2, 'phase': 'prepared', 'native': observed, 'records': records,
                      'timers': prior, 'timer_intent': None, 'intent': None,
                      'directories': {}, 'directory_intent': None, 'directory_retire': None,
                      'existing_directory': directory_identity(self.app/'catalog-units')
                      if (self.app/'catalog-units').exists() else None}
        self.save()  # Durable complete preimages/timer states before manager changes.

    @diagnostic_site('Transaction.stop_timers')
    def stop_timers(self, crash=lambda p: None):
        for t in TIMERS:
            require(self.manager.timer(t)['enabled'] == self.state['timers'][t]['enabled'],
                    'timer_enabled_changed')
            self.state['timer_intent'] = t
            self.save()
            crash('timer:intent')
            self.manager.stop(t)
            crash('timer:stopped')
            self.state['timer_intent'] = None
            self.save()

    @diagnostic_site('Transaction.ensure_directory')
    def ensure_directory(self, crash):
        path = self.app/'catalog-units'
        if self.state['directory_intent']:
            intent = self.state['directory_intent']
            temp = self.app/intent['temporary']
            if path.exists():
                require(directory_identity(path) == intent['identity'] and not os.path.lexists(temp),
                        'foreign_directory')
            else:
                require(directory_identity(temp) == intent['identity'], 'directory_intent_unknown')
                noreplace(temp, path)
                crash('directory:renamed')
            self.state['directories']['catalog-units'] = intent['identity']
            self.state['directory_intent'] = None
            self.save()
        if not path.exists():
            temp = self.app/'.normal-directory'
            temp.mkdir(mode=0o755)
            sync(self.app)
            self.state['directory_intent'] = {'temporary': temp.name, 'identity': directory_identity(temp)}
            self.save()
            crash('directory:intent')
            self.ensure_directory(crash)
        else:
            require(directory_identity(path)[2:] == [*self.owner, 0o755], 'unsafe_template_directory')

    @diagnostic_site('Transaction.finish_intent')
    def finish_intent(self, crash):
        intent = self.state['intent']
        name = intent['name']
        target, temp = self.app/name, self.app/intent['temporary']
        current = identity(target, absent=True)
        new = intent['new']
        if intent['remove']:
            # Fresh targets undo via owned inode rename, then conditional unlink.
            if current == intent['old']:
                require(not os.path.lexists(temp), 'foreign_undo_temporary')
                self.check()
                require(identity(target) == intent['old'] and not os.path.lexists(temp), 'undo_target_changed')
                noreplace(target, temp)
                crash('restore:renamed')
            else:
                require(current is None, 'foreign_target')
            require(identity(temp) == intent['old'], 'undo_evidence_missing')
            self.check()
            temp.unlink()
            sync(temp.parent)
            # Crash after unlink before save is intentionally unknown: no guessing.
        elif current == new:
            require(not os.path.lexists(temp), 'ambiguous_promotion')
        else:
            require(current == intent['old'] and identity(temp) == new, 'foreign_or_unknown_target')
            self.check()
            require(identity(target, absent=True) == current and identity(temp) == new, 'promotion_target_changed')
            if current is None:
                noreplace(temp, target)
            else:
                os.replace(temp, target)
                sync(target.parent)
            crash(intent['direction']+':renamed')
        self.state['records'][name]['current'] = new
        self.state['intent'] = None
        self.save()

    @diagnostic_site('Transaction.change')
    def change(self, direction, crash=lambda p: None):
        require(self.state['phase'] != 'resuming', 'scheduling_already_resuming')
        self.validate_disk()
        # A pending APPLY is reconciled first even when called directly to undo.
        if self.state['intent']:
            self.finish_intent(crash)
        if direction == 'apply':
            self.ensure_directory(crash)
        elif self.state['directory_intent']:
            self.ensure_directory(crash)
        for name, rec in self.state['records'].items():
            self.check()
            self.validate_disk()
            current = rec['current']
            desired = rec['after_sha'] if direction == 'apply' else (
                rec['before']['sha256'] if rec['before'] else None)
            if current is None and desired is None:
                continue
            # Same-byte installed baseline is retained; NEVER adopt a foreign inode.
            if current is not None and current['sha256'] == desired:
                continue
            target = self.app/name
            temp = target.with_name('.normal-'+target.name+'-'+direction)
            remove = desired is None
            if not remove:
                suffix = '.after' if direction == 'apply' else '.before'
                raw = read(self.journal/(name.replace('/', '_')+suffix))
                require(sha(raw) == desired, 'damaged_preimage')
                attrs = rec['before'] or {'uid': self.owner[0], 'gid': self.owner[1], 'mode': 0o644}
                fresh(temp, raw, attrs['mode'])
                require(identity(temp)['uid'] == attrs['uid'] and identity(temp)['gid'] == attrs['gid'],
                        'temporary_owner')
            else:
                require(not os.path.lexists(temp), 'foreign_undo_temporary')
            self.state['intent'] = {'name': name, 'direction': direction,
                'old': current, 'new': None if remove else identity(temp),
                'temporary': str(temp.relative_to(self.app)), 'remove': remove}
            self.save()
            crash(direction+':intent')
            self.finish_intent(crash)
        if direction == 'restore':
            for rel, ident in list(self.state['directories'].items()):
                path = self.app/rel
                self.state['directory_retire'] = {'name': rel, 'identity': ident}
                self.save()
                crash('directory:retire_intent')
                if path.exists():
                    require(directory_identity(path) == ident, 'foreign_directory')
                    self.check()
                    path.rmdir()  # Empty only; never recursively clean foreign objects.
                    sync(path.parent)
                    crash('directory:retired')
                del self.state['directories'][rel]
                self.state['directory_retire'] = None
                self.save()

    @diagnostic_site('Transaction.preserve')
    def preserve(self, *, running=False):
        self.validate_disk()
        self.locks.check()
        self.native.preserved(self.state['native'], running=running)

    @diagnostic_site('Transaction.mutation_required')
    def mutation_required(self, lease):
        return not (self.state and (self.state['phase'] in ('resuming', 'restored')
                    or (lease and self.state['phase'] == 'stage_complete')))

    @diagnostic_site('Transaction.restore_timers')
    def restore_timers(self, crash=lambda p: None):
        require(self.state['phase'] == 'resuming', 'resume_not_journaled')
        self.preserve(running=True)
        resume = self.state['resume']
        for t in TIMERS:
            self.preserve(running=True)
            if t in resume['done']:
                require(self.manager.timer(t, resumed=True) == self.state['timers'][t],
                        'resumed_timer_changed')
                continue
            self.state['timer_intent'] = t
            self.save()
            crash('timer:resume_intent')
            self.manager.restore(t, self.state['timers'][t])
            crash('timer:restored')
            resume['done'].append(t)
            self.state['timer_intent'] = None
            self.save()
            crash('timer:resume_saved')
        self.preserve(running=True)
        self.state['phase'] = resume['final']
        self.state['lease_observed'] = resume['lease']
        self.save()

    @diagnostic_site('Transaction.stage')
    def stage(self, crash=lambda p: None):
        require(self.state['phase'] == 'prepared', 'already_started')
        self.validate_disk()
        self.manager.arm()
        self.enforce_lease = True  # Arm BEFORE any timer stop or code mutation.
        self.state['phase'] = 'armed'
        self.save()
        self.stop_timers(crash)
        self.check()
        self.state['phase'] = 'applying'
        self.save()
        self.change('apply', crash)
        self.check()
        self.state['phase'] = 'staged'
        self.save()
        # Leave timers stopped until the independent recovery command observes
        # the commit and verifies the installed code. It restores exact scheduling.
        return {'enabled': False, 'state': 'staged_awaiting_manager_collection'}

    @diagnostic_site('Transaction.recover')
    def recover(self, lease=False, crash=lambda p: None):
        self.validate_disk()
        phase = self.state['phase']
        if phase == 'restored' or (lease and phase == 'stage_complete'):
            self.preserve()  # No scheduler/native-idle dependency for a completed no-op.
            return {'state': phase, 'enabled': False}
        if phase == 'resuming':
            self.restore_timers(crash)
            return {'state': self.state['phase'], 'enabled': False}
        self.check(stopped=False)
        if phase == 'stage_complete':
            # Explicit manual rollback is a new durable transition. Preserve the
            # operator's CURRENT timer policy, not the earlier staging policy.
            self.state['timers'] = {t: self.manager.timer(t) for t in TIMERS}
            self.state.pop('resume', None)
            self.state['phase'] = 'restoring'
            self.save()
            crash('rollback:journaled')
        self.stop_timers(crash)
        self.check()
        if lease and self.state['phase'] == 'staged':
            self.change('apply', crash)
            final = 'stage_complete'
        else:
            self.state['phase'] = 'restoring'
            self.save()
            self.change('restore', crash)
            final = 'restored'
        self.validate_disk()
        self.check()
        self.state['phase'] = 'resuming'
        self.state['resume'] = {'final': final, 'done': [], 'lease': lease}
        self.save()  # No code writes or quiescence checks beyond this boundary.
        self.locks.release()
        crash('resume:journaled')
        self.restore_timers(crash)
        return {'state': final, 'enabled': False}


@diagnostic_site('production')
def production(operation):
    import contextlib
    import fcntl
    import signal
    import time
    require(os.geteuid() == 0 and HERE == PKG, 'fixed_root_bootstrap_required')
    signal.alarm(110)
    protected_parents(PKG/'placeholder')
    require(directory_identity(PKG)[2:] == [0, 0, 0o700], 'package_directory')
    for path in (PKG/'activate.py', PKG/'release.json', PKG/'normal.tar', PKG/'receipt.json'):
        protected_parents(path)
        s = path.lstat()
        require(s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o600, 'package_mode')
    # receipt is externally pinned by owner, not a self-authentication claim.
    receipt = decode(read(PKG/'receipt.json'))
    require(set(receipt) == {'activate', 'release', 'archive'} and
            all(sha(read(PKG/name)) == receipt[key] for name, key in
                (('activate.py', 'activate'), ('release.json', 'release'), ('normal.tar', 'archive'))),
            'management_source_pin')
    trust_diagnostics(receipt)  # No retention before the original root/source guards pass.
    def management_check():
        for pathname, digest in UNIT_PINS.items():
            path = Path(pathname)
            protected_parents(path)
            info = path.lstat()
            require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o644
                    and sha(read(path)) == digest, 'original_unit_changed')
        for pathname in ('/etc/systemd/system/cloudstick-lite-backup.service.d/reader-view.conf',
                         '/etc/systemd/system/cloudstick-lite-gui.service.d/reader-view.conf'):
            require(not os.path.lexists(pathname), 'reader_dropin_present')
        for name, key in (('activate.py', 'activate'), ('release.json', 'release'), ('normal.tar', 'archive')):
            path = PKG/name
            protected_parents(path)
            info = path.lstat()
            require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600
                    and sha(read(path)) == receipt[key], 'management_pin_changed')
    raw = read(PKG/'normal.tar')
    inspect_bytes(raw)
    protected_parents(APP/'placeholder')
    require(directory_identity(APP)[2:] == [0, 0, 0o755], 'app_directory')
    if JOURNAL.exists():
        protected_parents(JOURNAL/'placeholder')
        require(directory_identity(JOURNAL)[2:] == [0, 0, 0o700], 'journal_directory')
        for path in JOURNAL.iterdir():
            s = path.lstat()
            require(s.st_uid == s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o600,
                    'journal_file_mode')
    manager = Manager()
    # Stage and scheduled recovery must execute within pinned bounded manager units.
    if operation == 'stage':
        argv = ['/usr/bin/python3', '-I', '-B', '-S', str(PKG/'activate.py'), 'stage']
        manager.verify_execution(STAGER, argv, running=True)
    elif operation == 'recover-lease':
        manager.verify_execution(LEASE+'.service', recovery_argv(), running=True)
    elif operation == 'recover':
        manager.verify_execution(MANUAL_RECOVERY, ['/usr/bin/python3', '-I', '-B', '-S',
            str(PKG/'activate.py'), 'recover'], running=True)
    # Independent recovery and caller also serialize their management journal.
    lock = PKG/'transaction.lock'
    with diagnostic_site('lock.transaction'), contextlib.ExitStack() as stack:
        fd = os.open(lock, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        stack.callback(os.close, fd)
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_uid == s.st_gid == 0
                and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1
                and os.path.samestat(s, lock.lstat()), 'transaction_lock')
        fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        tx = Transaction(APP, JOURNAL, manager, None, None)
        if tx.state is not None:
            tx.validate_disk()
        with Locks(quiescent=operation == 'stage' or tx.mutation_required(
                operation == 'recover-lease')) as owned:
            class Boundaries:
                def check(self):
                    management_check()
                    protected_parents(APP/'placeholder')
                    require(directory_identity(APP)[2:] == [0, 0, 0o755], 'app_directory_changed')
                    if (APP/'catalog-units').exists():
                        protected_parents(APP/'catalog-units'/'placeholder')
                    if JOURNAL.exists():
                        protected_parents(JOURNAL/'placeholder')
                        require(directory_identity(JOURNAL)[2:] == [0, 0, 0o700], 'journal_changed')
                        for item in JOURNAL.iterdir():
                            info = item.lstat()
                            require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                                    'journal_mode_changed')
                    require(not os.path.lexists('/etc/cloudstick-lite/normal-source.json'), 'normal_config_present')
                    require(os.path.samestat(os.fstat(fd), lock.lstat()), 'transaction_lock_changed')
                    owned.check()
            locks = Boundaries()
            # Keep management/ancestry checks on resume, but release runtime
            # exclusion before legitimate old-archive scheduling can begin.
            locks.release = owned.release
            native = Native(manager)
            tx = Transaction(APP, JOURNAL, manager, native, locks)
            if operation == 'stage':
                with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as tar:
                    members = {n: tar.extractfile(n).read() for n in ALLOWLIST}
                # For new names only absence is allowed, never an unknown preimage.
                baseline = {n: OLD.get(n) for n in ALLOWLIST}
                tx.prepare(members, baseline)
                return tx.stage()
            require(tx.state is not None, 'missing_journal')
            return tx.recover(lease=operation == 'recover-lease')

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('build').add_argument('output')
    sub.add_parser('inspect').add_argument('archive')
    for command in ('stage', 'recover', 'recover-lease', 'enable'):
        sub.add_parser(command)
    args = parser.parse_args(argv)
    global _DIAGNOSTIC_TRUST
    _DIAGNOSTIC_TRUST = None
    invocation = diagnostic_identity()
    try:
        if args.command == 'build':
            result = build(args.output)
        elif args.command == 'inspect':
            result = inspect_bytes(read(Path(args.archive)))
        elif args.command in ('stage', 'recover', 'recover-lease'):
            result = production(args.command)
        else:
            raise Refused('enable_requires_separate_qualification')
        print(json.dumps(result, sort_keys=True))
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError, tarfile.TarError) as error:
        # Avoid leaking local path/account values through exception messages.
        print(BLOCK if args.command in ('stage', 'recover', 'recover-lease', 'enable') else 'offline_package_refused')
        report_failure(error, args.command, invocation)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
