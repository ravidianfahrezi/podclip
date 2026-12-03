from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Any

from app.models import TranscriptSegment, WordToken

_MODEL_LOCK = threading.Lock()
_MODEL_CACHE: dict[tuple[str, str], Any] = {}
_MODEL_FACTORIES: dict[tuple[str, str], Any] = {}


def _run_cmd(cmd: list[str], error_prefix: str) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"{error_prefix}: '{cmd[0]}' tidak ditemukan di PATH.") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise RuntimeError(f"{error_prefix}: {detail}")
    return proc


def _create_whisper_model(
    model_name: str,
    device: str = "cpu",
    compute_type: str = "int8",
) -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device=device, compute_type=compute_type)


def _get_whisper_model(model_name: str, compute_type: str) -> Any:
    key = (model_name, compute_type)
    factory = _create_whisper_model
    with _MODEL_LOCK:
        # Refresh cache entry if tests swap _create_whisper_model for the same config key.
        if key not in _MODEL_CACHE or _MODEL_FACTORIES.get(key) is not factory:
            _MODEL_CACHE[key] = factory(model_name, device="cpu", compute_type=compute_type)
            _MODEL_FACTORIES[key] = factory
        return _MODEL_CACHE[key]


def get_audio_duration_sec(media_path: Path) -> float:
    """Return positive media duration in seconds using ffprobe."""
    path = Path(media_path)
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=duration",
        "-of",
        "json",
        str(path),
    ]
    proc = _run_cmd(cmd, "Gagal membaca durasi media dengan ffprobe")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Output ffprobe tidak valid: {exc}") from exc

    candidates = [data.get("format", {}).get("duration")]
    candidates.extend(
        stream.get("duration")
        for stream in data.get("streams", [])
        if isinstance(stream, dict)
    )
    for raw in candidates:
        if raw is None or str(raw).strip().upper() == "N/A":
            continue
        try:
            duration = float(raw)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            return duration

    raise RuntimeError(f"Durasi media tidak valid untuk {path}")


def extract_wav_16k(media_path: Path, wav_path: Path) -> Path:
    """Extract mono 16kHz PCM WAV from media_path into wav_path."""
    src = Path(media_path)
    dst = Path(wav_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-acodec",
        "pcm_s16le",
        str(dst),
    ]
    _run_cmd(cmd, "Gagal mengekstrak audio WAV 16kHz dengan ffmpeg")
    if not dst.is_file():
        raise RuntimeError(f"File WAV hasil ekstraksi tidak ditemukan: {dst}")
    return dst


def transcribe_audio_segments(
    audio_path: Path,
    duration_sec: float,
    model_name: str = "base",
    compute_type: str = "int8",
    on_progress: Callable[[float, float | None], None] | None = None,
) -> list[TranscriptSegment]:
    """Transcribe audio file to timestamped segments with optional progress/ETA callbacks."""
    model = _get_whisper_model(model_name, compute_type)
    started_at = time.monotonic()
    segments_iter, info = model.transcribe(
        str(audio_path),
        word_timestamps=False,
        vad_filter=True,
    )
    total_duration = (
        float(duration_sec)
        if duration_sec and duration_sec > 0
        else float(getattr(info, "duration", 0.0) or 0.0)
    )

    results: list[TranscriptSegment] = []
    last_pct = 0.0
    for seg in segments_iter:
        seg_start = max(0.0, float(seg.start))
        seg_end = max(seg_start, float(seg.end))
        text = " ".join(str(seg.text or "").split())
        if text:
            results.append(TranscriptSegment(text=text, start=seg_start, end=seg_end))

        if on_progress is not None and total_duration > 0:
            elapsed = max(0.0, time.monotonic() - started_at)
            pct = min(100.0, max(0.0, (seg_end / total_duration) * 100.0))
            eta = (
                max(0.0, elapsed * (total_duration - seg_end) / seg_end)
                if seg_end > 0
                else None
            )
            on_progress(pct, eta)
            last_pct = pct

    if on_progress is not None and last_pct < 100.0:
        on_progress(100.0, 0.0)

    return results


def transcribe_clip_words(
    media_path: Path,
    model_name: str = "small",
    compute_type: str = "int8",
) -> list[WordToken]:
    """Extract 16kHz mono WAV temporarily and transcribe word-level timestamps."""
    with tempfile.TemporaryDirectory(prefix="podclip-whisper-") as tmp_dir:
        wav_path = extract_wav_16k(Path(media_path), Path(tmp_dir) / "clip.wav")
        model = _get_whisper_model(model_name, compute_type)
        segments_iter, _info = model.transcribe(
            str(wav_path),
            word_timestamps=True,
            vad_filter=True,
        )

        words: list[WordToken] = []
        for seg in segments_iter:
            for word in getattr(seg, "words", None) or []:
                text = str(getattr(word, "word", None) or "").strip()
                if not text:
                    continue
                w_start = max(0.0, float(word.start))
                w_end = max(w_start, float(word.end))
                words.append(WordToken(text=text, start=w_start, end=w_end))
        return words
