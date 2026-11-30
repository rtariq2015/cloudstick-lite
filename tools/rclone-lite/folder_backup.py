"""One folder-mode timer tick. The installer supplies the protected, independently verified binding."""
import configparser
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import tempfile
import time

import backup
import binary_receipt

POLICY = Path("/etc/cloudstick-lite/controller.json")
BINDING = POLICY.with_name("folder-backup-binding.json")
SOURCE = Path(backup.DEFAULT_SOURCE)
STATE = Path(backup.DEFAULT_STATE)
EXPORT_LOCK = STATE.parent / "locks/export.lock"
CONFIG = STATE.parent / "config/rclone.conf"
BINARY = Path("/opt/cloudstick-lite/bin/rclone")
MAX_INDEX = 4 << 20
MAX_ENTRIES = 16384
BATCH = 32
GROUP_BYTES = 32 << 20
TICK_SECONDS = 30 * 60


def require(ok, reason):
    if not ok:
        raise backup.SafeError(reason)


def remaining(end):
    delay = end - time.monotonic()
    require(delay > 0, "deadline")
    return delay


def protected_bytes(path, uid, mode, limit):
    require(path.resolve() == path, "unsafe_path")
    for parent in path.parents:
        s = parent.stat()
        require(s.st_uid in (0, uid) and not s.st_mode & 0o022, "unsafe_parent")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == uid
                and stat.S_IMODE(st.st_mode) == mode and st.st_gid == os.getegid()
                and st.st_size <= limit, "unsafe_file")
        raw = stream.read(st.st_size + 1)
        require(len(raw) == st.st_size and st.st_ctime_ns == os.fstat(fd).st_ctime_ns
                and os.path.samestat(st, path.lstat()), "file_changed")
        return raw


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate_key")
    return result


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique)


def policy():
    return folder_policy(decode(protected_bytes(POLICY, 0, 0o640, 32768)))


def folder_policy(raw):
    require(isinstance(raw, dict) and {"enabled", "source_root", "destination"} <= raw.keys()
            and type(raw["enabled"]) is bool, "policy_invalid")
    # Reuse shared path validation. Native CLI mode does not authenticate to RC.
    cfg = backup.validate_config({**raw, "enabled": False})
    cfg["enabled"] = raw["enabled"]
    require(not cfg["enabled"] or (isinstance(cfg["destination"], str)
            and backup.DESTINATION.fullmatch(cfg["destination"])), "destination_invalid")
    require(cfg["source_root"] == str(SOURCE) and cfg["state_dir"] == str(STATE)
            and cfg["export_lock"] == str(EXPORT_LOCK) and not cfg["allow_memory_destination_for_tests"],
            "layout_changed")
    return cfg


def drive_section(name):
    return parse_section(protected_bytes(CONFIG, os.geteuid(), 0o600, 1 << 20), name)


def parse_section(raw, name):
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=True)
    parser.read_string(raw.decode())
    require(not parser.defaults() and name in parser and
            sum(s.casefold() == name.casefold() for s in parser.sections()) == 1, "remote_ambiguous")
    section = dict(parser[name])
    allowed = {"type", "scope", "client_id", "client_secret", "token", "root_folder_id", "team_drive"}
    require(section.get("type") == "drive" and section.keys() <= allowed and
            all("\n" not in v and "\r" not in v for v in section.values()), "unsupported_drive")
    decode(section["token"])
    return section


def composite(policy, section):
    identity = backup.destination_fingerprint(section)
    return hashlib.sha256("\0".join((policy["source_root"], policy["destination"], identity)).encode()).hexdigest()


def check_binding(policy, binding, section, indexes):
    require(isinstance(binding, dict) and set(binding) == {
        "schema_version", "verified_key", "authorized_key", "source_root", "destination", "folder_id", "principal_id"
    } and type(binding["schema_version"]) is int and binding["schema_version"] == 1
            and binding["source_root"] == policy["source_root"] and binding["destination"] == policy["destination"]
            and re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", binding["folder_id"]), "binding_invalid")
    key = binding["verified_key"]
    require(re.fullmatch("[0-9a-f]{64}", key) and re.fullmatch("[a-zA-Z0-9_-]{1,256}", binding["principal_id"])
            and composite(policy, section) == binding["authorized_key"] and isinstance(indexes, dict)
            and isinstance(indexes.get(key), dict), "destination_or_index_changed")
    return key


def validate_members(members):
    require(len(members) <= MAX_ENTRIES, "index_limit")
    for name, fp in members.items():
        path = Path(name)
        require(path.parts[:1] == ("History",) and len(path.parts) >= 2 and ".." not in path.parts
                and str(path) == name and name.isprintable() and isinstance(fp, list) and len(fp) == 5
                and all(type(n) is int for n in fp) and min(fp[:3]) >= 0, "index_invalid")


def private_config(path, name, section):
    parser = configparser.ConfigParser(interpolation=None)
    parser[name] = section
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        parser.write(out)


@contextmanager
def lock(path, owner, mode):
    require(path.resolve() == path, "unsafe_lock")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == owner and st.st_gid == os.getegid()
                and st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == mode, "unsafe_lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(st, path.lstat()), "lock_changed")
        yield
    finally:
        os.close(fd)


def reader_view():
    points = {}
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        front, back = line.split(" - ", 1)
        fields = front.split()
        if fields[4] in (str(SOURCE), str(SOURCE / "History")):
            require(fields[4] not in points and "ro" in fields[5].split(","), "reader_mount")
            points[fields[4]] = back.split()[0]
    require(points.get(str(SOURCE)) == "tmpfs" and str(SOURCE / "History") in points
            and set(os.listdir(SOURCE)) == {"History"} and (SOURCE / "History").resolve() == SOURCE / "History",
            "reader_mount")


def pending(source, verified, end):
    found = 0
    count = 0
    batch = {}

    def walk(directory, depth):
        nonlocal found, count
        require(depth <= 64, "source_limit")
        with os.scandir(directory) as entries:
            for entry in entries:
                remaining(end)
                count += 1
                require(count <= MAX_ENTRIES, "source_limit")
                if entry.is_dir(follow_symlinks=False):
                    walk(Path(entry.path), depth + 1)
                    continue
                path = Path(entry.path)
                rel = path.relative_to(source).as_posix()
                require(not any(c in rel for c in "\n\r\\") and rel.isprintable()
                        and rel == rel.strip(), "unsupported_name")
                require(path.lstat().st_nlink == 1, "source_contains_hardlink")
                fingerprint = backup.file_fingerprint(path)
                if rel in verified:
                    require(verified[rel] == fingerprint, "immutable_source_changed")
                    found += 1
                elif len(batch) < BATCH:
                    batch[rel] = fingerprint

    walk(source / "History", 0)
    # A removed local file keeps its receipt permanently. Reuse of the path
    # with a different fingerprint is still an immutable-source violation.
    return batch, len(verified) - found


def verification_groups(selected):
    """Commit smaller groups first. An individual larger capture has its own group."""
    group = {}
    size = 0
    for name in sorted(selected, key=lambda n: (selected[n][2], n)):
        fp = selected[name]
        if group and size + fp[2] > GROUP_BYTES:
            yield group
            group, size = {}, 0
        group[name] = fp
        size += fp[2]
    if group:
        yield group


class Native:
    def __init__(self, binary, config, end):
        self.binary, self.config, self.end = binary, config, end

    def run(self, *args, output=False):
        command = [str(self.binary), "--config", str(self.config), "--retries", "1", "--low-level-retries", "1",
                   "--contimeout", "10s", "--timeout", "60s", "--transfers", "1", "--checkers", "1", "--buffer-size", "1M", "--multi-thread-streams", "0",
                   "--log-level", "ERROR", *map(str, args)]
        raw = bytearray()
        with subprocess.Popen(command, env={"PATH": "/usr/bin:/bin", "HOME": str(self.config.parent)},
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if output else subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as child:
            try:
                if output:
                    with selectors.DefaultSelector() as selector:
                        selector.register(child.stdout, selectors.EVENT_READ)
                        while selector.select(remaining(self.end)):
                            chunk = os.read(child.stdout.fileno(), 8192)
                            if not chunk:
                                break
                            raw.extend(chunk)
                            require(len(raw) <= 65536, "native_output_limit")
                require(child.wait(timeout=remaining(self.end)) == 0, "native_operation_failed")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        return bytes(raw)


def folder_identity(native, remote, binding):
    rows = decode(native.run("lsjson", remote + ":", "--max-depth", "1", "--include", "/CloudStick-Lite",
                             "--include", "/CloudStick-Lite/**", "--no-modtime", "--no-mimetype", output=True))
    require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("IsDir") is True
            and rows[0].get("Name") == rows[0].get("Path") == "CloudStick-Lite"
            and rows[0].get("ID") == binding["folder_id"], "folder_changed")


def scratch_section(native, name):
    path = native.config
    require(path != CONFIG and path == path.resolve() and path.parent.stat().st_uid == os.geteuid()
            and stat.S_IMODE(path.parent.stat().st_mode) == 0o700, "candidate_not_private")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size <= 1 << 20, "candidate_not_private")
        raw = stream.read(st.st_size + 1)
        require(len(raw) == st.st_size and os.path.samestat(st, path.lstat())
                and st.st_ctime_ns == os.fstat(stream.fileno()).st_ctime_ns, "candidate_changed")
    return parse_section(raw, name)


def principal(native, section):
    token = decode(section["token"])["access_token"]
    require(isinstance(token, str) and re.fullmatch("[!-~]{1,16384}", token), "principal_unconfirmed")
    conn = http.client.HTTPSConnection("www.googleapis.com", timeout=min(5, remaining(native.end)))
    try:
        conn.request("GET", "/drive/v3/about?fields=user(permissionId)", headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        require(response.status == 200, "principal_unconfirmed")
        raw = response.read(8193)
        require(len(raw) <= 8192, "principal_unconfirmed")
        return decode(raw)["user"]["permissionId"]
    finally:
        conn.close()


def verify_drive(native, remote, binding):
    folder_identity(native, remote, binding)
    section = scratch_section(native, remote)
    require(principal(native, section) == binding["principal_id"], "principal_changed")
    return section


def rebind_candidate(policy, binding, old_section, candidate_section, indexes, native):
    """Return proposed binding only. Installer holds locks, seals preimages and promotes atomically."""
    require(native.binary == BINARY, "binary_receipt_untrusted")
    binary_receipt.verify(BINARY)
    check_binding(policy, binding, old_section, indexes)
    require({k: v for k, v in old_section.items() if k != "token"}
            == {k: v for k, v in candidate_section.items() if k != "token"}, "backend_options_changed")
    proposed = {**binding, "authorized_key": composite(policy, candidate_section)}
    remote = policy["destination"].split(":", 1)[0]
    check_binding(policy, proposed, scratch_section(native, remote), indexes)
    actual = verify_drive(native, remote, proposed)
    check_binding(policy, proposed, actual, indexes)
    # A staged config can contain an old cached access token alongside a different
    # refresh grant. Exercise that grant separately before trusting its new key.
    with tempfile.TemporaryDirectory(dir=native.config.parent) as tmp:
        path = Path(tmp) / "rclone.conf"
        token = decode(candidate_section["token"])
        token.update(access_token="", expiry="2000-01-01T00:00:00Z")
        private_config(path, remote, {**candidate_section, "token": json.dumps(token)})
        fresh = Native(native.binary, path, native.end)
        updated = verify_drive(fresh, remote, proposed)
        check_binding(policy, proposed, updated, indexes)
    return proposed


def destination_tree(native, target, names, batch):
    # Drive can contain duplicate names and shortcuts. A skipped shortcut must
    # never look like an absent object that is safe to create on the next copy.
    directories = {parent.as_posix() for name in batch for parent in Path(name).parents if parent != Path(".")}
    def listing(skip):
        raw = native.run("lsjson", target, "--recursive", "--files-from-raw", names,
                         "--drive-skip-shortcuts=" + skip, "--no-modtime", "--no-mimetype", output=True)
        rows = decode(raw)
        require(isinstance(rows, list), "destination_ambiguous")
        seen = {}
        for row in rows:
            name = row["Path"]
            require(name not in seen and ((name in batch and row.get("IsDir") is False)
                    or (name in directories and row.get("IsDir") is True)), "destination_ambiguous")
            seen[name] = row.get("ID")
        return seen
    require(listing("false") == listing("true"), "destination_shortcut_or_change")


def transfer(native, source, target, batch, work, guard):
    names = work / "selected.txt"
    # --files-from-raw treats line content literally, including spaces, # and globs.
    names.write_bytes("".join(name + "\n" for name in batch).encode("utf-8"))
    selection = ["--files-from-raw", names]
    guard()
    destination_tree(native, target, names, batch)
    guard()
    native.run("copy", source, target, "--immutable", "--checksum", "--no-update-modtime", "--drive-skip-shortcuts", *selection)
    guard()
    native.run("check", source, target, "--one-way", "--download", "--drive-skip-shortcuts", *selection)
    guard()


def tick():
    os.umask(0o077)
    uid = os.geteuid()
    require(uid != 0, "service_user_required")
    cfg = policy()
    if not cfg["enabled"]:
        return "off", 0, 0
    with lock(STATE / "controller.lock", uid, 0o600):
        require(policy() == cfg, "policy_changed")
        try:
            flight = protected_bytes(STATE / "in-flight.json", uid, 0o600, 4 << 20)
        except FileNotFoundError:
            pass
        else:
            require(decode(flight) is None, "previous_attempt_in_flight")
        reader_view()
        end = time.monotonic() + TICK_SECONDS
        binding = decode(protected_bytes(BINDING, 0, 0o640, 16384))
        index_path = STATE / "verified.json"
        raw = protected_bytes(index_path, uid, 0o600, MAX_INDEX)
        indexes = decode(raw)
        remote = cfg["destination"].split(":", 1)[0]
        section = drive_section(remote)
        key = check_binding(cfg, binding, section, indexes)
        validate_members(indexes[key])
        with lock(EXPORT_LOCK, 0, 0o660):
            selected, missing = pending(SOURCE, indexes[key], end)
        if not selected:
            return "idle", 0, missing

        binary_receipt.verify(BINARY)
        with tempfile.TemporaryDirectory(prefix="folder-backup-") as tmp:
            work = Path(tmp)
            path = work / "rclone.conf"
            private_config(path, remote, section)
            native = Native(BINARY, path, end)

            def guard():
                remaining(end)
                require(policy() == cfg and decode(protected_bytes(BINDING, 0, 0o640, 16384)) == binding,
                        "policy_changed")
                check_binding(cfg, binding, drive_section(remote), indexes)
                for name, fingerprint in batch.items():
                    item = SOURCE / name
                    require(item.resolve() == item and backup.file_fingerprint(item) == fingerprint,
                            "immutable_source_changed")

            for batch in verification_groups(selected):
                guard()
                members = indexes[key] | batch
                require(len(members) <= MAX_ENTRIES, "index_limit")
                proposed = {**indexes, key: members}
                require(len(json.dumps(proposed, ensure_ascii=True, sort_keys=True)) + 1 <= MAX_INDEX,
                        "index_limit")
                check_binding(cfg, binding, verify_drive(native, remote, binding), indexes)
                # A connection-string option has precedence over the named remote's
                # configured parent root. All writes address the verified folder ID.
                target = f"{remote},root_folder_id={binding['folder_id']}:"
                transfer(native, SOURCE, target, batch, work, guard)
                check_binding(cfg, binding, verify_drive(native, remote, binding), indexes)
                with lock(EXPORT_LOCK, 0, 0o660):
                    guard()
                    require(protected_bytes(index_path, uid, 0o600, MAX_INDEX) == raw, "index_changed")
                    indexes = proposed
                    backup.atomic_json(index_path, indexes)
                    raw = protected_bytes(index_path, uid, 0o600, MAX_INDEX)
                    require(decode(raw) == indexes, "index_changed")
        return "verified", len(selected), missing


def main():
    try:
        outcome, count, missing = tick()
        print(json.dumps({"outcome": outcome, "files": count, "absent_verified": missing}))
        return 0
    except backup.SafeError as exc:
        # Only known constants may leave the process, even if a dependency changes.
        reason = str(exc)
        safe = {"principal_changed", "principal_unconfirmed", "folder_changed", "destination_or_index_changed",
                "immutable_source_changed", "native_operation_failed", "previous_attempt_in_flight", "deadline",
                "destination_ambiguous", "destination_shortcut_or_change", "index_limit", "source_limit"}
        print(json.dumps({"outcome": "pending_or_refused", "reason": reason if reason in safe else "guard_refused"}))
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, configparser.Error,
            subprocess.SubprocessError, http.client.HTTPException):
        print('{"outcome":"pending_or_refused"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
