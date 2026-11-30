"""Synthetic controller tests: no Pi, cloud, credentials, or real user files."""

import copy
import fcntl
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("lite_backup", Path(__file__).with_name("backup.py"))
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


class FakeClock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeRC:
    def __init__(self):
        self.calls = []
        self.identity = "daemon-one"
        self.jobs = {}
        self.next_id = 1
        self.running = False
        self.is_local = False
        self.fail_copy_submit = False
        self.unsupported_check = False
        self.check_success = True
        self.on_copy_complete = None
        self.remote_config = {"type": "drive", "client_id": "synthetic-client",
                              "root_folder_id": "synthetic-root",
                              "token": json.dumps({"access_token": "synthetic-access",
                                                   "refresh_token": "synthetic-account-one",
                                                   "expiry": "2026-11-27T01:00:00Z"})}

    def call(self, endpoint, parameters, timeout):
        self.calls.append((endpoint, copy.deepcopy(parameters)))
        if endpoint == "job/list":
            return {"executeId": self.identity, "jobids": list(self.jobs)}
        if endpoint == "config/listremotes":
            return {"remotes": ["drive:", "other:"]}
        if endpoint == "config/get":
            if parameters["name"] not in ("drive", "other"):
                return {}
            return copy.deepcopy(self.remote_config)
        if endpoint == "operations/fsinfo":
            return {"Features": {"IsLocal": self.is_local}}
        if endpoint in ("sync/copy", "operations/check"):
            if endpoint == "sync/copy" and self.fail_copy_submit:
                raise backup.RCError("api_unavailable")
            if endpoint == "operations/check" and self.unsupported_check:
                raise backup.RCError("api_http_error", 404)
            job_id = self.next_id
            self.next_id += 1
            self.jobs[job_id] = endpoint
            return {"jobid": job_id, "executeId": self.identity}
        if endpoint == "job/status":
            if parameters["jobid"] not in self.jobs:
                raise backup.RCError("api_http_error", 404)
            operation = self.jobs[parameters["jobid"]]
            if operation == "sync/copy" and not self.running and self.on_copy_complete:
                self.on_copy_complete()
                self.on_copy_complete = None
            return {"executeId": self.identity, "finished": not self.running,
                    "success": True, "output": {"success": self.check_success},
                    "error": "sensitive/path and sensitive-token must never reach status"}
        if endpoint == "job/stop":
            self.running = False
            return {}
        raise AssertionError("Unexpected endpoint: " + endpoint)

    def count(self, endpoint):
        return sum(name == endpoint for name, _ in self.calls)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "published"
        self.source.mkdir()
        self.state = self.root / "control"
        self.state.mkdir(mode=0o700)
        self.file = self.source / "synthetic.txt"
        self.file.write_bytes(b"synthetic bytes only")
        self.config = {"enabled": True, "destination": "drive:CloudStick-Lite",
                       "api_url": backup.API_URL, "user": "test-user", "password": "test-secret",
                       "allow_memory_destination_for_tests": False,
                       "source_root": str(self.source), "state_dir": str(self.state)}
        self.rc = FakeRC()

    def run_controller(self, **kwargs):
        clock = FakeClock()
        controller = backup.Controller(self.config, self.rc, deadline=2,
                                       clock=clock, sleep=clock.sleep, **kwargs)
        return controller.run()

    def active(self):
        return json.loads((self.state / "in-flight.json").read_text())

    def test_invalid_config_types_are_fixed_errors_even_off(self):
        for key, value in (("state_dir", None), ("state_dir", 3),
                           ("user", None), ("password", 123)):
            with self.subTest(key=key, value=value), self.assertRaises(backup.SafeError):
                backup.validate_config(dict(self.config, enabled=False, export_lock="/tmp/lock", **{key: value}))

    def test_snapshot_traversal_failure_never_reports_current(self):
        def failed_walk(*args, **kwargs):
            kwargs["onerror"](PermissionError("private path"))
            return iter(())
        with patch.object(backup.os, "walk", side_effect=failed_walk):
            result = self.run_controller()
        self.assertEqual(result["reason"], "source_traversal_failed")
        self.assertEqual(self.rc.count("sync/copy"), 0)

    def test_off_before_submission_leaves_no_unknown_active_job(self):
        result = self.run_controller(reload_config=lambda: dict(self.config, enabled=False))
        self.assertEqual(result["outcome"], "off")
        self.assertEqual(self.rc.count("sync/copy"), 0)
        self.assertIsNone(self.active())

    def test_transient_identity_failure_on_resume_keeps_job_and_then_finishes(self):
        self.rc.running = True
        self.run_controller()
        original = self.active()
        call = self.rc.call
        def failing_identity(endpoint, parameters, timeout):
            if endpoint == "config/get":
                raise backup.RCError("deadline_reached")
            return call(endpoint, parameters, timeout)
        with patch.object(self.rc, "call", side_effect=failing_identity):
            self.assertEqual(self.run_controller()["outcome"], "running")
        self.assertEqual(self.active(), original)
        self.rc.running = False
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_transient_identity_failure_after_job_completion_preserves_phase(self):
        self.rc.running = True
        self.run_controller()
        original = self.active()
        self.rc.running = False
        call = self.rc.call
        status_read = False
        def failing_after_status(endpoint, parameters, timeout):
            nonlocal status_read
            if endpoint == "config/get" and status_read:
                raise backup.RCError("api_unavailable")
            result = call(endpoint, parameters, timeout)
            if endpoint == "job/status":
                status_read = True
            return result
        with patch.object(self.rc, "call", side_effect=failing_after_status):
            self.assertEqual(self.run_controller()["outcome"], "running")
        self.assertEqual(self.active(), original)
        self.assertEqual(self.run_controller()["outcome"], "verified")

    def test_off_never_contacts_even_local_api_without_active_job(self):
        self.config["enabled"] = False
        self.config["destination"] = ""
        self.config["password"] = ""
        self.assertEqual(self.run_controller()["outcome"], "off")
        self.assertEqual(self.rc.calls, [])

    def test_copy_and_download_verification_use_same_process_and_manifest(self):
        result = self.run_controller()
        self.assertEqual(result["outcome"], "verified")
        self.assertEqual(result["counters"], {"verified_files": 1, "verified_bytes": self.file.stat().st_size})
        copy_call = next(params for endpoint, params in self.rc.calls if endpoint == "sync/copy")
        check_call = next(params for endpoint, params in self.rc.calls if endpoint == "operations/check")
        self.assertEqual(copy_call["_filter"], check_call["_filter"])
        self.assertTrue(check_call["download"])
        self.assertTrue(check_call["oneWay"])
        self.assertTrue(copy_call["_config"]["Immutable"])
        self.assertIsNone(self.active())
        self.assertEqual(self.run_controller()["outcome"], "up_to_date")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_new_export_during_copy_does_not_widen_verification(self):
        self.rc.on_copy_complete = lambda: (self.source / "later.txt").write_bytes(b"later")
        self.assertEqual(self.run_controller()["outcome"], "verified")
        first_check = next(params for endpoint, params in self.rc.calls if endpoint == "operations/check")
        manifest = Path(first_check["_filter"]["FilesFromRaw"][0]).read_text()
        self.assertNotIn("later.txt", manifest)
        self.assertEqual(self.run_controller()["counters"]["verified_files"], 1)
        self.assertEqual(self.rc.count("sync/copy"), 2)

    def test_deadline_persists_job_and_next_tick_resumes_without_second_copy(self):
        self.rc.running = True
        self.assertEqual(self.run_controller()["outcome"], "running")
        self.assertEqual(self.active()["job_id"], 1)
        self.rc.running = False
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_expired_job_blocks_all_resubmission(self):
        self.rc.running = True
        self.run_controller()
        self.rc.jobs.clear()
        self.assertEqual(self.run_controller()["reason"], "job_lost_reconcile_required")
        self.assertEqual(self.run_controller()["outcome"], "blocked")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_actual_rc_missing_job_500_is_normalized_only_for_exact_error(self):
        client = backup.RCClient(self.config)
        cases = [("job/status", "job not found", 404),
                 ("job/status", "backend sensitive-token failed", 500),
                 ("sync/copy", "job not found", 500)]
        for endpoint, error_text, expected in cases:
            class RejectRequest:
                def open(self, request, timeout):
                    raise urllib.error.HTTPError(request.full_url, 500, "error", {},
                                                 io.BytesIO(json.dumps({"error": error_text}).encode()))
            client.opener = RejectRequest()
            with self.assertRaises(backup.RCError) as caught:
                client.call(endpoint, {"jobid": 999999}, 1)
            self.assertEqual(caught.exception.http_status, expected)
            self.assertEqual(str(caught.exception), "api_http_error")

    def test_uncertain_submission_is_never_retried_blindly(self):
        self.rc.fail_copy_submit = True
        self.assertEqual(self.run_controller()["reason"], "submission_outcome_unknown")
        self.rc.fail_copy_submit = False
        self.assertEqual(self.run_controller()["outcome"], "blocked")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_daemon_restart_requires_explicit_reconcile(self):
        self.rc.running = True
        self.run_controller()
        self.rc.identity = "daemon-two"
        self.assertEqual(self.run_controller()["reason"], "daemon_changed_reconcile_required")
        clock = FakeClock()
        controller = backup.Controller(self.config, self.rc, clock=clock, sleep=clock.sleep)
        self.assertEqual(controller.run(reconcile=True)["outcome"], "reconciled")
        self.assertIsNone(self.active())

    def test_same_daemon_cannot_be_blindly_reconciled(self):
        self.rc.running = True
        self.run_controller()
        controller = backup.Controller(self.config, self.rc)
        self.assertEqual(controller.run(reconcile=True)["reason"], "reconcile_requires_daemon_restart")
        self.assertIsNotNone(self.active())

    def test_off_requests_only_local_stop_and_waits_for_terminal_status(self):
        self.rc.running = True
        self.run_controller()
        self.rc.calls.clear()
        self.config["enabled"] = False
        self.assertEqual(self.run_controller()["outcome"], "off_stop_requested")
        self.assertEqual({endpoint for endpoint, _ in self.rc.calls}, {"job/list", "job/status", "job/stop"})
        self.assertEqual(self.run_controller()["outcome"], "off")
        self.assertIsNone(self.active())

    def test_failed_byte_verification_never_marks_files_verified(self):
        self.rc.check_success = False
        self.assertEqual(self.run_controller()["outcome"], "verification_failed")
        self.assertFalse((self.state / "verified.json").exists())

    def test_unsupported_check_is_explicitly_unverified(self):
        self.rc.unsupported_check = True
        self.assertEqual(self.run_controller()["outcome"], "copied_unverified")
        self.assertFalse((self.state / "verified.json").exists())

    def test_named_local_remote_is_rejected(self):
        self.rc.is_local = True
        self.assertEqual(self.run_controller()["reason"], "destination_must_be_nonlocal")
        self.assertEqual(self.rc.count("sync/copy"), 0)

    def test_verified_index_is_specific_to_destination(self):
        self.run_controller()
        self.config["destination"] = "other:CloudStick-Lite"
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.assertEqual(self.rc.count("sync/copy"), 2)

    def test_same_name_new_oauth_account_starts_fresh_verified_index(self):
        self.assertEqual(self.run_controller()["outcome"], "verified")
        token = json.loads(self.rc.remote_config["token"])
        token["refresh_token"] = "synthetic-account-two"
        self.rc.remote_config["token"] = json.dumps(token)
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.assertEqual(self.rc.count("sync/copy"), 2)
        self.assertEqual(self.rc.count("operations/check"), 2)

    def test_access_token_expiry_and_id_token_refresh_keep_verified_index(self):
        self.run_controller()
        token = json.loads(self.rc.remote_config["token"])
        token.update(access_token="rotated-access", expiry="2026-11-28T01:00:00Z", id_token="rotated-id")
        self.rc.remote_config["token"] = json.dumps(token, indent=2, sort_keys=True)
        self.assertEqual(self.run_controller()["outcome"], "up_to_date")
        self.assertEqual(self.rc.count("sync/copy"), 1)

    def test_configuration_identity_change_in_flight_blocks_without_verifying(self):
        self.rc.running = True
        self.run_controller()
        self.rc.remote_config["root_folder_id"] = "different-synthetic-root"
        self.rc.running = False
        self.assertEqual(self.run_controller()["reason"], "destination_identity_changed")
        self.assertEqual(self.rc.count("sync/copy"), 1)
        self.assertEqual(self.rc.count("operations/check"), 0)
        self.assertFalse((self.state / "verified.json").exists())

    def test_configuration_change_at_completion_cannot_mark_new_account_verified(self):
        def change_account():
            token = json.loads(self.rc.remote_config["token"])
            token["refresh_token"] = "different-synthetic-account"
            self.rc.remote_config["token"] = json.dumps(token)
        self.rc.on_copy_complete = change_account
        self.assertEqual(self.run_controller()["reason"], "destination_identity_changed")
        self.assertEqual(self.rc.count("operations/check"), 0)
        self.assertFalse((self.state / "verified.json").exists())

    def test_only_qualified_oauth_drive_identity_is_accepted_by_default(self):
        for config in ({}, {"type": "alias", "remote": "drive:"}, {"type": "memory"},
                       {"type": "drive", "token": "{}"},
                       {**self.rc.remote_config, "service_account_file": "/private/account.json"},
                       {**self.rc.remote_config, "env_auth": "true"}):
            self.rc.remote_config = config
            self.assertEqual(self.run_controller()["outcome"], "blocked")
        self.assertEqual(self.rc.count("sync/copy"), 0)

    def test_memory_is_explicitly_test_only_and_reverified_after_daemon_restart(self):
        self.rc.remote_config = {"type": "memory"}
        self.config["allow_memory_destination_for_tests"] = True
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.rc.identity = "new-daemon-with-empty-memory"
        self.assertEqual(self.run_controller()["outcome"], "verified")
        self.assertEqual(self.rc.count("sync/copy"), 2)

    def test_destination_credentials_are_never_persisted_in_controller_state(self):
        self.rc.running = True
        self.run_controller()
        active = self.active()
        self.assertRegex(active["destination_identity"], r"^[0-9a-f]{64}$")
        for path in self.state.rglob("*"):
            if path.is_file():
                contents = path.read_text()
                for secret in ("synthetic-account-one", "synthetic-access", "synthetic-client"):
                    self.assertNotIn(secret, contents)

    def test_changed_or_deleted_immutable_source_blocks(self):
        self.run_controller()
        self.file.write_bytes(b"changed")
        self.assertEqual(self.run_controller()["reason"], "immutable_source_changed")
        self.file.unlink()
        self.assertEqual(self.run_controller()["reason"], "immutable_source_changed")

    def test_secret_and_paths_never_enter_status_or_history(self):
        self.run_controller()
        visible = (self.state / "last-status.json").read_text() + (self.state / "history.jsonl").read_text()
        for value in ("test-secret", "sensitive-token", "sensitive/path", str(self.source), self.file.name):
            self.assertNotIn(value, visible)

    def test_controller_lock_prevents_simultaneous_run(self):
        with (self.state / "controller.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.run_controller()["outcome"], "controller_already_running")
        self.assertEqual(self.rc.calls, [])

    def test_export_lock_never_blocks_past_controller_deadline(self):
        with (self.state / "export.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.run_controller()["reason"], "export_busy")
        self.assertEqual(self.rc.count("sync/copy"), 0)

    def test_unsafe_api_destination_and_source_symlinks_rejected(self):
        for destination in ("/tmp/cloud", ":local:/tmp", "drive:/", "drive:CloudStick-Lite/../other"):
            with self.assertRaises(backup.SafeError):
                backup.validate_config({**self.config, "destination": destination})
        with self.assertRaises(backup.SafeError):
            backup.validate_config({**self.config, "api_url": "http://example.com:5572"})
        (self.source / "unsafe").symlink_to(self.root)
        self.assertEqual(self.run_controller()["reason"], "source_contains_symlink")

    def test_off_switch_during_poll_cancels_tracked_job(self):
        self.rc.running = True
        self.run_controller()  # Already accepted copy; Off must stop, not resubmit.
        self.assertEqual(self.run_controller(reload_config=lambda: {**self.config, "enabled": False})["outcome"],
                         "off_stop_requested")
        self.assertEqual(self.rc.count("job/stop"), 1)


if __name__ == "__main__":
    unittest.main()
