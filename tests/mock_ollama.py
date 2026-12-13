"""A tiny fake Ollama server for testing the "Add to Ollama" feature.

    python tests/mock_ollama.py 11434

Implements GET /api/version, GET /api/tags, HEAD/POST /api/blobs/sha256:<d>
(verifies the digest of the uploaded bytes) and POST /api/create with the
`files` / `adapters` maps, streaming NDJSON status lines like Ollama does."""
import hashlib
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11434
BLOBS = {}    # digest -> size
MODELS = {}   # name -> request body
LOG = []


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def j(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/api/version":
            return self.j(200, {"version": "0.13.0-mock"})
        if self.path == "/api/tags":
            return self.j(200, {"models": [{"name": n, "model": n} for n in MODELS]})
        if self.path == "/_log":
            return self.j(200, {"log": LOG, "blobs": BLOBS, "models": MODELS})
        self.j(404, {"error": "not found"})

    def do_HEAD(self):
        if self.path.startswith("/api/blobs/sha256:"):
            d = self.path.rsplit(":", 1)[1]
            self.send_response(200 if d in BLOBS else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if self.path.startswith("/api/blobs/sha256:"):
            d = self.path.rsplit(":", 1)[1]
            h, left = hashlib.sha256(), n
            while left:
                b = self.rfile.read(min(left, 1 << 20))
                if not b:
                    break
                h.update(b)
                left -= len(b)
            if h.hexdigest() != d:
                return self.j(400, {"error": "digest mismatch"})
            BLOBS[d] = n
            LOG.append(("blob", d[:12], n))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/api/create":
            body = json.loads(self.rfile.read(n) or b"{}")
            LOG.append(("create", body.get("model"), body))
            missing = [k for k, v in {**body.get("files", {}), **(body.get("adapters") or {})}.items()
                       if v.split(":", 1)[1] not in BLOBS]
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            def line(o):
                self.wfile.write((json.dumps(o) + "\n").encode())
                self.wfile.flush()
            if missing:
                line({"error": f"missing blob for {missing[0]}"})
                self.close_connection = True
                return
            for st in ("parsing GGUF", "using existing layer sha256:abc", "writing manifest"):
                line({"status": st})
                time.sleep(0.2)
            MODELS[body["model"] if ":" in body["model"] else body["model"] + ":latest"] = body
            line({"status": "success"})
            self.close_connection = True
            return
        self.j(404, {"error": "not found"})


if __name__ == "__main__":
    print(f"mock ollama on :{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
