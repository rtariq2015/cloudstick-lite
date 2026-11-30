#!/usr/bin/env python3
"""Launch the pinned private Rclone GUI without credentials in process arguments."""

import argparse
import base64
import hashlib
import stat
import os
from pathlib import Path
import subprocess

from backup import load_config, SafeError
from binary_receipt import verify
from reader_view import check_reader


CATALOG_GUI = Path("/opt/cloudstick-lite/catalog-gui.zip")
CATALOG_GUI_SHA256 = "b3f43b6941a82f8b7c27c04b99cf7c00163bfaf4c25a2177b15de2ae85aa7d4c"


def catalog_bundle(path):
    """Optional root-installed dist recognized by the pinned native gui command."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(fd)
        if (path.resolve() != path or any(p.stat().st_uid or p.stat().st_mode & 0o022 for p in path.parents)
                or not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_nlink != 1
                or st.st_mode & 0o022 or not 0 < st.st_size < 2 << 20
                or hashlib.file_digest(source, "sha256").hexdigest() != CATALOG_GUI_SHA256):
            raise SafeError("catalog_gui_bundle_unverified")
    return [str(path)]


def catalog_environment(config, path=Path("/etc/cloudstick-lite/catalog-basic")):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if (path.resolve() != path or any(p.stat().st_uid or p.stat().st_mode & 0o022 for p in path.parents)
                or not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_nlink != 1
                or st.st_gid != os.getegid() or stat.S_IMODE(st.st_mode) != 0o640
                or not 0 < st.st_size <= 512):
            raise SafeError("catalog_reader_credential_invalid")
        header = stream.read(513).removesuffix(b"\n")
    prefix, space, encoded = header.partition(b" ")
    user, colon, password = base64.b64decode(encoded, validate=True).partition(b":")
    if (prefix != b"Basic" or not space or not colon or not user or len(password) < 24
            or not all(32 <= b < 127 for b in user + password)
            or user == config["user"].encode() or password == config["password"].encode()):
        raise SafeError("catalog_reader_credential_invalid")
    return {"RCLONE_CONFIG_CATALOGFILES_TYPE": "http",
            "RCLONE_CONFIG_CATALOGFILES_URL": "http://127.0.0.1:5582/files/catalog/",
            "RCLONE_CONFIG_CATALOGFILES_HEADERS": "Authorization," + header.decode("ascii")}


def invocation(binary, controller, remote_config):
    config = load_config(controller)
    check_reader("cloudstick-lite-gui.service", config["source_root"])
    if not config["user"] or len(config["password"]) < 24:
        raise SafeError("gui_credentials_missing")
    verify(binary)
    # RC options are inherited by the new GUI. GUI-specific --pass is deliberately
    # omitted, so credentials are not placed in argv or printed in a login URL.
    environment = {key: os.environ[key] for key in ("PATH", "LANG", "HOME", "TMPDIR")
                   if key in os.environ}
    environment.update(RCLONE_RC_USER=config["user"], RCLONE_RC_PASS=config["password"])
    bundle = catalog_bundle(CATALOG_GUI)
    if bundle:
        environment.update(catalog_environment(config))
    command = [str(binary), "gui", *bundle, "--no-open-browser",
               "--addr", "127.0.0.1:5580", "--api-addr", "127.0.0.1:5572",
               "--config", str(remote_config), "--cache-dir", str(remote_config.parent / "cache"),
               "--rc-allow-origin", "http://127.0.0.1:5580",
               "--rc-job-expire-duration", "15m", "--rc-job-expire-interval", "1m",
               "--transfers", "1", "--checkers", "2", "--buffer-size", "1M",
               "--multi-thread-streams", "0", "--log-level", "ERROR"]
    return command, environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("/opt/cloudstick-lite/bin/rclone"))
    parser.add_argument("--controller", type=Path, default=Path("/etc/cloudstick-lite/controller.json"))
    parser.add_argument("--rclone-config", type=Path,
                        default=Path("/var/lib/cloudstick-lite/config/rclone.conf"))
    args = parser.parse_args()
    try:
        command, environment = invocation(args.binary, args.controller, args.rclone_config)
        os.execve(str(args.binary), command, environment)
    except (OSError, ValueError, subprocess.SubprocessError, SafeError):
        raise SystemExit("Rclone GUI could not start; check the private configuration and pinned binary.")


if __name__ == "__main__":
    main()
