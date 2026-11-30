"""Foreground synthetic fixture for the pinned upstream GUI. No live-source mode."""
import argparse
import base64
from contextlib import ExitStack, contextmanager
from email.utils import formatdate
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit
from urllib.request import Request, build_opener, ProxyHandler

from catalog_files import CatalogFiles
from current_inventory import current_snapshot
from export_committed import ExportError, _parts
from historical_browse_proof import Version, signature
from live_export import RETAINED

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pi"))
from inventory_catalog import InventoryCatalog
sys.path.pop(0)

PINS = {
    "62e4d3e5432f2c685f1834b8bb342058ff0611c99d048aeb44bb8d8fd611527e",
    "ee07f4d157b53d7b3e4f428aa292b30c1958525eb43afa49291b9b6e988a0ea3",
}
NAME = "Folder & notes/scan #1 [résumé].bin"
PAYLOADS = (b"synthetic first version\n", b"synthetic second version\n")
GUI_PORT = 18765


def make_view(stack, root):
    db = sqlite3.connect(root / "state.db")
    stack.callback(db.close)
    db.execute("CREATE TABLE versions(path TEXT,n INTEGER,size INTEGER,sha256 TEXT,capture_id TEXT,local TEXT)")
    sources = {}
    history = []
    for n, payload in enumerate(PAYLOADS, 1):
        capture = f"synthetic-{n}"
        leaf = root / capture
        leaf.write_bytes(payload)
        leaf.chmod(0o444)
        fd = os.open(leaf, os.O_PATH | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        st = os.fstat(fd)
        row = dict(path=NAME, n=n, size=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
                   capture_id=capture, local=str(RETAINED / capture))
        db.execute("INSERT INTO versions VALUES(:path,:n,:size,:sha256,:capture_id,:local)", row)
        sources[capture] = row, fd, signature(st)
        history.append(Version(NAME, n, capture, 1000+n, st.st_mtime_ns, len(payload)))
    db.commit()
    writer = InventoryCatalog(root / "inventory.db")
    try:
        writer.begin()
        writer.add(NAME, size=len(PAYLOADS[-1]), modified_at=1002000, settled=True, captured_n=2)
        writer.finish()
    finally:
        writer.close()
    with ExitStack() as readers:
        conns = []
        for name in ("inventory.db", "state.db"):
            conn = sqlite3.connect((root/name).as_uri()+"?mode=ro", uri=True)
            readers.callback(conn.close)
            conns.append(conn)
        snapshot = current_snapshot(*conns)

    @contextmanager
    def select(capture):
        yield sources[capture]

    return CatalogFiles(snapshot, history, select)


def basic(password):
    return "Basic " + base64.b64encode(("fixture:"+password).encode()).decode()


class QuietServer(HTTPServer):
    def handle_error(self, request, client_address):
        pass

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(5)
        return sock, addr


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def authorized(self):
        if (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                and hmac.compare_digest(self.headers.get("Authorization", "").encode("latin1"),
                                        self.server.auth.encode())):
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Synthetic Files"')
        self.end_headers()
        return False

    def headers_for(self, size, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")

    def reply(self, data, mime):
        self.headers_for(len(data), mime)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()


def path_key(raw):
    if not raw.startswith("/") or re.search(r"%2f|%5c", raw, re.I):
        raise ValueError()
    key = unquote(raw[1:].removesuffix("/"), errors="strict")
    if key:
        _parts(key)
    return key


class Origin(Handler):
    def do_GET(self):
        if not self.authorized():
            return
        try:
            key = path_key(self.path)
            view = self.server.view
            if key in view.directories:
                self.reply(view.listing(key), "text/html; charset=utf-8")
            elif self.command == "HEAD":
                file = view.files[key]
                self.headers_for(file.size, "application/octet-stream")
                if file.timestamp is not None:
                    self.send_header("Last-Modified", formatdate(file.timestamp, usegmt=True))
                self.end_headers()
            else:
                self.send_error(405)
        except (ValueError, KeyError, RuntimeError, ExportError):
            self.send_error(404)


class GUI(Handler):
    def do_GET(self):
        if not self.authorized():
            return
        started = False

        def begin(size):
            nonlocal started
            started = True
            self.headers_for(size, "application/octet-stream")
            self.send_header("Content-Disposition", "attachment")
            self.send_header("Content-Security-Policy", "sandbox")
            self.end_headers()

        try:
            route = urlsplit(self.path).path
            if route.startswith("/files/catalog/"):
                key = path_key(route[len("/files/catalog"):])
                if self.command == "HEAD":
                    begin(self.server.view.files[key].size)
                else:
                    self.server.view.download(key, begin, self.wfile.write)
            elif route in self.server.assets:
                data, mime = self.server.assets[route]
                self.reply(data, mime)
            elif route.startswith(("/files/", "/assets/")):
                self.send_error(404)
            else:
                self.reply(*self.server.assets["/index.html"])
        except (OSError, KeyError, ValueError, RuntimeError, ExportError):
            if not started:
                self.send_error(404)
            self.close_connection = True


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def serve(binary, dist, handoff, seconds=600, port=GUI_PORT, rc_port=18766):
    if os.geteuid() == 0:
        raise ValueError("unprivileged fixture required")
    parent = handoff.parent
    st = parent.stat()
    if parent.resolve() != parent.absolute() or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ValueError("private login directory required")
    owner_pass = secrets.token_urlsafe(32)
    files_pass = secrets.token_urlsafe(32)
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        view = make_view(stack, root)
        source = stack.enter_context(open(binary, "rb"))
        if hashlib.file_digest(source, "sha256").hexdigest() not in PINS:
            raise ValueError("unexpected native binary")
        origin = stack.enter_context(QuietServer(("127.0.0.1", 0), Origin))
        origin.auth = basic(secrets.token_hex(32))
        origin.view = view
        worker = threading.Thread(target=origin.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(origin.shutdown)
        gui = stack.enter_context(QuietServer(("127.0.0.1", port), GUI))
        gui.timeout = 0.5
        gui.auth, gui.view = basic(files_pass), view
        binary_fd = source.fileno()
        exe = f"/proc/self/fd/{binary_fd}"
        config = root/"rclone.conf"
        config.write_text(f"[CatalogFiles]\ntype = http\nurl = http://127.0.0.1:{origin.server_port}/\n")
        native_env = {"HOME": str(root), "RCLONE_CONFIG_CATALOGFILES_HEADERS": "Authorization,"+origin.auth}
        gui.assets = {}
        for path in [dist/"index.html", *sorted((dist/"assets").glob("*"))]:
            mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html"}.get(path.suffix)
            if mime and path.resolve().is_relative_to(dist.resolve()) and path.stat().st_size <= 8 << 20:
                gui.assets["/"+path.relative_to(dist).as_posix()] = path.read_bytes(), mime
        if "/index.html" not in gui.assets:
            raise ValueError("built GUI required")
        gui_url = f"http://127.0.0.1:{gui.server_port}"
        rc_url = f"http://127.0.0.1:{rc_port}"
        proc = subprocess.Popen(
            [exe, "rcd", "--config", str(config), "--rc-addr", f"127.0.0.1:{rc_port}",
             "--rc-allow-origin", gui_url], pass_fds=(binary_fd,),
            env={**native_env, "RCLONE_RC_USER": "fixture", "RCLONE_RC_PASS": owner_pass},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stack.callback(stop, proc)
        # Check socket ownership before sending even the temporary owner credential.
        deadline = time.monotonic()+5
        while proc.poll() is None and time.monotonic() < deadline:
            owned = set()
            for fd in Path(f"/proc/{proc.pid}/fd").iterdir():
                try:
                    owned.add(os.readlink(fd))
                except FileNotFoundError:
                    pass
            rows = Path("/proc/net/tcp").read_text().splitlines()[1:]
            if any(r[1] == f"0100007F:{rc_port:04X}" and r[3] == "0A"
                   and f"socket:[{r[9]}]" in owned for r in map(str.split, rows)):
                break
            time.sleep(.05)
        else:
            raise RuntimeError("native RC did not bind")
        opener = build_opener(ProxyHandler({}))
        with opener.open(Request(rc_url+"/rc/noopauth", data=b"",
                                 headers={"Authorization": basic(owner_pass)}), timeout=3) as response:
            if json.load(response) != {}:
                raise RuntimeError("native RC login failed")
        record = {"gui_url": gui_url, "rc_url": rc_url, "user": "fixture",
                  "files_password": files_pass, "rc_password": owner_pass}
        with tempfile.NamedTemporaryFile(mode="w", dir=parent) as tmp:
            json.dump(record, tmp)
            tmp.flush()
            os.link(tmp.name, handoff)
            stack.callback(handoff.unlink, missing_ok=True)
        print("Synthetic GUI ready", flush=True)
        end = time.monotonic()+seconds
        while time.monotonic() < end and proc.poll() is None:
            gui.handle_request()
        if proc.poll() is not None:
            raise RuntimeError("native RC stopped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--handoff", type=Path, required=True)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        serve(args.binary, args.dist, args.handoff)
    except KeyboardInterrupt:
        pass
