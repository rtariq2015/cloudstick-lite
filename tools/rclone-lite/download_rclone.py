#!/usr/bin/env python3
"""Fetch a pinned official archive; never install or replace system rclone."""

import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile

VERSION = "1.76.0"
# Official HTTPS SHA256SUMS, inspected 2026-11-27. No upstream binary in Git.
SHA256 = {
    "amd64": "b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7",
    "arm64": "ee169016675e23a69d77240565133ff7dbc9b33d16fa8f7053d4af39f1eaeb78",
    "arm-v7": "090e1e2ce0f2a27c6c5ad5b2a2f7bbf7570933f3523e8bf83cb25ee50115f885",
}


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def archive_name(architecture):
    if architecture not in SHA256:
        raise ValueError("unsupported architecture")
    return f"rclone-v{VERSION}-linux-{architecture}.zip"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", required=True, choices=sorted(SHA256))
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = archive_name(args.arch)
    destination = args.directory / name
    if destination.exists():
        if destination.is_symlink() or digest(destination) != SHA256[args.arch]:
            raise SystemExit("Existing archive does not match the pinned release; left untouched.")
    else:
        with tempfile.TemporaryDirectory(prefix="rclone-download-", dir=args.directory) as temporary:
            candidate = Path(temporary) / name
            subprocess.run([
                "curl", "--fail", "--silent", "--show-error", "--location",
                "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "20",
                "--max-time", "180", "--output", str(candidate),
                f"https://downloads.rclone.org/v{VERSION}/{name}",
            ], check=True)
            if digest(candidate) != SHA256[args.arch]:
                raise SystemExit("Archive checksum failed; nothing installed.")
            # A new destination only; do not silently replace an existing file.
            with destination.open("xb") as target, candidate.open("rb") as source:
                import shutil
                shutil.copyfileobj(source, target, 1024 * 1024)
    print(f"Verified official {name}; SHA256 {SHA256[args.arch]}")


if __name__ == "__main__":
    main()
