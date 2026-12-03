from __future__ import annotations

import os
from pathlib import Path
import subprocess

from app.models import FramingMode, WordToken
from app.services.framing import build_ffmpeg_filter_complex, get_video_dimensions

_PAUSE_BREAK_SEC = 0.6
_SENTENCE_ENDINGS = (".", "!", "?")
_ACTIVE_COLOR = r"\c&H0000FFFF&"
_INACTIVE_COLOR = r"\c&H00FFFFFF&"

_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CapCut,Arial,72,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,60,60,280,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""


def _to_centiseconds(seconds: float) -> int:
    return max(0, round(float(seconds) * 100))


def _format_centiseconds(total_cs: int) -> str:
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minutes = total_min % 60
    hours = total_min // 60
    return f"{hours}:{minutes:02d}:{sec:02d}.{cs:02d}"


def group_words_into_lines(words: list[WordToken], max_words: int = 3) -> list[list[WordToken]]:
    """Group words into CapCut lines (max_words, sentence-ending punctuation, or pause > 0.6s)."""
    if not words:
        return []

    limit = max(1, max_words)
    lines: list[list[WordToken]] = []
    current: list[WordToken] = []

    for word in words:
        if current:
            prev = current[-1]
            pause = float(word.start) - float(prev.end)
            if (
                len(current) >= limit
                or pause > _PAUSE_BREAK_SEC
                or prev.text.strip().endswith(_SENTENCE_ENDINGS)
            ):
                lines.append(current)
                current = []
        current.append(word)

    if current:
        lines.append(current)
    return lines


def shift_words_for_trim(
    words: list[WordToken],
    trim_start_sec: float,
    trim_end_sec: float,
) -> list[WordToken]:
    """Keep words overlapping [trim_start_sec, trim_end_sec], clamp, and shift to 0-based."""
    if trim_end_sec <= trim_start_sec:
        return []

    shifted: list[WordToken] = []
    for word in words:
        start = max(trim_start_sec, float(word.start))
        end = min(trim_end_sec, float(word.end))
        if end <= start:
            continue
        shifted.append(
            WordToken(
                text=word.text,
                start=round(start - trim_start_sec, 6),
                end=round(end - trim_start_sec, 6),
            )
        )
    return shifted


def escape_ass_text(text: str) -> str:
    """Escape ASS override braces and collapse line breaks to spaces."""
    cleaned = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return cleaned.replace("{", r"\{").replace("}", r"\}")


def build_ass_subtitles(words: list[WordToken]) -> str:
    """Build a 1080x1920 CapCut-style .ass document highlighting the active word."""
    events: list[str] = []
    prev_end_cs = 0

    for line in group_words_into_lines(words, max_words=3):
        for idx, word in enumerate(line):
            start_cs = max(prev_end_cs, _to_centiseconds(word.start))
            raw_end = line[idx + 1].start if idx + 1 < len(line) else word.end
            end_cs = _to_centiseconds(raw_end)
            if end_cs <= start_cs:
                continue
            prev_end_cs = end_cs

            parts = [
                f"{{{_ACTIVE_COLOR if j == idx else _INACTIVE_COLOR}}}{escape_ass_text(token.text)}"
                for j, token in enumerate(line)
            ]
            events.append(
                f"Dialogue: 0,{_format_centiseconds(start_cs)},{_format_centiseconds(end_cs)},CapCut,,0,0,0,,{' '.join(parts)}"
            )

    if not events:
        return f"{_ASS_HEADER}\n"
    return f"{_ASS_HEADER}\n" + "\n".join(events) + "\n"


def render_clip_mp4(
    raw_mp4: Path,
    output_mp4: Path,
    ass_path: Path,
    framing_mode: FramingMode,
    auto_crop_x: float,
    trim_start_sec: float,
    trim_end_sec: float,
    words: list[WordToken],
) -> Path:
    """Trim, reframe to 1080x1920, and burn .ass subtitles using cwd=output_mp4.parent."""
    if trim_end_sec <= trim_start_sec:
        raise ValueError("trim_end_sec must be greater than trim_start_sec")

    clip_dir = output_mp4.parent
    clip_dir.mkdir(parents=True, exist_ok=True)
    ass_path.parent.mkdir(parents=True, exist_ok=True)

    shifted_words = shift_words_for_trim(words, trim_start_sec, trim_end_sec)
    ass_path.write_text(build_ass_subtitles(shifted_words), encoding="utf-8")

    source_width, source_height = get_video_dimensions(raw_mp4)
    ass_rel = ass_path.name if ass_path.parent == clip_dir else os.path.relpath(ass_path, clip_dir)
    ass_filename = ass_rel if shifted_words else None
    filter_complex = build_ffmpeg_filter_complex(
        framing_mode,
        auto_crop_x,
        source_width,
        source_height,
        ass_filename=ass_filename,
    )

    input_arg = raw_mp4.name if raw_mp4.parent == clip_dir else str(raw_mp4)
    tmp_mp4 = output_mp4.with_name(f".{output_mp4.stem}.tmp.mp4")
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(trim_start_sec),
        "-to",
        str(trim_end_sec),
        "-i",
        input_arg,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        tmp_mp4.name,
    ]

    try:
        subprocess.run(cmd, cwd=clip_dir, check=True, capture_output=True, text=True)
        os.replace(tmp_mp4, output_mp4)
    except FileNotFoundError as exc:
        raise RuntimeError("FFmpeg gagal dijalankan: 'ffmpeg' tidak ditemukan di PATH.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(f"FFmpeg gagal merender klip: {detail or exc}") from exc
    finally:
        tmp_mp4.unlink(missing_ok=True)

    return output_mp4
