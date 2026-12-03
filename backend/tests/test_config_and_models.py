import pytest
from pydantic import ValidationError
from app.config import Settings, get_settings
from app.models import (
    CleanupRequest,
    ClipItem,
    CreateJobRequest,
    HealthResponse,
    JobState,
    PrepareClipRequest,
    RenderClipRequest,
    TranscriptSegment,
    VideoMeta,
    WordToken,
)


def test_settings_defaults_without_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("WHISPER_CLIP_MODEL", raising=False)
    monkeypatch.delenv("WHISPER_FALLBACK_MODEL", raising=False)
    s = Settings(_env_file=None)
    assert s.gemini_api_key == ""
    assert s.gemini_model == "gemini-3.5-flash-lite"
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
    with pytest.raises(ValidationError):
        RenderClipRequest(
            framing_mode="auto",
            trim_start_sec=-1.0,
            trim_end_sec=10.0,
            words=[],
        )


def test_get_settings_and_core_models_defaults(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings = get_settings()
    assert isinstance(settings, Settings)

    seg = TranscriptSegment(text="Halo", start=0.0, end=2.0)
    meta = VideoMeta(title="Podcast", duration_sec=120.0)
    clip = ClipItem(
        clip_id="c1",
        title="Hook",
        summary="Ringkasan",
        reason="Menarik",
        start_sec=10.0,
        end_sec=45.0,
    )
    job = JobState(job_id="j1", youtube_url="https://youtu.be/abc12345678", video_meta=meta, clips=[clip])
    assert seg.text == "Halo"
    assert clip.source_width == 1920
    assert clip.source_height == 1080
    assert clip.suggested_mode == "center"
    assert job.queue_pending == 0
    assert job.progress_pct == 0.0
    assert job.eta_sec is None
    assert job.stage_message == ""

    assert CreateJobRequest(youtube_url="https://youtu.be/abc12345678").youtube_url.endswith("abc12345678")
    assert PrepareClipRequest().start_sec is None
    assert CleanupRequest().older_than_hours == 72
    health = HealthResponse(
        ok=True,
        ffmpeg=True,
        yt_dlp=True,
        gemini_configured=False,
        whisper_clip_model="small",
        whisper_fallback_model="base",
    )
    assert health.ok is True
