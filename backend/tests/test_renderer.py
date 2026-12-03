import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from app.models import WordToken
from app.services import renderer
from app.services.renderer import (
    build_ass_subtitles,
    escape_ass_text,
    group_words_into_lines,
    render_clip_mp4,
    shift_words_for_trim,
)


def _find_ffmpeg_bin() -> Path | None:
    found = shutil.which("ffmpeg")
    if found:
        return Path(found).parent
    winget_pkgs = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
    for candidate in winget_pkgs.glob("Gyan.FFmpeg*/ffmpeg-*/bin"):
        if (candidate / "ffmpeg.exe").exists() and (candidate / "ffprobe.exe").exists():
            return candidate
    return None


def test_shift_words_for_trim_filters_and_clamps_timestamps():
    words = [
        WordToken(text="sebelum", start=2.0, end=3.0),
        WordToken(text="masuk", start=7.5, end=8.5),
        WordToken(text="inti", start=8.6, end=9.2),
        WordToken(text="keluar", start=20.5, end=21.0),
    ]
    shifted = shift_words_for_trim(words, trim_start_sec=8.0, trim_end_sec=20.0)
    assert [(w.text, round(w.start, 2), round(w.end, 2)) for w in shifted] == [
        ("masuk", 0.0, 0.5),
        ("inti", 0.6, 1.2),
    ]


def test_group_words_into_lines_breaks_on_max_words_punctuation_and_pause():
    words = [
        WordToken(text="Satu", start=0.0, end=0.3),
        WordToken(text="dua", start=0.4, end=0.7),
        WordToken(text="tiga", start=0.8, end=1.1),
        WordToken(text="empat.", start=1.2, end=1.5),
        WordToken(text="Lima", start=1.6, end=1.9),
        WordToken(text="enam", start=2.6, end=2.9),
    ]
    lines = group_words_into_lines(words, max_words=3)
    assert [[w.text for w in line] for line in lines] == [
        ["Satu", "dua", "tiga"],
        ["empat."],
        ["Lima"],
        ["enam"],
    ]
    assert group_words_into_lines([]) == []


def test_build_ass_subtitles_escapes_special_chars_and_highlights_active_word():
    assert escape_ass_text("{halo}\\a\nb") == r"\{halo\}\a b"
    ass = build_ass_subtitles([
        WordToken(text="Jadi", start=0.0, end=0.5),
        WordToken(text="{gini}", start=0.5, end=1.0),
    ])
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
    assert "Dialogue:" in ass
    assert r"\{gini\}" in ass
    assert "\\c&H0000FFFF&" in ass

    empty_ass = build_ass_subtitles([])
    assert "PlayResX: 1080" in empty_ass
    assert "Dialogue:" not in empty_ass


def test_render_clip_mp4_uses_clip_cwd_and_relative_ass_filename(monkeypatch, tmp_path):
    calls = []
    raw = tmp_path / "raw.mp4"
    out = tmp_path / "final.mp4"
    ass = tmp_path / "subs.ass"
    raw.write_bytes(b"0")
    monkeypatch.setattr(renderer, "get_video_dimensions", lambda p: (1920, 1080))

    def fake_run(cmd, cwd=None, check=None, capture_output=None, text=None):
        calls.append((cmd, cwd))
        (Path(cwd) / cmd[-1]).write_bytes(b"rendered")

    monkeypatch.setattr(renderer.subprocess, "run", fake_run)
    render_clip_mp4(raw, out, ass, "blur_fit", 0.5, 1.0, 7.0, [WordToken(text="tes", start=1.2, end=1.8)])
    cmd, cwd = calls[0]
    assert Path(cwd) == tmp_path
    assert cmd[-1] == ".final.tmp.mp4"
    assert out.read_bytes() == b"rendered"
    assert not (tmp_path / ".final.tmp.mp4").exists()
    assert "-filter_complex" in cmd
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "ass='subs.ass'[vout]" in fc


def test_render_clip_mp4_handles_empty_words_without_ass_filter(monkeypatch, tmp_path):
    calls = []
    raw = tmp_path / "raw.mp4"
    out = tmp_path / "final.mp4"
    ass = tmp_path / "subs.ass"
    raw.write_bytes(b"0")
    monkeypatch.setattr(renderer, "get_video_dimensions", lambda p: (1920, 1080))

    def fake_run(cmd, cwd=None, check=None, capture_output=None, text=None):
        calls.append((cmd, cwd))
        (Path(cwd) / cmd[-1]).write_bytes(b"rendered")

    monkeypatch.setattr(renderer.subprocess, "run", fake_run)
    render_clip_mp4(raw, out, ass, "center", 0.5, 1.0, 7.0, [])
    cmd, _ = calls[0]
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "ass=" not in fc
    assert fc.endswith("[vout]")
    assert ass.exists()
    assert out.read_bytes() == b"rendered"


def test_render_clip_mp4_cleans_temp_file_on_ffmpeg_failure(monkeypatch, tmp_path):
    raw = tmp_path / "raw.mp4"
    out = tmp_path / "final.mp4"
    ass = tmp_path / "subs.ass"
    raw.write_bytes(b"0")
    out.write_bytes(b"existing-good")
    monkeypatch.setattr(renderer, "get_video_dimensions", lambda p: (1920, 1080))

    def failing_run(cmd, cwd=None, check=None, capture_output=None, text=None):
        (Path(cwd) / cmd[-1]).write_bytes(b"partial-corrupt")
        raise subprocess.CalledProcessError(1, cmd, stderr="boom")

    monkeypatch.setattr(renderer.subprocess, "run", failing_run)
    with pytest.raises(RuntimeError, match="boom"):
        render_clip_mp4(raw, out, ass, "center", 0.5, 1.0, 7.0, [])

    assert out.read_bytes() == b"existing-good"
    assert not (tmp_path / ".final.tmp.mp4").exists()


def test_render_clip_mp4_all_five_framing_modes_integration(monkeypatch, tmp_path):
    ffmpeg_bin = _find_ffmpeg_bin()
    assert ffmpeg_bin is not None, "ffmpeg/ffprobe must be installed for integration check"
    monkeypatch.setenv("PATH", f"{ffmpeg_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    raw = tmp_path / "raw.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(raw),
    ], check=True, capture_output=True)
    words = [WordToken(text="Halo", start=1.2, end=2.0), WordToken(text="semua", start=2.1, end=3.5)]
    for mode in ("auto", "left", "center", "right", "blur_fit"):
        out = tmp_path / f"final_{mode}.mp4"
        ass = tmp_path / f"subs_{mode}.ass"
        render_clip_mp4(raw, out, ass, mode, 0.35, 1.0, 5.0, words)
        assert out.exists() and out.stat().st_size > 1000
        probe = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_name",
            "-of", "json", str(out),
        ], text=True))
        video_stream = next(s for s in probe["streams"] if "width" in s)
        assert (video_stream["width"], video_stream["height"], video_stream["codec_name"]) == (1080, 1920, "h264")
