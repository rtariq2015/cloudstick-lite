"""Durable software update jobs, executed outside the polling helper's cgroup."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from installer import install, save_json, durable_mkdir, sync_path
from release import download_bundle

JOBS = Path("/var/cloudstick/updates")


def job_path(identifier, jobs=JOBS):
    if str(uuid.UUID(identifier)) != identifier:
        raise ValueError("Invalid update identifier")
    return Path(jobs) / identifier / "job.json"


def schedule(base, identifier, jobs=JOBS, run=subprocess.run):
    path = job_path(identifier, jobs)
    durable_mkdir(jobs)
    try:
        path.parent.mkdir(mode=0o700)
        sync_path(path.parent.parent, directory=True)
    except FileExistsError:
        if not path.exists():
            raise RuntimeError("An incomplete update job needs review")
        return
    save_json(path, {"id": identifier, "base": base, "status": "queued", "reported": False,
                     "createdAt": time.time(), "transaction": "update-" + identifier})
    try:
        run(["systemctl", "start", "--no-block", "cloudstick-update@" + identifier + ".service"],
            check=True, capture_output=True, timeout=30)
    except Exception:
        save_json(path, {"id": identifier, "base": base, "status": "failed", "reported": False,
                         "result": "Could not start the software updater"})
        raise


def completed(jobs=JOBS):
    results = []
    if not Path(jobs).exists():
        return results
    for path in Path(jobs).glob("*/job.json"):
        try:
            record = json.loads(path.read_text())
            if job_path(record["id"], jobs) != path:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        if record["status"] in ("complete", "failed") and not record.get("reported"):
            results.append({"id": record["id"], "ok": record["status"] == "complete",
                            "result": record["result"]})
    return results


def acknowledge(results, jobs=JOBS):
    for result in results:
        path = job_path(result["id"], jobs)
        if path.exists():
            record = json.loads(path.read_text())
            record["reported"] = True
            save_json(path, record)


def updater_active(identifier):
    try:
        result = subprocess.run(["systemctl", "show", "cloudstick-update@" + identifier + ".service",
                                 "--property=ActiveState", "--value"],
                                check=True, capture_output=True, text=True, timeout=15)
        state = result.stdout.strip()
        if state in ("active", "activating", "reloading", "deactivating"):
            return True
        return False if state in ("inactive", "failed") else None
    except (OSError, subprocess.SubprocessError):
        return None


def reconcile(jobs=JOBS, root=Path("/"), active=updater_active, now=None):
    """Surface interrupted jobs without replaying an uncertain update in the helper."""
    now = time.time() if now is None else now
    for path in Path(jobs).glob("*/job.json"):
        try:
            record = json.loads(path.read_text())
            identifier = record["id"]
            if job_path(identifier, jobs) != path or record["status"] not in ("queued", "running"):
                continue
            if now - record.get("createdAt", 0) < 30 or active(identifier) is not False:
                continue
            journal = Path(root) / "var/cloudstick/software-backups" / ("update-" + identifier) / "transaction.json"
            transaction = json.loads(journal.read_text()) if journal.exists() else {}
            if transaction.get("status") == "complete":
                record.update(status="complete", version=transaction["version"],
                              result="Installed CloudStick " + transaction["version"])
            elif transaction.get("status") == "rolled_back":
                record.update(status="failed", result="Interrupted update restored previous software.")
            elif not transaction or transaction.get("status") == "prepared":
                record.update(status="failed", result="Update interrupted before software changes. Run the installer again to retry.")
            else:
                record.update(status="failed", result="Update interrupted. Run the reviewed installer on the Pi to recover any unfinished software transaction.")
            save_json(path, record)
        except (OSError, ValueError, KeyError, TypeError):
            continue


def execute(identifier, jobs=JOBS, download=download_bundle, apply=install):
    path = job_path(identifier, jobs)
    record = json.loads(path.read_text())
    if record["status"] != "queued":
        return
    record["status"] = "running"
    save_json(path, record)
    try:
        source = download(record["base"], path.parent / "bundle")
        result = apply(source, transaction_id=identifier)
        record.update(status="complete", result="Installed CloudStick " + result["version"],
                      version=result["version"], backup=result["backup"])
    except Exception:
        record.update(status="failed", result="Software update did not complete. Review the local updater log and recovery guide.")
    save_json(path, record)


def main():
    if os.geteuid() != 0 or len(sys.argv) != 2:
        raise SystemExit("Updater requires root and one command UUID")
    execute(sys.argv[1])


if __name__ == "__main__":
    main()
