#!/usr/bin/env python3
"""Small unprivileged setup window; all changes use the existing loopback API."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request


def has_tk():
    return importlib.util.find_spec('tkinter') is not None


def window_command(port, which=shutil.which, native=None):
    if port not in (8765, 8766):
        raise ValueError('Unsupported local setup port')
    if (has_tk() if native is None else native):
        return [sys.executable, str(Path(__file__).resolve()), '--port', str(port)]
    for name in ('chromium', 'chromium-browser', 'firefox'):
        browser = which(name)
        if browser:
            url = f'http://127.0.0.1:{port}'
            return [browser, '--app=' + url] if name != 'firefox' else [browser, '--new-window', url]
    # NetSurf is deliberately not selected for this JavaScript-dependent page.
    return None


def launch_window(port, account, env, popen=subprocess.Popen):
    command = window_command(port)
    if not command:
        raise ValueError('No setup window is available')
    native = len(command) > 1 and command[1] == str(Path(__file__).resolve())
    # The validated download directory is root-private. Feed only the public UI
    # source to the unprivileged interpreter rather than opening its permissions.
    if native:
        process = popen(['sudo', '-u', account.pw_name, sys.executable, '-', '--port', str(port)],
                        stdin=subprocess.PIPE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        process.stdin.write(Path(__file__).read_bytes())
        process.stdin.close()
        try:
            process.wait(timeout=.3)
        except subprocess.TimeoutExpired:
            return process
        raise ValueError('The setup window could not open. Run the installer from the Pi Desktop.')
    return popen(['sudo', '-u', account.pw_name, *command], env=env,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_browser_defaults(home=Path.home(), run=subprocess.run):
    """Fresh/resumed setup only. Keep old associations; never remove other browsers."""
    types = ('text/html', 'x-scheme-handler/http', 'x-scheme-handler/https')
    def call(*args):
        return run(args, check=True, capture_output=True, text=True, timeout=20).stdout.strip()
    if not shutil.which('netsurf-gtk'):
        raise ValueError('NetSurf is not installed')
    if (all(call('xdg-mime', 'query', 'default', kind) == 'netsurf-gtk.desktop' for kind in types)
            and call('xdg-settings', 'get', 'default-web-browser') == 'netsurf-gtk.desktop'):
        return
    parent = Path(home) / '.local/state/cloudstick'
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='browser-defaults-', dir=parent))
    for relative in ('.config/mimeapps.list', '.local/share/applications/mimeapps.list'):
        source = Path(home) / relative
        if source.is_file():
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    for kind in types:
        call('xdg-mime', 'default', 'netsurf-gtk.desktop', kind)
    call('xdg-settings', 'set', 'default-web-browser', 'netsurf-gtk.desktop')


class LocalClient:
    def __init__(self, port, opener=None, token=None):
        if port not in (8765, 8766):
            raise ValueError('Unsupported local setup port')
        self.base = f'http://127.0.0.1:{port}'
        # Never send a setup token/password through environment proxy settings.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.token = token
        if self.token is None:
            try:
                self.token = Path('/var/lib/cloudstick-setup/access').read_text()
            except OSError:
                pass

    def request(self, path='/api/state', body=None, timeout=None):
        allowed = ('/api/state', '/api/install', '/api/close', '/api/pair', '/api/pair/status',
                   '/api/cloud', '/api/test', '/api/finish', '/api/local-only')
        if path not in allowed or (path == '/api/state') != (body is None):
            raise ValueError('Unsupported setup request')
        if not self.token:
            raise ValueError('Setup access code is unavailable; reopen the installer')
        headers = {'Content-Type': 'application/json', 'X-CloudStick': self.token}
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with self.opener.open(req, timeout=timeout or (600 if path == '/api/finish' else 300)) as response:
                if response.geturl() != self.base + path:
                    raise ValueError('Unexpected setup redirect')
                raw = response.read(256 * 1024 + 1)
                if len(raw) > 256 * 1024:
                    raise ValueError('Setup response too large')
                result = json.loads(raw)
        except urllib.error.HTTPError as error:
            error.close()
            raise ValueError('This step did not finish. Refresh and review the current checks.') from None
        return result


def open_link(url, run=subprocess.Popen):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.username or parsed.password or not parsed.hostname
            or not (parsed.scheme == 'https' or (parsed.scheme == 'http'
                    and parsed.hostname == '127.0.0.1' and parsed.port == 53682))):
        raise ValueError('Unsupported sign-in address')
    run(['xdg-open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SetupWindow:
    def __init__(self, root, client):
        from tkinter import ttk
        self.root, self.client = root, client
        self.results = queue.Queue()
        self.running, self.state, self.drawn, self.show_dav = False, {}, None, False
        self.confirming = False
        root.title('CloudStick Setup')
        width = min(760, root.winfo_screenwidth() - 40)
        height = min(650, root.winfo_screenheight() - 80)
        root.geometry(f'{width}x{height}')
        root.minsize(600, 440)
        # Scrollable content on smaller Pi displays; native widgets, no web engine.
        import tkinter as tk
        outer = ttk.Frame(root); outer.pack(fill='both', expand=True)
        canvas = tk.Canvas(outer, highlightthickness=0)
        scroll = ttk.Scrollbar(outer, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y'); canvas.pack(side='left', fill='both', expand=True)
        self.page = ttk.Frame(canvas, padding=22)
        item = canvas.create_window((0, 0), window=self.page, anchor='nw')
        self.page.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(item, width=e.width))
        self.status = tk.StringVar(value='Connecting to local Setup…')
        ttk.Label(root, textvariable=self.status, wraplength=700, padding=12).pack(fill='x')
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.refresh()
        root.after(100, self.receive)

    def work(self, task):
        if self.running or self.confirming:
            return
        self.running = True
        def worker():
            try:
                self.results.put((True, task()))
            except Exception:
                self.results.put((False, None))
        threading.Thread(target=worker, daemon=True).start()

    def receive(self):
        try:
            ok, state = self.results.get_nowait()
        except queue.Empty:
            pass
        else:
            self.running = False
            if ok:
                self.state = state
                self.status.set('Saved progress loaded. Keep the Pi powered and connected to Wi-Fi.')
                self.render()
            else:
                self.status.set('This step did not finish. Saved progress is kept. Check Wi-Fi, then use Check again.')
                self.drawn = None
            self.root.after(3000, self.refresh)
        self.root.after(100, self.receive)

    def refresh(self):
        def task():
            state = self.client.request()
            if state.get('code') and not state.get('paired') and not state.get('done'):
                self.client.request('/api/pair/status', {})
                state = self.client.request()
            return state
        self.work(task)

    def action(self, path, body=None, confirm=None):
        from tkinter import messagebox
        if self.running or self.confirming:
            return
        # A Tk dialog runs a nested event loop; reserve the action slot.
        self.confirming = True
        try:
            approved = not confirm or messagebox.askyesno('CloudStick Setup', confirm)
        finally:
            self.confirming = False
        if not approved:
            self.root.after(0, self.refresh)
            return
        self.status.set('Working… Keep this window and the installer terminal open.')
        def task():
            self.client.request(path, body or {})
            return self.client.request()
        self.work(task)

    def label(self, text, title=False):
        from tkinter import ttk
        ttk.Label(self.page, text=text, wraplength=650, justify='left',
                  font=('TkDefaultFont', 15 if title else 11, 'bold' if title else 'normal')).pack(anchor='w', pady=7)

    def button(self, text, command, enabled=True):
        from tkinter import ttk
        button = ttk.Button(self.page, text=text, command=command)
        button.pack(anchor='w', pady=6)
        if not enabled:
            button.state(['disabled'])
        return button

    def render(self):
        import tkinter as tk
        from tkinter import ttk
        s = self.state
        fingerprint = json.dumps(s, sort_keys=True)
        if fingerprint == self.drawn:
            return
        self.drawn = fingerprint
        for child in self.page.winfo_children():
            child.destroy()
        self.label('CloudStick Setup', True)
        self.button('Check again', self.refresh)
        if s.get('screen') == 'installer':
            self.installer(s)
        elif s.get('done'):
            self.label('Setup saved — physical checks remain', True)
            self.label('1. Keep power in the port farther from HDMI. Restart once after saving all work.\n'
                       '2. Use a data-capable cable from the port nearest HDMI to your computer.\n'
                       '3. Confirm CLOUDSTICK appears. Copy a small synthetic file and check that the dashboard shows a retained version. If cloud backup is on, also check cloud verification.\n'
                       'Routine backups keep the no-eject workflow. Test the intended scanner separately.')
            self.button('Open dashboard', lambda: open_link(s['dashboard']))
        elif not s.get('paired'):
            self.label('1 · Add this Pi to your dashboard', True)
            self.label('On your phone or computer, sign in to the dashboard. Choose Devices → Add with code, enter the code below and name this Pi. Each Pi has its own identity.')
            self.label(s.get('code') or 'Get a code to begin.', True)
            self.button('Get a new code' if s.get('code') else 'Get pairing code', lambda: self.action('/api/pair', {}))
            self.label('Codes expire after 10 minutes. Pairing is checked automatically. Device keys stay on this Pi.')
        elif s.get('local_only'):
            self.label('Local storage and website access selected', True)
            self.label('No cloud sign-in or cloud test is required. USB capture and retained downloads stay independent of cloud backup.')
            self.button('Finish setup', lambda: self.action('/api/finish', {}, 'Install with automatic cloud uploads off?'))
        elif not s.get('remote'):
            self.label('2 · Choose backup mode', True)
            self.button('Use local storage and website access only', lambda: self.action('/api/local-only', {}), not s.get('cloud_busy'))
            self.label('Use the Wi-Fi menu to connect first. Complete any Wi-Fi sign-in in NetSurf. Provider sign-in may require a browser with more web support; this setup window stays open.')
            self.label(s.get('cloud_error') or ('Waiting for provider sign-in…' if s.get('cloud_busy') else 'Choose a provider. Existing compatible named connections are reused.'))
            for provider, title in (('google', 'Google Drive'), ('dropbox', 'Dropbox'), ('onedrive', 'OneDrive')):
                self.button(title, lambda p=provider: self.action('/api/cloud', {'provider': p}), not s.get('cloud_busy'))
            if s.get('auth_url'):
                self.button('Open provider sign-in', lambda: open_link(s['auth_url']))
            if not s.get('cloud_busy'):
                self.button('WebDAV / Synology settings', self.toggle_dav)
                if self.show_dav:
                    self.dav_form()
        else:
            self.label('3 · Check the backup connection', True)
            self.label('Connected: ' + str(s.get('cloud_label') or 'cloud storage'))
            self.label('The test creates a small random file in a separate CloudStick-setup-test folder, downloads it, compares checksums and requests deletion of that test file. Existing backups are not used.')
            self.button('Run synthetic backup test', lambda: self.action('/api/test', {}, 'Run the synthetic cloud upload/download test described above?'))
            if s.get('tested'):
                self.label('Synthetic cloud test passed. USB attachment and capture still need a physical check.')
                self.button('Finish setup', lambda: self.action('/api/finish', {}, 'Install CloudStick services using the saved pairing and cloud connection?'))
        self.label('This window runs locally. Cloud credentials and device keys stay on this Pi.')

    def installer(self, s):
        from tkinter import ttk
        import tkinter as tk
        mode = s.get('operationMode') or s.get('mode')
        self.label({'fresh': 'Prepare a new Pi', 'resume': 'Continue saved setup'}.get(mode, 'Update or repair this Pi'), True)
        self.label('Installed: ' + s.get('installedVersion', 'Unknown') + '\nAvailable: ' + s.get('availableVersion', 'Unknown'))
        for check in s.get('checks', []):
            self.label(('✓ ' if check['ok'] else 'Attention: ') + check['label'] + ' — ' + check['detail'])
        missing = s.get('missingPackages', [])
        self.label('Missing programs to install: ' + (', '.join(missing) if missing else 'none'))
        if s.get('error'):
            self.label(s['error'])
        if s.get('status') == 'running':
            self.label('Installing… Keep the Pi powered and leave the terminal open.')
            return
        if s.get('status') == 'complete':
            self.label('Software step complete. Existing data and settings were preserved.')
            if mode != 'update':
                self.button('Continue to pairing and cloud setup', self.continue_setup)
            return
        self.label('Fresh setup creates a new 4 GB FAT32 USB drive, keeps boot recovery, installs the small setup window and NetSurf, and makes NetSurf the default. It does not copy another Pi’s identity or credentials.' if mode == 'fresh' else
                   'Recognized setup resumes using its existing image and identity. NetSurf defaults are applied with prior associations backed up.' if mode == 'resume' else
                   'Software-only update: keep the USB image, backup history, queue, cloud login and settings. Application services may restart; the USB gadget is not restarted.')
        approved, disconnected = tk.BooleanVar(), tk.BooleanVar()
        if mode in ('fresh', 'resume'):
            ttk.Checkbutton(self.page, text='The data port nearest HDMI is empty; power is connected separately.', variable=disconnected).pack(anchor='w', pady=8)
        ttk.Checkbutton(self.page, text='I approve these changes and preservation safeguards.', variable=approved).pack(anchor='w', pady=8)
        button = self.button('Install / continue', lambda: self.action('/api/install', {'reviewId': s['reviewId'],
                    'approved': approved.get(), 'usbDisconnected': disconnected.get()}), False)
        def enable(*_):
            allowed = s.get('ready', False) and approved.get() and (mode == 'update' or disconnected.get())
            button.state(['!disabled'] if allowed else ['disabled'])
        approved.trace_add('write', enable)
        disconnected.trace_add('write', enable)

    def dav_form(self):
        from tkinter import ttk
        self.label('WebDAV / Synology HTTPS connection')
        entries = []
        for label in ('HTTPS folder address', 'Username', 'Password'):
            self.label(label)
            entry = ttk.Entry(self.page, width=55, show='*' if label == 'Password' else '')
            entry.pack(anchor='w', pady=3); entries.append(entry)
        def submit():
            url, user, password = [e.get() for e in entries]
            entries[2].delete(0, 'end')
            self.action('/api/cloud', {'provider': 'webdav', 'url': url, 'user': user, 'password': password})
        self.button('Check HTTPS connection', submit)

    def toggle_dav(self):
        self.show_dav = not self.show_dav
        self.drawn = None
        self.render()

    def continue_setup(self):
        if self.running:
            return
        # Close only our installer listener; setup service stays on its separate port.
        def task():
            setup = LocalClient(8765, token=self.client.token)
            state = setup.request(timeout=5)
            try:
                self.client.request('/api/close', {}, timeout=3)
            except Exception:
                pass  # A lost cleanup reply must not strand the ready Setup UI.
            self.client = setup
            return state
        self.work(task)

    def close(self):
        if self.running or self.confirming or self.state.get('status') == 'running':
            from tkinter import messagebox
            messagebox.showinfo('Installation running', 'Keep this window open until the current step finishes.')
            return
        if self.state.get('screen') == 'installer':
            def cleanup():
                try:
                    self.client.request('/api/close', {}, timeout=3)
                except Exception:
                    pass
            # The window closes immediately; keep the interpreter alive long
            # enough for this bounded cleanup to release the installer port.
            threading.Thread(target=cleanup, daemon=False).start()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, choices=(8765, 8766), default=8765)
    parser.add_argument('--defaults', action='store_true')
    parser.add_argument('--configure-user')
    args = parser.parse_args()
    if args.configure_user:
        import pwd
        if os.geteuid() != 0:
            raise SystemExit('Desktop defaults must be requested by the approved installer.')
        account = pwd.getpwnam(args.configure_user)
        if account.pw_uid == 0 or not Path(account.pw_dir).is_dir():
            raise SystemExit('A normal desktop account is required.')
        env = dict(os.environ, HOME=account.pw_dir, XDG_RUNTIME_DIR=f'/run/user/{account.pw_uid}')
        subprocess.run(['sudo', '-u', account.pw_name, sys.executable, '-', '--defaults'],
                       input=Path(__file__).read_bytes(), env=env, check=True, timeout=120)
        return
    if os.geteuid() == 0:
        raise SystemExit('Run the setup window as the Pi desktop user, not root.')
    if args.defaults:
        set_browser_defaults()
        return
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        raise SystemExit('Open CloudStick Setup from the Pi Desktop session.') from None
    SetupWindow(root, LocalClient(args.port))
    root.mainloop()


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit('The setup window could not finish. Keep saved settings and reopen it from the Pi Desktop.') from None
