"""Offline boundary and interrupted-management tests; no host services or cloud."""
from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import install as m


class Boundaries(unittest.TestCase):
    def test_service_owned_ancestors_are_exact(self):
        account = types.SimpleNamespace(pw_uid=123,pw_gid=456)
        def info(path):
            service = path in (m.DATA/'config',m.DATA/'control')
            return types.SimpleNamespace(st_mode=stat.S_IFDIR|(0o700 if service else 0o755),
                                         st_uid=123 if service else 0,st_gid=456 if service else 0)
        with patch.object(m.pwd,'getpwnam',return_value=account),patch.object(Path,'lstat',autospec=True,side_effect=info):
            m.parents(m.DATA/'config/rclone.conf')
            m.parents(m.DATA/'control/verified.json')

    def test_no_other_service_owned_ancestor_is_allowed(self):
        account = types.SimpleNamespace(pw_uid=123,pw_gid=456)
        def info(path):
            return types.SimpleNamespace(st_mode=stat.S_IFDIR|0o700,st_uid=123,st_gid=456)
        with patch.object(m.pwd,'getpwnam',return_value=account),patch.object(Path,'lstat',autospec=True,side_effect=info):
            with self.assertRaises(m.Refused): m.parents(Path('/unrecognized/file'))

    def test_missing_manager_unit_exit_four(self):
        result = types.SimpleNamespace(returncode=4,stdout='not-found\n')
        with patch.object(m.subprocess,'run',return_value=result):
            self.assertEqual(m.Systemd().prop('absent.service','LoadState'),'not-found')
        result.returncode = 1
        with patch.object(m.subprocess,'run',return_value=result),self.assertRaises(m.Refused):
            m.Systemd().prop('absent.service','LoadState')

    def test_absent_socket_never_asks_for_service_pid(self):
        ins = object.__new__(m.Installer)
        ins.manager = Mock()
        ins.manager.prop.return_value = 'not-found'
        ins.stopped('absent.socket')
        ins.manager.prop.assert_called_once_with('absent.socket','LoadState')

    def test_fresh_enters_clean_interpreter(self):
        fresh = types.ModuleType('folder_fresh')
        fresh.__file__ = str(m.SOURCE/'folder_fresh.py')
        fresh.provision = Mock()
        class Handoff(BaseException): pass
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'verify_sources',return_value={}), \
             patch.dict(sys.modules,{'folder_fresh':fresh}),patch.object(m.os,'execv',side_effect=Handoff) as execute:
            with self.assertRaises(Handoff):
                m.main(['fresh','--manifest-sha256','a'*64,'--archive','/fixture.zip'])
        fresh.provision.assert_called_once_with(archive=Path('/fixture.zip'))
        self.assertEqual(execute.call_args.args[0],'/usr/bin/python3')
        args = execute.call_args.args[1]
        self.assertEqual(args[:4],['/usr/bin/python3','-IBS',str(m.HERE/'install.py'),'install'])
        self.assertIn('a'*64,args)

    def test_timer_cadence_and_isolation(self):
        timer = (m.HERE/'units'/m.TIMER).read_text()
        service = (m.HERE/'units'/m.SERVICE).read_text()
        self.assertIn('OnBootSec=60s\n',timer)
        self.assertIn('OnUnitActiveSec=60s\n',timer)
        self.assertNotIn('OnUnitInactiveSec=',timer)
        self.assertIn('TimeoutStartSec=31min\n',service)
        self.assertIn('raise SystemExit(folder_backup.main())',service)
        self.assertIn('ConditionPathExists=!'+str(m.STORE/'active'),service)
        writes = next(line for line in service.splitlines() if line.startswith('ReadWritePaths='))
        self.assertNotIn('/config',writes)
        self.assertIn('InaccessiblePaths=@IMAGE_DENY@ ',service)
        self.assertIn('StandardOutput=journal\nStandardError=null',service)

    @unittest.skipUnless(shutil.which('bwrap') and os.getuid()!=0,'unprivileged namespace fixture')
    def test_real_journal_management_in_private_namespace(self):
        repository = m.HERE.parents[2]
        subprocess.run(['bwrap','--unshare-all','--die-with-parent','--uid','0','--gid','0',
                        '--ro-bind','/usr','/usr','--symlink','usr/lib','/lib',
                        '--symlink','usr/lib64','/lib64','--dev','/dev','--proc','/proc',
                        '--dir','/tmp','--ro-bind',str(repository),'/src',
                        '--chdir','/src/tools/rclone-lite/folder-install',
                        '/usr/bin/python3','-B','test_install.py','--isolated'],check=True,timeout=20)


def isolated():
    assert os.getuid()==0 and Path('/proc/self/uid_map').read_text().split()[2]=='1'
    os.umask(0o077)
    # This namespace has no host passwd database. Provision the synthetic
    # service identity before the first protected service-directory write.
    patch.object(m.pwd,'getpwnam',return_value=types.SimpleNamespace(pw_uid=0,pw_gid=0)).start()
    for path in (m.APP,m.CONF,m.SYSTEM,m.DATA/'control',m.DATA/'config',m.DATA/'locks',m.STORE.parent):
        path.mkdir(mode=0o700,parents=True,exist_ok=True)
    def write(path,raw,mode): m.put(path,raw,[0,0,mode])
    cfg = dict(enabled=False,destination='',source_root=str(m.DATA/'published'),
               state_dir=str(m.DATA/'control'),export_lock=str(m.DATA/'locks/export.lock'))
    write(m.POLICY,m.encode(cfg),0o640)
    write(m.DATA/'config/rclone.conf',b'provider-before',0o600)
    write(m.DATA/'control/verified.json',b'{"retained":{"History/original":[1,2,3,4,5]}}',0o600)
    write(m.CONF/'live-export.json',b'cutoff-before',0o600)
    write(m.DATA/'control/controller.lock',b'',0o600)
    (m.DATA/'locks/export.lock').touch(mode=0o660)
    (m.DATA/'locks/export.lock').chmod(0o660)
    class Manager:
        def __init__(self):
            self.calls=[]
            self.active={m.GUI:True,m.OLD_TIMER:True,m.TIMER:False}
            self.enabled={m.GUI:True,m.OLD_TIMER:True,m.TIMER:False}
        def prop(self,unit,key):
            if key=='LoadState': return 'loaded' if (m.SYSTEM/unit).exists() or unit in (m.GUI,m.OLD_TIMER) else 'not-found'
            if key=='ActiveState': return 'active' if self.active.get(unit,False) else 'inactive'
            if key=='UnitFileState': return 'enabled' if self.enabled.get(unit,False) else 'disabled'
            if key=='FragmentPath': return str(m.SYSTEM/unit) if (m.SYSTEM/unit).exists() else ''
            if key=='Names': return unit
            if key=='NeedDaemonReload': return 'no'
            if key=='DropInPaths': return ''
            raise AssertionError((unit,key))
        def action(self,verb,unit):
            self.calls.append((verb,unit))
            if verb in ('stop','start'): self.active[unit]=verb=='start'
            if verb in ('disable','enable'): self.enabled[unit]=verb=='enable'
        def reload(self): pass
    manager=Manager()
    with ExitStack() as stack:
        stack.enter_context(patch.object(m.pwd,'getpwnam',return_value=types.SimpleNamespace(pw_uid=0,pw_gid=0)))
        ins=m.Installer(manager=manager)
        for name in ('publisher','quiet','capture_only','stopped','rc_idle','binding_check'):
            stack.enter_context(patch.object(ins,name))
        payload={p:b'owned-'+p.name.encode() for p in m.MANAGED}
        stack.enter_context(patch.object(ins,'render',return_value=payload))
        stack.enter_context(patch.object(ins,'installed'))
        original=ins.preservation()
        # Unknown owned-path bytes refuse before any scheduler or GUI operation.
        write(m.MANAGED[0],b'foreign',0o644)
        with unittest.TestCase().assertRaises(m.Refused): ins.transaction('install')
        assert not manager.calls
        m.MANAGED[0].unlink()
        ins.transaction('install')
        assert ins.preservation()==original and not ins.policy()['enabled']
        assert not manager.active[m.GUI] and not manager.active[m.OLD_TIMER]
        # Explicit On, then repair of a registered missing runtime preserves On.
        ins.transaction('on')
        assert ins.policy()['enabled'] and manager.active[m.TIMER]
        m.MANAGED[0].unlink()
        ins.transaction('repair')
        assert m.MANAGED[0].read_bytes()==payload[m.MANAGED[0]]
        assert ins.policy()['enabled'] and ins.preservation()==original
        # A real mid-write failure triggers checked rollback, retaining maps.
        change=ins.change
        def broken(directory,record,path,raw,attrs):
            change(directory,record,path,raw,attrs)
            if path==m.POLICY: raise OSError('synthetic interrupted write')
        with patch.object(ins,'change',side_effect=broken),unittest.TestCase().assertRaises(OSError):
            ins.transaction('off')
        assert not (m.STORE/'active').exists() and ins.policy()['enabled']
        assert manager.active[m.TIMER] and ins.preservation()==original
        # Never restore an old private preimage after a registered file changed.
        name=(m.STORE/'last').read_text()
        m.POLICY.write_bytes(b'foreign-policy')
        calls=len(manager.calls)
        with unittest.TestCase().assertRaises(m.Refused): ins.recover(last=True)
        assert len(manager.calls)==calls and (m.STORE/name/'record.json').exists()
        # Crash exactly after rename, before its caller can run anything else.
        # The fsynced journal must already name that inode in both directions.
        class Crash(BaseException): pass
        before=m.encode(cfg)
        m.put(m.POLICY,before,[0,0,0o640],replace=True)
        for undo in (False,True):
            directory=m.STORE/('fault-'+str(undo))
            directory.mkdir(mode=0o700)
            record={'changes':{}}
            write(directory/'record.json',m.encode(record),0o600)
            after=m.encode({**cfg,'enabled':True})
            replace=m.os.replace
            def crash_after_rename(source,target):
                replace(source,target)
                if Path(target)==m.POLICY: raise Crash()
            if undo:
                ins.change(directory,record,m.POLICY,after,[0,0,0o640])
                with patch.object(m.os,'replace',side_effect=crash_after_rename),unittest.TestCase().assertRaises(Crash):
                    ins.restore_files(directory,record)
            else:
                with patch.object(m.os,'replace',side_effect=crash_after_rename),unittest.TestCase().assertRaises(Crash):
                    ins.change(directory,record,m.POLICY,after,[0,0,0o640])
            disk=m.decode((directory/'record.json').read_bytes())
            entry=disk['changes'][str(m.POLICY)]
            current=m.POLICY.stat()
            assert [current.st_dev,current.st_ino]==entry['restored_identity' if undo else 'identity']
            ins.restore_files(directory,disk)
            ins.retire_stages(disk,retire=True)
            assert m.POLICY.read_bytes()==before and ins.preservation()==original
    print('isolated management journal passed')


if __name__=='__main__':
    if sys.argv[1:]==['--isolated']: isolated()
    else: unittest.main()
