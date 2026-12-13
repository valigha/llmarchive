# Changelog

Every version is kept as its own image tag and GitHub Release, so you can go back to an earlier one.
`latest` always points at the newest build. Pin Unraid to a version to freeze it.

| Unraid Repository | Meaning |
| --- | --- |
| `ghcr.io/valigha/llmarchive:latest` | newest, may change |
| `ghcr.io/valigha/llmarchive:1.0.0` | that version, frozen |
| `ghcr.io/valigha/llmarchive:v1.0.0` | same image, `v` prefix |

To roll back: Unraid → Docker → edit the container → set **Repository** to the older version tag → Apply.

## 1.0.0

- **First release.** Paste a Hugging Face link (model page, file link, `owner/model` or `hf.co/owner/model:Q4_K_M`) and pick which sizes to download. GGUF repos list every quant with its bits, size and a quality note; split files and Unsloth quant folders count as one download; `mmproj` vision files and the README are offered as extras
- **Download queue** with live progress, speed and ETA; Pause, Resume, Cancel and Retry; parallel downloads and a speed limit in Settings
- **Resumable and verified**: partial files are kept, unfinished downloads continue after a restart or update, and every large file is checked against Hugging Face's SHA-256
- **Gated and private models** with a Hugging Face token (template or Settings, with a Test button)
- **Library** tab: what's on disk by model with quant tags; delete files or whole models, copy the path, get other sizes
- **Non-GGUF repos** (safetensors etc.) download as a whole, and a button finds GGUF versions of the model
- Optional "fits in memory" column, disk space check before downloading, files saved as 99:100 for Unraid
- The version shows next to the title in the web UI
