"""Read-only Pi measurements. Never mount or modify the USB image or backup database."""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

VERSION = "health-1.0.0"


def command(args, timeout=15):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout + result.stderr
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""


def reading(status, explanation, action=""):
    return {"status": status, "at": int(time.time() * 1000), "explanation": explanation, "action": action}


def text(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def backup_state(path="/var/cloudstick/state.db"):
    # mode=ro means even a missing database is never created; each measurement gets its own connection.
    try:
        with sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=2) as db:
            capture = db.execute("select max(captured_at) from versions").fetchone()[0]
            failed = db.execute("select count(*) from versions where status='failed'").fetchone()[0]
            upload = db.execute("select max(at) from events where type='upload'").fetchone()[0]
            verified = db.execute("select max(at) from events where type='verify'").fetchone()[0]
        return {"capturedAt": int(capture * 1000) if capture is not None else None,
                "uploadedAt": int(upload * 1000) if upload is not None else None,
                "verifiedAt": int(verified * 1000) if verified is not None else None}, failed
    except (OSError, sqlite3.Error):
        return {"capturedAt": None, "uploadedAt": None, "verifiedAt": None}, None


def collect(remote):
    metrics = {key: None for key in ("cpuTempC", "memoryUsed", "memoryTotal", "storageFree", "storageTotal", "wifiDbm", "ipAddress", "uptimeSeconds")}
    checks = {}
    temp = text("/sys/class/thermal/thermal_zone0/temp").strip()
    if temp.isdigit():
        metrics["cpuTempC"] = int(temp) / 1000
    temp = metrics["cpuTempC"]
    checks["cpu"] = reading("unknown" if temp is None else "failed" if temp >= 85 else "warning" if temp >= 80 else "healthy",
                            "Temperature unavailable" if temp is None else f"CPU temperature {temp:.1f} C", "Check ventilation if temperature is high.")
    mem = {key: int(value) * 1024 for key, value in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", text("/proc/meminfo"), re.M)}
    if mem.get("MemTotal") and "MemAvailable" in mem:
        metrics["memoryTotal"] = mem["MemTotal"]
        metrics["memoryUsed"] = mem["MemTotal"] - mem["MemAvailable"]
        fraction = metrics["memoryUsed"] / metrics["memoryTotal"]
        checks["memory"] = reading("warning" if fraction >= .9 else "healthy", f"{fraction * 100:.1f}% memory in use", "Close unnecessary desktop applications if memory remains high.")
    else:
        checks["memory"] = reading("unknown", "Memory counters unavailable", "Check access to /proc/meminfo.")
    try:
        usage = shutil.disk_usage("/var/cloudstick")
        metrics["storageFree"], metrics["storageTotal"] = usage.free, usage.total
        fraction = usage.free / usage.total
        checks["storage"] = reading("failed" if fraction < .05 else "warning" if fraction < .1 else "healthy", f"{fraction * 100:.1f}% local space free", "Review storage with your administrator. Do not delete original backups automatically.")
    except OSError:
        checks["storage"] = reading("unknown", "Backup storage unavailable", "Confirm the existing installation path without changing the USB drive.")
    uptime = text("/proc/uptime").split()
    try:
        metrics["uptimeSeconds"] = float(uptime[0]) if uptime else None
    except ValueError:
        pass
    _, ssid = command(["iwgetid", "-r"])
    code, link = command(["iw", "dev", "wlan0", "link"])
    signal = re.search(r"signal:\s*(-?\d+(?:\.\d+)?)", link)
    if signal:
        metrics["wifiDbm"] = float(signal.group(1))
    associated = bool(ssid.strip()) or "Connected to" in link
    checks["wifi"] = reading("warning" if associated and metrics["wifiDbm"] is not None and metrics["wifiDbm"] < -75 else "healthy" if associated else "failed" if code == 0 and "Not connected" in link else "unknown",
                             "Wi-Fi association measured" if associated else "Wi-Fi association not confirmed", "Use the Pi desktop to reconnect or complete the hospital captive portal. This check does not change Wi-Fi.")
    _, addresses = command(["ip", "-j", "-4", "addr", "show", "dev", "wlan0"])
    try:
        metrics["ipAddress"] = next((a["local"] for iface in json.loads(addresses) for a in iface.get("addr_info", []) if a.get("scope") == "global"), None)
    except (ValueError, KeyError, TypeError):
        pass
    try:
        with urllib.request.urlopen("https://www.gstatic.com/generate_204", timeout=10) as response:
            # A redirect or captive-portal HTML is not Internet success.
            ok = response.status == 204 and response.url == "https://www.gstatic.com/generate_204"
        checks["internet"] = reading("healthy" if ok else "failed", "HTTPS internet check succeeded" if ok else "Internet check intercepted or did not return the expected response", "Complete the captive portal in the Pi browser or ask hospital IT to allow this device.")
    except Exception:
        checks["internet"] = reading("failed", "HTTPS internet check could not reach the test endpoint", "Check the captive portal, DNS and firewall; a blocked test endpoint alone does not prove all internet access is down.")
    code, drive_output = command(["rclone", "lsf", "--max-depth", "1", "--dirs-only", remote], timeout=20)
    revoked = code != 0 and any(marker in drive_output.lower() for marker in ("invalid_grant", "token has been expired or revoked", "invalid authentication credentials"))
    checks["drive"] = reading("healthy" if code == 0 else "failed", "Configured cloud destination is accessible" if code == 0 else "Cloud provider reported expired, revoked or invalid authorization" if revoked else "Cloud access failed; authorization, destination or network may be responsible", "Reauthorize the configured cloud account on the Pi desktop; do not share tokens." if revoked else "Check internet first, then run sudo rclone lsd for your configured destination. Review authorization only if the provider reports an authorization error.")
    code, service = command(["systemctl", "is-active", "cloudstick"])
    checks["backupService"] = reading("healthy" if code == 0 and service.strip() == "active" else "failed" if service.strip() in ("inactive", "failed", "activating", "deactivating") else "unknown",
                                      "Backup service is running" if code == 0 and service.strip() == "active" else "Backup service not confirmed active", "Inspect sudo systemctl status cloudstick. Diagnostics never restart this service.")
    integrity, failed = backup_state()
    checks["backupQueue"] = reading("unknown" if failed is None else "failed" if failed else "healthy", "Backup queue unavailable" if failed is None else f"{failed} failed backup version(s)", "Inspect Upload queue and Drive connectivity. An empty queue does not prove today's QA was captured.")
    return {"agentVersion": VERSION, "backupAgentVersion": None, "capabilities": ["health", "diagnostics", "integrity_test"], "measuredAt": int(time.time() * 1000), "metrics": metrics, "checks": checks, "integrity": integrity}


def integrity_test(remote, run=command):
    """A unique synthetic object only. Never reads or modifies existing backups or USB files."""
    results = []
    target = remote.rstrip("/") + "/_cloudstick_diagnostics/synthetic_" + uuid.uuid4().hex + ".bin"
    with tempfile.TemporaryDirectory(prefix="cloudstick-health-") as directory:
        original, downloaded = Path(directory) / "synthetic.bin", Path(directory) / "downloaded.bin"
        payload = (b"CLOUDSTICK SYNTHETIC QA DIAGNOSTIC - NO PATIENT DATA\n" * 1400)[:65536]
        original.write_bytes(payload)
        code, _ = run(["rclone", "copyto", "--immutable", str(original), target], timeout=120)
        results.append({"name": "upload", **reading("healthy" if code == 0 else "failed", "Synthetic 64 KB test uploaded" if code == 0 else "Synthetic upload failed", "The unique test object is retained in the diagnostics folder.")})
        if code != 0:
            return results + [{"name": name, **reading("unknown", "Not run because the upload failed", "Check Drive and internet before retrying.")} for name in ("download", "checksum")]
        code, _ = run(["rclone", "copyto", target, str(downloaded)], timeout=120)
        available = code == 0 and downloaded.is_file()
        results.append({"name": "download", **reading("healthy" if available else "failed", "Independent download completed" if available else "Independent download failed", "A successful upload alone does not verify a round trip.")})
        if available:
            matches = hashlib.sha256(original.read_bytes()).digest() == hashlib.sha256(downloaded.read_bytes()).digest()
            results.append({"name": "checksum", **reading("healthy" if matches else "failed", "Original and downloaded SHA-256 match" if matches else "SHA-256 mismatch; test is NOT verified", "This synthetic test does not validate scanner USB capture safety.")})
        else:
            results.append({"name": "checksum", **reading("unknown", "Not run because the independent download failed", "No verified result can be claimed.")})
    return results