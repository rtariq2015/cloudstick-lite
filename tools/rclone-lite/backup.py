#!/usr/bin/env python3
"""Bounded, fail-closed controller for one private Rclone GUI/RC daemon.

Only committed immutable files belong in source_root. The exporter must hold
state_dir/export.lock while publishing and must never change/delete old files.
The separately opted-in normal_layout phase alone may reconcile managed Files.
No direct provider HTTP, shell commands, or credentials in status.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid

# The optional phase imports this controller's errors/helpers, also for CLI runs.
if __name__ == "__main__":
    sys.modules.setdefault("backup", sys.modules[__name__])

API_URL = "http://127.0.0.1:5572"
DEFAULT_SOURCE = "/var/lib/cloudstick-lite/published"
DEFAULT_STATE = "/var/lib/cloudstick-lite/control"
DESTINATION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*:CloudStick-Lite\Z")


class SafeError(Exception):
    """Only fixed machine-readable codes may reach status or the terminal."""


class RCError(SafeError):
    def __init__(self, code="api_unavailable", http_status=None):
        super().__init__(code)
        self.http_status = http_status


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=True, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path, default=None):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default
    except (OSError, ValueError, TypeError) as exc:
        raise SafeError("state_unreadable") from exc


def load_config(path):
    try:
        info = path.lstat()
        # Root:service 0640 or service-owned 0600. Never public or writable by group.
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o027:
            raise SafeError("config_permissions")
        with path.open(encoding="utf-8") as stream:
            config = json.load(stream)
    except SafeError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise SafeError("config_unreadable") from exc
    return validate_config(config)


def validate_config(config):
    if not isinstance(config, dict) or type(config.get("enabled", False)) is not bool:
        raise SafeError("config_invalid")
    config = dict(config)
    config.setdefault("enabled", False)
    config.setdefault("api_url", API_URL)
    config.setdefault("source_root", DEFAULT_SOURCE)
    config.setdefault("state_dir", DEFAULT_STATE)
    if not isinstance(config["state_dir"], str):
        raise SafeError("config_invalid_path")
    if "export_lock" not in config:
        config["export_lock"] = str(Path(config["state_dir"]) / "export.lock")
    config.setdefault("destination", "")
    config.setdefault("user", "")
    config.setdefault("password", "")
    config.setdefault("allow_memory_destination_for_tests", False)
    if type(config["allow_memory_destination_for_tests"]) is not bool:
        raise SafeError("config_invalid")
    if config["api_url"] != API_URL:
        raise SafeError("api_must_be_fixed_loopback")
    for key in ("source_root", "state_dir", "export_lock"):
        value = config[key]
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise SafeError("config_invalid_path")
        if Path(value) != Path(os.path.abspath(value)) or "\x00" in value:
            raise SafeError("config_invalid_path")
    if not all(isinstance(config[key], str) for key in ("user", "password")):
        raise SafeError("config_invalid")
    if config["enabled"]:
        if not isinstance(config["destination"], str) or not DESTINATION.fullmatch(config["destination"]):
            raise SafeError("destination_must_be_named_remote")
        if not all(isinstance(config[key], str) and config[key] for key in ("user", "password")):
            raise SafeError("credentials_required")
    source, state = Path(config["source_root"]), Path(config["state_dir"])
    if source == state or source in state.parents or state in source.parents:
        raise SafeError("source_and_state_must_be_separate")
    if "normal_layout" in config:
        from normal_layout import configuration
        configuration(config)
    return config


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RCError("api_redirect_refused")


class RCClient:
    def __init__(self, config):
        self.url = API_URL
        if not config.get("user") or not config.get("password"):
            raise SafeError("credentials_required")
        token = (config["user"] + ":" + config["password"]).encode()
        self.authorization = "Basic " + base64.b64encode(token).decode("ascii")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def call(self, endpoint, parameters, timeout):
        request = urllib.request.Request(
            self.url + "/" + endpoint,
            data=json.dumps(parameters).encode(),
            headers={"Authorization": self.authorization, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=max(0.05, timeout)) as response:
                body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise RCError("api_response_invalid")
            result = json.loads(body)
            if not isinstance(result, dict):
                raise RCError("api_response_invalid")
            return result
        except urllib.error.HTTPError as exc:
            status = exc.code
            # v1.76 reports an expired/missing job as HTTP 500. Normalize only
            # this exact fixed error; never emit/persist an API error body.
            if endpoint == "job/status" and status == 500:
                try:
                    body = exc.read(16385)
                    if len(body) <= 16384 and json.loads(body).get("error") == "job not found":
                        status = 404
                except (OSError, ValueError, AttributeError):
                    pass
            raise RCError("api_http_error", status) from None
        except (OSError, ValueError, urllib.error.URLError) as exc:
            raise RCError("api_unavailable") from None


def file_fingerprint(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise SafeError("source_contains_nonregular_file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def destination_fingerprint(remote_config, allow_memory=False, execute_id=None):
    """Hash target identity without retaining its raw credential-bearing config.

    Only file-defined ordinary Drive OAuth is qualified. The managed daemon's
    launcher strips backend environment overrides; config/get cannot enumerate
    arbitrary environment-only/inherited settings. Memory is synthetic-only.
    """
    if not isinstance(remote_config, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in remote_config.items()):
        raise SafeError("destination_identity_unavailable")
    canonical = dict(remote_config)
    backend = canonical.get("type")
    if backend == "drive":
        if any(canonical.get(key) for key in ("service_account_file", "service_account_credentials",
                                               "remote", "inherit", "config")):
            raise SafeError("destination_identity_unsupported")
        if canonical.get("env_auth", "").lower() not in ("", "false", "0"):
            raise SafeError("destination_identity_unsupported")
        try:
            token = json.loads(canonical.get("token", ""))
        except (TypeError, ValueError):
            raise SafeError("destination_identity_unavailable") from None
        if not isinstance(token, dict) or not isinstance(token.get("refresh_token"), str) or not token["refresh_token"].strip():
            raise SafeError("destination_identity_unavailable")
        canonical["token"] = {key: value for key, value in token.items()
                              if key not in ("access_token", "expiry", "id_token")}
    elif backend == "memory" and allow_memory and execute_id:
        # In-memory data disappears with its daemon even when its config is identical.
        canonical["test_daemon_identity"] = execute_id
    else:
        raise SafeError("destination_identity_unsupported")
    try:
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError):
        raise SafeError("destination_identity_unavailable") from None
    return hashlib.sha256(encoded).hexdigest()


class Controller:
    def __init__(self, config, client=None, deadline=45, clock=time.monotonic,
                 sleep=time.sleep, reload_config=None):
        self.config = validate_config(config)
        self.state = Path(self.config["state_dir"])
        self.source = Path(self.config["source_root"])
        self.client = client
        self.clock, self.sleep = clock, sleep
        self.ends = clock() + max(1, min(float(deadline), 50))
        self.reload_config = reload_config
        self.active = None
        self.status = None
        self.destination_identity = None
        self.process_identity = None

    def remaining(self):
        return self.ends - self.clock()

    def call(self, endpoint, parameters):
        if self.remaining() <= 0:
            raise RCError("deadline_reached")
        if self.client is None:
            self.client = RCClient(self.config)
        return self.client.call(endpoint, parameters, min(5, self.remaining()))

    def save_active(self):
        atomic_json(self.state / "in-flight.json", self.active)

    def report(self, outcome, reason=None, counters=None):
        value = {"outcome": outcome, "updated_at": utc_now()}
        if self.active:
            for key in ("attempt", "started_at", "job_id", "phase", "files", "bytes"):
                if key in self.active:
                    value[key] = self.active[key]
        if reason:
            value["reason"] = reason
        if counters:
            value["counters"] = counters
        atomic_json(self.state / "last-status.json", value)
        fd = os.open(self.state / "history.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(value, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.status = value
        return value

    def blocked(self, reason):
        self.active["phase"] = "blocked"
        self.active["blocked_reason"] = reason
        self.save_active()
        return self.report("blocked", reason)

    def finish(self, outcome, reason=None, counters=None):
        result = self.report(outcome, reason, counters)
        atomic_json(self.state / "attempts" / (self.active["attempt"] + ".json"), self.active)
        self.active = None
        self.save_active()
        return result

    def snapshot(self):
        with Path(self.config["export_lock"]).open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SafeError("export_busy") from exc
            return self._snapshot_locked()

    def _snapshot_locked(self):
        """Internal only: caller holds the existing exclusive export lock."""
        if not self.source.is_dir() or self.source.resolve() != self.source:
            raise SafeError("source_unavailable_or_symlink")
        _, verified = self.verified_index()
        snapshot = {}
        seen = set()
        def traversal_error(error):
            raise SafeError("source_traversal_failed") from None

        for directory, dirs, files in os.walk(self.source, followlinks=False, onerror=traversal_error):
            for name in dirs:
                if (Path(directory) / name).is_symlink():
                    raise SafeError("source_contains_symlink")
            for name in files:
                if self.remaining() <= 0:
                    raise SafeError("snapshot_deadline_reached")
                path = Path(directory) / name
                relative = path.relative_to(self.source).as_posix()
                if "\n" in relative or "\r" in relative or "\x00" in relative:
                    raise SafeError("source_name_not_supported")
                fingerprint = file_fingerprint(path)
                seen.add(relative)
                if relative in verified and verified[relative] != fingerprint:
                    raise SafeError("immutable_source_changed")
                if relative not in verified:
                    snapshot[relative] = fingerprint
        if set(verified) - seen:
            raise SafeError("immutable_source_changed")
        return snapshot

    def verified_index(self):
        indexes = read_json(self.state / "verified.json", {})
        if not isinstance(indexes, dict):
            raise SafeError("state_unreadable")
        if not self.destination_identity:
            raise SafeError("destination_identity_unavailable")
        key = hashlib.sha256((str(self.source) + "\0" + self.config["destination"] + "\0" +
                              self.destination_identity).encode()).hexdigest()
        index = indexes.setdefault(key, {})
        if not isinstance(index, dict):
            raise SafeError("state_unreadable")
        return indexes, index

    def validate_snapshot(self):
        if self.source.resolve() != self.source:
            raise SafeError("immutable_source_changed")
        for relative, fingerprint in self.active["snapshot"].items():
            if self.remaining() <= 0:
                return False
            path = self.source / relative
            if path.resolve() != path or file_fingerprint(path) != fingerprint:
                raise SafeError("immutable_source_changed")
        return True

    def daemon_identity(self):
        result = self.call("job/list", {})
        identity = result.get("executeId")
        if not isinstance(identity, str) or not identity:
            raise RCError("api_identity_missing")
        self.process_identity = identity
        return identity

    def current_destination_identity(self):
        remote_config = self.call("config/get", {"name": self.config["destination"].split(":", 1)[0]})
        return destination_fingerprint(remote_config,
                                       self.config["allow_memory_destination_for_tests"],
                                       self.process_identity)

    def ensure_destination_identity(self):
        identity = self.current_destination_identity()
        if not self.active.get("destination_identity"):
            raise SafeError("destination_identity_untracked")
        if identity != self.active["destination_identity"]:
            raise SafeError("destination_identity_changed")
        self.destination_identity = identity

    def start_attempt(self):
        # These read-only checks occur only while enabled.
        identity = self.daemon_identity()
        remote = self.config["destination"].split(":", 1)[0] + ":"
        remotes = self.call("config/listremotes", {}).get("remotes", [])
        if remote not in remotes and remote[:-1] not in remotes:
            raise SafeError("destination_remote_missing")
        info = self.call("operations/fsinfo", {"fs": self.config["destination"]})
        if info.get("Features", {}).get("IsLocal") is not False:
            raise SafeError("destination_must_be_nonlocal")
        self.destination_identity = self.current_destination_identity()
        if self.config.get("normal_layout", {}).get("enabled", False):
            from normal_layout import Layout
            Layout(self).check_binding()
        snapshot = self.snapshot()
        if not snapshot:
            if self.current_destination_identity() != self.destination_identity:
                raise SafeError("destination_identity_changed")
            if self.config.get("normal_layout", {}).get("enabled", False):
                from normal_layout import Layout
                return Layout(self).start()
            return self.report("up_to_date")
        attempt = uuid.uuid4().hex
        manifest = self.state / "attempts" / (attempt + ".files")
        fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("".join(name + "\n" for name in sorted(snapshot)))
            stream.flush()
            os.fsync(stream.fileno())
        self.active = {"attempt": attempt, "started_at": utc_now(), "execute_id": identity,
                       "source_root": str(self.source), "destination": self.config["destination"],
                       "destination_identity": self.destination_identity,
                       "snapshot": snapshot, "files": len(snapshot),
                       "bytes": sum(value[2] for value in snapshot.values()),
                       "phase": "copy_submitting", "job_id": None}
        self.save_active()
        return self.submit("copy")

    def submit(self, phase):
        self.ensure_destination_identity()
        if self.config.get("normal_layout", {}).get("enabled", False):
            from normal_layout import Layout
            Layout(self).check_binding()
        if phase == "copy" and self.reload_config:
            fresh = validate_config(self.reload_config())
            if not fresh["enabled"]:
                self.config = fresh
                return self.finish("off", "disabled_before_submission")
            if (any(fresh[key] != self.config[key] for key in (
                    "source_root", "destination", "state_dir", "allow_memory_destination_for_tests"))
                    or fresh.get("normal_layout") != self.config.get("normal_layout")):
                return self.blocked("configuration_changed")
        self.active["phase"] = phase + "_submitting"
        self.active["job_id"] = None
        self.save_active()  # A crash/timeout after this point must never cause blind resubmission.
        parameters = {
            "srcFs": self.active["source_root"], "dstFs": self.active["destination"],
            "_async": True, "_group": "cloudstick/" + self.active["attempt"],
            "_filter": {"FilesFromRaw": [str(self.state / "attempts" / (self.active["attempt"] + ".files"))]},
            "_config": {"Immutable": True, "Transfers": 1, "Checkers": 2,
                        "BufferSize": "1M", "MultiThreadStreams": 0, "SizeOnly": False},
        }
        endpoint = "sync/copy"
        if phase == "verify":
            endpoint = "operations/check"
            parameters.update(download=True, oneWay=True, combined=False, missingOnSrc=False,
                              missingOnDst=False, match=False, differ=False, error=False)
        try:
            result = self.call(endpoint, parameters)
        except RCError as exc:
            if phase == "verify" and exc.http_status == 404:
                return self.finish("copied_unverified", "verification_api_unsupported")
            return self.blocked("submission_outcome_unknown")
        job = result.get("jobid")
        if type(job) is not int or job < 0 or result.get("executeId") != self.active["execute_id"]:
            return self.blocked("submission_identity_unknown")
        self.active.update(phase=phase, job_id=job)
        self.save_active()
        return None

    def cancel_off(self):
        if not self.active:
            return self.report("off")
        if self.active.get("normal_layout") and self.active["phase"] == "normal_preparing":
            return self.finish("off", "disabled_before_submission")
        try:
            identity = self.daemon_identity()
            if identity != self.active["execute_id"]:
                return self.blocked("off_daemon_changed_reconcile_required")
            if type(self.active.get("job_id")) is not int:
                return self.blocked("off_unknown_job_reconcile_required")
            job = self.call("job/status", {"jobid": self.active["job_id"]})
            if job.get("executeId") != identity:
                return self.blocked("off_job_identity_unknown")
            if not job.get("finished", False):
                self.call("job/stop", {"jobid": self.active["job_id"]})
                self.active["phase"] = "stopping"
                self.save_active()
                return self.report("off_stop_requested")
            if self.active.get("normal_layout") and self.active["phase"] != "normal_precheck":
                return self.blocked("normal_off_reconcile_required")
            return self.finish("off", "previous_job_stopped_or_finished")
        except RCError:
            return self.report("off_stop_unconfirmed", "local_api_unavailable")

    def poll(self):
        if self.active.get("normal_layout"):
            from normal_layout import Layout
            return Layout(self).poll()
        while self.remaining() > 0:
            if self.reload_config:
                fresh = self.reload_config()
                if not fresh["enabled"]:
                    self.config = fresh
                    return self.cancel_off()
                if (any(fresh[key] != self.config[key] for key in ("source_root", "destination", "state_dir",
                                                                 "allow_memory_destination_for_tests"))
                        or fresh.get("normal_layout") != self.config.get("normal_layout")):
                    return self.blocked("configuration_changed")
            try:
                self.ensure_destination_identity()
            except RCError:
                return self.report("running", "local_api_temporarily_unavailable")
            try:
                job = self.call("job/status", {"jobid": self.active["job_id"]})
            except RCError as exc:
                if exc.http_status == 404:
                    return self.blocked("job_lost_reconcile_required")
                return self.report("running", "local_api_temporarily_unavailable")
            if job.get("executeId") != self.active["execute_id"]:
                return self.blocked("daemon_changed_reconcile_required")
            if job.get("finished") is True:
                try:
                    self.ensure_destination_identity()
                except RCError:
                    return self.report("running", "local_api_temporarily_unavailable")
                if job.get("success") is not True:
                    return self.finish("copy_failed" if self.active["phase"] == "copy" else "verification_failed")
                if not self.validate_snapshot():
                    return self.report("running", "continued_on_next_timer")
                if self.active["phase"] == "copy":
                    result = self.submit("verify")
                    if result:
                        return result
                    continue
                if self.active["phase"] != "verify" or job.get("output", {}).get("success") is not True:
                    return self.finish("verification_failed", "verification_not_confirmed")
                indexes, verified = self.verified_index()
                verified.update(self.active["snapshot"])
                atomic_json(self.state / "verified.json", indexes)
                return self.finish("verified", counters={"verified_files": self.active["files"],
                                                          "verified_bytes": self.active["bytes"]})
            if job.get("finished") is not False:
                return self.blocked("job_response_invalid")
            self.sleep(min(1, max(0, self.remaining())))
        return self.report("running", "continued_on_next_timer")

    def run(self, reconcile=False):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state.resolve() != self.state or self.state.stat().st_mode & 0o077:
            raise SafeError("state_permissions")
        (self.state / "attempts").mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.state / "controller.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"outcome": "controller_already_running"}
            self.active = read_json(self.state / "in-flight.json")
            try:
                if reconcile and self.active:
                    if self.active.get("normal_layout"):
                        return self.blocked("normal_reconcile_requires_review")
                    if self.daemon_identity() == self.active["execute_id"]:
                        return self.report("blocked", "reconcile_requires_daemon_restart")
                    return self.finish("reconciled", "previous_daemon_no_longer_running")
                if not self.config["enabled"]:
                    return self.cancel_off()
                if self.active:
                    if (self.active["phase"] in ("blocked", "stopping", "normal_preparing")
                            or self.active["phase"].endswith("_submitting")):
                        return self.report("blocked", "reconcile_required")
                    if self.active["source_root"] != str(self.source) or self.active["destination"] != self.config["destination"]:
                        return self.blocked("configuration_changed")
                    if self.daemon_identity() != self.active["execute_id"]:
                        return self.blocked("daemon_changed_reconcile_required")
                    self.ensure_destination_identity()
                else:
                    result = self.start_attempt()
                    if result:
                        return result
                return self.poll()
            except RCError:
                if self.active and self.active.get("phase") in ("copy", "verify", "normal_precheck", "normal_copy", "normal_verify", "normal_history_verify"):
                    return self.report("running", "local_api_temporarily_unavailable")
                if self.active:
                    return self.blocked("local_api_unavailable")
                return self.report("blocked", "local_api_unavailable")
            except (SafeError, OSError) as exc:
                reason = str(exc) if isinstance(exc, SafeError) else "local_io_error"
                if self.active:
                    return self.blocked(reason)
                return self.report("blocked", reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/etc/cloudstick-lite/controller.json"))
    parser.add_argument("--deadline", type=float, default=45)
    parser.add_argument("--reconcile-after-daemon-restart", action="store_true",
                        help="Clear tracked work only after proving the old daemon identity is gone")
    args = parser.parse_args()
    try:
        from reader_view import check_reader
        config = load_config(args.config)
        try:
            check_reader("cloudstick-lite-backup.service", config["source_root"])
        except ValueError:
            raise SafeError("reader_view_unavailable") from None
        result = Controller(config, deadline=args.deadline,
                            reload_config=lambda: load_config(args.config)).run(args.reconcile_after_daemon_restart)
    except (SafeError, OSError) as exc:
        result = {"outcome": "blocked", "reason": str(exc) if isinstance(exc, SafeError) else "local_io_error"}
    print(json.dumps(result, sort_keys=True))
    return 1 if result["outcome"] in ("blocked", "copy_failed", "verification_failed", "off_stop_unconfirmed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
