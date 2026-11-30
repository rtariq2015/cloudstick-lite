import configparser
import errno
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import check_bind_guard
import file_server
import install
import preflight
from backup import SafeError
from synthetic_fixture import create


class SetupBoundaryTests(unittest.TestCase):
    def test_malformed_existing_configuration_does_not_expose_lines(self):
        with patch.object(Path, "open",
                          side_effect=configparser.ParsingError("private-secret-line")):
            with self.assertRaises(ValueError) as caught:
                install.known_image_path()
        self.assertNotIn("private-secret", str(caught.exception))

    def test_missing_configuration_refuses_fallback_image(self):
        with patch.object(Path, "open", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(ValueError, "unreadable"):
                install.known_image_path()

    def test_empty_successful_rclone_output_is_unavailable(self):
        with patch.object(preflight, "command", return_value=""), \
                patch.object(preflight.shutil, "disk_usage", return_value=MagicMock(free=1024)), \
                patch.object(Path, "exists", return_value=False), \
                patch.object(Path, "read_text", return_value="MemAvailable: 100 kB\n"):
            self.assertEqual(preflight.inspect()["system_rclone"], "unavailable")

    def test_bind_guard_refuses_unenforced_policy(self):
        with patch.object(check_bind_guard.socket, "socket") as factory:
            self.assertFalse(check_bind_guard.enforced())
            factory.return_value.__enter__.return_value.bind.assert_called_once_with(("0.0.0.0", 0))

    def test_bind_guard_requires_permission_denial_for_both_families(self):
        with patch.object(check_bind_guard.socket, "socket") as factory:
            factory.return_value.__enter__.return_value.bind.side_effect = PermissionError(errno.EPERM, "denied")
            self.assertTrue(check_bind_guard.enforced())
            self.assertEqual(factory.return_value.__enter__.return_value.bind.call_count, 4)
        with patch.object(check_bind_guard.socket, "socket") as factory:
            factory.return_value.__enter__.return_value.bind.side_effect = OSError(errno.EADDRINUSE, "used")
            self.assertFalse(check_bind_guard.enforced())

    def test_bind_guard_detects_ipv6_gap_and_allows_truly_unavailable_ipv6(self):
        def socket_with_gap(family, kind):
            probe = MagicMock()
            if family == check_bind_guard.socket.AF_INET:
                probe.__enter__.return_value.bind.side_effect = PermissionError(errno.EPERM, "denied")
            return probe
        with patch.object(check_bind_guard.socket, "socket", side_effect=socket_with_gap):
            self.assertFalse(check_bind_guard.enforced())
        def socket_without_ipv6(family, kind):
            if family == check_bind_guard.socket.AF_INET6:
                raise OSError(errno.EAFNOSUPPORT, "unavailable")
            return socket_with_gap(family, kind)
        with patch.object(check_bind_guard.socket, "socket", side_effect=socket_without_ipv6):
            self.assertTrue(check_bind_guard.enforced())

    def test_file_browser_uses_native_headers_to_isolate_active_content(self):
        client = MagicMock()
        client.call.side_effect = [{"version": "v1.76.0"}, {"addr": "127.0.0.1:5581"}]
        with patch.object(file_server, "RCClient", return_value=client):
            file_server.start({"source_root": "/synthetic", "user": "test", "password": "fake"})
        options = client.call.call_args.args[1]
        self.assertIn("X-Content-Type-Options: nosniff", options["response_header"])
        csp = options["response_header"][0]
        self.assertIn("sandbox allow-downloads;", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("allow-scripts", csp)
        self.assertNotIn("allow-same-origin", csp)

    def test_separate_files_login_fails_before_contacting_rc(self):
        config = {"user": "admin", "password": "a" * 32, "source_root": "/synthetic"}
        with patch.object(file_server, "RCClient") as client:
            for login in (None, {}, {"user": "reader", "password": "short"},
                          {"user": "admin", "password": "b" * 32},
                          {"user": "reader", "password": config["password"]}):
                with self.subTest(login_type=type(login).__name__):
                    if login is not None:
                        config["files_login"] = login
                    with self.assertRaises(SafeError):
                        file_server.start(config, require_separate=True)
            client.assert_not_called()

    def test_separate_files_login_is_used_only_for_the_file_listener(self):
        login = {"user": "reader", "password": "b" * 32}
        config = {"user": "admin", "password": "a" * 32, "files_login": login,
                  "source_root": "/synthetic"}
        with patch.object(file_server, "RCClient") as factory:
            client = factory.return_value
            client.call.side_effect = [{}, {"addr": "127.0.0.1:5581"}]
            file_server.start(config, require_separate=True)
            factory.assert_called_once_with(config)
        options = client.call.call_args.args[1]
        self.assertEqual((options["user"], options["pass"]), (login["user"], login["password"]))
        self.assertTrue(options["read_only"])

    def test_unexpected_file_listener_is_stopped_and_refused(self):
        client = MagicMock()
        client.call.side_effect = [{"version": "v1.76.0"}, {"id": "test-server", "addr": "[::]:5581"}, {}]
        with patch.object(file_server, "RCClient", return_value=client):
            with self.assertRaises(SafeError):
                file_server.start({"source_root": "/synthetic", "user": "test", "password": "fake"})
        self.assertEqual(client.call.call_args.args, ("serve/stop", {"id": "test-server"}))

    def test_fixture_refuses_existing_data_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "original"
            target.mkdir()
            marker = target / "keep.txt"
            marker.write_text("preserve")
            with self.assertRaises(FileExistsError):
                create(target)
            self.assertEqual(marker.read_text(), "preserve")

    def test_installer_refuses_wrong_hardware_before_any_system_write(self):
        with patch.object(install, "inspect", return_value={"supported_target": False}), \
                patch.object(install.os, "geteuid", return_value=0), \
                patch.object(install.subprocess, "run") as execute:
            with self.assertRaises(ValueError):
                install.stage(Path("unused.zip"))
            execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
