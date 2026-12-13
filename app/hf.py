"""Talking to the Hugging Face Hub: URL parsing, model info, and grouping
repository files into downloadable options (one per quantization)."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import config

UA = "llmarchive/1.0 (+https://github.com/valigha/llmarchive)"


class HFError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def open_url(url, token=None, headers=None, timeout=60, max_redirects=10):
    """GET a URL, following redirects by hand so that the Authorization header
    is only sent to the Hugging Face host (CDN redirects use signed URLs and
    may reject an extra Authorization header)."""
    base_host = urllib.parse.urlparse(config.HF_ENDPOINT).netloc
    hdrs = {"User-Agent": UA}
    hdrs.update(headers or {})
    for _ in range(max_redirects + 1):
        h = dict(hdrs)
        host = urllib.parse.urlparse(url).netloc
        if token and (host == base_host or host.endswith(".huggingface.co")):
            h["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=h)
        try:
            return _opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                e.close()
                continue
            raise
    raise HFError("Too many redirects")


def api_get(path, token=None):
    url = config.HF_ENDPOINT + path
    try:
        with open_url(url, token=token, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        if e.code == 401:
            raise HFError("Not authorized. The repository may be private or gated – add a Hugging Face token in Settings.", 401)
        if e.code == 403:
            raise HFError("Access denied. If this is a gated model, accept its license on huggingface.co with the account your token belongs to.", 403)
        if e.code == 404:
            raise HFError("Repository not found. Check the link (private repos also need a token).", 404)
        raise HFError(f"Hugging Face returned HTTP {e.code}: {body}", e.code)
    except urllib.error.URLError as e:
        raise HFError(f"Could not reach Hugging Face: {e.reason}")


# --------------------------------------------------------------------------- URLs

_REPO_RE = re.compile(r"^[A-Za-z0-9][\w.\-]*/[\w.\-]+$")


def parse_link(link):
    """Accepts any of:
        https://huggingface.co/org/model
        https://huggingface.co/org/model/tree/main[/subdir]
        https://huggingface.co/org/model/blob/main/file.gguf
        https://huggingface.co/org/model/resolve/main/file.gguf?download=true
        hf.co/org/model:Q4_K_M      (Ollama style)
        org/model
    Returns dict(repo, revision, path, quant)."""
    s = (link or "").strip()
    if not s:
        raise HFError("Paste a Hugging Face model link first.")
    s = re.sub(r"^(?:hf|ollama)\s+run\s+", "", s)  # pasted commands
    s = re.sub(r"^https?://", "", s, flags=re.I)
    s = re.sub(r"^(www\.)?(huggingface\.co|hf\.co)/", "", s, flags=re.I)
    s = s.split("#", 1)[0].split("?", 1)[0].strip("/")
    if s.startswith("datasets/") or s.startswith("spaces/"):
        raise HFError("That link is a dataset or Space, not a model.")
    if s.startswith("models/"):
        s = s[len("models/"):]
    parts = s.split("/")
    if len(parts) < 2:
        raise HFError("Could not find an 'owner/model' name in that link.")
    owner, name = parts[0], parts[1]
    quant = None
    if ":" in name:
        name, quant = name.split(":", 1)
    repo = f"{owner}/{name}"
    if not _REPO_RE.match(repo):
        raise HFError(f"'{repo}' doesn't look like a model name.")
    revision, path = "main", ""
    if len(parts) >= 4 and parts[2] in ("tree", "blob", "resolve"):
        revision = urllib.parse.unquote(parts[3])
        path = urllib.parse.unquote("/".join(parts[4:]))
    return {"repo": repo, "revision": revision, "path": path, "quant": quant}


# --------------------------------------------------------------------------- quant grouping

_QUANT_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"((?:UD-)?(?:I?Q[1-8](?:_[A-Z0-9]{1,3})*|TQ[12]_0|MXFP4(?:_MOE)?|BF16|FP16|FP32|F16|F32))"
    r"(?![A-Za-z0-9])",
    re.I,
)
_SPLIT_RE = re.compile(r"-(\d{5})-of-(\d{5})$")


def quant_of(path):
    """Extract a quantization label from a GGUF path, e.g. 'Q4_K_M'."""
    base = path.rsplit("/", 1)[-1]
    base = re.sub(r"\.gguf$", "", base, flags=re.I)
    base = _SPLIT_RE.sub("", base)
    hits = _QUANT_RE.findall(base)
    if not hits and "/" in path:  # e.g. unsloth puts split files in a Q4_K_M/ folder
        hits = _QUANT_RE.findall(path.rsplit("/", 1)[0].rsplit("/", 1)[-1])
    if not hits:
        return None
    q = hits[-1].upper()
    return {"FP16": "F16", "FP32": "F32"}.get(q, q)


def bits_of(quant):
    q = quant.upper().replace("UD-", "")
    if q in ("F32",):
        return 32
    if q in ("F16", "BF16"):
        return 16
    if q.startswith("MXFP4"):
        return 4
    m = re.match(r"T?I?Q(\d)", q)
    return int(m.group(1)) if m else None


# Rough quality notes shown in the UI (llama.cpp community consensus).
_NOTES = {
    "Q8_0": "Near-lossless", "Q6_K": "Excellent, very close to Q8",
    "Q5_K_M": "Great quality", "Q5_K_S": "Great quality",
    "Q4_K_M": "Recommended default", "Q4_K_S": "Good, slightly smaller",
    "IQ4_XS": "Good, compact", "Q4_0": "Legacy 4-bit",
    "Q3_K_L": "Lower quality", "Q3_K_M": "Lower quality", "Q3_K_S": "Low quality",
    "Q2_K": "Very low quality", "F16": "Full precision", "BF16": "Full precision",
    "F32": "Full 32-bit precision",
}

_LORA_RE = re.compile(r"(^|[^a-z])(lora|adapter)([^a-z]|$)", re.I)

_EXTRA_RE = re.compile(r"(^|/)(README\.md|LICENSE[^/]*|params|template|config\.json)$", re.I)


def _norm_files(siblings):
    out = []
    for s in siblings:
        path = s.get("rfilename") or s.get("path")
        if not path:
            continue
        lfs = s.get("lfs") or {}
        size = s.get("size")
        if size is None:
            size = lfs.get("size")
        out.append({
            "path": path,
            "size": int(size or 0),
            "sha256": lfs.get("sha256") or lfs.get("oid"),
        })
    return out


def build_options(files):
    """Group files into download options.
    GGUF repos -> one option per quant (+ vision projector files as extras).
    Other repos -> a single 'full model' option plus weight-format subsets."""
    ggufs = [f for f in files if f["path"].lower().endswith(".gguf")]
    options, extras = [], []

    if ggufs:
        groups = {}
        for f in ggufs:
            base = f["path"].rsplit("/", 1)[-1].lower()
            if "mmproj" in base or "projector" in base:
                extras.append(dict(f, kind="mmproj", label="Vision projector (mmproj) " + (quant_of(f["path"]) or "")))
                continue
            if _LORA_RE.search(base):
                extras.append(dict(f, kind="lora", label="LoRA adapter: " + f["path"].rsplit("/", 1)[-1]))
                continue
            q = quant_of(f["path"]) or f["path"].rsplit("/", 1)[-1]
            groups.setdefault(q, []).append(f)
        for q, fs in groups.items():
            fs.sort(key=lambda x: x["path"])
            bits = bits_of(q) if quant_of(fs[0]["path"]) else None
            options.append({
                "id": "gguf:" + q,
                "label": q,
                "format": "GGUF",
                "bits": bits,
                "note": _NOTES.get(q.upper().replace("UD-", ""), ("Unsloth Dynamic" if q.upper().startswith("UD-") else "")),
                "files": fs,
                "size": sum(f["size"] for f in fs),
                "split": len(fs) > 1,
            })
        options.sort(key=lambda o: (o["bits"] or 99, o["size"]))
        for f in files:
            if _EXTRA_RE.search(f["path"]) and f["path"].count("/") == 0:
                extras.append(dict(f, kind="info", label=f["path"]))
        return options, extras, "gguf"

    # Non-GGUF repo (safetensors / MLX / ONNX ...)
    weights = [f for f in files if re.search(r"\.(safetensors|bin|pt|pth|onnx|ckpt|msgpack|h5|npz)$", f["path"], re.I)]
    small = [f for f in files if f not in weights]
    st = [f for f in weights if f["path"].endswith(".safetensors") and not f["path"].startswith("original/")]
    fmt = "safetensors" if st else ("weights" if weights else "files")
    if st:
        core = st + small
        options.append({
            "id": "full:safetensors",
            "label": "Model (safetensors)",
            "format": "safetensors",
            "bits": None,
            "note": "Weights + config/tokenizer (skips duplicate .bin/.pth copies)",
            "files": sorted(core, key=lambda x: x["path"]),
            "size": sum(f["size"] for f in core),
            "split": len(st) > 1,
        })
    options.append({
        "id": "full:all",
        "label": "Entire repository",
        "format": "all files",
        "bits": None,
        "note": "Every file in the repo",
        "files": sorted(files, key=lambda x: x["path"]),
        "size": sum(f["size"] for f in files),
        "split": True,
    })
    return options, extras, fmt


def _guess_bits_from_name(repo, info):
    """For non-GGUF repos the precision is a property of the whole repo."""
    n = repo.lower()
    tags = [t.lower() for t in info.get("tags", [])]
    m = re.search(r"(\d)\s*-?bit", n)
    if m:
        return f"{m.group(1)}-bit"
    for key, lab in (("awq", "4-bit AWQ"), ("gptq", "GPTQ"), ("exl2", "EXL2"), ("fp8", "8-bit FP8"), ("int8", "8-bit"), ("int4", "4-bit"), ("nvfp4", "4-bit NVFP4")):
        if key in n or key in tags:
            return lab
    st = (info.get("safetensors") or {}).get("parameters") or {}
    if st:
        dt = max(st.items(), key=lambda kv: kv[1])[0]
        return {"BF16": "16-bit (BF16)", "F16": "16-bit (FP16)", "F32": "32-bit", "F8_E4M3": "8-bit FP8", "I8": "8-bit", "U8": "4-bit packed"}.get(dt, dt)
    return None


# --------------------------------------------------------------------------- model card

def fetch_readme(repo, revision="main", token=None, limit=400_000):
    """The repo's README.md (its model card) as text, or None."""
    q = urllib.parse.quote
    url = f"{config.HF_ENDPOINT}/{repo}/resolve/{q(revision, safe='')}/README.md"
    try:
        with open_url(url, token=token, timeout=20) as r:
            return r.read(limit).decode("utf-8", "replace")
    except Exception:
        return None


_FRONT_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)


def clean_card(text):
    """Model card markdown without YAML front matter, HTML comments/tags and images."""
    if not text:
        return ""
    t = _FRONT_RE.sub("", text.replace("\r\n", "\n"))
    t = re.sub(r"<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"<(script|style)\b.*?</\1>", "", t, flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</?(p|div|h[1-6]|li|tr|table)\b[^>]*>", "\n", t, flags=re.I)
    t = re.sub(r"<img\b[^>]*>", "", t, flags=re.I)
    t = re.sub(r"<[^>\n]+>", "", t)                      # any other tag, keep inner text
    t = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", t)  # linked badges
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)            # images
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _plain(md):
    md = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", md)          # links -> text
    md = re.sub(r"[*_`]{1,3}([^*_`]+)[*_`]{1,3}", r"\1", md)     # emphasis / code
    return re.sub(r"\s+", " ", md).strip()


_BORING = re.compile(r"^(using llama\.cpp|original model|quantization|run them|all quants|prompt format|"
                     r"download|how to|this repo(sitory)? contains (gguf|quantized)|static quants|weighted/imatrix|"
                     r"license|citation|bibtex|@misc|thanks|special thanks|join|discord|support)", re.I)


def summarize(md, max_chars=700):
    """First real paragraphs of a model card (skips headings, tables, code, badges)."""
    out, size = [], 0
    in_code = False
    for block in re.split(r"\n\s*\n", md):
        b = block.strip()
        if b.startswith("```") or in_code:
            in_code = (b.count("```") % 2 == 1) != in_code
            continue
        if not b or b.startswith(("#", "|", ">", "---", "===", "<")) or re.match(r"^[-*+] |^\d+\. ", b) and size:
            continue
        text = _plain(b if not re.match(r"^[-*+] ", b) else " ".join(l.lstrip("-*+ ") for l in b.splitlines()))
        if len(text) < 40 or _BORING.match(text) or text.count("http") > 2:
            continue
        out.append(text)
        size += len(text)
        if size >= max_chars or len(out) >= 3:
            break
    s = " ".join(out)
    if len(s) > max_chars + 200:
        s = s[:max_chars].rsplit(" ", 1)[0] + " …"
    return s


def compatibility(kind, info):
    """What the downloaded files can be used with, plus notes on what's missing."""
    tags = [t.lower() for t in info.get("tags", [])]
    lib = (info.get("library_name") or "").lower()
    pipe = (info.get("pipeline_tag") or "").lower()
    cfg = info.get("config") or {}
    arch = (cfg.get("architectures") or [None])[0]
    works, notes = [], []
    if kind == "gguf":
        works = ["Ollama", "llama.cpp", "LM Studio", "Jan", "koboldcpp"]
        notes.append("GGUF: ready to use. Pick a size, then Add to Ollama or point LM Studio / llama.cpp at the file.")
    elif lib == "mlx" or "mlx" in tags:
        works = ["MLX (Apple Silicon Macs)", "LM Studio on a Mac"]
        notes.append("MLX format only runs on Apple Silicon Macs – not on an Unraid server or in Ollama. Look for a GGUF version.")
    elif lib == "diffusers" or pipe in ("text-to-image", "image-to-image", "text-to-video", "image-to-video"):
        works = ["ComfyUI", "Diffusers", "Stable Diffusion WebUI / Forge"]
        notes.append("This is an image/video generation model, not a chat model – Ollama and LM Studio can't use it.")
    elif kind == "safetensors":
        works = ["vLLM", "Transformers", "SGLang"]
        notes.append("Original (unquantized) weights for GPU servers. Ollama, LM Studio and llama.cpp need a GGUF version – use Find GGUF versions below.")
    else:
        works = []
        notes.append("No GGUF or safetensors weights here – check the model card for how it's meant to be used.")
    if "custom_code" in tags:
        notes.append("Uses custom code (trust_remote_code): a new or unusual architecture, so GGUF / Ollama support is less likely or may lag behind.")
    if any(t in tags for t in ("gptq", "awq", "exl2", "fp8")) and kind != "gguf":
        notes.append("Already quantized for GPU servers (GPTQ/AWQ/EXL2/FP8) – for vLLM or text-generation-webui, not Ollama.")
    if info.get("gated"):
        notes.append("Gated: accept the license on the model page and add a Hugging Face token in Settings before downloading.")
    return {"works_with": works, "notes": notes, "architecture": arch, "model_type": cfg.get("model_type")}


def inspect(link, token=None):
    ref = parse_link(link)
    repo, rev = ref["repo"], ref["revision"]
    q = urllib.parse.quote
    path = f"/api/models/{q(repo, safe='/')}"
    if rev != "main":
        path += f"/revision/{q(rev, safe='')}"
    info = api_get(path + "?blobs=true", token=token)
    files = _norm_files(info.get("siblings", []))
    if not files:
        raise HFError("This repository has no files (or they are hidden without a token).")
    options, extras, kind = build_options(files)

    # Work out what the link points at so the UI can preselect it.
    preselect = []
    target = (ref["quant"] or "").upper()
    if ref["path"]:
        for o in options:
            if any(f["path"] == ref["path"] or f["path"].startswith(ref["path"].rstrip("/") + "/") for f in o["files"]):
                preselect.append(o["id"])
                break
        if not preselect:
            pq = quant_of(ref["path"])
            if pq:
                target = pq
    if target:
        for o in options:
            if o["label"].upper() == target:
                preselect = [o["id"]]

    card = info.get("cardData") or {}
    gguf = info.get("gguf") or {}
    st = info.get("safetensors") or {}
    params = gguf.get("total") or st.get("total")
    base_model = card.get("base_model")
    if isinstance(base_model, list):
        base_model = base_model[0] if base_model else None

    # Model card: this repo's summary, and for GGUF re-uploads the original model's too.
    card_md = clean_card(fetch_readme(repo, rev, token))
    about = {"summary": summarize(card_md), "card": card_md[:60_000], "base": None}
    if base_model and base_model != repo and _REPO_RE.match(base_model):
        base_md = clean_card(fetch_readme(base_model, "main", token))
        if base_md:
            about["base"] = {"repo": base_model, "summary": summarize(base_md), "url": f"{config.HF_ENDPOINT}/{base_model}"}
    langs = card.get("language")
    if isinstance(langs, str):
        langs = [langs]

    return {
        "about": about,
        "compat": compatibility(kind, info),
        "languages": (langs or [])[:8],
        "repo": repo,
        "revision": rev,
        "sha": info.get("sha"),
        "url": f"{config.HF_ENDPOINT}/{repo}",
        "author": info.get("author") or repo.split("/")[0],
        "name": repo.split("/")[1],
        "kind": kind,
        "pipeline": info.get("pipeline_tag"),
        "library": info.get("library_name"),
        "license": card.get("license") or next((t.split(":", 1)[1] for t in info.get("tags", []) if t.startswith("license:")), None),
        "downloads": info.get("downloads"),
        "likes": info.get("likes"),
        "last_modified": info.get("lastModified"),
        "gated": bool(info.get("gated")),
        "private": bool(info.get("private")),
        "params": params,
        "architecture": gguf.get("architecture"),
        "context_length": gguf.get("context_length"),
        "base_model": base_model,
        "precision": None if kind == "gguf" else _guess_bits_from_name(repo, info),
        "options": options,
        "extras": extras,
        "preselect": preselect,
        "total_size": sum(f["size"] for f in files),
        "file_count": len(files),
    }


def find_quantized(repo, token=None, limit=15):
    """Look for GGUF conversions of a (usually full-precision) model."""
    q = urllib.parse.quote
    seen, out = set(), []
    queries = [
        f"/api/models?filter=base_model:quantized:{q(repo, safe='/')}&sort=downloads&direction=-1&limit=40",
        f"/api/models?search={q(repo.split('/')[1])}&filter=gguf&sort=downloads&direction=-1&limit=40",
    ]
    for p in queries:
        try:
            res = api_get(p, token=token)
        except HFError:
            continue
        for m in res:
            mid = m.get("id") or m.get("modelId")
            tags = m.get("tags") or []
            if not mid or mid in seen or mid == repo:
                continue
            if "gguf" not in tags and "gguf" not in mid.lower():
                continue
            seen.add(mid)
            out.append({"id": mid, "downloads": m.get("downloads"), "likes": m.get("likes")})
    out.sort(key=lambda m: -(m.get("downloads") or 0))
    return out[:limit]
