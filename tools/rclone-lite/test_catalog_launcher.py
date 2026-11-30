import os
import socket
import unittest
from unittest.mock import patch

import catalog_launcher as launcher


class ActivationTests(unittest.TestCase):
    def test_separate_pid_fd_and_peer_failures(self):
        env = {"LISTEN_PID":"1", "LISTEN_FDS":"2", "LISTEN_FDNAMES":"connection:host-var",
               "CREDENTIALS_DIRECTORY":"/run/credentials/cloudstick-lite-catalog@fixture.service"}
        for changes, fds, expected in (({"LISTEN_PID":"0"},set(range(5)),80),
                                       ({"LISTEN_FDNAMES":"unknown:host-var"},set(range(5)),13),
                                       ({"LISTEN_FDS":"1"},set(range(5)),12),
                                       ({},set(range(6)),96),
                                       ({"CREDENTIALS_DIRECTORY":"/fixture"},set(range(5)),81)):
            with self.subTest(changes=changes,fds=fds), patch.dict(os.environ,dict(env,**changes),clear=True), \
                    patch.object(launcher.os,"getpid",return_value=1), \
                    patch.object(launcher.sys,"argv",["launcher","--qualification"]), \
                    patch.object(launcher,"open_fds",return_value=fds), self.assertRaises(SystemExit) as refused:
                launcher.main()
            self.assertEqual(refused.exception.code,expected)

        for names in ("connection:host-var","host-var:connection"):
            with self.subTest(names=names), socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as peer, \
                    patch.dict(os.environ,dict(env,LISTEN_FDNAMES=names),clear=True), \
                    patch.object(launcher.os,"getpid",return_value=1), \
                    patch.object(launcher.sys,"argv",["launcher","--qualification"]), \
                    patch.object(launcher,"open_fds",return_value=set(range(5))), \
                    patch.object(launcher.os,"dup",return_value=peer.detach()) as dup, \
                    self.assertRaises(SystemExit) as refused:
                launcher.main()
            dup.assert_called_once_with(3+names.split(":").index("connection"))
            self.assertEqual(refused.exception.code,14)

    def test_child_cannot_reuse_inherited_activation(self):
        with patch.object(launcher.sys,"argv",["launcher","--qualification"]), \
                patch.dict(os.environ,{"LISTEN_PID":"1"}), patch.object(launcher.os,"getpid",return_value=2), \
                self.assertRaises(SystemExit) as refused:
            launcher.main()
        self.assertEqual(refused.exception.code,11)

    def test_imported_mount_check_reports_its_pinned_site(self):
        with self.assertRaises(SystemExit) as refused:
            launcher.compare_mounts(-1)
        self.assertEqual(refused.exception.code,102)

    def test_resource_status_passes_through_boundary(self):
        with self.assertRaises(SystemExit) as refused, launcher.boundary(78):
            raise SystemExit(75)
        self.assertEqual(refused.exception.code,75)
