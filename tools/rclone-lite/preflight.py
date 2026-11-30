#!/usr/bin/env python3
"""Read system metadata only. Does not list or open captured/USB files or tokens."""

import json
from pathlib import Path
import shutil
import subprocess


def command(arguments):
    try:
        completed = subprocess.run(arguments, capture_output=True, text=True, timeout=10)
        return completed.stdout.strip() if completed.returncode == 0 else "unavailable"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def inspect():
    model_file = Path("/proc/device-tree/model")
    model = model_file.read_text().rstrip("\x00\n") if model_file.exists() else "not a detected Raspberry Pi"
    architecture = command(["dpkg", "--print-architecture"])
    free = shutil.disk_usage("/var").free
    memory = Path("/proc/meminfo").read_text().splitlines()
    available_kib = next((int(line.split()[1]) for line in memory if line.startswith("MemAvailable:")), None)
    rclone_version = command(["rclone", "version"]).splitlines()
    result = {
        "hardware_model": model,
        "debian_architecture": architecture,
        "supported_target": "Raspberry Pi Zero 2 W" in model and architecture in ("arm64", "armhf"),
        "free_bytes_on_var": free,
        "available_ram_kib": available_kib,
        "system_rclone": rclone_version[0] if rclone_version else "unavailable",
        "lite_already_staged": Path("/opt/cloudstick-lite").exists(),
        "existing_catalog_present": Path("/var/cloudstick/state.db").is_file(),
        "existing_retained_root_present": Path("/var/cloudstick/versions").is_dir(),
        "services": {},
        "operation": "metadata_only_no_file_contents_no_provider_requests",
    }
    for service in ("cloudstick", "cloudstick-retained", "cloudstick-health", "cloudstick-remote"):
        result["services"][service] = command(["systemctl", "show", service + ".service",
                                              "--property=LoadState,ActiveState,UnitFileState"])
    return result


if __name__ == "__main__":
    print(json.dumps(inspect(), indent=2))
