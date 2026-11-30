#!/usr/bin/env python3
"""Independent outbound health sidecar. Existing capture/USB/remote helpers stay untouched."""
import concurrent.futures
import json
import re
import time
import urllib.request
from pathlib import Path
from health_checks import collect, integrity_test


def configuration(path="/etc/cloudstick/cloudstick.conf"):
    contents = Path(path).read_text()
    def value(key):
        matches = re.findall(r"^\s*" + re.escape(key) + r"\s*=\s*(.*?)\s*$", contents, re.M)
        return matches[-1].strip() if matches else ""
    url, key, remote = value("dashboard_url"), value("device_key"), value("rclone_remote")
    if not url.startswith("https://") or not url.rstrip("/").endswith("/api/public/device/report"):
        raise ValueError("A valid HTTPS dashboard reporting URL is required")
    if not re.fullmatch(r"csk_[0-9a-f]{48}", key) or not remote or remote.startswith("-"):
        raise ValueError("Existing device key and rclone remote are required")
    return url.rstrip("/").removesuffix("/report") + "/health", key, remote


def main():
    url, key, remote = configuration()
    def api(body=None):
        request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read(32000))
    def perform(request):
        try:
            if request["kind"] == "diagnostics":
                snapshot = collect(remote)
                results = [{"name": name, **check} for name, check in snapshot["checks"].items()]
                body = {"snapshot": snapshot, "result": {"id": request["id"], "results": results}}
            elif request["kind"] == "integrity_test":
                body = {"result": {"id": request["id"], "results": integrity_test(remote)}}
            else:
                return
            # Keep completion results for retries; never repeat the actual synthetic upload on a report error.
            for attempt in range(3):
                try:
                    api(body)
                    return
                except Exception:
                    if attempt < 2:
                        time.sleep(10)
            print("diagnostic completion report failed; inspect dashboard timeout", flush=True)
        except Exception as error:
            print("diagnostic failed:", type(error).__name__, flush=True)
    last_report, active = 0, None
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        while True:
            try:
                if time.monotonic() - last_report >= 60:
                    api({"snapshot": collect(remote)})
                    last_report = time.monotonic()
                if active is None or active.done():
                    for request in api().get("requests", []):
                        active = executor.submit(perform, request)
            except Exception as error:
                # Never log URLs, keys, rclone output, SSIDs, file contents or credentials.
                print("health request failed:", type(error).__name__, flush=True)
            time.sleep(10)


if __name__ == "__main__":
    main()