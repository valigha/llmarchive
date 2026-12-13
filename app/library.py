"""What's already on disk in the models folder."""
import json
import os
import shutil

import config
import downloader
import hf
import ollama


def scan():
    root = config.MODELS_DIR
    models = []
    if not os.path.isdir(root):
        return models
    for owner in sorted(os.listdir(root), key=str.lower):
        op = os.path.join(root, owner)
        if not os.path.isdir(op) or owner.startswith("."):
            continue
        for name in sorted(os.listdir(op), key=str.lower):
            mp = os.path.join(op, name)
            if not os.path.isdir(mp) or name.startswith("."):
                continue
            models.append(_describe(owner, name, mp))
    return [m for m in models if m["files"] or m["partial"]]


def list_files(mp):
    """Finished files in a model folder (relative paths), without our own
    bookkeeping files."""
    out = []
    for dp, dns, fns in os.walk(mp):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.startswith(".") or fn.endswith(".part") or fn.startswith("Modelfile"):
                continue
            full = os.path.join(dp, fn)
            try:
                out.append({"path": os.path.relpath(full, mp), "size": os.path.getsize(full)})
            except OSError:
                pass
    return out


def _describe(owner, name, mp):
    files, partial = [], 0
    for dp, dns, fns in os.walk(mp):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.startswith(".") or fn.startswith("Modelfile"):
                continue
            full = os.path.join(dp, fn)
            rel = os.path.relpath(full, mp)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if fn.endswith(".part"):
                partial += st.st_size
                continue
            files.append({"path": rel, "size": st.st_size, "mtime": st.st_mtime,
                          "quant": hf.quant_of(rel) if fn.lower().endswith(".gguf") else None})
    files.sort(key=lambda f: f["path"])
    man = {}
    try:
        with open(os.path.join(mp, ".llmarchive.json")) as fh:
            man = json.load(fh)
    except Exception:
        pass
    quants = sorted({f["quant"] for f in files if f["quant"] and not ollama.is_mmproj(f["path"]) and not ollama.is_lora(f["path"])})
    groups, mmproj, loras = ollama.gguf_groups(files)
    sent = man.get("ollama") or {}
    for g in groups:
        g["suggested_name"] = ollama.suggest_name(f"{owner}/{name}", g["quant"])
        g["ollama_names"] = sent.get(g["quant"], [])
        g["has_modelfile"] = os.path.exists(os.path.join(mp, ollama.modelfile_name(g["quant"])))
    return {
        "groups": groups,
        "mmproj": mmproj,
        "loras": loras,
        "repo": f"{owner}/{name}",
        "url": man.get("url") or f"https://huggingface.co/{owner}/{name}",
        "path": mp,
        "files": files,
        "quants": quants,
        "size": sum(f["size"] for f in files),
        "partial": partial,
        "managed": bool(man),
        "updated": max([f["mtime"] for f in files], default=0),
    }


def delete(repo, path=None):
    owner, name = repo.split("/", 1)
    base = downloader.safe_join(config.MODELS_DIR, owner, name)
    if path:
        target = downloader.safe_join(base, path)
        if os.path.isdir(target):
            shutil.rmtree(target)
        else:
            os.remove(target)
        # tidy empty folders
        d = os.path.dirname(target)
        while d != base and d.startswith(base) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)
        remaining = [x for x in os.listdir(base) if x != ".llmarchive.json"]
        if not remaining:
            shutil.rmtree(base)
    else:
        shutil.rmtree(base)
    owner_dir = os.path.dirname(base)
    if os.path.isdir(owner_dir) and not os.listdir(owner_dir):
        os.rmdir(owner_dir)


def disk():
    try:
        os.makedirs(config.MODELS_DIR, exist_ok=True)
        u = shutil.disk_usage(config.MODELS_DIR)
        m = downloader.mount_info(config.MODELS_DIR)
        fstype, src, root = m.get("fstype", ""), m.get("source", ""), m.get("root", "")
        if fstype == "fuse.shfs":
            share = root.strip("/").split("/")[0] if root not in ("", "/") else ""
            label = f"Unraid share '{share}'" if share else "Unraid user share"
            note = ("Unraid reports the free space of this share's primary storage. If this is your cache "
                    "pool rather than the array, change it under Shares → (your share) → Primary storage.")
        elif fstype:
            label = f"{src or fstype}" + (f" ({root})" if root not in ("", "/") else "")
            note = f"Filesystem {fstype} mounted at {m.get('mountpoint')}"
        else:
            label, note = "", ""
        return {"total": u.total, "used": u.used, "free": u.free, "label": label, "note": note,
                "fstype": fstype, "source": src, "root": root}
    except Exception:
        return None
