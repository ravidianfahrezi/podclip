from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings, get_settings
from app.main import create_app
from app.models import TranscriptSegment, VideoMeta
from app.services import analyzer, youtube
from app.services.analyzer import AnalysisCandidate, AnalysisResult


def _ensure_tools_on_path() -> None:
    if os.name != "nt" or (shutil.which("ffmpeg") and shutil.which("yt-dlp")):
        return
    import winreg

    extra_dirs: list[str] = []
    for root, subkey in (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, r"Environment"),
    ):
        try:
            with winreg.OpenKey(root, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Path")
                for part in str(val).split(os.pathsep):
                    expanded = os.path.expandvars(part.strip())
                    if expanded and expanded not in extra_dirs:
                        extra_dirs.append(expanded)
        except OSError:
            continue

    if extra_dirs:
        current = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{os.pathsep.join(extra_dirs)}{os.pathsep}{current}"


def _wait_job(client: TestClient, job_id: str, predicate, timeout: float = 300.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/jobs/{job_id}")
        resp.raise_for_status()
        job = resp.json()
        if predicate(job):
            return job
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for job {job_id}")


def _probe_rendered_video(mp4_path: Path) -> tuple[int, int, str]:
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,codec_name",
            "-of",
            "json",
            str(mp4_path),
        ],
        text=True,
    )
    stream = json.loads(raw)["streams"][0]
    return int(stream["width"]), int(stream["height"]), str(stream["codec_name"])


def _run_smoke(youtube_url: str, synthetic: bool) -> None:
    _ensure_tools_on_path()

    with tempfile.TemporaryDirectory(prefix="podclip-smoke-") as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"

        if synthetic:
            sample_mp4 = tmp_path / "synthetic_source.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=1280x720:rate=30:duration=16",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=16",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(sample_mp4),
                ],
                check=True,
                capture_output=True,
            )

            orig_meta = youtube.fetch_metadata
            orig_transcript = youtube.fetch_transcript
            orig_download = youtube.download_section
            orig_analyze = analyzer.analyze_transcript

            youtube.fetch_metadata = lambda url: VideoMeta(title="Synthetic Podcast", duration_sec=40.0)
            youtube.fetch_transcript = lambda vid, url: [
                TranscriptSegment(text="Kalimat pembuka sintetis.", start=8.0, end=14.0),
                TranscriptSegment(text="Kalimat inti sintetis.", start=14.0, end=22.0),
            ]

            def _copy_section(url: str, buf_start: float, buf_end: float, output_mp4: Path) -> Path:
                output_mp4.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sample_mp4, output_mp4)
                return output_mp4

            youtube.download_section = _copy_section
            analyzer.analyze_transcript = lambda *args, **kwargs: AnalysisResult(
                video_summary="Ringkasan sintetis.",
                clips=[
                    AnalysisCandidate(
                        title="Synthetic Clip",
                        summary="Klip uji",
                        reason="Verifikasi end-to-end",
                        start_sec=8.0,
                        end_sec=14.0,
                    )
                ],
            )
            settings = Settings(
                _env_file=None,
                data_dir=data_dir,
                gemini_api_key="synthetic-key",
                clip_download_margin_sec=8.0,
            )
        else:
            orig_meta = orig_transcript = orig_download = orig_analyze = None
            env_file = BACKEND_ROOT / ".env"
            base = Settings(_env_file=env_file if env_file.exists() else None) if env_file.exists() else get_settings()
            if not base.gemini_api_key.strip():
                raise RuntimeError("GEMINI_API_KEY belum diatur di backend/.env; gunakan --synthetic untuk mode lokal.")
            settings = base.model_copy(update={"data_dir": data_dir})

        try:
            with TestClient(create_app(settings)) as client:
                health = client.get("/api/health")
                health.raise_for_status()
                health_data = health.json()
                print("HEALTH:", health_data)
                assert health_data["ok"], f"Missing ffmpeg or yt-dlp on PATH: {health_data}"
                if not synthetic:
                    assert health_data["gemini_configured"]

                create_res = client.post("/api/jobs", json={"youtube_url": youtube_url})
                assert create_res.status_code == 202, create_res.text
                job_id = create_res.json()["job_id"]

                job = _wait_job(
                    client,
                    job_id,
                    lambda j: j["status"] in ("ready", "failed") and j["queue_pending"] == 0,
                )
                assert job["status"] == "ready", f"Analyze failed: {job.get('error')}"
                assert job["clips"], "No clips returned from analysis"
                clip_id = job["clips"][0]["clip_id"]
                print(f"ANALYZED: job_id={job_id}, clips={len(job['clips'])}, selected={clip_id}")

                prep_res = client.post(f"/api/jobs/{job_id}/clips/{clip_id}/prepare", json={})
                assert prep_res.status_code == 202, prep_res.text
                job = _wait_job(
                    client,
                    job_id,
                    lambda j: j["clips"][0]["prepare_status"] in ("ready", "failed") and j["queue_pending"] == 0,
                )
                clip = job["clips"][0]
                assert clip["prepare_status"] == "ready", f"Prepare failed: {clip.get('error')}"
                print(
                    f"PREPARED: dims={clip['source_width']}x{clip['source_height']}, "
                    f"mode={clip['suggested_mode']}@{clip['auto_crop_x']:.2f}, words={len(clip['words'])}"
                )

                range_res = client.get(
                    f"/api/jobs/{job_id}/clips/{clip_id}/raw.mp4",
                    headers={"Range": "bytes=0-3"},
                )
                assert range_res.status_code == 206, f"Expected 206, got {range_res.status_code}"
                assert len(range_res.content) == 4
                print(f"RANGE 206: {range_res.headers.get('content-range')}")

                trim_start = clip["trim_start_sec"]
                trim_end = clip["trim_end_sec"]
                words = clip["words"]
                if synthetic and not words:
                    words = [
                        {"text": "PodClip", "start": trim_start + 0.3, "end": trim_start + 1.5},
                        {"text": "SmokeTest", "start": trim_start + 1.6, "end": trim_start + 3.0},
                    ]

                render_res = client.post(
                    f"/api/jobs/{job_id}/clips/{clip_id}/render",
                    json={
                        "framing_mode": clip["suggested_mode"],
                        "trim_start_sec": trim_start,
                        "trim_end_sec": trim_end,
                        "words": words,
                    },
                )
                assert render_res.status_code == 202, render_res.text
                job = _wait_job(
                    client,
                    job_id,
                    lambda j: j["clips"][0]["render_status"] in ("ready", "failed") and j["queue_pending"] == 0,
                )
                clip = job["clips"][0]
                assert clip["render_status"] == "ready", f"Render failed: {clip.get('error')}"

                final_res = client.get(f"/api/jobs/{job_id}/clips/{clip_id}/final.mp4")
                assert final_res.status_code == 200
                verify_mp4 = tmp_path / "verify_final.mp4"
                verify_mp4.write_bytes(final_res.content)
                width, height, codec = _probe_rendered_video(verify_mp4)
                assert (width, height, codec) == (1080, 1920, "h264"), (width, height, codec)
                print(f"RENDERED: {width}x{height} {codec} ({len(final_res.content)} bytes)")

                del_res = client.delete(f"/api/jobs/{job_id}")
                assert del_res.status_code == 200
                print("SMOKE E2E PASS")
        finally:
            if synthetic:
                youtube.fetch_metadata = orig_meta
                youtube.fetch_transcript = orig_transcript
                youtube.download_section = orig_download
                analyzer.analyze_transcript = orig_analyze


def main() -> None:
    parser = argparse.ArgumentParser(description="PodClip Phase 1 end-to-end API smoke test")
    parser.add_argument("youtube_url", nargs="?", default="https://youtu.be/dQw4w9WgXcQ")
    parser.add_argument("--synthetic", action="store_true", help="Run offline synthetic pipeline smoke test")
    args = parser.parse_args()
    _run_smoke(args.youtube_url, synthetic=args.synthetic)


if __name__ == "__main__":
    main()
