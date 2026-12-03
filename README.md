# PodClip

**Turn long YouTube podcasts into 9:16 vertical clips with word-highlighted subtitles (FastAPI + React).**

---

## Problem Solved

Long-form video podcasts often run 1–3+ hours, while short-form platforms (TikTok, YouTube Shorts, Instagram Reels) perform best with 30–60 second vertical (`9:16`) clips carrying punchy hooks and word-synced captions. Downloading and transcribing an entire multi-hour video just to test a few clips wastes bandwidth, disk space, and CPU time.

PodClip solves this with a **transcript-first, preview-before-render** workflow: it analyzes captions first to surface top moments, downloads only a small buffered slice of the clips you choose to preview, aligns word-level timestamps on that slice alone, and renders final `1080x1920` MP4s after you confirm framing, trim points, and subtitle wording.

---

## Features

- **AI Clip Discovery (Gemini):** Summarizes the podcast and recommends 3–5 non-overlapping 30–60s candidates snapped to sentence boundaries, with retry + exponential backoff on `429`/`503` responses.
- **Interactive `9:16` Framing Preview:**
  - Static per-clip OpenCV face detection (`Auto`) selects a fixed horizontal crop center so the speaker's face stays unclipped—or automatically recommends `Fit + Blur` when two wide speakers don't fit in a single `9:16` frame.
  - Manual overrides (`Left`, `Center`, `Right`, `Fit + Blur`) update live in the browser preview with zero server round-trip.
- **Word-by-Word Highlighted Subtitles:** Uses `faster-whisper` only on the selected clip segment to generate CapCut-style per-word timestamps rendered live over the browser preview and burned into `.ass` subtitles on export.
- **Buffered Trim Slider & Inline Word Editor:** Downloads an 8-second margin (configurable `5–10s`) around each candidate so you can fine-tune start/end cut points and fix misheard words before rendering.
- **Final `1080x1920` MP4 Export:** Renders H.264/AAC MP4 clips via `ffmpeg` (`libass`) with atomic output replacement and one-click download.

---

## Architecture

```text
[React + Vite UI (podclip/frontend)]
        |  HTTP JSON + Range 206 MP4 streams (/api proxy)
        v
[FastAPI JSON API (podclip/backend)]  (single-worker queue + atomic job.json)
   |
   +--> 1. Analyze : YouTube URL -> Captions (or yt-dlp audio + faster-whisper base w/ ETA)
   |                 -> Gemini structured JSON -> sentence snap + 30-60s + non-overlap filter
   |
   +--> 2. Prepare : Selected clip + margin -> yt-dlp section -> raw.mp4
   |                 -> faster-whisper small (word timestamps) + OpenCV static face framing
   |
   +--> 3. Render  : Confirmed trim + framing + edited words -> .ass highlight subtitles
                     -> ffmpeg (1080x1920 H.264/AAC) -> final.mp4
```

---

## Tech Stack

- **Backend:** Python 3.11+ (`uv`), FastAPI, Pydantic v2, Google GenAI (`gemini-3.5-flash-lite`), `faster-whisper` (`small`/`base` `int8`), OpenCV (`opencv-python-headless`), `ffmpeg` (`libass`), `yt-dlp`, `youtube-transcript-api`
- **Frontend:** React 18, TypeScript, Vite 6, Vitest

---

## Getting Started

### Prerequisites

- **FFmpeg** with `libass` / `ass` filter support (e.g., `winget install --id Gyan.FFmpeg -e` on Windows)
- **yt-dlp** (`winget install --id yt-dlp.yt-dlp -e`)
- **uv** (Python toolchain/venv manager)
- **Node.js 24+** (used by the Vite + React frontend and `yt-dlp` JS runtime)
- **Gemini API key** (`GEMINI_API_KEY` in `backend/.env`; optional at server boot, required when running analysis)

> **First-run Whisper model download:** On first execution, `faster-whisper` downloads CTranslate2 weights once into your local HuggingFace cache:
> - `small` (~500 MB) for word-level timestamps on selected clips (`WHISPER_CLIP_MODEL=small`)
> - `base` (~150 MB) for fallback transcription when a video has no YouTube captions (`WHISPER_FALLBACK_MODEL=base`)

### 1. Configure & Run the Backend (`podclip/backend`)

```powershell
cd podclip/backend
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY=your_key_here
uv python install 3.12
uv sync --extra dev
uv run uvicorn app.main:app --reload
```

Backend API runs at `http://127.0.0.1:8000` (health check: `GET /api/health`).

### 2. Run the Frontend (`podclip/frontend`)

In a second terminal:

```powershell
cd podclip/frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api/*` requests to `http://127.0.0.1:8000`.

### 3. Run Tests & Production Build

```powershell
# Backend tests
cd podclip/backend
uv run pytest -v

# Frontend typecheck, unit tests, and build
cd podclip/frontend
npx tsc --noEmit
npx vitest run
npm run build
```

---

## Screenshot

![PodClip Studio](docs/screenshot.png)

*(Add your UI screenshot at `docs/screenshot.png`.)*

---

## Limitations

- **Single local user:** Built without authentication, billing, or multi-tenant job queues; heavy tasks run sequentially in one worker thread to stay safe on 8 GB RAM laptops.
- **Static per-clip framing:** Face detection samples frames once per clip to set a fixed horizontal crop (or `Fit + Blur`); it does not perform realtime per-frame speaker tracking across camera cuts.
- **CPU transcription speed:** Without a CUDA GPU, `faster-whisper` (`int8` CPU) speed scales with CPU performance—fast on 30–60s clips, slower on long captionless podcasts using the `base` fallback.
- **External API & platform drift:** Available Gemini model IDs (e.g., `gemini-3.5-flash-lite`) and YouTube extraction rules (`yt-dlp` / JS challenge solvers) may change over time.

---

## Responsible Use

Respect YouTube's Terms of Service and applicable copyright laws. Use PodClip only with podcasts and video content you own or have permission to clip and republish.

---

## License

[MIT](LICENSE)
