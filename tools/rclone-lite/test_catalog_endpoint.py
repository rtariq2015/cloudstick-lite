import base64
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import socketserver
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import catalog_endpoint as ep
from catalog_gui_fixture import InventoryCatalog, PINS
import current_inventory
from historical_browse_proof import identity

SECRET = b"Basic "+base64.b64encode(b"test:synthetic-test-only-password")
SCAN = ep.BASE+"scan.txt"
RENAMED = ep.BASE+"renamed.txt"


class Sink(io.BytesIO):
    sendall = io.BytesIO.write


def call(key="", *, method=b"GET", extra=b"", auth=SECRET, load=ep.model, guard=lambda: None, with_code=False):
    wire = method+b" "+(ep.PREFIX+key).encode()+b" HTTP/1.1\r\nHost: "+ep.HOST.encode()
    sink = Sink()
    code = ep.request(io.BytesIO(wire+b"\r\nAuthorization: "+auth+b"\r\n"+extra+b"\r\n"),sink,SECRET,load,guard=guard)
    header, body = sink.getvalue().split(b"\r\n\r\n",1)
    result = int(header.split()[1]), header, body
    return (*result, code) if with_code else result


class EndpointTests(unittest.TestCase):
    def setUp(self):
        s = self.stack = ExitStack()
        self.addCleanup(s.close)
        self.base = Path(s.enter_context(tempfile.TemporaryDirectory()))
        self.root = self.base/"versions"
        self.root.mkdir(mode=0o700)
        published = self.base/"published"
        published.mkdir(mode=0o700)
        self.state = self.base/"state.db"
        self.writer = sqlite3.connect(self.state)
        s.callback(self.writer.close)
        self.writer.execute("CREATE TABLE versions(path TEXT,n INTEGER,local TEXT,size INTEGER,"
                            "sha256 TEXT,capture_id TEXT,captured_at REAL,PRIMARY KEY(path,n))")
        self.writer.commit()
        self.inv = InventoryCatalog(self.base/"inventory.db")
        s.callback(self.inv.close)
        s.enter_context(patch.object(ep.live,"DATABASE",self.state))
        s.enter_context(patch.object(ep.live,"RETAINED",self.root))
        s.enter_context(patch.object(current_inventory,"RETAINED",self.root))
        s.enter_context(patch.object(ep.history.audit,"HISTORY",published))
        s.enter_context(patch.object(os,"fstatvfs",return_value=Mock(f_flag=os.ST_RDONLY)))
        selection = dict(schema_version=1, mode="production", database=str(self.state),
                         retained_root=str(self.root), retained_identity=list(identity(self.root.stat())),
                         catalog_identity=list(identity(self.state.stat())), after_rowid=0)
        s.enter_context(patch.object(ep.live,"root_file",return_value=json.dumps(selection)))

        @contextmanager
        def readers():
            with ExitStack() as close:
                pair = []
                for path in (self.base/"inventory.db",self.state):
                    db = sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)
                    close.callback(db.close)
                    pair.append(db)
                yield pair
        s.enter_context(patch.object(ep,"databases",readers))

    def add(self,path,n,data):
        leaf = self.root/Path(path).parent/f"v{n}_{Path(path).name}"
        leaf.parent.mkdir(parents=True,exist_ok=True)
        for parent in leaf.parents:
            if parent == self.root:
                break
            parent.chmod(0o700)
        leaf.write_bytes(data)
        leaf.chmod(0o444)
        self.writer.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
            (path,n,str(leaf),len(data),hashlib.sha256(data).hexdigest(),Path(path).stem+str(n),1234))
        self.writer.commit()
        return leaf

    def observe(self, path=None, n=None):
        self.inv.begin()
        if path:
            self.inv.add(path,size=len(ep.V1),settled=n is not None,captured_n=n)
        self.inv.finish()

    def test_missing_pending_empty_and_unavailable_distinct(self):
        self.assertEqual(call("Current/")[0],503)
        self.assertIn(b"No completed scan available",call("Status/")[2])
        self.observe()
        self.assertEqual(call("Current/")[0],200)
        self.observe(SCAN)
        status = json.loads(call("status.json")[2])
        self.assertEqual((status["current_unavailable"], status["current_unsettled"]), (1,1))
        self.assertEqual(call("Current/")[0],503)
        self.add(SCAN,1,b"X"*len(ep.V1))
        self.observe(SCAN,1)
        view, counts = ep.model()
        self.assertFalse(view.files)
        self.assertEqual((counts["history_recorded"],counts["history_downloadable"]),(1,0))

    def test_refresh_replace_rename_and_held_history(self):
        self.add(SCAN,1,ep.V1)
        self.add("outside.bin",1,ep.V1)
        self.observe(SCAN,1)
        first, counts = ep.model()
        self.assertEqual(counts["history_recorded"],1)
        c1,h1 = sorted(first.files)
        self.assertEqual(call(c1)[2],ep.V1)
        self.assertEqual(call(h1)[2],ep.V1)
        self.assertNotIn("outside",repr(first.files))
        self.add(SCAN,2,ep.V2)
        self.observe(SCAN,2)
        self.assertEqual(call(c1)[0],409)
        self.assertEqual(call(h1)[2],ep.V1)
        second,_ = ep.model()
        c2 = next(k for k in second.files if k.startswith("Current/"))
        self.assertEqual(call(c2,extra=b"Range: bytes=0-42\r\n")[0],206)
        self.assertEqual(call(c2,method=b"HEAD")[2],b"")
        self.add(RENAMED,1,ep.V2)
        self.observe(RENAMED,1)
        self.assertEqual(call(c2)[0],409)
        third,_ = ep.model()
        c3 = next(k for k in third.files if k.startswith("Current/"))
        self.assertTrue(c3.endswith("~renamed.txt"))
        self.assertEqual(call(c3)[2],ep.V2)
        self.assertEqual(call(h1)[2],ep.V1)
        broad,_ = ep.model(qualification=False)
        self.assertTrue(any(k.endswith("~outside.bin") for k in broad.files))

    def test_attachment_uses_original_encoded_basename(self):
        name = "résumé #1's.txt"
        self.add("folder/"+name,1,ep.V1)
        self.writer.execute("UPDATE versions SET capture_id='synthetic'")
        self.writer.commit()
        self.observe()
        load = lambda: ep.model(qualification=False)
        key, = load()[0].files
        status, headers, body = call(ep.quote(key),load=load)
        self.assertEqual((status,body),(200,ep.V1))
        self.assertNotIn(b"Content-Disposition:",call(ep.quote(key),method=b"HEAD",load=load)[1])
        self.assertIn(b"Content-Disposition: attachment; filename*=UTF-8''r%C3%A9sum%C3%A9%20%231%27s.txt\r\n",headers)

    def test_original_and_wire_directory_collisions_refused(self):
        self.add("folder",1,ep.V1)
        self.observe()
        load = lambda: ep.model(qualification=False)
        key, = load()[0].files
        for directory in (key.rpartition("/")[2], "folder"):
            with self.subTest(directory=directory):
                self.add(directory+"/child",1,ep.V1)
                self.assertEqual(call("History/",load=load)[0],503)
                self.writer.execute("DELETE FROM versions WHERE path=?", (directory+"/child",))
                self.writer.commit()

    def test_tampered_small_payload_withheld(self):
        leaf = self.add(SCAN,1,ep.V1)
        self.observe(SCAN,1)
        key = next(iter(ep.model()[0].files))
        leaf.chmod(0o644)
        leaf.write_bytes(b"z"*len(ep.V1))
        leaf.chmod(0o444)
        status, _, body, code = call(key,with_code=True)
        self.assertEqual((status,code),(503,None))
        self.assertNotIn(b"zz",body)

    def test_credential_mode_has_fixed_code(self):
        path = self.base/"catalog-basic"
        path.write_bytes(SECRET)
        path.chmod(0o600)
        with patch.dict(os.environ,CREDENTIALS_DIRECTORY=str(self.base)), \
                patch.object(ep.live,"private_parent",return_value=os.open(self.base,os.O_RDONLY)), \
                patch.object(os,"fstat",return_value=Mock(st_uid=0,st_mode=0o100600,
                                                        st_nlink=1,st_size=len(SECRET))):
            with self.assertRaises(ep._InvalidCredential) as refused:
                ep.credential()
        self.assertEqual(refused.exception.code,63)

    def test_model_and_guard_refusals_are_handled_and_private(self):
        for kwargs in ({"load":Mock(side_effect=ValueError("private-marker"))},
                       {"guard":Mock(side_effect=OSError("private-marker"))}):
            status, headers, body, code = call(with_code=True, **kwargs)
            self.assertEqual((status,code),(503,None))
            self.assertNotIn(b"private-marker", headers+body)
        self.assertIsNone(call(auth=b"wrong",with_code=True)[-1])

    def test_source_watch_refuses_before_model_or_after_collection(self):
        with self.assertRaises(ValueError):
            ep.main()
        load = Mock(side_effect=AssertionError)
        failed = Mock(side_effect=ValueError("rotated"))
        self.assertEqual(call(load=load,guard=failed)[0],503)
        load.assert_not_called()
        guard = Mock(side_effect=[None, ValueError("overflow")])
        self.assertEqual(call("status.json",guard=guard)[0],503)

    def test_final_chunk_watch_failure_is_detectable_truncation(self):
        data = b"x"*65536+b"last"
        self.add("large.bin",1,data)
        self.observe()
        load = lambda: ep.model(qualification=False)
        key, = load()[0].files
        # Before/after model, before headers, before first chunk, before final.
        guard = Mock(side_effect=[None,None,None,None,ValueError("rotated")])
        status,header,body,code = call(key,load=load,guard=guard,with_code=True)
        self.assertEqual((status,code),(200,None))
        self.assertIn(b"Content-Length: 65540",header)
        self.assertEqual(body,data[:-4])

    @unittest.skipUnless(os.environ.get("CATALOG_FIXTURE_RCLONE"), "supply pinned native binary")
    def test_native_http_lists_then_reads_bound_path(self):
        binary = Path(os.environ["CATALOG_FIXTURE_RCLONE"])
        self.add(SCAN,1,ep.V1)
        self.observe(SCAN,1)
        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                ep.request(self.rfile,self.request,SECRET,guard=lambda: None)
        with binary.open("rb") as source, socketserver.TCPServer(("127.0.0.1",0),Handler) as server:
            self.assertIn(hashlib.file_digest(source,"sha256").hexdigest(), PINS)
            host = f"127.0.0.1:{server.server_address[1]}"
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                with patch.object(ep,"HOST",host):
                    def run(command,path):
                        return subprocess.check_output([f"/proc/self/fd/{source.fileno()}",command,
                            ":http:"+path,"--http-url","http://"+host+ep.PREFIX,"--config","/dev/null",
                            "--retries","1","--low-level-retries","1"],pass_fds=(source.fileno(),),
                            timeout=8,stderr=subprocess.DEVNULL,
                            env={"HOME":str(self.base),"RCLONE_HTTP_HEADERS":"Authorization,"+SECRET.decode()})
                    self.assertEqual(set(run("lsf","").splitlines()), {b"Current/",b"History/",b"Status/"})
                    self.assertIn(b"Completed scan available/", run("lsf","Status/"))
                    parent = "Current/"+ep.BASE
                    leaf = run("lsf",parent).decode().strip()
                    self.assertRegex(leaf,r"^@[0-9a-f]{64}~scan\.txt$")
                    self.assertEqual(run("cat",parent+leaf),ep.V1)
            finally:
                server.shutdown()
                worker.join()

    def test_authorization_and_grammar_before_catalog(self):
        load = Mock(side_effect=AssertionError)
        self.assertEqual(call(auth=b"wrong",load=load)[0],401)
        self.assertEqual(call(method=b"POST",load=load)[0],405)
        for key in ("%2e%2e","a%2fb","Current?path=x"):
            self.assertEqual(call(key,load=load)[0],400)
        self.assertEqual(call(extra=b"Authorization: wrong\r\n",load=load)[0],400)
        load.assert_not_called()


class SQLiteBoundaryTests(unittest.TestCase):
    def test_wal_needs_both_companions_and_no_rollback_journal(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as s:
            root = Path(temp)
            for name in ("inventory.db", "state.db"):
                db = sqlite3.connect(root/name)
                s.callback(db.close)
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE items(id)")
                db.commit()
            actual = os.fstat
            def root_owned(fd):
                info = actual(fd)
                return Mock(st_mode=info.st_mode & ~0o022, st_uid=0, st_nlink=info.st_nlink,
                            st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size)
            s.enter_context(patch.object(os,"fstat",side_effect=root_owned))
            s.enter_context(patch.object(os,"fstatvfs",return_value=Mock(f_flag=os.ST_RDONLY)))
            s.enter_context(patch.object(ep.live,"DATABASE",root/"state.db"))
            with ep.databases() as pair:
                self.assertEqual(len(pair),2)
            journal = root/"inventory.db-journal"
            journal.touch()
            with self.assertRaises(ValueError), ep.databases():
                self.fail()
            journal.unlink()
            wal = root/"inventory.db-wal"
            saved = root/"saved-wal"
            wal.rename(saved)
            try:
                with self.assertRaises(ValueError), ep.databases():
                    self.fail()
                wal.write_bytes(b"incomplete")
                with self.assertRaises(ValueError), ep.databases():
                    self.fail()
            finally:
                saved.replace(wal)
