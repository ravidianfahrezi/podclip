import json
import os
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pytest

from app.services import framing
from app.services.framing import (
    build_ffmpeg_filter_complex,
    compute_framing_decision,
    detect_clip_framing,
    get_video_dimensions,
)


def test_framing_decision_zero_one_and_two_wide_faces():
    assert compute_framing_decision([[], []], 1920, 1080) == ("center", 0.5)
    mode1, x1 = compute_framing_decision(
        [[(0.25, 0.4, 0.1, 0.2)], [(0.26, 0.4, 0.1, 0.2)]], 1920, 1080
    )
    assert mode1 == "auto"
    assert abs(x1 - 0.255) < 0.01
    mode2, _ = compute_framing_decision(
        [[(0.20, 0.4, 0.1, 0.2), (0.80, 0.4, 0.1, 0.2)]], 1920, 1080
    )
    assert mode2 == "blur_fit"


def test_framing_clamps_extreme_edge_and_builds_valid_filter_complex():
    mode, x = compute_framing_decision([[(0.05, 0.4, 0.08, 0.15)]], 1920, 1080)
    assert mode == "auto"
    assert x >= 0.158

    for m in ("auto", "left", "center", "right"):
        fc = build_ffmpeg_filter_complex(m, x, 1920, 1080, ass_filename="subs.ass")
        assert fc.startswith("[0:v]crop=")
        assert "ass='subs.ass'[vout]" in fc

    blur_fc = build_ffmpeg_filter_complex("blur_fit", 0.5, 1920, 1080, ass_filename="subs.ass")
    assert "[0:v]split=2[bg_src][fg_src];" in blur_fc
    assert "boxblur=20:5[bg]" in blur_fc
    assert "[bg][fg]overlay=(W-w)/2:(H-h)/2,ass='subs.ass'[vout]" in blur_fc


def test_build_ffmpeg_filter_complex_handles_narrow_portrait_and_no_ass():
    for m in ("auto", "left", "center", "right"):
        fc = build_ffmpeg_filter_complex(m, 0.5, 500, 1200, ass_filename=None)
        assert fc.startswith("[0:v]")
        assert "crop=" not in fc
        assert "scale=1080:1920:force_original_aspect_ratio=decrease" in fc
        assert "pad=1080:1920:(ow-iw)/2:(oh-ih)/2" in fc
        assert fc.endswith("[vout]")

    blur_narrow = build_ffmpeg_filter_complex("blur_fit", 0.5, 500, 1200, ass_filename=None)
    assert "[0:v]split=2[bg_src][fg_src];" in blur_narrow
    assert "[fg_src]scale=-2:1920[fg];" in blur_narrow
    assert blur_narrow.endswith("overlay=(W-w)/2:(H-h)/2[vout]")


def test_get_video_dimensions_parses_ffprobe_and_falls_back(monkeypatch, tmp_path):
    video = tmp_path / "clip.mp4"

    def fake_ok(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args[0],
            returncode=0,
            stdout=json.dumps({"streams": [{"width": 1280, "height": 720}]}),
            stderr="",
        )

    monkeypatch.setattr(framing.subprocess, "run", fake_ok)
    assert get_video_dimensions(video) == (1280, 720)

    def fake_fail(*args, **kwargs):
        raise FileNotFoundError("ffprobe not found")

    monkeypatch.setattr(framing.subprocess, "run", fake_fail)
    assert get_video_dimensions(video) == (1920, 1080)

    def fake_bad_json(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="not-json", stderr="")

    monkeypatch.setattr(framing.subprocess, "run", fake_bad_json)
    assert get_video_dimensions(video) == (1920, 1080)


def test_detect_clip_framing_samples_trim_window_and_falls_back_cleanly(monkeypatch, tmp_path):
    # Missing/unreadable file falls back cleanly without raising
    assert detect_clip_framing(tmp_path / "missing.mp4", 1.0, 5.0) == ("center", 0.5)

    released = []
    seek_positions_ms = []

    class FakeCapture:
        def __init__(self, _path: str):
            pass

        def isOpened(self) -> bool:
            return True

        def get(self, prop_id: int) -> float:
            if prop_id == framing.cv2.CAP_PROP_FRAME_WIDTH:
                return 1920.0
            if prop_id == framing.cv2.CAP_PROP_FRAME_HEIGHT:
                return 1080.0
            if prop_id == framing.cv2.CAP_PROP_FPS:
                return 30.0
            if prop_id == framing.cv2.CAP_PROP_FRAME_COUNT:
                return 600.0
            return 0.0

        def set(self, prop_id: int, value: float) -> bool:
            if prop_id == framing.cv2.CAP_PROP_POS_MSEC:
                seek_positions_ms.append(value)
            return True

        def read(self):
            return True, np.zeros((1080, 1920, 3), dtype=np.uint8)

        def release(self) -> None:
            released.append(True)

    class FakeCascade:
        def __init__(self, _path: str):
            pass

        def empty(self) -> bool:
            return False

        def detectMultiScale(self, gray, scaleFactor=1.1, minNeighbors=5, minSize=(30, 30)):
            h, w = gray.shape[:2]
            # Single face centered at 75% width
            face_w = int(w * 0.1)
            face_h = int(h * 0.2)
            face_x = int(w * 0.75 - face_w / 2)
            face_y = int(h * 0.4 - face_h / 2)
            return np.array([[face_x, face_y, face_w, face_h]])

    monkeypatch.setattr(framing.cv2, "VideoCapture", FakeCapture)
    monkeypatch.setattr(framing.cv2, "CascadeClassifier", FakeCascade, raising=False)

    decision = detect_clip_framing(tmp_path / "raw.mp4", trim_start_sec=2.0, trim_end_sec=10.0, sample_count=8)
    assert released == [True]
    assert len(seek_positions_ms) == 8
    assert all(2000.0 <= ms <= 10000.0 for ms in seek_positions_ms)
    assert decision.suggested_mode == "auto"
    assert abs(decision.auto_crop_x - 0.75) < 0.02


def _find_ffmpeg_bin() -> Path | None:
    found = shutil.which("ffmpeg")
    if found:
        return Path(found).parent
    winget_pkgs = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
    for candidate in winget_pkgs.glob("Gyan.FFmpeg*/ffmpeg-*/bin"):
        if (candidate / "ffmpeg.exe").exists() and (candidate / "ffprobe.exe").exists():
            return candidate
    return None


def test_build_ffmpeg_filter_complex_executes_cleanly_on_narrow_portrait_video(monkeypatch, tmp_path):
    ffmpeg_bin = _find_ffmpeg_bin()
    assert ffmpeg_bin is not None, "ffmpeg/ffprobe must be installed for integration check"
    monkeypatch.setenv("PATH", f"{ffmpeg_bin}{os.pathsep}{os.environ.get('PATH', '')}")
    narrow = tmp_path / "narrow.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=500x1200:rate=15:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(narrow),
        ],
        check=True,
        capture_output=True,
    )
    assert get_video_dimensions(narrow) == (500, 1200)
    for mode in ("center", "blur_fit"):
        out = tmp_path / f"out_{mode}.mp4"
        fc = build_ffmpeg_filter_complex(mode, 0.5, 500, 1200, ass_filename=None)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(narrow),
                "-filter_complex", fc, "-map", "[vout]",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out),
            ],
            check=True,
            capture_output=True,
        )
        assert get_video_dimensions(out) == (1080, 1920)


def test_opencv_haar_cascade_available_and_runs_on_synthetic_mp4(monkeypatch, tmp_path):
    assert hasattr(framing.cv2, "CascadeClassifier")
    cascade_xml = Path(framing.cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
    assert cascade_xml.exists()

    ffmpeg_bin = _find_ffmpeg_bin()
    assert ffmpeg_bin is not None, "ffmpeg/ffprobe must be installed for integration check"
    monkeypatch.setenv("PATH", f"{ffmpeg_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    clip = tmp_path / "synthetic.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:size=640x360:rate=15:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
        capture_output=True,
    )
    decision = detect_clip_framing(clip, trim_start_sec=0.2, trim_end_sec=1.8, sample_count=8)
    assert decision == ("center", 0.5)
