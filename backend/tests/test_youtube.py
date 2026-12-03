import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from youtube_transcript_api._errors import NoTranscriptFound, TranscriptsDisabled

from app.models import TranscriptSegment, VideoMeta
from app.services import youtube as yt_mod
from app.services.youtube import (
    InvalidYouTubeURLError,
    compute_buffer_window,
    download_audio_only,
    download_section,
    extract_video_id,
    fetch_metadata,
    fetch_transcript,
)


def test_extract_video_id_variants_and_rejection():
    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12s") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/live/dQw4w9WgXcQ?feature=share") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://m.youtube.com/embed/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    with pytest.raises(InvalidYouTubeURLError):
        extract_video_id("https://vimeo.com/123456")
    with pytest.raises(InvalidYouTubeURLError):
        extract_video_id("https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ")
    with pytest.raises(InvalidYouTubeURLError):
        extract_video_id("   ")


def test_compute_buffer_window_clamps_boundaries():
    assert compute_buffer_window(3.0, 40.0, 100.0, 8.0) == (0.0, 48.0, 3.0, 40.0)
    assert compute_buffer_window(65.0, 97.0, 100.0, 8.0) == (57.0, 100.0, 8.0, 40.0)
    with pytest.raises(ValueError):
        compute_buffer_window(10.0, 5.0, 100.0, 8.0)


def test_fetch_transcript_returns_empty_when_no_captions(monkeypatch):
    class FakeApi:
        def list(self, video_id):
            raise TranscriptsDisabled(video_id)

    monkeypatch.setattr(yt_mod, "_get_transcript_api", lambda: FakeApi())
    assert fetch_transcript("dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ") == []


def test_fetch_transcript_prefers_manual_then_generated(monkeypatch):
    calls: list[tuple[str, list[str]]] = []

    class FakeTranscript:
        def __init__(self, snippets):
            self._snippets = snippets

        def fetch(self):
            return self._snippets

    class FakeTranscriptList:
        def __init__(self, manual_available: bool):
            self.manual_available = manual_available

        def find_manually_created_transcript(self, langs):
            calls.append(("manual", list(langs)))
            if self.manual_available:
                return FakeTranscript([SimpleNamespace(text="  Halo\n dunia  ", start=1.25, duration=2.5)])
            raise NoTranscriptFound("dQw4w9WgXcQ", langs, self)

        def find_generated_transcript(self, langs):
            calls.append(("generated", list(langs)))
            return FakeTranscript([SimpleNamespace(text="auto text", start=-0.2, duration=1.5)])

    monkeypatch.setattr(yt_mod, "_get_transcript_api", lambda: SimpleNamespace(list=lambda vid: FakeTranscriptList(True)))
    segs = fetch_transcript("dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ")
    assert segs == [TranscriptSegment(text="Halo dunia", start=1.25, end=3.75)]
    assert calls[0][0] == "manual"
    assert calls[0][1][:2] == ["id", "en"] or ("id" in calls[0][1] and "en" in calls[0][1])

    calls.clear()
    monkeypatch.setattr(yt_mod, "_get_transcript_api", lambda: SimpleNamespace(list=lambda vid: FakeTranscriptList(False)))
    segs_gen = fetch_transcript("dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ")
    assert segs_gen == [TranscriptSegment(text="auto text", start=0.0, end=1.5)]
    assert [c[0] for c in calls] == ["manual", "generated"]


def test_fetch_metadata_passes_js_runtimes_node(monkeypatch):
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace", timeout=None):
        seen_cmds.append((cmd, timeout))
        payload = {"title": "Podcast Ep 1", "duration": 1234.5, "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(yt_mod.shutil, "which", lambda name: "C:/Program Files/nodejs/node.exe" if name == "node" else None)
    monkeypatch.setattr(yt_mod.subprocess, "run", fake_run)

    meta = fetch_metadata("https://youtu.be/dQw4w9WgXcQ")
    assert meta == VideoMeta(
        title="Podcast Ep 1",
        duration_sec=1234.5,
        thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
    )
    cmd0, timeout0 = seen_cmds[0]
    assert timeout0 == 120
    assert "--js-runtimes" in cmd0
    assert cmd0[cmd0.index("--js-runtimes") + 1] == "node"
    assert "--remote-components" in cmd0
    assert cmd0[cmd0.index("--remote-components") + 1] == "ejs:github"
    assert "--dump-single-json" in cmd0
    assert "--skip-download" in cmd0

    seen_cmds.clear()
    monkeypatch.setattr(yt_mod.shutil, "which", lambda name: None)
    fetch_metadata("https://youtu.be/dQw4w9WgXcQ")
    assert "--js-runtimes" not in seen_cmds[0][0]
    assert "--remote-components" not in seen_cmds[0][0]


def test_download_audio_only_runs_yt_dlp_ba(monkeypatch, tmp_path):
    seen_cmds: list[tuple[list[str], float | None]] = []

    def fake_run(cmd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace", timeout=None):
        seen_cmds.append((cmd, timeout))
        audio_file = tmp_path / "audio.webm"
        audio_file.write_bytes(b"opus")
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{audio_file}\n", stderr="")

    monkeypatch.setattr(yt_mod.shutil, "which", lambda name: "node" if name == "node" else None)
    monkeypatch.setattr(yt_mod.subprocess, "run", fake_run)

    result = download_audio_only("https://youtu.be/dQw4w9WgXcQ", tmp_path)
    assert result == tmp_path / "audio.webm"
    assert result.exists()
    cmd, timeout = seen_cmds[0]
    assert timeout == 900
    assert "-f" in cmd and cmd[cmd.index("-f") + 1] == "ba"
    assert "--js-runtimes" in cmd


def test_download_section_transcodes_non_h264_and_keeps_h264(monkeypatch, tmp_path):
    cmds: list[list[str]] = []
    probe_state = {"video": "vp9", "audio": "opus", "ext": "webm"}

    def fake_run(cmd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace", timeout=None):
        cmds.append(cmd)
        if cmd[0] == "yt-dlp":
            dl_path = tmp_path / f".raw.dl.{probe_state['ext']}"
            dl_path.write_bytes(b"dlbytes")
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{dl_path}\n", stderr="")
        if cmd[0] == "ffprobe":
            probe = {
                "streams": [
                    {"codec_type": "video", "codec_name": probe_state["video"]},
                    {"codec_type": "audio", "codec_name": probe_state["audio"]},
                ]
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(probe), stderr="")
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"h264mp4")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(yt_mod.shutil, "which", lambda name: "node" if name == "node" else None)
    monkeypatch.setattr(yt_mod.subprocess, "run", fake_run)

    out = tmp_path / "raw.mp4"
    res = download_section("https://youtu.be/dQw4w9WgXcQ", 12.0, 48.0, out)
    assert res == out
    assert out.read_bytes() == b"h264mp4"
    yt_cmd = cmds[0]
    assert "--download-sections" in yt_cmd
    assert yt_cmd[yt_cmd.index("--download-sections") + 1] == "*12.000-48.000"
    assert "--force-keyframes-at-cuts" in yt_cmd
    assert any(c[0] == "ffmpeg" and "libx264" in c for c in cmds)
    assert not (tmp_path / ".raw.dl.webm").exists()

    # H.264/AAC MP4 is moved into place without spawning ffmpeg
    cmds.clear()
    probe_state.update({"video": "h264", "audio": "aac", "ext": "mp4"})
    out2 = tmp_path / "raw2.mp4"
    download_section("https://youtu.be/dQw4w9WgXcQ", 0.0, 20.0, out2)
    assert out2.read_bytes() == b"dlbytes"
    assert not any(c[0] == "ffmpeg" for c in cmds)


def test_run_cmd_converts_timeout_expired_to_runtime_error(monkeypatch):
    def timed_out_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 120))

    monkeypatch.setattr(yt_mod.subprocess, "run", timed_out_run)
    with pytest.raises(RuntimeError, match="melebihi batas waktu"):
        yt_mod._run_cmd(["yt-dlp", "--version"], "Gagal menjalankan yt-dlp", timeout=12)
