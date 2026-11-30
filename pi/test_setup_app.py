import hashlib
from pathlib import Path
import tempfile
import unittest
from setup_app import dashboard_base, find_auth_url, key_hash, load_or_create_key, synthetic_round_trip


class Result:
    def __init__(self, stdout=b""):
        self.stdout = stdout


class SetupAppTests(unittest.TestCase):
    def test_dashboard_is_the_stable_address_not_preview(self):
        base = dashboard_base()
        self.assertTrue(base.startswith("https://project--"))
        self.assertNotIn("id-preview", base)

    def test_key_created_once_private_and_reused(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "k"
            first = load_or_create_key(path)
            self.assertRegex(first, r"^csk_[0-9a-f]{48}$")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(load_or_create_key(path), first)

    def test_only_hash_is_sent(self):
        self.assertEqual(key_hash("csk_x"), hashlib.sha256(b"csk_x").hexdigest())

    def test_finds_local_sign_in_link_only(self):
        line = "NOTICE: go to the following link: http://127.0.0.1:53682/auth?state=Ab_9-z\n"
        self.assertEqual(find_auth_url(line), "http://127.0.0.1:53682/auth?state=Ab_9-z")
        self.assertIsNone(find_auth_url('token = {"access_token":"secret"}'))

    def test_round_trip_uses_separate_folder_and_compares(self):
        calls, stored = [], {}
        def run(cmd, input=None, **_):
            calls.append(cmd)
            if cmd[1] == "rcat":
                stored["b"] = input
            return Result(stored.get("b", b"") if cmd[1] == "cat" else b"")
        self.assertTrue(synthetic_round_trip("gdrive:", run))
        self.assertTrue(all("gdrive:CloudStick-setup-test/" in c[2] for c in calls))
        self.assertEqual(calls[-1][1], "deletefile")

    def test_round_trip_fails_on_mismatch(self):
        run = lambda cmd, **_: Result(b"different")
        self.assertFalse(synthetic_round_trip("gdrive:", run))


class InstallerWizardTests(unittest.TestCase):
    def setUp(self):
        import json
        import shutil
        from release import FILES, manifest_for
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'pi'; self.root.mkdir()
        self.source = Path(self.temp.name) / 'release'; self.source.mkdir()
        for name in FILES: shutil.copyfile(Path(__file__).parent / name, self.source / name)
        (self.source / 'manifest.json').write_text(json.dumps(manifest_for(self.source)))
        for name, body in {'proc/device-tree/model':'Raspberry Pi Zero 2 W\x00', 'etc/os-release':'ID=debian\n', 'boot/firmware/config.txt':'[all]\n'}.items():
            p=self.root/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(body)

    def inventory(self, which=lambda c: '/usr/bin/'+c):
        from setup_wizard import installation_check
        return installation_check(self.root, which, 10*1024**3, native=True)

    def controller(self, run):
        from setup_app import InstallerController
        return InstallerController(self.source, self.inventory, run)

    def test_inventory_is_read_only_and_detects_only_missing_tools(self):
        before={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        report=self.inventory(lambda c: None if c in ('rclone','iw') else '/usr/bin/'+c)
        self.assertTrue(report['ready']); self.assertEqual(report['mode'],'fresh')
        self.assertEqual(report['missingPackages'],['rclone','iw'])
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_existing_configuration_selects_update_and_does_not_expose_values(self):
        p=self.root/'etc/cloudstick/cloudstick.conf';p.parent.mkdir();p.write_text('device_key=private-sentinel')
        (self.root/'piusb.img').write_bytes(b'existing USB bytes')
        result=self.inventory();self.assertEqual(result['mode'],'update');self.assertTrue(result['ready'])
        self.assertNotIn('private-sentinel',str(result));self.assertEqual(p.read_text(),'device_key=private-sentinel')

    def test_unknown_image_and_linked_config_are_preservation_stops(self):
        (self.root/'piusb.img').write_bytes(b'existing bytes')
        self.assertFalse(self.inventory()['ready'])
        (self.root/'piusb.img').unlink()
        p=self.root/'etc/cloudstick/cloudstick.conf';p.parent.mkdir();p.symlink_to(self.root/'missing')
        self.assertFalse(self.inventory()['ready']);self.assertTrue(p.is_symlink())

    def test_low_space_wrong_hardware_and_missing_browser_block(self):
        from setup_wizard import installation_check
        self.assertFalse(installation_check(self.root,lambda c:'/usr/bin/'+c,1)['ready'])
        self.assertFalse(self.inventory(lambda c:None)['ready'])
        (self.root/'proc/device-tree/model').write_text('laptop')
        self.assertFalse(self.inventory()['ready'])

    def test_corrupt_saved_setup_is_not_reset(self):
        p=self.root/'etc/cloudstick/setup-state.json';p.parent.mkdir();p.write_text('{bad')
        self.assertFalse(self.inventory()['ready']);self.assertEqual(p.read_text(),'{bad')

    def test_install_needs_current_review_and_explicit_confirmation(self):
        from unittest.mock import Mock
        run=Mock();controller=self.controller(run);report=controller.snapshot()
        for body in ({},{'approved':True,'reviewId':'old'},{'approved':True,'reviewId':report['reviewId']}):
            with self.assertRaises(ValueError):controller.start(body)
        self.assertEqual(controller.status,'review');run.assert_not_called()
        (self.root/'piusb.img').write_bytes(b'new conflicting image')
        with self.assertRaises(ValueError):controller.start({'approved':True,'usbDisconnected':True,'reviewId':report['reviewId']})
        run.assert_not_called()

    def test_fixed_action_one_worker_preserves_data_and_rejects_duplicates(self):
        import threading
        event=threading.Event();release=threading.Event();calls=[]
        def run(command,**kwargs):
            calls.append(command);event.set();self.assertTrue(release.wait(3))
        controller=self.controller(run);report=controller.snapshot()
        controller.start({'approved':True,'usbDisconnected':True,'reviewId':report['reviewId']})
        self.assertTrue(event.wait(3))
        with self.assertRaises(ValueError):controller.start({'approved':True})
        release.set()
        import time
        for _ in range(100):
            if controller.status!='running':break
            time.sleep(.01)
        self.assertEqual(controller.status,'complete')
        self.assertEqual(calls,[['bash',str(self.source/'install-app.sh'),'--apply']])
        self.assertFalse((self.root/'piusb.img').exists()) # injected runner never changes hardware

    def test_failure_never_returns_process_output_or_secrets(self):
        def run(*a,**k):raise RuntimeError('private-token-sentinel')
        controller=self.controller(run);controller.mode='fresh';controller.approved_review=controller.snapshot()['reviewId'];controller.status='running';controller.apply()
        self.assertEqual(controller.status,'failed');self.assertNotIn('private-token-sentinel',str(controller.snapshot()))

    def test_install_rechecks_package_before_running(self):
        from unittest.mock import Mock
        run=Mock();controller=self.controller(run);controller.mode='fresh';controller.approved_review=controller.snapshot()['reviewId']
        (self.source/'install-app.sh').write_text('unreviewed')
        controller.apply();self.assertEqual(controller.status,'failed');run.assert_not_called()

    def test_loopback_http_rejects_cross_origin_and_requires_session_token(self):
        import http.client
        import threading
        from unittest.mock import Mock, patch
        import setup_app
        from http.server import ThreadingHTTPServer
        controller=self.controller(Mock())
        server=ThreadingHTTPServer(('127.0.0.1',0),setup_app.InstallerHandler);server.controller=controller
        thread=threading.Thread(target=server.serve_forever);thread.start()
        self.addCleanup(lambda:(server.shutdown(),thread.join(3),server.server_close()))
        port=server.server_port
        with patch.object(setup_app,'PORT',port):
            def req(method,path,headers={}):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
                conn.request(method,path,headers=headers);res=conn.getresponse();body=res.read();conn.close();return res.status,body
            self.assertEqual(req('GET','/api/state',{'Host':'evil.example'})[0],403)
            self.assertEqual(req('POST','/api/install')[0],403)
            self.assertEqual(req('POST','/api/install',{'X-CloudStick':setup_app.SESSION_TOKEN,'Origin':'https://evil.example'})[0],403)
            for headers in ({}, {'X-CloudStick': 'another-local-account'}):
                status, body = req('GET', '/api/state', headers)
                self.assertEqual(status, 403)
                self.assertNotIn(b'reviewId', body)
                self.assertNotIn(setup_app.SESSION_TOKEN.encode(), body)
            status,body=req('GET','/api/state',{'X-CloudStick':setup_app.SESSION_TOKEN})
            self.assertEqual(status,200);self.assertIn(b'installer',body)
            self.assertNotIn(b'sessionToken',body)
            self.assertNotIn(setup_app.SESSION_TOKEN.encode(),body)
            status,body=req('GET','/api/ready');self.assertEqual(status,200)
            self.assertNotIn(b'reviewId',body)

    def test_accepted_close_blocks_start_and_running_install_blocks_close(self):
        from unittest.mock import Mock
        controller = self.controller(Mock())
        report = controller.snapshot()
        self.assertTrue(controller.close())
        with self.assertRaises(ValueError):
            controller.start({'approved': True, 'usbDisconnected': True, 'reviewId': report['reviewId']})
        controller = self.controller(Mock()); controller.status = 'running'
        with self.assertRaises(ValueError): controller.close(True)
        self.assertFalse(controller.closing)

    def test_setup_state_also_requires_private_access_without_disclosing_credential(self):
        import http.client
        import threading
        import setup_app
        from unittest.mock import patch
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(('127.0.0.1', 0), setup_app.Handler)
        thread = threading.Thread(target=server.serve_forever); thread.start()
        try:
            with patch.object(setup_app, 'PORT', server.server_port):
                for credential, expected in (('', 403), (setup_app.SESSION_TOKEN, 200)):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    conn.request('GET', '/api/state', headers={'X-CloudStick': credential})
                    response = conn.getresponse(); body = response.read(); conn.close()
                    self.assertEqual(response.status, expected)
                    self.assertNotIn(setup_app.SESSION_TOKEN.encode(), body)
                    self.assertNotIn(b'sessionToken', body)
        finally:
            server.shutdown(); thread.join(3); server.server_close()

    def test_private_access_is_reused_and_links_or_public_permissions_stop(self):
        import os
        from setup_app import initialize_access
        path = Path(self.temp.name) / 'access' / 'code'
        first = initialize_access(path, os.getuid())
        self.assertEqual(first, initialize_access(path, os.getuid()))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o644)
        with self.assertRaises(ValueError): initialize_access(path, os.getuid())
        self.assertEqual(path.read_text(), first)
        path.unlink(); path.symlink_to(self.source / 'VERSION')
        with self.assertRaises(OSError): initialize_access(path, os.getuid())

    def test_changed_inventory_after_approval_blocks_worker_before_apply(self):
        from unittest.mock import Mock
        run=Mock();controller=self.controller(run)
        controller.mode='fresh';controller.approved_review=controller.snapshot()['reviewId']
        previous=controller.inspect
        controller.inspect=lambda:dict(previous(),missingPackages=['rclone'])
        controller.apply();self.assertEqual(controller.status,'failed');run.assert_not_called()

    def test_computer_review_uses_headless_apply_and_keeps_tunnel_listener_for_continue(self):
        import http.client
        import json
        import threading
        from http.server import ThreadingHTTPServer
        from unittest.mock import Mock, patch
        import setup_app
        run = Mock(); controller = self.controller(run); controller.remote = True
        controller.mode = 'fresh'; controller.approved_review = controller.snapshot()['reviewId']
        controller.apply()
        self.assertEqual(controller.status, 'complete')
        self.assertEqual(run.call_args.args[0], ['bash', str(self.source/'install-app.sh'), '--apply-remote'])
        server = ThreadingHTTPServer(('127.0.0.1', 0), setup_app.InstallerHandler)
        server.controller = controller
        thread = threading.Thread(target=server.serve_forever); thread.start()
        try:
            with patch.object(setup_app, 'PORT', server.server_port):
                def post(body):
                    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    conn.request('POST', '/api/close', json.dumps(body), {'X-CloudStick': setup_app.SESSION_TOKEN})
                    response = conn.getresponse(); result = response.read(); conn.close()
                    return response.status
                self.assertEqual(post({}), 200) # Continue to port8765 must keep SSH's installer unit alive.
                self.assertTrue(thread.is_alive())
                self.assertEqual(post({'endSession': True}), 200)
                thread.join(3); self.assertFalse(thread.is_alive())
        finally:
            server.shutdown(); thread.join(3); server.server_close()

    def test_console_update_does_not_require_chromium(self):
        from setup_wizard import installation_check
        config=self.root/'etc/cloudstick/cloudstick.conf';config.parent.mkdir();config.write_text('preserved settings')
        which=lambda c:None if c in ('chromium','chromium-browser') else '/usr/bin/'+c
        self.assertTrue(installation_check(self.root,which,10*1024**3,graphical=True,native=True)['ready'])
        result=installation_check(self.root,which,10*1024**3,graphical=False,native=False)
        self.assertTrue(result['ready']);self.assertNotIn('python3-tk',result['missingPackages'])
        config.unlink()
        self.assertTrue(installation_check(self.root,which,10*1024**3,graphical=False,native=False)['ready'])

    def test_unknown_saved_fields_block_before_any_apply(self):
        import json
        from setup_wizard import image_identity
        image=self.root/'piusb.img';image.write_bytes(b'owned test image')
        record={'phase':'pairing','done':False,'image_identity':image_identity(image),'unsupported':True}
        progress=self.root/'etc/cloudstick/setup-state.json';progress.parent.mkdir();progress.write_text(json.dumps(record))
        before=progress.read_bytes()
        self.assertFalse(self.inventory()['ready']);self.assertEqual(progress.read_bytes(),before)
        record.pop('unsupported');record['paired']='yes';progress.write_text(json.dumps(record))
        self.assertFalse(self.inventory()['ready'])
        record['paired']=True;progress.write_text(json.dumps(record));self.assertTrue(self.inventory()['ready'])

    def test_resume_requires_empty_port_acknowledgement_before_provisioning(self):
        import json
        from unittest.mock import Mock
        from setup_wizard import image_identity
        image = self.root/'piusb.img'; image.write_bytes(b'owned resumable image')
        progress = self.root/'etc/cloudstick/setup-state.json'; progress.parent.mkdir()
        progress.write_text(json.dumps({'phase': 'pairing', 'done': False, 'image_identity': image_identity(image)}))
        run = Mock(); controller = self.controller(run); report = controller.snapshot()
        self.assertEqual(report['mode'], 'resume')
        with self.assertRaises(ValueError):
            controller.start({'approved': True, 'reviewId': report['reviewId']})
        run.assert_not_called()
        self.assertEqual(image.read_bytes(), b'owned resumable image')

    def test_provisioning_boot_recovery_fields_remain_valid_and_are_checked(self):
        import json
        import hashlib
        from setup_wizard import image_identity
        image=self.root/'piusb.img';image.write_bytes(b'owned test image')
        boot=self.root/'boot/firmware/config.txt';original=boot.read_bytes()
        backup=boot.with_name(boot.name+'.cloudstick-before-setup');backup.write_bytes(original)
        record={'phase':'provisioning','done':False,'image_identity':image_identity(image),'boot_path':'boot/firmware/config.txt','boot_backup_sha256':hashlib.sha256(original).hexdigest()}
        progress=self.root/'etc/cloudstick/setup-state.json';progress.parent.mkdir();progress.write_text(json.dumps(record))
        self.assertTrue(self.inventory()['ready'])
        backup.write_bytes(b'changed backup');self.assertFalse(self.inventory()['ready'])
        self.assertEqual(progress.read_text(),json.dumps(record))


if __name__ == "__main__":
    unittest.main()


class LocalOnlySetupTests(unittest.TestCase):
    def test_local_only_finish_does_not_authorize_or_test_cloud(self):
        import configparser
        import setup_app
        from unittest.mock import patch
        saved = dict(setup_app.STATE)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);config=root/'cloudstick.conf';progress=root/'setup-state.json'
            try:
                setup_app.STATE.clear();setup_app.STATE.update(paired=True,remote=None,tested=False,done=False,
                    phase='pairing',cloud_busy=False,local_only=False,report_url='https://example.org/api/public/device/report')
                handler=object.__new__(setup_app.Handler)
                with patch.object(setup_app,'CONFIG',config),patch.object(setup_app,'SETUP_STATE',progress),\
                     patch.object(setup_app,'PENDING_KEY',root/'pending'),patch.object(setup_app,'device_key',return_value='csk_'+'a'*48),\
                     patch.object(setup_app,'validate_owned_image'),patch.object(setup_app,'synthetic_round_trip') as cloud_test,\
                     patch.object(setup_app.subprocess,'run') as install:
                    handler.path='/api/local-only';handler.route({})
                    handler.path='/api/finish';self.assertTrue(handler.route({})['ok'])
                    cloud_test.assert_not_called();install.assert_called_once()
                c=configparser.ConfigParser();c.read(config)
                self.assertFalse(c.getboolean('cloudstick','cloud_uploads_enabled'))
                self.assertEqual(c.get('cloudstick','rclone_remote'),'')
                self.assertTrue(c.getboolean('cloudstick','remote_downloads_enabled'))
                self.assertTrue(setup_app.STATE['done'])
            finally:setup_app.STATE.clear();setup_app.STATE.update(saved)

    def test_optional_config_preserves_identity_and_requires_https(self):
        import configparser
        from setup_wizard import write_new_config
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'config';key='csk_'+'a'*48
            with self.assertRaises(ValueError):write_new_config(p,key,'http://bad.example/api/public/device/report')
            with self.assertRaises(ValueError):write_new_config(p,key,'https://example.org\n/api/public/device/report')
            write_new_config(p,key,'https://example.org/api/public/device/report')
            before=p.read_bytes()
            with self.assertRaises(FileExistsError):write_new_config(p,key,'https://other.example/api/public/device/report')
            self.assertEqual(p.read_bytes(),before)
