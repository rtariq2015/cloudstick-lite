import http.server
import http.client
import socket
import subprocess
import sys
from pathlib import Path
import threading
import unittest
import urllib.error
from retained_transfer import ReusableJSONTransport, negotiated_chunk_bytes


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except ConnectionResetError:
            # Refused/oversized replies intentionally close the client socket.
            pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.peers.append(self.client_address)
        if self.path == '/lost':
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            self.connection.close()
            return
        status = 302 if self.path == '/redirect' else 401 if self.path == '/denied' else 200
        body = b'x' * 8193 if self.path == '/oversize' else b'{"next":1}'
        self.send_response(status)
        if self.path == '/redirect':
            self.send_header('Location', '/ok')
        self.send_header('Content-Length', str(len(body)))
        if self.path == '/close':
            self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)


class ReusableTransportTests(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.peers = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)
        self.transport = ReusableJSONTransport([self.url])

    def tearDown(self):
        self.transport.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def send(self, path='/ok'):
        return self.transport.request(self.url + path, b'{}', {'Content-Type': 'application/json'})

    def test_reuses_one_connection_and_releases_it(self):
        for _ in range(20):
            self.assertEqual(self.send(), {'next': 1})
        self.assertEqual(len(set(self.server.peers)), 1)
        self.assertEqual(self.transport.opened, 1)
        self.assertEqual(len(self.transport.connections), 1)
        self.transport.close()
        self.assertEqual(self.transport.connections, {})

    def test_server_close_reconnects_without_replaying(self):
        self.send('/close')
        self.send()
        self.assertEqual(self.transport.opened, 2)
        self.assertEqual(len(self.server.peers), 2)

    def test_lost_ack_is_visible_and_not_replayed_by_transport(self):
        with self.assertRaises(http.client.RemoteDisconnected):
            self.send('/lost')
        self.assertEqual(len(self.server.peers), 1)
        self.assertEqual(self.transport.connections, {})
        self.assertEqual(self.send(), {'next': 1})

    def test_unauthorized_preserves_status_and_closes(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.send('/denied')
        self.assertEqual(caught.exception.code, 401)
        self.assertEqual(self.transport.connections, {})

    def test_redirect_and_oversize_refused_then_new_request_succeeds(self):
        for path in ('/redirect', '/oversize'):
            with self.assertRaises(ValueError):
                self.send(path)
            self.assertEqual(self.transport.connections, {})
        self.assertEqual(self.send(), {'next': 1})

    def test_foreign_origin_rejected_before_connect(self):
        with self.assertRaises(ValueError):
            self.transport.request('http://127.0.0.1:1/ok', b'{}', {})
        self.assertEqual(self.transport.opened, 0)

    def test_rejects_unsafe_endpoints_and_unbounded_origin_set(self):
        for value in ('http://example.com', 'https://user:secret@example.com',
                      'https://example.com/?token=private', 'https://example.com/#x'):
            with self.assertRaises(ValueError):
                ReusableJSONTransport([value])
        with self.assertRaises(ValueError):
            ReusableJSONTransport(['https://a', 'https://b', 'https://c'])


class ComparisonChunkGuardTests(unittest.TestCase):
    def invoke(self, *flags):
        return subprocess.run([sys.executable, str(Path(__file__).with_name('retained_transfer.py')),
            '--root', '/synthetic-never-opened', '--catalog', '/synthetic-never-opened',
            '--url', 'http://127.0.0.1:1', '--stats', '/synthetic-never-created', *flags],
            capture_output=True, text=True, timeout=3)

    def test_larger_appliance_chunks_rejected_before_catalog_or_network_access(self):
        for chunk in ('131072', '262144', '524288', '1048576'):
            result = self.invoke('--appliance', '--chunk-bytes', chunk)
            self.assertEqual(result.returncode, 2)
            self.assertIn('not qualified for appliance operation', result.stderr)
            self.assertNotIn('Traceback', result.stderr)

    def test_unbounded_or_unsupported_chunk_values_are_rejected(self):
        for chunk in ('0', '-1', '65537', '2097152', 'invalid'):
            result = self.invoke('--chunk-bytes', chunk)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn('Traceback', result.stderr)


class NegotiatedChunkTests(unittest.TestCase):
    def test_older_peer_always_uses_64k_and_both_caps_are_required(self):
        for maximum in (65536, 131072, 262144, 524288, 1048576):
            self.assertEqual(negotiated_chunk_bytes({}, maximum), 65536)
            for selected in (65536, 131072, 262144, 524288, 1048576):
                if selected <= maximum:
                    self.assertEqual(negotiated_chunk_bytes({'chunkBytes': selected}, maximum), selected)
                else:
                    with self.assertRaises(ValueError):negotiated_chunk_bytes({'chunkBytes': selected}, maximum)
    def test_invalid_relay_selection_never_falls_through_to_a_source_read(self):
        for selected in (None, True, '131072', 0, 65537, 1048576):
            with self.assertRaises(ValueError):negotiated_chunk_bytes({'chunkBytes': selected}, 524288)
