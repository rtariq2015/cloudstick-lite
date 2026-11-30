import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

from setup_desktop import LocalClient, SetupWindow, launch_window, open_link, set_browser_defaults, window_command
from setup_app import terminal_review
from setup_wizard import installation_check


class DesktopSetupTests(unittest.TestCase):
    def test_native_preferred_and_netsurf_never_sent_modern_web_app(self):
        which = lambda name: '/usr/bin/' + name
        self.assertIn('setup_desktop.py', window_command(8766, which, True)[1])
        self.assertEqual(window_command(8765, which, False), ['/usr/bin/chromium', '--app=http://127.0.0.1:8765'])
        only_netsurf = lambda name: '/usr/bin/netsurf-gtk' if name == 'netsurf-gtk' else None
        self.assertIsNone(window_command(8766, only_netsurf, False))
        self.assertEqual(window_command(8766, lambda n: '/usr/bin/firefox' if n == 'firefox' else None, False),
                         ['/usr/bin/firefox', '--new-window', 'http://127.0.0.1:8766'])

    def test_download_can_remain_private_when_native_window_is_unprivileged(self):
        process = Mock()
        import subprocess
        process.wait.side_effect = subprocess.TimeoutExpired('synthetic-window', .3)
        popen = Mock(return_value=process)
        account = SimpleNamespace(pw_name='desktop-user')
        with patch('setup_desktop.has_tk', return_value=True):
            launch_window(8766, account, {'HOME': '/home/desktop-user'}, popen)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3], ['sudo', '-u', 'desktop-user'])
        self.assertEqual(argv[-3:], ['-', '--port', '8766'])
        self.assertNotIn('--no-sandbox', argv)
        process.stdin.write.assert_called_once()
        self.assertIn(b'class LocalClient', process.stdin.write.call_args.args[0])
        process.stdin.close.assert_called_once()

    def test_fresh_netsurf_only_pi_bootstraps_native_component_after_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, content in {'proc/device-tree/model': 'Raspberry Pi Zero 2 W',
                                  'etc/os-release': 'ID=debian\n', 'boot/firmware/config.txt': '[all]\n'}.items():
                p = root / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(content)
            which = lambda n: None if n in ('chromium', 'chromium-browser', 'firefox', 'netsurf-gtk') else '/usr/bin/' + n
            report = installation_check(root, which, 10 * 1024**3, native=False)
            self.assertTrue(report['ready'])
            self.assertEqual(report['setupInterface'], 'terminal-review')
            self.assertEqual(report['missingPackages'], ['python3-tk', 'netsurf-gtk'])
            self.assertFalse(installation_check(root, which, 7 * 1024**3, native=False)['ready'])
            config = root / 'etc/cloudstick/cloudstick.conf'; config.parent.mkdir(); config.write_text('private identity')
            report = installation_check(root, which, 10 * 1024**3, graphical=False, native=False)
            self.assertTrue(report['ready']); self.assertEqual(report['missingPackages'], [])
            self.assertEqual(config.read_text(), 'private identity')

    def test_native_client_keeps_token_in_header_and_only_uses_fixed_local_routes(self):
        class Response(io.BytesIO):
            def geturl(self):
                return 'http://127.0.0.1:8766' + self.path
        seen = []
        def request(req, **kwargs):
            seen.append(req)
            response = Response(json.dumps({'sessionToken': 'synthetic-session', 'ok': True}).encode())
            response.path = req.selector
            return response
        client = LocalClient(8766, SimpleNamespace(open=request), token='')
        with self.assertRaises(ValueError): client.request('/api/install', {})
        client.token = 'synthetic-session'
        client.request()
        client.request('/api/install', {'approved': True})
        self.assertEqual(seen[1].get_header('X-cloudstick'), 'synthetic-session')
        self.assertEqual(seen[0].get_header('X-cloudstick'), 'synthetic-session')
        self.assertNotIn('synthetic-session', seen[1].full_url)
        self.assertEqual(json.loads(seen[1].data), {'approved': True})
        for route in ('https://evil.example', '//evil.example', '/api/reboot'):
            with self.assertRaises(ValueError): client.request(route, {})
        with self.assertRaises(ValueError): LocalClient(80)

    def test_confirmation_reserves_worker_slot_and_cancel_releases_it(self):
        import queue
        ui = SetupWindow.__new__(SetupWindow)
        ui.running = ui.confirming = False
        ui.status = Mock(); ui.root = Mock(); ui.results = queue.Queue(); ui.client = Mock()
        def confirm(*_):
            ui.work(lambda: self.fail('Polling stole the reserved action'))
            self.assertFalse(ui.running)
            return True
        dialogs = SimpleNamespace(askyesno=Mock(side_effect=confirm))
        with patch.dict('sys.modules', {'tkinter': SimpleNamespace(messagebox=dialogs)}):
            ui.action('/api/test', {}, 'Confirm')
        self.assertTrue(ui.results.get(timeout=3)[0])
        ui.client.request.assert_any_call('/api/test', {})
        ui.running = False; ui.client.reset_mock()
        dialogs.askyesno = Mock(return_value=False)
        with patch.dict('sys.modules', {'tkinter': SimpleNamespace(messagebox=dialogs)}):
            ui.action('/api/test', {}, 'Cancel')
        self.assertFalse(ui.confirming); ui.client.request.assert_not_called()

    def test_continue_checks_new_port_then_survives_lost_close_reply(self):
        import queue
        ui = SetupWindow.__new__(SetupWindow)
        ui.running = ui.confirming = False; ui.results = queue.Queue()
        ui.client = Mock(token='synthetic-access')
        old = ui.client; old.request.side_effect = OSError('lost reply')
        setup = Mock(); setup.request.return_value = {'paired': False}
        with patch('setup_desktop.LocalClient', return_value=setup) as factory:
            ui.continue_setup()
            self.assertEqual(ui.results.get(timeout=3), (True, {'paired': False}))
            factory.assert_called_once_with(8765, token='synthetic-access')
        setup.request.assert_called_once_with(timeout=5)
        old.request.assert_called_once_with('/api/close', {}, timeout=3)
        self.assertIs(ui.client, setup)

    def test_close_window_does_not_wait_for_network_reply(self):
        ui = SetupWindow.__new__(SetupWindow)
        ui.running = ui.confirming = False; ui.state = {'screen': 'installer'}; ui.root = Mock(); ui.client = Mock()
        entered = threading.Event(); release = threading.Event()
        def stalled(*args, **kwargs):
            self.assertEqual(kwargs['timeout'], 3)
            entered.set(); release.wait(3)
        ui.client.request.side_effect = stalled
        try:
            ui.close()
            ui.root.destroy.assert_called_once()
            self.assertTrue(entered.wait(1))
        finally:
            release.set()

    def test_process_exit_waits_for_bounded_close_cleanup(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder)/'closed'
            code = '''import sys,time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
from setup_desktop import SetupWindow
def request(*args,**kwargs):
    assert kwargs['timeout']==3
    time.sleep(.15)
    Path(sys.argv[2]).write_text('cleanup completed')
ui=SetupWindow.__new__(SetupWindow)
ui.running=ui.confirming=False
ui.state={'screen':'installer'}
ui.client=SimpleNamespace(request=request)
ui.root=SimpleNamespace(destroy=lambda: None)
ui.close()
'''
            subprocess.run([sys.executable, '-c', code, str(Path(__file__).parent), str(marker)],
                           check=True, timeout=5, capture_output=True)
            self.assertEqual(marker.read_text(), 'cleanup completed')

    def test_native_client_does_not_follow_redirect_with_session_header(self):
        observed = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                observed.append(self.path)
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{self.server.server_port}/leaked')
                self.end_headers()
            def do_GET(self):
                observed.append(self.path)
                self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever); thread.start()
        try:
            client = LocalClient(8766)
            client.base = f'http://127.0.0.1:{server.server_port}'
            client.token = 'synthetic-private-session'
            with self.assertRaises(ValueError): client.request('/api/install', {})
            self.assertEqual(observed, ['/api/install'])
        finally:
            server.shutdown(); thread.join(3); server.server_close()

    def test_console_review_requires_explicit_approval_and_disconnect(self):
        report = {'checks': [], 'missingPackages': ['python3-tk'], 'ready': True,
                  'mode': 'fresh', 'reviewId': 'current-review'}
        controller = Mock(snapshot=lambda: report, status='review')
        for answers in (['no', 'yes'], ['yes', 'no']):
            with patch('builtins.print'), self.assertRaises(ValueError):
                terminal_review(controller, Mock(side_effect=answers))
        controller.start.assert_not_called()
        controller.start.side_effect = lambda _: setattr(controller, 'status', 'complete')
        with patch('builtins.print'):
            terminal_review(controller, Mock(side_effect=['yes', 'yes']))
        controller.start.assert_called_once_with({'reviewId': 'current-review', 'approved': True, 'usbDisconnected': True})

    def test_default_change_keeps_previous_associations_and_never_removes_browsers(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            mime = home / '.config/mimeapps.list'; mime.parent.mkdir(); mime.write_text('saved browser associations')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                return SimpleNamespace(stdout='previous.desktop')
            with patch('setup_desktop.shutil.which', return_value='/usr/bin/netsurf-gtk'):
                set_browser_defaults(home, run)
            saved = list((home / '.local/state/cloudstick').glob('browser-defaults-*/.config/mimeapps.list'))
            self.assertEqual(len(saved), 1); self.assertEqual(saved[0].read_text(), 'saved browser associations')
            self.assertEqual(mime.read_text(), 'saved browser associations') # injected runner makes no actual changes
            self.assertEqual(sum(args[:2] == ('xdg-mime', 'default') for args in calls), 3)
            self.assertTrue(all(args[0] in ('xdg-mime', 'xdg-settings') for args in calls))

    def test_bootstrap_reads_controlling_terminal_with_stdin_disconnected(self):
        import os
        import pty
        import select
        import signal
        import sys
        import time
        code = '''import os,sys
sys.path.insert(0,sys.argv[1])
from setup_app import terminal_review
class Controller:
    status='review'
    def snapshot(self):
        return {'checks':[],'missingPackages':['python3-tk'],'ready':True,'mode':'fresh','reviewId':'synthetic'}
    def start(self,body):
        assert body=={'reviewId':'synthetic','approved':True,'usbDisconnected':True}
        self.status='complete'
with open('/dev/null') as empty:
    os.dup2(empty.fileno(),0)
terminal_review(Controller())
print('SYNTHETIC_TTY_APPROVAL_PASSED',flush=True)
'''
        pid, fd = pty.fork()
        if pid == 0:
            os.execv(sys.executable, [sys.executable, '-c', code, str(Path(__file__).parent)])
        output, sent, reaped = b'', 0, False
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if select.select([fd], [], [], .05)[0]:
                    try: chunk = os.read(fd, 8192)
                    except OSError: break
                    output += chunk
                    if sent == 0 and b'Type yes:' in output:
                        os.write(fd, b'yes\n'); sent = 1
                    if sent == 1 and b'Enter to cancel:' in output:
                        os.write(fd, b'yes\n'); sent = 2
                result, _ = os.waitpid(pid, os.WNOHANG)
                if result:
                    reaped = True
                    break
            self.assertIn(b'SYNTHETIC_TTY_APPROVAL_PASSED', output)
        finally:
            os.close(fd)
            if not reaped:
                result, _ = os.waitpid(pid, os.WNOHANG)
                if not result:
                    os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0)

    def test_already_default_is_idempotent(self):
        run = Mock(return_value=SimpleNamespace(stdout='netsurf-gtk.desktop\n'))
        with tempfile.TemporaryDirectory() as folder, patch('setup_desktop.shutil.which', return_value='/usr/bin/netsurf-gtk'):
            set_browser_defaults(Path(folder), run)
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertTrue(all('default' not in args.args[0][:2] for args in run.call_args_list))

    def test_link_opens_only_web_or_exact_local_oauth_endpoint(self):
        run = Mock()
        for value in ('file:///etc/passwd', 'https://user:password@example.org', 'http://example.org', 'http://127.0.0.1:8765'):
            with self.assertRaises(ValueError): open_link(value, run)
        run.assert_not_called()
        open_link('http://127.0.0.1:53682/auth?state=synthetic', run)
        self.assertEqual(run.call_args.args[0][0], 'xdg-open')


if __name__ == '__main__':
    unittest.main()
