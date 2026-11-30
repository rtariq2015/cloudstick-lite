#!/usr/bin/env python3
"""CloudStick Pro Pi service.
Watches the USB drive image (read-only), auto-captures files once their size has been
stable for QUIET seconds, keeps immutable versions, uploads to cloud storage with rclone,
marks Verified only after the remote MD5 matches (downloaded when necessary).
Synthetic QA files only. Never logs file contents."""
import hashlib, json, os, shutil, sqlite3, subprocess, time, urllib.request, urllib.error, urllib.parse, configparser
import threading, uuid
from itertools import islice
from appliance_runtime import ThreadDatabase, SeenCatalog, committed_ids, UploadPolicy, UploadsDisabled, durable_json, apply_policy_mailbox
from inventory_catalog import InventoryCatalog
from progress import measured_command, copy_measured, hashes_measured
from desktop_mode import backup_cycle, paused
from upload_guard import UploadQualification, QualificationRefused
# CLOUDSTICK_UPLOAD_POLICY_V1: network work is independent; Off is enforced by uploader.

CFG = configparser.ConfigParser(); CFG.read("/etc/cloudstick/cloudstick.conf"); C = CFG["cloudstick"]
IMG = C.get("image", "/piusb.img"); MNT = "/mnt/cloudstick_ro"
VERS = "/var/cloudstick/versions"; DB = "/var/cloudstick/state.db"
QUIET = C.getint("quiet_seconds", 15); POLL = C.getint("poll_seconds", 10)
REMOTE = C.get("rclone_remote", "gdrive:CloudStick"); URL = C.get("dashboard_url"); KEY = C.get("device_key")
MAX_ATTEMPTS = C.getint("max_attempts", 8); BASE = C.getint("retry_base_seconds", 30)
qualification = UploadQualification()
qualification_error = None
os.makedirs(VERS, exist_ok=True); os.makedirs(MNT, exist_ok=True)

db = sqlite3.connect(DB); db.row_factory = sqlite3.Row
db.executescript("""
create table if not exists versions(path text, n int, captured_at real, size int, sha256 text, md5 text,
  local text, status text default 'queued', attempts int default 0, next_retry real default 0, last_error text,
  primary key(path, n));
create table if not exists events(at real, type text, message text);""")
# Requeue only interrupted work; never replace stored versions.
qualification.requeue(db); db.commit()
committed_ids(db)
db.execute('pragma journal_mode=WAL'); db.close()
db = ThreadDatabase(DB)
policy = UploadPolicy('/var/cloudstick/upload-policy.json',
                      default=C.getboolean('cloud_uploads_enabled', fallback=True), configured=bool(REMOTE))
policy_channel_error = None
report_signal = threading.Event()
observed = InventoryCatalog('/var/cloudstick/inventory.db')
activity = None
telemetry = {}
last_report = 0
network_status = (None, False)
usb_inventory = None


def pulse(stage, done=None, total=None, speed=None, eta=None, row=None, path=None):
    global activity
    t = {"stage": stage, "updatedAt": int(time.time() * 1000)}
    for k, v in (("bytesDone", done), ("bytesTotal", total), ("speedBps", speed), ("etaSeconds", eta)):
        if v is not None: t[k] = v
    if row is not None: telemetry[(row["path"], row["n"])] = t
    elif path is not None: activity = {"name": os.path.basename(path), "folder": os.path.dirname(path) or "/", "telemetry": t}
    maybe_report()


def maybe_report(force=False):
    global last_report
    if force or time.monotonic() - last_report >= 5:
        last_report = time.monotonic()
        report_signal.set()


def event(t, m):
    db.execute("insert into events values(?,?,?)", (time.time(), t, m)); db.commit(); print(t, m, flush=True)

def sh(*a): return subprocess.run(a, capture_output=True, text=True, timeout=120)

def hashes(p):
    s, m = hashlib.sha256(), hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): s.update(b); m.update(b)
    return s.hexdigest(), m.hexdigest()

def remount():
    sh("umount", MNT); open("/proc/sys/vm/drop_caches", "w").write("3")
    return sh("mount", "-o", "ro,loop,noatime", IMG, MNT).returncode == 0  # read-only: host's data is never touched

class CaptureHold:
    """Durable capture hold. H requires recovery; C has no pending publication.

    The control inode stays in place: clearing writes only its pinned descriptor.
    No pathname is unlinked, and no uncertain payload is automatically reconciled.
    """
    def __init__(self, path):
        self.parent, self.name = os.path.split(os.path.abspath(path))
        self.directory = self.fd = None

    def __enter__(self):
        import fcntl
        created = False
        try:
            self.directory = os.open(self.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                self.fd = os.open(self.name, flags | os.O_CREAT | os.O_EXCL, 0o600,
                                  dir_fd=self.directory)
                created = True
            except FileExistsError:
                self.fd = os.open(self.name, flags, dir_fd=self.directory)
                created = False
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.verify()
            if created:
                self.write(b'C')
                os.fsync(self.directory)
            if os.pread(self.fd, 2, 0) != b'C':
                raise RuntimeError('capture held; publication needs recovery review')
            return self
        except BaseException:
            if created and self.fd is not None:
                try:
                    self.write(b'H')
                except BaseException:
                    pass
            self.__exit__(None, None, None)
            raise

    def verify(self):
        import stat
        parent, pinned = os.stat(self.parent, follow_symlinks=False), os.fstat(self.directory)
        opened = os.fstat(self.fd)
        entry = os.stat(self.name, dir_fd=self.directory, follow_symlinks=False)
        if (not stat.S_ISDIR(parent.st_mode)
                or (parent.st_dev, parent.st_ino) != (pinned.st_dev, pinned.st_ino)
                or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino)):
            raise RuntimeError('capture hold identity uncertain; recovery review required')

    def write(self, state):
        self.verify()
        if os.pwrite(self.fd, state, 0) != 1:
            raise OSError('capture hold short write')
        os.fsync(self.fd)
        self.verify()

    def begin(self):
        if os.pread(self.fd, 2, 0) != b'C':
            raise RuntimeError('capture held; publication needs recovery review')
        self.write(b'H')
        os.fsync(self.directory)  # Durable entry before payload publication.

    def clear(self):
        if os.pread(self.fd, 2, 0) != b'H':
            raise RuntimeError('capture hold state uncertain; recovery review required')
        try:
            self.write(b'C')  # Only after a confirmed catalog commit.
        except BaseException:
            # Best effort reassertion; the payload and catalog are already committed.
            try:
                self.write(b'H')
            except BaseException:
                pass
            raise

    def __exit__(self, *unused):
        fd, self.fd = self.fd, None
        directory, self.directory = self.directory, None
        try:
            if fd is not None:
                os.close(fd)
        finally:
            if directory is not None:
                os.close(directory)


seen = SeenCatalog(ThreadDatabase('/var/cloudstick/observations.db'))  # disk-backed size/mtime and monotonic quiet-window observations
def scan():
    import hashlib
    from progress import SourceReadError, source_stat
    global activity, usb_inventory
    if usb_inventory:
        usb_inventory = dict(usb_inventory, complete=False)
    observed.begin()
    try:
        with CaptureHold(DB + '.capture-hold') as hold:
            if not remount(): return
            seen.begin_scan()
            inventory_complete = True
            traversal_complete = True
            now = time.time()
            report_before_scan = last_report
            stable_now = time.monotonic()
            entries, complete, metadata_bytes = [], True, 0
            def incomplete(_):
                nonlocal complete, inventory_complete, traversal_complete
                complete = inventory_complete = traversal_complete = False
            for root, directories, names in os.walk(MNT, onerror=incomplete):
                for directory in directories:
                    full_dir = os.path.join(root, directory)
                    if os.path.islink(full_dir):
                        inventory_complete = False
                        continue
                    try:
                        observed.add(os.path.relpath(full_dir, MNT), kind='directory', settled=True)
                    except ValueError:
                        inventory_complete = False
                for nm in names:
                    full = os.path.join(root, nm); rel = os.path.relpath(full, MNT)
                    if os.path.islink(full):
                        complete = inventory_complete = False
                        continue
                    metadata_safe = not (len(rel) > 1024 or '\\' in rel
                                         or any(ord(c) < 32 or ord(c) == 127 for c in rel))
                    try:
                        st = os.stat(full)
                    except OSError:
                        complete = inventory_complete = False
                        continue
                    key = (st.st_size, st.st_mtime)
                    prev = seen.get(rel)
                    entry = {'path': rel, 'size': st.st_size, 'modifiedAt': int(st.st_mtime * 1000),
                             'settled': bool(prev and prev[:2] == key and stable_now - prev[3] >= QUIET)}
                    try:
                        observed.add(rel, size=entry['size'], modified_at=entry['modifiedAt'], settled=entry['settled'])
                    except ValueError:
                        inventory_complete = False
                    if nm.startswith(".") or rel.startswith("System Volume"):
                        if not prev or prev[:2] != key:
                            seen[rel] = (*key, now, stable_now)
                        continue  # Metadata observed; existing capture exclusions remain unchanged.
                    cost = len(json.dumps(entry).encode()) + 2
                    if metadata_safe and len(entries) < 1000 and metadata_bytes + cost <= 64000:
                        entries.append(entry)
                        metadata_bytes += cost
                    else:
                        complete = False
                    if not prev or prev[:2] != key: seen[rel] = (*key, now, stable_now); continue
                    if stable_now - prev[3] < QUIET: continue
                    copies, copied, commit_started = [], False, False
                    try:
                        sha, md5 = hashes_measured(full, lambda done, total: pulse("reading", done, total, path=rel))
                        last = db.execute("select sha256, n from versions where path=? order by n desc limit 1", (rel,)).fetchone()
                        if last and last["sha256"] == sha:
                            try:
                                observed.add(rel, size=st.st_size, modified_at=entry['modifiedAt'], settled=True, captured_n=last['n'])
                            except ValueError:
                                inventory_complete = False
                            activity = None; continue
                        n = (last["n"] + 1) if last else 1
                        parent = os.path.join(VERS, os.path.dirname(rel))
                        os.makedirs(parent, exist_ok=True)
                        prefix = f"v{n}_{time.strftime('%Y%m%d-%H%M%S')}_{time.time_ns()}_"
                        name = prefix + nm
                        limit = os.pathconf(parent, 'PC_NAME_MAX')
                        if len(os.fsencode(name)) > limit:
                            name = prefix + 'path_' + hashlib.sha256(os.fsencode(rel)).hexdigest()
                            if len(os.fsencode(name)) > limit:
                                raise ValueError('retained filename limit cannot hold capture identity')
                        dst = os.path.join(parent, name)
                        copy_measured(full, dst, lambda done, total: pulse("capturing", done, total, path=rel),
                                      on_created=copies.append)
                        copied = True
                        copies[0].verify()
                        # Verify the actual local snapshot, not just the earlier USB read.
                        local_sha, local_md5 = hashes_measured(copies[0].fd, lambda done, total: pulse("reading", done, total, path=rel))
                        after = source_stat(full)
                        if (local_sha != sha or (after.st_size, after.st_mtime) != key
                                or os.fstat(copies[0].fd).st_size != st.st_size):
                            copies[0].discard()
                            complete = inventory_complete = False
                            entry.update(size=after.st_size, modifiedAt=int(after.st_mtime * 1000), settled=False)
                            seen[rel] = (after.st_size, after.st_mtime, time.time(), time.monotonic())
                            try:
                                observed.add(rel, size=after.st_size, modified_at=int(after.st_mtime * 1000), settled=False)
                            except ValueError:
                                inventory_complete = False
                            activity = None
                            event("failure", "USB changed during capture; waiting for a stable snapshot")
                            continue
                        sha, md5 = local_sha, local_md5
                        copies[0].verify()
                        hold.begin()
                        copies[0].publish()
                        # A named payload is never automatically removed after publication,
                        # including uncertain INSERT/commit outcomes.
                        commit_started = True
                        db.execute("insert into versions(path,n,captured_at,size,sha256,md5,local,capture_id) values(?,?,?,?,?,?,?,?)",
                                   (rel, n, now, st.st_size, sha, md5, dst, str(uuid.uuid4()))); db.commit()
                        hold.clear()
                    except SourceReadError:
                        if commit_started:
                            raise
                        if copied and not commit_started:
                            copies[0].discard()
                        complete = inventory_complete = False
                        activity = None
                        event("failure", "Capture file unavailable; retrying on a later scan")
                        continue
                    except BaseException:
                        if commit_started:
                            # Preserve H and the payload, but release this thread's
                            # failed transaction so other catalog writers can run.
                            try:
                                db.rollback()
                                if db.in_transaction:
                                    raise RuntimeError('capture transaction still active')
                            except BaseException:
                                try:
                                    db.close()
                                except BaseException as cleanup_error:
                                    raise RuntimeError('capture transaction cleanup uncertain; recovery review required') from cleanup_error
                        if copied and not commit_started:
                            copies[0].discard()
                        raise
                    finally:
                        for owned in copies:
                            owned.close()
                    try:
                        observed.add(rel, size=st.st_size, modified_at=entry['modifiedAt'], settled=True, captured_n=n)
                    except ValueError:
                        inventory_complete = False
                    event("capture", f"Captured {nm} v{n} (auto, quiet {QUIET}s)")
                    activity = None; maybe_report(force=True)
            observed.finish(inventory_complete)
            seen.finish_scan(traversal_complete)
            usb_inventory = {'observedAt': int(now * 1000), 'complete': complete, 'entries': entries}
            # If progress published an incomplete scan, publish its completed observation
            # immediately. Quiet scans retain the ordinary reporting throttle.
            maybe_report(force=last_report != report_before_scan)
    finally:
        if observed.accepting:
            observed.finish(False)


def dashboard_origin(address):
    parsed = urllib.parse.urlsplit(URL)
    final = urllib.parse.urlsplit(address)
    return (parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username
            and not parsed.password and final.scheme == "https" and final.netloc == parsed.netloc)


def online():
    """Recent HTTPS reachability to this dashboard; never a gate on cloud work."""
    global network_status
    checked, reachable = network_status
    if checked is not None and time.monotonic() - checked < 30:
        return reachable
    reachable = False
    if dashboard_origin(URL):
        try:
            with urllib.request.urlopen(urllib.request.Request(URL, method="HEAD"), timeout=5) as response:
                reachable = dashboard_origin(response.geturl())
        except urllib.error.HTTPError as error:
            # Even a 401/405 is a real TLS/HTTP response, without sending a device key.
            error.close()
            reachable = dashboard_origin(error.geturl())
        except (OSError, ValueError):
            pass
    network_status = (time.monotonic(), reachable)
    return reachable

def receive_policy():
    global policy_channel_error
    if C.getboolean('remote_downloads_enabled', fallback=False):
        try:
            apply_policy_mailbox(policy, '/var/cloudstick/transfer-runtime/desired-policy.json',
                                                              C.get('remote_access_origin', '').rstrip('/'), hashlib.sha256(KEY.encode()).hexdigest())
            policy_channel_error = None
        except (OSError, ValueError, KeyError, TypeError):
            policy_channel_error = 'policy_needs_review'
            raise UploadsDisabled('Policy channel needs review') from None


def qualification_call(function, *args, **kwargs):
    global qualification_error
    if qualification_error:
        raise UploadsDisabled('Qualification needs review')
    try:
        return function(*args, **kwargs)
    except QualificationRefused as error:
        qualification_error = str(error)
        raise UploadsDisabled('Qualification needs review') from None


def upload_command(row, args, progress, heartbeat, timeout):
    return qualification_call(qualification.command, row, args, progress, heartbeat, timeout, measured_command)


def upload_heartbeat():
    receive_policy()
    qualification_call(qualification.check)
    if paused() or not policy.allowed():
        raise UploadsDisabled('Automatic cloud uploads paused')
    maybe_report()


def qualification_policy_error():
    # Reuse the existing website/database error contract; detailed fixed reasons
    # stay local and must not make the authenticated policy report invalid.
    return 'policy_needs_review' if qualification_error or qualification.error() else None


def upload_policy_state():
    try:
        result = policy.snapshot()
        if policy_channel_error:
            result['error'] = policy_channel_error
        if result['desired_enabled'] and qualification_policy_error():
            result['error'] = qualification_policy_error()
        return result
    except (OSError, ValueError, TypeError):
        return {'capability': 'CLOUDSTICK_UPLOAD_POLICY_V1', 'error': 'policy_needs_review', 'cloud_configured': bool(REMOTE)}


def upload():
    upload_heartbeat()
    # A single uploader also retries intermediate rows after transient DB-write failures.
    # Let the configured provider decide reachability. Hospitals often block ICMP;
    # an unrelated probe must never suppress a due transfer or its retry handling.
    for r in qualification_call(qualification.candidates, db, MAX_ATTEMPTS, time.time()):
        upload_heartbeat()
        target = f"{REMOTE}/{os.path.dirname(r['path'])}/{os.path.basename(r['local'])}".replace("//", "/")
        db.execute("update versions set status='uploading' where path=? and n=?", (r["path"], r["n"])); db.commit()
        pulse("uploading", row=r); maybe_report(force=True)
        # Statistics contain actual transferred bytes; no invented progress.
        try:
            code, _ = upload_command(r,
                ["rclone", "copyto", "--immutable", "--use-json-log", "--stats", "1s", "--stats-log-level", "NOTICE", r["local"], target],
                lambda stats: pulse("uploading", stats.get("bytes"), stats.get("totalBytes"), stats.get("speed"), stats.get("eta"), row=r),
                upload_heartbeat, timeout=1800)
            remote_md5 = ""
            if code == 0:
                db.execute("update versions set status='uploaded' where path=? and n=?", (r["path"], r["n"])); db.commit()
                pulse("verifying", r["size"], r["size"], row=r); maybe_report(force=True)
                code_check, output = upload_command(r, ["rclone", "md5sum", target], lambda stats: None, upload_heartbeat, timeout=120)
                remote_md5 = output.split()[0] if code_check == 0 and output.split() else ""
                # WebDAV, Synology and some providers do not expose MD5. Download
                # and hash the remote stream; never mistake an upload for verification.
                if remote_md5 in ("", "-"):
                    code_check, output = upload_command(r, ["rclone", "md5sum", "--download", target], lambda stats: None, upload_heartbeat, timeout=1800)
                    remote_md5 = output.split()[0] if code_check == 0 and output.split() else ""
            if remote_md5 and remote_md5 == r["md5"]:
                db.execute("update versions set status='verified', last_error=null where path=? and n=?", (r["path"], r["n"]))
                pulse("verified", r["size"], r["size"], row=r)
                event("verify", f"Verified {os.path.basename(r['path'])} v{r['n']} in cloud storage")
            else:
                raise RuntimeError("checksum verification failed" if code == 0 else "upload failed")
        except UploadsDisabled:
            # Operator pause is not a provider failure and consumes no retry attempt.
            db.execute("update versions set status='queued' where path=? and n=?", (r['path'], r['n']))
            db.commit()
            telemetry.pop((r['path'], r['n']), None)
            maybe_report(force=True)
            return
        except (TimeoutError, RuntimeError, OSError) as e:
            a = r["attempts"] + 1
            err = "operation timed out" if isinstance(e, TimeoutError) else "upload or checksum verification failed"
            db.execute("update versions set status='failed', attempts=?, next_retry=?, last_error=? where path=? and n=?",
                       (a, time.time() + BASE * 2 ** (a - 1), err, r["path"], r["n"]))
            telemetry.pop((r["path"], r["n"]), None)
            event("failure", f"{os.path.basename(r['path'])} v{r['n']}: {err} (attempt {a})")
        db.commit(); maybe_report(force=True)

def state():
    files = {}
    for r in db.execute("select * from versions order by path, n"):
        f = files.setdefault(r["path"], {"id": r["path"], "name": os.path.basename(r["path"]),
                                         "folder": os.path.dirname(r["path"]) or "/", "versions": []})
        f["versions"].append({"n": r["n"], "capturedAt": int(r["captured_at"] * 1000), "size": r["size"],
            "captureId": r["capture_id"], "checksum": r["sha256"], "status": r["status"], "progress": 100 if r["status"] == "verified" else 0,
            "attempts": r["attempts"], "nextRetryAt": int(r["next_retry"] * 1000),
            "localPresence": {"present": os.path.isfile(r["local"]), "observedAt": int(time.time() * 1000)},
            **({"lastError": r["last_error"]} if r["last_error"] else {}), **({"telemetry": telemetry[(r["path"], r["n"])]} if (r["path"], r["n"]) in telemetry else {})})
    ev = [{"id": f"{int(r['at']*1000)}{i}", "at": int(r["at"] * 1000), "type": r["type"], "message": r["message"]}
          for i, r in enumerate(db.execute("select * from events order by at desc limit 200"))]
    du = shutil.disk_usage("/var/cloudstick")
    ssid = sh("iwgetid", "-r").stdout.strip()
    return {"usb": "ready", "online": online(), "ssid": ssid, "files": list(files.values()), "events": ev,
            "networks": [{"ssid": ssid, "security": "WPA2"}] if ssid else [], "driveFolder": REMOTE,
            "maxAttempts": MAX_ATTEMPTS, "retryBaseMs": BASE * 1000, "storageTotal": du.total, "failNext": False,
            "uploadPolicy": upload_policy_state(),
            "writing": list(islice(({"name": os.path.basename(p), "folder": os.path.dirname(p) or "/", "size": v[0], "lastChangeAt": int(v[2] * 1000)} for p, v in seen.items() if time.monotonic() - v[3] < QUIET), 1000)), "quietMs": QUIET * 1000,
            **({"usbInventory": usb_inventory} if usb_inventory else {}),
            **({"activity": activity} if activity else {})}

def report():
    global network_status
    try:
        payload = state()
        body = json.dumps({'state': payload}).encode()
        # Optional library details must never crowd existing backup evidence out
        # of the reporting endpoint's 1 MB limit. Do not trim retained versions.
        if len(body) > 950000:
            payload.pop('usbInventory', None)
            body = json.dumps({'state': payload}).encode()
        if len(body) > 950000:
            for file in payload.get('files', []):
                for version in file.get('versions', []):
                    version.pop('localPresence', None)
            body = json.dumps({'state': payload}).encode()
        if len(body) <= 950000:
            try:
                durable_json('/run/cloudstick/latest-state.json', {'state': payload, 'observedAt': int(time.time() * 1000)})
            except OSError:
                print('local reporting snapshot unavailable', flush=True)
        if not dashboard_origin(URL):
            raise ValueError("Dashboard URL must use HTTPS without credentials")
        req = urllib.request.Request(URL, data=body, method="POST",
              headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                raise ValueError('Reporting redirects forbidden')
        with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as response:
            result = json.loads(response.read(8192))
            desired = result.get('uploadPolicy')
            if desired is not None:
                policy.request(desired['enabled'], desired['revision'])
            network_status = (time.monotonic(), dashboard_origin(response.geturl()))
    except Exception as e:
        print("report failed:", type(e).__name__, flush=True)

event("recovery", "CloudStick service started")
last_report = 0
def backup_iteration():
    with backup_cycle() as allowed:
        if allowed:
            try:
                scan()
            except Exception as e:
                print("loop error:", type(e).__name__, e, flush=True)
            finally:
                if observed.accepting:
                    observed.finish(False)
                maybe_report()

def report_loop():
    while True:
        report_signal.wait(10)
        report_signal.clear()
        if not paused():
            report()


def upload_loop():
    while True:
        try:
            receive_policy()
            if not paused() and policy.allowed():
                upload()
        except Exception as error:
            print('upload worker:', type(error).__name__, flush=True)
        finally:
            try:
                policy.acknowledge_idle(error=qualification_policy_error())
            except (OSError, ValueError, TypeError):
                print('upload policy: acknowledgement needs review', flush=True)
        time.sleep(1)


# Opt-in migration mode preserves capture while retiring the old network workers.
if os.environ.get("CLOUDSTICK_CAPTURE_ONLY") != "1":
    for target in (report_loop, upload_loop):
        threading.Thread(target=target, daemon=True).start()

while True:
    try:
        backup_iteration()
    except Exception as e: print("loop error:", type(e).__name__, e, flush=True)
    time.sleep(POLL)

