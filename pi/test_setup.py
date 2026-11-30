import configparser
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import io
import subprocess
from setup_wizard import boot_configuration, create_image, write_new_config, provision_desktop, resume_provision, installation_mode, wait_for_setup, image_identity as setup_wizard_image_identity, IMAGE_BYTES, RESERVE_BYTES
import json
import installer
import setup_app
import threading


class SetupTests(unittest.TestCase):
    def assert_setup_handoff(self, root):
        original = dict(setup_app.STATE)
        try:
            with patch.object(setup_app,'IMAGE',root/'piusb.img'),patch.object(setup_app,'CONFIG',root/'etc/cloudstick/cloudstick.conf'):
                state=setup_app.resume_state(root/'etc/cloudstick/setup-state.json')
                self.assertEqual(state['phase'],'pairing');self.assertFalse(state['done'])
                self.assertEqual(state['image_identity'],setup_wizard_image_identity(root/'piusb.img'))
        finally:
            setup_app.STATE.clear();setup_app.STATE.update(original)

    def test_fresh_provisioning_hands_state_to_setup_app(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);boot=root/'boot/firmware/config.txt'
            boot.parent.mkdir(parents=True);boot.write_bytes(b'[all]\n')
            provision_desktop(root,lambda *a,**k:None,IMAGE_BYTES+RESERVE_BYTES)
            self.assert_setup_handoff(root)

    def test_delayed_provisioning_resume_cannot_overwrite_completed_setup(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);boot=root/'boot/firmware/config.txt'
            boot.parent.mkdir(parents=True);boot.write_bytes(b'[all]\n')
            write=installer.atomic_write
            def interrupt(path,data,mode=0o600):
                if Path(path)==boot:raise SystemExit('power loss')
                return write(path,data,mode)
            with patch('installer.atomic_write',interrupt):
                with self.assertRaises(SystemExit):provision_desktop(root,lambda *a,**k:None,IMAGE_BYTES+RESERVE_BYTES)
            progress=root/'etc/cloudstick/setup-state.json';started=threading.Event();done=threading.Event();errors=[]
            def resume():
                started.set()
                try:resume_provision(root)
                except Exception as error:errors.append(error)
                finally:done.set()
            with installer.setup_deployment_lock(root/'etc/cloudstick/setup-deploy.lock'):
                worker=threading.Thread(target=resume);worker.start();self.assertTrue(started.wait(3))
                complete=json.loads(progress.read_text());complete.update(phase='complete',done=True,paired=True,tested=True,remote='gdrive:')
                complete.pop('boot_path');complete.pop('boot_backup_sha256')
                installer.save_json(progress,complete)
                self.assertFalse(done.wait(0.05),'Provisioning must wait for the Finish/deployment lock')
            worker.join(3)
            self.assertTrue(done.is_set());self.assertEqual(errors,[])
            self.assertEqual(json.loads(progress.read_text()),complete)
            self.assertEqual(boot.read_bytes(),b'[all]\n')
    def test_cm5_only_overlay_becomes_global_for_zero(self):
        fixed = boot_configuration("[cm5]\ndtoverlay=dwc2\n[all]\n")
        self.assertIn("[all]\ndtoverlay=dwc2\n", fixed)
        self.assertEqual(boot_configuration(fixed), fixed)

    def test_host_mode_removed_and_unrelated_settings_kept(self):
        fixed = boot_configuration("[all]\ndtoverlay=dwc2,dr_mode=host\narm_64bit=1\n")
        self.assertNotIn("dr_mode=host", fixed)
        self.assertIn("arm_64bit=1", fixed)
        self.assertEqual(fixed.count("dtoverlay=dwc2"), 1)

    def test_existing_usb_image_never_formatted(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "drive.img"
            path.write_bytes(b"original QA drive")
            calls = []
            with self.assertRaises(FileExistsError):
                create_image(path, 20 * 1024 ** 3, lambda *a, **k: calls.append(a))
            self.assertEqual(path.read_bytes(), b"original QA drive")
            self.assertEqual(calls, [])

    def test_new_drive_is_2_gb_labeled_cloudstick(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "drive.img"
            calls = []
            create_image(path, IMAGE_BYTES + RESERVE_BYTES, lambda *a, **k: calls.append(a))
            self.assertEqual(path.stat().st_size, 4 * 1024 ** 3)
            self.assertEqual(calls[0][0][:5], ["mkfs.vfat", "-F", "32", "-n", "CLOUDSTICK"])

    def test_low_space_stops_before_creating_drive(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "drive.img"
            with self.assertRaises(ValueError):
                create_image(path, IMAGE_BYTES + RESERVE_BYTES - 1, lambda *a, **k: self.fail("Must not format"))
            self.assertFalse(path.exists())

    def test_failed_formatter_removes_only_its_new_image(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'drive.img'
            def fail(*a,**k):raise subprocess.CalledProcessError(1,'mkfs.vfat')
            with self.assertRaises(subprocess.CalledProcessError):
                create_image(path,IMAGE_BYTES+RESERVE_BYTES,fail)
            self.assertFalse(path.exists())
            create_image(path,IMAGE_BYTES+RESERVE_BYTES,lambda *a,**k:None)

    def test_formatter_interruption_preserves_unrecorded_image(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'drive.img'
            def interrupt(*a,**k):raise SystemExit('power loss')
            with self.assertRaises(SystemExit):create_image(path,IMAGE_BYTES+RESERVE_BYTES,interrupt)
            self.assertTrue(path.exists())

    def test_failed_boot_backup_cleans_only_new_unexposed_image(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);boot=root/'boot/firmware/config.txt'
            boot.parent.mkdir(parents=True);boot.write_bytes(b'[all]\n')
            with patch('installer.atomic_write',side_effect=OSError('backup failure')):
                with self.assertRaises(OSError):
                    provision_desktop(root,formatter=lambda *a,**k:None,free_bytes=IMAGE_BYTES+RESERVE_BYTES)
            self.assertFalse((root/'piusb.img').exists());self.assertEqual(boot.read_bytes(),b'[all]\n')

    def test_setup_readiness_is_bounded_and_retries_before_success(self):
        calls=[];sleeps=[]
        def opener(*a,**k):
            calls.append(a)
            if len(calls)<3:raise OSError('not ready')
            response=io.BytesIO();response.status=200;return response
        wait_for_setup(opener,sleeps.append,attempts=3)
        self.assertEqual(len(calls),3);self.assertEqual(len(sleeps),2)
        with self.assertRaisesRegex(RuntimeError,'did not become ready'):
            wait_for_setup(lambda *a,**k:(_ for _ in ()).throw(OSError()),lambda _:None,attempts=2)

    def test_provisioning_recovers_after_each_boot_related_replacement(self):
        for name in ('boot/firmware/config.txt','etc/modules','etc/systemd/system/cloudstick-gadget.service'):
          for after in (False,True):
            with self.subTest(path=name,after=after),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);boot=root/'boot/firmware/config.txt'
                boot.parent.mkdir(parents=True);boot.write_bytes(b'[all]\narm_64bit=1\n')
                write=installer.atomic_write;fired=[];formats=[]
                def interrupt(path,data,mode=0o600):
                    if Path(path)==root/name and not fired:
                        state=json.loads((root/'etc/cloudstick/setup-state.json').read_text())
                        self.assertEqual(state['phase'],'provisioning')
                        if after:write(path,data,mode)
                        fired.append(True);raise SystemExit('power loss')
                    return write(path,data,mode)
                with patch('installer.atomic_write',interrupt):
                    with self.assertRaises(SystemExit):
                        provision_desktop(root,formatter=lambda *a,**k:formats.append(a),free_bytes=IMAGE_BYTES+RESERVE_BYTES)
                image=(root/'piusb.img').stat()
                self.assertEqual(installation_mode(root),'resume')
                resume_provision(root);resume_provision(root)
                self.assertEqual(len(formats),1);self.assertEqual((root/'piusb.img').stat().st_ino,image.st_ino)
                self.assertEqual(json.loads((root/'etc/cloudstick/setup-state.json').read_text())['phase'],'pairing')
                self.assertEqual((root/'etc/modules').read_text().splitlines().count('dwc2'),1)
                self.assertEqual(boot.with_name(boot.name+'.cloudstick-before-setup').read_bytes(),b'[all]\narm_64bit=1\n')
                self.assert_setup_handoff(root)

    def test_provisioning_resume_refuses_changed_originals_or_image(self):
        for changed in ('backup','boot','image'):
            with self.subTest(changed=changed),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);boot=root/'boot/firmware/config.txt'
                boot.parent.mkdir(parents=True);boot.write_bytes(b'[all]\n')
                write=installer.atomic_write
                def interrupt(path,data,mode=0o600):
                    if Path(path)==boot:raise SystemExit('power loss')
                    return write(path,data,mode)
                with patch('installer.atomic_write',interrupt):
                    with self.assertRaises(SystemExit):provision_desktop(root,lambda *a,**k:None,IMAGE_BYTES+RESERVE_BYTES)
                path={'backup':boot.with_name(boot.name+'.cloudstick-before-setup'),'boot':boot,'image':root/'piusb.img'}[changed]
                path.write_bytes(b'changed externally')
                before=boot.read_bytes()
                with self.assertRaises(ValueError):resume_provision(root)
                self.assertEqual(boot.read_bytes(),before);self.assertEqual(path.read_bytes(),b'changed externally')

    def test_config_preserves_existing_credentials(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cloudstick.conf"
            key = "csk_" + "a" * 48  # Synthetic test key only.
            url = "https://example.org/api/public/device/report"
            write_new_config(path, key, url, "gdrive:")
            config = configparser.ConfigParser(); config.read(path)
            self.assertEqual(config["cloudstick"]["quiet_seconds"], "15")
            self.assertEqual(config["cloudstick"]["rclone_remote"], "gdrive:CloudStick")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                write_new_config(path, "csk_" + "b" * 48, url, "gdrive:")
            self.assertEqual(path.read_bytes(), original)

    def test_interrupted_config_creation_publishes_no_partial_identity(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'cloudstick.conf';key='csk_'+'a'*48
            with patch('installer.os.link',side_effect=OSError('synthetic publication failure')):
                with self.assertRaises(OSError):write_new_config(path,key,'https://example.org/api/public/device/report','gdrive:')
            self.assertFalse(path.exists())
            write_new_config(path,key,'https://example.org/api/public/device/report','gdrive:')
            config=configparser.ConfigParser();config.read(path)
            self.assertEqual(config['cloudstick']['device_key'],key)


if __name__ == "__main__":
    unittest.main()
