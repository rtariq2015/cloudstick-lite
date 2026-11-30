import base64
import contextlib
import fcntl
import hashlib
import http.client
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import historical_browser as browser
import historical_eligibility as h


class BrowserTests(unittest.TestCase):
    def test_projection_refuses_ambiguity_and_overflow(self):
        from test_historical_eligibility import EligibilityTests
        fixture = EligibilityTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.add(1, "v1_private.bin")
        fixture.add(2, "v2_private.bin")
        entries = []
        fixture.run_check(projection=entries)
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH for _,fd,_ in entries))
        with patch.object(h, "MAX_PROJECTED", 1), self.assertRaises(h.ExportError):
            fixture.run_check(projection=[])
        fixture.db.execute("UPDATE versions SET capture_id='same'")
        with self.assertRaises(h.ExportError):
            fixture.run_check(projection=[])

    @unittest.skipUnless(os.environ.get("HISTORY_TEST_RCLONE"), "supply reviewed native test binary")
    def test_native_namespace(self):
        # Perform mount operations only inside a disposable, unprivileged user namespace.
        self.assertNotEqual(os.geteuid(), 0)
        with open(os.environ["HISTORY_TEST_RCLONE"], "rb") as f:
            self.assertEqual(hashlib.file_digest(f, "sha256").hexdigest(),
                             "62e4d3e5432f2c685f1834b8bb342058ff0611c99d048aeb44bb8d8fd611527e")
        subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "--propagation", "private",
                        sys.executable, "-B", str(Path(__file__).absolute()), "native"],
                       check=True, timeout=18)


def native():
    binary = os.open(os.environ["HISTORY_TEST_RCLONE"], os.O_RDONLY)
    browser.syscall(browser.LIB.prctl(36, 1, 0, 0, 0))  # test subreaper
    login = b"history-reader:" + b"A"*43
    auth = "Basic " + base64.b64encode(login).decode()
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        original = Path(tmp)/"synthetic-source"
        payload = bytes(range(256))*100
        original.write_bytes(payload)
        original.chmod(0o444)
        fd = os.open(original, os.O_PATH | os.O_NOFOLLOW)
        info = os.fstat(fd)
        version = h.Version("Folder/sample.bin", 2, "fixture", 1, info.st_mtime_ns, len(payload))
        notify = browser.LIB.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        browser.syscall(0 if notify >= 0 else -1)
        assert browser.LIB.inotify_add_watch(notify, os.fsencode(original), 1) >= 0  # IN_ACCESS
        marker, writer = os.pipe()
        @contextlib.contextmanager
        def snapshot():
            os.write(writer, str(os.getpid()).encode())
            local = os.open(original, os.O_PATH | os.O_NOFOLLOW)
            try:
                yield [(version, local, h.signature(info))]
            finally:
                os.close(local)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            listener.listen(8)
            pid = os.fork()
            if pid == 0:
                try:
                    os.umask(0o077)
                    signal.alarm(12)
                    os._exit(browser.supervise(listener, binary, login, snapshot))
                except BaseException:
                    os._exit(1)
            listener.close()

            def get(path, credential=None, extra=None):
                with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=6)) as conn:
                    headers = {"Authorization": credential} if credential else {}
                    conn.request("GET", path, headers={**headers, **(extra or {})})
                    res = conn.getresponse()
                    return res.status, res.read(), res.headers
            server_pid = None
            mounts_before = Path("/proc/self/mountinfo").read_bytes()
            try:
                assert get("/")[0] == 401
                assert get("/other", auth)[0] == 401
                assert not select.select([marker], [], [], 0)[0]
                assert get("/", auth)[0] == 303
                assert get("/")[0] == 401
                assert get("/v2/19700101T000001.000000Z/Folder/sample.bin")[0] == 401
                status, body, headers = get("/v2/19700101T000001.000000Z/Folder/", auth)
                assert status == 200 and b"sample.bin" in body and headers["Cache-Control"] == "no-store"
                assert not select.select([notify], [], [], 0)[0], "listing accessed payload"
                assert get("/v2/19700101T000001.000000Z/Folder/sample.bin", auth, {"Range":"bytes=1-4"})[:2] == (206,payload[1:5])
                assert get("/v2/19700101T000001.000000Z/Folder/sample.bin", auth)[:2] == (200,payload)
                assert select.select([notify], [], [], 2)[0], "missing positive read control"
                assert get("/login", auth)[0] == 404
                assert get("/%2e%2e/login", auth)[0] != 200
                server_pid = int(os.read(marker, 32))
                target = Path(f"/proc/{server_pid}/root/history/v2/19700101T000001.000000Z/Folder/sample.bin")
                assert os.path.samestat(original.stat(), target.stat())
                assert os.statvfs(target).f_flag & os.ST_RDONLY
                status = Path(f"/proc/{server_pid}/status").read_text()
                for cap in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
                    assert f"{cap}:\t0000000000000000" in status
                assert os.stat("/proc/self/ns/mnt").st_ino != os.stat(f"/proc/{server_pid}/ns/mnt").st_ino
            finally:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                if server_pid is not None:
                    end = time.monotonic()+2
                    while not os.waitpid(server_pid, os.WNOHANG)[0]:
                        assert time.monotonic() < end
                        time.sleep(0.01)
            assert Path("/proc/self/mountinfo").read_bytes() == mounts_before
            with socket.socket() as closed:
                assert closed.connect_ex(("127.0.0.1", port)) != 0
        for opened in (notify, fd, marker, writer):
            os.close(opened)
        assert original.read_bytes() == payload
    os.close(binary)


if __name__ == "__main__":
    if sys.argv[1:] == ["native"]:
        native()
    else:
        unittest.main()
