#!/usr/bin/env python3
"""CloudStick Setup app: a small local web page on the Pi (127.0.0.1 only).
Steps: pair with the dashboard using a short code, connect cloud storage by clicking
a button and approving on the provider's page, run a synthetic test, finish.
Credentials (device key, cloud tokens, passwords) stay on this Pi."""
import hashlib
import configparser
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cloud_setup import PROVIDERS, save_webdav, valid_webdav_url
from setup_wizard import DEFAULT_REPORT_URL, LEGACY_REPORT_URL, valid_url, write_new_config, image_identity, SETUP_FIELDS, validate_setup_state
from installer import save_json, atomic_write, durable_mkdir, setup_deployment_lock

PORT = 8765
CONFIG = Path("/etc/cloudstick/cloudstick.conf")
PENDING_KEY = Path("/etc/cloudstick/pending-device-key")
IMAGE = Path("/piusb.img")
AUTH_URL = re.compile(r"http://127\.0\.0\.1:53682/auth\?state=[A-Za-z0-9_-]+")
OAUTH = ("google", "dropbox", "onedrive")
SESSION_TOKEN = secrets.token_urlsafe(32)
ACCESS_PATH = Path('/var/lib/cloudstick-setup/access')
ACCESS_PROTOCOL = 1
STATE = {"code": None, "paired": False, "remote": None, "cloud_label": None, "auth_url": None,
         "cloud_busy": False, "cloud_error": None, "tested": False, "done": False, "phase": "pairing",
         "local_only": False, "report_url": DEFAULT_REPORT_URL}
LOCK = threading.RLock()
OPERATION = threading.Lock()
SETUP_STATE = Path("/etc/cloudstick/setup-state.json")
PERSISTED = SETUP_FIELDS


def initialize_access(path=ACCESS_PATH, uid=None):
    """Only root and the launching Pi account can read the shared setup credential."""
    import pwd
    import stat
    if uid is None:
        name = os.environ.get('SUDO_USER') or os.environ.get('CLOUDSTICK_SETUP_USER')
        account = pwd.getpwnam(name) if name and name != 'root' else pwd.getpwuid(1000)
        uid = account.pw_uid
    if uid == 0:
        raise ValueError('A normal Pi account is required')
    path = Path(path)
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise ValueError('Setup credential directory needs review')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            os.fchown(stream.fileno(), uid, -1)
            stream.write(secrets.token_urlsafe(32))
            stream.flush(); os.fsync(stream.fileno())
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'r') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
            raise ValueError('Setup credential permissions need review')
        token = stream.read(128)
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise ValueError('Setup credential needs review; nothing was replaced')
    return token


def persist():
    with LOCK:
        save_json(SETUP_STATE, {k: STATE.get(k) for k in PERSISTED})


def resume_state(path=SETUP_STATE):
    if path.exists():
        saved = json.loads(path.read_text())
        validate_setup_state(saved)
        STATE.update(saved)
        if "report_url" not in saved and saved.get("paired"):
            STATE["report_url"] = LEGACY_REPORT_URL
    elif CONFIG.exists():
        raise ValueError("Existing device configuration found. Use the software updater.")
    STATE.update(cloud_busy=False, cloud_error=None, auth_url=None)
    STATE["done"] = bool(STATE.get("done"))
    if not STATE["done"]:
        validate_owned_image()
    return STATE


def validate_owned_image():
    if (IMAGE.is_symlink() or not IMAGE.is_file()
            or STATE.get("image_identity") != image_identity(IMAGE)):
        raise ValueError("Setup image is missing or changed; nothing was replaced")


def device_key():
    if CONFIG.exists():
        config = configparser.ConfigParser(); config.read(CONFIG)
        value = config.get("cloudstick", "device_key", fallback="")
        if not re.fullmatch(r"csk_[0-9a-f]{48}", value):
            raise ValueError("Existing device identity needs manual review")
        if PENDING_KEY.exists() and PENDING_KEY.read_text().strip() != value:
            raise ValueError("Device identities disagree; nothing was replaced")
        return value
    return load_or_create_key(PENDING_KEY)


def dashboard_base(report_url=None):
    report_url = report_url or STATE.get("report_url") or DEFAULT_REPORT_URL
    if not valid_url(report_url):
        raise ValueError("Valid HTTPS reporting address required")
    return report_url.rsplit("/api/public/device/report", 1)[0]


def load_or_create_key(path=PENDING_KEY):
    """One key per setup attempt; survives an app restart, never printed."""
    durable_mkdir(path.parent)
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            value = path.read_text().strip()
            if re.fullmatch(r"csk_[0-9a-f]{48}", value):
                return value
            raise ValueError("Saved pairing identity is invalid; nothing was replaced")
        value = "csk_" + secrets.token_hex(24)
        atomic_write(path, value.encode(), 0o600)
        return value


def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def find_auth_url(line):
    match = AUTH_URL.search(line)
    return match.group(0) if match else None


def synthetic_round_trip(remote, run=subprocess.run):
    """Upload a unique synthetic file to a separate folder, read it back, compare, delete."""
    name = f"{remote}CloudStick-setup-test/setup-{secrets.token_hex(6)}.txt"
    body = f"CloudStick synthetic setup test {secrets.token_hex(8)}\n".encode()
    run(["rclone", "rcat", name], input=body, check=True, timeout=120, capture_output=True)
    back = run(["rclone", "cat", name], check=True, timeout=120, capture_output=True).stdout
    run(["rclone", "deletefile", name], timeout=60, capture_output=True)
    return hashlib.sha256(back).digest() == hashlib.sha256(body).digest()


def http_json(url, method="GET", body=None, key=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    if key:
        request.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def connect_oauth(provider):
    label, name, kind = PROVIDERS[provider]
    try:
        listed = subprocess.run(["rclone", "listremotes"], capture_output=True, text=True, check=True).stdout.splitlines()
        if name + ":" not in listed:
            env = dict(os.environ)
            env.pop("DISPLAY", None)
            process = subprocess.Popen(["rclone", "config", "create", name, kind, "--no-output"],
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            for line in process.stdout:
                found = find_auth_url(line)
                if found:
                    with LOCK:
                        STATE["auth_url"] = found
            if process.wait() != 0:
                raise ValueError("Sign-in cancelled")
        saved = subprocess.run(["rclone", "config", "show", name], capture_output=True, text=True, check=True)
        config = configparser.RawConfigParser(); config.read_string(saved.stdout)
        if config.get(name, "type", fallback="") != kind:
            raise ValueError("Existing connection has a different provider")
        subprocess.run(["rclone", "lsd", name + ":", "--timeout", "20s", "--contimeout", "10s"],
                       capture_output=True, check=True, timeout=60)
        with LOCK:
            STATE.update(remote=name + ":", cloud_label=label, tested=False, phase="cloud")
            persist()
    except Exception:
        with LOCK:
            STATE["cloud_error"] = f"{label} sign-in or access check did not finish. Existing credentials were preserved. Try again."
    finally:
        with LOCK:
            STATE.update(cloud_busy=False, auth_url=None)


class Handler(BaseHTTPRequestHandler):
    def authorized(self):
        return secrets.compare_digest(self.headers.get('X-CloudStick', ''), SESSION_TOKEN)

    def log_message(self, *args):
        pass  # never log request bodies (passwords)

    def send(self, code, payload, kind="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send(403, {"error": "Use the local Setup address"})
        if self.path == "/":
            return self.send(200, (Path(__file__).parent / "setup_app.html").read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            if not self.authorized():
                return self.send(403, {"error": "Enter the setup access code from your installer terminal."})
            with LOCK:
                return self.send(200, dict(STATE, dashboard=dashboard_base()))
        self.send(404, {"error": "not found"})

    def do_POST(self):
        allowed = (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if (host not in allowed or (origin and origin != "http://" + host)
                or not self.authorized()):
            return self.send(403, {"error": "Open Setup directly on this Pi and refresh the page."})
        acquired = False
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 4096:
                return self.send(413, {"error": "Request too large"})
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Invalid request")
            acquired = OPERATION.acquire(blocking=False)
            if not acquired:
                return self.send(409, {"error": "A setup step is already running. Please wait."})
            return self.send(200, self.route(body))
        except (ValueError, json.JSONDecodeError):
            return self.send(400, {"error": "The step could not finish. Check the selection and try again."})
        except Exception:
            return self.send(400, {"error": "The step did not finish. Saved progress was kept; try again."})
        finally:
            if acquired:
                OPERATION.release()

    def route(self, body):
        if STATE.get("done"):
            if self.path == "/api/finish": return {"ok": True, "rebootRequired": True}
            raise ValueError("Setup is complete. Use the software updater for an existing Pi.")
        if STATE["cloud_busy"] and self.path != "/api/pair/status":
            raise ValueError("Finish the current sign-in first")
        if CONFIG.exists() and self.path in ("/api/pair", "/api/cloud", "/api/local-only"):
            raise ValueError("Resume installation before changing pairing or cloud settings")
        key = device_key()
        base = dashboard_base()
        if self.path == "/api/pair":
            result = http_json(base + "/api/public/device/pair", "POST", {"key_hash": key_hash(key)})
            STATE.update(code=result["code"], paired=False)
            persist()
            return result
        if self.path == "/api/pair/status":
            result = http_json(base + "/api/public/device/pair", key=key)
            STATE["paired"] = bool(result.get("claimed"))
            persist()
            return result
        if self.path == "/api/local-only":
            if not STATE["paired"]:
                raise ValueError("Pair with the dashboard first")
            STATE.update(local_only=True, remote=None, cloud_label=None, tested=False)
            persist()
            return {"ok": True}
        if self.path == "/api/cloud":
            if not STATE["paired"]:
                raise ValueError("Pair with the dashboard first")
            provider = body.get("provider")
            if provider not in PROVIDERS:
                raise ValueError("Choose a cloud service")
            STATE["local_only"] = False
            if provider in OAUTH:
                with LOCK:
                    if STATE["cloud_busy"]:
                        raise ValueError("A sign-in is already in progress")
                    STATE.update(cloud_busy=True, cloud_error=None, auth_url=None, tested=False, remote=None, cloud_label=None)
                persist()
                threading.Thread(target=connect_oauth, args=(provider,), daemon=True).start()
                return {"started": True}
            label, name, _ = PROVIDERS[provider]
            url, user, password = body.get("url", "").strip(), body.get("user", "").strip(), body.get("password", "")
            if not valid_webdav_url(url):
                raise ValueError("Use the full https:// address of your WebDAV / Synology folder")
            if not password:
                raise ValueError("Password is required")
            obscured = subprocess.run(["rclone", "obscure", "-"], input=password, capture_output=True, text=True, check=True).stdout.strip()
            location = subprocess.run(["rclone", "config", "file"], capture_output=True, text=True, check=True).stdout.splitlines()
            save_webdav(Path(location[-1]), name, url, user, obscured)
            STATE.update(remote=name + ":", cloud_label=label, tested=False)
            persist()
            return {"connected": True}
        if self.path == "/api/test":
            if not STATE["paired"] or not STATE["remote"]:
                raise ValueError("Pair the dashboard and connect cloud storage first")
            STATE["tested"] = synthetic_round_trip(STATE["remote"])
            persist()
            if not STATE["tested"]:
                raise ValueError("Test file came back different. Check the cloud connection.")
            return {"ok": True}
        if self.path == "/api/finish":
            with setup_deployment_lock(SETUP_STATE.parent / "setup-deploy.lock"):
                validate_owned_image()
                if not (STATE["paired"] and (STATE.get("local_only") or STATE["remote"] and STATE["tested"])):
                    raise ValueError("Finish the earlier steps first")
                STATE["phase"] = "installing"
                persist()
                if not CONFIG.exists():
                    write_new_config(CONFIG, key, STATE.get("report_url") or DEFAULT_REPORT_URL, None if STATE.get("local_only") else STATE["remote"])
                # The installer bounds each service call and journals recovery. An outer
                # request timeout must not kill it while it is restoring stopped services.
                subprocess.run(["bash", str(Path(__file__).parent / "install-bundle.sh")], check=True, capture_output=True)
                STATE.update(done=True, phase="complete")
                persist()
                PENDING_KEY.unlink(missing_ok=True)
            return {"ok": True, "rebootRequired": True}
        raise ValueError("Unknown step")


class InstallerController:
    """One validated, fixed install action; browser input cannot select commands or paths."""
    def __init__(self, source, inspect=None, run=subprocess.run, remote=False):
        from release import validate_directory
        from setup_wizard import installation_check
        self.source = Path(source).resolve()
        validate_directory(self.source)
        self.remote = remote
        self.inspect = inspect or (lambda: installation_check(remote=remote))
        self.run = run
        self.lock = threading.RLock()
        self.status = "review"
        self.error = None
        self.mode = None
        self.approved_review = None
        self.closing = False

    def snapshot(self):
        with self.lock:
            try:
                report = self.inspect()
            except Exception:
                report = {"mode": "blocked", "ready": False, "checks": [], "missingPackages": [],
                          "blockers": ["The Pi check could not finish. No installation was started."],
                          "installedVersion": "Not reported", "availableVersion": "Not reported"}
            review = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
            return dict(report, screen="installer", status=self.status, error=self.error,
                        operationMode=self.mode, reviewId=review, dashboard=dashboard_base())

    def start(self, body):
        with self.lock:
            if self.closing or self.status in ("running", "complete"):
                raise ValueError("An installation is already running or complete")
            report = self.snapshot()
            if (not report["ready"] or body.get("reviewId") != report["reviewId"]
                    or body.get("approved") is not True
                    or (report["mode"] in ("fresh", "resume") and body.get("usbDisconnected") is not True)):
                raise ValueError("Review the current Pi checks and confirm before continuing")
            self.mode = report["mode"]
            self.approved_review = report["reviewId"]
            self.status, self.error = "running", None
        # One worker, no queue; retries require a new explicit click after failure.
        threading.Thread(target=self.apply).start()
        return {"started": True}

    def close(self, end_session=False):
        with self.lock:
            if self.status == 'running':
                raise ValueError('An installation is running')
            shutdown = not (self.remote and not end_session)
            if shutdown:
                self.closing = True
            return shutdown

    def apply(self):
        try:
            from release import validate_directory
            validate_directory(self.source)
            result = self.inspect()
            if (not result["ready"] or result["mode"] != self.mode
                    or hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() != self.approved_review):
                raise ValueError("Installation changed after review")
            self.run(["bash", str(self.source / "install-app.sh"), "--apply-remote" if self.remote else "--apply"],
                     check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with self.lock:
                self.status = "complete"
        except Exception:
            # Raw apt/rclone/process output must never reach the browser.
            with self.lock:
                self.status = "failed"
                self.error = "Installation did not finish. Saved data and recovery records were kept. Recheck the Pi before retrying; do not delete its image or configuration."


class InstallerHandler(Handler):
    def do_GET(self):
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send(403, {"error": "Use the local installer address"})
        if self.path == "/api/state":
            if not self.authorized():
                return self.send(403, {"error": "Enter the setup access code from your installer terminal."})
            return self.send(200, self.server.controller.snapshot())
        if self.path == '/api/ready':
            return self.send(200, {'screen': 'installer'})
        if self.path == "/":
            return self.send(200, (Path(__file__).parent / "setup_app.html").read_bytes(), "text/html; charset=utf-8")
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        super().do_POST()
        if getattr(self, "close_after_reply", False):
            threading.Thread(target=self.server.shutdown).start()

    def route(self, body):
        if self.path == "/api/install":
            return self.server.controller.start(body)
        if self.path == "/api/close":
            self.close_after_reply = self.server.controller.close(body.get('endSession') is True)
            return {"ok": True}
        raise ValueError("Unsupported installer action")


def open_installer_browser(port=None):
    """Use the desktop account for a native window or an existing capable browser."""
    import pwd
    from setup_desktop import window_command, launch_window
    name = os.environ.get("SUDO_USER")
    account = pwd.getpwnam(name) if name and name != "root" else pwd.getpwuid(1000)
    command = window_command(PORT if port is None else port)
    if not command or account.pw_uid == 0 or not Path(account.pw_dir).is_dir():
        raise ValueError("Run the installer from the Pi Desktop session")
    env = dict(os.environ, DISPLAY=os.environ.get("DISPLAY", ":0"),
               WAYLAND_DISPLAY=os.environ.get("WAYLAND_DISPLAY", "wayland-0"),
               XDG_RUNTIME_DIR=f"/run/user/{account.pw_uid}", HOME=account.pw_dir)
    launch_window(PORT if port is None else port, account, env)


def terminal_review(controller, ask=None, sleep=None):
    """Bootstrap the same approved action when neither Tk nor a capable browser exists."""
    import time
    sleep = sleep or time.sleep
    if ask is None:
        # The verified curl/bootstrap path deliberately disconnects stdin. Read
        # only the controlling terminal, never consume installer shell input.
        try:
            with open('/dev/tty', 'r') as reader, open('/dev/tty', 'w', buffering=1) as writer:
                def prompt(message):
                    writer.write(message)
                    writer.flush()
                    return reader.readline()
                return terminal_review(controller, prompt, sleep)
        except OSError:
            raise ValueError('Open the installer in a Pi Desktop Terminal to review changes.') from None
    report = controller.snapshot()
    print('\nCloudStick installer — check this Pi before making changes')
    for check in report['checks']:
        print(('OK: ' if check['ok'] else 'Attention: ') + check['label'] + ' — ' + check['detail'])
    print('Missing programs: ' + (', '.join(report['missingPackages']) or 'none'))
    if not report['ready']:
        raise ValueError('Pi checks need attention. Nothing was installed.')
    mode = report['mode']
    if mode == 'fresh':
        print('Create a NEW 4 GB CLOUDSTICK drive and back up boot settings. Install NetSurf and make it the default; previous browser associations are saved. No other browser is removed. Pairing and cloud sign-in follow in a small setup window.')
    elif mode == 'resume':
        print('Resume the owned image and saved steps. Install NetSurf if missing and save previous browser associations before making it the default.')
    else:
        print('Update application software only. Preserve USB image, history, queue, settings and cloud sign-in. App services may restart; the USB gadget is not restarted.')
    disconnected = mode == 'update'
    if mode != 'update':
        disconnected = ask('Data port nearest HDMI empty, with separate power connected? Type yes: ').strip().lower() == 'yes'
    approved = ask('Approve the changes listed above? Type yes, or Enter to cancel: ').strip().lower() == 'yes'
    if not approved or not disconnected:
        raise ValueError('Cancelled before installation')
    controller.start({'reviewId': report['reviewId'], 'approved': True, 'usbDisconnected': disconnected})
    print('Installing. Keep this terminal open and the Pi powered.')
    while controller.status == 'running':
        sleep(.5)
    if controller.status != 'complete':
        raise ValueError(controller.error)
    print('Software step complete. Saved data and recovery records are retained.')


def close_idle_remote_session(client, progress=SETUP_STATE):
    """Keep installs and unfinished pairing/cloud work available for reconnect."""
    state = client.request()
    if state.get('status') not in ('review', 'failed', 'complete'):
        return False
    if state.get('status') == 'complete' and state.get('operationMode') in ('fresh', 'resume'):
        try:
            if progress.stat().st_size > 65536:
                return False
            saved = json.loads(progress.read_text())
            validate_setup_state(saved)
            if not saved.get('done'):
                return False
        except (OSError, ValueError):
            return False
    client.request('/api/close', {'endSession': True})
    return True


def remote_installer(source, root=Path('/'), run=subprocess.run, sleep=None):
    """Persist a validated candidate and run its review independently of SSH loss."""
    import signal
    import tempfile
    import time
    from release import FILES, validate_directory
    from installer import sync_path
    from setup_desktop import LocalClient
    sleep = sleep or time.sleep
    root, source = Path(root), Path(source)
    if root != Path('/') and run is subprocess.run:
        raise ValueError('A simulated root requires an injected service runner')
    manifest = validate_directory(source)
    identity = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    parent = root/'var/cloudstick/installer-sessions'
    durable_mkdir(parent)
    destination = parent/identity
    description = 'CloudStick installer ' + identity
    unit = 'cloudstick-installer.service'
    desktop_user = 'fixture-user'
    if root == Path('/'):
        import pwd
        name = os.environ.get('SUDO_USER')
        account = pwd.getpwnam(name) if name and name != 'root' else pwd.getpwuid(1000)
        if account.pw_uid == 0 or not Path(account.pw_dir).is_dir():
            raise ValueError('A normal Pi account is required')
        desktop_user = account.pw_name
    def command(args, check=True):
        return run(args, check=check, capture_output=True, text=True, timeout=30)
    def active():
        return command(['systemctl', 'is-active', '--quiet', unit], False).returncode == 0
    def current_description():
        result = command(['systemctl', 'show', unit, '--property=Description', '--value'], False)
        return result.stdout.strip() if result.returncode == 0 else ''
    def owned():
        return current_description() == description
    with setup_deployment_lock(parent/'session.lock'):
        if active():
            previous_description = current_description()
            match = re.fullmatch(r'CloudStick installer ([0-9a-f]{64})', previous_description)
            if not match:
                raise ValueError('Another installer is active. Finish that session before changing versions.')
            previous = parent/match.group(1)
            if previous.is_symlink():
                raise ValueError('Linked installer cache needs review')
            saved = validate_directory(previous)
            if b'\nACCESS_PROTOCOL = 1\n' not in (previous/'setup_app.py').read_bytes():
                raise ValueError('Active installer uses an older access protocol. Close it before using this release.')
            if hashlib.sha256(json.dumps(saved, sort_keys=True).encode()).hexdigest() != match.group(1):
                raise ValueError('Active installer identity changed; nothing was replaced')
            # Reattach to its already running, validated release. Do not execute
            # old scripts, replace its source or force an upgrade mid-session.
            description = previous_description
        else:
            if destination.is_symlink():
                raise ValueError('Linked installer cache needs review')
            if destination.exists():
                if validate_directory(destination) != manifest:
                    raise ValueError('Saved installer changed; nothing was replaced')
            else:
                # A lost SSH connection can leave a partial staging directory,
                # never a misleading final cache. Retain that evidence and retry
                # in a different private staging directory on the next launch.
                staged = Path(tempfile.mkdtemp(prefix='.staging-', dir=parent))
                for name in (*FILES, 'manifest.json'):
                    atomic_write(staged/name, (source/name).read_bytes())
                validate_directory(staged)
                sync_path(staged, directory=True)
                os.rename(staged, destination)
                sync_path(parent, directory=True)
            command(['systemd-run', '--unit=cloudstick-installer', '--collect',
                     '--description=' + description, '--property=UMask=0077', '--property=Type=exec',
                     '--property=WorkingDirectory=' + str(destination),
                     '--setenv=SUDO_USER=' + desktop_user,
                     '--setenv=CLOUDSTICK_REPORT_URL=' + DEFAULT_REPORT_URL,
                     '/usr/bin/python3', str(destination/'setup_app.py'), '--installer', str(destination), '--remote-ui'])
    # Keep the SSH forwarding session alive. Its loss never kills the install unit.
    def disconnected(*_):
        raise SystemExit(0)
    previous = {}
    if root == Path('/'):
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, disconnected)
    try:
        print('CloudStick setup is ready on your computer. Keep this connection open. Reconnect with the same launcher if Wi-Fi drops.', flush=True)
        if root == Path('/'):
            print('Setup access code (paste into the browser; keep private): ' + SESSION_TOKEN, flush=True)
        while active():
            sleep(2)
    finally:
        if root == Path('/'):
            # Close only an idle installer we own. A running install stays alive
            # for a later reconnect, with its staged source and journal intact.
            try:
                if active() and owned():
                    close_idle_remote_session(LocalClient(8766))
            except Exception:
                pass
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def main():
    import sys
    global PORT, SESSION_TOKEN
    SESSION_TOKEN = initialize_access()
    if len(sys.argv) == 3 and sys.argv[1] == '--remote-installer':
        if os.geteuid() != 0:
            raise SystemExit('Run the downloaded installer with normal sudo authentication')
        remote_installer(sys.argv[2])
        return
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--installer":
        if os.geteuid() != 0:
            raise SystemExit("Run the installer with sudo from the Pi Desktop")
        PORT = 8766
        if len(sys.argv) == 4 and sys.argv[3] != '--remote-ui':
            raise SystemExit('Unsupported installer option')
        remote = len(sys.argv) == 4
        controller = InstallerController(sys.argv[2], remote=remote)
        if not remote:
            print('Setup access code (paste into the browser if asked; keep private): ' + SESSION_TOKEN, flush=True)
        from setup_desktop import window_command
        try:
            server = ThreadingHTTPServer(("127.0.0.1", PORT), InstallerHandler)
        except OSError:
            raise SystemExit("The local installer port is in use. Finish the existing window before trying again.")
        server.controller = controller
        try:
            if not remote and window_command(PORT) is None:
                terminal_review(controller)
                if controller.mode != 'update':
                    open_installer_browser(8765)
                return
            if not remote:
                open_installer_browser()
            print(f"CloudStick installer: http://127.0.0.1:{PORT} — review the checks on this Pi.", flush=True)
            server.serve_forever()
        finally:
            server.server_close()
        return
    resume_state()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, ValueError) else 'Keep saved data and reconnect with the computer launcher, or reopen Setup locally.'
        raise SystemExit('Setup stopped: ' + message) from None
