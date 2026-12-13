"""Download queue: resumable, SHA-256 verified, persisted across restarts."""
import hashlib
import http.client
import json
import os
import shutil
import socket
import threading
import time
import urllib.error
import urllib.parse
import uuid

import config
import hf

CHUNK = 4 * 1024 * 1024   # hashing block
READ = 1024 * 1024        # network read size

_lock = threading.RLock()
_jobs = {}          # id -> job dict
_order = []         # job ids, newest last
_threads = {}       # id -> Thread
_dirty = threading.Event()

# Statuses of a job that is (or will be) working.
ACTIVE = ("queued", "starting", "downloading", "verifying", "waiting", "hashing", "uploading", "creating")
RUNNING = ("starting", "downloading", "verifying", "waiting", "hashing", "uploading", "creating")


# --------------------------------------------------------------------------- helpers

def safe_join(root, *parts):
    """Join and make sure the result stays inside root."""
    p = os.path.realpath(os.path.join(root, *parts))
    r = os.path.realpath(root)
    if p != r and not p.startswith(r + os.sep):
        raise ValueError("Path escapes the models folder")
    return p


def model_dir(repo):
    owner, name = repo.split("/", 1)
    return safe_join(config.MODELS_DIR, owner, name)


def _fix_owner(path):
    if not (config.PUID and config.PGID) or os.geteuid() != 0:
        return
    try:
        os.chown(path, int(config.PUID), int(config.PGID))
    except Exception:
        pass


def _makedirs(path):
    root = os.path.realpath(config.MODELS_DIR)
    missing = []
    p = path
    while not os.path.isdir(p) and p.startswith(root):
        missing.append(p)
        p = os.path.dirname(p)
    os.makedirs(path, exist_ok=True)
    for m in missing:
        _fix_owner(m)


def mount_info(path):
    """Which mount a path lives on (from /proc/self/mountinfo), e.g. an Unraid
    user share shows up as fstype 'fuse.shfs'."""
    try:
        target = os.path.realpath(_existing_parent(path))
        best = {}
        with open("/proc/self/mountinfo") as fh:
            for line in fh:
                a, _, b = line.partition(" - ")
                pa, pb = a.split(), b.split()
                mp = pa[4].replace("\\040", " ")
                if (target == mp or target.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best.get("mountpoint", "")):
                    best = {"mountpoint": mp, "root": pa[3], "fstype": pb[0], "source": pb[1] if len(pb) > 1 else ""}
        return best
    except Exception:
        return {}


def _public(job):
    j = {k: v for k, v in job.items() if not k.startswith("_")}
    return j


def _touch():
    _dirty.set()


# --------------------------------------------------------------------------- persistence

def _jobs_path():
    return os.path.join(config.CONFIG_DIR, "jobs.json")


def save():
    with _lock:
        data = [_public(_jobs[i]) for i in _order if i in _jobs]
    os.makedirs(config.CONFIG_DIR, exist_ok=True)
    tmp = _jobs_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _jobs_path())


def load():
    try:
        with open(_jobs_path()) as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        print(f"[jobs] could not read jobs.json: {e}")
        return
    with _lock:
        for j in data:
            if j.get("status") in ACTIVE:
                j["status"] = "queued" if config.get("auto_resume") else "paused"
                j["speed"] = 0
            _jobs[j["id"]] = j
            _order.append(j["id"])


def _saver():
    while True:
        _dirty.wait()
        time.sleep(1.5)
        _dirty.clear()
        try:
            save()
        except Exception as e:
            print(f"[jobs] save failed: {e}")


# --------------------------------------------------------------------------- public API

def list_jobs():
    with _lock:
        return [_public(_jobs[i]) for i in reversed(_order) if i in _jobs]


def register(job):
    """Add a ready-made job (used for Ollama imports)."""
    with _lock:
        _jobs[job["id"]] = job
        _order.append(job["id"])
    _touch()


def add(repo, revision, sha, label, files, url=None, ollama_after=None):
    if not files:
        raise ValueError("Nothing selected")
    # Skip files already queued/active for the same repo.
    with _lock:
        busy = set()
        for j in _jobs.values():
            if j.get("kind") != "ollama" and j["repo"] == repo and (j["status"] in ACTIVE or j["status"] == "paused"):
                busy.update(f["path"] for f in j["files"])
        files = [f for f in files if f["path"] not in busy]
        if not files:
            raise ValueError("Those files are already in the queue")
        job = {
            "id": uuid.uuid4().hex[:12],
            "repo": repo,
            "revision": revision or "main",
            "sha": sha,
            "url": url,
            "label": label,
            "files": [{"path": f["path"], "size": int(f.get("size") or 0), "sha256": f.get("sha256"),
                       "done": 0, "status": "pending"} for f in files],
            "total": sum(int(f.get("size") or 0) for f in files),
            "done": 0,
            "speed": 0,
            "status": "queued",
            "error": None,
            "message": "Waiting in queue",
            "created": time.time(),
            "started": None,
            "finished": None,
            "dest": model_dir(repo),
            "ollama_after": ollama_after,
        }
        _jobs[job["id"]] = job
        _order.append(job["id"])
    _touch()
    return _public(job)


def action(job_id, what):
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise KeyError(job_id)
        st = job["status"]
        if what == "pause" and st in ACTIVE:
            if st == "queued":
                job["status"], job["message"] = "paused", "Paused"
            else:
                job["_stop"] = "pause"
        elif what == "resume" and st in ("paused", "error", "cancelled"):
            job["status"], job["error"], job["message"] = "queued", None, "Waiting in queue"
            job.pop("_stop", None)
        elif what == "cancel" and st not in ("done", "cancelled"):
            if st in RUNNING:
                job["_stop"] = "cancel"
            else:
                job["status"], job["message"] = "cancelled", "Cancelled"
                _remove_parts(job)
        elif what == "remove" and st not in RUNNING:
            if st not in ("done",):
                _remove_parts(job)
            _jobs.pop(job_id, None)
            if job_id in _order:
                _order.remove(job_id)
        elif what == "top" and st == "queued":
            _order.remove(job_id)
            # queue picks the oldest queued first, so move to the front
            _order.insert(0, job_id)
        else:
            raise ValueError(f"Can't {what} a job that is {st}")
    _touch()


def clear_finished():
    with _lock:
        for jid in list(_order):
            if _jobs[jid]["status"] in ("done", "cancelled"):
                _jobs.pop(jid, None)
                _order.remove(jid)
    _touch()


def _remove_parts(job):
    if job.get("kind") == "ollama":  # never touch the real model files
        return
    for f in job["files"]:
        if f["status"] != "done":
            try:
                os.remove(safe_join(job["dest"], f["path"]) + ".part")
            except (FileNotFoundError, ValueError):
                pass


# --------------------------------------------------------------------------- scheduler

def _scheduler():
    while True:
        try:
            with _lock:
                active = [i for i, t in _threads.items() if t.is_alive()]
                for i in list(_threads):
                    if i not in active:
                        _threads.pop(i)
                busy_dl = sum(1 for i in active if _jobs.get(i, {}).get("kind") != "ollama")
                busy_ol = len(active) - busy_dl
                slots = {"download": config.get("max_concurrent") - busy_dl, "ollama": 1 - busy_ol}
                for jid in _order:
                    job = _jobs.get(jid)
                    if not job or job["status"] != "queued" or jid in _threads:
                        continue
                    kind = "ollama" if job.get("kind") == "ollama" else "download"
                    if slots[kind] <= 0:
                        continue
                    job["status"], job["message"] = "starting", "Starting…"
                    t = threading.Thread(target=_run_ollama if kind == "ollama" else _run, args=(jid,), daemon=True)
                    _threads[jid] = t
                    t.start()
                    slots[kind] -= 1
        except Exception as e:
            print(f"[scheduler] {e}")
        time.sleep(0.5)


def start():
    load()
    threading.Thread(target=_saver, daemon=True).start()
    threading.Thread(target=_scheduler, daemon=True).start()


# --------------------------------------------------------------------------- the worker

class _Stopped(Exception):
    pass


def _check_stop(job):
    s = job.get("_stop")
    if s:
        raise _Stopped(s)


def _hash_existing(job, f, part, h):
    """Re-hash a partial file so a resumed download can still be verified."""
    n = 0
    with open(part, "rb") as fh:
        while True:
            _check_stop(job)
            b = fh.read(CHUNK)
            if not b:
                break
            h.update(b)
            n += len(b)
            job["message"] = f"Checking partial {f['path']} ({n * 100 // max(1, f['size'])}%)"
    return n


class _DiskError(Exception):
    pass


# Errors that mean "try again later" rather than "this can never work".
_TRANSIENT_HTTP = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}
_NET_ERRORS = (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, socket.timeout, OSError)


def _open_or_wait(job, f, url, token, headers):
    """Open the URL. Network trouble waits and retries for as long as it takes;
    only problems that can't fix themselves raise."""
    other_4xx = 0
    while True:
        _check_stop(job)
        try:
            return hf.open_url(url, token=token, headers=headers, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                return None  # range past the end: file already complete
            if e.code in (401, 403):
                raise RuntimeError("Access denied by Hugging Face – this model is gated/private. Add a token in Settings and accept the license on the model page.")
            if e.code == 404:
                raise RuntimeError(f"File not found on Hugging Face: {f['path']} (it may have been renamed or removed from the repo)")
            if e.code in _TRANSIENT_HTTP or e.code >= 500:
                _wait(job, f"Hugging Face answered HTTP {e.code}")
                continue
            other_4xx += 1
            if other_4xx >= 3:
                raise RuntimeError(f"HTTP {e.code} while downloading {f['path']}")
            _wait(job, f"HTTP {e.code}")
        except _NET_ERRORS as e:
            _wait(job, _why(e))


def _why(e):
    r = getattr(e, "reason", None) or e
    txt = str(r) or type(r).__name__
    return f"connection problem: {txt[:120]}"


def _download_file(job, f):
    dest = safe_join(job["dest"], f["path"])
    part = dest + ".part"
    _makedirs(os.path.dirname(dest))
    verify = config.get("verify_sha256") and f.get("sha256")

    if os.path.exists(dest) and (not f["size"] or os.path.getsize(dest) == f["size"]):
        f["done"], f["status"] = f["size"] or os.path.getsize(dest), "done"
        f["skipped"] = True
        return

    rev = urllib.parse.quote(job["revision"], safe="")
    url = f"{config.HF_ENDPOINT}/{job['repo']}/resolve/{rev}/{urllib.parse.quote(f['path'])}"
    token = config.get("hf_token") or None
    redo_after_mismatch = True

    while True:  # one pass per checksum attempt
        h = None
        need_rehash = True
        while True:  # keeps going until the whole file is on disk
            _check_stop(job)
            have = os.path.getsize(part) if os.path.exists(part) else 0
            if f["size"] and have > f["size"]:
                os.remove(part)
                have = 0
            if verify and need_rehash:
                h = hashlib.sha256()
                if have:
                    job["status"] = "verifying"
                    have = _hash_existing(job, f, part, h)
                need_rehash = False
            job["status"] = "downloading"
            f["done"] = have
            f["status"] = "downloading"
            if f["size"] and have == f["size"]:
                break
            _ensure_space(job, f, part, have)
            headers = {"Range": f"bytes={have}-"} if have else {}
            resp = _open_or_wait(job, f, url, token, headers)
            if resp is None:
                break
            try:
                with resp:
                    if have and resp.status == 200:  # server ignored Range: start over
                        have, f["done"] = 0, 0
                        if verify:
                            h = hashlib.sha256()
                        mode = "wb"
                    else:
                        mode = "ab" if have else "wb"
                    if not f["size"]:
                        cl = resp.headers.get("Content-Length")
                        if cl:
                            f["size"] = have + int(cl)
                            _recount_total(job)
                    with open(part, mode) as out:
                        t0, got0 = time.time(), 0
                        while True:
                            _check_stop(job)
                            b = resp.read(READ if not config.get("speed_limit_mbps") else 256 * 1024)
                            if not b:
                                break
                            try:
                                out.write(b)
                            except OSError as e:
                                raise _DiskError(e)
                            if h is not None:
                                h.update(b)
                            f["done"] += len(b)
                            got0 += len(b)
                            _throttle(t0, got0)
                            if job.get("_attempt"):
                                job["_attempt"] = 0
                                job["message"] = f"Connection is back – downloading {f['path']}"
            except (_Stopped, _DiskError):
                raise
            except _NET_ERRORS as e:
                # The bytes already written are fine; the hash object already
                # covers them, so carry on from the end of the partial file.
                _wait(job, _why(e))
                continue
            if f["size"] and f["done"] < f["size"]:
                _wait(job, "connection closed early")
                continue
            break

        if h is not None and h.hexdigest() != f["sha256"]:
            os.remove(part)
            f["done"] = 0
            if redo_after_mismatch:
                redo_after_mismatch = False
                job["message"] = f"Checksum mismatch on {f['path']} – downloading it again"
                print(f"[job {job['id']}] checksum mismatch on {f['path']}, retrying once")
                continue
            raise RuntimeError(f"Checksum mismatch on {f['path']} twice in a row – the partial file was deleted. Press Retry to try again.")
        break

    if h is not None:
        f["verified"] = True
        job["message"] = f"Verified {f['path']}"
    os.replace(part, dest)
    _fix_owner(dest)
    f["status"] = "done"


def _size(n):
    for unit, div in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n / 1e3:.0f} KB"


def _ensure_space(job, f, part, have):
    """Before (re)starting a file, make sure what's left of it fits."""
    if not f["size"]:
        return
    need = f["size"] - have
    free = shutil.disk_usage(os.path.dirname(part)).free
    if need > free:
        raise _DiskError(f"Not enough free space for {f['path']}: needs {_size(need)} more, {_size(free)} free. "
                         "Free up space (or change the share's primary storage) and press Retry – the partial file is kept.")


def _throttle(t0, got):
    lim = config.get("speed_limit_mbps")
    if not lim:
        return
    want = got / (lim * 1024 * 1024 / 8)  # Mbit/s -> bytes/s
    el = time.time() - t0
    if want > el:
        time.sleep(min(2, want - el))


def _wait(job, why):
    """Wait before trying again: 5 s, 10 s, 20 s ... up to 10 minutes between
    tries, for as long as it takes. Pause then Resume tries again at once."""
    n = job.get("_attempt", 0) + 1
    job["_attempt"] = n
    wait = min(600, 5 * 2 ** (n - 1))
    job["status"] = "waiting"
    job["speed"] = 0
    if n == 1:
        print(f"[job {job['id']}] {why} – will keep retrying")
    end = time.time() + wait
    while True:
        left = end - time.time()
        if left <= 0:
            break
        m, sec = divmod(int(left + 0.99), 60)
        job["message"] = f"{why[:1].upper() + why[1:]} – trying again in {f'{m}m {sec:02d}s' if m else f'{sec}s'} (try {n + 1}). Pause → Resume retries now."
        _check_stop(job)
        time.sleep(0.5)
    job["status"] = "downloading"
    job["message"] = "Reconnecting…"


def _recount_total(job):
    job["total"] = sum(x["size"] for x in job["files"])


def _speed_meter(job, stop_evt, moving=("downloading",)):
    last_t, last_b = time.time(), None
    samples = []
    while not stop_evt.wait(1.0):
        done = sum(x["done"] for x in job["files"])
        now = time.time()
        if last_b is not None and job["status"] in moving:
            samples.append((done - last_b) / max(0.001, now - last_t))
            samples = samples[-5:]
            job["speed"] = max(0, sum(samples) / len(samples))
        else:
            job["speed"] = 0
        job["done"] = done
        last_t, last_b = now, done
        _touch()


def _run(jid):
    job = _jobs[jid]
    job["status"], job["error"] = "downloading", None
    job["started"] = job.get("started") or time.time()
    stop_evt = threading.Event()
    threading.Thread(target=_speed_meter, args=(job, stop_evt), daemon=True).start()
    try:
        # On an Unraid user share (shfs) later files can overflow to the array,
        # so only each file is checked as it starts. Elsewhere check the total.
        if mount_info(job["dest"]).get("fstype") != "fuse.shfs":
            free = shutil.disk_usage(_existing_parent(job["dest"])).free
            remaining = sum(max(0, x["size"] - x["done"]) for x in job["files"] if x["status"] != "done")
            if remaining > free:
                raise _DiskError(f"Not enough free space: need {_size(remaining)}, {_size(free)} free. Free up space and press Retry.")
        for f in job["files"]:
            if f["status"] == "done":
                continue
            job["current"] = f["path"]
            job["message"] = f"Downloading {f['path']}"
            _download_file(job, f)
        job["status"], job["message"] = "done", "Complete"
        job["finished"] = time.time()
        job["speed"] = 0
        _write_manifest(job)
        _after_download(job)
    except _Stopped as s:
        if str(s) == "cancel":
            _remove_parts(job)
            for f in job["files"]:
                if f["status"] != "done":
                    f["done"], f["status"] = 0, "pending"
            job["status"], job["message"] = "cancelled", "Cancelled"
        else:
            job["status"], job["message"] = "paused", "Paused – partial files kept, Resume continues where it stopped"
    except _DiskError as e:
        msg = str(e)
        if "No space left" in msg or "Errno 28" in msg:
            msg = "The disk is full. Free up space and press Retry – the partial file is kept and continues where it stopped."
        elif "Errno 30" in msg or "Errno 13" in msg:
            msg = f"Can't write to the models folder ({msg}). Check the share and its permissions, then press Retry."
        job["status"], job["error"], job["message"] = "error", msg, "Stopped – disk problem"
        print(f"[job {jid}] {msg}")
    except Exception as e:
        job["status"], job["error"] = "error", str(e)
        job["message"] = "Failed"
        print(f"[job {jid}] {e}")
    finally:
        job.pop("_attempt", None)
        job.pop("_stop", None)
        job.pop("current", None)
        job["speed"] = 0
        job["done"] = sum(x["done"] for x in job["files"])
        stop_evt.set()
        _touch()


def _after_download(job):
    import ollama
    try:
        if any(f["path"].lower().endswith(".gguf") for f in job["files"]):
            ollama.write_modelfiles(job["dest"], job["repo"])
    except Exception as e:
        print(f"[job {job['id']}] could not write Modelfile: {e}")
    oa = job.get("ollama_after")
    if not oa:
        return
    try:
        import library
        groups, mmproj, _ = ollama.gguf_groups(library.list_files(job["dest"]))
        g = next((x for x in groups if x["quant"] == job["label"]), None)
        if not g:
            raise ValueError(f"no GGUF model files for {job['label']}")
        mm = oa.get("mmproj") if oa.get("mmproj") in mmproj else None
        nj = ollama.new_job(job["repo"], g["quant"], oa.get("name"), job["dest"], g["files"], mmproj=mm,
                            num_ctx=oa.get("num_ctx"))
        job["message"] = f"Complete – sending to Ollama as {nj['ollama_name']}"
    except Exception as e:
        job["message"] = f"Complete – but couldn't queue the Ollama import: {e}"


def _run_ollama(jid):
    import ollama
    job = _jobs[jid]
    job["status"], job["error"] = "starting", None
    job["started"] = time.time()
    for f in job["files"]:
        if f.get("status") != "done":
            f["done"], f["status"] = 0, "pending"
    stop_evt = threading.Event()
    threading.Thread(target=_speed_meter, args=(job, stop_evt, ("uploading",)), daemon=True).start()
    try:
        ollama.run(job, lambda: _check_stop(job))
        job["status"] = "done"
        job["finished"] = time.time()
    except _Stopped as s:
        job["status"] = "cancelled" if str(s) == "cancel" else "paused"
        job["message"] = "Stopped – Resume starts the Ollama import again (files already in Ollama are skipped)"
    except Exception as e:
        job["status"], job["error"], job["message"] = "error", str(e), "Failed"
        print(f"[ollama {jid}] {e}")
    finally:
        job.pop("_stop", None)
        job["speed"] = 0
        job["done"] = sum(x["done"] for x in job["files"])
        stop_evt.set()
        _touch()


def _existing_parent(p):
    while not os.path.exists(p):
        p = os.path.dirname(p)
    return p


def _write_manifest(job):
    path = os.path.join(job["dest"], ".llmarchive.json")
    try:
        with open(path) as fh:
            man = json.load(fh)
    except Exception:
        man = {}
    man.update({"repo": job["repo"], "url": job.get("url") or f"https://huggingface.co/{job['repo']}"})
    entries = man.setdefault("downloads", [])
    entries.append({
        "label": job["label"],
        "revision": job["revision"],
        "commit": job.get("sha"),
        "date": time.strftime("%Y-%m-%d %H:%M:%S"),
        "files": [{"path": f["path"], "size": f["size"], "sha256": f.get("sha256")} for f in job["files"]],
    })
    with open(path, "w") as fh:
        json.dump(man, fh, indent=2)
    _fix_owner(path)
