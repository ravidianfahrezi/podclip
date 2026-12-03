import threading
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import TranscriptSegment, VideoMeta, WordToken
from app.services import analyzer, framing, renderer, transcriber, youtube
from app.services.analyzer import AnalysisCandidate, AnalysisResult
from app.services.framing import FramingDecision


def _wait_job(client: TestClient, job_id: str, predicate, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if predicate(job):
            return job
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for job state")


def test_health_reports_tools_models_and_empty_key(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.main.shutil.which",
        lambda name: f"C:/bin/{name}.exe" if name in ("ffmpeg", "yt-dlp") else None,
    )
    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="")
    with TestClient(create_app(settings)) as client:
        resp = client.get("/api/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data == {
            "ok": True,
            "ffmpeg": True,
            "yt_dlp": True,
            "gemini_configured": False,
            "whisper_clip_model": "small",
            "whisper_fallback_model": "base",
        }

    monkeypatch.setattr("app.main.shutil.which", lambda name: None)
    configured = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="secret-key")
    with TestClient(create_app(configured)) as client:
        data = client.get("/api/health").json()
        assert data["ok"] is False
        assert data["ffmpeg"] is False
        assert data["yt_dlp"] is False
        assert data["gemini_configured"] is True


def test_invalid_youtube_url_returns_422(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    with TestClient(create_app(settings)) as client:
        for bad_url in ("https://vimeo.com/123456", "   "):
            resp = client.post("/api/jobs", json={"youtube_url": bad_url})
            assert resp.status_code == 422


def test_job_analyze_prepare_render_and_http_range_206(monkeypatch, tmp_path):
    raw_bytes = b"MP4HEADER_0123456789ABCDEF"
    final_bytes = b"FINALMP4_RENDERED_BYTES"

    monkeypatch.setattr(
        youtube,
        "fetch_metadata",
        lambda url: VideoMeta(title="Podcast Episode 1", duration_sec=120.0, thumbnail_url="https://img/thumb.jpg"),
    )
    monkeypatch.setattr(
        youtube,
        "fetch_transcript",
        lambda video_id, url: [
            TranscriptSegment(text="Kalimat pembuka.", start=10.0, end=25.0),
            TranscriptSegment(text="Insight utama.", start=25.0, end=50.0),
        ],
    )
    monkeypatch.setattr(
        analyzer,
        "analyze_transcript",
        lambda segments, video_title, video_duration, api_key, model, on_status=None: AnalysisResult(
            video_summary="Ringkasan episode.",
            clips=[
                AnalysisCandidate(
                    title="Hook Utama",
                    summary="Poin kunci",
                    reason="Hook kuat",
                    start_sec=10.0,
                    end_sec=50.0,
                )
            ],
        ),
    )

    def fake_download_section(url, buffer_start, buffer_end, output_mp4):
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        output_mp4.write_bytes(raw_bytes)
        return output_mp4

    monkeypatch.setattr(youtube, "download_section", fake_download_section)
    monkeypatch.setattr(framing, "get_video_dimensions", lambda path: (1280, 720))
    monkeypatch.setattr(
        transcriber,
        "transcribe_clip_words",
        lambda media_path, model_name="small", compute_type="int8": [
            WordToken(text="Kalimat", start=8.1, end=8.6),
            WordToken(text="utama", start=8.7, end=9.3),
        ],
    )
    monkeypatch.setattr(
        framing,
        "detect_clip_framing",
        lambda video_path, trim_start_sec, trim_end_sec, sample_count=8: FramingDecision("auto", 0.35),
    )

    def fake_render(raw_mp4, output_mp4, ass_path, framing_mode, auto_crop_x, trim_start_sec, trim_end_sec, words):
        assert raw_mp4.is_file()
        assert framing_mode == "auto"
        assert auto_crop_x == 0.35
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        ass_path.write_text("[Script Info]\n", encoding="utf-8")
        output_mp4.write_bytes(final_bytes)
        return output_mp4

    monkeypatch.setattr(renderer, "render_clip_mp4", fake_render)

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    with TestClient(create_app(settings)) as client:
        create_resp = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"})
        assert create_resp.status_code == 202
        created = create_resp.json()
        job_id = created["job_id"]
        assert created["status"] == "queued"

        job = _wait_job(
            client,
            job_id,
            lambda j: j["status"] in ("ready", "failed") and j["queue_pending"] == 0,
        )
        assert job["status"] == "ready"
        assert job["video_summary"] == "Ringkasan episode."
        assert len(job["clips"]) == 1
        clip = job["clips"][0]
        clip_id = clip["clip_id"]

        listed = client.get("/api/jobs")
        assert listed.status_code == 200
        assert [j["job_id"] for j in listed.json()] == [job_id]

        prep_resp = client.post(f"/api/jobs/{job_id}/clips/{clip_id}/prepare", json={})
        assert prep_resp.status_code == 202
        assert prep_resp.json() == {"clip_id": clip_id, "prepare_status": "preparing"}

        job = _wait_job(
            client,
            job_id,
            lambda j: j["clips"][0]["prepare_status"] in ("ready", "failed") and j["queue_pending"] == 0,
        )
        prepared_clip = job["clips"][0]
        assert prepared_clip["prepare_status"] == "ready"
        assert prepared_clip["source_width"] == 1280
        assert prepared_clip["source_height"] == 720
        assert prepared_clip["suggested_mode"] == "auto"
        assert prepared_clip["auto_crop_x"] == 0.35
        assert prepared_clip["buffer_start_sec"] == 2.0
        assert prepared_clip["buffer_end_sec"] == 58.0
        assert prepared_clip["trim_start_sec"] == 8.0
        assert prepared_clip["trim_end_sec"] == 48.0
        assert prepared_clip["raw_video_url"] == f"/api/jobs/{job_id}/clips/{clip_id}/raw.mp4"
        assert len(prepared_clip["words"]) == 2

        range_resp = client.get(
            f"/api/jobs/{job_id}/clips/{clip_id}/raw.mp4",
            headers={"Range": "bytes=0-3"},
        )
        assert range_resp.status_code == 206
        assert range_resp.headers["cache-control"] == "no-store"
        assert range_resp.headers["content-range"] == f"bytes 0-3/{len(raw_bytes)}"
        assert range_resp.content == raw_bytes[:4]

        render_resp = client.post(
            f"/api/jobs/{job_id}/clips/{clip_id}/render",
            json={
                "framing_mode": "auto",
                "trim_start_sec": prepared_clip["trim_start_sec"],
                "trim_end_sec": prepared_clip["trim_end_sec"],
                "words": prepared_clip["words"],
            },
        )
        assert render_resp.status_code == 202
        assert render_resp.json() == {"clip_id": clip_id, "render_status": "rendering"}

        job = _wait_job(
            client,
            job_id,
            lambda j: j["clips"][0]["render_status"] in ("ready", "failed") and j["queue_pending"] == 0,
        )
        rendered_clip = job["clips"][0]
        assert rendered_clip["render_status"] == "ready"
        assert rendered_clip["final_video_url"] == f"/api/jobs/{job_id}/clips/{clip_id}/final.mp4"

        final_resp = client.get(f"/api/jobs/{job_id}/clips/{clip_id}/final.mp4")
        assert final_resp.status_code == 200
        assert final_resp.headers["cache-control"] == "no-store"
        assert final_resp.content == final_bytes

        # Re-preparing the clip unlinks stale final.mp4/subs.ass and resets render_status.
        clip_dir = tmp_path / "jobs" / job_id / "clips" / clip_id
        assert (clip_dir / "final.mp4").is_file()
        assert (clip_dir / "subs.ass").is_file()
        reprep_resp = client.post(f"/api/jobs/{job_id}/clips/{clip_id}/prepare", json={})
        assert reprep_resp.status_code == 202
        job = _wait_job(
            client,
            job_id,
            lambda j: j["clips"][0]["prepare_status"] in ("ready", "failed") and j["queue_pending"] == 0,
        )
        assert job["clips"][0]["render_status"] == "idle"
        assert job["clips"][0]["final_video_url"] is None
        assert not (clip_dir / "final.mp4").exists()
        assert not (clip_dir / "subs.ass").exists()
        assert client.get(f"/api/jobs/{job_id}/clips/{clip_id}/final.mp4").status_code == 404

        cleanup_resp = client.post("/api/jobs/cleanup", json={"older_than_hours": 72})
        assert cleanup_resp.status_code == 200
        assert cleanup_resp.json() == {"deleted_job_ids": []}

        del_resp = client.delete(f"/api/jobs/{job_id}")
        assert del_resp.status_code == 200
        assert del_resp.json() == {"deleted": job_id}
        assert client.get(f"/api/jobs/{job_id}").status_code == 404


def test_captionless_fallback_updates_progress_and_eta_with_base_model(monkeypatch, tmp_path):
    observed = {}
    app_ref = {}

    monkeypatch.setattr(
        youtube,
        "fetch_metadata",
        lambda url: VideoMeta(title="Tanpa Caption", duration_sec=90.0),
    )
    monkeypatch.setattr(youtube, "fetch_transcript", lambda video_id, url: [])

    def fake_download_audio(url, output_dir):
        audio = output_dir / "audio.webm"
        audio.write_bytes(b"opus")
        return audio

    monkeypatch.setattr(youtube, "download_audio_only", fake_download_audio)

    def fake_transcribe_segments(audio_path, duration_sec, model_name="base", compute_type="int8", on_progress=None):
        observed["model_name"] = model_name
        observed["compute_type"] = compute_type
        observed["duration_sec"] = duration_sec
        assert on_progress is not None
        on_progress(50.0, 12.5)
        mid_job = app_ref["store"].get_job(observed["job_id"])
        observed["mid_progress"] = mid_job.progress_pct
        observed["mid_eta"] = mid_job.eta_sec
        on_progress(100.0, 0.0)
        return [
            TranscriptSegment(text="Satu", start=0.0, end=20.0),
            TranscriptSegment(text="Dua", start=20.0, end=45.0),
        ]

    monkeypatch.setattr(transcriber, "transcribe_audio_segments", fake_transcribe_segments)
    monkeypatch.setattr(
        analyzer,
        "analyze_transcript",
        lambda segments, video_title, video_duration, api_key, model, on_status=None: AnalysisResult(
            video_summary="Fallback summary.",
            clips=[
                AnalysisCandidate(
                    title="Clip Fallback",
                    summary="Ringkas",
                    reason="Menarik",
                    start_sec=0.0,
                    end_sec=45.0,
                )
            ],
        ),
    )

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    app = create_app(settings)
    app_ref["store"] = app.state.store

    with TestClient(app) as client:
        res = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"})
        assert res.status_code == 202
        job_id = res.json()["job_id"]
        observed["job_id"] = job_id

        job = _wait_job(
            client,
            job_id,
            lambda j: j["status"] in ("ready", "failed") and j["queue_pending"] == 0,
        )
        assert job["status"] == "ready"
        assert job["progress_pct"] == 100.0
        assert observed["model_name"] == "base"
        assert observed["compute_type"] == "int8"
        assert observed["mid_progress"] > 0.0
        assert observed["mid_eta"] == 12.5


def test_missing_gemini_key_fails_at_analysis_not_startup(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").status_code == 200
        resp = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"})
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]

        job = _wait_job(
            client,
            job_id,
            lambda j: j["status"] == "failed" and j["queue_pending"] == 0,
        )
        assert job["status"] == "failed"
        assert "GEMINI_API_KEY" in (job["error"] or "")


def test_delete_active_job_returns_409(monkeypatch, tmp_path):
    started = threading.Event()
    release = threading.Event()

    def slow_metadata(url):
        started.set()
        release.wait(timeout=3.0)
        return VideoMeta(title="Slow", duration_sec=60.0)

    monkeypatch.setattr(youtube, "fetch_metadata", slow_metadata)
    monkeypatch.setattr(youtube, "fetch_transcript", lambda vid, url: [TranscriptSegment(text="A", start=0.0, end=40.0)])
    monkeypatch.setattr(
        analyzer,
        "analyze_transcript",
        lambda *args, **kwargs: AnalysisResult(video_summary="S", clips=[]),
    )

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    with TestClient(create_app(settings)) as client:
        resp = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"})
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]
        assert started.wait(timeout=2.0)

        active_job = client.get(f"/api/jobs/{job_id}").json()
        assert active_job["queue_pending"] >= 1
        assert client.delete(f"/api/jobs/{job_id}").status_code == 409

        release.set()
        _wait_job(client, job_id, lambda j: j["queue_pending"] == 0)
        assert client.delete(f"/api/jobs/{job_id}").status_code == 200


def test_analyze_progress_throttle_skips_rapid_intermediate_updates(monkeypatch, tmp_path):
    from app.services import pipeline

    clock = {"now": 100.0}
    monkeypatch.setattr(pipeline.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(youtube, "fetch_metadata", lambda url: VideoMeta(title="T", duration_sec=90.0))
    monkeypatch.setattr(youtube, "fetch_transcript", lambda vid, url: [])

    def fake_dl_audio(url, output_dir):
        p = output_dir / "audio.webm"
        p.write_bytes(b"opus")
        return p

    monkeypatch.setattr(youtube, "download_audio_only", fake_dl_audio)

    seen_updates = []

    def fake_transcribe(audio_path, duration_sec, model_name="base", compute_type="int8", on_progress=None):
        assert on_progress is not None
        on_progress(10.0, 9.0)  # first update -> flushes (26.0)
        seen_updates.append(app.state.store.get_job(job_id).progress_pct)
        clock["now"] = 100.1
        on_progress(25.0, 7.0)  # < 0.5s -> throttled
        seen_updates.append(app.state.store.get_job(job_id).progress_pct)
        clock["now"] = 100.6
        on_progress(50.0, 4.0)  # >= 0.5s -> flushes (50.0)
        seen_updates.append(app.state.store.get_job(job_id).progress_pct)
        clock["now"] = 100.65
        on_progress(100.0, 0.0)  # 100% -> always flushes (80.0)
        seen_updates.append(app.state.store.get_job(job_id).progress_pct)
        return [TranscriptSegment(text="Halo dunia", start=0.0, end=40.0)]

    monkeypatch.setattr(transcriber, "transcribe_audio_segments", fake_transcribe)
    monkeypatch.setattr(
        analyzer,
        "analyze_transcript",
        lambda *args, **kwargs: AnalysisResult(video_summary="S", clips=[]),
    )

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    app = create_app(settings)
    with TestClient(app) as client:
        job_id = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"}).json()["job_id"]
        job = _wait_job(client, job_id, lambda j: j["status"] == "ready" and j["queue_pending"] == 0)
        assert job["progress_pct"] == 100.0
        assert seen_updates == [26.0, 26.0, 50.0, 80.0]


def test_reprepare_failure_does_not_overwrite_clip_range_early(monkeypatch, tmp_path):
    monkeypatch.setattr(youtube, "fetch_metadata", lambda url: VideoMeta(title="T", duration_sec=120.0))
    monkeypatch.setattr(youtube, "fetch_transcript", lambda vid, url: [TranscriptSegment(text="A", start=10.0, end=50.0)])
    monkeypatch.setattr(
        analyzer,
        "analyze_transcript",
        lambda *args, **kwargs: AnalysisResult(
            video_summary="S",
            clips=[AnalysisCandidate(title="C1", summary="S", reason="R", start_sec=10.0, end_sec=50.0)],
        ),
    )

    def failing_download(url, buf_start, buf_end, output_mp4):
        raise RuntimeError("network error")

    monkeypatch.setattr(youtube, "download_section", failing_download)

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    with TestClient(create_app(settings)) as client:
        job_id = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"}).json()["job_id"]
        _wait_job(client, job_id, lambda j: j["status"] == "ready" and j["queue_pending"] == 0)

        resp = client.post(
            f"/api/jobs/{job_id}/clips/clip-1/prepare",
            json={"start_sec": 20.0, "end_sec": 60.0},
        )
        assert resp.status_code == 202
        job = _wait_job(
            client,
            job_id,
            lambda j: j["clips"][0]["prepare_status"] == "failed" and j["queue_pending"] == 0,
        )
        assert job["clips"][0]["start_sec"] == 10.0
        assert job["clips"][0]["end_sec"] == 50.0


def test_analyze_job_updates_stage_message_on_gemini_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(youtube, "fetch_metadata", lambda url: VideoMeta(title="T", duration_sec=120.0))
    monkeypatch.setattr(youtube, "fetch_transcript", lambda vid, url: [TranscriptSegment(text="A", start=10.0, end=50.0)])

    observed_messages = []

    def fake_analyze(segments, video_title, video_duration, api_key, model, on_status=None):
        assert on_status is not None
        on_status("Gemini sibuk (503), mencoba lagi (2/3)...")
        observed_messages.append(app.state.store.get_job(job_id).stage_message)
        return AnalysisResult(video_summary="OK", clips=[])

    monkeypatch.setattr(analyzer, "analyze_transcript", fake_analyze)

    settings = Settings(_env_file=None, data_dir=tmp_path, gemini_api_key="test-key")
    app = create_app(settings)
    with TestClient(app) as client:
        job_id = client.post("/api/jobs", json={"youtube_url": "https://youtu.be/dQw4w9WgXcQ"}).json()["job_id"]
        job = _wait_job(client, job_id, lambda j: j["status"] == "ready" and j["queue_pending"] == 0)
        assert job["status"] == "ready"
        assert observed_messages == ["Gemini sibuk (503), mencoba lagi (2/3)..."]
