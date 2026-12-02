# PodClip MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build PodClip, a single-user local web app that turns long YouTube podcasts into 30–60s vertical (`9:16`) MP4 clips with CapCut-style word-by-word highlighted subtitles, featuring interactive browser preview before final rendering.

**Architecture:** All processing logic (YouTube fetch, Gemini analysis, `faster-whisper` transcription, OpenCV static face detection, `.ass` generation, FFmpeg rendering, atomic `job.json` persistence) runs inside a Python FastAPI JSON API (`backend/`), built and verified first. A pure-UI Vite + React + TypeScript client (`frontend/`) proxies `/api` to FastAPI to render queue/progress/ETA, live CSS `9:16` crop/blur-fit preview, trim slider, editable word list, and synced word-by-word subtitles.

**Tech Stack:** Python 3.11+ (`uv`), FastAPI, Pydantic v2, `yt-dlp`, `youtube-transcript-api`, `google-genai`, `faster-whisper` (`small`/`base` `int8`), `opencv-python-headless`, `ffmpeg` (`libass`), `pytest`; Vite, React 18, TypeScript, Vitest.

**Spec:** [docs/superpowers/specs/2026-12-02-podclip-design.md](../specs/2026-12-02-podclip-design.md)

---

## Global Constraints

- Single-user local tool (~7.75 GB RAM, Intel UHD Graphics, no CUDA GPU); never add auth, billing, Redis, Celery, Docker, or SQL databases.
- Heavy tasks (`analyze`, `prepare`, `render`) execute sequentially via `ThreadPoolExecutor(max_workers=1)`.
- `gemini_api_key` defaults to `""` so app startup and `/api/health` succeed without a key; missing key errors only when Stage 1 analysis actually runs.
- Never download full multi-hour video when YouTube captions exist; Stage 2 downloads only selected clip + `CLIP_DOWNLOAD_MARGIN_SEC` (default `8s`, configurable `5–10s`).
- `faster-whisper` defaults: `small` (`int8`) for selected clip word-level timestamps (`WHISPER_CLIP_MODEL`), `base` (`int8`) for captionless fallback (`WHISPER_FALLBACK_MODEL`, never `tiny`), both configurable via `.env`.
- Run `ffmpeg` in Stage 3 with `cwd` set to the clip folder and pass the `.ass` file by relative filename inside `-filter_complex` (`split=2` for `blur_fit`).
- All `job.json` writes must be atomic (`temp` + `flush` + `os.fsync` + `os.replace`) under a per-job lock.
- Phase 1 (`backend/` JSON API + tests + smoke run) completes and passes before starting Phase 2 (`frontend/`).
- Prefix shell commands with `rtk` in this workspace environment; Windows PowerShell uses `;` rather than `&&`.

## Review Focus

1. **Invalid / uncaptioned URLs & missing `GEMINI_API_KEY`:** Boot cleanly with empty `gemini_api_key`, reject bad URLs (`422`), fail explicitly only when Stage 1 analysis runs without a key, and fall back to audio download + `base` Whisper with live `progress_pct`/`eta_sec` when captions are absent. (Pinned in Tasks 1, 3, 4, 5, 8)
2. **Malformed, tied, or overlapping Gemini clip candidates:** Snap timestamps to transcript segment boundaries (deterministic tie-break to smaller timestamp), drop `< 20s` clips, extend `[20s, 30s)` along boundaries when possible, contract `> 60s`, and remove overlapping clips. (Pinned in Task 5)
3. **Boundary clips, trim edits, & HTTP Range 206 streaming:** Clamp download buffers to `[0, video_duration]`, validate `trim_start_sec`/`trim_end_sec` (`>= 5s` duration within `raw.mp4`), shift/filter words cleanly, and support `206 Partial Content` on `raw.mp4`. (Pinned in Tasks 3, 7, 8)
4. **FFmpeg `filter_complex` (`split=2` `blur_fit`), relative `.ass` with `cwd=clip_dir`, ASS escaping, & React crop mapping `(x - c/2)/(1 - c)`:** Verify all 5 framing modes with real `ffmpeg` + `ffprobe`, escape `{`, `}`, `\`, `\n`, and verify React `object-position` math. (Pinned in Tasks 6, 7, 9)
5. **Concurrent job reads/deletes, queue status visibility, & cleanup:** Atomic `os.replace` writes, `409 Conflict` when deleting active job, queue state surfaced to UI, and TTL cleanup for expired inactive jobs. (Pinned in Tasks 2, 8, 10)

---

## File Structure

- **Root (`podclip/`)**
  - `.gitignore`, `README.md` (setup, env vars, first-run model download notice, run instructions)
- **Backend (`podclip/backend/`)**
  - `pyproject.toml`, `.env.example` — `uv` project metadata (`python >= 3.11`), runtime/test deps.
  - `app/config.py` — `Settings` loaded from `.env` (`gemini_api_key: str = ""`).
  - `app/models.py` — Pydantic domain/API schemas (`JobState`, `ClipItem`, `WordToken`, `TranscriptSegment`, etc.).
  - `app/services/jobs.py` — `JobStore` (atomic `job.json`, per-job lock, `max_workers=1` executor, queue tracking, delete, TTL cleanup).
  - `app/services/youtube.py` — URL validation, metadata, caption fetcher (`id`/`en`/auto fallback), audio downloader, buffered section downloader.
  - `app/services/transcriber.py` — `faster-whisper` service (`base` fallback w/ progress+ETA callback, `small` clip word-timestamps).
  - `app/services/analyzer.py` — Gemini structured JSON client + sentence-boundary snapping + 30–60s validation + overlap removal.
  - `app/services/framing.py` — OpenCV static face detection + crop/`blur_fit` heuristic + unified `-filter_complex` builder (`split=2` for `blur_fit`).
  - `app/services/renderer.py` — 2–3 word line chunking, trim shifting, `.ass` CapCut highlight generator, FFmpeg `1080x1920` encoder (`cwd=clip_dir`, relative `.ass`).
  - `app/services/pipeline.py` — Orchestrates `analyze`, `prepare`, and `render` jobs updating `JobStore` + queue state.
  - `app/main.py` — FastAPI app, CORS, 10 JSON/media routes.
  - `tests/test_*.py` — Unit & FastAPI TestClient suites.
  - `scripts/smoke_e2e.py` — Opt-in full API end-to-end smoke script.
- **Frontend (`podclip/frontend/`)**
  - `package.json`, `vite.config.ts`, `tsconfig.json`, `index.html`
  - `src/types.ts` — TypeScript API types + `groupWordsIntoChunks` + `getActiveSubtitleState` + `clampTrimRange` + `computeObjectPositionPercent`.
  - `src/api.ts` — Typed `fetch` wrapper for `/api/...`.
  - `src/components/JobHeader.tsx` — URL input, cleanup button, queue status badge, progress bar + ETA display, podcast summary card.
  - `src/components/ClipList.tsx` — Candidate clip cards with `Preview Klip` trigger.
  - `src/components/ClipStudio.tsx` — `9:16` CSS framing preview (`auto/left/center/right/blur_fit` via `(x - c/2)/(1 - c)`), synced `requestAnimationFrame` word-highlight overlay, trim slider, editable words, queue/render status & download actions.
  - `src/App.tsx`, `src/main.tsx`, `src/index.css`
  - `src/types.test.ts` — Vitest unit tests for chunking, active word highlighting, trim bounds, and `object-position` formula.

---

### Task 1: Project Repo, System Dependencies (`ffmpeg`, `yt-dlp`), Config & Core Schemas

**Files:**
- Create: `podclip/.gitignore`
- Create: `podclip/README.md`
- Create: `podclip/backend/pyproject.toml`
- Create: `podclip/backend/.env.example`
- Create: `podclip/backend/app/__init__.py`
- Create: `podclip/backend/app/config.py`
- Create: `podclip/backend/app/models.py`
- Test: `podclip/backend/tests/test_config_and_models.py`

**Interfaces:**
- Produces:
  - `Settings` in `app/config.py` (`gemini_api_key: str = ""`, `gemini_model: str = "gemini-2.5-flash"`, `whisper_clip_model: str = "small"`, `whisper_fallback_model: str = "base"`, `whisper_compute_type: str = "int8"`, `clip_download_margin_sec: float = 8.0`, `job_retention_hours: int = 72`, `data_dir: Path = Path("data")`) and `get_settings() -> Settings`.
  - Models in `app/models.py`: `FramingMode = Literal["auto", "left", "center", "right", "blur_fit"]`, `WordToken(text: str, start: float, end: float)`, `TranscriptSegment(text: str, start: float, end: float)`, `VideoMeta(title: str, duration_sec: float, thumbnail_url: str | None = None)`, `ClipItem(...)` (including `source_width: int = 1920`, `source_height: int = 1080`, `buffer_start_sec`, `buffer_end_sec`, `trim_start_sec`, `trim_end_sec`, `prepare_status`, `render_status`, `suggested_mode`, `auto_crop_x`, `words`, `raw_video_url`, `final_video_url`), `JobState(...)` (including `queue_pending: int = 0`, `progress_pct: float = 0.0`, `eta_sec: float | None = None`, `stage_message: str = ""`), `CreateJobRequest`, `PrepareClipRequest`, `RenderClipRequest`, `CleanupRequest`, `HealthResponse`.

- [ ] **Step 1: Initialize git repo on a feature branch and check/install `ffmpeg` and `yt-dlp`**

Run inside `podclip`:
```powershell
git init -b main
git checkout -b feat/podclip-mvp
rtk winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
rtk winget install --id yt-dlp.yt-dlp -e --accept-source-agreements --accept-package-agreements
```
Verify `rtk ffmpeg -version` (showing `--enable-libass`) and `rtk yt-dlp --version` succeed (refresh PATH if winget added user/machine PATH entries).

- [ ] **Step 2: Create `.gitignore`, initial `README.md`, `backend/pyproject.toml`, and `backend/.env.example`**

`pyproject.toml` pins `requires-python = ">=3.11"`, dependencies: `fastapi`, `uvicorn[standard]`, `pydantic>=2.7`, `pydantic-settings`, `python-dotenv`, `yt-dlp`, `youtube-transcript-api>=1.0`, `google-genai`, `faster-whisper`, `opencv-python-headless`, and dev deps `pytest`, `httpx`.
`README.md` documents prerequisites (`ffmpeg`, `yt-dlp`, Node 24, `uv`, `GEMINI_API_KEY`) and explicitly notes that on first run `faster-whisper` automatically downloads model weights once (`small` ~500 MB for selected clips, `base` ~150 MB for captionless fallback).
Run: `cd backend; rtk uv python install 3.12; rtk uv sync --extra dev` (Expected: `.venv` created and `pytest` available via `uv run pytest`).

- [ ] **Step 3: Write the failing test `backend/tests/test_config_and_models.py`**

```python
import pytest
from pydantic import ValidationError
from app.config import Settings
from app.models import RenderClipRequest, WordToken


def test_settings_defaults_without_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("WHISPER_CLIP_MODEL", raising=False)
    monkeypatch.delenv("WHISPER_FALLBACK_MODEL", raising=False)
    s = Settings(_env_file=None)
    assert s.gemini_api_key == ""
    assert s.whisper_clip_model == "small"
    assert s.whisper_fallback_model == "base"
    assert s.whisper_compute_type == "int8"
    assert s.clip_download_margin_sec == 8.0
    assert s.job_retention_hours == 72


def test_margin_bounds_validation():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, clip_download_margin_sec=3.0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, clip_download_margin_sec=12.0)


def test_render_request_rejects_invalid_trim_range():
    with pytest.raises(ValidationError):
        RenderClipRequest(
            framing_mode="center",
            trim_start_sec=20.0,
            trim_end_sec=22.0,
            words=[WordToken(text="halo", start=20.1, end=20.5)],
        )
```

- [ ] **Step 4: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_config_and_models.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app'`).

- [ ] **Step 5: Implement `app/__init__.py`, `app/config.py`, and `app/models.py`**

`Settings(BaseSettings)` sets `gemini_api_key: str = ""` (never required at import/boot) and `Field(ge=5.0, le=10.0)` on `clip_download_margin_sec`. Validate `RenderClipRequest` with `@model_validator(mode="after")` requiring `trim_start_sec >= 0` and `trim_end_sec - trim_start_sec >= 5.0`.

- [ ] **Step 6: Run tests to verify pass and commit**

Run: `cd backend; rtk uv run pytest tests/test_config_and_models.py -v`
Expected: PASS (3 passed).
Commit: `rtk git add .gitignore README.md docs backend; rtk git commit -m "chore: init podclip repo, backend config, and schemas"`

---

### Task 2: Atomic `JobStore`, Single-Worker Queue & `data/jobs` Cleanup

**Files:**
- Create: `podclip/backend/app/services/__init__.py`
- Create: `podclip/backend/app/services/jobs.py`
- Test: `podclip/backend/tests/test_jobs.py`

**Interfaces:**
- Consumes: `JobState`, `ClipItem` from `app.models`.
- Produces: `ActiveJobError`, `JobNotFoundError`, `JobStore(data_dir: Path, max_workers: int = 1)` with methods:
  - `create_job(youtube_url: str) -> JobState`
  - `get_job(job_id: str) -> JobState`
  - `save_job(job: JobState) -> None` (atomic temp write + `flush` + `os.fsync` + `os.replace`)
  - `update_job(job_id: str, mutator: Callable[[JobState], None]) -> JobState`
  - `list_jobs() -> list[JobState]`
  - `is_active(job_id: str) -> bool`
  - `pending_count() -> int` (total queued/running tasks in executor)
  - `submit(job_id: str, fn: Callable[..., Any], *args: Any) -> Future`
  - `delete_job(job_id: str) -> None` (raises `ActiveJobError` if queued/running)
  - `cleanup_old_jobs(older_than_hours: int, now: float | None = None) -> list[str]`

- [ ] **Step 1: Write the failing test `backend/tests/test_jobs.py`**

```python
import json
import os
import time
import threading
import pytest
from app.services.jobs import ActiveJobError, JobNotFoundError, JobStore


def test_atomic_save_leaves_no_tmp_files_and_valid_json(tmp_path):
    store = JobStore(tmp_path)
    job = store.create_job("https://youtube.com/watch?v=abc12345678")
    job_dir = tmp_path / "jobs" / job.job_id
    assert (job_dir / "job.json").exists()
    assert [p.name for p in job_dir.iterdir()] == ["job.json"]
    loaded = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert loaded["job_id"] == job.job_id


def test_delete_active_job_raises_409_equivalent_and_tracks_queue(tmp_path):
    store = JobStore(tmp_path, max_workers=1)
    job = store.create_job("https://youtube.com/watch?v=abc12345678")
    started = threading.Event()
    release = threading.Event()

    def slow_task():
        started.set()
        release.wait(timeout=2.0)

    store.submit(job.job_id, slow_task)
    assert started.wait(timeout=2.0)
    assert store.pending_count() >= 1
    with pytest.raises(ActiveJobError):
        store.delete_job(job.job_id)
    release.set()
    store.shutdown(wait=True)
    assert store.pending_count() == 0
    store.delete_job(job.job_id)
    with pytest.raises(JobNotFoundError):
        store.get_job(job.job_id)


def test_cleanup_old_jobs_removes_only_expired_inactive(tmp_path):
    store = JobStore(tmp_path)
    old_job = store.create_job("https://youtube.com/watch?v=old12345678")
    new_job = store.create_job("https://youtube.com/watch?v=new12345678")
    old_file = tmp_path / "jobs" / old_job.job_id / "job.json"
    past = time.time() - (73 * 3600)
    os.utime(old_file, (past, past))
    deleted = store.cleanup_old_jobs(older_than_hours=72)
    assert deleted == [old_job.job_id]
    assert not (tmp_path / "jobs" / old_job.job_id).exists()
    assert (tmp_path / "jobs" / new_job.job_id).exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_jobs.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services'`).

- [ ] **Step 3: Implement `backend/app/services/jobs.py`**

Track active task counts per `job_id` and global pending count in a lock inside `submit()` (increment when queued, decrement in `finally` inside worker wrapper). Write `job.json` using `tempfile.NamedTemporaryFile(dir=job_dir, delete=False, mode="w", encoding="utf-8")`, `flush()`, `os.fsync(f.fileno())`, then `os.replace(tmp_name, target)`. Provide `job_dir(job_id)` and `clip_dir(job_id, clip_id)` helpers.

- [ ] **Step 4: Run test to verify it passes and commit**

Run: `cd backend; rtk uv run pytest tests/test_jobs.py -v`
Expected: PASS (3 passed).
Commit: `rtk git add backend/app/services backend/tests/test_jobs.py; rtk git commit -m "feat: add atomic JobStore, single-worker queue, and job cleanup"`

---

### Task 3: YouTube Fetcher, Margin Section Downloader & Real `yt-dlp` Smoke Check

**Files:**
- Create: `podclip/backend/app/services/youtube.py`
- Test: `podclip/backend/tests/test_youtube.py`

**Interfaces:**
- Consumes: `TranscriptSegment`, `VideoMeta` from `app.models`.
- Produces:
  - `InvalidYouTubeURLError(ValueError)`
  - `extract_video_id(url: str) -> str`
  - `compute_buffer_window(start_sec: float, end_sec: float, video_duration_sec: float, margin_sec: float) -> tuple[float, float, float, float]` returning `(buffer_start, buffer_end, trim_start, trim_end)`
  - `fetch_metadata(youtube_url: str) -> VideoMeta`
  - `fetch_transcript(video_id: str, youtube_url: str) -> list[TranscriptSegment]`
  - `download_audio_only(youtube_url: str, output_dir: Path) -> Path`
  - `download_section(youtube_url: str, buffer_start: float, buffer_end: float, output_mp4: Path) -> Path`

- [ ] **Step 1: Write the failing test `backend/tests/test_youtube.py`**

```python
import pytest
from app.services.youtube import (
    InvalidYouTubeURLError,
    compute_buffer_window,
    extract_video_id,
    fetch_transcript,
)


def test_extract_video_id_variants_and_rejection():
    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12s") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/live/dQw4w9WgXcQ?feature=share") == "dQw4w9WgXcQ"
    with pytest.raises(InvalidYouTubeURLError):
        extract_video_id("https://vimeo.com/123456")
    with pytest.raises(InvalidYouTubeURLError):
        extract_video_id("   ")


def test_compute_buffer_window_clamps_boundaries():
    assert compute_buffer_window(3.0, 40.0, 100.0, 8.0) == (0.0, 48.0, 3.0, 40.0)
    assert compute_buffer_window(65.0, 97.0, 100.0, 8.0) == (57.0, 100.0, 8.0, 40.0)


def test_fetch_transcript_returns_empty_when_no_captions(monkeypatch):
    from youtube_transcript_api._errors import TranscriptsDisabled
    from app.services import youtube as yt_mod

    class FakeApi:
        def list(self, video_id):
            raise TranscriptsDisabled(video_id)

    monkeypatch.setattr(yt_mod, "_get_transcript_api", lambda: FakeApi())
    assert fetch_transcript("dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ") == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_youtube.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services.youtube'`).

- [ ] **Step 3: Implement `backend/app/services/youtube.py`**

Pass `--js-runtimes node` on `yt-dlp` subprocess calls when Node is on PATH so modern YouTube signature challenges resolve reliably. Implement `extract_video_id`, `compute_buffer_window`, `fetch_metadata` (`yt-dlp --dump-single-json --skip-download`), `fetch_transcript` (`YouTubeTranscriptApi().list(video_id)` preferring manual `["id", "en"]` then generated `["id", "en"]`, returning `[]` on `TranscriptsDisabled`/`NoTranscriptFound`), `download_audio_only` (`yt-dlp -f ba`), and `download_section` (`yt-dlp --download-sections "*{b_start}-{b_end}" --force-keyframes-at-cuts` preferring H.264/AAC MP4, remuxing/transcoding via `ffmpeg` if non-H.264).

- [ ] **Step 4: Run unit tests + real short YouTube smoke check (`yt-dlp`, JS runtime, caption fetch, section download)**

Run unit tests: `cd backend; rtk uv run pytest tests/test_youtube.py -v` (Expected: PASS).
Run real smoke test via `uv run python` against one short captioned YouTube video (e.g., `https://www.youtube.com/watch?v=jNQXAC9IVRw` or similar public captioned video):
1. Verify `fetch_metadata` returns `title` and `duration_sec > 0`.
2. Verify `yt-dlp --js-runtimes node` works cleanly without JS runtime failure.
3. Verify `fetch_transcript` returns non-empty segments (or verify caption behavior explicitly on the tested video).
4. Verify `download_section` produces a valid H.264/AAC MP4 under `tmp_path` and verify with `ffprobe`.

- [ ] **Step 5: Commit**

Run: `rtk git add backend/app/services/youtube.py backend/tests/test_youtube.py; rtk git commit -m "feat: add YouTube metadata, caption fallback, and buffered section download"`

---

### Task 4: Configurable `faster-whisper` Transcription & Progress/ETA

**Files:**
- Create: `podclip/backend/app/services/transcriber.py`
- Test: `podclip/backend/tests/test_transcriber.py`

**Interfaces:**
- Consumes: `TranscriptSegment`, `WordToken` from `app.models`.
- Produces:
  - `get_audio_duration_sec(media_path: Path) -> float` (via `ffprobe`)
  - `extract_wav_16k(media_path: Path, wav_path: Path) -> Path` (via `ffmpeg -ac 1 -ar 16000`)
  - `transcribe_audio_segments(audio_path: Path, duration_sec: float, model_name: str = "base", compute_type: str = "int8", on_progress: Callable[[float, float | None], None] | None = None) -> list[TranscriptSegment]`
  - `transcribe_clip_words(media_path: Path, model_name: str = "small", compute_type: str = "int8") -> list[WordToken]`

- [ ] **Step 1: Write the failing test `backend/tests/test_transcriber.py`**

```python
from types import SimpleNamespace
from app.services import transcriber


def test_transcribe_audio_segments_uses_configured_model_and_reports_progress_eta(monkeypatch, tmp_path):
    captured = {}

    class FakeModel:
        def __init__(self, model_name, device="cpu", compute_type="int8"):
            captured["model_name"] = model_name
            captured["compute_type"] = compute_type

        def transcribe(self, path, word_timestamps=False, vad_filter=True):
            segs = [
                SimpleNamespace(text=" halo ", start=0.0, end=50.0, words=[]),
                SimpleNamespace(text=" dunia ", start=50.0, end=100.0, words=[]),
            ]
            return iter(segs), SimpleNamespace(duration=100.0)

    monkeypatch.setattr(transcriber, "_create_whisper_model", FakeModel)
    updates = []
    audio = tmp_path / "audio.m4a"
    audio.write_bytes(b"0")
    result = transcriber.transcribe_audio_segments(
        audio, duration_sec=100.0, model_name="base", compute_type="int8",
        on_progress=lambda pct, eta: updates.append((pct, eta)),
    )
    assert captured == {"model_name": "base", "compute_type": "int8"}
    assert len(result) == 2
    assert updates[0][0] == 50.0
    assert updates[-1][0] == 100.0
    assert updates[-1][1] == 0.0


def test_transcribe_clip_words_returns_normalized_tokens(monkeypatch, tmp_path):
    class FakeModel:
        def __init__(self, model_name, device="cpu", compute_type="int8"):
            assert model_name == "small"

        def transcribe(self, path, word_timestamps=True, vad_filter=True):
            seg = SimpleNamespace(
                text="Halo dunia", start=0.0, end=1.2,
                words=[
                    SimpleNamespace(word=" Halo", start=-0.05, end=0.45),
                    SimpleNamespace(word=" dunia ", start=0.5, end=1.1),
                ],
            )
            return iter([seg]), SimpleNamespace(duration=1.2)

    def fake_extract(src, dst):
        dst.write_bytes(b"wav")
        return dst

    monkeypatch.setattr(transcriber, "_create_whisper_model", FakeModel)
    monkeypatch.setattr(transcriber, "extract_wav_16k", fake_extract)
    clip = tmp_path / "raw.mp4"
    clip.write_bytes(b"mp4")
    words = transcriber.transcribe_clip_words(clip, model_name="small", compute_type="int8")
    assert [(w.text, w.start, w.end) for w in words] == [("Halo", 0.0, 0.45), ("dunia", 0.5, 1.1)]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_transcriber.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services.transcriber'`).

- [ ] **Step 3: Implement `backend/app/services/transcriber.py`**

Cache loaded `WhisperModel` instances by `(model_name, compute_type)` under a lock. During `transcribe_audio_segments`, compute `pct = min(100.0, max(0.0, (seg.end / total_duration) * 100.0))` and `eta = max(0.0, elapsed * (total_duration - seg.end) / seg.end)` when `seg.end > 0`. Clamp `word.start >= 0.0`, `word.end >= word.start`, and strip whitespace.

- [ ] **Step 4: Run test to verify it passes and commit**

Run: `cd backend; rtk uv run pytest tests/test_transcriber.py -v`
Expected: PASS (2 passed).
Commit: `rtk git add backend/app/services/transcriber.py backend/tests/test_transcriber.py; rtk git commit -m "feat: add faster-whisper transcription with progress/ETA and word timestamps"`

---

### Task 5: Gemini Analyzer, Sentence Snapping, 30–60s Enforcement & Overlap Removal

**Files:**
- Create: `podclip/backend/app/services/analyzer.py`
- Test: `podclip/backend/tests/test_analyzer.py`

**Interfaces:**
- Consumes: `TranscriptSegment` from `app.models`.
- Produces:
  - `AnalysisCandidate(title: str, summary: str, reason: str, start_sec: float, end_sec: float)`
  - `AnalysisResult(video_summary: str, clips: list[AnalysisCandidate])`
  - `postprocess_clips(candidates: list[AnalysisCandidate], segments: list[TranscriptSegment], video_duration: float, max_clips: int = 5) -> list[AnalysisCandidate]`
  - `analyze_transcript(segments: list[TranscriptSegment], video_title: str, video_duration: float, api_key: str, model: str = "gemini-2.5-flash") -> AnalysisResult`

- [ ] **Step 1: Write the failing test `backend/tests/test_analyzer.py`**

```python
import pytest
from app.models import TranscriptSegment
from app.services.analyzer import AnalysisCandidate, analyze_transcript, postprocess_clips


def _segs():
    return [TranscriptSegment(text=f"Kalimat {i}.", start=float(i * 10), end=float((i + 1) * 10)) for i in range(20)]


def test_postprocess_snaps_extends_contracts_and_drops_overlap_and_tie_at_165():
    segs = _segs()
    raw = [
        AnalysisCandidate(title="Hook 1", summary="S1", reason="R1", start_sec=13.0, end_sec=57.0),       # snaps 10..60 (50s)
        AnalysisCandidate(title="Overlap", summary="S2", reason="R2", start_sec=42.0, end_sec=88.0),      # snaps 40..90, overlaps 10..60 -> dropped
        AnalysisCandidate(title="MicroDrop", summary="S3", reason="R3", start_sec=72.0, end_sec=82.0),    # snaps 70..80 (10s < 20s) -> dropped
        AnalysisCandidate(title="TieHook", summary="S4", reason="R4", start_sec=98.0, end_sec=165.0),     # 165 equidistant 160 vs 170 -> ties to 160 -> 100..160 (60s)
        AnalysisCandidate(title="ExtendOk", summary="S5", reason="R5", start_sec=171.0, end_sec=191.0),   # snaps 170..190 (20s -> extends to 170..200 = 30s)
    ]
    out = postprocess_clips(raw, segs, video_duration=200.0)
    assert [(c.title, c.start_sec, c.end_sec) for c in out] == [
        ("Hook 1", 10.0, 60.0),
        ("TieHook", 100.0, 160.0),
        ("ExtendOk", 170.0, 200.0),
    ]
    for c in out:
        assert 30.0 <= (c.end_sec - c.start_sec) <= 60.0


def test_postprocess_contracts_overlong_and_drops_unextendable_short():
    segs = _segs()
    raw = [
        AnalysisCandidate(title="Overlong", summary="S1", reason="R1", start_sec=0.0, end_sec=90.0),  # contracts -> 0..60
    ]
    out = postprocess_clips(raw, segs, video_duration=200.0)
    assert [(c.title, c.start_sec, c.end_sec) for c in out] == [("Overlong", 0.0, 60.0)]

    short_segs = [TranscriptSegment(text="Pendek", start=0.0, end=24.0)]
    assert postprocess_clips(
        [AnalysisCandidate(title="CantExtend", summary="S", reason="R", start_sec=0.0, end_sec=24.0)],
        short_segs, video_duration=24.0,
    ) == []


def test_analyze_transcript_requires_api_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        analyze_transcript(_segs(), "Podcast", 200.0, api_key="", model="gemini-2.5-flash")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_analyzer.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services.analyzer'`).

- [ ] **Step 3: Implement `backend/app/services/analyzer.py`**

Implement deterministic `postprocess_clips`:
1. Snap `start_sec` to `seg.start` minimizing `(abs(seg.start - c.start_sec), seg.start)` and `end_sec` to `seg.end` minimizing `(abs(seg.end - c.end_sec), seg.end)` (so `165.0` equidistant from `160.0` and `170.0` snaps deterministically to `160.0`).
2. Drop immediately if `end <= start` or snapped duration `< 20.0` (too short to rescue).
3. If `20.0 <= duration < 30.0`, extend `end` forward (then `start` backward if needed) along segment boundaries until `>= 30.0` while staying `<= 60.0`; drop if still `< 30.0`.
4. If `duration > 60.0`, contract `end` backward along segment boundaries until `<= 60.0`; drop if `< 30.0`.
5. Keep non-overlapping candidates in order (`c.start_sec < kept.end_sec and c.end_sec > kept.start_sec` -> discard) up to `max_clips`.
Implement `analyze_transcript` validating `api_key.strip() != ""` (raising `ValueError("GEMINI_API_KEY belum diatur di .env")`), calling `google.genai.Client(api_key=api_key)` with `response_mime_type="application/json"` and `response_schema=AnalysisResult`, then calling `postprocess_clips`.

- [ ] **Step 4: Run test to verify it passes and commit**

Run: `cd backend; rtk uv run pytest tests/test_analyzer.py -v`
Expected: PASS (3 passed).
Commit: `rtk git add backend/app/services/analyzer.py backend/tests/test_analyzer.py; rtk git commit -m "feat: add Gemini clip analyzer with snap, duration enforcement, and overlap removal"`

---

### Task 6: Static Per-Clip Face Detection & Unified `-filter_complex` Builders

**Files:**
- Create: `podclip/backend/app/services/framing.py`
- Test: `podclip/backend/tests/test_framing.py`

**Interfaces:**
- Consumes: `FramingMode` from `app.models`.
- Produces:
  - `FaceBox = tuple[float, float, float, float]` `(x_center_norm, y_center_norm, w_norm, h_norm)`
  - `FramingDecision(NamedTuple)` (`suggested_mode: FramingMode`, `auto_crop_x: float`)
  - `get_video_dimensions(video_path: Path) -> tuple[int, int]` (via `ffprobe`, fallback `(1920, 1080)`)
  - `compute_framing_decision(frames_faces: list[list[FaceBox]], frame_width: int, frame_height: int) -> FramingDecision`
  - `detect_clip_framing(video_path: Path, trim_start_sec: float, trim_end_sec: float, sample_count: int = 8) -> FramingDecision`
  - `build_ffmpeg_filter_complex(framing_mode: FramingMode, auto_crop_x: float, source_width: int, source_height: int, ass_filename: str | None = None) -> str`

- [ ] **Step 1: Write the failing test `backend/tests/test_framing.py`**

```python
from app.services.framing import build_ffmpeg_filter_complex, compute_framing_decision


def test_framing_decision_zero_one_and_two_wide_faces():
    assert compute_framing_decision([[], []], 1920, 1080) == ("center", 0.5)
    mode1, x1 = compute_framing_decision([[(0.25, 0.4, 0.1, 0.2)], [(0.26, 0.4, 0.1, 0.2)]], 1920, 1080)
    assert mode1 == "auto"
    assert abs(x1 - 0.255) < 0.01
    mode2, _ = compute_framing_decision([[(0.20, 0.4, 0.1, 0.2), (0.80, 0.4, 0.1, 0.2)]], 1920, 1080)
    assert mode2 == "blur_fit"


def test_framing_clamps_extreme_edge_and_builds_valid_filter_complex():
    mode, x = compute_framing_decision([[(0.05, 0.4, 0.08, 0.15)]], 1920, 1080)
    assert mode == "auto"
    assert x >= 0.158

    for m in ("auto", "left", "center", "right"):
        fc = build_ffmpeg_filter_complex(m, x, 1920, 1080, ass_filename="subs.ass")
        assert fc.startswith("[0:v]crop=")
        assert "ass='subs.ass'[vout]" in fc

    blur_fc = build_ffmpeg_filter_complex("blur_fit", 0.5, 1920, 1080, ass_filename="subs.ass")
    assert "[0:v]split=2[bg_src][fg_src];" in blur_fc
    assert "boxblur=20:5[bg]" in blur_fc
    assert "[bg][fg]overlay=(W-w)/2:(H-h)/2,ass='subs.ass'[vout]" in blur_fc
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_framing.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services.framing'`).

- [ ] **Step 3: Implement `backend/app/services/framing.py`**

`build_ffmpeg_filter_complex` always produces a complete `-filter_complex` graph consuming `[0:v]` and producing `[vout]`:
- Single-crop modes (`auto`, `left`, `center`, `right`): `crop_w = even(min(source_width, round(source_height * 9 / 16)))`, `crop_h = even(source_height)` (or if source is already narrower than 9:16, handle gracefully via scale/pad), compute `crop_x` clamped to `[0, source_width - crop_w]`, emit `[0:v]crop={crop_w}:{crop_h}:{crop_x}:0,scale=1080:1920{ass_suffix}[vout]`.
- `blur_fit`: `[0:v]split=2[bg_src][fg_src];[bg_src]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bg];[fg_src]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2{ass_suffix}[vout]`.
`detect_clip_framing` samples ~8 frames inside `[trim_start_sec, trim_end_sec]` via `cv2.VideoCapture` + Haar cascade (`haarcascade_frontalface_default.xml`).

- [ ] **Step 4: Run test to verify it passes and commit**

Run: `cd backend; rtk uv run pytest tests/test_framing.py -v`
Expected: PASS (2 passed).
Commit: `rtk git add backend/app/services/framing.py backend/tests/test_framing.py; rtk git commit -m "feat: add static face detection framing and split/filter_complex builder"`

---

### Task 7: CapCut `.ass` Generator, Trim Word-Shifter, Relative `cwd` FFmpeg Renderer & 5-Mode Integration Test

**Files:**
- Create: `podclip/backend/app/services/renderer.py`
- Test: `podclip/backend/tests/test_renderer.py`

**Interfaces:**
- Consumes: `FramingMode`, `WordToken` from `app.models`; `build_ffmpeg_filter_complex`, `get_video_dimensions` from `app.services.framing`.
- Produces:
  - `group_words_into_lines(words: list[WordToken], max_words: int = 3) -> list[list[WordToken]]`
  - `shift_words_for_trim(words: list[WordToken], trim_start_sec: float, trim_end_sec: float) -> list[WordToken]`
  - `escape_ass_text(text: str) -> str`
  - `build_ass_subtitles(words: list[WordToken]) -> str`
  - `render_clip_mp4(raw_mp4: Path, output_mp4: Path, ass_path: Path, framing_mode: FramingMode, auto_crop_x: float, trim_start_sec: float, trim_end_sec: float, words: list[WordToken]) -> Path`

- [ ] **Step 1: Write the failing test `backend/tests/test_renderer.py`**

```python
import json
import subprocess
from pathlib import Path
from app.models import WordToken
from app.services import renderer
from app.services.renderer import (
    build_ass_subtitles,
    escape_ass_text,
    render_clip_mp4,
    shift_words_for_trim,
)


def test_shift_words_for_trim_filters_and_clamps_timestamps():
    words = [
        WordToken(text="sebelum", start=2.0, end=3.0),
        WordToken(text="masuk", start=7.5, end=8.5),
        WordToken(text="inti", start=8.6, end=9.2),
        WordToken(text="keluar", start=20.5, end=21.0),
    ]
    shifted = shift_words_for_trim(words, trim_start_sec=8.0, trim_end_sec=20.0)
    assert [(w.text, round(w.start, 2), round(w.end, 2)) for w in shifted] == [
        ("masuk", 0.0, 0.5),
        ("inti", 0.6, 1.2),
    ]


def test_build_ass_subtitles_escapes_special_chars_and_highlights_active_word():
    assert escape_ass_text("{halo}\\a\nb") == r"\{halo\}\a b"
    ass = build_ass_subtitles([
        WordToken(text="Jadi", start=0.0, end=0.5),
        WordToken(text="{gini}", start=0.5, end=1.0),
    ])
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
    assert "Dialogue:" in ass
    assert r"\{gini\}" in ass
    assert "\\c&H0000FFFF&" in ass


def test_render_clip_mp4_uses_clip_cwd_and_relative_ass_filename(monkeypatch, tmp_path):
    calls = []
    raw = tmp_path / "raw.mp4"
    out = tmp_path / "final.mp4"
    ass = tmp_path / "subs.ass"
    raw.write_bytes(b"0")
    monkeypatch.setattr(renderer, "get_video_dimensions", lambda p: (1920, 1080))

    def fake_run(cmd, cwd=None, check=None, capture_output=None, text=None):
        calls.append((cmd, cwd))
        out.write_bytes(b"rendered")

    monkeypatch.setattr(renderer.subprocess, "run", fake_run)
    render_clip_mp4(raw, out, ass, "blur_fit", 0.5, 1.0, 7.0, [WordToken(text="tes", start=1.2, end=1.8)])
    cmd, cwd = calls[0]
    assert Path(cwd) == tmp_path
    assert "-filter_complex" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "ass='subs.ass'[vout]" in fc


def test_render_clip_mp4_all_five_framing_modes_integration(tmp_path):
    raw = tmp_path / "raw.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(raw),
    ], check=True, capture_output=True)
    words = [WordToken(text="Halo", start=1.2, end=2.0), WordToken(text="semua", start=2.1, end=3.5)]
    for mode in ("auto", "left", "center", "right", "blur_fit"):
        out = tmp_path / f"final_{mode}.mp4"
        ass = tmp_path / f"subs_{mode}.ass"
        render_clip_mp4(raw, out, ass, mode, 0.35, 1.0, 5.0, words)
        assert out.exists() and out.stat().st_size > 1000
        probe = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_name",
            "-of", "json", str(out),
        ], text=True))
        video_stream = next(s for s in probe["streams"] if "width" in s)
        assert (video_stream["width"], video_stream["height"], video_stream["codec_name"]) == (1080, 1920, "h264")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_renderer.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.services.renderer'`).

- [ ] **Step 3: Implement `backend/app/services/renderer.py`**

Run `ffmpeg` with `cwd=output_mp4.parent`, passing `-ss {trim_start_sec} -to {trim_end_sec} -i {raw_mp4.name}` (if `raw_mp4.parent == output_mp4.parent`, else `str(raw_mp4)`), `-filter_complex {fc}` (where `ass_filename=ass_path.name` is relative inside `cwd`), `-map "[vout]"`, `-map "0:a?"`, `-c:v libx264 -preset fast -crf 22 -pix_fmt yuv420p -c:a aac -movflags +faststart {output_mp4.name}`.

- [ ] **Step 4: Run test to verify it passes (including real 5-mode `ffmpeg` integration test) and commit**

Run: `cd backend; rtk uv run pytest tests/test_renderer.py -v`
Expected: PASS (4 passed, all 5 real MP4s `1080x1920` H.264 verified via `ffprobe`).
Commit: `rtk git add backend/app/services/renderer.py backend/tests/test_renderer.py; rtk git commit -m "feat: add CapCut .ass renderer with relative cwd and 5-mode ffmpeg integration tests"`

---

### Task 8: Pipeline Orchestration, FastAPI JSON API, HTTP Range 206 & Phase 1 Smoke Test

**Files:**
- Create: `podclip/backend/app/services/pipeline.py`
- Create: `podclip/backend/app/main.py`
- Create: `podclip/backend/scripts/smoke_e2e.py`
- Test: `podclip/backend/tests/test_api.py`

**Interfaces:**
- Consumes: `Settings`, `JobStore`, `youtube`, `transcriber`, `analyzer`, `framing`, `renderer`.
- Produces:
  - `run_analyze_job(job_id: str, store: JobStore, settings: Settings) -> None`
  - `run_prepare_clip(job_id: str, clip_id: str, store: JobStore, settings: Settings, start_sec: float | None = None, end_sec: float | None = None) -> None`
  - `run_render_clip(job_id: str, clip_id: str, req: RenderClipRequest, store: JobStore, settings: Settings) -> None`
  - FastAPI `create_app(settings: Settings | None = None) -> FastAPI` + `app = create_app()` serving all 10 routes (`GET /api/health`, `GET /api/jobs`, `POST /api/jobs`, `GET /api/jobs/{job_id}`, `DELETE /api/jobs/{job_id}`, `POST /api/jobs/cleanup`, `POST /api/jobs/{job_id}/clips/{clip_id}/prepare`, `GET /api/jobs/{job_id}/clips/{clip_id}/raw.mp4`, `POST /api/jobs/{job_id}/clips/{clip_id}/render`, `GET /api/jobs/{job_id}/clips/{clip_id}/final.mp4`).

- [ ] **Step 1: Write the failing test `backend/tests/test_api.py`**

Tests using `fastapi.testclient.TestClient(create_app(test_settings))`:
1. `test_health_reports_tools_models_and_empty_key`: checks `gemini_configured == False` when `gemini_api_key=""`, `whisper_clip_model == "small"`, `whisper_fallback_model == "base"`.
2. `test_invalid_youtube_url_returns_422`: `POST /api/jobs` -> `422`.
3. `test_job_analyze_prepare_render_and_http_range_206`: mocks external services, runs full flow (`POST /api/jobs` -> `GET` -> `POST .../prepare` -> `GET .../raw.mp4` with `Range: bytes=0-3` verifying `206`, `Content-Range`, and 4-byte response -> `POST .../render` -> `GET .../final.mp4` `200` -> `DELETE /api/jobs/{id}`).
4. `test_captionless_fallback_updates_progress_and_eta_with_base_model`: mocks `fetch_transcript` returning `[]`, verifies `download_audio_only` + `transcribe_audio_segments(model_name="base")` updates `progress_pct` / `eta_sec` on `JobStore`.
5. `test_missing_gemini_key_fails_at_analysis_not_startup`: `POST /api/jobs` with empty key allows server start, then analysis transitions job to `status="failed"` with `GEMINI_API_KEY` error message.
6. `test_delete_active_job_returns_409`: verifies `DELETE /api/jobs/{id}` returns `409` while active in queue.

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend; rtk uv run pytest tests/test_api.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.main'`).

- [ ] **Step 3: Implement `pipeline.py`, `main.py`, and `scripts/smoke_e2e.py`**

In `GET /api/jobs/{job_id}`, attach current `queue_pending = store.pending_count()`. Also validate `raw.mp4` `Range` header via Starlette `FileResponse` (which natively returns `206 Partial Content` for `Range: bytes=0-3`, verified directly in `test_api.py`!). In `pipeline.py`, set `source_width, source_height = framing.get_video_dimensions(raw_mp4)` on `ClipItem` during `prepare` so frontend crop math has exact dimensions immediately.

- [ ] **Step 4: Run full backend test suite + Phase 1 smoke check**

Run: `cd backend; rtk uv run pytest -v`
Expected: ALL backend tests PASS.
Verify app boots cleanly: `cd backend; rtk uv run python -c "from app.main import app; print('ok')"`.
If `GEMINI_API_KEY` is set in `backend/.env`, run `rtk uv run python scripts/smoke_e2e.py <short-podcast-url>`.

- [ ] **Step 5: Commit Phase 1 backend**

Run: `rtk git add backend; rtk git commit -m "feat: complete Phase 1 FastAPI JSON API, pipeline orchestration, and tests"`

---

### Task 9: Frontend Vite + React Scaffold, Types, Crop Math & Subtitle Sync Logic

**Files:**
- Create: `podclip/frontend/package.json`
- Create: `podclip/frontend/vite.config.ts`
- Create: `podclip/frontend/tsconfig.json`
- Create: `podclip/frontend/index.html`
- Create: `podclip/frontend/src/types.ts`
- Create: `podclip/frontend/src/api.ts`
- Test: `podclip/frontend/src/types.test.ts`

**Interfaces:**
- Consumes: Backend HTTP JSON endpoints `/api/health`, `/api/jobs`, `/api/jobs/{job_id}`, `/api/jobs/cleanup`, `/api/jobs/{job_id}/clips/{clip_id}/prepare`, `/api/jobs/{job_id}/clips/{clip_id}/render`.
- Produces:
  - TypeScript interfaces `FramingMode`, `WordToken`, `ClipItem`, `JobState`, `HealthResponse`.
  - Pure functions in `src/types.ts`:
    - `groupWordsIntoChunks(words: WordToken[], trimStart: number, trimEnd: number, maxWords?: number): WordToken[][]`
    - `getActiveSubtitleState(chunks: WordToken[][], currentTime: number): { chunk: WordToken[]; activeIndex: number } | null`
    - `clampTrimRange(start: number, end: number, rawDuration: number, minLen?: number): [number, number]`
    - `computeObjectPositionPercent(autoCropX: number, sourceWidth: number, sourceHeight: number): number` implementing `((x - c / 2) / (1 - c)) * 100` where `c = min(1, (sourceHeight * 9 / 16) / sourceWidth)`.
  - API helpers in `src/api.ts`: `getHealth`, `createJob`, `getJob`, `deleteJob`, `cleanupJobs`, `prepareClip`, `renderClip`.

- [ ] **Step 1: Initialize Vite + React + TypeScript project with Vitest**

Create `package.json`, `tsconfig.json`, `index.html`, and `vite.config.ts` (`server.proxy = { "/api": "http://127.0.0.1:8000" }`).
Run: `cd frontend; rtk npm install`

- [ ] **Step 2: Write the failing test `frontend/src/types.test.ts`**

```ts
import { describe, expect, it } from "vitest";
import {
  clampTrimRange,
  computeObjectPositionPercent,
  getActiveSubtitleState,
  groupWordsIntoChunks,
} from "./types";

describe("subtitle chunking, trim bounds, and object-position mapping", () => {
  const words = [
    { text: "Ini", start: 4.0, end: 4.5 },
    { text: "kata", start: 8.1, end: 8.4 },
    { text: "kedua", start: 8.5, end: 9.0 },
    { text: "ketiga", start: 9.1, end: 9.5 },
    { text: "keempat", start: 9.6, end: 10.0 },
  ];

  it("filters to trim window and groups into max 3-word chunks", () => {
    const chunks = groupWordsIntoChunks(words, 8.0, 20.0, 3);
    expect(chunks.map((c) => c.map((w) => w.text))).toEqual([
      ["kata", "kedua", "ketiga"],
      ["keempat"],
    ]);
  });

  it("returns active chunk and active word index at currentTime", () => {
    const chunks = groupWordsIntoChunks(words, 8.0, 20.0, 3);
    const active = getActiveSubtitleState(chunks, 8.7);
    expect(active?.chunk.map((w) => w.text)).toEqual(["kata", "kedua", "ketiga"]);
    expect(active?.activeIndex).toBe(1);
    expect(getActiveSubtitleState(chunks, 15.0)).toBeNull();
  });

  it("clamps trim range to rawDuration and enforces minimum 5s", () => {
    expect(clampTrimRange(-2, 12, 30, 5)).toEqual([0, 12]);
    expect(clampTrimRange(10, 12, 30, 5)).toEqual([10, 15]);
  });

  it("maps auto_crop_x to CSS object-position via (x - c/2) / (1 - c)", () => {
    const c = (1080 * 9 / 16) / 1920;
    expect(computeObjectPositionPercent(c / 2, 1920, 1080)).toBeCloseTo(0, 3);
    expect(computeObjectPositionPercent(0.5, 1920, 1080)).toBeCloseTo(50, 3);
    expect(computeObjectPositionPercent(1 - c / 2, 1920, 1080)).toBeCloseTo(100, 3);
    expect(computeObjectPositionPercent(0.25, 1920, 1080)).toBeCloseTo(((0.25 - c / 2) / (1 - c)) * 100, 3);
  });
});
```

- [ ] **Step 3: Run test to verify it fails**

Run: `cd frontend; rtk npx vitest run`
Expected: FAIL (`Failed to resolve import "./types"`).

- [ ] **Step 4: Implement `frontend/src/types.ts` and `frontend/src/api.ts`**

Match backend `group_words_into_lines` chunking logic (`maxWords = 3`, break on `.!?` or pause `> 0.6s`) and implement `computeObjectPositionPercent` cleanly (`c >= 0.999 ? 50 : clamp(((x - c / 2) / (1 - c)) * 100, 0, 100)`).

- [ ] **Step 5: Run Vitest to verify pass and commit**

Run: `cd frontend; rtk npx vitest run`
Expected: PASS (4 passed).
Commit: `rtk git add frontend; rtk git commit -m "feat: scaffold Vite React frontend with typed API client, crop math, and subtitle sync"`

---

### Task 10: Interactive Preview UI (Queue Status, Progress/ETA, Clip Studio 9:16 Preview, Trim & Render) & README Update

**Files:**
- Create: `podclip/frontend/src/components/JobHeader.tsx`
- Create: `podclip/frontend/src/components/ClipList.tsx`
- Create: `podclip/frontend/src/components/ClipStudio.tsx`
- Create: `podclip/frontend/src/App.tsx`
- Create: `podclip/frontend/src/main.tsx`
- Create: `podclip/frontend/src/index.css`
- Modify: `podclip/README.md` (finalize exact backend/frontend run commands + model download note)

**Interfaces:**
- Consumes: `types.ts` & `api.ts`.
- Produces: Complete React UI wired to FastAPI backend + finalized `README.md`.

- [ ] **Step 1: Implement `JobHeader.tsx` and `ClipList.tsx`**

- `JobHeader.tsx`: YouTube URL input + `Analisis Podcast` button, `Bersihkan Job Lama` button + delete active job button, health warning banner if `ffmpeg`/`yt_dlp`/`gemini_configured` is false, explicit **queue status badge** (`Antrean: menunggu giliran...` when `job.status === "queued"` or `queue_pending > 0`), live progress bar (`progress_pct`), `stage_message`, and formatted `eta_sec` countdown during `analyzing` (including captionless fallback `base` Whisper!), plus podcast metadata & `video_summary`.
- `ClipList.tsx`: Displays 3–5 clip cards (`title`, `summary`, `reason`, `MM:SS - MM:SS`, duration badge, `Preview Klip` / `Aktif` button, queue/prepare/render status badges).

- [ ] **Step 2: Implement `ClipStudio.tsx`, `App.tsx`, `main.tsx`, `index.css`, and finalize `README.md`**

- `ClipStudio.tsx`:
  - Left column (`aspect-ratio: 9 / 16` live preview):
    - `blur_fit`: blurred background `<video>` muted + synced foreground centered 16:9 `<video>`.
    - `auto`/`left`/`center`/`right`: `<video>` with `object-fit: cover` and `object-position`: `auto` uses `computeObjectPositionPercent(clip.auto_crop_x, clip.source_width, clip.source_height)` (`% center`), `left` uses `0% center`, `center` uses `50% center`, `right` uses `100% center`.
    - `requestAnimationFrame` time sync clamped/looped inside `[trimStart, trimEnd]` + live `getActiveSubtitleState(chunks, currentTime)` highlighting active word in CapCut yellow/white bold outline style.
  - Right column: Framing buttons (`Auto`, `Kiri`, `Tengah`, `Kanan`, `Fit + Blur`), trim controls (`clampTrimRange`), editable word list, `Render MP4` button + queue/render indicator + `Download MP4` link.
- `App.tsx`: Persists active `job_id` in `?job=...` + `localStorage`, polls `getJob` every `1500ms` while queued/analyzing/preparing/rendering.
- `README.md`: Finalize exact dev commands (`uv run uvicorn app.main:app --reload`, `npm run dev`), `.env` guide, and first-run `faster-whisper` model download warning (`small` ~500 MB, `base` ~150 MB).

- [ ] **Step 3: Verify TypeScript, Vitest, and Vite production build**

Run:
```powershell
cd frontend; rtk npx tsc --noEmit; rtk npx vitest run; rtk npm run build
```
Expected: zero TypeScript errors, all Vitest tests pass, `dist/` builds cleanly.

- [ ] **Step 4: Commit Phase 2 frontend and README**

Run: `rtk git add frontend README.md; rtk git commit -m "feat: add Vite React UI with queue status, 9:16 preview, trim slider, and README"`
