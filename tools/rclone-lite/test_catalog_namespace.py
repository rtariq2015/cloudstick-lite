"""Exercise the installed launcher entry using only synthetic data and private Linux namespaces."""
import base64
import ctypes
import errno
import fcntl
import json
import os
from pathlib import Path
import resource
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
CODE = "/opt/cloudstick-lite/catalog-reader"
CREDENTIALS = "/run/credentials/cloudstick-lite-catalog@fixture.service"
TOKEN = b"Basic " + base64.b64encode(b"fixture:isolated-test-only-password-123")


def filter_worker():
    # Same five denied network calls as the unit. The connected socket is inherited.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("seccomp_init")
    try:
        for name in (b"connect", b"bind", b"listen", b"accept", b"accept4"):
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0 or lib.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, number, 0):
                raise RuntimeError("seccomp_rule_add")
        if lib.seccomp_load(ctx):
            raise RuntimeError("seccomp_load")
    finally:
        lib.seccomp_release(ctx)


def worker():
    # This is the first process in bwrap's fresh PID namespace. File handles
    # arrive across exec as they do after systemd opens the accepted connection.
    if os.getpid() != 1 or os.getppid() != 0:
        raise RuntimeError("expected namespace init")
    if ctypes.CDLL(None).prctl(38, 1, 0, 0, 0):  # PR_SET_NO_NEW_PRIVS
        raise RuntimeError("no_new_privs")
    filter_worker()
    for kind, limit in ((resource.RLIMIT_AS, 96 << 20), (resource.RLIMIT_CORE, 0),
                        (resource.RLIMIT_CPU, 15), (resource.RLIMIT_NOFILE, 1024)):
        resource.setrlimit(kind, (limit, limit))
    os.execv("/usr/bin/python3", ["python3", "-I", "-B", "-S", CODE + "/catalog_launcher.py",
                                 "--qualification"])


def transaction(args, host, override):
    # Run only in the disposable user/net namespaces created by fixture().
    mapping = Path("/proc/self/uid_map").read_text().split()
    if os.geteuid() != 0 or len(mapping) != 3 or mapping[0] != "0" or mapping[1] == "0" or mapping[2] != "1":
        raise RuntimeError("expected single unprivileged UID mapping")
    if socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("expected isolated loopback")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with socket.socket() as listener, socket.socket() as client:
        listener.bind(("127.0.0.1", 5582))
        listener.listen(1)
        client.settimeout(18)
        client.connect(listener.getsockname())
        with listener.accept()[0] as conn:
            client.sendall(b"GET /files/catalog/status.json HTTP/1.1\r\nHost: 127.0.0.1:5582\r\nAuthorization: "
                           + TOKEN + b"\r\n\r\n")
            pid = os.fork()
            if pid == 0:
                try:
                    peer = fcntl.fcntl(conn, fcntl.F_DUPFD_CLOEXEC, 10)
                    directory = os.open(host, os.O_RDONLY | os.O_DIRECTORY)
                    os.dup2(peer, 3, inheritable=True)
                    os.dup2(directory, 4, inheritable=True)
                    os.closerange(5, 1024)
                    # v257 builds the environment in the executor, then forks
                    # into the private PID namespace before executing the worker.
                    target_pid = "1" if override else str(os.getpid())
                    os.execvp("bwrap", args + ["--setenv", "LISTEN_PID", target_pid, "--",
                              "/usr/bin/python3", "-I", "-B", "-S", "/fixture.py", "--worker"])
                except BaseException:
                    os._exit(124)
        chunks = bytearray()
        try:
            while block := client.recv(8192):
                chunks.extend(block)
                if len(chunks) > 16384:
                    raise RuntimeError("response size")
        except ConnectionResetError:
            print("RESET")
        _, status = os.waitpid(pid, 0)
        print("worker_exit", os.waitstatus_to_exitcode(status))
        if chunks:
            header, _, body = chunks.partition(b"\r\n\r\n")
            print(header.split(b"\r\n")[0].decode("ascii"))
            if header.startswith(b"HTTP/1.0 200"):
                counts = json.loads(body)
                print("complete_empty", counts["complete_available"] and
                      counts["current_observed"] == counts["history_recorded"] == 0)


def fixture(base, code, override=True, *, available_kib=None):
    host = base / "var"
    source = host / "cloudstick"
    retained = source / "versions"
    retained.mkdir(parents=True, mode=0o700)
    history = host / "lib/cloudstick-lite/published/History"
    history.mkdir(parents=True)
    for directory in (host, source, retained, history):
        directory.chmod(0o700)
    (host / "tmp").mkdir()
    (base / "empty").mkdir()
    (base / "credentials").mkdir(mode=0o700)
    key = base / "credentials/catalog-basic"
    key.write_bytes(TOKEN + b"\n")
    key.chmod(0o400)
    from catalog_gui_fixture import InventoryCatalog
    inventory = InventoryCatalog(source / "inventory.db")
    state = sqlite3.connect(source / "state.db")
    try:
        for db in (state, inventory.db):
            db.execute("PRAGMA journal_mode=WAL")
        state.execute("CREATE TABLE versions(path TEXT,n INTEGER,local TEXT,size INTEGER,sha256 TEXT,"
                      "capture_id TEXT,captured_at REAL,PRIMARY KEY(path,n))")
        state.commit()
        inventory.begin()
        inventory.finish()
        pin = (source / "inventory.db").stat()
        (base / "credentials/inventory-identity").write_text(f"{pin.st_dev}:{pin.st_ino}\n")
        (base / "credentials/inventory-identity").chmod(0o400)
        def identity(p):
            s = p.stat()
            return [s.st_dev, s.st_ino]
        cutoff = base / "live-export.json"
        cutoff.write_text(json.dumps(dict(schema_version=1, mode="production", after_rowid=0,
                             database="/var/cloudstick/state.db", retained_root="/var/cloudstick/versions",
                             catalog_identity=identity(source / "state.db"), retained_identity=identity(retained))))
        cutoff.chmod(0o600)
        args = ["bwrap", "--die-with-parent", "--new-session", "--unshare-user", "--uid", "0", "--gid", "0", "--as-pid-1",
                "--unshare-net", "--unshare-pid", "--cap-drop", "ALL", "--clearenv", "--ro-bind", "/usr", "/usr",
                "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64", "--dev", "/dev", "--proc", "/proc",
                "--ro-bind", str(host), "/var",
                "--ro-bind", str(base / "empty"), "/tmp", "--tmpfs", "/var/cloudstick"]
        if available_kib is not None:
            meminfo = base / "meminfo"
            meminfo.write_text(f"MemAvailable: {available_kib} kB\n")
            args.extend(["--ro-bind", str(meminfo), "/proc/meminfo"])
        for entry in sorted(source.iterdir()):
            args.extend(["--ro-bind", str(entry), "/var/cloudstick/" + entry.name])
        args.extend(["--remount-ro", "/var/cloudstick", "--ro-bind", str(cutoff), "/etc/cloudstick-lite/live-export.json",
                     "--ro-bind", str(base / "credentials"), CREDENTIALS, "--ro-bind", str(code), CODE,
                     "--ro-bind", str(Path(__file__).resolve()), "/fixture.py",
                     "--setenv", "CREDENTIALS_DIRECTORY", CREDENTIALS, "--setenv", "LISTEN_FDS", "2",
                     "--setenv", "LISTEN_FDNAMES", "connection:host-var"])
        return subprocess.run(["unshare", "-Urn", "--", "/usr/bin/python3", "-IBS", str(Path(__file__).resolve()),
                               "--transaction", str(host), str(int(override)), *args],
                              capture_output=True, text=True, timeout=25, check=True)
    finally:
        inventory.db.close()
        state.close()


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0 and
                     all(shutil.which(tool) for tool in ("bwrap", "unshare", "ip")),
                     "requires unprivileged Linux user namespaces, bwrap and ip")
class NamespaceStatusTest(unittest.TestCase):
    def test_synthetic_status(self):
        template = (HERE / "catalog-units/cloudstick-lite-catalog@.service.in").read_text().splitlines()
        self.assertIn("PrivatePIDs=yes", template)
        self.assertIn("Environment=LISTEN_PID=1", template)
        with tempfile.TemporaryDirectory() as directory:
            result = fixture(Path(directory), HERE)
        self.assertIn("worker_exit 0", result.stdout, result.stderr)
        self.assertIn("HTTP/1.0 200", result.stdout)
        self.assertIn("complete_empty True", result.stdout)

    def test_outer_executor_pid_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            result = fixture(Path(directory), HERE, override=False)
        self.assertEqual(result.stdout.splitlines(), ["RESET", "worker_exit 80"], result.stderr)

    def test_running_worker_memory_admission(self):
        for available, expected in ((180223, 75), (180224, 0)):
            with self.subTest(available=available), tempfile.TemporaryDirectory() as directory:
                result = fixture(Path(directory), HERE, available_kib=available)
                self.assertIn(f"worker_exit {expected}", result.stdout.splitlines(), result.stderr)
                self.assertEqual("HTTP/1.0 200" in result.stdout, expected == 0)


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    elif sys.argv[1:2] == ["--transaction"]:
        transaction(sys.argv[4:], sys.argv[2], sys.argv[3] == "1")
    else:
        unittest.main()
