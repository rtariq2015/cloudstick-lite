from contextlib import ExitStack, nullcontext
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import backup
import folder_backup as f


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.policy = f.folder_policy({"enabled": True, "source_root": str(f.SOURCE),
                                      "destination": "Example:CloudStick-Lite", "export_lock": str(f.EXPORT_LOCK)})
        self.old = {"type": "drive", "token": json.dumps({"refresh_token": "synthetic-old", "access_token": "one"})}
        key = f.composite(self.policy, self.old)
        self.binding = dict(schema_version=1, source_root=str(f.SOURCE), destination=self.policy["destination"],
                            authorized_key=key, verified_key=key, principal_id="owner-1", folder_id="folder-1")
        self.maps = {key: {"History/one": [1,2,3,4,5]}, "old-history": {}}
        self.native = Mock()
        self.native.binary = f.BINARY
        self.native.end = time.monotonic() + 45
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.native.config = Path(tmp.name) / "rclone.conf"
        self.native.run.return_value = json.dumps([dict(Name="CloudStick-Lite", Path="CloudStick-Lite",
                                                       IsDir=True, ID="folder-1")]).encode()

    def test_enabled_without_rc_and_off_without_remote(self):
        self.assertTrue(self.policy["enabled"])
        self.assertEqual(f.folder_policy({**self.policy, "enabled": False, "destination": ""})["enabled"], False)
        with self.assertRaises(backup.SafeError):
            f.folder_policy({**self.policy, "destination": "/tmp/override"})

    def test_changed_refresh_rejected_and_explicit_rebind_preserves_index(self):
        verify = patch.object(f.binary_receipt, "verify").start()
        self.addCleanup(patch.stopall)
        new = {**self.old, "token": json.dumps({"refresh_token": "synthetic-new", "access_token": "two"})}
        maps_before = json.dumps(self.maps)
        with self.assertRaises(backup.SafeError):
            f.check_binding(self.policy, self.binding, new, self.maps)
        with patch.object(f, "Native", return_value=self.native), patch.object(f, "scratch_section", return_value=new), patch.object(f, "principal", return_value="owner-1"):
            proposed = f.rebind_candidate(self.policy, self.binding, self.old, new, self.maps, self.native)
            self.assertNotEqual(proposed["authorized_key"], proposed["verified_key"])
            self.assertEqual(f.check_binding(self.policy, proposed, new, self.maps), self.binding["verified_key"])
            for change in ({"folder_id": "other"}, {"principal_id": "other"}):
                with self.assertRaises(backup.SafeError):
                    f.rebind_candidate(self.policy, {**self.binding, **change}, self.old, new, self.maps, self.native)
            with self.assertRaises(backup.SafeError):
                f.rebind_candidate(self.policy, self.binding, self.old, {**new, "scope":"other"}, self.maps, self.native)
        with patch.object(f, "Native", return_value=self.native), patch.object(f, "scratch_section", return_value=new), patch.object(f, "principal", side_effect=["owner-1", "different-owner"]):
            with self.assertRaises(backup.SafeError):
                f.rebind_candidate(self.policy, self.binding, self.old, new, self.maps, self.native)
        self.assertEqual(json.dumps(self.maps), maps_before)
        verify.assert_called_with(f.BINARY)

    def test_native_resolution_requires_one_original_folder(self):
        folder = json.loads(self.native.run.return_value)[0]
        for rows in ([], [folder, folder], [{**folder, "IsDir": False}], [{**folder, "ID":"foreign"}]):
            self.native.run.return_value = json.dumps(rows).encode()
            with self.assertRaises(backup.SafeError):
                f.folder_identity(self.native, "Example", self.binding)

    def test_duplicates_and_hidden_shortcuts_refuse_before_copy(self):
        row={"Path":"History/scan","IsDir":False,"ID":"id"}
        for before, after in (([row,row],[]), ([row],[]), ([row],[{**row,"ID":"changed"}])):
            self.native.run.side_effect=[json.dumps(before).encode(),json.dumps(after).encode()]
            with self.assertRaises(backup.SafeError):
                f.destination_tree(self.native, "Example:", Path("names"), {"History/scan": [1,2,3,4,5]})
            self.assertTrue(all(call.args[0]=="lsjson" for call in self.native.run.call_args_list))
            self.native.run.reset_mock()

    def test_access_refresh_is_native_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scratch.conf"
            self.native.config = path
            f.private_config(path, "Example", self.old)
            self.assertEqual(f.scratch_section(self.native, "Example"), self.old)
            fresh = {**self.old,"token":json.dumps({"refresh_token":"synthetic-old","access_token":"new","expiry":"later"})}
            self.assertEqual(f.check_binding(self.policy,self.binding,fresh,self.maps),self.binding["verified_key"])


class NativeFolderTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source=self.root/"published"
        self.history=self.source/"History"
        self.history.mkdir(parents=True)
        self.target=self.root/"remote"
        self.target.mkdir()
        self.config=self.root/"rclone.conf"
        self.config.write_text("[fixture]\ntype = alias\nremote = "+str(self.target)+"\n")
        self.native=f.Native(Path(os.environ.get("FOLDER_TEST_RCLONE") or shutil.which("rclone") or "/missing"),
                             self.config, time.monotonic()+45)
        if not self.native.binary.is_file():
            self.skipTest("native rclone unavailable")

    def copy(self, batch, guard=lambda: None):
        with tempfile.TemporaryDirectory(dir=self.root) as w:
            f.transfer(self.native,self.source,"fixture:",batch,Path(w),guard)

    def test_native_immutable_retry_and_absent_verified_member(self):
        file=self.history/"# v[1] ü.txt"
        file.write_bytes(b"first\n")
        key="History/"+file.name
        batch, missing=f.pending(self.source,{},self.native.end)
        self.assertEqual((set(batch),missing),({key},0))
        self.copy(batch)
        remote=self.target/key
        attr=backup.file_fingerprint(remote)
        self.assertEqual(hashlib.sha256(remote.read_bytes()).digest(),hashlib.sha256(file.read_bytes()).digest())
        # Simulate process loss before recording verification. The same copy is idempotent.
        self.copy(batch)
        self.assertEqual(backup.file_fingerprint(remote), attr)
        file.unlink()
        (self.history/"new").write_bytes(b"new")
        next_batch,missing=f.pending(self.source,batch,self.native.end)
        self.assertEqual((set(next_batch),missing),({"History/new"},1))
        self.copy(next_batch)
        self.assertEqual(remote.read_bytes(),b"first\n")
        file.write_bytes(b"replacement")
        with self.assertRaises(backup.SafeError):
            f.pending(self.source,batch,self.native.end)

    def test_native_existing_conflict_and_offline_retry(self):
        local=self.history/"scan.txt"
        local.write_bytes(b"good")
        remote=self.target/"History"/local.name
        remote.parent.mkdir()
        remote.write_bytes(b"evil")
        batch,_=f.pending(self.source,{},self.native.end)
        with self.assertRaises(backup.SafeError):
            self.copy(batch)
        self.assertEqual(remote.read_bytes(),b"evil")
        # A regular file at the synthetic remote root makes the backend unavailable.
        moved=self.root/"offline"
        self.target.rename(moved)
        self.target.touch()
        with self.assertRaises(backup.SafeError):
            self.copy(batch)
        self.target.unlink()
        self.target.mkdir()
        self.copy(batch)
        self.assertEqual(remote.read_bytes(),b"good")
        self.assertEqual((moved/"History"/local.name).read_bytes(),b"evil")

    def test_tick_offline_then_native_check_commits_only_to_original_partition(self):
        state=self.root/"control"
        state.mkdir()
        binding_path=self.root/"binding"
        section={"type":"drive","token":json.dumps({"refresh_token":"synthetic","access_token":"a"})}
        cfg=dict(source_root=str(self.source), destination="fixture:CloudStick-Lite", enabled=True)
        original="1"*64
        binding=dict(schema_version=1, source_root=str(self.source), destination=cfg["destination"],
                     verified_key=original, authorized_key=f.composite(cfg,section),folder_id="folder",principal_id="principal")
        binding_path.write_text(json.dumps(binding))
        prior={"History/absent":[1,2,3,4,5]}
        indexes={original:dict(prior),"2"*64:{"History/older":[6,7,8,9,10]}}
        index=state/"verified.json"
        index.write_text(json.dumps(indexes))
        file=self.history/"actual"
        file.write_bytes(b"synthetic")
        changes=[]
        native_transfer=f.transfer
        def copy(native,source,target,batch,work,guard):
            self.assertEqual(target,"fixture,root_folder_id=folder:")
            changes.append(tuple(batch))
            native_transfer(self.native,source,"fixture:",batch,work,guard)
        with ExitStack() as stack:
            for name, value in (("SOURCE",self.source),("STATE",state),("BINDING",binding_path)):
                stack.enter_context(patch.object(f,name,value))
            for name, value in (("policy",cfg),("lock",nullcontext()),("reader_view",None),
                                ("drive_section",section),("verify_drive",section)):
                stack.enter_context(patch.object(f,name,return_value=value))
            stack.enter_context(patch.object(f.binary_receipt,"verify"))
            stack.enter_context(patch.object(f,"protected_bytes",side_effect=lambda p,*_:p.read_bytes()))
            stack.enter_context(patch.object(f,"transfer",side_effect=copy))
            old_mask=os.umask(0o077)
            stack.callback(os.umask,old_mask)
            before = index.read_bytes()
            for limit, cap in (("MAX_ENTRIES", 1), ("MAX_INDEX", len(before))):
                with patch.object(f, limit, cap), patch.object(f, "verify_drive") as provider:
                    with self.assertRaisesRegex(backup.SafeError, "index_limit"):
                        f.tick()
                    provider.assert_not_called()
                    self.assertEqual(changes, [])
                    self.assertEqual(index.read_bytes(), before)
            self.target.rmdir()
            self.target.touch()
            before=index.read_bytes()
            with self.assertRaises(backup.SafeError): f.tick()
            self.assertEqual(index.read_bytes(),before)
            self.target.unlink()
            self.target.mkdir()
            self.assertEqual(f.tick(),("verified",1,1))
            after=json.loads(index.read_bytes())
            self.assertEqual(after, {**indexes,original:{**prior,"History/actual":backup.file_fingerprint(file)}})
            self.assertEqual(f.tick(),("idle",0,1))
            self.assertEqual(len(changes),2)
            # Earlier group's download/check survives a later immutable conflict.
            stack.enter_context(patch.object(f,"GROUP_BYTES",4))
            (self.history/"small").write_bytes(b"ok")
            (self.history/"large").write_bytes(b"large-content")
            (self.target/"History"/"large").write_bytes(b"conflict")
            with self.assertRaises(backup.SafeError): f.tick()
            partial=json.loads(index.read_bytes())
            self.assertIn("History/small",partial[original])
            self.assertNotIn("History/large",partial[original])
            self.assertEqual(partial["2"*64], indexes["2"*64])
            self.assertEqual((self.target/"History"/"large").read_bytes(),b"conflict")

    def test_smaller_files_advance_before_an_oversized_capture(self):
        rows={"large":[1,2,f.GROUP_BYTES+1,4,5],"b":[1,3,1024,3,4],"a":[1,4,1024,3,4]}
        self.assertEqual([list(g) for g in f.verification_groups(rows)],[["a","b"],["large"]])

    def test_native_short_or_changed_download_fails_check(self):
        file=self.history/"scan"
        file.write_bytes(b"synthetic")
        batch,_=f.pending(self.source,{},self.native.end)
        phases=[]
        def guard():
            phases.append(True)
            if len(phases)==3:
                (self.target/"History"/"scan").write_bytes(b"corrupted")
        with self.assertRaises(backup.SafeError):
            self.copy(batch,guard)
        self.assertEqual(len(phases),3)
