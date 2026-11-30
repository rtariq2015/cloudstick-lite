"""Measured file IO and rclone operations; no credentials or database access."""
import hashlib
import json
import math
import os
import queue
import subprocess
import threading
import time


def clean_stats(data):
    if not isinstance(data, dict):
        return {}
    return {k: v for k in ('bytes', 'totalBytes', 'speed', 'eta')
            if isinstance((v := data.get(k)), (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0}


def hashes_measured(path, progress):
    sha, md5 = hashlib.sha256(), hashlib.md5()
    total, done = os.path.getsize(path), 0
    with open(path, 'rb') as source:
        progress(0, total)
        for block in iter(lambda: source.read(1 << 20), b''):
            sha.update(block); md5.update(block); done += len(block)
            progress(done, total)
    return sha.hexdigest(), md5.hexdigest()


def copy_measured(source, destination, progress):
    total, done = os.path.getsize(source), 0
    # Exclusive create: a pre-existing preserved version is never overwritten.
    with open(source, 'rb') as src, open(destination, 'xb') as dst:
        progress(0, total)
        for block in iter(lambda: src.read(1 << 20), b''):
            dst.write(block); done += len(block); progress(done, total)
        dst.flush(); os.fsync(dst.fileno())


def measured_command(args, progress, heartbeat, timeout):
    messages = queue.Queue(maxsize=100)
    # Only checksum output is collected; transfer diagnostics aren't logged or returned.
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    output = []

    def stderr_reader():
        for line in proc.stderr:
            try:
                record = json.loads(line)
                stats = clean_stats(record.get('stats')) if isinstance(record, dict) else {}
                if stats:
                    try: messages.put_nowait(stats)
                    except queue.Full: pass
            except (ValueError, TypeError): pass

    def stdout_reader():
        # md5sum output is tiny; bounded to prevent memory growth.
        for line in proc.stdout:
            if sum(map(len, output)) < 8192: output.append(line[:8192])

    threads = [threading.Thread(target=stderr_reader, daemon=True), threading.Thread(target=stdout_reader, daemon=True)]
    for thread in threads: thread.start()
    started = time.monotonic()
    try:
        while proc.poll() is None:
            if time.monotonic() - started > timeout: raise TimeoutError('operation timed out')
            try: progress(messages.get(timeout=0.25))
            except queue.Empty: pass
            heartbeat()
        for thread in threads: thread.join(timeout=2)
        while not messages.empty(): progress(messages.get_nowait())
        return proc.returncode, ''.join(output)
    finally:
        if proc.poll() is None: proc.kill(); proc.wait()
        for stream in (proc.stdout, proc.stderr): stream.close()
