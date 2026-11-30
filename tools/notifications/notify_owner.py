"""Opt-in laptop-side handoff alerts; never reads terminals or Pi credentials."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import urllib.error
import urllib.request

CONFIG = Path.home() / '.config/cloudstick/owner-notifications.json'
REQUEST_SECONDS = 10
MESSAGES = {
    'test': 'CloudStick phone alerts are connected. No action is needed.',
    'terminal-input': 'Please open your CloudStick chat. A terminal authentication step is waiting. Enter the password only in the named terminal, never in chat.',
    'decision-needed': 'Please open your CloudStick chat. Your input is needed before work can continue.',
    'progress-pi-verified': 'CloudStick update: The Pi update, 1-50 MiB retained downloads, folder browsing and historical copies passed. I am preparing an isolated synthetic cloud check. No action is needed.',
    'progress-review': 'CloudStick update: Local checks are complete. I am checking CI and code review before the next step. No action is needed.',
    'progress-cloud-verified': 'CloudStick update: The isolated synthetic cloud check passed. The live appliance remains uploads Off; existing queued files have not been enabled for upload.',
    'progress-controller-verified': 'CloudStick update: The Pi website On/Off test and retained downloads passed with synthetic files. Cloud uploads are now Off. I am recording the results and preparing timing measurements. No action is needed.',
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('Notification redirects forbidden')


def _send(event, config=CONFIG, opener=None):
    if event not in MESSAGES:
        raise ValueError('Unsupported notification event')
    try:
        fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {'submitted': False, 'reason': 'not_configured'}
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Notification configuration must be private')
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError('Notification configuration too large')
    value = json.loads(raw)
    if value.get('schema') != 1 or value.get('enabled') is not True:
        return {'submitted': False, 'reason': 'disabled'}
    if event != 'test' and value.get('phone_confirmed') is not True:
        return {'submitted': False, 'reason': 'phone_unconfirmed'}
    topic = value.get('topic')
    if not isinstance(topic, str) or not re.fullmatch(r'cloudstick-input-[A-Za-z0-9_-]{32}', topic):
        raise ValueError('Invalid notification topic')
    request = urllib.request.Request('https://ntfy.sh/' + topic,
        data=MESSAGES[event].encode(), headers={
            'Content-Type': 'text/plain; charset=utf-8',
            'User-Agent': 'CloudStick-Coordinator-Notifications/0.1',
            'Title': ('CloudStick progress update' if event.startswith('progress-')
                      else 'CloudStick phone alert' if event == 'test' else 'CloudStick needs your input'),
            'Priority': 'high' if event in ('terminal-input', 'decision-needed') else 'default',
        })
    opener = opener or urllib.request.build_opener(NoRedirect)
    with opener.open(request, timeout=10) as response:
        raw = response.read(4097)
        if len(raw) > 4096 or json.loads(raw).get('event') != 'message':
            raise ValueError('Notification acknowledgement invalid')
    return {'submitted': True, 'phone_delivery': 'unconfirmed'}


def notify(event, config=CONFIG):
    if event not in MESSAGES:
        raise ValueError('Unsupported notification event')
    # A separate bounded process covers DNS, connection and body reads, including
    # a continuously trickling acknowledgement. Timeout kills and reaps the worker.
    result = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                             '--worker', event, str(config)], capture_output=True, text=True,
                            timeout=REQUEST_SECONDS)
    if len(result.stdout) > 4096:
        raise ValueError('Notification worker acknowledgement invalid')
    value = json.loads(result.stdout)
    if not isinstance(value, dict) or type(value.get('submitted')) is not bool:
        raise ValueError('Notification worker acknowledgement invalid')
    return value


def main():
    worker = len(sys.argv) == 4 and sys.argv[1] == '--worker' and sys.argv[2] in MESSAGES
    if not worker and (len(sys.argv) != 2 or sys.argv[1] not in MESSAGES):
        print('Use a documented fixed notification event; custom message text is not accepted.')
        return 2
    try:
        result = _send(sys.argv[2], Path(sys.argv[3])) if worker else notify(sys.argv[1])
        print(json.dumps(result))
        return 1 if 'error_type' in result else 0
    except Exception as error:
        # Errors can contain the private topic URL; never print their message.
        print(json.dumps({'submitted': False, 'error_type': type(error).__name__}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
