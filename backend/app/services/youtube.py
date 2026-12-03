from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlparse
import uuid

from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import CouldNotRetrieveTranscript, NoTranscriptFound

from app.models import TranscriptSegment, VideoMeta

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_PREFERRED_CAPTION_LANGS = ["id", "en", "id-ID", "en-US", "en-GB"]
_SECTION_FORMAT = (
    "bv*[vcodec^=avc1][ext=mp4]+ba[acodec^=mp4a][ext=m4a]/"
    "bv*[vcodec^=avc1]+ba[ext=m4a]/"
    "b[vcodec^=avc1][ext=mp4]/"
    "bv*+ba/b"
)


class InvalidYouTubeURLError(ValueError):
    """Raised when a URL is not a valid supported YouTube video URL."""


def extract_video_id(url: str) -> str:
    """Validate a YouTube URL and return its 11-character video ID."""
    if not isinstance(url, str) or not url.strip():
        raise InvalidYouTubeURLError("URL YouTube tidak boleh kosong.")

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise InvalidYouTubeURLError(f"URL YouTube tidak valid: {url}")

    host = parsed.hostname.lower()
    parts = [part for part in parsed.path.split("/") if part]

    if host == "youtu.be":
        if parts and _VIDEO_ID_RE.fullmatch(parts[0]):
            return parts[0]
        raise InvalidYouTubeURLError(f"URL YouTube tidak valid: {url}")

    if host in _YOUTUBE_HOSTS:
        if parts == ["watch"]:
            video_ids = parse_qs(parsed.query).get("v", [])
            if video_ids and _VIDEO_ID_RE.fullmatch(video_ids[0]):
                return video_ids[0]
        elif len(parts) >= 2 and parts[0] in {"shorts", "live", "embed", "v"}:
            if _VIDEO_ID_RE.fullmatch(parts[1]):
                return parts[1]

    raise InvalidYouTubeURLError(f"URL YouTube tidak valid: {url}")


def compute_buffer_window(
    start_sec: float,
    end_sec: float,
    video_duration_sec: float,
    margin_sec: float,
) -> tuple[float, float, float, float]:
    """Return (buffer_start, buffer_end, trim_start, trim_end) clamped to video bounds."""
    duration = float(video_duration_sec)
    margin = float(margin_sec)
    if duration <= 0:
        raise ValueError("video_duration_sec must be greater than 0")
    if margin < 0:
        raise ValueError("margin_sec must be >= 0")

    clamped_start = max(0.0, min(float(start_sec), duration))
    clamped_end = max(0.0, min(float(end_sec), duration))
    if clamped_end <= clamped_start:
        raise ValueError("end_sec must be greater than start_sec")

    buffer_start = max(0.0, clamped_start - margin)
    buffer_end = min(duration, clamped_end + margin)
    trim_start = max(0.0, clamped_start - buffer_start)
    trim_end = min(buffer_end - buffer_start, clamped_end - buffer_start)

    return (
        round(buffer_start, 6),
        round(buffer_end, 6),
        round(trim_start, 6),
        round(trim_end, 6),
    )


def _yt_dlp_base_cmd() -> list[str]:
    cmd = ["yt-dlp"]
    if shutil.which("node"):
        cmd.extend(["--js-runtimes", "node", "--remote-components", "ejs:github"])
    return cmd


def _run_cmd(
    cmd: list[str],
    error_prefix: str,
    timeout: float = 900.0,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"{error_prefix}: '{cmd[0]}' tidak ditemukan di PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"{error_prefix}: perintah '{cmd[0]}' melebihi batas waktu ({timeout:.0f} detik)."
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"{error_prefix}: {detail}")
    return proc


def _resolve_printed_path(stdout: str, fallback_glob: list[Path]) -> Path | None:
    for line in reversed(stdout.splitlines()):
        candidate = line.strip()
        if candidate:
            path = Path(candidate)
            if path.is_file():
                return path
    for path in sorted(fallback_glob):
        if path.is_file():
            return path
    return None


def fetch_metadata(youtube_url: str) -> VideoMeta:
    """Fetch video title, duration, and thumbnail URL via yt-dlp without downloading."""
    extract_video_id(youtube_url)
    cmd = [
        *_yt_dlp_base_cmd(),
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        youtube_url,
    ]
    proc = _run_cmd(cmd, "Gagal mengambil metadata YouTube", timeout=120)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Output metadata yt-dlp tidak valid: {exc}") from exc

    raw_duration = data.get("duration")
    if raw_duration is None or float(raw_duration) <= 0:
        raise RuntimeError("Video tidak memiliki durasi valid.")

    title = str(data.get("title") or "Untitled Video").strip() or "Untitled Video"
    thumbnail_url = data.get("thumbnail")
    if not thumbnail_url and isinstance(data.get("thumbnails"), list):
        for thumb in reversed(data["thumbnails"]):
            if isinstance(thumb, dict) and thumb.get("url"):
                thumbnail_url = str(thumb["url"])
                break

    return VideoMeta(
        title=title,
        duration_sec=float(raw_duration),
        thumbnail_url=str(thumbnail_url) if thumbnail_url else None,
    )


def _get_transcript_api() -> YouTubeTranscriptApi:
    return YouTubeTranscriptApi()


def fetch_transcript(video_id: str, youtube_url: str) -> list[TranscriptSegment]:
    """Fetch YouTube captions (manual id/en preferred, then generated); return [] if unavailable."""
    target_id = video_id.strip() if video_id and video_id.strip() else extract_video_id(youtube_url)
    try:
        transcript_list = _get_transcript_api().list(target_id)
        try:
            transcript = transcript_list.find_manually_created_transcript(_PREFERRED_CAPTION_LANGS)
        except NoTranscriptFound:
            try:
                transcript = transcript_list.find_generated_transcript(_PREFERRED_CAPTION_LANGS)
            except NoTranscriptFound:
                try:
                    transcript = next(iter(transcript_list), None)
                except TypeError:
                    transcript = None
                if transcript is None:
                    return []
        fetched = transcript.fetch()
    except CouldNotRetrieveTranscript:
        return []

    segments: list[TranscriptSegment] = []
    for item in fetched:
        raw_text = item["text"] if isinstance(item, Mapping) else item.text
        raw_start = item["start"] if isinstance(item, Mapping) else item.start
        raw_duration = item["duration"] if isinstance(item, Mapping) else item.duration

        text = " ".join(str(raw_text).replace("\n", " ").split())
        if not text:
            continue
        start = max(0.0, float(raw_start))
        duration = max(0.0, float(raw_duration))
        segments.append(
            TranscriptSegment(
                text=text,
                start=round(start, 3),
                end=round(start + duration, 3),
            )
        )
    return segments


def download_audio_only(youtube_url: str, output_dir: Path) -> Path:
    """Download best audio stream via yt-dlp -f ba into output_dir."""
    extract_video_id(youtube_url)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("audio.*"):
        stale.unlink(missing_ok=True)

    cmd = [
        *_yt_dlp_base_cmd(),
        "--no-playlist",
        "--no-warnings",
        "-f",
        "ba",
        "--no-simulate",
        "--print",
        "after_move:filepath",
        "-o",
        str(out_dir / "audio.%(ext)s"),
        youtube_url,
    ]
    proc = _run_cmd(cmd, "Gagal mengunduh audio YouTube", timeout=900)
    downloaded = _resolve_printed_path(proc.stdout, list(out_dir.glob("audio.*")))
    if downloaded is None:
        raise RuntimeError("File audio hasil unduhan yt-dlp tidak ditemukan.")
    return downloaded


def _probe_streams(media_path: Path) -> tuple[str | None, str | None]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name",
        "-of",
        "json",
        str(media_path),
    ]
    proc = _run_cmd(cmd, "Gagal memeriksa stream video dengan ffprobe", timeout=60)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Output ffprobe tidak valid: {exc}") from exc

    video_codec: str | None = None
    audio_codec: str | None = None
    for stream in data.get("streams", []):
        stype = stream.get("codec_type")
        sname = stream.get("codec_name")
        if stype == "video" and video_codec is None and sname:
            video_codec = str(sname).lower()
        elif stype == "audio" and audio_codec is None and sname:
            audio_codec = str(sname).lower()
    return video_codec, audio_codec


def download_section(
    youtube_url: str,
    buffer_start: float,
    buffer_end: float,
    output_mp4: Path,
) -> Path:
    """Download buffered clip section via yt-dlp and ensure H.264/AAC MP4 output."""
    extract_video_id(youtube_url)
    if buffer_start < 0 or buffer_end <= buffer_start:
        raise ValueError("Rentang buffer harus memenuhi 0 <= buffer_start < buffer_end")

    out_path = Path(output_mp4)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    token = uuid.uuid4().hex[:8]
    dl_stem = f".{out_path.stem}.{token}.dl"
    tmp_mp4 = out_path.with_name(f".{out_path.stem}.{token}.tmp.mp4")
    downloaded: Path | None = None

    try:
        cmd = [
            *_yt_dlp_base_cmd(),
            "--no-playlist",
            "--no-warnings",
            "--download-sections",
            f"*{buffer_start:.3f}-{buffer_end:.3f}",
            "--force-keyframes-at-cuts",
            "-f",
            _SECTION_FORMAT,
            "--merge-output-format",
            "mp4",
            "--no-simulate",
            "--print",
            "after_move:filepath",
            "-o",
            str(out_path.parent / f"{dl_stem}.%(ext)s"),
            youtube_url,
        ]
        proc = _run_cmd(cmd, "Gagal mengunduh potongan video YouTube", timeout=900)
        downloaded = _resolve_printed_path(proc.stdout, list(out_path.parent.glob(f"{dl_stem}.*")))
        if downloaded is None:
            raise RuntimeError("File hasil download_section yt-dlp tidak ditemukan.")

        video_codec, audio_codec = _probe_streams(downloaded)
        if video_codec is None:
            raise RuntimeError("File hasil download_section tidak memiliki stream video.")
        if video_codec == "h264" and audio_codec in ("aac", None) and downloaded.suffix.lower() == ".mp4":
            os.replace(downloaded, out_path)
            downloaded = None
            return out_path

        video_args = (
            ["-c:v", "copy"]
            if video_codec == "h264"
            else ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"]
        )
        audio_args: list[str] = []
        if audio_codec is not None:
            audio_args = ["-c:a", "copy"] if audio_codec == "aac" else ["-c:a", "aac"]

        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(downloaded),
            *video_args,
            *audio_args,
            "-movflags",
            "+faststart",
            str(tmp_mp4),
        ]
        _run_cmd(ffmpeg_cmd, "Gagal mengonversi potongan video ke H.264/AAC MP4", timeout=900)
        os.replace(tmp_mp4, out_path)
        return out_path
    finally:
        if downloaded is not None:
            downloaded.unlink(missing_ok=True)
        for leftover in out_path.parent.glob(f"{dl_stem}.*"):
            leftover.unlink(missing_ok=True)
        tmp_mp4.unlink(missing_ok=True)
