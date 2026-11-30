"""Stream one trusted catalog selection through caller-supplied authorized transport.

The caller keeps the selection context open and supplies its catalog row, O_PATH
descriptor and recorded signature together. The transport owns authentication,
credit waiting, bounded retries of the same bytes, and remote completion.
"""
import fcntl
import hashlib
import os
import stat

from export_committed import _identity
from historical_browse_proof import signature
from historical_eligibility import selected_source


def stream_selected(job, row, fd, expected_signature, *, wait_for_credit, send_and_ack):
    """Return acknowledged byte count. Callbacks return True and the next sequence respectively."""
    item = _identity(row)
    size = item["size"]
    if (job["capture"] != item["capture_id"] or type(job["size"]) is not int
            or job["size"] != size or job["sha256"] != item["sha256"] or size > 50 * 1024 * 1024):
        raise ValueError("selected metadata differs from authorized job")
    info = os.fstat(fd)
    if (not fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_PATH or signature(info) != expected_signature
            or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o444
            or info.st_nlink != 1 or info.st_size != size or info.st_uid != os.geteuid()):
        raise ValueError("invalid retained selection")
    if wait_for_credit() is not True:
        raise ValueError("initial credit required")
    # The kernel resolves our held descriptor. Never reopen a request-supplied path.
    with open(f"/proc/self/fd/{fd}", "rb", buffering=0) as stream:
        digest = hashlib.sha256()
        remaining = size
        sequence = 0
        while True:
            if signature(os.fstat(stream.fileno())) != expected_signature:
                raise ValueError("retained selection changed")
            wanted = min(65536, remaining)
            chunk = stream.read(wanted)
            if len(chunk) != wanted:
                raise ValueError("incomplete retained chunk")
            digest.update(chunk)
            remaining -= wanted
            if not remaining and digest.hexdigest() != item["sha256"]:
                raise ValueError("retained digest mismatch")
            if signature(os.fstat(stream.fileno())) != expected_signature:
                raise ValueError("retained selection changed")
            next_sequence = send_and_ack(sequence, chunk)
            if type(next_sequence) is not int or next_sequence != sequence + 1:
                raise ValueError("invalid acknowledgement")
            if remaining == 0:
                return size
            sequence = next_sequence


def stream_capture(job, *, wait_for_credit, send_and_ack):
    """Select once using the authorized capture ID and hold that selection through the last ACK."""
    with selected_source(job["capture"]) as (metadata, fd, expected_signature):
        return stream_selected(job, metadata, fd, expected_signature,
                               wait_for_credit=wait_for_credit, send_and_ack=send_and_ack)
