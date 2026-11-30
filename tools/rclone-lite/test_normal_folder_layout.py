"""Opt-in native, network-isolated folder-layout proof; never a live migration.

Run with FOLDER_TEST_RCLONE pointing to the reviewed AMD64 binary. All inputs,
configuration, Files and History live below a new temporary directory. The
selected generations below are synthetic, not a production inventory reader.
"""
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
import time
import unittest


PIN = "62e4d3e5432f2c685f1834b8bb342058ff0611c99d048aeb44bb8d8fd611527e"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NormalFolderLayout(unittest.TestCase):
    def test_update_rename_delete_and_recover(self):
        binary = os.environ.get("FOLDER_TEST_RCLONE")
        if not binary or not shutil.which("unshare"):
            self.skipTest("requires explicitly selected pinned Rclone and Linux unshare")
        self.assertEqual(digest(Path(binary)), PIN, "unreviewed native binary")
        started = time.monotonic()
        cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        with tempfile.TemporaryDirectory(prefix="cloudstick-normal-layout-") as temporary:
            root = Path(temporary)
            config = root / "rclone.conf"
            target = root / "drive-emulation" / "Files"
            history = target.parent / "History"
            legacy = history / "legacy-capture" / "files" / "original.txt"
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(b"synthetic pre-existing archive\n")
            legacy_before = (legacy.stat().st_ino, digest(legacy))
            original = "USB template/Group A/scan résumé [1].txt"
            other = "USB template/Group B/scan résumé [1].txt"
            renamed = "USB template/Group A/renamed résumé [1].txt"
            values = {"one": b"synthetic version one\n", "two": b"synthetic version two\n",
                      "other": b"synthetic separate file\n"}
            captures = {}
            source_before = {}
            for name, path, data in (("one", original, values["one"]),
                                     ("two", original, values["two"]),
                                     ("other", other, values["other"]),
                                     ("renamed", renamed, values["two"])):
                base = root / "captures" / name / "files"
                leaf = base / path
                leaf.parent.mkdir(parents=True)
                leaf.write_bytes(data)
                leaf.chmod(0o444)
                captures[name] = base
                state = leaf.stat()
                source_before[leaf] = (state.st_ino, state.st_size, state.st_mtime_ns,
                                       state.st_mode, state.st_nlink, digest(leaf))

            calls = 0

            def native(*args, succeeds=True):
                nonlocal calls
                calls += 1
                # No host provider config or inherited Rclone backend overrides.
                env = {"PATH": os.defpath, "HOME": str(root), "LANG": "C.UTF-8"}
                result = subprocess.run(
                    ["unshare", "-Urn", binary, "--config", str(config),
                     "--transfers", "1", "--checkers", "1", "--buffer-size", "1M",
                     "--multi-thread-streams", "0", "--retries", "1", "--low-level-retries", "1",
                     *map(str, args)], env=env, capture_output=True, timeout=10)
                self.assertEqual(result.returncode == 0, succeeds,
                                 "native contract failed: " + result.stderr.decode(errors="replace"))

            def generation(number, selected):
                # Caller-selected immutable capture roots: no USB image, scanner or database.
                skeleton = root / ("directories-" + number)
                (skeleton / "USB template/Empty folder").mkdir(parents=True)
                upstreams = [skeleton, *(captures[name] for name in selected)]
                config.write_text("[Layout]\ntype = union\nsearch_policy = ff\nupstreams = " +
                                  " ".join(str(p) + ":ro" for p in upstreams) + "\n")
                native("sync", "Layout:", target, "--checksum", "--create-empty-src-dirs",
                       "--check-first", "--max-delete", "2", "--backup-dir", history / number)
                # Read downloaded bytes through native check, in both directions.
                native("check", "Layout:", target, "--download")

            def files():
                return {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}

            with self.subTest("original folder tree and empty directories"):
                generation("001-initial", ("one", "other"))
                self.assertEqual(files(), {original, other})
                self.assertTrue((target / "USB template/Empty folder").is_dir())

            with self.subTest("same-name update preserves older bytes"):
                generation("002-update", ("two", "other"))
                self.assertEqual((target / original).read_bytes(), values["two"])
                self.assertEqual((history / "002-update" / original).read_bytes(), values["one"])

            with self.subTest("rename changes main tree and preserves previous path"):
                generation("003-rename", ("renamed", "other"))
                self.assertEqual(files(), {renamed, other})
                self.assertEqual((history / "003-rename" / original).read_bytes(), values["two"])

            with self.subTest("deletion moves backed-up copy into History"):
                generation("004-delete", ("other",))
                self.assertEqual(files(), {other})
                self.assertEqual((history / "004-delete" / renamed).read_bytes(), values["two"])

            with self.subTest("repeat tick changes no History payloads"):
                before = {p.relative_to(history).as_posix(): (p.stat().st_ino, digest(p))
                          for p in history.rglob("*") if p.is_file()}
                generation("005-unchanged", ("other",))
                self.assertEqual(before, {p.relative_to(history).as_posix(): (p.stat().st_ino, digest(p))
                                          for p in history.rglob("*") if p.is_file()})

            with self.subTest("recover actual older bytes and independently verify SHA-256"):
                recovered = root / "recovered.txt"
                native("copyto", history / "002-update" / original, recovered)
                self.assertEqual(digest(recovered), hashlib.sha256(values["one"]).hexdigest())
                self.assertEqual(digest(target / other), hashlib.sha256(values["other"]).hexdigest())

            with self.subTest("sources refuse writes and old archive remains unchanged"):
                incoming = root / "incoming.txt"
                incoming.write_bytes(b"synthetic forbidden write\n")
                native("copyto", incoming, "Layout:forbidden.txt", succeeds=False)
                self.assertEqual((legacy.stat().st_ino, digest(legacy)), legacy_before)
                for leaf, expected in source_before.items():
                    state = leaf.stat()
                    self.assertEqual((state.st_ino, state.st_size, state.st_mtime_ns, state.st_mode,
                                      state.st_nlink, digest(leaf)), expected)
                self.assertFalse(any((base / "forbidden.txt").exists() for base in captures.values()))

            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            print(json.dumps({"native_calls": calls, "elapsed_seconds": round(time.monotonic()-started, 3),
                              "child_peak_rss_kib": after.ru_maxrss,
                              "child_cpu_seconds": round(after.ru_utime + after.ru_stime -
                                                         cpu_before.ru_utime - cpu_before.ru_stime, 3),
                              "scope": "laptop synthetic local backend; network namespace isolated"},
                             sort_keys=True))


if __name__ == "__main__":
    unittest.main()
