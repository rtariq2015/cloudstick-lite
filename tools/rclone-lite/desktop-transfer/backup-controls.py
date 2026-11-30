#!/usr/bin/python3 -I
"""On-demand desktop dialogs. Privileged work stays in the fixed owner helper."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

HELPER = '/usr/local/libexec/cloudstick-desktop/backup-controls-helper.py'
RECONNECT = '/usr/local/libexec/cloudstick-desktop/desktop-reconnect'
TITLE = 'CloudStick Backup'


def dialog(*args):
    return subprocess.run(['/usr/bin/zenity', '--title', TITLE, *args],
                          capture_output=True, text=True)


def message(text, error=False):
    dialog('--error' if error else '--info', '--no-markup', '--text', text, '--width', '470')


def control(action, value=None):
    command = (['/usr/bin/sudo', '--', '/usr/local/libexec/cloudstick-desktop/backup-status']
               if action == 'status' else
               ['/usr/bin/pkexec', '/usr/bin/python3', '-I', '-B', '-S', HELPER, action])
    data = '' if value is None else json.dumps(value)
    try:
        result = subprocess.run(command, input=data, capture_output=True, text=True, timeout=150)
        if result.returncode in (126, 127):
            return None
        value = json.loads(result.stdout)
        if result.returncode or value.get('result') == 'error':
            message(value.get('message', 'The setting was not confirmed.'), error=True)
            return None
        return value
    except (OSError, ValueError, subprocess.TimeoutExpired):
        message('The setting could not be confirmed. Refresh status before trying again.', error=True)
        return None


def summary(value):
    enabled = 'On' if value['enabled'] else 'Off'
    descriptions = {'up_to_date': 'Recorded no-pending result is unconfirmed for this account.',
                    'verified': 'Recorded verification is unconfirmed for this account.',
                    'running': 'The last recorded backup was in progress.',
                    'off': 'Automatic backup is paused.',
                    'blocked': 'The last recorded backup needs attention.',
                    'copy_failed': 'The last recorded upload failed.',
                    'verification_failed': 'The last recorded cloud batch did not pass verification.'}
    outcome = value.get('outcome')
    state = (descriptions.get(outcome, 'No confirmed recorded cloud result.')
             if isinstance(outcome, str) else 'No confirmed recorded cloud result.')
    if value.get('reason') == 'account_binding_unconfirmed':
        state = 'Recorded cloud result is unconfirmed for this account.'
    if value.get('reason') == 'export_busy':
        state = 'The last cloud check found publication busy. Backup will retry at the next scheduled check.'
    if value['enabled'] and outcome == 'off':
        state = 'Waiting for the next scheduled backup.'
    checked = value.get('updated_at', '')
    if isinstance(checked, str) and checked:
        try:
            checked = datetime.datetime.fromisoformat(checked.replace('Z', '+00:00')).astimezone().strftime('%c')
        except ValueError:
            checked = 'Unknown'
    else:
        checked = 'Not recorded'
    # This view has no retained-byte reader or qualified host completion signal.
    # Extra response fields cannot upgrade either claim to success.
    return (f"Automatic backup is {enabled}\n\nGoogle account\n{value['account']}\n\n"
            f"Google Drive folder\n{value['folder']}\n\n"
            'Local snapshot integrity: Not checked by this view\n'
            f"Cloud backup: {state}\n"
            'Host save completion: Unknown\n'
            f"Last recorded cloud check\n{checked}\n\n"
            'Automatic backup Off does not disable USB capture.')


def choose_account(current):
    result = dialog('--entry', '--text', 'Google email address for automatic backup',
                    '--entry-text', current, '--width', '470')
    if result.returncode:
        return
    email = result.stdout.strip()
    result = dialog('--question', '--no-markup', '--text',
                    'Apply this Google account to automatic backup?\n\n'
                    'Backup pauses while the connection is checked. USB capture continues. '
                    'Existing cloud files and backup records are preserved. '
                    'All published saved copies, including files backed up to another account, '
                    'are eligible for this account in CloudStick-Lite.', '--width', '480')
    if result.returncode:
        return
    if control('off') is None:
        return
    profile = str(Path.home() / '.cloudstick-desktop/rclone.conf')
    try:
        connection = subprocess.run(['/usr/local/libexec/cloudstick-desktop/desktop-rclone',
            '--config', profile, 'about', 'DesktopDrive:', '--json'], capture_output=True, timeout=40)
    except (OSError, subprocess.TimeoutExpired):
        message('The existing Google connection could not be checked. Automatic backup remains Off.', error=True)
        return
    if connection.returncode:
        result = dialog('--question', '--no-markup', '--text',
                        'Rclone could not confirm the existing connection. Open the normal Google login now? '
                        'Automatic backup is Off.', '--width', '470')
        if result.returncode == 0:
            subprocess.Popen(['/usr/bin/x-terminal-emulator', '-e', RECONNECT], start_new_session=True)
        return
    value = control('account', {'email': email})
    if value and value['result'] == 'login_required':
        answer = dialog('--question', '--no-markup', '--text',
                        'Open Google login for this account?\n\n'
                        'After the terminal reports success, return here and apply the email address again. '
                        'Automatic backup stays Off until the account and folder pass their checks.',
                        '--width', '480', '--ok-label', 'Sign in with Google',
                        '--cancel-label', 'Keep backup paused')
        if answer.returncode == 0:
            subprocess.Popen(['/usr/bin/x-terminal-emulator', '-e', RECONNECT], start_new_session=True)
    elif value:
        message('Google account verified. Automatic backup is On.\n\n' + value['account'])


def main():
    if os.geteuid() == 0:
        return 1
    while True:
        value = control('status')
        if value is None:
            return 1
        choices = ['Open Rclone Browser', 'Refresh status', 'Turn automatic backup Off' if value['enabled']
                   else 'Turn automatic backup On', 'Google account settings', 'Close']
        choices.insert(4, 'Back up all saved copies')
        result = dialog('--list', '--no-markup', '--text', summary(value),
                        '--column', 'Action', '--hide-header', '--width', '540', '--height', '640', *choices)
        if result.returncode or result.stdout.strip() == 'Close':
            return 0
        choice = result.stdout.strip()
        if choice == choices[0]:
            subprocess.Popen(['/usr/bin/rclone-browser'], start_new_session=True)
            return 0
        elif choice == choices[2]:
            control('off' if value['enabled'] else 'on')
        elif choice == 'Google account settings':
            choose_account(value['account'])
        elif choice == 'Back up all saved copies':
            approved = dialog('--question', '--no-markup', '--text',
                              'Back up all published saved copies to ' + value['account'] + '?\n\n'
                              'A different account receives its own copies. Files already verified in this '
                              'account are checked against the existing backup record and skipped. '
                              'Older unpublished history is outside this folder.', '--width', '480')
            if approved.returncode == 0 and control('on'):
                message('Automatic backup is On. The next scheduled check will process pending files.\n\n'
                        'In Rclone Browser, open DesktopDrive → CloudStick-Lite → History to browse saved versions.')


if __name__ == '__main__':
    sys.exit(main())
