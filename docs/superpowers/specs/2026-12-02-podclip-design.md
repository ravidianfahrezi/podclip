# Design Spec: PodClip — Automatic Podcast-to-Vertical-Clip Web App (MVP)

**Date:** 2026-12-02
**Status:** Approved (with user revisions incorporated)
**Target Repo Location:** `podclip/docs/superpowers/specs/2026-12-02-podclip-design.md`

---

## 1. Intent & Why

Turn long-form YouTube podcast videos (1–3+ hours) into ready-to-post 30–60 second vertical (`9:16`) clips with CapCut-style word-by-word highlighted subtitles for TikTok, YouTube Shorts, and Instagram Reels.

This is a **personal productivity tool for a single user** (non-commercial), designed to run locally on a Windows laptop (~7.75 GB RAM, Intel UHD Graphics, no discrete NVIDIA GPU) or one small VPS. Priority: a **simple, cheap MVP** that avoids downloading or transcribing multi-hour videos when only a few 30–60s clips are needed, while giving an interactive browser preview (framing, trim slider, and live word-by-word subtitles) before final MP4 rendering.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Accept a YouTube podcast URL and produce an overall summary plus 3–5 non-overlapping 30–60s clip candidates with hook titles and summaries, snapped to sentence boundaries.
- Preview candidate clips in-browser **before** final video rendering:
  - Live `9:16` framing preview: static per-clip face detection (`auto`), manual overrides (`left` / `center` / `right`), and full-fit with blurred background (`blur_fit`) when two speakers do not fit in a single `9:16` crop.
  - Trim slider over a buffered download margin (5–10s before and after candidate range) so user can adjust cut points without re-downloading.
  - Live word-by-word highlighted subtitle preview synced to clip playback (word-level timestamps generated **only** on selected candidate clips).
  - Editable subtitle words before final render.
- Render final `1080x1920` H.264/AAC MP4 with burned-in `.ass` word-highlighted subtitles and download it.
- Strict separation: **all processing logic lives in Python (`FastAPI`)** as a JSON API; **frontend (`Vite + React`) is purely UI**.
- Delivery order: **Build and test the backend JSON API + processing pipeline end-to-end first, then build the React UI.**

### Non-Goals
- User accounts, login, billing, payments, multi-user concurrency, or horizontal scaling.
- Full-podcast video download or full-podcast word-level transcription when YouTube captions are available.
- Realtime frame-by-frame face tracking or multi-cut camera switching inside a single clip.
- Direct social media publishing/OAuth integrations.
- SSR or backend logic in Node.js (Vite + React replaces Next.js).

### Anti-Goals
- Running heavy local LLMs (Ollama 7B+) or full-length Whisper `large` models on CPU that exhaust 8 GB RAM.
- Adding Redis, Celery, Docker Compose, or SQL databases when single-process Python + atomic JSON persistence works cleanly.

---

## 3. Environment & Constraints

Observed local environment:
- OS: Windows
- Hardware: ~7.75 GB RAM, Intel(R) UHD Graphics (no NVIDIA/CUDA GPU)
- Installed runtimes/tools: `Python 3.9.0`, `Node v24.22.0`, `uv 0.13.1`, `winget v1.29.380`
- Missing on PATH (installed in Phase 1 setup): `ffmpeg` (with `libass`/`ass` filter), `yt-dlp`
- `uv` provisions a project-local Python 3.11+ virtual environment inside `backend/` without modifying global Python 3.9.

Operational constraints:
- Near-zero running cost (Gemini free tier + local `faster-whisper` CPU int8).
- Single-worker execution (`max_workers=1`) so heavy `ffmpeg` / `faster-whisper` jobs never run concurrently and exhaust 8 GB RAM.

---

## 4. Approaches Considered & Chosen

1. **Monolith Python (`FastAPI` + vanilla HTML/JS) + Cloud AI:** Skipped because user prefers flexible React UI for interactive word-by-word browser subtitle preview and trim controls.
2. **Monolith Python + 100% Offline Local AI (Ollama + Whisper):** Rejected because 3B+ local LLMs on an 8 GB RAM CPU laptop hurt responsiveness and hook quality.
3. **Vite + React Frontend + Python FastAPI JSON API (SELECTED):**
   - Vite + React replaces Next.js (no SSR/Node server logic needed).
   - FastAPI owns downloading, AI calls, transcription, face detection, `.ass` generation, FFmpeg rendering, and cleanup.
   - Backend JSON API is implemented and verified with unit/API tests and real smoke test before building the React UI.

---

## 5. System Architecture & Pipeline

```text
[Vite + React UI]  <--- HTTP JSON + MP4 Range Streams --->  [FastAPI Backend]
                                                                |
   Stage 1 (Analyze): YouTube URL -> Captions (or fallback audio+base Whisper w/ progress/ETA)
                      -> Gemini Flash (fixed JSON schema) -> Snap/Clamp/Dedup -> Summary + Clips
   Stage 2 (Prepare): Clip + 5-10s margin -> yt-dlp section -> raw.mp4
                      -> faster-whisper small int8 -> words.json
                      -> OpenCV static face detection -> suggested_mode & auto_crop_x
   Stage 3 (Render):  trim_start/end + framing_mode + words -> .ass -> ffmpeg 1080x1920 -> final.mp4
```

### Approved Decisions & Config Defaults
1. **LLM for Stage 1 (`Gemini Flash` via `GEMINI_API_KEY`):** Fixed JSON schema (`response_schema` + Pydantic validation). `GEMINI_API_KEY` defaults to `""` so server boots cleanly without it; analysis fails explicitly only when Stage 1 runs without a key. Config via `.env`: `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-2.5-flash`.
2. **Gemini Output Post-Processing & Validation:**
   - Snap each candidate `start_sec` and `end_sec` to nearest transcript segment boundaries so cuts never start/end mid-sentence.
   - Enforce duration `30.0 <= duration <= 60.0` seconds (expand/contract to nearest sentence boundaries when needed; drop segments that cannot satisfy `[30, 60]`).
   - Discard overlapping clips (keep higher-ranked non-overlapping segments; e.g. overlap threshold `> 0s` or minor boundary touch disallowed).
3. **Configurable `faster-whisper` Models (CPU `int8`):**
   - Selected clip word-level transcription (Stage 2): default **`small`** (`WHISPER_CLIP_MODEL=small`, `WHISPER_COMPUTE_TYPE=int8`).
   - Captionless fallback path (Stage 1): default **`base`** (`WHISPER_FALLBACK_MODEL=base`, `WHISPER_COMPUTE_TYPE=int8`, **not `tiny`**) after downloading audio-only (`yt-dlp -f ba`).
   - Fallback transcription tracks live `progress_pct` (0–100), `stage_message`, and `eta_sec` (computed from processed audio timestamp vs total audio duration and elapsed wall time) exposed via `GET /api/jobs/{job_id}` and rendered in UI.
4. **Clip Download Margin for Trim Slider:**
   - Stage 2 `prepare` downloads `[max(0, start_sec - margin), min(video_duration, end_sec + margin)]` where `CLIP_DOWNLOAD_MARGIN_SEC=8` (configurable `5..10s`).
   - `raw.mp4` and `words[]` share the buffered clip's `0.0`-based clock. Initial active window is `[trim_start_sec, trim_end_sec]` inside `raw.mp4`, editable in the React trim slider without re-downloading or re-transcribing.
5. **Static Per-Clip Face Detection, Manual Overrides, and Blur-Fit Mode:**
   - Sample ~8 evenly spaced frames inside the active trim window `[trim_start_sec, trim_end_sec]` of `raw.mp4` using OpenCV.
   - Detect faces (YuNet ONNX with Haar cascade fallback):
     - Single speaker cluster fitting within `9:16` width -> `suggested_mode = "auto"`, `auto_crop_x` (`0.0..1.0` horizontal center of crop window so face stays centered and unclipped).
     - Two+ wide speakers separated beyond one `9:16` crop width -> `suggested_mode = "blur_fit"`.
     - Zero faces detected -> `suggested_mode = "center"`, `auto_crop_x = 0.5`.
   - Manual overrides always available in preview & render: `auto`, `left`, `center`, `right`, `blur_fit`.
6. **Atomic Persistence & `data/jobs` Cleanup:**
   - All `data/jobs/{job_id}/job.json` writes go through temp file in same directory + `flush()` + `os.fsync()` + `os.replace()`, guarded by an in-process per-job lock.
   - Single-worker queue (`ThreadPoolExecutor(max_workers=1)`) prevents parallel FFmpeg/Whisper OOM.
   - Cleanup provided via: `DELETE /api/jobs/{job_id}`, `POST /api/jobs/cleanup` (deletes jobs older than `JOB_RETENTION_HOURS`, default `72`), plus optional startup prune helper.

---

## 6. Backend Specification (Phase 1 — Build & Test First)

### Directory Layout
- `backend/`
  - `pyproject.toml` (Python `>=3.11`, managed by `uv`)
  - `.env.example` (`GEMINI_API_KEY`, `GEMINI_MODEL`, `WHISPER_CLIP_MODEL=small`, `WHISPER_FALLBACK_MODEL=base`, `WHISPER_COMPUTE_TYPE=int8`, `CLIP_DOWNLOAD_MARGIN_SEC=8`, `JOB_RETENTION_HOURS=72`, `DATA_DIR=data`)
  - `app/config.py` (Pydantic settings)
  - `app/models.py` (Pydantic schemas for jobs, clips, progress/ETA, words, API requests/responses)
  - `app/services/jobs.py` (atomic `job.json` store, single-worker queue, delete/TTL cleanup)
  - `app/services/youtube.py` (URL validation, metadata, caption extraction `id`/`en`/auto fallback, audio-only download, buffered section download)
  - `app/services/analyzer.py` (Gemini structured JSON call + sentence-boundary snapping + 30–60s validation + overlap removal)
  - `app/services/transcriber.py` (`faster-whisper` wrapper with `small` clip word-timestamps + `base` fallback transcription with progress/ETA callback)
  - `app/services/framing.py` (OpenCV static face detection over sampled frames -> `auto_crop_x` & `suggested_mode`)
  - `app/services/renderer.py` (CapCut-style word-highlight `.ass` generator + `ffmpeg` trim & `1080x1920` render for `auto/left/center/right/blur_fit`)
  - `app/main.py` (FastAPI app, CORS, JSON routes, MP4 Range streaming)
  - `tests/` (unit tests + API integration tests + opt-in smoke script)

### JSON API Endpoints
1. `GET /api/health` -> `{ "ok": true, "ffmpeg": true, "yt_dlp": true, "gemini_configured": true, "whisper_clip_model": "small", "whisper_fallback_model": "base" }`
2. `GET /api/jobs` -> lists existing jobs (summary metadata) for cleanup/history UI.
3. `POST /api/jobs` `{ "youtube_url": "..." }` -> `202` `{ "job_id", "status": "queued" }`.
4. `GET /api/jobs/{job_id}` -> full job state including `status` (`queued|analyzing|ready|failed`), `progress_pct`, `eta_sec`, `stage_message`, `error`, `video_meta`, `video_summary`, and `clips[]` (with `buffer_start_sec`, `buffer_end_sec`, `trim_start_sec`, `trim_end_sec`, `prepare_status`, `render_status`, `suggested_mode`, `auto_crop_x`, `words[]`, `raw_video_url`, `final_video_url`).
5. `DELETE /api/jobs/{job_id}` -> removes job directory from `data/jobs` (rejects with `409` if job currently active in worker queue).
6. `POST /api/jobs/cleanup` `{ "older_than_hours": 72 }` -> deletes expired non-active jobs, returns `{ "deleted_job_ids": [...] }`.
7. `POST /api/jobs/{job_id}/clips/{clip_id}/prepare` -> `202` `{ "clip_id", "prepare_status": "preparing" }`. Downloads buffered section (`margin = CLIP_DOWNLOAD_MARGIN_SEC`), extracts mono 16 kHz WAV, runs `faster-whisper` (`WHISPER_CLIP_MODEL`, default `small` `int8`) with word timestamps, detects static faces inside active trim range -> sets `suggested_mode` & `auto_crop_x`.
8. `GET /api/jobs/{job_id}/clips/{clip_id}/raw.mp4` -> `FileResponse` supporting HTTP Range requests.
9. `POST /api/jobs/{job_id}/clips/{clip_id}/render` `{ "framing_mode": "auto|left|center|right|blur_fit", "trim_start_sec": 8.0, "trim_end_sec": 54.0, "words": [...] }` -> `202` `{ "clip_id", "render_status": "rendering" }`. Trims `raw.mp4` to `[trim_start_sec, trim_end_sec]`, shifts word timestamps relative to `trim_start_sec`, builds `.ass` highlight file, renders `1080x1920` H.264/AAC MP4.
10. `GET /api/jobs/{job_id}/clips/{clip_id}/final.mp4` -> `FileResponse` for preview/download.

### Backend Verification Plan (Before UI)
- `pytest` unit + FastAPI TestClient integration suite covering:
  - Sentence-boundary snapping, 30–60s clamping/rejection, and overlap removal.
  - Atomic `job.json` writes (no partial file exposure, cleanup deletes inactive jobs and refuses active jobs).
  - Margin calculation (`buffer_start_sec`, `buffer_end_sec`, `trim_start_sec`, `trim_end_sec`) and render word-timestamp shifting.
  - Static face detection heuristic (`0` faces -> `center`, `1` face -> `auto` clamped X, `2` wide faces -> `blur_fit`) and FFmpeg filtergraphs (`auto/left/center/right/blur_fit`).
  - `.ass` CapCut word-highlight generation + escaping.
  - Mocked end-to-end API flow + fallback transcription progress/ETA updates.
- Real local smoke verification on a real YouTube podcast video once `ffmpeg` and `yt-dlp` are installed.

---

## 7. Frontend Specification (Phase 2 — Vite + React)

Pure client UI in `frontend/` using `Vite` + `React` + `TypeScript`, proxying `/api` to `http://localhost:8000`.

### User Flow & Layout
1. **URL Input, Progress/ETA & Cleanup Bar:**
   - Input YouTube URL + `Analisis` button + button to clear current/old jobs (`Bersihkan Job Lama` calling `POST /api/jobs/cleanup`).
   - Persists active `job_id` in URL query (`?job=...`) and `localStorage`.
   - While `queued` or `analyzing`, polls `GET /api/jobs/{job_id}` and renders queue status (waiting in single-worker queue vs active), stage label + progress bar (`progress_pct`) + remaining time estimate (`eta_sec`) — especially clear when fallback Whisper `base` runs on uncaptioned podcasts.
   - Root `README.md` documents setup and notes that first-run `faster-whisper` execution downloads model weights once (`small` ~500 MB, `base` ~150 MB).
2. **Summary & Candidate List:**
   - Displays podcast metadata, `video_summary`, and non-overlapping 30–60s clip cards (`title`, `summary`, `reason`, timestamps, `Preview Klip` button).
3. **Clip Studio (Live Preview + Trim + Subtitles + Render):**
   - **Left column — Live 9:16 Preview Player:**
     - `aspect-[9/16]` viewport playing `raw_video_url` looped/clamped to `[trim_start_sec, trim_end_sec]`.
     - Live CSS framing preview (`auto`, `left`, `center`, `right`, `blur_fit`).
     - Live word-by-word highlighted subtitle overlay synced to `video.currentTime` (`requestAnimationFrame`), matching backend `.ass` word grouping and active highlight.
   - **Right column — Controls:**
     - Dual-handle / numeric trim slider within `raw.mp4` (`0..raw_duration`, enforcing valid clip length).
     - Framing selector: `Auto`, `Kiri`, `Tengah`, `Kanan`, `Fit + Blur` (instant preview update).
     - Editable subtitle word list (fix typos before render).
     - `Render MP4` button + render status + `Download MP4` button.

---

## 8. Left to the Builder

- Exact `.ass` visual styling parameters (Windows-safe bold font such as Arial/Montserrat/Impact, font size, outline/shadow values, highlight color hex, `MarginV`) and matching React CSS subtitle overlay styling.
- OpenCV YuNet ONNX weights fetch/cache vs Haar cascade fallback and 2-speaker spread threshold tuning.
- Exact Gemini prompt phrasing and retry handling on malformed responses.
- Visual styling and layout polish of the Vite + React UI.
