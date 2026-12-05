# AutoClip Pipeline

[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-pytest-brightgreen.svg)](tests/)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-ff69b4.svg)](https://github.com/rajputgam8/autoclip-pipeline/pulls)

**Turn any long video into vertical, captioned, ready-to-post YouTube Shorts — automatically.** One command downloads the source, finds the best moments, reframes to 9:16, burns word-synced captions and publishes to YouTube, TikTok and Instagram.

An automated **download → clip → reframe → caption → publish** pipeline built on three open-source projects:

| Stage | Project | Role in this repo |
| --- | --- | --- |
| 1. Ingest | [`yt-dlp/yt-dlp`](https://github.com/yt-dlp/yt-dlp) | Downloads videos, channels, playlists, or accepts local files |
| 2. Clip | [`ClipsAI/clipsai`](https://github.com/ClipsAI/clipsai) | Finds narrative clip boundaries and does speaker-aware 9:16 reframing |
| 3. Publish | [`gitroomhq/postiz-app`](https://github.com/gitroomhq/postiz-app) | Schedules/publishes the finished clips to YouTube, Instagram, TikTok, X, LinkedIn, etc. |

It adds the glue those projects do not ship: a normalized transcript layer, word-synced ASS captions, a dedup ledger, per-platform metadata, retries, dry-run mode, and a CLI/CI entrypoint.

```
                 ┌────────────┐   ┌──────────────────────┐   ┌─────────────────┐
 source URL ───▶ │  yt-dlp    │──▶│  ClipsAI / Whisper   │──▶│  ffmpeg render  │
 (or a file)     │ downloader │   │ clip find + reframe  │   │ 9:16 + captions │
                 └────────────┘   └──────────────────────┘   └────────┬────────┘
                                                                       │
                                          ┌────────────────────────────▼────────────┐
                                          │  metadata (hook, title, tags, settings)  │
                                          └────────────────────────────┬────────────┘
                                                                       │
                                          ┌────────────────────────────▼────────────┐
                                          │  Postiz public API  →  social platforms  │
                                          └─────────────────────────────────────────┘
```

## Demo

![AutoClip Pipeline demo](docs/demo.svg)

From a single URL to a framed, captioned vertical clip:

```bash
$ python -m autoclip run --source "https://youtu.be/XXXX" --limit 2
```

| Before | After |
| --- | --- |
| 16:9 long-form video | 1080×1920 vertical clip |
| No captions | Word-synced kinetic ASS captions |
| Manual trimming | AI-detected clip boundaries |
| Upload by hand | Auto-scheduled via Postiz |

> Record your own run and drop the GIF at `docs/demo.gif`, then swap the image
> above to `docs/demo.gif` for an even stronger demo.

### Sample output tree

```
work/rendered/<source_id>/
├── <id>_clip01.mp4     # 1080×1920, burned captions, loudness-normalized
├── <id>_clip01.jpg     # auto thumbnail for the platform preview
├── <id>_clip01.ass     # the subtitle file, reusable elsewhere
└── manifest.json       # clip boundaries, transcript, metadata
```

## Why a fallback engine exists

ClipsAI is excellent but heavy: it pulls in PyTorch, WhisperX, pyannote, MediaPipe and OpenCV (several GB) and needs Python 3.10/3.11 plus a Hugging Face token for diarization. AutoClip therefore has pluggable engines:

- `clipsai` – full ClipsAI `ClipFinder` + `resize()` speaker-aware reframing (best quality).
- `whisper` – `faster-whisper` transcription + sentence-boundary clip detection (small install).
- `fixed` – no models at all; evenly spaced windows so the pipeline always runs.

`engine: auto` picks ClipsAI if importable, then faster-whisper, then fixed. The rest of the pipeline is identical.

## 1. Install

### Minimal (runs immediately, `whisper`/`fixed` engines)

```bash
git clone <this-repo> autoclip-pipeline && cd autoclip-pipeline
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
sudo apt-get install -y ffmpeg          # macOS: brew install ffmpeg
curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh   # yt-dlp JS runtime
cp .env.example .env
cp config.example.yaml config.yaml
python -m autoclip doctor
```

### Full ClipsAI (recommended for podcasts/interviews)

Use **Python 3.10 or 3.11** (WhisperX/CTranslate2 wheels lag newer Pythons):

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements-clipsai.txt
```

Then set a Hugging Face token for pyannote in `.env` (accept the model terms at
`https://huggingface.co/pyannote/speaker-diarization-3.0`):

```bash
PYANNOTE_AUTH_TOKEN=hf_xxx
```

Without the token, ClipsAI clip *finding* still works; reframing falls back to a center crop.

## 2. Configure

Everything lives in `config.yaml` (see `config.example.yaml`). Secrets go in `.env`.

```yaml
sources:
  - "https://www.youtube.com/watch?v=VIDEO_ID"
  - "https://www.youtube.com/@channel/videos"   # use download.playlist_items to limit

clipping:
  engine: auto
  min_seconds: 20
  max_seconds: 90
  max_clips: 5
  caption_preset: pop        # autoclip presets
  fit_mode: crop             # crop | blur | pad

publishing:
  platforms: ["youtube", "instagram", "tiktok"]
  post_type: schedule        # now | schedule | draft
  dry_run: true              # keep true until you've verified the posts
```

Environment overrides: `POSTIZ_API_KEY`, `POSTIZ_BASE_URL`, `POSTIZ_DRY_RUN`, `POSTIZ_INTEGRATION_IDS`, `POSTIZ_PLATFORMS`, `AUTOCLIP_POST_TYPE`, `CLIP_ENGINE`, `CLIP_MODEL`, `CAPTION_PRESET`, `MIN_CLIP_SECONDS`, `MAX_CLIP_SECONDS`, `MAX_CLIPS_PER_VIDEO`, `BURN_CAPTIONS`, `AUTOCLIP_SOURCES`, `LOG_LEVEL`.

## 3. Connect Postiz

1. Deploy or use Postiz, then connect your social channels inside Postiz.
2. Create an API key (Postiz → organization/API settings).
3. Put it in `.env`:

```bash
POSTIZ_API_KEY=your_key
POSTIZ_BASE_URL=https://api.postiz.com   # or http://localhost:5000 for self-host
```

4. List connected channels and copy the ids you want (or just let AutoClip match `platforms`):

```bash
python -m autoclip integrations
```

AutoClip uses the documented public API: `GET /public/v1/integrations`, `POST /public/v1/upload`, `POST /public/v1/posts`, and `GET /public/v1/media/:id/status`. Per-platform `settings` blocks are generated to satisfy Postiz's validators (YouTube title/privacy/tags, TikTok `content_posting_method`, Instagram `post_type`, …).

> Postiz re-normalizes uploads to 1080×1920 H.264/AAC, which matches AutoClip's output exactly.

## 4. Run

```bash
# Full pipeline (dry run by default from config.example.yaml)
python -m autoclip run

# Explicit source and limit
python -m autoclip run --source "https://youtu.be/XXXX" --limit 2

# Render clips only, never publish
python -m autoclip clip --source ./recording.mp4 --engine fixed --max-clips 3

# Preview what would be published (writes data/publish-manifest.jsonl)
python -m autoclip run --dry-run

# Publish for real
POSTIZ_DRY_RUN=false python -m autoclip run --post-type schedule

# Publish an existing rendered clip
python -m autoclip publish work/rendered/<id>/<id>_clip01.mp4 --title "My title"
```

Outputs:

```
work/downloads/                 # source media + .info.json
work/transcripts/               # cached word-level transcripts
work/rendered/<source_id>/      # <id>_clipNN.mp4, .jpg thumbnails, .ass subtitles
data/state.json                 # dedup ledger (sources + clips + publish history)
data/publish-manifest.jsonl     # dry-run payloads
```

Re-running is safe: a source is skipped once processed and an individual clip is skipped once published. Delete `data/state.json` to force a full rebuild.

## 5. Automate (GitHub Actions / cron)

`.github/workflows/pipeline.yml` runs daily at 06:00 UTC and on manual dispatch. Add repository secrets:

| Secret | Purpose |
| --- | --- |
| `POSTIZ_API_KEY` | Publishing |
| `POSTIZ_BASE_URL` | Optional; self-hosted Postiz URL |
| `PYANNOTE_AUTH_TOKEN` | ClipsAI speaker-aware reframing |
| `AUTOCLIP_SOURCES` | Comma-separated URLs (or edit `config.yaml`) |
| `OPENAI_API_KEY` | Optional LLM metadata |

The workflow caches `data/` and `work/transcripts/` so the ledger and transcripts survive between runs.

For a plain VPS, run it from cron:

```cron
0 6 * * * cd /opt/autoclip-pipeline && .venv/bin/python -m autoclip run >> data/cron.log 2>&1
```

## 6. Architecture

| File | Responsibility |
| --- | --- |
| `autoclip/downloader.py` | yt-dlp options, playlist/channel handling, local-file input |
| `autoclip/transcribe.py` | ClipsAI/WhisperX + faster-whisper adapters, transcript cache |
| `autoclip/clipper.py` | `ClipFinder` integration, fallback clip detection, crop mapping |
| `autoclip/captions.py` | Word-synced ASS generation with 10 kinetic presets |
| `autoclip/media.py` | ffprobe, accurate cut, 9:16 crop/blur/pad, loudnorm, thumbnails |
| `autoclip/metadata.py` | Hook extraction, hashtags, per-platform Postiz settings |
| `autoclip/postiz.py` | Postiz public API client, integration matching, payload builder |
| `autoclip/publisher.py` | Upload once, create posts, dry-run manifest |
| `autoclip/pipeline.py` | Orchestration, dedup, stats, error isolation |
| `autoclip/state.py` | Atomic JSON ledger |
| `autoclip/cli.py` | `run`, `download`, `clip`, `publish`, `integrations`, `doctor`, `presets` |

## 7. Tests

```bash
pip install -e ".[dev]"
pytest
```

The suite covers config merging, caption generation, metadata/settings, Postiz payloads/client, the ledger, real ffmpeg rendering (1080×1920 + burned captions), and an end-to-end dry-run on a synthetic clip. Model-dependent paths (ClipsAI/faster-whisper) are imported lazily so tests need no GPU or downloads.

## 8. Troubleshooting

- **`No supported JavaScript runtime could be found`** – install Deno (`curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh`) and `pip install -r requirements.txt` (includes `yt-dlp-ejs`). Run `python -m autoclip doctor` to verify.
- **`Requested engine 'clipsai' is not installed`** – install `requirements-clipsai.txt` on Python 3.10/3.11, or use `whisper`/`fixed`.
- **Captions missing** – confirm `ffmpeg -filters | grep subtitles`; install an FFmpeg build with libass and DejaVu fonts (`fonts-dejavu-core`).
- **No integrations match** – connect channels in Postiz, run `python -m autoclip integrations`, then set `POSTIZ_INTEGRATION_IDS`.
- **TikTok post only lands as a draft** – set `tiktok_content_posting_method: DIRECT_POST`.
- **YouTube quota** – uploads consume API quota; with many clips use `post_type: schedule` and space them out.
- **YouTube/Instagram requiring re-auth** – refresh the channel connection inside Postiz; AutoClip never stores platform tokens.

## Compliance & responsible use

Only clip content you own or have explicit permission to reuse (e.g. official streamer clipping programs). Respect platform Terms of Service, copyright, and each platform's API rate limits. `yt-dlp` and ClipsAI are unaffiliated tools; you are responsible for how you use them.
