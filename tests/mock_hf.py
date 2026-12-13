"""A tiny fake Hugging Face Hub for local testing.

    python tests/mock_hf.py 9100      # API on :9100, fake CDN on :9101

Then run the app with HF_ENDPOINT=http://127.0.0.1:9100.
The CDN rejects requests carrying an Authorization header (like S3 signed
URLs do) and supports Range requests, and serves slowly so pause/resume can
be tested."""
import hashlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9100
CDN = PORT + 1
RATE = int(sys.argv[2]) if len(sys.argv) > 2 else 8 * 1024 * 1024  # bytes/s per stream


def blob(seed, size):
    b = hashlib.sha256(seed.encode()).digest()
    return (b * (size // len(b) + 1))[:size]


MB = 1024 * 1024

QUANT_CARD = b"""---
quantized_by: TheBloke
base_model: acme/Tiny-Llama
---
## Llamacpp imatrix Quantizations of Tiny-Llama

Using llama.cpp release b4000 for quantization.

Original model: https://huggingface.co/acme/Tiny-Llama

| Filename | Quant type | File Size |
| -------- | ---------- | --------- |
| tiny-llama.Q8_0.gguf | Q8_0 | 9MB |
"""

BASE_CARD = b"""---
license: llama3.2
language: [en, de]
---
<div align="center"><img src="logo.png"/></div>

# Tiny-Llama

Tiny-Llama is a small 1.1B-parameter chat model trained on 3 trillion tokens. It is built for low-memory devices and fast local inference, with a 128K context window.

- Strong at short conversations and summarising.
- **Not** suitable for complex reasoning or code.

## Usage

```python
from transformers import AutoModelForCausalLM
```
"""
REPOS = {
    "TheBloke/Tiny-Llama-GGUF": {
        "gated": False,
        "files": {
            "README.md": QUANT_CARD,
            "tiny-llama.Q2_K.gguf": blob("q2", 3 * MB),
            "tiny-llama.Q4_K_M.gguf": blob("q4", 5 * MB),
            "tiny-llama.IQ4_XS.gguf": blob("iq4", 4 * MB + 17),
            "tiny-llama.Q8_0.gguf": blob("q8", 9 * MB),
            "F16/tiny-llama-F16-00001-of-00002.gguf": blob("f16a", 10 * MB),
            "F16/tiny-llama-F16-00002-of-00002.gguf": blob("f16b", 6 * MB),
            "mmproj-tiny-llama-f16.gguf": blob("mm", 1 * MB),
            "tiny-llama-Uncensored-LoRA.gguf": blob("lora", 1 * MB),
        },
        "gguf": {"total": 1_100_000_000, "architecture": "llama", "context_length": 131072},
        "card": {"license": "apache-2.0", "base_model": "acme/Tiny-Llama"},
    },
    "acme/Tiny-Llama": {
        "gated": False,
        "files": {
            "README.md": BASE_CARD,
            "config.json": blob("cfg", 700),
            "tokenizer.json": blob("tok", 9000),
            "model-00001-of-00002.safetensors": blob("st1", 6 * MB),
            "model-00002-of-00002.safetensors": blob("st2", 3 * MB),
            "original/consolidated.00.pth": blob("pth", 4 * MB),
        },
        "safetensors": {"total": 1_100_000_000, "parameters": {"BF16": 1_100_000_000}},
        "card": {"license": "llama3.2"},
    },
    "secret/Gated-GGUF": {
        "gated": "manual",
        "files": {"gated.Q4_K_M.gguf": blob("gated", 2 * MB)},
        "card": {},
    },
}
BLOBS = {}
for repo, r in REPOS.items():
    for p, data in r["files"].items():
        BLOBS[hashlib.sha256(data).hexdigest()] = data


def is_lfs(p):
    return p.endswith((".gguf", ".safetensors", ".pth"))


class API(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def j(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def authed(self):
        return self.headers.get("Authorization") == "Bearer hf_goodtoken"

    def do_GET(self):
        path, _, q = self.path.partition("?")
        if path == "/api/whoami-v2":
            return self.j(200, {"name": "valigha", "auth": {"accessToken": {"role": "read"}}}) if self.authed() else self.j(401, {"error": "bad token"})
        if path == "/api/models":
            if "base_model:quantized:acme/Tiny-Llama" in q or "Tiny-Llama" in q:
                return self.j(200, [{"id": "TheBloke/Tiny-Llama-GGUF", "downloads": 12345, "tags": ["gguf"]},
                                    {"id": "someone/Tiny-Llama-Q4-GGUF", "downloads": 50, "tags": ["gguf"]}])
            return self.j(200, [])
        if path.startswith("/api/models/"):
            rest = path[len("/api/models/"):]
            repo = "/".join(rest.split("/")[:2])
            r = REPOS.get(repo)
            if not r:
                return self.j(404, {"error": "Repository not found"})
            sib = []
            for p, data in r["files"].items():
                s = {"rfilename": p, "size": len(data)}
                if is_lfs(p):
                    s["lfs"] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                sib.append(s)
            info = {"id": repo, "author": repo.split("/")[0], "sha": "abc123", "gated": r["gated"], "private": False,
                    "downloads": 4242, "likes": 17, "pipeline_tag": "text-generation", "tags": ["gguf"] if "gguf" in r else [],
                    "cardData": r.get("card"), "siblings": sib, "lastModified": "2026-11-01T00:00:00Z"}
            if "gguf" in r:
                info["gguf"] = r["gguf"]
            if "safetensors" in r:
                info["safetensors"] = r["safetensors"]
                info["config"] = {"architectures": ["TinyLlamaForCausalLM"], "model_type": "tiny_llama"}
                info["tags"] = ["custom_code", "safetensors"]
                info["library_name"] = "transformers"
            return self.j(200, info)
        # /{owner}/{name}/resolve/{rev}/{path}
        parts = path.lstrip("/").split("/")
        if len(parts) >= 5 and parts[2] == "resolve":
            import urllib.parse
            repo = "/".join(parts[:2])
            fp = urllib.parse.unquote("/".join(parts[4:]))
            r = REPOS.get(repo)
            if not r or fp not in r["files"]:
                return self.j(404, {"error": "Entry not found"})
            if r["gated"] and not self.authed():
                return self.j(401, {"error": "gated"})
            data = r["files"][fp]
            if not is_lfs(fp):  # small files served directly
                return self._serve(data)
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{CDN}/blob/{hashlib.sha256(data).hexdigest()}?sig=x")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.j(404, {"error": "not found"})

    def _serve(self, data):
        rng = self.headers.get("Range")
        start = 0
        if rng and rng.startswith("bytes="):
            start = int(rng[6:].split("-")[0])
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data) - start))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        chunk = 256 * 1024
        try:
            for i in range(start, len(data), chunk):
                self.wfile.write(data[i:i + chunk])
                time.sleep(chunk / RATE)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Cdn(API):
    def do_GET(self):
        if self.headers.get("Authorization"):
            return self.j(400, {"error": "Only one auth mechanism allowed"})
        h = self.path.split("?")[0].rsplit("/", 1)[-1]
        if h not in BLOBS:
            return self.j(404, {"error": "no blob"})
        self._serve(BLOBS[h])


if __name__ == "__main__":
    a = ThreadingHTTPServer(("127.0.0.1", PORT), API)
    c = ThreadingHTTPServer(("127.0.0.1", CDN), Cdn)
    threading.Thread(target=c.serve_forever, daemon=True).start()
    print(f"mock hf on :{PORT}, cdn on :{CDN}", flush=True)
    a.serve_forever()
