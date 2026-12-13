"""LLM Archive – web server (standard library only)."""
import base64
import hmac
import json
import mimetypes
import os
import signal
import sys
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
import downloader
import hf
import library

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
def _read_version():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "VERSION"), os.path.join(here, "..", "VERSION")):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            pass
    return os.environ.get("APP_VERSION", "dev")


VERSION = _read_version()


class Handler(BaseHTTPRequestHandler):
    server_version = "llmarchive"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter logs: only API writes and errors
        if self.command != "GET" or (args and str(args[1])[0] in "45"):
            sys.stderr.write("[web] %s %s\n" % (self.address_string(), fmt % args))

    # ---------------------------------------------------------------- plumbing
    def _auth_ok(self):
        if not config.WEB_PASSWORD:
            return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(hdr[6:]).decode().partition(":")
            except Exception:
                return False
            return hmac.compare_digest(pw, config.WEB_PASSWORD) and (
                not config.WEB_USER or hmac.compare_digest(user, config.WEB_USER))
        return False

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def _route(self, method):
        if not self._auth_ok():
            return self._send(401, {"error": "auth required"}, extra={"WWW-Authenticate": 'Basic realm="LLM Archive"'})
        u = urllib.parse.urlparse(self.path)
        path = u.path.rstrip("/") or "/"
        q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if path.startswith("/api/"):
                fn = getattr(self, f"api_{method}_" + path[5:].split("/")[0].replace("-", "_"), None)
                if not fn:
                    return self._send(404, {"error": "not found"})
                body = self._json() if method in ("post", "delete") else {}
                parts = path[5:].split("/")[1:]
                return self._send(200, fn(q, body, *parts))
            if method != "get":
                return self._send(405, {"error": "method not allowed"})
            return self._static(path)
        except hf.HFError as e:
            return self._send(400, {"error": str(e)})
        except (ValueError, KeyError) as e:
            return self._send(400, {"error": str(e).strip("'")})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_GET(self):
        self._route("get")

    def do_HEAD(self):
        self._route("get")

    def do_POST(self):
        self._route("post")

    def do_DELETE(self):
        self._route("delete")

    def _static(self, path):
        if path == "/":
            path = "/index.html"
        full = os.path.realpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(os.path.realpath(STATIC)) or not os.path.isfile(full):
            return self._send(404, "Not found", "text/plain")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    # ---------------------------------------------------------------- API
    def api_get_status(self, q, b):
        return {"version": VERSION, "disk": library.disk(), "settings": config.public(),
                "jobs": downloader.list_jobs()}

    def api_get_jobs(self, q, b):
        return downloader.list_jobs()

    def api_post_inspect(self, q, b):
        return hf.inspect(b.get("url", ""), token=config.get("hf_token") or None)

    def api_post_quantized(self, q, b):
        return hf.find_quantized(b["repo"], token=config.get("hf_token") or None)

    def api_post_download(self, q, b):
        """body: {repo, revision, sha, url, items:[{label, files:[{path,size,sha256}]}]}
        Each item becomes its own queue entry (one per quant)."""
        out = []
        for item in b.get("items", []):
            out.append(downloader.add(b["repo"], b.get("revision"), b.get("sha"), item["label"],
                                      item["files"], url=b.get("url")))
        if not out:
            raise ValueError("Pick at least one size to download")
        return out

    def api_post_jobs(self, q, b, job_id=None, what=None):
        if job_id == "clear":
            downloader.clear_finished()
            return {"ok": True}
        downloader.action(job_id, what)
        return {"ok": True}

    def api_get_library(self, q, b):
        return {"models": library.scan(), "disk": library.disk()}

    def api_delete_library(self, q, b):
        library.delete(b["repo"], b.get("path"))
        return {"ok": True}

    def api_get_settings(self, q, b):
        return config.public()

    def api_post_settings(self, q, b):
        config.update(b)
        return config.public()

    def api_post_token_check(self, q, b):
        tok = config.get("hf_token")
        if not tok:
            return {"ok": False, "error": "No token set"}
        try:
            who = hf.api_get("/api/whoami-v2", token=tok)
            return {"ok": True, "name": who.get("name"), "type": (who.get("auth") or {}).get("accessToken", {}).get("role")}
        except hf.HFError as e:
            return {"ok": False, "error": str(e)}


def _drop_privileges():
    """Run as PUID:PGID (Unraid default nobody:users = 99:100) so files on the
    array aren't owned by root."""
    if os.geteuid() != 0 or not (config.PUID and config.PGID):
        return
    uid, gid = int(config.PUID), int(config.PGID)
    if uid == 0:
        return
    for d in (config.CONFIG_DIR, config.MODELS_DIR):
        os.makedirs(d, exist_ok=True)
        for p in [d] + ([os.path.join(d, f) for f in os.listdir(d)] if d == config.CONFIG_DIR else []):
            try:
                os.chown(p, uid, gid)
            except OSError:
                pass
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    print(f"[llmarchive] running as uid={uid} gid={gid}", flush=True)


def main():
    try:
        os.umask(int(config.UMASK, 8))
    except ValueError:
        pass
    _drop_privileges()
    config.load()
    os.makedirs(config.MODELS_DIR, exist_ok=True)
    downloader.start()
    srv = ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler)
    srv.daemon_threads = True

    def _term(*_):  # `docker stop` sends SIGTERM: save the queue, then exit
        print("[llmarchive] stopping – queue saved, partial downloads will resume on next start", flush=True)
        downloader.save()
        os._exit(0)
    signal.signal(signal.SIGTERM, _term)
    print(f"[llmarchive] v{VERSION} listening on :{config.PORT} – models in {config.MODELS_DIR}, config in {config.CONFIG_DIR}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        downloader.save()


if __name__ == "__main__":
    main()
