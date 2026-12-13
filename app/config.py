"""Runtime configuration, read from environment variables with an optional
settings.json override in the config directory (editable from the web UI)."""
import json
import os
import threading

MODELS_DIR = os.environ.get("MODELS_DIR", "/models")
CONFIG_DIR = os.environ.get("CONFIG_DIR", "/config")
PORT = int(os.environ.get("WEBUI_PORT", "8585"))
HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
PUID = os.environ.get("PUID", "")
PGID = os.environ.get("PGID", "")
UMASK = os.environ.get("UMASK", "000")
WEB_USER = os.environ.get("WEB_USER", "")
WEB_PASSWORD = os.environ.get("WEB_PASSWORD", "")

# Settings that can be changed from the UI. Environment provides the defaults.
_DEFAULTS = {
    "hf_token": os.environ.get("HF_TOKEN", ""),
    "max_concurrent": int(os.environ.get("MAX_CONCURRENT", "1")),
    "verify_sha256": os.environ.get("VERIFY_SHA256", "true").lower() in ("1", "true", "yes"),
    "auto_resume": os.environ.get("AUTO_RESUME", "true").lower() in ("1", "true", "yes"),
    "memory_gb": float(os.environ.get("TARGET_MEMORY_GB", "0") or 0),
    "speed_limit_mbps": float(os.environ.get("SPEED_LIMIT_MBPS", "0") or 0),
    # Ollama integration
    "ollama_url": os.environ.get("OLLAMA_URL", "").strip().rstrip("/"),
    "ollama_models_path": os.environ.get("OLLAMA_MODELS_PATH", "/models").strip().rstrip("/") or "/models",
}

_lock = threading.Lock()
_settings = dict(_DEFAULTS)


def _path():
    return os.path.join(CONFIG_DIR, "settings.json")


def load():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        with open(_path()) as f:
            saved = json.load(f)
        with _lock:
            for k, v in saved.items():
                if k in _DEFAULTS:
                    _settings[k] = v
    except FileNotFoundError:
        pass
    except Exception as e:  # corrupt file: keep defaults
        print(f"[config] could not read settings.json: {e}")


def get(key):
    with _lock:
        return _settings[key]


def public():
    """Settings safe to send to the browser (token is masked)."""
    with _lock:
        s = dict(_settings)
    tok = s.pop("hf_token")
    s["hf_token_set"] = bool(tok)
    s["hf_token_hint"] = (tok[:4] + "…" + tok[-4:]) if len(tok) > 10 else ""
    s["models_dir"] = MODELS_DIR
    return s


def update(changes):
    with _lock:
        for k, v in changes.items():
            if k not in _DEFAULTS:
                continue
            if k == "hf_token" and v is None:
                continue
            default = _DEFAULTS[k]
            if isinstance(default, bool):
                v = bool(v)
            elif isinstance(default, int):
                v = max(1, min(8, int(v)))
            elif isinstance(default, float):
                v = max(0.0, float(v or 0))
            else:
                v = str(v).strip()
                if k == "ollama_url":
                    v = v.rstrip("/")
                    if v and "://" not in v:
                        v = "http://" + v
                    if v and v.count(":") == 1:  # no port given
                        v += ":11434"
                elif k == "ollama_models_path":
                    v = v.rstrip("/") or "/models"
            _settings[k] = v
        data = dict(_settings)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, _path())
