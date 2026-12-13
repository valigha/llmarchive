# LLM Archive

A small Docker app for Unraid (or any Docker host). Paste a Hugging Face model link, pick the size you want (the GGUF quantization: Q4_K_M, Q5_K_M, Q8_0, F16, and so on) and it downloads to your server for later use. Everything happens in a web UI.

![icon](unraid/icon.png)

## Features

- **Paste almost any link.** It accepts a model page, a `/tree/...` or `/blob/...` file link, a `/resolve/...` download link, `owner/model`, or the Ollama style `hf.co/owner/model:Q4_K_M`. A link to a specific file or quant preselects it.
- **Pick the size and bits.** GGUF repos list every quant with its bit depth, download size, file count and a short quality note. Split files (`-00001-of-00003`) and Unsloth-style quant folders are grouped together. Vision projectors (`mmproj`) and the README are offered as extras.
- **Shows what fits.** Enter your VRAM or RAM in Settings and each size is marked *fits*, *tight* or *too big*.
- **Non-GGUF repos** (safetensors, MLX, AWQ and so on) download as a whole model. The app shows the repo's precision and can **find GGUF versions** of the model for you.
- **A download queue** with live progress, speed and ETA, plus pause, resume, cancel and retry. You can set how many models download in parallel and add an optional speed limit.
- **Downloads always resume.** Partial files are kept. A lost internet connection or a Hugging Face outage is waited out (retrying for as long as it takes), and unfinished downloads continue automatically after a container restart, update or server reboot.
- **SHA-256 verification** of every large file against Hugging Face's checksum.
- **Gated and private models** work with a Hugging Face token, set in the template or in the UI. A *Test* button checks the token.
- **A library** of what's on disk, grouped by model with quant tags. You can delete single files or whole models, copy the path, or get other sizes.
- **Disk space checks.** The header shows free space and which share or disk it comes from, and a download won't start if it won't fit. On Unraid, a share's free space is that of its *primary storage* (cache or array).
- **Unraid-friendly.** Files are written as `99:100` (nobody:users) with `UMASK=000`, and the queue is saved on `docker stop`.
- **No dependencies.** Pure Python standard library on Alpine, so the image is about 50 MB.

Files are saved as:

```
/mnt/user/models/
  bartowski/
    Qwen2.5-7B-Instruct-GGUF/
      Qwen2.5-7B-Instruct-Q4_K_M.gguf
      Qwen2.5-7B-Instruct-Q8_0.gguf
      .llmarchive.json        <- where it came from, commit, checksums
```

## Install on Unraid

**Option A: template (recommended)**

1. In Unraid go to **Docker → Template Repositories** (at the bottom of the Docker tab, Advanced view). Add
   `https://github.com/valigha/llmarchive` and save.
   *Or* copy `unraid/llmarchive.xml` to `/boot/config/plugins/dockerMan/templates-user/my-llmarchive.xml`.
2. Click **Add Container** and choose **llmarchive** from the template list.
3. Set the **Models** path (default `/mnt/user/models`). Optionally paste a Hugging Face token.
4. Apply, then open the WebUI at `http://<unraid-ip>:8585`.

**Option B: docker run**

```bash
docker run -d --name llmarchive --restart unless-stopped \
  -p 8585:8585 \
  -v /mnt/user/models:/models \
  -v /mnt/user/appdata/llmarchive:/config \
  -e PUID=99 -e PGID=100 \
  ghcr.io/valigha/llmarchive:latest
```

### Versions

The version lives in `VERSION` and shows next to the title in the web UI. Every push to `main` builds the image as
`ghcr.io/valigha/llmarchive:latest` **and** `:<version>` / `:v<version>`, and creates a GitHub Release from the matching
`CHANGELOG.md` section. Use `:latest` for easy updates, or pin a version tag to freeze it. See [CHANGELOG.md](CHANGELOG.md).

### Make the image available

The GitHub Action in `.github/workflows/publish.yml` builds the image (amd64 and arm64) on every push to `main`. After the first build:
GitHub → your profile → **Packages → llmarchive → Package settings → Change visibility → Public**, so Unraid can pull it without logging in.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HF_TOKEN` | – | Hugging Face read token, for gated or private models |
| `MAX_CONCURRENT` | `1` | Parallel downloads (1–8) |
| `VERIFY_SHA256` | `true` | Verify checksums |
| `AUTO_RESUME` | `true` | Continue unfinished downloads on start |
| `SPEED_LIMIT_MBPS` | `0` | Per-download speed limit in Mbit/s (0 = unlimited) |
| `TARGET_MEMORY_GB` | `0` | Your VRAM/RAM, for the "fits" column |
| `WEB_PASSWORD` / `WEB_USER` | – | Optional basic auth for the UI |
| `PUID` / `PGID` / `UMASK` | `99` / `100` / `000` | File ownership |
| `WEBUI_PORT` | `8585` | Port inside the container |
| `HF_ENDPOINT` | `https://huggingface.co` | Use a mirror (for example `https://hf-mirror.com`) |

All of these except the paths and port can also be changed in the web UI (⚙). UI changes are saved in `/config/settings.json` and take priority over the template values.

## Using the models later

- **Ollama:** create a `Modelfile` with `FROM /models/owner/model/file.gguf`, then run `ollama create mymodel -f Modelfile`. To do this, mount the same share into the Ollama container.
- **llama.cpp / llama-server:** run `-m /models/owner/model/file.gguf`. For split files, point at the `-00001-of-0000N` part.
- **LM Studio / Jan / koboldcpp:** point the models folder at the share. The `owner/model/file.gguf` layout matches LM Studio's.
- **vLLM / text-generation-webui:** use the full safetensors download folder.

## Development

```bash
# unit tests
python3 -m unittest discover -s tests -v

# run against a fake Hugging Face (no internet needed)
python3 tests/mock_hf.py 9100 &
HF_ENDPOINT=http://127.0.0.1:9100 MODELS_DIR=./data/models CONFIG_DIR=./data/config \
  python3 app/server.py
# open http://localhost:8585 and try TheBloke/Tiny-Llama-GGUF, acme/Tiny-Llama, secret/Gated-GGUF (token: hf_goodtoken)
```

Layout:

```
app/server.py       HTTP server + JSON API
app/hf.py           link parsing, Hub API, grouping files into quant options
app/downloader.py   queue, resumable/verified downloads, persistence
app/library.py      scanning and deleting what's on disk
app/static/         web UI (plain HTML/CSS/JS)
unraid/             Unraid template + icon
tests/              unit tests and a mock Hugging Face server
```
