from __future__ import annotations

from contextlib import asynccontextmanager
import shutil

from fastapi import Body, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.models import (
    CleanupRequest,
    ClipItem,
    CreateJobRequest,
    HealthResponse,
    JobState,
    PrepareClipRequest,
    RenderClipRequest,
)
from app.services import pipeline, youtube
from app.services.jobs import ActiveJobError, JobNotFoundError, JobStore


def _get_clip_or_404(job: JobState, clip_id: str) -> ClipItem:
    for clip in job.clips:
        if clip.clip_id == clip_id:
            return clip
    raise HTTPException(status_code=404, detail=f"Clip not found: {clip_id}")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the PodClip FastAPI application."""
    resolved_settings = settings if settings is not None else get_settings()
    store = JobStore(resolved_settings.data_dir, max_workers=1)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            store.cleanup_old_jobs(resolved_settings.job_retention_hours)
        except OSError:
            pass
        try:
            yield
        finally:
            store.shutdown(wait=False)

    app_instance = FastAPI(title="PodClip API", lifespan=lifespan)
    app_instance.state.settings = resolved_settings
    app_instance.state.store = store

    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _clip_media_response(job_id: str, clip_id: str, filename: str) -> FileResponse:
        try:
            job = store.get_job(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _get_clip_or_404(job, clip_id)
        media_path = store.clip_dir(job_id, clip_id) / filename
        if not media_path.is_file():
            raise HTTPException(status_code=404, detail=f"{filename} not found")
        return FileResponse(
            path=media_path,
            media_type="video/mp4",
            headers={"Cache-Control": "no-store"},
        )

    @app_instance.get("/api/health", response_model=HealthResponse)
    def get_health() -> HealthResponse:
        has_ffmpeg = bool(shutil.which("ffmpeg"))
        has_yt_dlp = bool(shutil.which("yt-dlp"))
        gemini_configured = bool((resolved_settings.gemini_api_key or "").strip())
        return HealthResponse(
            ok=has_ffmpeg and has_yt_dlp,
            ffmpeg=has_ffmpeg,
            yt_dlp=has_yt_dlp,
            gemini_configured=gemini_configured,
            whisper_clip_model=resolved_settings.whisper_clip_model,
            whisper_fallback_model=resolved_settings.whisper_fallback_model,
        )

    @app_instance.get("/api/jobs", response_model=list[JobState])
    def list_jobs() -> list[JobState]:
        pending = store.pending_count()
        jobs = store.list_jobs()
        for job in jobs:
            job.queue_pending = pending
        return jobs

    @app_instance.post("/api/jobs", status_code=202)
    def create_job(req: CreateJobRequest) -> dict[str, str]:
        try:
            youtube.extract_video_id(req.youtube_url)
        except youtube.InvalidYouTubeURLError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        job = store.create_job(req.youtube_url.strip())
        store.update_job(
            job.job_id,
            lambda state: setattr(state, "stage_message", "Menunggu antrean..."),
        )
        store.submit(
            job.job_id,
            pipeline.run_analyze_job,
            job.job_id,
            store,
            resolved_settings,
        )
        return {"job_id": job.job_id, "status": "queued"}

    @app_instance.post("/api/jobs/cleanup")
    def cleanup_jobs(req: CleanupRequest | None = Body(default=None)) -> dict[str, list[str]]:
        hours = req.older_than_hours if req is not None else resolved_settings.job_retention_hours
        deleted = store.cleanup_old_jobs(older_than_hours=hours)
        return {"deleted_job_ids": deleted}

    @app_instance.get("/api/jobs/{job_id}", response_model=JobState)
    def get_job(job_id: str) -> JobState:
        try:
            job = store.get_job(job_id)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        job.queue_pending = store.pending_count()
        return job

    @app_instance.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str) -> dict[str, str]:
        try:
            store.delete_job(job_id)
        except ActiveJobError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"deleted": job_id}

    @app_instance.post("/api/jobs/{job_id}/clips/{clip_id}/prepare", status_code=202)
    def prepare_clip(
        job_id: str,
        clip_id: str,
        req: PrepareClipRequest | None = Body(default=None),
    ) -> dict[str, str]:
        start_sec = req.start_sec if req is not None else None
        end_sec = req.end_sec if req is not None else None

        def _mark_preparing(job: JobState) -> None:
            clip = _get_clip_or_404(job, clip_id)
            eff_start = start_sec if start_sec is not None else clip.start_sec
            eff_end = end_sec if end_sec is not None else clip.end_sec
            if eff_end <= eff_start:
                raise HTTPException(status_code=422, detail="end_sec must be greater than start_sec")
            clip.prepare_status = "preparing"
            clip.error = None

        try:
            store.update_job(job_id, _mark_preparing)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        store.submit(
            job_id,
            pipeline.run_prepare_clip,
            job_id,
            clip_id,
            store,
            resolved_settings,
            start_sec,
            end_sec,
        )
        return {"clip_id": clip_id, "prepare_status": "preparing"}

    @app_instance.get("/api/jobs/{job_id}/clips/{clip_id}/raw.mp4")
    def stream_raw_clip(job_id: str, clip_id: str) -> FileResponse:
        return _clip_media_response(job_id, clip_id, "raw.mp4")

    @app_instance.post("/api/jobs/{job_id}/clips/{clip_id}/render", status_code=202)
    def render_clip(job_id: str, clip_id: str, req: RenderClipRequest) -> dict[str, str]:
        def _mark_rendering(job: JobState) -> None:
            clip = _get_clip_or_404(job, clip_id)
            clip.render_status = "rendering"
            clip.error = None

        try:
            store.update_job(job_id, _mark_rendering)
        except JobNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        store.submit(
            job_id,
            pipeline.run_render_clip,
            job_id,
            clip_id,
            req,
            store,
            resolved_settings,
        )
        return {"clip_id": clip_id, "render_status": "rendering"}

    @app_instance.get("/api/jobs/{job_id}/clips/{clip_id}/final.mp4")
    def stream_final_clip(job_id: str, clip_id: str) -> FileResponse:
        return _clip_media_response(job_id, clip_id, "final.mp4")

    return app_instance


app = create_app()
