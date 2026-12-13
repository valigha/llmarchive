# Changelog

Every version is kept as its own image tag and GitHub Release, so you can go back to an earlier one.
`latest` always points at the newest build. Pin Unraid to a version to freeze it.

| Unraid Repository | Meaning |
| --- | --- |
| `ghcr.io/valigha/llmarchive:latest` | newest, may change |
| `ghcr.io/valigha/llmarchive:1.2.0` | that version, frozen |
| `ghcr.io/valigha/llmarchive:v1.2.0` | same image, `v` prefix |

To roll back: Unraid → Docker → edit the container → set **Repository** to the older version tag → Apply.

## 1.2.0

- **About this model**: inspecting a repo now shows a short description taken from its model card (the README on the Hugging Face page). For GGUF re-uploads, whose README is usually just a file table, it also shows the description of the **original model** they were made from
- **Works with**: tags showing what the files can be used with (Ollama / llama.cpp / LM Studio for GGUF, vLLM / Transformers / SGLang for safetensors, ComfyUI for image models, Macs only for MLX), plus notes on what's missing – e.g. "needs a GGUF version for Ollama", "uses custom code, so GGUF support may lag behind", "gated: needs a token"
- The model's architecture and languages are listed, and **Full model card** expands the whole README inside the page

## 1.1.0

- **Add to Ollama.** Send any downloaded size to your Ollama container in one click: Library → model → *Use with Ollama* → **Add to Ollama…**. LLM Archive uploads the file over Ollama's API and creates the model, so Ollama doesn't need access to the models share. Progress shows in the Downloads tab (hashing → uploading → creating); the Library then shows ✓ *in Ollama as …*
- **Add to Ollama when finished**: a tickbox under the sizes table imports each size as soon as its download completes
- The *Add to Ollama* window sets the model name (default `<model>:<size>`, e.g. `qwen2.5-7b-instruct:q4_k_m`), an optional LoRA adapter, vision projector (experimental), context length and system prompt. Split models are sent with all their parts; files Ollama already has aren't uploaded again
- **Modelfiles for doing it by hand**: a `Modelfile.<SIZE>` is written next to every downloaded size, and **Manual steps** shows it with the exact `ollama create` command to copy
- New settings (web UI or template): **Ollama address** (`OLLAMA_URL`) with a Test button, and **Models path inside Ollama** (`OLLAMA_MODELS_PATH`) for the manual commands
- README: a full *Using your models* guide – Ollama automatic and manual, writing your own Modelfile, llama.cpp, LM Studio and others

## 1.0.2

- **Select all sizes**: an **All** checkbox at the top of the sizes table ticks or clears every quant at once (GGUF repos). It shows a half-ticked state when only some are selected. Sizes already on disk aren't counted in the download total

## 1.0.1

- **Downloads never give up on a lost connection.** When the internet or Hugging Face can't be reached, or Hugging Face answers with a temporary error (429, 5xx), a download waits 5 s, then 10, 20, 40 s and so on up to 10 minutes between tries, for as long as it takes. It continues from the end of the partial file when the connection returns. The queue shows a **waiting** status with a countdown; Pause → Resume tries again at once. Before, it stopped with an error after about 2 minutes
- **A checksum mismatch downloads the file once more by itself** before reporting an error
- **Disk full is reported clearly** and keeps the partial file: free up space and press Retry to continue from where it stopped
- **On an Unraid user share, free space is checked per file** instead of for the whole download, because later files can overflow from the cache to the array
- **The header says where the free space comes from**, e.g. `Unraid share 'models'`. Hover it for a note: Unraid reports the free space of the share's *primary storage*, so a cache-first share shows the cache pool's free space, not the array's
- **LoRA adapter `.gguf` files are no longer listed as model sizes.** They now appear with the vision projector and README as optional extras

## 1.0.0

- **First release.** Paste a Hugging Face link (model page, file link, `owner/model` or `hf.co/owner/model:Q4_K_M`) and pick which sizes to download. GGUF repos list every quant with its bits, size and a quality note; split files and Unsloth quant folders count as one download; `mmproj` vision files and the README are offered as extras
- **Download queue** with live progress, speed and ETA; Pause, Resume, Cancel and Retry; parallel downloads and a speed limit in Settings
- **Resumable and verified**: partial files are kept, unfinished downloads continue after a restart or update, and every large file is checked against Hugging Face's SHA-256
- **Gated and private models** with a Hugging Face token (template or Settings, with a Test button)
- **Library** tab: what's on disk by model with quant tags; delete files or whole models, copy the path, get other sizes
- **Non-GGUF repos** (safetensors etc.) download as a whole, and a button finds GGUF versions of the model
- Optional "fits in memory" column, disk space check before downloading, files saved as 99:100 for Unraid
- The version shows next to the title in the web UI
