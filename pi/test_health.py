import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from health_checks import backup_state, collect, integrity_test
from health_agent import configuration


class HealthTests(unittest.TestCase):
    def test_missing_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "absent.db")
            values, failed = backup_state(path)
            self.assertFalse(Path(path).exists())
            self.assertIsNone(values["capturedAt"])
            self.assertIsNone(failed)

    def test_integrity_times_do_not_use_capture_as_upload_or_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "test.db")
            with sqlite3.connect(path) as db:
                db.executescript("create table versions(captured_at real,status text); create table events(at real,type text); insert into versions values(123,'verified');")
            before = Path(path).read_bytes()
            values, failed = backup_state(path)
            self.assertEqual(values, {"capturedAt": 123000, "uploadedAt": None, "verifiedAt": None})
            self.assertEqual(failed, 0)
            self.assertEqual(Path(path).read_bytes(), before)

    def test_synthetic_round_trip_checks_independently_downloaded_bytes(self):
        uploaded = []
        def run(args, timeout):
            if "--immutable" in args:
                uploaded.append(Path(args[-2]).read_bytes())
                self.assertEqual(len(uploaded[0]), 65536)
                self.assertIn("/_cloudstick_diagnostics/synthetic_", args[-1])
            else:
                Path(args[-1]).write_bytes(uploaded[0])
            return 0, ""
        results = integrity_test("test:QA", run)
        self.assertEqual([(r["name"], r["status"]) for r in results], [("upload", "healthy"), ("download", "healthy"), ("checksum", "healthy")])

    def test_wrong_download_is_not_verified(self):
        def run(args, timeout):
            if "--immutable" not in args:
                Path(args[-1]).write_bytes(b"wrong")
            return 0, ""
        self.assertEqual(integrity_test("test:QA", run)[-1]["status"], "failed")

    def test_upload_failure_skips_download_and_checksum(self):
        results = integrity_test("test:QA", lambda args, timeout: (1, ""))
        self.assertEqual([r["status"] for r in results], ["failed", "unknown", "unknown"])

    def test_readonly_checks_never_run_usb_or_restart_commands(self):
        calls = []
        def run(args, timeout=15):
            calls.append(args)
            return -1, ""
        with patch("health_checks.command", run), patch("health_checks.text", return_value=""), patch("health_checks.shutil.disk_usage", side_effect=OSError), patch("health_checks.urllib.request.urlopen", side_effect=OSError), patch("health_checks.backup_state", return_value=({"capturedAt": None, "uploadedAt": None, "verifiedAt": None}, None)):
            snapshot = collect("test:QA")
        self.assertIsNone(snapshot["metrics"]["cpuTempC"])
        self.assertEqual(snapshot["checks"]["backupService"]["status"], "unknown")
        self.assertFalse(any(arg in ("mount", "umount", "restart", "reboot", "shutdown", "modprobe") for args in calls for arg in args))

    def test_config_only_derives_health_url_without_rewriting(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config"
            content = "[cloudstick]\ndashboard_url=https://example.org/api/public/device/report\ndevice_key=csk_" + "0" * 48 + "\nrclone_remote=gdrive:QA\n"
            path.write_text(content)
            url, _, remote = configuration(str(path))
            self.assertEqual(url, "https://example.org/api/public/device/health")
            self.assertEqual(remote, "gdrive:QA")
            self.assertEqual(path.read_text(), content)

    def test_expired_authorization_is_reported_without_exposing_credentials(self):
        def run(args, timeout=15):
            return (1, 'invalid_grant secret-token-value') if args[0] == 'rclone' else (-1, '')
        with patch('health_checks.command', run), patch('health_checks.urllib.request.urlopen', side_effect=OSError):
            result = collect('test:QA')['checks']['drive']
        self.assertEqual(result['status'], 'failed')
        self.assertIn('expired, revoked or invalid authorization', result['explanation'])
        self.assertNotIn('secret-token-value', str(result))

    def test_low_storage_is_a_real_measured_alert(self):
        from collections import namedtuple
        Usage = namedtuple('Usage', 'total used free')
        with patch('health_checks.command', return_value=(-1, '')), patch('health_checks.shutil.disk_usage', return_value=Usage(1000, 960, 40)), patch('health_checks.urllib.request.urlopen', side_effect=OSError):
            result = collect('test:QA')
        self.assertEqual(result['metrics']['storageFree'], 40)
        self.assertEqual(result['checks']['storage']['status'], 'failed')


if __name__ == "__main__":
    unittest.main()