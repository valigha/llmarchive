"""Download queue: resumable, SHA-256 verified, persisted across restarts."""
import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import uuid

import config
import hf

CHUNK = 4 * 1024 * 1024   # hashing block
READ = 1024 * 1024        # network read size
RETRIES = 6

_lock = threading.RLock()
_jobs = {}          # id -> job dict
_order = []         # job ids, newest last
_threads = {}       # id -> Thread
_dirty = threading.Event()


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
            if j.get("status") in ("downloading", "verifying", "queued", "starting"):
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


def add(repo, revision, sha, label, files, url=None):
    if not files:
        raise ValueError("Nothing selected")
    # Skip files already queued/active for the same repo.
    with _lock:
        busy = set()
        for j in _jobs.values():
            if j["repo"] == repo and j["status"] in ("queued", "downloading", "verifying", "paused", "starting"):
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
        if what == "pause" and st in ("queued", "downloading", "verifying", "starting"):
            if st == "queued":
                job["status"], job["message"] = "paused", "Paused"
            else:
                job["_stop"] = "pause"
        elif what == "resume" and st in ("paused", "error", "cancelled"):
            job["status"], job["error"], job["message"] = "queued", None, "Waiting in queue"
            job.pop("_stop", None)
        elif what == "cancel" and st not in ("done", "cancelled"):
            if st in ("downloading", "verifying", "starting"):
                job["_stop"] = "cancel"
            else:
                job["status"], job["message"] = "cancelled", "Cancelled"
                _remove_parts(job)
        elif what == "remove" and st not in ("downloading", "verifying", "starting"):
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
                slots = config.get("max_concurrent") - len(active)
                if slots > 0:
                    for jid in _order:
                        job = _jobs.get(jid)
                        if job and job["status"] == "queued" and jid not in _threads:
                            job["status"], job["message"] = "starting", "Starting…"
                            t = threading.Thread(target=_run, args=(jid,), daemon=True)
                            _threads[jid] = t
                            t.start()
                            slots -= 1
                            if slots <= 0:
                                break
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
    h = hashlib.sha256() if verify else None
    attempt = 0

    while True:
        _check_stop(job)
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if f["size"] and have > f["size"]:
            os.remove(part)
            have = 0
        if h is not None:
            h = hashlib.sha256()
            if have:
                job["status"] = "verifying"
                have = _hash_existing(job, f, part, h)
                job["status"] = "downloading"
        f["done"] = have
        f["status"] = "downloading"
        if f["size"] and have == f["size"]:
            break
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            resp = hf.open_url(url, token=token, headers=headers, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:  # already complete
                break
            if e.code in (401, 403):
                raise RuntimeError("Access denied by Hugging Face – this model is gated/private. Add a token in Settings and accept the license on the model page.")
            if e.code == 404:
                raise RuntimeError(f"File not found on Hugging Face: {f['path']}")
            attempt += 1
            if attempt > RETRIES:
                raise RuntimeError(f"HTTP {e.code} while downloading {f['path']}")
            _backoff(job, attempt, f"HTTP {e.code}")
            continue
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            attempt += 1
            if attempt > RETRIES:
                raise RuntimeError(f"Network error: {e}")
            _backoff(job, attempt, str(e))
            continue

        try:
            with resp:
                code = resp.status
                if have and code == 200:  # server ignored Range: start over
                    have = 0
                    f["done"] = 0
                    if h is not None:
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
                        out.write(b)
                        if h is not None:
                            h.update(b)
                        f["done"] += len(b)
                        got0 += len(b)
                        _throttle(t0, got0)
                        attempt = 0
            if f["size"] and f["done"] < f["size"]:
                attempt += 1
                if attempt > RETRIES:
                    raise RuntimeError(f"Connection kept dropping on {f['path']}")
                _backoff(job, attempt, "connection closed early")
                continue
            break
        except _Stopped:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            attempt += 1
            if attempt > RETRIES:
                raise RuntimeError(f"Network error: {e}")
            _backoff(job, attempt, str(e))
            continue

    if h is not None:
        job["message"] = f"Verified {f['path']}"
        if h.hexdigest() != f["sha256"]:
            os.remove(part)
            f["done"] = 0
            raise RuntimeError(f"Checksum mismatch on {f['path']} – the partial file was deleted, press Retry.")
        f["verified"] = True
    os.replace(part, dest)
    _fix_owner(dest)
    f["status"] = "done"


def _throttle(t0, got):
    lim = config.get("speed_limit_mbps")
    if not lim:
        return
    want = got / (lim * 1024 * 1024 / 8)  # Mbit/s -> bytes/s
    el = time.time() - t0
    if want > el:
        time.sleep(min(2, want - el))


def _backoff(job, attempt, why):
    wait = min(60, 2 ** attempt)
    job["message"] = f"Retrying in {wait}s ({why})"
    for _ in range(wait * 2):
        _check_stop(job)
        time.sleep(0.5)


def _recount_total(job):
    job["total"] = sum(x["size"] for x in job["files"])


def _speed_meter(job, stop_evt):
    last_t, last_b = time.time(), None
    samples = []
    while not stop_evt.wait(1.0):
        done = sum(x["done"] for x in job["files"])
        now = time.time()
        if last_b is not None and job["status"] == "downloading":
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
        free = shutil.disk_usage(_existing_parent(job["dest"])).free
        remaining = sum(max(0, x["size"] - x["done"]) for x in job["files"] if x["status"] != "done")
        if remaining > free:
            raise RuntimeError(f"Not enough free space: need {remaining / 1e9:.1f} GB, {free / 1e9:.1f} GB free")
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
    except _Stopped as s:
        if str(s) == "cancel":
            _remove_parts(job)
            for f in job["files"]:
                if f["status"] != "done":
                    f["done"], f["status"] = 0, "pending"
            job["status"], job["message"] = "cancelled", "Cancelled"
        else:
            job["status"], job["message"] = "paused", "Paused – partial files kept, Resume continues where it stopped"
    except Exception as e:
        job["status"], job["error"] = "error", str(e)
        job["message"] = "Failed"
        print(f"[job {jid}] {e}")
    finally:
        job.pop("_stop", None)
        job.pop("current", None)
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
