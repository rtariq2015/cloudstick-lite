"""Read-only Files adapter for one held inventory generation and eligible history."""
from dataclasses import dataclass
import hashlib
from html import escape
import json
from urllib.parse import quote

from export_committed import _parts
from historical_eligibility import private_listing, selected_source
from selected_transfer import stream_selected


@dataclass(frozen=True)
class File:
    path: str
    version: int
    capture: str
    size: int
    digest: str | None
    timestamp: float | None


class CatalogFiles:
    def __init__(self, snapshot, history, select=selected_source, *, bound_digests=None):
        self.select = select
        self.bound = bound_digests is not None
        self.files = {}
        self.directories = {"", "Current", "History"}
        self.path_bytes = 0
        eligible = {(item.capture_id, item.path, item.version, item.size) for item in history}
        for entry in snapshot.entries:
            path = "Current/" + entry.path
            if entry.kind == "directory":
                self.directory(path)
            elif entry.capture:
                ref = entry.capture
                if ((ref.capture_id, entry.path, ref.version, ref.size) not in eligible
                        or self.bound and bound_digests.get(ref.capture_id) != ref.sha256):
                    continue
                self.add(path, File(entry.path, ref.version, ref.capture_id, ref.size, ref.sha256,
                                    None if entry.modified_at is None else entry.modified_at / 1000))
        for item in history:
            self.add(f"History/v{item.version}/{item.path}",
                     File(item.path, item.version, item.capture_id, item.size,
                          bound_digests[item.capture_id] if self.bound else None, item.captured_at))
        # A tokenized leaf has a wire name and an original GUI display name.
        if any(key.rpartition("/")[0] + "/" + item.path.rpartition("/")[2] in self.directories
               for key, item in self.files.items()):
            raise ValueError("ambiguous catalog presentation")
        if self.directories.intersection(self.files):
            raise ValueError("ambiguous catalog view")

    @classmethod
    def from_snapshot(cls, snapshot):
        return cls(snapshot, private_listing())

    def charge(self, path):
        self.path_bytes += len(path.encode())
        if self.path_bytes > 4 << 20 or len(self.directories) + len(self.files) >= 8192:
            raise ValueError("catalog view exceeds budget")

    def directory(self, path):
        if path not in self.directories:
            self.charge(path)
            self.directories.add(path)

    def add(self, path, file):
        _parts(file.path)
        if self.bound:
            key = [file.path, file.version, file.capture, file.size, file.digest]
            token = hashlib.sha256(json.dumps(key, ensure_ascii=True).encode("ascii")).hexdigest()
            parent, _, leaf = path.rpartition("/")
            path = f"{parent}/@{token}~{leaf}"
        if path in self.files:
            raise ValueError("ambiguous catalog view")
        self.charge(path)
        self.files[path] = file
        components = path.split("/")
        parent = components[0]
        for part in components[1:-1]:
            parent += "/" + part
            self.directory(parent)

    def listing(self, directory):
        if directory not in self.directories:
            raise KeyError(directory)
        links = []
        for entries, suffix in ((self.directories, "/"), (self.files, "")):
            for path in entries:
                parent, _, name = path.rpartition("/")
                if name and parent == directory:
                    links.append(f'<a href="{quote(name, safe="")}{suffix}">{escape(name)}{suffix}</a>')
        return ("<!doctype html>\n" + "\n".join(sorted(links))).encode()

    def download(self, path, begin, write):
        file = self.files[path]
        with self.select(file.capture) as (row, fd, expected):
            if ((row["path"], row["n"], row["size"], row["capture_id"])
                    != (file.path, file.version, file.size, file.capture)
                    or file.digest is not None and file.digest != row["sha256"]):
                raise ValueError("catalog selection changed")
            job = {"capture": file.capture, "size": file.size, "sha256": row["sha256"]}

            def send(seq, chunk):
                if seq == 0:
                    begin(file.size)
                write(chunk)
                return seq + 1

            return stream_selected(job, row, fd, expected, wait_for_credit=lambda: True, send_and_ack=send)
