"""Descriptor provenance and final-worker checks; no real namespaces/devices."""

import errno
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, Mock

import live_launcher as launcher


def info(inode, directory=False, mode=None, uid=0, links=1):
    return SimpleNamespace(st_dev=1, st_ino=inode, st_uid=uid, st_gid=0, st_nlink=links,
                           st_mode=(stat.S_IFDIR if directory else stat.S_IFREG) | (mode or (0o755 if directory else 0o644)))


class DescriptorTests(unittest.TestCase):
    def setUp(self):
        self.host = {name: info(100 + index, name == "versions") for index, name in enumerate(launcher.SOURCE_NAMES)}
        self.private = dict(self.host)
        self.var = info(10, True)
        self.host_root, self.private_root = info(20, True), info(30, True)
        self.handles = {3: self.var}
        self.kinds = {3: "var"}
        self.next_fd = 4
        self.opened, self.closed = [], []
        self.changed = False
        proxy = SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
        proxy.environ = {"LISTEN_PID": "123", "LISTEN_FDS": "1", "LISTEN_FDNAMES": "host-var"}
        proxy.getpid = lambda: 123
        def opened(path, flags, *, dir_fd=None):
            self.assertTrue(flags & os.O_PATH and flags & os.O_NOFOLLOW and flags & os.O_CLOEXEC)
            self.opened.append(path)
            if path == "/var":
                value, kind = self.var, "var"
            elif path == "cloudstick":
                value, kind = ((self.host_root, "host") if dir_fd == 3 else (self.private_root, "private"))
            else:
                objects = self.host if self.kinds[dir_fd] == "host" else self.private
                if path not in objects:
                    raise FileNotFoundError()
                value, kind = objects[path], "leaf"
            fd = self.next_fd
            self.next_fd += 1
            self.handles[fd], self.kinds[fd] = value, kind
            return fd
        def closed(fd):
            self.closed.append(fd)
            del self.handles[fd]
        def metadata(name, *, dir_fd, follow_symlinks):
            self.assertFalse(follow_symlinks)
            if name not in self.host:
                raise FileNotFoundError()
            return info(999) if self.changed and name == "state.db" else self.host[name]
        proxy.open, proxy.close = opened, closed
        proxy.fstat, proxy.stat = lambda fd: self.handles[fd], metadata
        self.exec = Mock(side_effect=lambda *args: self.assertEqual(self.handles, {}))
        proxy.execve = self.exec
        self.proxy = proxy
        self.patch = patch.object(launcher, "os", proxy)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.fds = patch.object(launcher, "open_fds", side_effect=lambda: {0, 1, 2} | set(self.handles))
        self.fds.start()
        self.addCleanup(self.fds.stop)
        self.fcntl = patch.object(launcher.fcntl, "fcntl", return_value=os.O_RDONLY)
        self.fcntl.start()
        self.addCleanup(self.fcntl.stop)

    def test_valid_fixed_sources_close_all_derived_handles_without_reading_bytes(self):
        launcher.validate_sources()
        self.assertEqual(set(self.handles), {3})
        self.assertEqual(set(self.opened), {"/var", "cloudstick", *launcher.SOURCE_NAMES})

    def test_main_clears_activation_environment_and_closes_host_fd_before_exec(self):
        launcher.main()
        self.assertEqual(self.proxy.environ, {})
        executable, arguments, environment = self.exec.call_args.args
        self.assertEqual(executable, "/usr/bin/python3")
        self.assertEqual(arguments[-1], "--inside-worker")
        self.assertIn("-S", arguments)
        self.assertFalse(any(name.startswith("LISTEN_") for name in environment))
        self.assertIn(3, self.closed)

    def test_activation_contract_requires_exact_pid_count_and_name(self):
        for key, value in (("LISTEN_PID", "999"), ("LISTEN_FDS", "2"), ("LISTEN_FDNAMES", "wrong")):
            original = self.proxy.environ[key]
            self.proxy.environ[key] = value
            with self.assertRaises(ValueError):
                launcher.validate_sources()
            self.proxy.environ[key] = original
        self.assertEqual(self.opened, [])

    def test_symlink_unsafe_owner_alias_and_private_mount_mismatch_are_refused(self):
        baseline = self.host["state.db"]
        for bad in (info(100, uid=1001), info(100, mode=0o666), info(100, links=2),
                    SimpleNamespace(**dict(vars(baseline), st_mode=stat.S_IFLNK | 0o777))):
            self.host["state.db"] = bad
            with self.assertRaises(ValueError):
                launcher.validate_sources()
            self.assertEqual(set(self.handles), {3})
        self.host["state.db"] = baseline
        self.private["state.db"] = info(999)
        with self.assertRaises(ValueError):
            launcher.validate_sources()
        self.private["state.db"] = baseline
        self.host["state.db-wal"] = self.private["state.db-wal"] = baseline
        with self.assertRaises(ValueError):
            launcher.validate_sources()

    def test_optional_pair_and_transient_replacement_are_fail_closed(self):
        del self.host["state.db-wal"]
        with self.assertRaises(ValueError):
            launcher.validate_sources()
        del self.private["state.db-wal"]
        with self.assertRaises(ValueError):
            launcher.validate_sources()  # SHM present without WAL.
        del self.host["state.db-shm"], self.private["state.db-shm"]
        launcher.validate_sources()  # Both absent is a consistent state.
        self.changed = True
        with self.assertRaises(ValueError):
            launcher.validate_sources()
        self.assertEqual(set(self.handles), {3})


class InnerWorkerTests(unittest.TestCase):
    def test_readable_private_path_is_rejected_and_permission_denial_accepted(self):
        with tempfile.NamedTemporaryFile() as synthetic:
            with self.assertRaises(ValueError):
                launcher.denied(synthetic.name)
        with patch.object(launcher.os, "open", side_effect=PermissionError(errno.EACCES, "denied")):
            launcher.denied("/synthetic-private")

    def test_final_worker_proves_mounts_no_caps_denials_and_anonymous_writes(self):
        proxy = SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
        proxy.environ = {}
        proxy.listdir = lambda path: ["lo"] if path == "/sys/class/net" else ["state.db", "versions"]
        def metadata(path, **kwargs):
            if path.endswith(("-wal", "-shm")):
                raise FileNotFoundError()
            return info(100 if path.endswith("state.db") else 101 if path.endswith("versions") else 200 + launcher.WRITABLE.index(path), not path.endswith("state.db"))
        proxy.stat = metadata
        proxy.statvfs = lambda path: SimpleNamespace(f_flag=0 if path in launcher.WRITABLE else os.ST_RDONLY)
        proxy.open = Mock(side_effect=[10, 11, 12])
        proxy.fstat = lambda fd: info(202, mode=0o660)
        proxy.write, proxy.fsync, proxy.close = Mock(side_effect=lambda fd, data: len(data)), Mock(), Mock()
        caps = "\n".join(key + ":\t0" for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")) + "\nNoNewPrivs:\t1\n"
        with patch.object(launcher, "os", proxy), patch.object(launcher, "open_fds", return_value={0, 1, 2}), \
                patch.object(Path, "read_text", return_value=caps) as status, \
                patch.object(launcher, "denied") as denied, patch.object(launcher.fcntl, "flock"):
            launcher.self_check("InaccessiblePaths=/synthetic-private\n")
            self.assertEqual({call.args[0] for call in proxy.close.call_args_list}, {10, 11, 12})
            self.assertEqual(proxy.write.call_count, 2)
            denied.assert_any_call("/synthetic-private")
            denied.assert_any_call("/root")
            status.return_value = caps.replace("CapEff:\t0", "CapEff:\t1")
            with self.assertRaises(ValueError):
                launcher.self_check("")
        with patch.object(launcher, "open_fds", return_value={0, 1, 2, 3}):
            with self.assertRaises(ValueError):
                launcher.self_check("")


if __name__ == "__main__":
    unittest.main()
