"""Validate the activated connection and read-only namespace before loading the endpoint."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import threading
import socket
import sys

# Install this isolated module set separately from the pinned export worker.
CODE = Path("/opt/cloudstick-lite/catalog-reader")
sys.path.insert(0, str(CODE))


@contextmanager
def boundary(code):
    """Use only fixed service exit statuses, including when stderr is redirected."""
    try:
        yield
    except Exception:
        raise SystemExit(code) from None


with boundary(79):  # Trusted bootstrap imports
    from catalog_watch import SourceWatch
    from live_launcher import compare_sources, denied, open_fds, readonly, require


DATABASES = ("inventory.db", "state.db")
SIDECARS = tuple(db + suffix for db in DATABASES for suffix in ("-wal", "-shm", "-journal"))
SOURCES = DATABASES + SIDECARS + ("versions",)


def check(condition, code):
    if not condition:
        raise SystemExit(code)


def compare_mounts(host):
    try:
        compare_sources(host, SOURCES, SIDECARS, DATABASES)
    except Exception as error:
        # Codes 100..153 identify the call/guard in the pinned helper,
        # including the calling site of its generic trusted()/require().
        tb = error.__traceback__
        code = compare_sources.__code__
        while tb is not None:
            if tb.tb_frame.f_code is code:
                offset = tb.tb_lineno - code.co_firstlineno
                if 0 <= offset <= 53:
                    raise SystemExit(100 + offset) from None
            tb = tb.tb_next
        raise


def main():
    # Default installation and acceptance unit are synthetic-only. Broad reading
    # requires an explicit, separately installed launcher invocation.
    with boundary(80):  # Invocation mode and manager-supplied PID in this namespace
        check(sys.argv[1:] in (["--qualification"], ["--production"]), 10)
        mode = sys.argv[1]
        check(os.getpid() == 1, 11)
        require(os.environ.get("LISTEN_PID") == "1")
    with boundary(96):  # Exact descriptor names, count and inherited set
        names = os.environ.get("LISTEN_FDNAMES", "").split(":")
        check(os.environ.get("LISTEN_FDS") == "2", 12)
        check(sorted(names) == ["connection", "host-var"], 13)
        require(open_fds() == set(range(5)))
        host = 3 + names.index("host-var")
        conn = 3 + names.index("connection")
    with boundary(81):  # Credential directory identity
        credential_dir = Path(os.environ["CREDENTIALS_DIRECTORY"])
        require(credential_dir.parent == Path("/run/credentials")
                and credential_dir.name.startswith("cloudstick-lite-catalog@")
                and credential_dir.name.endswith(".service"))
    with boundary(82):  # Connected loopback socket
        with socket.socket(fileno=os.dup(conn)) as peer:
            check(peer.family == socket.AF_INET, 14)
            check(peer.type == socket.SOCK_STREAM, 15)
            check(peer.getsockname() == ("127.0.0.1", 5582), 16)
            check(peer.getpeername()[0] == "127.0.0.1", 17)
    # Arm on host directories before the first identity comparison. Retain only
    # the inotify queue after validation; it cannot open any host path.
    with boundary(83):  # Host source watches
        watch = SourceWatch(host, SOURCES)
    with boundary(84):  # Host and private mount identities
        compare_mounts(host)
    with boundary(85):  # Inventory credential and initial watch check
        inventory = os.stat("/var/cloudstick/inventory.db", follow_symlinks=False)
        pin = (credential_dir / "inventory-identity").read_bytes()
        check(len(pin) <= 96, 18)
        check(pin == f"{inventory.st_dev}:{inventory.st_ino}\n".encode(), 19)
        with boundary(20):
            watch.check()
        os.close(host)
    with boundary(86):  # Read-only mounts and denied paths
        for name in os.listdir("/var/cloudstick"):
            check(name in SOURCES, 21)
            check(not name.endswith("-journal"), 22)
            with boundary(30 + SOURCES.index(name)):
                readonly("/var/cloudstick/" + name)
        for slot, path in enumerate(("/var/cloudstick", "/var/lib/cloudstick-lite/published/History",
                     "/etc/cloudstick-lite/live-export.json", "/tmp", "/var/tmp")):
            with boundary(40 + slot):
                readonly(path)
        for slot, path in enumerate(("/var/cloudstick/upload-policy.json", "/var/lib/cloudstick-lite/config",
                     "/etc/cloudstick-lite/controller.json", "/var/lib/cloudstick-lite/control",
                     "/var/lib/cloudstick-lite/published/.transactions", "/root")):
            with boundary(45 + slot):
                denied(path)
    with boundary(87):  # Capability and privilege restrictions
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                      if ":" in line)
        for slot, key in enumerate(("CapBnd", "CapEff", "CapPrm", "CapAmb", "CapInh")):
            check(int(status[key], 16) == 0, 51 + slot)
        check(int(status["NoNewPrivs"]) == 1, 56)
    with boundary(88):  # Descriptor and environment handoff
        os.dup2(conn, 0)
        os.dup2(conn, 1)
        os.close(conn)
        os.environ.clear()
        os.environ["CREDENTIALS_DIRECTORY"] = str(credential_dir)
        require(open_fds() == {0, 1, 2, watch.fd})
    with boundary(78):  # Memory sample unavailable
        if memory_kib("MemAvailable", "/proc/meminfo") < 180224:
            raise SystemExit(75)  # Admission refused before application imports.
    done = threading.Event()

    def monitor():
        try:
            while not done.wait(.1):
                if memory_kib("MemAvailable", "/proc/meminfo") <= 131072:
                    os._exit(76)
                if memory_kib("VmRSS", "/proc/self/status") >= 98304:
                    os._exit(77)
        except BaseException:
            os._exit(78)

    thread = threading.Thread(target=monitor, daemon=True)
    with boundary(89):  # Resource monitor startup
        thread.start()
    sys.argv = [str(CODE / "catalog_endpoint.py"), mode]
    try:
        with boundary(90):  # Application imports
            import catalog_endpoint
        with boundary(91):  # Endpoint startup or transport
            return catalog_endpoint.main(guard=watch.check)
    finally:
        with boundary(97):  # Monitor and watch teardown
            try:
                done.set()
                thread.join()
            finally:
                watch.close()


def memory_kib(key, path):
    match = re.search(rf"^{key}:\s+([0-9]+) kB$", Path(path).read_text(), re.MULTILINE)
    require(match is not None)
    return int(match[1])


if __name__ == "__main__":
    with boundary(98):  # Unexpected launcher failure
        raise SystemExit(main())
