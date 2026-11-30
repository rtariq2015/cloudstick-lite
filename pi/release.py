"""Credential-free release validation. No installation or hardware access on import."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import stat
import urllib.parse
import urllib.request
import zipfile

FILES = (
    "appliance_runtime.py", "inventory_catalog.py", "retained_agent.py", "retained_transfer.py",
    "cloudstick-retained.service", "upload_guard.py",
    "VERSION", "cloudstick_service.py", "progress.py", "remote_agent.py",
    "health_agent.py", "health_checks.py", "cloudstick-remote.service",
    "cloudstick-health.service", "install-bundle.sh", "install-health.sh",
    "setup-check.sh", "cloud_setup.py", "setup_wizard.py", "install-fresh.sh",
    "README.md", "setup_app.py", "setup_app.html", "install-app.sh",
    "release.py", "installer.py", "update_agent.py", "install-progress.sh", "desktop_mode.py", "setup_desktop.py",
)
MAX_ARCHIVE = 8 * 1024 * 1024
MAX_CONTENT = 16 * 1024 * 1024
VERSION_PATTERN = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.]+)?"


def manifest_for(source):
    source = Path(source)
    version = (source / "VERSION").read_text().strip()
    if not re.fullmatch(VERSION_PATTERN, version):
        raise ValueError("Invalid release version")
    return {"schemaVersion": 1, "version": version, "files": {
        name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in FILES
    }}


def validate_manifest(manifest):
    if (not isinstance(manifest, dict) or manifest.get("schemaVersion") != 1
            or not isinstance(manifest.get("version"), str)
            or not re.fullmatch(VERSION_PATTERN, manifest["version"])
            or not isinstance(manifest.get("files"), dict)
            or set(manifest["files"]) != set(FILES)
            or any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v)
                   for v in manifest["files"].values())):
        raise ValueError("Unsupported or incomplete release manifest")


def validate_directory(source):
    source = Path(source)
    manifest = json.loads((source / "manifest.json").read_text())
    validate_manifest(manifest)
    for name in FILES:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Release contains a missing or linked file")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != manifest["files"][name]:
            raise ValueError("Release file checksum mismatch")
        if name.endswith(".py"):
            compile(data, name, "exec")  # syntax only; never import the backup service
    if (source / "VERSION").read_text().strip() != manifest["version"]:
        raise ValueError("Release version mismatch")
    return manifest


def extract_bundle(data, destination, expected_sha256):
    """Validate every byte and member before extracting into a fresh directory."""
    if (len(data) > MAX_ARCHIVE or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)
            or hashlib.sha256(data).hexdigest() != expected_sha256):
        raise ValueError("Package checksum or size mismatch")
    expected = {"cloudstick-bundle/" + n for n in (*FILES, "manifest.json")}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) != len(expected) or {i.filename for i in entries} != expected:
            raise ValueError("Unexpected, duplicate or missing package members")
        if sum(i.file_size for i in entries) > MAX_CONTENT:
            raise ValueError("Expanded package is too large")
        contents = {}
        for info in entries:
            path = PurePosixPath(info.filename)
            mode = info.external_attr >> 16
            if (path.is_absolute() or ".." in path.parts or "\\" in info.filename
                    or info.is_dir() or stat.S_ISLNK(mode)
                    or (stat.S_IFMT(mode) and not stat.S_ISREG(mode))):
                raise ValueError("Unsafe package member")
            contents[path.name] = archive.read(info)
    manifest = json.loads(contents["manifest.json"])
    validate_manifest(manifest)
    if any(hashlib.sha256(contents[n]).hexdigest() != manifest["files"][n] for n in FILES):
        raise ValueError("Release file checksum mismatch")
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError("Extraction destination must be new")
    destination.mkdir(mode=0o700, parents=True)
    for name, value in contents.items():
        (destination / name).write_bytes(value)
        (destination / name).chmod(0o600)
    validate_directory(destination)
    return destination


def download_bundle(base, destination, opener=urllib.request.urlopen):
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or parsed.path != "/api/public/device"):
        raise ValueError("A valid HTTPS device API address is required")

    def read(suffix, limit):
        with opener(base + suffix, timeout=120) as response:
            final = urllib.parse.urlsplit(response.geturl())
            if final.scheme != "https" or final.netloc != parsed.netloc:
                raise ValueError("Unexpected download redirect")
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError("Download is too large")
            return data

    metadata = json.loads(read("/download/manifest", 8192))
    if (metadata.get("schemaVersion") != 1 or type(metadata.get("bytes")) is not int
            or not 0 < metadata["bytes"] <= MAX_ARCHIVE):
        raise ValueError("Invalid download manifest")
    data = read("/download/bundle", MAX_ARCHIVE)
    if len(data) != metadata["bytes"]:
        raise ValueError("Incomplete package download")
    result = extract_bundle(data, destination, metadata.get("sha256", ""))
    if validate_directory(result)["version"] != metadata.get("version"):
        raise ValueError("Downloaded version does not match manifest")
    return result
