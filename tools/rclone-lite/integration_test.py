#!/usr/bin/env python3
"""Exercise actual pinned Rclone with synthetic files and its in-memory backend.

No cloud account, original catalog, USB image, system service or live Pi involved.
Ports 5572/5580/5581 must be free. All child processes are stopped on exit.
"""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from backup import Controller, RCClient, RCError
from export_committed import export_batch
from file_server import start as start_file_browser
from gui import invocation
from synthetic_fixture import create


def fetch(url, authorization=None, method="GET", headers=None):
    request_headers = dict(headers or {})
    if authorization:
        request_headers["Authorization"] = authorization
    request = urllib.request.Request(url, headers=request_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


def run(binary):
    for port in (5572, 5580, 5581):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    checks = {}
    with tempfile.TemporaryDirectory(prefix="cloudstick-rclone-integration-") as directory:
        root = Path(directory)
        expected = create(root / "fixtures")
        (root / "control").mkdir(mode=0o700)
        exported = export_batch(root / "fixtures/state.db", root / "fixtures/versions",
                                root / "published", root / "staging")
        assert exported == {"published": 3, "skipped": 0, "failed": 0}, exported
        checks["committed_publications"] = 3
        config = {"enabled": True, "destination": "synthetic:CloudStick-Lite", "allow_memory_destination_for_tests": True,
                  "api_url": "http://127.0.0.1:5572", "user": "synthetic-owner",
                  "password": secrets.token_urlsafe(32), "source_root": str(root / "published"),
                  "state_dir": str(root / "control")}
        settings = root / "controller.json"
        settings.write_text(json.dumps(config))
        settings.chmod(0o600)
        remote_config = root / "rclone.conf"
        remote_config.write_text("[synthetic]\ntype = memory\n\n[SavedCopies]\ntype = alias\nremote = "
                                 + str(root / "published") + "\n")
        remote_config.chmod(0o600)
        command, environment = invocation(binary, settings, remote_config)
        assert config["password"] not in " ".join(command)
        checks["credentials_absent_from_argv"] = True
        with (root / "private-daemon.log").open("w+") as log:
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
            try:
                started = start_file_browser(config)
                assert started["addr"] == "127.0.0.1:5581"
                checks["fixed_loopback_file_browser"] = True
                client = RCClient(config)
                assert client.call("core/pid", {}, 5)["pid"] == process.pid
                checks["one_rclone_process"] = True
                code, page, _ = fetch("http://127.0.0.1:5580/")
                assert code == 200 and b"<html" in page.lower()
                checks["embedded_gui_http"] = code
                code, _, _ = fetch("http://127.0.0.1:5572/core/version", method="POST")
                assert code == 401
                checks["unauthenticated_api"] = code
                code, _, _ = fetch("http://127.0.0.1:5581/")
                assert code == 401
                checks["unauthenticated_files"] = code
                authorization = "Basic " + base64.b64encode(
                    (config["user"] + ":" + config["password"]).encode()).decode()
                code, index, _ = fetch("http://127.0.0.1:5581/", authorization)
                assert code == 200 and b"History" in index
                checks["authenticated_file_index"] = code
                download_bytes = 0
                for sample in expected:
                    relative = f"History/{sample['capture_id']}/files/{sample['path']}"
                    url = "http://127.0.0.1:5581/" + urllib.parse.quote(relative, safe="/")
                    code, content, headers = fetch(url, authorization)
                    assert headers.get("X-Content-Type-Options") == "nosniff"
                    assert "sandbox allow-downloads;" in headers.get("Content-Security-Policy", "")
                    assert "default-src 'none'" in headers["Content-Security-Policy"]
                    assert "allow-scripts" not in headers["Content-Security-Policy"]
                    assert "allow-same-origin" not in headers["Content-Security-Policy"]
                    assert code == 200 and len(content) == sample["size"]
                    assert hashlib.sha256(content).hexdigest() == sample["sha256"]
                    download_bytes += len(content)
                    if sample["size"] >= 40:
                        partial_code, partial, headers = fetch(url, authorization, headers={"Range": "bytes=8-39"})
                        assert partial_code == 206 and partial == content[8:40]
                        assert headers.get("Content-Range", "").startswith("bytes 8-39/")
                checks["hash_verified_http_downloads"] = len(expected)
                checks["downloaded_bytes"] = download_bytes
                checks["range_responses"] = 206
                for method in ("PUT", "POST", "DELETE"):
                    code, _, _ = fetch("http://127.0.0.1:5581/", authorization, method=method)
                    assert code == 405, (method, code)
                checks["file_write_methods"] = "PUT_POST_DELETE_405"
                result = Controller(config, deadline=20).run()
                assert result["outcome"] == "verified", result
                checks["memory_backend_copy_and_byte_verification"] = result["outcome"]
                checks["verified_objects_including_manifests"] = result["counters"]["verified_files"]
                following = Controller(config, deadline=10).run()
                assert following["outcome"] == "up_to_date", following
                checks["second_tick_no_repeat_copy"] = following["outcome"]
                try:
                    client.call("job/status", {"jobid": 2147483647}, 5)
                except RCError as error:
                    assert error.http_status == 404
                    checks["missing_job_classified"] = True
                else:
                    raise AssertionError("Missing job unexpectedly exists")
                for sample in expected:
                    original = root / "fixtures/versions" / sample["capture_id"]
                    assert hashlib.sha256(original.read_bytes()).hexdigest() == sample["sha256"]
                checks["original_synthetic_sources_unchanged"] = True
                off = dict(config, enabled=False)
                process.terminate()
                process.wait(timeout=10)
                assert Controller(off, deadline=2).run()["outcome"] == "off"
                checks["backup_off_with_daemon_stopped"] = True
                log.seek(0)
                assert config["password"] not in log.read()
                checks["password_absent_from_daemon_output"] = True
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
    return {"environment": "synthetic_local_linux_amd64", "rclone": "1.76.0", "checks": checks,
            "not_tested": ["physical_pi", "usb_or_scanner", "google_drive", "systemd_sandbox",
                           "phone_browser", "live_cutover"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rclone", required=True, type=Path)
    parser.add_argument("--record", type=Path)
    args = parser.parse_args()
    result = run(args.rclone.absolute())
    text = json.dumps(result, indent=2) + "\n"
    if args.record:
        args.record.write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
