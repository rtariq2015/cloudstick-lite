import json
import os
from pathlib import Path
import tempfile
import subprocess
import time
import unittest
from unittest.mock import MagicMock
from notify_owner import _send as notify, MESSAGES, NoRedirect
import notify_owner
from unittest.mock import patch


class NotificationTests(unittest.TestCase):
    def test_complete_request_deadline_kills_and_reaps_stalled_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            pidfile=Path(folder)/'worker.pid';late=Path(folder)/'late-send'
            worker=Path(folder)/'worker.py'
            worker.write_text('import os,time\nfrom pathlib import Path\n'
                              +f'Path({str(pidfile)!r}).write_text(str(os.getpid()))\n'
                              +'time.sleep(5)\n'+f'Path({str(late)!r}).touch()\n')
            start=time.monotonic()
            with patch.object(notify_owner,'__file__',str(worker)), patch.object(notify_owner,'REQUEST_SECONDS',1):
                with self.assertRaises(subprocess.TimeoutExpired):notify_owner.notify('test',Path(folder)/'config')
            self.assertLess(time.monotonic()-start,3)
            self.assertFalse(late.exists())
            with self.assertRaises(ProcessLookupError):os.kill(int(pidfile.read_text()),0)

    def test_missing_disabled_or_public_config_never_contacts_service(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'config.json'; opener = MagicMock()
            self.assertFalse(notify('test', path, opener)['submitted'])
            path.write_text('{"schema":1,"enabled":false}');path.chmod(0o600)
            self.assertFalse(notify('test', path, opener)['submitted'])
            self.assertEqual(notify_owner.notify('test',path)['reason'],'disabled')
            path.chmod(0o644)
            with self.assertRaises(ValueError):notify('test', path, opener)
            path.chmod(0o600)
            path.write_text('{"schema":1,"enabled":true}')
            self.assertEqual(notify('terminal-input',path,opener)['reason'],'phone_unconfirmed')
            opener.open.assert_not_called()

    def test_only_fixed_generic_message_and_fixed_host_are_sent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'config.json'
            path.write_text(json.dumps({'schema':1,'enabled':True,'phone_confirmed':True,'topic':'cloudstick-input-'+'a'*32,
                                        'password':'must-not-send','url':'https://unsafe.example'}))
            path.chmod(0o600);opener=MagicMock()
            opener.open.return_value.__enter__.return_value.read.return_value=b'{"event":"message"}'
            result=notify('terminal-input',path,opener)
            request=opener.open.call_args.args[0]
            self.assertEqual(request.full_url,'https://ntfy.sh/cloudstick-input-'+'a'*32)
            self.assertEqual(request.data,MESSAGES['terminal-input'].encode())
            self.assertNotIn(b'must-not-send',request.data)
            self.assertEqual(opener.open.call_args.kwargs['timeout'],10)
            self.assertEqual(result,{'submitted':True,'phone_delivery':'unconfirmed'})
            notify('progress-pi-verified',path,opener)
            request=opener.open.call_args.args[0]
            self.assertEqual(request.get_header('Priority'),'default')
            self.assertEqual(request.get_header('Title'),'CloudStick progress update')
            self.assertIn(b'No action is needed',request.data)

    def test_unsafe_topic_custom_event_symlink_and_redirect_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'config.json';opener=MagicMock()
            path.write_text('{"schema":1,"enabled":true,"topic":"x/../../private"}');path.chmod(0o600)
            with self.assertRaises(ValueError):notify('test',path,opener)
            with self.assertRaises(ValueError):notify('arbitrary secret text',path,opener)
            link=Path(folder)/'link';link.symlink_to(path)
            with self.assertRaises(OSError):notify('test',link,opener)
            opener.open.assert_not_called()
            with self.assertRaises(ValueError):NoRedirect().redirect_request(None,None,302,'',{},'https://other.example')


if __name__ == '__main__':
    unittest.main()
