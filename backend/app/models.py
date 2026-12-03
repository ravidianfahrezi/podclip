from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator

FramingMode = Literal["auto", "left", "center", "right", "blur_fit"]
JobStatus = Literal["queued", "analyzing", "ready", "failed"]
PrepareStatus = Literal["idle", "queued", "preparing", "ready", "failed"]
RenderStatus = Literal["idle", "queued", "rendering", "ready", "failed"]


class WordToken(BaseModel):
    """Single transcribed word with clip-relative start and end seconds."""

    text: str
    start: float
    end: float


class TranscriptSegment(BaseModel):
    """Caption or fallback transcript segment with video-relative timestamps."""

    text: str
    start: float
    end: float


class VideoMeta(BaseModel):
    """Source YouTube video metadata."""

    title: str
    duration_sec: float
    thumbnail_url: str | None = None


class ClipItem(BaseModel):
    """Candidate vertical clip state through analysis, prepare, and render."""

    clip_id: str
    title: str
    summary: str
    reason: str
    start_sec: float
    end_sec: float
    source_width: int = 1920
    source_height: int = 1080
    buffer_start_sec: float | None = None
    buffer_end_sec: float | None = None
    trim_start_sec: float | None = None
    trim_end_sec: float | None = None
    prepare_status: PrepareStatus = "idle"
    render_status: RenderStatus = "idle"
    suggested_mode: FramingMode = "center"
    auto_crop_x: float = 0.5
    framing_mode: FramingMode | None = None
    error: str | None = None
    words: list[WordToken] = Field(default_factory=list)
    raw_video_url: str | None = None
    final_video_url: str | None = None


class JobState(BaseModel):
    """Persisted processing job state stored in data/jobs/{job_id}/job.json."""

    job_id: str
    youtube_url: str
    status: JobStatus = "queued"
    queue_pending: int = 0
    progress_pct: float = 0.0
    eta_sec: float | None = None
    stage_message: str = ""
    error: str | None = None
    video_meta: VideoMeta | None = None
    video_summary: str = ""
    clips: list[ClipItem] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CreateJobRequest(BaseModel):
    """Request body for POST /api/jobs."""

    youtube_url: str


class PrepareClipRequest(BaseModel):
    """Optional trim window override for POST /api/jobs/{job_id}/clips/{clip_id}/prepare."""

    start_sec: float | None = Field(default=None, ge=0.0)
    end_sec: float | None = Field(default=None, ge=0.0)

    @model_validator(mode="after")
    def validate_optional_range(self) -> "PrepareClipRequest":
        if self.start_sec is not None and self.end_sec is not None and self.end_sec <= self.start_sec:
            raise ValueError("end_sec must be greater than start_sec")
        return self


class RenderClipRequest(BaseModel):
    """Request body for POST /api/jobs/{job_id}/clips/{clip_id}/render."""

    framing_mode: FramingMode
    trim_start_sec: float
    trim_end_sec: float
    words: list[WordToken] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_trim_range(self) -> "RenderClipRequest":
        if self.trim_start_sec < 0:
            raise ValueError("trim_start_sec must be >= 0")
        if self.trim_end_sec - self.trim_start_sec < 5.0:
            raise ValueError("trim range must be at least 5.0 seconds")
        return self


class CleanupRequest(BaseModel):
    """Request body for POST /api/jobs/cleanup."""

    older_than_hours: int = Field(default=72, ge=0)


class HealthResponse(BaseModel):
    """Response payload for GET /api/health."""

    ok: bool
    ffmpeg: bool
    yt_dlp: bool
    gemini_configured: bool
    whisper_clip_model: str
    whisper_fallback_model: str
