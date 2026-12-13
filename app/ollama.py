"""Ollama integration.

Two ways to get a downloaded GGUF into Ollama:

1. Automatic (this module's jobs): the file is uploaded to Ollama's API as a
   blob (POST /api/blobs/sha256:<digest>) and the model is created with
   POST /api/create {"model": name, "files": {filename: digest}}. Ollama does
   not need access to the models share for this.
2. Manual: a Modelfile is written next to the GGUF files so you can run
   `ollama create <name> -f <path>/Modelfile.<QUANT>` in the Ollama container.
"""
import hashlib
import http.client
import json
import os
import re
import time
import urllib.parse
import uuid

import config
import hf

CHUNK = 1024 * 1024


class OllamaError(Exception):
    pass


# --------------------------------------------------------------------------- names & grouping

def suggest_name(repo, quant, adapter=None):
    """bartowski/Qwen2.5-7B-Instruct-GGUF + Q4_K_M -> qwen2.5-7b-instruct:q4_k_m"""
    base = repo.split("/", 1)[-1]
    base = re.sub(r"[-_.]?gguf$", "", base, flags=re.I)
    base = re.sub(r"[^a-z0-9._-]+", "-", base.lower()).strip("-._") or "model"
    tag = re.sub(r"[^a-z0-9._-]+", "-", (quant or "latest").lower()).strip("-") or "latest"
    if adapter:
        a = os.path.basename(adapter)
        a = re.sub(r"\.gguf$", "", a, flags=re.I)
        a = re.sub(r"(?i)^" + re.escape(repo.split("/", 1)[-1].replace("-GGUF", "")) + r"[-_.]?", "", a)
        a = re.sub(r"[^a-z0-9._-]+", "-", a.lower()).strip("-")[:30]
        if a:
            tag += "-" + a
    return f"{base}:{tag}"


def is_mmproj(path):
    b = path.rsplit("/", 1)[-1].lower()
    return "mmproj" in b or "projector" in b


def is_lora(path):
    return bool(hf._LORA_RE.search(path.rsplit("/", 1)[-1].lower()))


def gguf_groups(files):
    """files: [{path, size}] relative to the model folder.
    Returns quant groups usable as an Ollama model, plus mmproj / LoRA extras."""
    groups, mmproj, loras = {}, [], []
    for f in files:
        p = f["path"]
        if not p.lower().endswith(".gguf"):
            continue
        if is_mmproj(p):
            mmproj.append(p)
            continue
        if is_lora(p):
            loras.append(p)
            continue
        q = hf.quant_of(p) or os.path.splitext(os.path.basename(p))[0]
        groups.setdefault(q, []).append(f)
    out = []
    for q, fs in sorted(groups.items(), key=lambda kv: ((hf.bits_of(kv[0]) or 99) if hf.quant_of(kv[1][0]["path"]) else 99, kv[0])):
        fs.sort(key=lambda x: x["path"])
        out.append({"quant": q, "files": [x["path"] for x in fs], "size": sum(x["size"] for x in fs)})
    return out, sorted(mmproj), sorted(loras)


def _from_pattern(paths):
    """The FROM path for a Modelfile: the file itself, or a wildcard for split shards."""
    if len(paths) == 1:
        return "./" + paths[0]
    first = paths[0]
    m = re.search(r"-\d{5}-of-\d{5}\.gguf$", first, re.I)
    if m:
        return "./" + first[:m.start()] + "-*.gguf"
    d = os.path.dirname(first)
    return "./" + (d + "/" if d else "") + "*.gguf"


def modelfile_name(quant):
    return "Modelfile." + re.sub(r"[^A-Za-z0-9_.-]", "_", quant)


def modelfile_text(repo, group, mmproj=None, adapter=None, num_ctx=None, system=None):
    lines = [
        f"# Ollama Modelfile for {repo} ({group['quant']}) – written by LLM Archive",
        f"# Import:  ollama create {suggest_name(repo, group['quant'], adapter)} -f <this file>",
        "# Paths are relative to this file, so it works wherever the folder is mounted.",
        f"FROM {_from_pattern(group['files'])}",
    ]
    if adapter:
        lines.append(f"ADAPTER ./{adapter}")
    if mmproj:
        lines.append("# Vision projector (image input). Support depends on the model and your Ollama version.")
        lines.append(f"FROM ./{mmproj}")
    if num_ctx:
        lines.append(f"PARAMETER num_ctx {int(num_ctx)}")
    if system:
        lines.append('SYSTEM """' + system.replace('"""', '\\"\\"\\"') + '"""')
    if not adapter:
        lines.append("# Optional LoRA adapter (must be made for this exact base model):")
        lines.append("# ADAPTER ./your-lora.gguf")
    if not num_ctx:
        lines.append("# Optional context length:")
        lines.append("# PARAMETER num_ctx 8192")
    return "\n".join(lines) + "\n"


def write_modelfiles(model_dir, repo):
    """(Re)write a Modelfile for every GGUF quant in a model folder."""
    import library  # local import: library imports this module
    files = library.list_files(model_dir)
    groups, mmproj, _ = gguf_groups(files)
    written = []
    for g in groups:
        path = os.path.join(model_dir, modelfile_name(g["quant"]))
        with open(path, "w") as fh:
            fh.write(modelfile_text(repo, g))
        _fix_owner(path)
        written.append(path)
    return written


def manual_instructions(repo, group, model_dir):
    mount = config.get("ollama_models_path")
    rel = os.path.relpath(os.path.join(model_dir, modelfile_name(group["quant"])), config.MODELS_DIR)
    inside = f"{mount}/{rel}"
    name = suggest_name(repo, group["quant"])
    return {
        "name": name,
        "modelfile_path": os.path.join(model_dir, modelfile_name(group["quant"])),
        "path_in_ollama": inside,
        "command": f"ollama create {name} -f {inside}",
        "mount_hint": f"The Ollama container needs your models share mounted at {mount} (read-only is fine).",
    }


def _fix_owner(path):
    if config.PUID and config.PGID and os.geteuid() == 0:
        try:
            os.chown(path, int(config.PUID), int(config.PGID))
        except OSError:
            pass


# --------------------------------------------------------------------------- HTTP to Ollama

def _base():
    url = config.get("ollama_url")
    if not url:
        raise OllamaError("Set the Ollama address in Settings first (for example http://192.168.1.10:11434).")
    return url


def _conn(url, timeout=30):
    u = urllib.parse.urlparse(url)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    return cls(u.hostname, u.port or (443 if u.scheme == "https" else 80), timeout=timeout), (u.path.rstrip("/"))


def _request(method, path, body=None, timeout=30):
    base = _base()
    try:
        c, prefix = _conn(base, timeout)
        hdrs = {"User-Agent": hf.UA}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        c.request(method, prefix + path, body=data, headers=hdrs)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw
    except (OSError, http.client.HTTPException) as e:
        raise OllamaError(f"Can't reach Ollama at {base}: {e}")


def version():
    st, raw = _request("GET", "/api/version", timeout=10)
    if st != 200:
        raise OllamaError(f"{_base()} answered HTTP {st} – is that really Ollama?")
    return json.loads(raw or b"{}").get("version", "?")


def models():
    st, raw = _request("GET", "/api/tags", timeout=10)
    if st != 200:
        raise OllamaError(f"Ollama answered HTTP {st} for /api/tags")
    return [m.get("name") or m.get("model") for m in json.loads(raw or b"{}").get("models", [])]


def blob_exists(digest):
    st, _ = _request("HEAD", f"/api/blobs/sha256:{digest}", timeout=30)
    return st == 200


def upload_blob(path, digest, size, on_progress, should_stop):
    base = _base()
    c, prefix = _conn(base, timeout=120)
    try:
        c.putrequest("POST", f"{prefix}/api/blobs/sha256:{digest}")
        c.putheader("Content-Length", str(size))
        c.putheader("Content-Type", "application/octet-stream")
        c.putheader("User-Agent", hf.UA)
        c.endheaders()
        sent = 0
        with open(path, "rb") as fh:
            while True:
                should_stop()
                b = fh.read(CHUNK)
                if not b:
                    break
                c.send(b)
                sent += len(b)
                on_progress(sent)
        r = c.getresponse()
        body = r.read().decode("utf-8", "replace")[:300]
        if r.status not in (200, 201):
            raise OllamaError(f"Ollama refused the upload of {os.path.basename(path)} (HTTP {r.status}): {body}")
    except (OSError, http.client.HTTPException) as e:
        raise OllamaError(f"Upload to Ollama failed: {e}")
    finally:
        c.close()


def create(name, files, adapters=None, parameters=None, system=None, on_status=None):
    body = {"model": name, "files": files, "stream": True}
    if adapters:
        body["adapters"] = adapters
    if parameters:
        body["parameters"] = parameters
    if system:
        body["system"] = system
    base = _base()
    c, prefix = _conn(base, timeout=1800)
    try:
        c.request("POST", prefix + "/api/create", body=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json", "User-Agent": hf.UA})
        r = c.getresponse()
        if r.status != 200:
            raise OllamaError(f"Ollama couldn't create {name} (HTTP {r.status}): {r.read().decode('utf-8', 'replace')[:300]}")
        last = None
        while True:
            line = r.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("error"):
                raise OllamaError(f"Ollama: {ev['error']}")
            last = ev.get("status")
            if on_status and last:
                on_status(last)
        if last != "success":
            raise OllamaError(f"Ollama stopped before finishing (last status: {last or 'none'})")
    except (OSError, http.client.HTTPException) as e:
        raise OllamaError(f"Lost the connection to Ollama while creating {name}: {e}")
    finally:
        c.close()


# --------------------------------------------------------------------------- jobs

def new_job(repo, quant, name, model_dir, group_files, mmproj=None, adapter=None, num_ctx=None, system=None):
    """A queue entry that sends one downloaded size to Ollama."""
    import downloader
    sizes = {f["path"]: f["size"] for f in downloader_files(model_dir)}
    paths = list(group_files) + ([mmproj] if mmproj else []) + ([adapter] if adapter else [])
    for p in paths:
        if p not in sizes:
            raise ValueError(f"{p} isn't in the library")
    name = (name or suggest_name(repo, quant, adapter)).strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]*(:[A-Za-z0-9._-]+)?$", name):
        raise ValueError("Ollama names may only use letters, numbers, '.', '-', '_' (and one ':' before the tag)")
    job = {
        "id": uuid.uuid4().hex[:12],
        "kind": "ollama",
        "repo": repo,
        "label": quant,
        "ollama_name": name,
        "files": [{"path": p, "size": sizes[p], "done": 0, "status": "pending",
                   "role": "adapter" if p == adapter else ("mmproj" if p == mmproj else "model")} for p in paths],
        "options": {"num_ctx": int(num_ctx) if num_ctx else None, "system": system or None},
        "total": sum(sizes[p] for p in paths),
        "done": 0, "speed": 0, "status": "queued", "error": None,
        "message": "Waiting to send to Ollama",
        "created": time.time(), "started": None, "finished": None,
        "dest": model_dir,
    }
    downloader.register(job)
    return job


def downloader_files(model_dir):
    import library
    return library.list_files(model_dir)


def _known_sha(model_dir, rel):
    """SHA-256 recorded when the file was downloaded (verified against Hugging Face)."""
    try:
        with open(os.path.join(model_dir, ".llmarchive.json")) as fh:
            man = json.load(fh)
    except Exception:
        return None
    for d in reversed(man.get("downloads", [])):
        for f in d.get("files", []):
            if f.get("path") == rel and f.get("sha256"):
                return f["sha256"]
    return (man.get("hashes") or {}).get(rel)


def _remember_sha(model_dir, rel, digest):
    path = os.path.join(model_dir, ".llmarchive.json")
    try:
        with open(path) as fh:
            man = json.load(fh)
    except Exception:
        man = {}
    man.setdefault("hashes", {})[rel] = digest
    with open(path, "w") as fh:
        json.dump(man, fh, indent=2)


def remember_ollama(model_dir, quant, name):
    path = os.path.join(model_dir, ".llmarchive.json")
    try:
        with open(path) as fh:
            man = json.load(fh)
    except Exception:
        man = {}
    names = man.setdefault("ollama", {}).setdefault(quant, [])
    if name not in names:
        names.append(name)
    with open(path, "w") as fh:
        json.dump(man, fh, indent=2)


def run(job, check_stop):
    """Hash (if needed), upload missing blobs, then create the model."""
    version()  # fail early with a clear message if Ollama isn't reachable
    model_dir = job["dest"]
    files_map, adapters_map = {}, {}
    for f in job["files"]:
        check_stop()
        full = os.path.join(model_dir, f["path"])
        if not os.path.isfile(full):
            raise OllamaError(f"{f['path']} is no longer in the library")
        digest = _known_sha(model_dir, f["path"])
        if not digest:
            job["status"] = "hashing"
            job["message"] = f"Calculating checksum of {f['path']}"
            h, n = hashlib.sha256(), 0
            with open(full, "rb") as fh:
                while True:
                    check_stop()
                    b = fh.read(4 * CHUNK)
                    if not b:
                        break
                    h.update(b)
                    n += len(b)
                    job["message"] = f"Calculating checksum of {f['path']} ({n * 100 // max(1, f['size'])}%)"
            digest = h.hexdigest()
            _remember_sha(model_dir, f["path"], digest)
        name = os.path.basename(f["path"])
        (adapters_map if f.get("role") == "adapter" else files_map)[name] = f"sha256:{digest}"

        job["status"] = "uploading"
        if blob_exists(digest):
            f["done"], f["status"], f["skipped"] = f["size"], "done", True
            job["message"] = f"Ollama already has {f['path']}"
            continue
        job["message"] = f"Sending {f['path']} to Ollama"
        f["status"] = "uploading"

        def prog(n, f=f):
            f["done"] = n
        upload_blob(full, digest, f["size"], prog, check_stop)
        f["status"] = "done"

    job["status"] = "creating"
    job["message"] = f"Creating {job['ollama_name']} in Ollama"
    params = {}
    if job["options"].get("num_ctx"):
        params["num_ctx"] = job["options"]["num_ctx"]

    def on_status(s):
        job["message"] = f"Ollama: {s}"
    create(job["ollama_name"], files_map, adapters=adapters_map or None, parameters=params or None,
           system=job["options"].get("system"), on_status=on_status)
    remember_ollama(model_dir, job["label"], job["ollama_name"])
    job["message"] = f"Ready in Ollama as {job['ollama_name']}"
