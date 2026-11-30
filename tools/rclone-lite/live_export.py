"""Opt-in new-only bridge from the live catalog through the existing exporter."""

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import re
import subprocess

from reader_view import PUBLISHED, OLD_STAGE, LOCK, TRANSACTIONS, READERS, READER_DROP, VIEW
from export_committed import DIRECTORY_FLAGS, READ_FLAGS, ExportError, _directory, export_batch

DATABASE = Path("/var/cloudstick/state.db")
RETAINED = Path("/var/cloudstick/versions")
CUTOFF = Path("/etc/cloudstick-lite/live-export.json")
BASE_UNIT = Path("/etc/systemd/system/cloudstick-lite-export.service")
UNIT_DROPIN = Path("/etc/systemd/system/cloudstick-lite-export.service.d/live-export.conf")
UNIT_TEMPLATE = Path(__file__).with_name("live-export.conf.in")
BASE_UNIT_SHA256 = "df3b82199f2b3702ea5ea4725155fa52b7e592ad0891780e289166b6c0a6d641"
QUALIFICATION_PATHS = (
    "qualification/CloudStickLite20261128BridgeR1/SYNTHETIC-NOT-CLINICAL.pdf",
    "qualification/CloudStickLite20261128BridgeR1/SYNTHETIC-1MiB.bin",
)


def require(condition):
    if not condition:
        raise ExportError("live bridge boundary failed")


def identities():
    """No-follow metadata only: never enumerate the retained root."""
    parent = _directory(DATABASE.parent)
    try:
        fd = os.open(DATABASE.name, READ_FLAGS, dir_fd=parent)
        try:
            catalog = os.fstat(fd)
            require(stat.S_ISREG(catalog.st_mode) and catalog.st_nlink == 1)
        finally:
            os.close(fd)
        for suffix in ("-wal", "-shm"):
            try:
                auxiliary = os.open(DATABASE.name + suffix, READ_FLAGS, dir_fd=parent)
            except FileNotFoundError:
                continue
            try:
                info = os.fstat(auxiliary)
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            finally:
                os.close(auxiliary)
    finally:
        os.close(parent)
    fd = _directory(RETAINED)
    try:
        retained = os.fstat(fd)
    finally:
        os.close(fd)
    return [catalog.st_dev, catalog.st_ino], [retained.st_dev, retained.st_ino]


def private_parent(path):
    """Require root-protected ancestors, traversed with no-follow handles."""
    require(path.is_absolute() and ".." not in path.parts)
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for part in (None,) + path.parts[1:-1]:
            if part is not None:
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            require(info.st_uid == 0 and not info.st_mode & 0o022)
        return fd
    except BaseException:
        os.close(fd)
        raise


def validate(value):
    require(isinstance(value, dict) and set(value) == {
        "schema_version", "database", "retained_root", "catalog_identity",
        "retained_identity", "after_rowid", "mode"})
    require(type(value["schema_version"]) is int and value["schema_version"] == 1
            and value["database"] == str(DATABASE) and value["retained_root"] == str(RETAINED)
            and value["mode"] in ("qualification", "production")
            and type(value["after_rowid"]) is int and 0 <= value["after_rowid"] <= 9223372036854775807)
    for key in ("catalog_identity", "retained_identity"):
        require(isinstance(value[key], list) and len(value[key]) == 2
                and all(type(number) is int and number >= 0 for number in value[key]))
    require(identities() == (value["catalog_identity"], value["retained_identity"]))
    return value


def root_file(path, mode=0o600):
    parent = private_parent(path)
    try:
        fd = os.open(path.name, READ_FLAGS, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                    and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == mode)
            data = stream.read(4097)
            require(len(data) <= 4096)
            return data
    finally:
        os.close(parent)


def load(path=CUTOFF):
    require(path == CUTOFF)
    return validate(json.loads(root_file(path)))


def initialize(path, mode):
    require(path == CUTOFF and os.geteuid() == 0 and mode in ("qualification", "production"))
    before = identities()
    # Only aggregate rowid metadata is read; no historic paths/payloads are fetched.
    with contextlib.closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        cutoff = db.execute("SELECT coalesce(max(rowid),0) FROM versions").fetchone()[0]
        require(identities() == before)
    value = validate({"schema_version": 1, "database": str(DATABASE), "retained_root": str(RETAINED),
                      "catalog_identity": before[0], "retained_identity": before[1],
                      "after_rowid": cutoff, "mode": mode})
    parent = private_parent(path)
    try:
        # Never replace a prior cutoff, including an interrupted/invalid one.
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=parent)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(parent)
    finally:
        os.close(parent)
    return value


def checked_base(unit, digest):
    base = root_file(unit, 0o644).decode("utf-8")
    # install.py inserts exactly one device-specific deny after ProtectHome.
    insertion = re.search(r"(?<=ProtectHome=yes\n)InaccessiblePaths=-(/[A-Za-z0-9_./-]+)\n", base)
    require(insertion is not None and ".." not in Path(insertion[1]).parts)
    normalized = base[:insertion.start()] + base[insertion.end():]
    require(hashlib.sha256(normalized.encode()).hexdigest() == digest)
    return base


def unit_definition(*, normal_source=False):
    base = checked_base(BASE_UNIT, BASE_UNIT_SHA256)
    denies = [token for line in base.splitlines() if line.startswith("InaccessiblePaths=")
              for token in line.split("=", 1)[1].split()]
    require(denies.count("-/var/cloudstick") == 1)
    preserved = " ".join(token for token in denies if token != "-/var/cloudstick")
    template_path = UNIT_TEMPLATE.with_name("normal-source.conf.in") if normal_source else UNIT_TEMPLATE
    template = root_file(template_path, 0o644).decode("utf-8")
    require(template.count("@PRESERVED_DENIES@") == 1)
    content = template.replace("@PRESERVED_DENIES@", preserved)
    return content


def verify_unit(*, normal_source=False):
    from unit_guard import inspect, effective
    content = unit_definition(normal_source=normal_source)
    inspect(BASE_UNIT, UNIT_DROPIN, root_file, private_parent, generated=content)
    denies = [token for line in content.splitlines() if line.startswith("InaccessiblePaths=")
              for token in line.split("=", 1)[1].split()]
    effective(denies, normal_source=normal_source)
    verify_readers(normal_source=normal_source)


def prepare_unit():
    """Generate, never activate, after auditing every manager unit load path."""
    from unit_guard import inspect
    require(os.geteuid() == 0)
    inspect(BASE_UNIT, UNIT_DROPIN, root_file, private_parent, inactive=True)
    timer = subprocess.run(["systemctl", "show", "cloudstick-lite-export.timer", "--property=ActiveState"],
                           capture_output=True, text=True, timeout=10)
    require(timer.returncode == 0 and timer.stdout.strip() == "ActiveState=inactive")
    content = unit_definition()
    write_dropin(UNIT_DROPIN, content)


def write_dropin(dropin, content, existing=()):
    from unit_guard import is_gui_archive
    parent = private_parent(dropin.parent)
    try:
        try:
            os.mkdir(dropin.parent.name, mode=0o755, dir_fd=parent)
            child = os.open(dropin.parent.name, DIRECTORY_FLAGS, dir_fd=parent)
            try:
                os.fchmod(child, 0o755)
                os.fsync(child)
            finally:
                os.close(child)
        except FileExistsError:
            pass
        os.fsync(parent)
    finally:
        os.close(parent)
    directory = private_parent(dropin)
    try:
        for name in os.listdir(directory):
            require(name in existing or is_gui_archive(dropin.parent, directory, name))
        fd = os.open(dropin.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        os.fsync(directory)
    finally:
        os.close(directory)


READER_HASHES = {
    READERS[0]: "fc64f77dce0490f673cc19e0c35c757c79efce562e34beaefb1a58283693ba4c",
    READERS[1]: "2cb71f11b3628a4f7ed47ba9a4b65db89277e292e0e29b459c2506f18f43d11d",
}
FENCE = "[Unit]\nConditionPathExists=/run/cloudstick-lite-automatic-qualification\n"
READER_CURRENT = "/var/lib/cloudstick-lite/control/attempts"


def reader_units(*, preparing=False, normal_source=False):
    from unit_guard import inspect
    units = []
    for unit in READERS:
        base = BASE_UNIT.with_name(unit)
        content = checked_base(base, READER_HASHES[unit])
        # Clearing this list is safe only for the reviewed single-path base.
        readonly = [line for line in content.splitlines() if re.match(r"^\s*ReadOnlyPaths\s*=", line)]
        require(readonly == [f"ReadOnlyPaths={PUBLISHED}"])
        drop = base.with_name(unit + ".d") / READER_DROP
        extra = {}
        if unit == READERS[1]:
            fence = drop.with_name("automatic-qualification.conf")
            try:
                fence.lstat()
            except FileNotFoundError:
                pass
            else:
                extra[fence] = FENCE
        view = VIEW
        if normal_source and unit == READERS[0]:
            # Only the GUI consumes reviewed Current copies. The backup reader
            # must retain writable control/attempts to build those copies.
            view += f"BindReadOnlyPaths={READER_CURRENT}\n"
        inspect(base, drop, root_file, private_parent, generated=None if preparing else view,
                inactive=preparing, additional=extra)
        units.append((unit, content, drop, extra))
    return units


def verify_readers(*, normal_source=False):
    from unit_guard import show
    for unit, content, _, _ in reader_units(normal_source=normal_source):
        fixed = {"TemporaryFileSystem": f"{PUBLISHED}:ro",
                 "BindReadOnlyPaths": f"{PUBLISHED}/History:{PUBLISHED}/History:rbind",
                 "BindPaths": "", "ReadOnlyPaths": "",
                 "User": "cloudstick-lite", "Group": "cloudstick-lite",
                 "CapabilityBoundingSet": "", "NoNewPrivileges": "yes",
                 "ProtectSystem": "strict", "NeedDaemonReload": "no"}
        if normal_source and unit == READERS[0]:
            fixed["BindReadOnlyPaths"] += f" {READER_CURRENT}:{READER_CURRENT}:rbind"
        fields = ("ReadWritePaths", "InaccessiblePaths")
        value = show(unit, (*fixed, *fields))
        require(all(value.get(key) == expected for key, expected in fixed.items()))
        for field in fields:
            paths = [p for line in content.splitlines() if line.startswith(field + "=")
                     for p in line.split("=", 1)[1].split()]
            require(sorted(value.get(field, "").split()) == sorted(paths))


def stopped_for_layout():
    from unit_guard import show
    require(os.geteuid() == 0)
    for unit in (*READERS, BASE_UNIT.name, "cloudstick-lite-backup.timer", "cloudstick-lite-export.timer"):
        state = show(unit, ("LoadState", "ActiveState", "MainPID", "ControlPID"))
        require(state.get("LoadState") == "loaded" and state.get("ActiveState") == "inactive")
        if unit.endswith(".service"):
            require(state.get("MainPID") == state.get("ControlPID") == "0")


def prepare_readers():
    stopped_for_layout()
    for _, _, drop, extra in reader_units(preparing=True):
        write_dropin(drop, VIEW, [path.name for path in extra])


def prepare_transactions():
    stopped_for_layout()
    verify_unit()
    # Fresh opt-in only. Never reclaim an old or partially prepared directory.
    with contextlib.ExitStack() as stack:
        old = _directory(OLD_STAGE)
        stack.callback(os.close, old)
        require(not os.listdir(old) and os.fstat(old).st_uid == 0
                and stat.S_IMODE(os.fstat(old).st_mode) == 0o700)
        pub = private_parent(PUBLISHED / "History")
        stack.callback(os.close, pub)
        require(set(os.listdir(pub)) == {"History"})
        history = os.open("History", DIRECTORY_FLAGS, dir_fd=pub)
        stack.callback(os.close, history)
        require(os.fstat(history).st_uid == 0 and not os.fstat(history).st_mode & 0o022)
        os.mkdir(TRANSACTIONS, 0o700, dir_fd=pub)
        stage = os.open(TRANSACTIONS, DIRECTORY_FLAGS, dir_fd=pub)
        stack.callback(os.close, stage)
        os.fchmod(stage, 0o700)
        os.fsync(stage)
        os.fsync(pub)


def publish(path=CUTOFF, *, normal_source=False, watch=None):
    from live_launcher import self_check
    verify_unit(normal_source=normal_source)
    if normal_source:
        from normal_source_launcher import SOURCES, WRITABLE
        require(watch is not None)
        self_check(unit_definition(normal_source=True), sources=SOURCES, writable=WRITABLE,
                   extra_fds=(watch.fd,))
    else:
        self_check(unit_definition())
    selection = load(path)
    result = export_batch(DATABASE, RETAINED, PUBLISHED, PUBLISHED / TRANSACTIONS,
                        lock_file=LOCK,
                        limit=20, selection=selection)
    if normal_source:
        from normal_source import prepare
        require(not result['failed'])
        prepare(selection, PUBLISHED, watch.check)
        result['current_view'] = 'prepared'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", type=Path, default=CUTOFF)
    parser.add_argument("--initialize", choices=("qualification", "production"))
    parser.add_argument("--prepare-readers", action="store_true")
    parser.add_argument("--prepare-transactions", action="store_true")
    parser.add_argument("--prepare-unit", action="store_true")
    parser.add_argument("--verify-unit", action="store_true")
    parser.add_argument("--inside-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        require(sum(bool(value) for value in (args.initialize, args.prepare_readers, args.prepare_transactions, args.prepare_unit, args.verify_unit,
                                             args.inside_worker)) <= 1 and args.cutoff == CUTOFF)
        if args.prepare_readers:
            prepare_readers()
            result = {"result": "reader_units_prepared_not_activated"}
        elif args.prepare_transactions:
            prepare_transactions()
            result = {"result": "private_transaction_directory_prepared"}
        elif args.prepare_unit:
            prepare_unit()
            result = {"result": "live_unit_prepared_not_activated"}
        elif args.initialize:
            initialize(args.cutoff, args.initialize)
            result = {"result": "new_only_cutoff_created"}
        elif args.verify_unit:
            verify_unit()
            result = {"result": "effective_unit_verified_not_started"}
        else:
            require(args.inside_worker)
            result = publish(args.cutoff)
            result["namespace_self_check"] = "passed"
        print(json.dumps(result, sort_keys=True))
        return 1 if result.get("failed") else 0
    except (ExportError, OSError, ValueError, TypeError, sqlite3.Error):
        print('{"error":"live_bridge_unavailable"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
