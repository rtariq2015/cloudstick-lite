#!/usr/bin/env python3
"""Create explicitly synthetic files and a separate test catalog, never a USB image."""

import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


def pdf_bytes():
    text = b"BT /F1 14 Tf 40 100 Td (SYNTHETIC CLOUDSTICK TEST - NOT CLINICAL DATA) Tj ET"
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 180] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length " + str(len(text)).encode() + b" >>\nstream\n" + text + b"\nendstream"]
    data = bytearray(b"%PDF-1.4\n")
    positions = []
    for number, content in enumerate(objects, 1):
        positions.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + content + b"\nendobj\n")
    start = len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in positions:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


def create(root):
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    versions = root / "versions"
    versions.mkdir(mode=0o700)
    database = root / "state.db"
    db = sqlite3.connect(database)
    db.execute("CREATE TABLE versions(path TEXT,n INTEGER,local TEXT,size INTEGER,sha256 TEXT,capture_id TEXT,captured_at REAL)")
    samples = {
        "SYNTHETIC-NOT-CLINICAL.pdf": pdf_bytes(),
        "nested/SYNTHETIC-NOT-CLINICAL.csv": b"sample,value\nsynthetic-a,1\nsynthetic-b,2\n",
        "SYNTHETIC-1MiB.bin": b"CLOUDSTICK-SYNTHETIC-ONLY\n" * 43690 + b"x" * 16,
    }
    # Exact one MiB; this makes later physical size/hash comparisons unambiguous.
    samples["SYNTHETIC-1MiB.bin"] = (samples["SYNTHETIC-1MiB.bin"] + b"x" * (1 << 20))[:1 << 20]
    manifest = []
    for relative, content in samples.items():
        capture = str(uuid.uuid4())
        local = versions / capture
        local.write_bytes(content)
        local.chmod(0o444)
        checksum = hashlib.sha256(content).hexdigest()
        db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
                   (relative, 1, str(local), len(content), checksum, capture, 0.0))
        manifest.append({"path": relative, "size": len(content), "sha256": checksum,
                         "capture_id": capture})
    db.commit()
    db.close()
    database.chmod(0o600)
    (root / "expected.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest
