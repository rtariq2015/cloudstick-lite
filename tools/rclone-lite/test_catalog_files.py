from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, ProxyHandler

import catalog_gui_fixture as fixture


class CatalogFilesTests(unittest.TestCase):
    def test_selection_is_deferred_and_bound_to_held_capture(self):
        with ExitStack() as stack:
            view = fixture.make_view(stack, Path(stack.enter_context(tempfile.TemporaryDirectory())))
            select = view.select

            @contextmanager
            def wrong_version(capture):
                with select("synthetic-1") as old:
                    yield old

            view.select = wrong_version
            self.assertIn(b"scan%20%231", view.listing("Current/Folder & notes"))
            with self.assertRaises(ValueError):
                view.download("Current/"+fixture.NAME, self.fail, self.fail)
            with self.assertRaises(KeyError):
                view.download("Current/../History/v1/"+fixture.NAME, self.fail, self.fail)

    @unittest.skipUnless(os.environ.get("CATALOG_FIXTURE_RCLONE"), "supply pinned native binary")
    def test_native_owner_and_download(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/"index.html").write_text("<html></html>")
            handoff = root/"login.json"
            with ExitStack() as stack:
                sockets = [stack.enter_context(socket.socket()) for _ in range(2)]
                for sock in sockets:
                    sock.bind(("127.0.0.1", 0))
                ports = [sock.getsockname()[1] for sock in sockets]
            errors = []

            def run():
                try:
                    fixture.serve(Path(os.environ["CATALOG_FIXTURE_RCLONE"]), root, handoff, 3, *ports)
                except Exception as exc:
                    errors.append(exc)

            t = threading.Thread(target=run)
            t.start()
            self.addCleanup(t.join, 12)
            deadline = time.monotonic()+7
            while not handoff.exists() and t.is_alive() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertFalse(errors)
            rec = json.loads(handoff.read_text())
            self.assertEqual(handoff.stat().st_mode & 0o777, 0o600)
            opener = build_opener(ProxyHandler({}))

            def request(url, password, data=None):
                headers = {"Authorization": fixture.basic(password)}
                with opener.open(Request(url, data=data, headers=headers), timeout=3) as response:
                    return response.read()

            def listing(path):
                query = urlencode({"fs":"CatalogFiles:", "remote":path, "opt":'{"noMimeType":true}'})
                return json.loads(request(rec["rc_url"]+"/operations/list?"+query, rec["rc_password"], b""))["list"]

            self.assertEqual({e["Name"] for e in listing("")}, {"Current","History"})
            for parent, payload in (("Current", fixture.PAYLOADS[1]), ("History/v1", fixture.PAYLOADS[0]),
                                    ("History/v2", fixture.PAYLOADS[1])):
                file, = listing(parent+"/Folder & notes")
                self.assertEqual((file["Name"], file["Size"]), (fixture.NAME.split("/")[-1], len(payload)))
                url = rec["gui_url"]+"/files/catalog/"+parent+"/"+quote(fixture.NAME)
                self.assertEqual(hashlib.sha256(request(url, rec["files_password"])).digest(),
                                 hashlib.sha256(payload).digest())
                with self.assertRaises(HTTPError) as error:
                    request(url, secrets.token_hex(12))
                self.assertEqual(error.exception.code, 401)
            with self.assertRaises(HTTPError) as error:
                request(rec["rc_url"]+"/config/dump", rec["files_password"], b"")
            self.assertEqual(error.exception.code, 401)
            t.join(10)
            self.assertFalse(errors or t.is_alive() or handoff.exists())


if __name__ == "__main__":
    unittest.main()
