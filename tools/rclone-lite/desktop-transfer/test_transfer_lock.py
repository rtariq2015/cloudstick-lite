import fcntl
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import unittest

import acquire


class TransferLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lock = self.root / "controller.lock"
        self.lock.touch(mode=0o600)
        self.flight = self.root / "in-flight.json"
        self.flight.touch(mode=0o600)
        self.flight.write_text("null\n")

    def request(self):
        left, right = socket.socketpair()
        with left, right:
            acquire.grant(right, self.root)
            result, fds, _, _ = socket.recv_fds(left, 1, 1)
        return result, fds

    def test_backup_first(self):
        with self.lock.open() as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.assertEqual(self.request(), (b"B", []))

    def test_asynchronous_backup_between_ticks(self):
        self.flight.write_text('{"phase":"verify"}')
        self.assertEqual(self.request(), (b"B", []))

    def test_state_refusal(self):
        self.flight.unlink()
        with self.assertRaises(FileNotFoundError):
            self.request()
        self.flight.symlink_to(self.lock)
        with self.assertRaises(OSError):
            self.request()

    def test_native_process_owns_lock_after_exec(self):
        native = os.environ.get("TEST_RCLONE")
        if not native:
            self.skipTest("set TEST_RCLONE to the reviewed native binary")
        source = self.root / "synthetic.bin"
        source.write_bytes(bytes(1024 * 1024))
        result, fds = self.request()
        self.assertEqual(result, b"L")
        self.assertEqual(len(fds), 1)
        fd, = fds
        with subprocess.Popen(
            [native, "--config", "/dev/null", "copyto", "--bwlimit", "64k",
             str(source), str(self.root / "copy.bin")],
            pass_fds=(fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ) as proc:
            os.close(fd)
            try:
                import time
                end = time.monotonic() + 5
                while not any(p.name.startswith("copy.bin") for p in self.root.iterdir()):
                    self.assertIsNone(proc.poll())
                    self.assertLess(time.monotonic(), end)
                    time.sleep(.02)
                self.assertEqual(self.request(), (b"B", []))
                with self.lock.open() as backup:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(backup, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                proc.send_signal(signal.SIGKILL)
                proc.wait()
        result, fds = self.request()
        self.assertEqual(result, b"L")
        os.close(fds[0])

    def test_desktop_invocation_excludes_backup_until_native_exit(self):
        """Use the real desktop entry point, replacing just sudo with a local broker."""
        import runpy
        import sys
        import time
        from unittest.mock import patch
        native = os.environ.get("TEST_RCLONE")
        if not native:
            self.skipTest("set TEST_RCLONE to the reviewed native binary")
        wrapper = Path(__file__).with_name("desktop-rclone")
        proc_id = os.fork()
        if proc_id == 0:
            try:
                run = runpy.run_path(str(wrapper))["run"]
                run.__globals__["BINARY"] = native
                spawn = subprocess.Popen
                def local_broker(argv, **options):
                    assert argv == ["/usr/bin/sudo", "-u", "cloudstick-lite", "--",
                                    "/usr/local/libexec/cloudstick-desktop/acquire.py"]
                    code = ("import sys,socket,acquire; "
                            "acquire.grant(socket.socket(fileno=0), sys.argv[1])")
                    return spawn([sys.executable, "-B", "-c", code, str(self.root)],
                                 cwd=wrapper.parent.resolve(), **options)
                source = self.root / "input.bin"
                source.write_bytes(bytes(1024 * 1024))
                with patch.object(subprocess, "Popen", local_broker):
                    run(["--config", "/dev/null", "copyto", "--bwlimit", "64k",
                         str(source), str(self.root / "output.bin")])
            finally:
                os._exit(1)
        try:
            deadline = time.monotonic() + 5
            while not any(p.name.startswith("output.bin") for p in self.root.iterdir()):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.02)
            self.assertEqual(self.request(), (b"B", []))
        finally:
            os.kill(proc_id, signal.SIGKILL)
            os.waitpid(proc_id, 0)
        result, fds = self.request()
        self.assertEqual(result, b"L")
        os.close(fds[0])
