"""Local cloud authorization for fresh setup; never sends credentials to dashboard."""
import configparser
import getpass
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlparse

PROVIDERS = {
    "google": ("Google Drive", "gdrive", "drive"),
    "dropbox": ("Dropbox", "dropbox", "dropbox"),
    "onedrive": ("OneDrive", "onedrive", "onedrive"),
    "webdav": ("WebDAV", "webdav", "webdav"),
    "synology": ("Synology NAS", "synology", "webdav"),
}


def valid_webdav_url(value):
    parsed = urlparse(value)
    return (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
            and not parsed.password and not parsed.query and not parsed.fragment)


def save_webdav(path, name, url, username, obscured_password):
    """Preserve all other remotes; atomic, private save, no overwrite of chosen remote."""
    if name not in ("webdav", "synology") or not valid_webdav_url(url):
        raise ValueError("Use an HTTPS WebDAV address without embedded login details")
    if not username or not obscured_password or any(c in username + obscured_password for c in "\r\n"):
        raise ValueError("A username and password are required")
    config = configparser.RawConfigParser()
    if path.exists():
        config.read_string(path.read_text())
    if config.has_section(name):
        raise ValueError("Existing connection preserved; fresh setup will not replace it")
    config[name] = {"type": "webdav", "url": url, "vendor": "other", "user": username, "pass": obscured_password}
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            config.write(stream)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure_cloud(destination=None):
    print("\n2 / 5 · Choose cloud storage")
    if destination is None:
        for i, (label, _, _) in enumerate(PROVIDERS.values(), 1):
            print(f"{i}. {label}")
        answer = input("Destination [Enter for Google Drive]: ").strip() or "1"
        choices = dict(zip(map(str, range(1, 6)), PROVIDERS))
        destination = choices.get(answer)
    if destination not in PROVIDERS:
        raise ValueError("Choose Google Drive, Dropbox, OneDrive, WebDAV or Synology")
    label, name, kind = PROVIDERS[destination]
    remote = name + ":"
    print(f"Connecting {label}. Keep all passwords and authorization tokens private.")
    listed = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True, check=True)
    if remote not in listed.stdout.splitlines():
        if kind == "webdav":
            print("Use the full HTTPS WebDAV address, including the shared folder path.")
            print("For Synology, enable WebDAV Server and use its HTTPS port (usually 5006).")
            print("The Pi must be able to reach this address. Do not disable certificate checks.")
            url = input("HTTPS WebDAV address: ").strip()
            if not valid_webdav_url(url):
                raise ValueError("An HTTPS WebDAV address without embedded credentials is required")
            user = input("WebDAV username: ").strip()
            password = getpass.getpass("WebDAV password (hidden): ")
            if not password:
                raise ValueError("A WebDAV password is required")
            obscured = subprocess.run(["rclone", "obscure", "-"], input=password, capture_output=True, text=True, check=True).stdout.strip()
            location = subprocess.run(["rclone", "config", "file"], capture_output=True, text=True, check=True).stdout.splitlines()
            if not location or not Path(location[-1]).is_absolute():
                raise ValueError("Could not find the local cloud configuration")
            save_webdav(Path(location[-1]), name, url, user, obscured)
        else:
            print("Complete browser authorization; use the Pi desktop browser for any localhost link.")
            print("OneDrive may also ask you to choose your personal or organizational drive.")
            # Do not print the newly saved config: OAuth tokens are credentials.
            subprocess.run(["rclone", "config", "create", name, kind, "--no-output"], check=True)
    saved = subprocess.run(["rclone", "config", "show", name], capture_output=True, text=True, check=True)
    config = configparser.RawConfigParser()
    config.read_string(saved.stdout)
    if config.get(name, "type", fallback="") != kind:
        raise ValueError("The existing connection has a different provider. Nothing was replaced.")
    with tempfile.TemporaryFile() as output:
        subprocess.run(["rclone", "lsd", remote, "--timeout", "20s", "--contimeout", "10s"],
                       stdout=output, stderr=output, timeout=60, check=True)
    print(f"[OK] {label} listing succeeded. A verified file upload is still required.")
    return remote