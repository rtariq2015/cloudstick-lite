"""Opt-in pinned native RC regression; synthetic bytes and provider-ID stand-ins.

Parent HOST only: NORMAL_SOURCE_NATIVE_RC=1 python3 -m unittest discover
-s tools/rclone-lite -p test_normal_source_native_rc.py -v
No namespace fallback; never execute the opt-in in the restricted coding worker.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest


def stat_id_standins(args, result, target):
    """Alias has no Drive IDs; substitute values only after validating real entries."""
    from export_committed import _parts
    assert type(result) is dict and 'item' in result
    relative = args.get('remote')
    _parts(relative)  # In particular, never give an empty-path synthetic root an ID.
    if args['fs'] == 'fixture:':
        ids = {'CloudStick-Lite': 'root', 'CloudStick-Lite/Files': 'files',
               'CloudStick-Lite/History/Changes': 'changes'}
        assert relative in ids, 'unexpected binding child'
        row = result['item']
        assert type(row) is dict and row.get('IsDir') is True
        assert (target.parent / relative).is_dir()
        row['ID'] = ids[relative]
    else:
        assert args['fs'] == 'fixture:CloudStick-Lite/History/Changes', 'unexpected stat root'
        if result['item'] is not None:
            assert type(result['item']) is dict and type(result['item'].get('IsDir')) is bool
            local = target/'History/Changes'/relative
            assert local.is_dir() == result['item']['IsDir']
            result['item']['ID'] = 'standin-inode-' + str(local.stat().st_ino)
    return result


class StatAdapter(unittest.TestCase):
    def test_child_entries_receive_only_explicit_id_standins(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'CloudStick-Lite'
            for child, value in (('', 'root'), ('/Files', 'files'), ('/History/Changes', 'changes')):
                (Path(str(target) + child)).mkdir(parents=True, exist_ok=True)
                result = stat_id_standins({'fs': 'fixture:', 'remote': 'CloudStick-Lite' + child},
                                         {'item': {'IsDir': True}}, target)
                self.assertEqual(result['item']['ID'], value)

    def test_bad_shape_and_non_directory_never_receive_ids(self):
        from export_committed import ExportError
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/'CloudStick-Lite'
            target.mkdir()
            for fs in ('fixture:CloudStick-Lite', 'fixture:CloudStick-Lite/Files',
                       'fixture:CloudStick-Lite/History/Changes'):
                result = {'item': {'IsDir': True}}
                with self.assertRaises(ExportError):
                    stat_id_standins({'fs': fs, 'remote': ''}, result, target)
                self.assertNotIn('ID', result['item'])
            for args in ({'fs': 'wrong:', 'remote': 'CloudStick-Lite'},
                         {'fs': 'fixture:', 'remote': 'other'},
                         {'fs': 'fixture:', 'remote': '../CloudStick-Lite'}):
                with self.assertRaises((AssertionError, ExportError)):
                    stat_id_standins(args, {'item': {'IsDir': True}}, target)
            for result in (None, [], {}, {'item': None}, {'item': []},
                           {'item': {'IsDir': False}}, {'item': {'IsDir': 1}}, {'item': {}}):
                with self.subTest(result=result), self.assertRaises(AssertionError):
                    stat_id_standins({'fs': 'fixture:', 'remote': 'CloudStick-Lite'}, result, target)


class NativeRC(unittest.TestCase):
    def test_isolated_native_controller_history_capacity(self):
        if os.environ.get('NORMAL_SOURCE_NATIVE_RC') != '1':
            self.skipTest('requires explicit parent host-native RC opt-in')
        result = subprocess.run(
            ['unshare', '-Urn', sys.executable, str(Path(__file__).resolve()), '--inner',
             os.readlink('/proc/self/ns/net'), os.readlink('/proc/self/ns/user')],
            env={'PATH': os.defpath, 'LANG': 'C.UTF-8', 'HOME': '/tmp'},
            capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('NATIVE_SERVER_COLLECTED True', result.stdout)
        print(result.stdout, end='')


def isolated_fixture():
    assert len(sys.argv) == 4 and sys.argv[1] == '--inner'
    assert os.getuid() == 0
    assert os.readlink('/proc/self/ns/net') != sys.argv[2]
    assert os.readlink('/proc/self/ns/user') != sys.argv[3]
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    flags = struct.unpack('16sh', fcntl.ioctl(probe, 0x8913, struct.pack('16sh', b'lo', 0)))[1]
    fcntl.ioctl(probe, 0x8914, struct.pack('16sh', b'lo', flags | 1))
    probe.close()

    BASE = Path(__file__).resolve().parent
    sys.path.insert(0, str(BASE))
    import backup
    from test_normal_source_pipeline import Pipeline

    binary = Path('/home/home/.local/state/cloudstick/rclone-lite-r1/downloads/rclone-amd64')
    assert hashlib.sha256(binary.read_bytes()).hexdigest() == '62e4d3e5432f2c685f1834b8bb342058ff0611c99d048aeb44bb8d8fd611527e'
    signal.signal(signal.SIGALRM, lambda *args: (_ for _ in ()).throw(TimeoutError('fixture deadline')))
    signal.alarm(70)
    fixture = Pipeline()
    fixture.setUp()
    server = None
    try:
        remote = fixture.root/'native-destination'
        target = remote/'CloudStick-Lite'
        (target/'Files').mkdir(parents=True)
        (target/'History/Changes').mkdir(parents=True)
        config = fixture.root/'native.conf'
        config.write_text('[fixture]\ntype = alias\nremote = ' + str(remote) + '\n')
        config.chmod(0o600)
        env = {'PATH': os.defpath, 'HOME': str(fixture.root), 'LANG': 'C.UTF-8'}
        server = subprocess.Popen([str(binary),'rcd','--config',str(config),
                                   '--rc-addr','127.0.0.1:5572','--rc-user','fixture',
                                   '--rc-pass','synthetic-native-only','--retries','1',
                                   '--low-level-retries','1'],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        fixture.config.update(user='fixture',password='synthetic-native-only')
        native = backup.RCClient(fixture.config)
        deadline = time.monotonic()+3
        while True:
            assert server.poll() is None, 'native server exited'
            try:
                native.call('job/list', {}, 0.2)
                break
            except backup.RCError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

        fake_profile = fixture.rc.remote_config
        class FixtureClient:
            """Only provider identity/root IDs are simulated; transfer/check/jobs are native."""
            def __init__(self):
                self.calls = []
            def call(self, endpoint, args, timeout):
                self.calls.append(endpoint)
                if endpoint == 'config/get':
                    assert args == {'name':'fixture'}
                    return fake_profile
                result = native.call(endpoint,args,timeout)
                if endpoint == 'operations/fsinfo':
                    assert result['Features']['IsLocal'] is True
                    result['Features']['IsLocal'] = False  # Explicit offline destination stand-in.
                if endpoint == 'operations/stat':
                    stat_id_standins(args, result, target)
                if endpoint == 'operations/list':
                    assert not args['fs'].endswith('/History/Changes'), 'lifetime enumeration'
                    assert args['opt'] == {'recurse': True, 'showHash': True, 'noMimeType': True}
                    for row in result['list']:
                        if not isinstance(row.get('ID'),str):
                            row['ID'] = 'synthetic-' + hashlib.sha256(row['Path'].encode()).hexdigest()
                return result
        fixture.rc = FixtureClient()

        def cycle():
            value = backup.Controller(fixture.config, fixture.rc, deadline=10).run()
            assert value['outcome'] in ('verified','up_to_date'), value
            return value

        def actual_files():
            return {p.relative_to(target/'Files').as_posix():p.read_bytes()
                    for p in (target/'Files').rglob('*') if p.is_file()}

        a = fixture.capture('Original folder/a.txt', b'synthetic old')
        gone = fixture.capture('gone.txt', b'synthetic deleted')
        fixture.generation([a,gone]); fixture.view()
        cycle(); cycle()
        assert actual_files() == {'Original folder/a.txt':b'synthetic old','gone.txt':b'synthetic deleted'}
        before = fixture.rc.calls.count('sync/sync')
        fixture.generation([a,gone]); fixture.view()
        assert cycle()['outcome'] == 'up_to_date'
        assert fixture.rc.calls.count('sync/sync') == before

        # Retained lifetime history already exceeds the supported per-view row cap.
        for n in range(2050):
            (target/'History/Changes'/('old-' + str(n))).mkdir()
        a = fixture.capture('Original folder/a.txt', b'synthetic new',2)
        fixture.generation([a,gone]); fixture.view()
        cycle(); cycle()
        assert actual_files()['Original folder/a.txt'] == b'synthetic new'
        saved = list((target/'History/Changes').rglob('a.txt'))
        assert any(p.read_bytes()==b'synthetic old' for p in saved)

        renamed = fixture.capture('Renamed folder/b.txt', b'synthetic new')
        fixture.generation([renamed]); fixture.view()
        cycle(); cycle()
        assert actual_files() == {'Renamed folder/b.txt':b'synthetic new'}
        assert any(p.read_bytes()==b'synthetic deleted' for p in (target/'History/Changes').rglob('gone.txt'))

        fixture.generation([]); fixture.view()
        cycle()
        assert not actual_files()
        assert any(p.read_bytes()==b'synthetic new' for p in (target/'History/Changes').rglob('b.txt'))
        assert (target/'Files/Empty folder').is_dir()
        assert backup.read_json(fixture.state/'in-flight.json') is None
        assert all((target/'History/Changes'/('old-' + str(n))).is_dir() for n in range(2050))
        print(json.dumps({'state':'passed','native_job_calls':fixture.rc.calls.count('job/status'),
                          'native_syncs':fixture.rc.calls.count('sync/sync'),
                          'native_checks':fixture.rc.calls.count('operations/check'),
                          'provider_identity':'simulated; no provider or account claims',
                          'transfer_jobs':'actual pinned native RC, isolated namespace',
                          'lifecycle':'initial, unchanged fresh scan, modify, rename, delete, history bytes'},sort_keys=True))
    finally:
        signal.alarm(0)
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)
            assert server.poll() is not None, 'native server not retired'
            print('NATIVE_SERVER_COLLECTED', True)
        fixture.stack.close()


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--inner':
        isolated_fixture()
    else:
        unittest.main()
