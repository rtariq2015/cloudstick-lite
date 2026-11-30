"""Fail closed on loaded and unloaded system-manager unit overrides."""

import os
from pathlib import Path
import re
import stat
import subprocess

UNIT = "cloudstick-lite-export.service"
GUI_DROPIN_DIRECTORY = Path("/etc/systemd/system/cloudstick-lite-gui.service.d")
GUI_ARCHIVES = frozenset({
    "cloud-config-probe.conf.saved",
    "diagnostic-successor.conf.saved",
    "diagnostic.conf.saved",
    "gui-failure-probe.conf.saved",
    "invocation-probe.conf.saved",
})


def is_gui_archive(parent, directory_fd, name):
    if parent != GUI_DROPIN_DIRECTORY or name not in GUI_ARCHIVES:
        return False
    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    return (stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o644
            and info.st_uid == 0 and info.st_nlink == 1)


def show(unit, fields):
    command = ["systemctl", "show"] + ([unit] if unit else []) + ["--property=" + ",".join(fields)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise ValueError("unit metadata unavailable")
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def dropin_directories(name):
    stem, kind = name.rsplit(".", 1)
    result = {kind + ".d", name + ".d"}
    result.update(stem[:index + 1] + "." + kind + ".d"
                  for index, char in enumerate(stem) if char == "-")
    if "@" in stem:
        result.add(stem.split("@", 1)[0] + "@." + kind + ".d")
    return result


def inspect(base, dropin, root_file, private_parent, *, generated=None, inactive=False, additional=None):
    """Audit actual manager load paths, not a hard-coded /etc-only subset."""
    from export_committed import ExportError
    def require(condition):
        if not condition:
            raise ExportError("unit layout requires review")
    unit = base.name
    info = show(unit, ("Id", "Names", "Following", "FragmentPath", "SourcePath", "DropInPaths", "ActiveState"))
    require(info.get("Id") == unit and info.get("Names", "").split() == [unit]
            and info.get("Following", "") == "" and info.get("SourcePath", "") == ""
            and info.get("FragmentPath") == str(base))
    require(not inactive or info.get("ActiveState") == "inactive")
    contents = dict(additional or {})
    if generated is not None:
        contents[dropin] = generated
    expected = sorted(map(str, contents))
    require(sorted(info.get("DropInPaths", "").split()) == expected)
    paths = show(None, ("UnitPath",)).get("UnitPath", "").split()
    require(bool(paths) and len(paths) == len(set(paths)))
    found = set()
    fragments = set()
    for value in paths:
        require(re.fullmatch(r"/[A-Za-z0-9_./-]+", value) is not None and ".." not in Path(value).parts)
        path = Path(value)
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        # Symlinked/unsafe load roots stop rather than being silently omitted.
        fd = private_parent(path / "entry")
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    candidate = path / entry.name
                    if entry.name == unit:
                        require(candidate == base and not candidate.is_symlink())
                        fragments.add(str(candidate))
                    elif entry.name.endswith(".service") and entry.is_symlink():
                        try:
                            target = candidate.resolve()
                        except (OSError, RuntimeError):
                            raise ExportError("unit alias requires review") from None
                        require(target != base)  # Unloaded aliases too.
                    if entry.name in dropin_directories(unit):
                        directory = private_parent(candidate / "entry")
                        try:
                            with os.scandir(directory) as children:
                                for child in children:
                                    if is_gui_archive(candidate, directory, child.name):
                                        continue
                                    override = candidate / child.name
                                    require(override in contents)
                                    require(root_file(override, 0o644).decode() == contents[override])
                                    found.add(str(override))
                        finally:
                            os.close(directory)
        finally:
            os.close(fd)
    require(fragments == {str(base)} and found == set(expected))
    return info


def effective(expected_denies, *, normal_source=False):
    """Called after reload and by every outer launcher before payload startup."""
    from export_committed import ExportError
    fixed = {"NoNewPrivileges": "yes", "PrivateNetwork": "yes", "PrivateDevices": "yes",
             "PrivateTmp": "yes", "ProtectSystem": "strict", "ProtectHome": "yes",
             "ProtectKernelTunables": "yes", "ProtectKernelModules": "yes",
             "ProtectControlGroups": "yes", "CapabilityBoundingSet": "", "AmbientCapabilities": "",
             "Group": "cloudstick-lite", "KillMode": "control-group", "BindPaths": ""}
    if normal_source:
        fixed.update(LimitAS="100663296", MemoryMax="100663296", LimitCPU="15",
                     LimitNOFILE="1024", LimitCORE="0", TasksMax="4")
    fields = (*fixed, "User", "ExecStart", "ExecStartPre", "ExecStartPost", "InaccessiblePaths",
              "ReadWritePaths", "ReadOnlyPaths", "OpenFile", "BindReadOnlyPaths", "TemporaryFileSystem")
    value = show(UNIT, fields)
    if any(value.get(key) != expected for key, expected in fixed.items()):
        raise ExportError("effective unit security changed")
    if value.get("User") not in ("", "root") or value.get("ExecStartPre") or value.get("ExecStartPost"):
        raise ExportError("effective unit identity changed")
    command = value.get("ExecStart", "")
    arguments = re.findall(r"argv\[\]=(.*?) ;", command)
    launcher = "normal_source_launcher.py" if normal_source else "live_launcher.py"
    if (arguments != ["/usr/bin/python3 -I -S /opt/cloudstick-lite/" + launcher]
            or re.findall(r"path=(.*?) ;", command) != ["/usr/bin/python3"]
            or "ignore_errors=no" not in command):
        raise ExportError("effective unit command changed")
    # systemctl show expands each bind to source:destination:propagation.
    mounts = ("/var/cloudstick/state.db", "-/var/cloudstick/state.db-wal",
              "-/var/cloudstick/state.db-shm", "/var/cloudstick/versions")
    writable = {"/var/lib/cloudstick-lite/published", "/var/lib/cloudstick-lite/locks/export.lock"}
    readonly = {"/etc/cloudstick-lite/live-export.json", "/tmp", "/var/tmp", "/var/lib/cloudstick-lite/staging"}
    if normal_source:
        mounts += ("/var/cloudstick/inventory.db", "-/var/cloudstick/state.db-journal",
                   "-/var/cloudstick/inventory.db-wal", "-/var/cloudstick/inventory.db-shm",
                   "-/var/cloudstick/inventory.db-journal")
        writable.add("/var/lib/cloudstick-lite/current-view")
        readonly.add("/etc/cloudstick-lite/normal-source.json")
    expected_binds = sorted(f"{path}:{path.lstrip('-')}:rbind" for path in mounts)
    if (set(value.get("InaccessiblePaths", "").split()) != set(expected_denies)
            or set(value.get("ReadWritePaths", "").split()) != writable
            or value.get("OpenFile") != "/var:host-var:read-only"
            or set(value.get("ReadOnlyPaths", "").split()) != readonly
            or value.get("TemporaryFileSystem") != "/var/cloudstick:ro"
            or sorted(value.get("BindReadOnlyPaths", "").split()) != expected_binds):
        raise ExportError("effective unit mounts changed")
