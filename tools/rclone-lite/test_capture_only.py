"""Execute the actual startup AST with stubs; never import the Pi service."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


class StopAfterCapture(BaseException):
    pass


class CaptureOnlyStartupTests(unittest.TestCase):
    def run_startup(self, environment):
        service = Path(__file__).resolve().parents[2] / "pi" / "cloudstick_service.py"
        parsed = ast.parse(service.read_text(encoding="utf-8"), filename=str(service))
        # Only the final worker-startup condition and existing capture loop run.
        # None of the module's configuration/database/USB initialization executes.
        startup = parsed.body[-2:]
        self.assertIsInstance(startup[0], ast.If)
        self.assertIsInstance(startup[1], ast.While)
        code = compile(ast.Module(body=startup, type_ignores=[]), str(service), "exec")
        threads, captures, sleeps = [], [], []

        def report_loop():
            raise AssertionError("Stub workers must not execute")

        def upload_loop():
            raise AssertionError("Stub workers must not execute")

        def thread(*, target, daemon):
            self.assertTrue(daemon)
            return SimpleNamespace(start=lambda: threads.append(target.__name__))

        def sleep(seconds):
            sleeps.append(seconds)
            raise StopAfterCapture()

        namespace = {
            "os": SimpleNamespace(environ=environment),
            "threading": SimpleNamespace(Thread=thread),
            "time": SimpleNamespace(sleep=sleep),
            "report_loop": report_loop,
            "upload_loop": upload_loop,
            "backup_iteration": lambda: captures.append("capture"),
            "POLL": 10,
        }
        with self.assertRaises(StopAfterCapture):
            exec(code, namespace)
        self.assertEqual(captures, ["capture"])
        self.assertEqual(sleeps, [10])
        return threads

    def test_capture_only_keeps_capture_and_starts_no_network_workers(self):
        self.assertEqual(self.run_startup({"CLOUDSTICK_CAPTURE_ONLY": "1"}), [])

    def test_absent_flag_preserves_both_network_workers_and_capture(self):
        self.assertEqual(self.run_startup({}), ["report_loop", "upload_loop"])

    def test_flag_requires_explicit_one_to_disable_workers(self):
        self.assertEqual(self.run_startup({"CLOUDSTICK_CAPTURE_ONLY": "0"}),
                         ["report_loop", "upload_loop"])


if __name__ == "__main__":
    unittest.main()
