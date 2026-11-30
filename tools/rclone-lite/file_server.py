#!/usr/bin/env python3
"""Start one authenticated, read-only file browser inside the existing RC process."""

import argparse
from pathlib import Path
import time

from reader_view import check_reader
from backup import RCClient, RCError, SafeError, load_config


def files_login(config, require_separate=False):
    if "files_login" not in config and not require_separate:
        # Compatibility with the existing private laptop installation.
        return config["user"], config["password"]
    login = config.get("files_login")
    if not isinstance(login, dict) or set(login) != {"user", "password"}:
        raise SafeError("separate_files_login_required")
    user, password = login["user"], login["password"]
    if (not isinstance(user, str) or not user.isascii() or not user.isprintable()
            or not user.strip() or ":" in user or user == config["user"]
            or not isinstance(password, str) or not password.isascii()
            or not password.isprintable() or len(password.strip()) < 24
            or password == config["password"]):
        raise SafeError("separate_files_login_invalid")
    return user, password


def start(config, deadline=20, *, require_separate=False):
    user, password = files_login(config, require_separate)
    client = RCClient(config)
    until = time.monotonic() + deadline
    while True:
        try:
            client.call("core/version", {}, timeout=2)
            break
        except RCError:
            if time.monotonic() >= until:
                raise SafeError("file_browser_api_unavailable") from None
            time.sleep(0.25)
    result = client.call("serve/start", {
        "type": "http", "fs": config["source_root"], "addr": "127.0.0.1:5581",
        "user": user, "pass": password, "read_only": True,
        # Native v1.76 HTTP response headers preserve the directory index while
        # isolating retained HTML/SVG from the authenticated browser origin.
        "response_header": [
            "Content-Security-Policy: sandbox allow-downloads; default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'",
            "X-Content-Type-Options: nosniff",
        ],
        "disable_zip": True, "dir_cache_time": "5s", "vfs_cache_mode": "off",
        "_config": {"BufferSize": "1M"},
    }, timeout=5)
    if result.get("addr") != "127.0.0.1:5581":
        # Upstream versions may spell addr differently. Do not leave an unexpected
        # listener alive or guess that it is safely bound.
        if result.get("id"):
            client.call("serve/stop", {"id": result["id"]}, timeout=5)
        raise SafeError("file_browser_unexpected_address")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/etc/cloudstick-lite/controller.json"))
    parser.add_argument("--require-separate-login", action="store_true",
                        help="refuse to start Files with the administrative login")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        check_reader("cloudstick-lite-gui.service", config["source_root"])
        start(config, require_separate=args.require_separate_login)
    except (OSError, ValueError, SafeError):
        raise SystemExit("Private file browser failed to start; no replacement listener accepted.")
    print("Private authenticated file browser ready on loopback port 5581.")


if __name__ == "__main__":
    main()
