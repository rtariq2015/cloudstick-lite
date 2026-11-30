#!/usr/bin/env python3
"""CloudStick remote command agent.
Polls the dashboard for queued commands every POLL seconds and runs them:
  sync_now        restart the backup service so it rescans and uploads immediately
  restart_service restart the backup service
  reboot          reboot the Pi (comes back on its own)
  shutdown        power off (someone must unplug/replug to turn it back on)
  update          download the latest CloudStick bundle from the dashboard and reinstall
Reports each result back. Uses the same device key as the backup service."""
import json
import re
import subprocess
import time
import urllib.request
from pathlib import Path

POLL = 10


def configuration(path="/etc/cloudstick/cloudstick.conf"):
    contents = Path(path).read_text()

    def value(key):
        matches = re.findall(r"^\s*" + re.escape(key) + r"\s*=\s*(.*?)\s*$", contents, re.M)
        return matches[-1].strip() if matches else ""

    url, key = value("dashboard_url"), value("device_key")
    if not url.startswith("https://") or not url.rstrip("/").endswith("/api/public/device/report"):
        raise ValueError("A valid HTTPS dashboard reporting URL is required")
    if not re.fullmatch(r"csk_[0-9a-f]{48}", key):
        raise ValueError("Existing device key is required")
    base = url.rstrip("/").removesuffix("/report")
    return base, key


def run(command):
    """Run one dashboard command. Returns (ok, result message)."""
    name = command["command"]
    try:
        if command.get('_desktop_batch_conflict'):
            return False, 'Desktop switching must be requested alone. No commands in this batch were run.'
        from desktop_mode import DesktopMode, paused
        if name == 'desktop_status':
            return True, json.dumps(DesktopMode().status())
        if name in ('desktop_enter', 'desktop_exit'):
            target = 'desktop' if name == 'desktop_enter' else 'cloudstick'
            return True, json.dumps(DesktopMode().transition(target,
                operator_confirmed_disconnected=command.get('disconnectedConfirmed') is True))
        if paused() and name in ('sync_now', 'restart_service', 'update', 'reboot', 'shutdown'):
            return False, 'Desktop maintenance is paused or needs recovery. Return to CloudStick first.'
        if name in ("sync_now", "restart_service"):
            subprocess.run(["systemctl", "restart", "cloudstick"], check=True, timeout=30)
            return True, "Backup service restarted"
        if name == "reboot":
            subprocess.Popen(["sh", "-c", "sleep 2; reboot"])
            return True, "Rebooting"
        if name == "shutdown":
            subprocess.Popen(["sh", "-c", "sleep 2; shutdown -h now"])
            return True, "Shutting down"
        if name == "update":
            return update(command.get("_base", ""), command.get("id", ""))
        return False, "Unknown command: " + name
    except Exception as error:
        return False, type(error).__name__ + ": " + str(error)[:300]


def update(base, identifier=""):
    """Accept an asynchronous update; report completion only after installation."""
    if not base:
        return False, "No download address"
    from update_agent import schedule
    schedule(base, identifier)
    return True, "Software update scheduled; waiting for installation result"


def deliver_results(api, results, acknowledge, sleep=time.sleep):
    for start in range(0, len(results), 50):
        batch = results[start:start + 50]
        for attempt in range(3):
            try:
                api("POST", {"results": batch})
                break
            except Exception:
                if attempt == 2:
                    raise
                sleep(10)
        # A local acknowledgement failure must not repeat a successful POST.
        acknowledge(batch)


def main():
    from update_agent import completed, acknowledge, reconcile
    base, key = configuration()

    def api(method, body=None):
        request = urllib.request.Request(
            base + "/commands",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read(32000))

    while True:
        try:
            reconcile()
            commands = api("GET").get("commands", [])
            conflict = len(commands) > 1 and any(c.get('command') in ('desktop_enter', 'desktop_exit') for c in commands)
            results = completed()
            for command in commands:
                command["_base"] = base
                command['_desktop_batch_conflict'] = conflict
                ok, result = run(command)
                if command["command"] != "update" or not ok:
                    results.append({"id": command["id"], "ok": ok, "result": result})
            if results:
                deliver_results(api, results, acknowledge)
        except Exception as error:
            print("poll failed:", type(error).__name__, flush=True)
        time.sleep(POLL)


if __name__ == "__main__":
    main()
