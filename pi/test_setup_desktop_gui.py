"""Opt-in headless native-window acceptance with synthetic state and zero Pi calls."""
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.environ.get('CLOUDSTICK_GUI_TEST') == '1', 'opt-in Tk/display test')
class NativeWindowAcceptance(unittest.TestCase):
    def test_review_pair_cloud_test_finish_round_trip(self):
        import tkinter as tk
        from setup_desktop import SetupWindow
        class Client:
            def __init__(self):
                self.calls = []
                self.token = 'synthetic-private-access'
                self.state = {'screen': 'installer', 'sessionToken': 'synthetic-session', 'status': 'review',
                              'mode': 'fresh', 'ready': True, 'reviewId': 'synthetic-review',
                              'installedVersion': 'None', 'availableVersion': '0.3.3-installer.preview1',
                              'checks': [{'ok': True, 'label': 'Raspberry Pi', 'detail': 'Synthetic Zero 2 W fixture'}],
                              'missingPackages': ['python3-tk', 'netsurf-gtk']}
            def request(self, path='/api/state', body=None, timeout=None):
                self.calls.append((path, body))
                if path == '/api/install':
                    assert body == {'reviewId': 'synthetic-review', 'approved': True, 'usbDisconnected': True}
                    self.state.update(status='complete', operationMode='fresh')
                if path == '/api/pair': assert 'screen' not in self.state
                if path == '/api/pair': self.state['code'] = '123456'
                if path == '/api/cloud':
                    self.state.update(remote='synthetic-drive:', cloud_label='Synthetic cloud', tested=False)
                if path == '/api/test': self.state['tested'] = True
                if path == '/api/finish': self.state['done'] = True
                return dict(self.state)
        client = Client()
        setup = Client()
        setup.state = {'dashboard': 'https://dashboard.example.org', 'paired': False,
                       'code': None, 'remote': None, 'done': False}
        root = tk.Tk(); self.addCleanup(root.destroy)
        with patch('setup_desktop.LocalClient', return_value=setup) as factory, patch('tkinter.messagebox.askyesno', return_value=True):
            ui = SetupWindow(root, client)
            def settle():
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    root.update()
                    if not ui.running:
                        return
                    time.sleep(.01)
                self.fail('Native window did not settle')
            def button(label):
                return next(w for w in ui.page.winfo_children() if w.winfo_class() == 'TButton' and w.cget('text') == label)
            def shot(name):
                destination = os.environ.get('CLOUDSTICK_GUI_ARTIFACT_DIR')
                if destination:
                    from PIL import ImageGrab
                    Path(destination).mkdir(parents=True, exist_ok=True)
                    root.update()
                    ImageGrab.grab(xdisplay=os.environ['DISPLAY']).save(Path(destination) / (name + '.png'))
            settle()
            self.assertIn('disabled', button('Install / continue').state())
            for w in ui.page.winfo_children():
                if w.winfo_class() == 'TCheckbutton': w.invoke()
            self.assertNotIn('disabled', button('Install / continue').state())
            shot('review')
            button('Install / continue').invoke(); settle()
            button('Continue to pairing and cloud setup').invoke(); settle()
            factory.assert_called_once_with(8765, token=client.token)
            self.assertIs(ui.client, setup)
            button('Get pairing code').invoke(); settle(); shot('pairing')
            self.assertTrue(any(w.cget('text') == '123456' for w in ui.page.winfo_children() if w.winfo_class() == 'TLabel'))
            setup.state['paired'] = True
            ui.refresh(); settle(); shot('cloud')
            # State polling must not clear a partially entered WebDAV form.
            button('WebDAV / Synology settings').invoke()
            entries = [w for w in ui.page.winfo_children() if w.winfo_class() == 'TEntry']
            entries[0].insert(0, 'https://nas.example.org/QA')
            ui.refresh(); settle(); self.assertEqual(entries[0].get(), 'https://nas.example.org/QA')
            button('Google Drive').invoke(); settle()
            button('Run synthetic backup test').invoke(); settle(); shot('tested')
            button('Finish setup').invoke(); settle(); shot('ready')
            self.assertTrue(setup.state['done'])
            self.assertEqual([p for p, _ in client.calls + setup.calls if p not in ('/api/state', '/api/pair/status')],
                             ['/api/install', '/api/close', '/api/pair', '/api/cloud', '/api/test', '/api/finish'])


if __name__ == '__main__':
    unittest.main()
