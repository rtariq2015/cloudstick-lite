import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from historical_browse_proof import signature
from selected_transfer import stream_selected


class SelectedTransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "fixture"
        self.payload = b"x" * 65536 + b"end"
        self.prepare(self.payload)

    def prepare(self, payload):
        if self.path.exists():
            self.path.unlink()
        self.path.write_bytes(payload)
        self.path.chmod(0o444)
        self.fd = os.open(self.path, os.O_PATH | os.O_NOFOLLOW)
        self.addCleanup(os.close, self.fd)
        self.sig = signature(os.fstat(self.fd))
        self.row = dict(path="a/b", n=1, capture_id="fixture", size=len(payload),
                        sha256=hashlib.sha256(payload).hexdigest())
        self.job = dict(capture="fixture", size=len(payload), sha256=self.row["sha256"])
        self.credit = Mock(return_value=True)
        self.ack = Mock(side_effect=lambda seq, chunk: seq+1)

    def transfer(self):
        return stream_selected(self.job, self.row, self.fd, self.sig,
                               wait_for_credit=self.credit, send_and_ack=self.ack)

    def test_partial_last_chunk_and_zero_length_protocol(self):
        self.assertEqual(self.transfer(), len(self.payload))
        self.assertEqual([call.args for call in self.ack.call_args_list],
                         [(0,self.payload[:65536]), (1,b"end")])
        self.prepare(b"")
        self.assertEqual(self.transfer(), 0)
        self.ack.assert_called_once_with(0, b"")

    def test_metadata_refused_before_credit(self):
        for key, value in (("capture","other"),("size",False),("sha256","0"*64)):
            with self.subTest(key=key), patch.dict(self.job, {key:value}), self.assertRaises(ValueError):
                self.transfer()
        self.credit.assert_not_called()

    def test_changed_inode_refused_before_credit(self):
        self.sig = (0,) + self.sig[1:]
        with self.assertRaises(ValueError):
            self.transfer()
        self.credit.assert_not_called()

    def test_credit_required_before_open(self):
        self.credit.return_value = False
        with patch("builtins.open") as opened, self.assertRaises(ValueError):
            self.transfer()
        opened.assert_not_called()
        self.ack.assert_not_called()

    def test_bad_ack_stops_after_first_read(self):
        self.ack.side_effect = lambda *_: False
        with self.assertRaisesRegex(ValueError, "acknowledgement"):
            self.transfer()
        self.ack.assert_called_once_with(0,self.payload[:65536])

    def test_short_read_refuses_without_sending(self):
        with open(self.path,"rb") as real, patch("builtins.open") as opened:
            reader = opened.return_value.__enter__.return_value
            reader.fileno.return_value = real.fileno()
            reader.read.return_value = b""
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.transfer()
            reader.read.assert_called_once_with(65536)
        self.ack.assert_not_called()

    def test_digest_failure_withholds_final_ack(self):
        self.job["sha256"] = self.row["sha256"] = "0"*64
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.transfer()
        self.assertEqual(self.ack.call_count, 1)
