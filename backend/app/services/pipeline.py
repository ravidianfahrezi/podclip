from __future__ import annotations

import time

from app.config import Settings
from app.models import ClipItem, JobState, RenderClipRequest
from app.services import analyzer, framing, renderer, transcriber, youtube
from app.services.jobs import JobNotFoundError, JobStore


def _find_clip(job: JobState, clip_id: str) -> ClipItem:
    for clip in job.clips:
        if clip.clip_id == clip_id:
            return clip
    raise ValueError(f"Clip not found: {clip_id}")


def _set_stage(job: JobState, progress_pct: float, stage_message: str) -> None:
    job.progress_pct = progress_pct
    job.stage_message = stage_message


def _set_progress(job: JobState, progress_pct: float, eta_sec: float | None) -> None:
    job.progress_pct = progress_pct
    job.eta_sec = round(eta_sec, 1) if eta_sec is not None else None


def _fail_job(store: JobStore, job_id: str, message: str) -> None:
    def _mutate(job: JobState) -> None:
        job.status = "failed"
        job.error = message
        job.eta_sec = None
        job.stage_message = "Analisis gagal."

    try:
        store.update_job(job_id, _mutate)
    except JobNotFoundError:
        pass


def _fail_clip(
    store: JobStore,
    job_id: str,
    clip_id: str,
    status_field: str,
    message: str,
) -> None:
    def _mutate(job: JobState) -> None:
        clip = _find_clip(job, clip_id)
        setattr(clip, status_field, "failed")
        clip.error = message

    try:
        store.update_job(job_id, _mutate)
    except (JobNotFoundError, ValueError):
        pass


def run_analyze_job(job_id: str, store: JobStore, settings: Settings) -> None:
    """Run Stage 1 job pipeline: metadata, captions or Whisper fallback, and Gemini clip analysis."""
    try:
        job = store.get_job(job_id)
    except JobNotFoundError:
        return

    try:
        def _start(state: JobState) -> None:
            state.status = "analyzing"
            state.progress_pct = 5.0
            state.eta_sec = None
            state.stage_message = "Memulai analisis..."
            state.error = None

        store.update_job(job_id, _start)

        if not (settings.gemini_api_key or "").strip():
            raise ValueError("GEMINI_API_KEY belum diatur di .env")

        video_id = youtube.extract_video_id(job.youtube_url)

        store.update_job(job_id, lambda s: _set_stage(s, 10.0, "Mengambil metadata video..."))
        meta = youtube.fetch_metadata(job.youtube_url)

        def _after_meta(state: JobState) -> None:
            state.video_meta = meta
            state.progress_pct = 15.0
            state.stage_message = "Mengambil transkrip/subtitle YouTube..."

        store.update_job(job_id, _after_meta)
        segments = youtube.fetch_transcript(video_id, job.youtube_url)

        if not segments:
            store.update_job(
                job_id,
                lambda s: _set_stage(
                    s,
                    20.0,
                    f"Subtitle tidak tersedia. Mengunduh audio untuk transkripsi ({settings.whisper_fallback_model})...",
                ),
            )
            audio_path = youtube.download_audio_only(job.youtube_url, store.job_dir(job_id))
            try:
                store.update_job(
                    job_id,
                    lambda s: setattr(
                        s,
                        "stage_message",
                        f"Mentranskrip audio ({settings.whisper_fallback_model})...",
                    ),
                )

                last_flush: float | None = None

                def _on_progress(pct: float, eta: float | None) -> None:
                    nonlocal last_flush
                    now = time.monotonic()
                    if (
                        0.0 < pct < 100.0
                        and last_flush is not None
                        and (now - last_flush) < 0.5
                    ):
                        return
                    last_flush = now
                    scaled_pct = round(20.0 + max(0.0, min(100.0, pct)) * 0.6, 1)
                    store.update_job(job_id, lambda s: _set_progress(s, scaled_pct, eta))

                segments = transcriber.transcribe_audio_segments(
                    audio_path,
                    duration_sec=meta.duration_sec,
                    model_name=settings.whisper_fallback_model,
                    compute_type=settings.whisper_compute_type,
                    on_progress=_on_progress,
                )
            finally:
                audio_path.unlink(missing_ok=True)

        if not segments:
            raise RuntimeError("Transkrip video kosong; tidak ada ucapan yang terdeteksi.")

        def _before_gemini(state: JobState) -> None:
            state.progress_pct = 82.0
            state.eta_sec = None
            state.stage_message = "Menganalisis momen klip terbaik dengan Gemini..."

        store.update_job(job_id, _before_gemini)
        analysis = analyzer.analyze_transcript(
            segments,
            video_title=meta.title,
            video_duration=meta.duration_sec,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            on_status=lambda msg: store.update_job(
                job_id,
                lambda s: setattr(s, "stage_message", msg),
            ),
        )

        clips = [
            ClipItem(
                clip_id=f"clip-{idx}",
                title=cand.title,
                summary=cand.summary,
                reason=cand.reason,
                start_sec=cand.start_sec,
                end_sec=cand.end_sec,
            )
            for idx, cand in enumerate(analysis.clips, start=1)
        ]

        def _finish(state: JobState) -> None:
            state.status = "ready"
            state.progress_pct = 100.0
            state.eta_sec = None
            state.stage_message = "Analisis selesai."
            state.error = None
            state.video_summary = analysis.video_summary
            state.clips = clips

        store.update_job(job_id, _finish)
    except JobNotFoundError:
        return
    except Exception as exc:
        _fail_job(store, job_id, str(exc))


def run_prepare_clip(
    job_id: str,
    clip_id: str,
    store: JobStore,
    settings: Settings,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> None:
    """Run Stage 2 clip preparation: buffered download, Whisper word timestamps, and face framing."""
    try:
        job = store.get_job(job_id)
        clip = _find_clip(job, clip_id)
    except (JobNotFoundError, ValueError):
        return

    try:
        target_start = clip.start_sec if start_sec is None else float(start_sec)
        target_end = clip.end_sec if end_sec is None else float(end_sec)

        def _mark_preparing(state: JobState) -> None:
            target = _find_clip(state, clip_id)
            target.prepare_status = "preparing"
            target.error = None

        store.update_job(job_id, _mark_preparing)

        video_duration = (
            job.video_meta.duration_sec
            if job.video_meta is not None and job.video_meta.duration_sec > 0
            else target_end + settings.clip_download_margin_sec
        )
        buffer_start, buffer_end, trim_start, trim_end = youtube.compute_buffer_window(
            target_start,
            target_end,
            video_duration,
            settings.clip_download_margin_sec,
        )

        clip_dir = store.clip_dir(job_id, clip_id)
        raw_mp4 = clip_dir / "raw.mp4"
        youtube.download_section(job.youtube_url, buffer_start, buffer_end, raw_mp4)
        source_width, source_height = framing.get_video_dimensions(raw_mp4)
        words = transcriber.transcribe_clip_words(
            raw_mp4,
            model_name=settings.whisper_clip_model,
            compute_type=settings.whisper_compute_type,
        )
        decision = framing.detect_clip_framing(raw_mp4, trim_start, trim_end)

        (clip_dir / "final.mp4").unlink(missing_ok=True)
        (clip_dir / "subs.ass").unlink(missing_ok=True)

        def _finish_prepare(state: JobState) -> None:
            target = _find_clip(state, clip_id)
            target.start_sec = target_start
            target.end_sec = target_end
            target.source_width = source_width
            target.source_height = source_height
            target.buffer_start_sec = buffer_start
            target.buffer_end_sec = buffer_end
            target.trim_start_sec = trim_start
            target.trim_end_sec = trim_end
            target.words = words
            target.suggested_mode = decision.suggested_mode
            target.auto_crop_x = decision.auto_crop_x
            target.raw_video_url = f"/api/jobs/{job_id}/clips/{clip_id}/raw.mp4"
            target.prepare_status = "ready"
            target.error = None
            target.render_status = "idle"
            target.final_video_url = None

        store.update_job(job_id, _finish_prepare)
    except JobNotFoundError:
        return
    except Exception as exc:
        _fail_clip(store, job_id, clip_id, "prepare_status", str(exc))


def run_render_clip(
    job_id: str,
    clip_id: str,
    req: RenderClipRequest,
    store: JobStore,
    settings: Settings,
) -> None:
    """Run Stage 3 clip render: trim, crop/blur_fit reframe, and burn .ass subtitles to 1080x1920 MP4."""
    try:
        job = store.get_job(job_id)
        clip = _find_clip(job, clip_id)
    except (JobNotFoundError, ValueError):
        return

    try:
        def _mark_rendering(state: JobState) -> None:
            target = _find_clip(state, clip_id)
            target.render_status = "rendering"
            target.error = None

        store.update_job(job_id, _mark_rendering)

        clip_dir = store.clip_dir(job_id, clip_id)
        raw_mp4 = clip_dir / "raw.mp4"
        if not raw_mp4.is_file():
            raise FileNotFoundError(f"raw.mp4 belum tersedia untuk klip {clip_id}")

        if clip.buffer_start_sec is not None and clip.buffer_end_sec is not None:
            raw_duration = clip.buffer_end_sec - clip.buffer_start_sec
            if req.trim_end_sec > raw_duration + 0.05:
                raise ValueError(
                    f"trim_end_sec ({req.trim_end_sec}) melebihi durasi raw.mp4 ({raw_duration:.2f}s)"
                )

        output_mp4 = clip_dir / "final.mp4"
        ass_path = clip_dir / "subs.ass"
        renderer.render_clip_mp4(
            raw_mp4=raw_mp4,
            output_mp4=output_mp4,
            ass_path=ass_path,
            framing_mode=req.framing_mode,
            auto_crop_x=clip.auto_crop_x,
            trim_start_sec=req.trim_start_sec,
            trim_end_sec=req.trim_end_sec,
            words=req.words,
        )

        def _finish_render(state: JobState) -> None:
            target = _find_clip(state, clip_id)
            target.framing_mode = req.framing_mode
            target.trim_start_sec = req.trim_start_sec
            target.trim_end_sec = req.trim_end_sec
            target.words = req.words
            target.final_video_url = f"/api/jobs/{job_id}/clips/{clip_id}/final.mp4"
            target.render_status = "ready"
            target.error = None

        store.update_job(job_id, _finish_render)
    except JobNotFoundError:
        return
    except Exception as exc:
        _fail_clip(store, job_id, clip_id, "render_status", str(exc))
