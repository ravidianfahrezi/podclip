import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import transcriber


def test_transcribe_audio_segments_uses_configured_model_and_reports_progress_eta(monkeypatch, tmp_path):
    captured = {}

    class FakeModel:
        def __init__(self, model_name, device="cpu", compute_type="int8"):
            captured["model_name"] = model_name
            captured["compute_type"] = compute_type

        def transcribe(self, path, word_timestamps=False, vad_filter=True):
            segs = [
                SimpleNamespace(text=" halo ", start=0.0, end=50.0, words=[]),
                SimpleNamespace(text=" dunia ", start=50.0, end=100.0, words=[]),
            ]
            return iter(segs), SimpleNamespace(duration=100.0)

    monkeypatch.setattr(transcriber, "_create_whisper_model", FakeModel)
    updates = []
    audio = tmp_path / "audio.m4a"
    audio.write_bytes(b"0")
    result = transcriber.transcribe_audio_segments(
        audio,
        duration_sec=100.0,
        model_name="base",
        compute_type="int8",
        on_progress=lambda pct, eta: updates.append((pct, eta)),
    )
    assert captured == {"model_name": "base", "compute_type": "int8"}
    assert len(result) == 2
    assert [(s.text, s.start, s.end) for s in result] == [("halo", 0.0, 50.0), ("dunia", 50.0, 100.0)]
    assert updates[0][0] == 50.0
    assert updates[0][1] is not None and updates[0][1] >= 0.0
    assert updates[-1][0] == 100.0
    assert updates[-1][1] == 0.0


def test_transcribe_clip_words_returns_normalized_tokens(monkeypatch, tmp_path):
    created_wavs: list[Path] = []

    class FakeModel:
        def __init__(self, model_name, device="cpu", compute_type="int8"):
            assert model_name == "small"

        def transcribe(self, path, word_timestamps=True, vad_filter=True):
            assert Path(path).is_file()
            seg = SimpleNamespace(
                text="Halo dunia",
                start=0.0,
                end=1.2,
                words=[
                    SimpleNamespace(word=" Halo", start=-0.05, end=0.45),
                    SimpleNamespace(word="   ", start=0.46, end=0.49),
                    SimpleNamespace(word=" dunia ", start=0.5, end=1.1),
                    SimpleNamespace(word="akhir", start=1.2, end=1.1),
                ],
            )
            return iter([seg]), SimpleNamespace(duration=1.2)

    def fake_extract(src, dst):
        dst.write_bytes(b"wav")
        created_wavs.append(dst)
        return dst

    monkeypatch.setattr(transcriber, "_create_whisper_model", FakeModel)
    monkeypatch.setattr(transcriber, "extract_wav_16k", fake_extract)
    clip = tmp_path / "raw.mp4"
    clip.write_bytes(b"mp4")
    words = transcriber.transcribe_clip_words(clip, model_name="small", compute_type="int8")
    assert [(w.text, w.start, w.end) for w in words] == [
        ("Halo", 0.0, 0.45),
        ("dunia", 0.5, 1.1),
        ("akhir", 1.2, 1.2),
    ]
    assert len(created_wavs) == 1
    assert not created_wavs[0].exists()


def test_get_audio_duration_sec_uses_ffprobe_and_falls_back_to_stream(monkeypatch, tmp_path):
    seen_cmds: list[list[str]] = []
    responses = [
        {"format": {"duration": "123.45"}, "streams": []},
        {"format": {"duration": "N/A"}, "streams": [{"duration": "45.5"}]},
        {"format": {}, "streams": []},
    ]

    def fake_run(cmd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace"):
        seen_cmds.append(cmd)
        payload = responses.pop(0)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(transcriber.subprocess, "run", fake_run)
    media = tmp_path / "audio.webm"
    media.write_bytes(b"data")

    assert transcriber.get_audio_duration_sec(media) == 123.45
    assert seen_cmds[0][0] == "ffprobe"
    assert transcriber.get_audio_duration_sec(media) == 45.5
    with pytest.raises(RuntimeError):
        transcriber.get_audio_duration_sec(media)


def test_extract_wav_16k_runs_ffmpeg_mono_16k(monkeypatch, tmp_path):
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, capture_output=True, text=True, check=False, encoding="utf-8", errors="replace"):
        seen_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"RIFF")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(transcriber.subprocess, "run", fake_run)
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"mp4")
    dst = tmp_path / "nested" / "out.wav"

    result = transcriber.extract_wav_16k(src, dst)
    assert result == dst
    assert dst.is_file()
    cmd = seen_cmds[0]
    assert cmd[0] == "ffmpeg"
    assert "-ac" in cmd and cmd[cmd.index("-ac") + 1] == "1"
    assert "-ar" in cmd and cmd[cmd.index("-ar") + 1] == "16000"


def test_whisper_model_cache_reuses_per_model_and_compute_type(monkeypatch, tmp_path):
    transcriber._MODEL_CACHE.clear()
    init_calls: list[tuple[str, str, str]] = []

    class FakeModel:
        def __init__(self, model_name, device="cpu", compute_type="int8"):
            init_calls.append((model_name, device, compute_type))

        def transcribe(self, path, word_timestamps=False, vad_filter=True):
            return iter([]), SimpleNamespace(duration=10.0)

    monkeypatch.setattr(transcriber, "_create_whisper_model", FakeModel)
    audio = tmp_path / "a.m4a"
    audio.write_bytes(b"0")

    transcriber.transcribe_audio_segments(audio, duration_sec=10.0, model_name="base", compute_type="int8")
    transcriber.transcribe_audio_segments(audio, duration_sec=10.0, model_name="base", compute_type="int8")
    transcriber.transcribe_audio_segments(audio, duration_sec=10.0, model_name="small", compute_type="int8")

    assert init_calls == [
        ("base", "cpu", "int8"),
        ("small", "cpu", "int8"),
    ]
