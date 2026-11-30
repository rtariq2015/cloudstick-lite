"""Run real installer journal writes on an isolated fake appliance."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import types
import unittest
from unittest.mock import Mock, patch

import install as management
import oauth_setup
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import folder_backup as runtime


class SetupTransactionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bwrap") and os.getuid() != 0, "needs unprivileged namespaces")
    def test_enroll_reconnect_and_rollback(self):
        checkout = Path(__file__).resolve().parents[3]
        subprocess.run(["bwrap", "--unshare-all", "--die-with-parent", "--uid", "0", "--gid", "0",
                        "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                        "--symlink", "usr/lib64", "/lib64", "--dev", "/dev", "--proc", "/proc",
                        "--dir", "/tmp", "--ro-bind", str(checkout), "/src",
                        "--chdir", "/src/tools/rclone-lite/folder-install",
                        "/usr/bin/python3", "-B", "test_setup_transaction.py", "--isolated"],
                       check=True, timeout=20)


def isolated():
    assert os.getuid() == 0 and Path('/proc/self/uid_map').read_text().split()[2] == '1'
    os.umask(0o077)
    for path in (management.CONF, management.APP, management.SYSTEM, management.STORE.parent,
                 runtime.CONFIG.parent, runtime.STATE, runtime.EXPORT_LOCK.parent):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    manager = Mock()
    manager.prop.return_value = 'inactive'
    section = {'type':'drive', 'scope':'drive'}
    def consent(binary, path, remote, fresh):
        if not fresh:
            path.unlink()
        token = {'refresh_token':'first' if fresh else 'second', 'access_token':'access'}
        runtime.private_config(path, remote, {**section, 'token':json.dumps(token)})
    def native_run(_self, *args, output=False):
        if args[1].endswith(':'):
            return json.dumps([dict(Name=oauth_setup.FOLDER, Path=oauth_setup.FOLDER,
                                    IsDir=True, ID='folder')]).encode()
        return b'[]'
    with ExitStack() as ctx:
        mocked = lambda *a, **kw: ctx.enter_context(patch(*a, **kw))
        account = types.SimpleNamespace(pw_uid=0, pw_gid=0)
        mocked('pwd.getpwnam', return_value=account)
        sealed = {'tools/rclone-lite/folder-install/oauth_setup.py': Path(oauth_setup.__file__).read_bytes()}
        ins = management.Installer(manager=manager,sealed=sealed)
        def write(path, raw, mode):
            management.put(path,raw,[0,0,mode])
        cfg = dict(enabled=False,destination='',source_root=str(runtime.SOURCE),
                   state_dir=str(runtime.STATE),export_lock=str(runtime.EXPORT_LOCK))
        write(management.POLICY, management.encode(cfg),0o640)
        write(runtime.CONFIG,b'',0o600)
        write(runtime.STATE/'controller.lock',b'',0o600)
        runtime.EXPORT_LOCK.touch()
        runtime.EXPORT_LOCK.chmod(0o660)
        write(management.CONF/'live-export.json',b'{}',0o600)
        for path in management.MANAGED:
            write(path,b'fixture',0o644)
        for name in ('publisher','installed','stopped','quiet','capture_only'):
            ctx.enter_context(patch.object(ins,name))
        ctx.enter_context(patch.object(ins,'recognized',return_value=True))
        ctx.enter_context(patch.object(ins,'installed_module',return_value=runtime))
        ctx.enter_context(patch.object(ins,'unit_state',return_value=dict(active=False,enabled=False,absent=False)))
        ctx.enter_context(patch.object(ins,'render',return_value={p:b'fixture' for p in management.MANAGED}))
        ctx.enter_context(patch.object(runtime.binary_receipt,'verify'))
        ctx.enter_context(patch.object(runtime.Native,'run',native_run))
        principal = ctx.enter_context(patch.object(runtime,'principal',return_value='principal'))
        ctx.enter_context(patch.object(oauth_setup,'consent',consent))
        production_loader = ins.load_setup
        def test_loader():
            module = production_loader()
            module.consent = consent
            return module
        ctx.enter_context(patch.object(ins,'load_setup',side_effect=test_loader))
        ins.transaction('setup')
        idx = runtime.STATE/'verified.json'
        old_binding = management.decode(management.BINDING.read_bytes())
        assert ins.policy()['destination'] == 'CloudStickDrive:CloudStick-Lite'
        assert not ins.policy()['enabled']
        assert old_binding['verified_key'] in ins.index()
        # Stand in for an independent previously verified synthetic copy.
        maps = ins.index()
        maps[old_binding['verified_key']]['History/v1/test'] = [1,2,3,4,5]
        idx.write_bytes(management.encode(maps))
        before = runtime.CONFIG.read_bytes()
        principal.return_value = 'different-owner'
        with unittest.TestCase().assertRaises(runtime.backup.SafeError):
            ins.transaction('reconnect')
        assert runtime.CONFIG.read_bytes() == before and ins.index() == maps
        assert not (management.STORE/'active').exists()
        principal.return_value = 'principal'
        ins.transaction('reconnect')
        new_binding = management.decode(management.BINDING.read_bytes())
        assert new_binding['verified_key'] == old_binding['verified_key']
        assert new_binding['authorized_key'] != old_binding['authorized_key']
        assert ins.index() == maps and runtime.CONFIG.read_bytes() != before
        assert not ins.policy()['enabled']
        ins.recover(last=True)
        assert ins.index() == maps and runtime.CONFIG.read_bytes() == before
        assert management.decode(management.BINDING.read_bytes()) == old_binding
        assert not (management.STORE/'active').exists()


if __name__ == '__main__':
    if sys.argv[1:] == ['--isolated']:
        isolated()
    else:
        unittest.main()
