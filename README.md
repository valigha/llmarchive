# LLM Archive

A small Docker app for Unraid (or any Docker host). Paste a Hugging Face model link, pick the size you want (the GGUF quantization: Q4_K_M, Q5_K_M, Q8_0, F16, and so on) and it downloads to your server for later use. Everything happens in a web UI.

![icon](unraid/icon.png)

## Features

- **Paste almost any link.** It accepts a model page, a `/tree/...` or `/blob/...` file link, a `/resolve/...` download link, `owner/model`, or the Ollama style `hf.co/owner/model:Q4_K_M`. A link to a specific file or quant preselects it.
- **Know what you're getting.** Each repo shows a short description from its model card (and from the original model's card for GGUF re-uploads), what the files work with (Ollama, LM Studio, vLLM...), what's missing, and the full model card on demand.
- **Pick the size and bits.** GGUF repos list every quant with its bit depth, download size, file count and a short quality note. Split files (`-00001-of-00003`) and Unsloth-style quant folders are grouped together. Vision projectors (`mmproj`) and the README are offered as extras.
- **Shows what fits.** Enter your VRAM or RAM in Settings and each size is marked *fits*, *tight* or *too big*.
- **Non-GGUF repos** (safetensors, MLX, AWQ and so on) download as a whole model. The app shows the repo's precision and can **find GGUF versions** of the model for you.
- **A download queue** with live progress, speed and ETA, plus pause, resume, cancel and retry. You can set how many models download in parallel and add an optional speed limit.
- **Downloads always resume.** Partial files are kept. A lost internet connection or a Hugging Face outage is waited out (retrying for as long as it takes), and unfinished downloads continue automatically after a container restart, update or server reboot.
- **SHA-256 verification** of every large file against Hugging Face's checksum.
- **Gated and private models** work with a Hugging Face token, set in the template or in the UI. A *Test* button checks the token.
- **One-click Ollama import.** Send any downloaded size to your Ollama container from the Library, or tick *Add to Ollama when finished* before downloading. A ready-to-use `Modelfile` is also written next to every size for doing it by hand. See [Using your models](#using-your-models).
- **Select all** sizes of a model with one checkbox.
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
      Modelfile.Q4_K_M        <- ready for `ollama create` (one per size)
      Modelfile.Q8_0
      .llmarchive.json        <- where it came from, commit, checksums, Ollama names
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
| `OLLAMA_URL` | – | Address of your Ollama, e.g. `http://192.168.1.10:11434`, for one-click import |
| `OLLAMA_MODELS_PATH` | `/models` | Where the models share is mounted *inside the Ollama container* (only used to write the manual commands) |

All of these except the paths and port can also be changed in the web UI (⚙). UI changes are saved in `/config/settings.json` and take priority over the template values.

## Using your models

### What you get

LLM Archive saves the **raw files exactly as they are on Hugging Face**. For GGUF repos that's one `.gguf` file per size (or a few `-0000N-of-0000M` parts for big models). A GGUF file is self-contained: weights, tokenizer and (usually) the chat template are all inside. Nothing is converted.

How you use them depends on the program:

| Program | How it uses the files | Extra copy? |
|---|---|---|
| **Ollama** | Needs a one-time *import* (automatic or manual, below) | **Yes** – Ollama copies the file into its own store |
| **llama.cpp / llama-server** | Reads the file directly: `-m /models/owner/model/file.gguf` | No |
| **LM Studio, Jan, koboldcpp, GPT4All** | Point their models folder at the share; `owner/model/file.gguf` is the layout LM Studio expects | No |
| **Open WebUI** | Doesn't run models itself – it uses Ollama or llama-server, so follow that row | – |
| **vLLM, text-generation-webui** | Use a non-GGUF (safetensors) download folder | No |

### Ollama – automatic (recommended)

LLM Archive uploads the file to Ollama over its API and creates the model. **Ollama doesn't need access to your models share for this.**

1. **Tell LLM Archive where Ollama is.** Open the web UI → ⚙ Settings → *Ollama address*, type e.g. `http://192.168.1.10:11434` (your Unraid IP and Ollama's port, which is `11434` by default; just typing the IP also works) and press **Test**. It should say *Connected to Ollama …*. Then **Save**. You can also set `OLLAMA_URL` in the template.
   - If both containers are on the same custom Docker network you can use the container name, e.g. `http://ollama:11434`.
2. **Send a model**, either way:
   - **Before downloading:** tick **Add to Ollama when finished** under the sizes table. Each size you download is imported as soon as it finishes.
   - **Something already downloaded:** Library tab → open the model → *Use with Ollama* → **Add to Ollama…** next to the size.
3. In the *Add to Ollama* window you can change:
   - **Model name** – the default is `<model>:<size>`, e.g. `qwen2.5-7b-instruct:q4_k_m`. This is the name you pick in Open WebUI or use with `ollama run`.
   - **LoRA adapter** – if the repo had LoRA `.gguf` files and you downloaded them. Only use an adapter with the exact base model it was made for.
   - **Vision projector (experimental)** – the `mmproj` file for image input. Whether this works depends on the model and your Ollama version.
   - **Context length** and **System prompt** – optional defaults baked into the Ollama model.
4. Progress shows in the **Downloads** tab (*hashing → uploading → creating*). When it says *Ready in Ollama as …*, the model is in `ollama list` and in Open WebUI's model picker.

Notes:
- **Disk space:** Ollama keeps its own copy, so an imported model uses space twice – once in your archive, once in Ollama's model folder. Sending the same file again (e.g. under another name or with a different system prompt) does not upload it again.
- Files downloaded by LLM Archive are already checksummed. Files you copied into the models folder yourself are checksummed once before the first upload (you'll see *hashing*).
- The Library shows which sizes are in Ollama (✓ *in Ollama as …*). Deleting a model in Ollama (`ollama rm name`) doesn't touch your archive, and the reverse.

### Ollama – manual

Use this if you'd rather not connect the two containers, or Ollama runs on another machine that can see the files.

**1. Give the Ollama container access to the models share** (one time). Unraid → Docker → click the Ollama icon → **Edit** → *Add another Path, Port, Variable…*:

| Config Type | Name | Container Path | Host Path | Access Mode |
|---|---|---|---|---|
| Path | Models | `/models` | `/mnt/user/models` | Read Only |

Apply. (If you use a different container path, put it in LLM Archive's Settings → *Models share as seen inside the Ollama container*, so the commands it shows are right.)

**2. Get the command.** LLM Archive writes a `Modelfile.<SIZE>` next to every downloaded size. In the Library click **Add to Ollama… → Manual steps** to see it, adjust the options, and copy the exact command, which looks like:

```bash
ollama create qwen2.5-7b-instruct:q4_k_m -f /models/bartowski/Qwen2.5-7B-Instruct-GGUF/Modelfile.Q4_K_M
```

**3. Run it** in the Ollama container: Unraid → Docker → Ollama icon → **Console**, paste, Enter. When it prints `success`, check with `ollama list` and try it with `ollama run qwen2.5-7b-instruct:q4_k_m`.

**Writing a Modelfile yourself.** A Modelfile is a small text file. Paths are relative to the Modelfile (or absolute paths inside the Ollama container):

```dockerfile
# the model – a single file …
FROM ./Qwen2.5-7B-Instruct-Q4_K_M.gguf
# … or a split model: keep the original part names and use a wildcard
# FROM ./Q8_0/Big-Model-Q8_0-*.gguf

# optional
ADAPTER ./my-lora.gguf            # LoRA made for this exact base model
PARAMETER num_ctx 16384           # context length
PARAMETER temperature 0.7
SYSTEM """You are a helpful assistant."""
```

Then `ollama create <name> -f /models/…/Modelfile`. Ollama reads the chat template from the GGUF, so you normally don't need a `TEMPLATE` line. If replies look garbled or never stop, the GGUF probably lacks a template; copy the `TEMPLATE` from the same model family on ollama.com.

### llama.cpp / llama-server

Mount the share into the container (e.g. `/models`) and start it with the file:

```bash
llama-server -m /models/bartowski/Qwen2.5-7B-Instruct-GGUF/Qwen2.5-7B-Instruct-Q4_K_M.gguf -c 16384 --port 8080
```

For a split model give the **first** part (`…-00001-of-0000N.gguf`); llama.cpp finds the rest. For vision add `--mmproj /models/…/mmproj-….gguf`; for a LoRA add `--lora /models/…/adapter.gguf`. Open WebUI can then use it as an OpenAI-compatible connection (`http://<ip>:8080/v1`).

### LM Studio, Jan, koboldcpp

Point the program's *models folder* at the share (`/mnt/user/models`, or the SMB share from your PC). LM Studio expects `publisher/model/file.gguf`, which is exactly how LLM Archive saves files, so everything shows up without importing or copying.

## Development

```bash
# unit tests
python3 -m unittest discover -s tests -v

# run against a fake Hugging Face (no internet needed)
python3 tests/mock_hf.py 9100 &
HF_ENDPOINT=http://127.0.0.1:9100 MODELS_DIR=./data/models CONFIG_DIR=./data/config \
  python3 app/server.py
# open http://localhost:8585 and try TheBloke/Tiny-Llama-GGUF, acme/Tiny-Llama, secret/Gated-GGUF (token: hf_goodtoken)

# a fake Ollama for the "Add to Ollama" feature (then set the Ollama address to 127.0.0.1)
python3 tests/mock_ollama.py 11434 &
```

Layout:

```
app/server.py       HTTP server + JSON API
app/hf.py           link parsing, Hub API, grouping files into quant options
app/downloader.py   queue, resumable/verified downloads, persistence
app/library.py      scanning and deleting what's on disk
app/ollama.py       Ollama import (API upload + create) and Modelfiles
app/static/         web UI (plain HTML/CSS/JS)
unraid/             Unraid template + icon
tests/              unit tests, a mock Hugging Face and a mock Ollama
```
