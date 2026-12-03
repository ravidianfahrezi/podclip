from __future__ import annotations

from collections.abc import Callable
import re
import time

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.models import TranscriptSegment

_MIN_RESCUABLE_SEC = 20.0
_MIN_CLIP_SEC = 30.0
_MAX_CLIP_SEC = 60.0
_RETRYABLE_STATUS_CODES = frozenset({429, 503})
_MAX_GEMINI_ATTEMPTS = 3
_BASE_BACKOFF_SEC = 2.0


class AnalysisCandidate(BaseModel):
    """Single candidate podcast highlight returned by Gemini or postprocessing."""

    title: str
    summary: str
    reason: str
    start_sec: float
    end_sec: float


class AnalysisResult(BaseModel):
    """Structured transcript analysis payload."""

    video_summary: str
    clips: list[AnalysisCandidate]


def postprocess_clips(
    candidates: list[AnalysisCandidate],
    segments: list[TranscriptSegment],
    video_duration: float,
    max_clips: int = 5,
) -> list[AnalysisCandidate]:
    """Snap candidates to segment boundaries, enforce 30-60s duration, and remove overlaps."""
    if not candidates or not segments or max_clips <= 0:
        return []

    usable_segments = [
        seg for seg in segments if video_duration <= 0 or seg.start < video_duration
    ]
    if not usable_segments:
        return []

    start_points = sorted({seg.start for seg in usable_segments})
    end_points = sorted(
        {
            min(seg.end, video_duration) if video_duration > 0 else seg.end
            for seg in usable_segments
        }
    )

    kept: list[AnalysisCandidate] = []
    for cand in candidates:
        start = min(start_points, key=lambda s: (abs(s - cand.start_sec), s))
        end = min(end_points, key=lambda e: (abs(e - cand.end_sec), e))
        duration = end - start

        if duration <= 0 or duration < _MIN_RESCUABLE_SEC:
            continue

        if duration < _MIN_CLIP_SEC:
            for next_end in end_points:
                if next_end <= end:
                    continue
                if next_end - start > _MAX_CLIP_SEC:
                    break
                end = next_end
                if end - start >= _MIN_CLIP_SEC:
                    break

            if end - start < _MIN_CLIP_SEC:
                for prev_start in reversed(start_points):
                    if prev_start >= start:
                        continue
                    if end - prev_start > _MAX_CLIP_SEC:
                        break
                    start = prev_start
                    if end - start >= _MIN_CLIP_SEC:
                        break

            if end - start < _MIN_CLIP_SEC:
                continue
        elif duration > _MAX_CLIP_SEC:
            valid_ends = [e for e in end_points if start < e and e - start <= _MAX_CLIP_SEC]
            if not valid_ends:
                continue
            end = valid_ends[-1]
            if end - start < _MIN_CLIP_SEC:
                continue

        if any(start < existing.end_sec and end > existing.start_sec for existing in kept):
            continue

        kept.append(cand.model_copy(update={"start_sec": start, "end_sec": end}))
        if len(kept) >= max_clips:
            break

    return kept


def _build_prompt(
    segments: list[TranscriptSegment],
    video_title: str,
    video_duration: float,
) -> str:
    transcript_lines = "\n".join(
        f"[{seg.start:.2f}-{seg.end:.2f}] {seg.text}" for seg in segments
    )
    return (
        "Kamu adalah editor podcast profesional. Analisis transkrip berikut dan pilih hingga 5 "
        "momen klip vertikal paling menarik (hook kuat, insight utuh, cerita atau opini tajam).\n"
        f"Judul video: {video_title}\n"
        f"Durasi video (detik): {video_duration:.2f}\n\n"
        "Aturan wajib:\n"
        "- Setiap klip berdurasi 30 sampai 60 detik.\n"
        "- Gunakan start_sec dan end_sec sesuai timestamp detik pada transkrip.\n"
        "- Jangan tumpang tindih antar klip.\n"
        "- Tulis video_summary, title, summary, dan reason yang ringkas dalam bahasa transkrip.\n\n"
        f"Transkrip:\n{transcript_lines}"
    )


def _extract_status_code(exc: Exception) -> int | None:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    match = re.search(r"\b(429|503)\b", str(exc))
    return int(match.group(1)) if match else None


def analyze_transcript(
    segments: list[TranscriptSegment],
    video_title: str,
    video_duration: float,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    on_status: Callable[[str], None] | None = None,
    max_attempts: int = _MAX_GEMINI_ATTEMPTS,
    base_backoff_sec: float = _BASE_BACKOFF_SEC,
) -> AnalysisResult:
    """Analyze transcript with Gemini structured output and postprocess clip windows."""
    cleaned_key = (api_key or "").strip()
    if not cleaned_key:
        raise ValueError("GEMINI_API_KEY belum diatur di .env")

    if not segments:
        return AnalysisResult(video_summary="", clips=[])

    client = genai.Client(api_key=cleaned_key)
    prompt = _build_prompt(segments, video_title, video_duration)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=AnalysisResult,
        temperature=0.2,
    )
    attempts = max(1, max_attempts)
    response = None
    for attempt in range(1, attempts + 1):
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            break
        except Exception as exc:
            status_code = _extract_status_code(exc)
            if status_code not in _RETRYABLE_STATUS_CODES or attempt >= attempts:
                raise
            if on_status is not None:
                on_status(
                    f"Gemini sibuk ({status_code}), mencoba lagi ({attempt + 1}/{attempts})..."
                )
            time.sleep(base_backoff_sec * (2 ** (attempt - 1)))

    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, AnalysisResult):
        raw_result = parsed
    elif isinstance(parsed, dict):
        raw_result = AnalysisResult.model_validate(parsed)
    else:
        raw_text = (getattr(response, "text", None) or "").strip()
        if not raw_text:
            raise RuntimeError("Respons Gemini kosong.")
        raw_result = AnalysisResult.model_validate_json(raw_text)

    clips = postprocess_clips(
        raw_result.clips,
        segments,
        video_duration=video_duration,
    )
    return AnalysisResult(
        video_summary=raw_result.video_summary.strip(),
        clips=clips,
    )
