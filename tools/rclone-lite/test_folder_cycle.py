"""Synthetic capture through native copy/check. The temporary transport uses a private Unix socket."""
import ast
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid

import backup
from export_committed import export_batch
from folder_backup import Native, pending, transfer

PI = Path(__file__).resolve().parents[2] / "pi"
sys.path.insert(0, str(PI))
from appliance_runtime import committed_ids, SeenCatalog
from inventory_catalog import InventoryCatalog
from progress import copy_measured, hashes_measured


class FolderCycle(unittest.TestCase):
    @unittest.skipUnless(os.getenv("CLOUDSTICK_TEST_RCLONE"), "set CLOUDSTICK_TEST_RCLONE to the pinned native binary")
    def test_capture_outage_and_restarted_copy(self):
        binary = Path(os.environ["CLOUDSTICK_TEST_RCLONE"]).resolve()
        parsed = ast.parse((PI / "cloudstick_service.py").read_text())
        scan = next(n for n in parsed.body if isinstance(n, ast.FunctionDef) and n.name == "scan")
        schema = next(n.value.args[0].value for n in parsed.body if isinstance(n, ast.Expr)
                      and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute)
                      and n.value.func.attr == "executescript")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            usb, retained, published, target = (root / n for n in ("usb", "versions", "published", "remote"))
            for directory in (usb, retained, target):
                directory.mkdir()
            other = target / "already-in-drive.txt"
            other.write_bytes(b"preserve")
            dbpath = root / "state.db"
            inventory = InventoryCatalog(root / "inventory.db")
            try:
                with closing(sqlite3.connect(dbpath)) as db:
                    db.row_factory = sqlite3.Row
                    db.executescript(schema)
                    committed_ids(db)
                    db.commit()
                    now = 0
                    clock = types.SimpleNamespace(time=time.time, monotonic=lambda: now, strftime=time.strftime,
                                                  time_ns=time.time_ns)
                    ns = dict(db=db, time=clock, os=os, json=json, uuid=uuid, QUIET=15, MNT=str(usb),
                              VERS=str(retained), remount=lambda: True, seen=SeenCatalog(db), usb_inventory=None,
                              observed=inventory, last_report=0, hashes_measured=hashes_measured,
                              copy_measured=copy_measured, pulse=lambda *a, **kw: None, event=lambda *a: None,
                              maybe_report=lambda **kw: None)
                    exec(compile(ast.Module(body=[scan], type_ignores=[]), "capture", "exec"), ns)
                    sample = usb / "scan report.bin"
                    payloads = [b"a" * (1 << 20), b"b" * (2 << 20)]
                    for body in payloads:
                        sample.write_bytes(body)
                        ns["scan"]()
                        now += 16
                        ns["scan"]()
                    sample.unlink()
                    ns["scan"]()
                    rows = list(db.execute("select n, capture_id, sha256 from versions order by n"))
                    self.assertEqual([(r["n"], r["sha256"]) for r in rows],
                                     [(n, hashlib.sha256(v).hexdigest()) for n,v in enumerate(payloads, 1)])
            finally:
                inventory.close()
            result = export_batch(dbpath, retained, published, root / "stage", lock_file=root / "export.lock")
            self.assertEqual(result["published"], 2)
            path = root / "transport.sock"
            config = root / "rclone.conf"
            config.write_text("[fixture]\ntype = webdav\nurl = http://localhost\nvendor = other\n"
                              f"unix_socket = {path}\n")
            batch, missing = pending(published, {}, time.monotonic()+15)
            self.assertEqual(missing, 0)
            self.assertEqual(len(batch), 4)
            def send(work):
                work.mkdir()
                native = Native(binary, config, time.monotonic()+25)
                transfer(native, published, "fixture:", batch, work, lambda: None)
            with self.assertRaises(backup.SafeError):
                send(root / "offline")
            self.assertEqual(list(target.iterdir()), [other])
            with subprocess.Popen([binary, "--config", str(config), "serve", "webdav", str(target),
                                   "--addr", "unix://"+str(path)], env={"HOME":d,"PATH":"/usr/bin:/bin"},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as provider:
                try:
                    for _ in range(100):
                        if provider.poll() is not None:
                            self.fail("private fixture transport exited")
                        if path.is_socket():
                            break
                        time.sleep(.02)
                    send(root / "online")
                    for row, body in zip(rows, payloads):
                        remote = target / "History" / row["capture_id"] / "files" / sample.name
                        self.assertEqual(hashlib.sha256(remote.read_bytes()).digest(), hashlib.sha256(body).digest())
                    self.assertEqual(other.read_bytes(), b"preserve")
                    self.assertEqual(pending(published, batch, time.monotonic()+15), ({}, 0))
                finally:
                    provider.terminate()
                    provider.wait(timeout=5)
