import json
from types import SimpleNamespace

import pytest

from app.models import TranscriptSegment
from app.services import analyzer
from app.services.analyzer import AnalysisCandidate, AnalysisResult, analyze_transcript, postprocess_clips


def _segs():
    return [TranscriptSegment(text=f"Kalimat {i}.", start=float(i * 10), end=float((i + 1) * 10)) for i in range(20)]


def test_postprocess_snaps_extends_contracts_and_drops_overlap_and_tie_at_165():
    segs = _segs()
    raw = [
        AnalysisCandidate(title="Hook 1", summary="S1", reason="R1", start_sec=13.0, end_sec=57.0),       # snaps 10..60 (50s)
        AnalysisCandidate(title="Overlap", summary="S2", reason="R2", start_sec=42.0, end_sec=88.0),      # snaps 40..90, overlaps 10..60 -> dropped
        AnalysisCandidate(title="MicroDrop", summary="S3", reason="R3", start_sec=72.0, end_sec=82.0),    # snaps 70..80 (10s < 20s) -> dropped
        AnalysisCandidate(title="TieHook", summary="S4", reason="R4", start_sec=98.0, end_sec=165.0),     # 165 equidistant 160 vs 170 -> ties to 160 -> 100..160 (60s)
        AnalysisCandidate(title="ExtendOk", summary="S5", reason="R5", start_sec=171.0, end_sec=191.0),   # snaps 170..190 (20s -> extends to 170..200 = 30s)
    ]
    out = postprocess_clips(raw, segs, video_duration=200.0)
    assert [(c.title, c.start_sec, c.end_sec) for c in out] == [
        ("Hook 1", 10.0, 60.0),
        ("TieHook", 100.0, 160.0),
        ("ExtendOk", 170.0, 200.0),
    ]
    for c in out:
        assert 30.0 <= (c.end_sec - c.start_sec) <= 60.0


def test_postprocess_contracts_overlong_and_drops_unextendable_short():
    segs = _segs()
    raw = [
        AnalysisCandidate(title="Overlong", summary="S1", reason="R1", start_sec=0.0, end_sec=90.0),  # contracts -> 0..60
    ]
    out = postprocess_clips(raw, segs, video_duration=200.0)
    assert [(c.title, c.start_sec, c.end_sec) for c in out] == [("Overlong", 0.0, 60.0)]

    short_segs = [TranscriptSegment(text="Pendek", start=0.0, end=24.0)]
    assert postprocess_clips(
        [AnalysisCandidate(title="CantExtend", summary="S", reason="R", start_sec=0.0, end_sec=24.0)],
        short_segs, video_duration=24.0,
    ) == []


def test_postprocess_extends_backward_when_forward_blocked_and_enforces_max_clips():
    segs = [
        TranscriptSegment(text="A", start=0.0, end=10.0),
        TranscriptSegment(text="B", start=10.0, end=25.0),
        TranscriptSegment(text="C", start=25.0, end=45.0),
    ]
    out = postprocess_clips(
        [AnalysisCandidate(title="Tail", summary="S", reason="R", start_sec=25.0, end_sec=45.0)],
        segs,
        video_duration=45.0,
    )
    assert [(c.start_sec, c.end_sec) for c in out] == [(10.0, 45.0)]

    # Overlong contraction resulting in < 30s must be dropped
    uneven = [
        TranscriptSegment(text="Short", start=0.0, end=15.0),
        TranscriptSegment(text="Huge", start=15.0, end=80.0),
    ]
    assert postprocess_clips(
        [AnalysisCandidate(title="DropMe", summary="S", reason="R", start_sec=0.0, end_sec=80.0)],
        uneven,
        video_duration=80.0,
    ) == []

    # Respects max_clips and allows touching boundaries (0..30, 30..60)
    many = [
        AnalysisCandidate(title=f"C{i}", summary="S", reason="R", start_sec=float(i * 30), end_sec=float((i + 1) * 30))
        for i in range(6)
    ]
    limited = postprocess_clips(many, _segs(), video_duration=200.0, max_clips=3)
    assert [c.title for c in limited] == ["C0", "C1", "C2"]


def test_analyze_transcript_requires_api_key():
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        analyze_transcript(_segs(), "Podcast", 200.0, api_key="", model="gemini-2.5-flash")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        analyze_transcript(_segs(), "Podcast", 200.0, api_key="   ", model="gemini-2.5-flash")


def test_analyze_transcript_calls_gemini_and_postprocesses_response(monkeypatch):
    calls = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "contents": contents, "config": config})
            payload = {
                "video_summary": "Ringkasan podcast.",
                "clips": [
                    {
                        "title": "Hook Utama",
                        "summary": "Ringkas 1",
                        "reason": "Menarik",
                        "start_sec": 12.0,
                        "end_sec": 58.0,
                    },
                    {
                        "title": "Overlap Drop",
                        "summary": "Ringkas 2",
                        "reason": "Tumpang tindih",
                        "start_sec": 30.0,
                        "end_sec": 70.0,
                    },
                    {
                        "title": "Hook Kedua",
                        "summary": "Ringkas 3",
                        "reason": "Insight bagus",
                        "start_sec": 102.0,
                        "end_sec": 139.0,
                    },
                ],
            }
            return SimpleNamespace(parsed=None, text=json.dumps(payload))

    class FakeClient:
        def __init__(self, *, api_key):
            self.api_key = api_key
            self.models = FakeModels()
            calls.append({"api_key": api_key})

    monkeypatch.setattr(analyzer.genai, "Client", FakeClient)

    result = analyze_transcript(
        _segs(),
        video_title="Podcast Bisnis",
        video_duration=200.0,
        api_key=" test-key-123 ",
        model="gemini-2.5-flash",
    )

    assert calls[0] == {"api_key": "test-key-123"}
    assert calls[1]["model"] == "gemini-2.5-flash"
    assert calls[1]["config"].response_mime_type == "application/json"
    assert calls[1]["config"].response_schema is AnalysisResult
    assert "Podcast Bisnis" in calls[1]["contents"]
    assert result.video_summary == "Ringkasan podcast."
    assert [(c.title, c.start_sec, c.end_sec) for c in result.clips] == [
        ("Hook Utama", 10.0, 60.0),
        ("Hook Kedua", 100.0, 140.0),
    ]


@pytest.mark.parametrize("use_dict", [False, True])
def test_analyze_transcript_accepts_parsed_analysis_result_or_dict(monkeypatch, use_dict):
    payload = {
        "video_summary": "  Ringkasan parsed.  ",
        "clips": [
            {
                "title": "Clip Parsed",
                "summary": "S",
                "reason": "R",
                "start_sec": 11.0,
                "end_sec": 49.0,
            }
        ],
    }
    parsed_value = payload if use_dict else AnalysisResult.model_validate(payload)

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(parsed=parsed_value, text="")

    class FakeClient:
        def __init__(self, *, api_key):
            self.models = FakeModels()

    monkeypatch.setattr(analyzer.genai, "Client", FakeClient)
    result = analyze_transcript(
        _segs(),
        video_title="Parsed Test",
        video_duration=200.0,
        api_key="test-key",
        model="gemini-2.5-flash",
    )
    assert result.video_summary == "Ringkasan parsed."
    assert [(c.title, c.start_sec, c.end_sec) for c in result.clips] == [("Clip Parsed", 10.0, 50.0)]


def test_analyze_transcript_retries_503_and_429_with_exponential_backoff_and_status(monkeypatch):
    from google.genai.errors import ClientError, ServerError

    payload = {
        "video_summary": "Ringkasan retry.",
        "clips": [
            {
                "title": "Hook Retry",
                "summary": "S",
                "reason": "R",
                "start_sec": 10.0,
                "end_sec": 50.0,
            }
        ],
    }
    calls = {"count": 0}
    sleeps = []
    statuses = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls["count"] += 1
            if calls["count"] == 1:
                raise ServerError(503, {"error": {"code": 503, "message": "high demand"}}, None)
            if calls["count"] == 2:
                raise ClientError(429, {"error": {"code": 429, "message": "rate limit"}}, None)
            return SimpleNamespace(parsed=None, text=json.dumps(payload))

    class FakeClient:
        def __init__(self, *, api_key):
            self.models = FakeModels()

    monkeypatch.setattr(analyzer.genai, "Client", FakeClient)
    monkeypatch.setattr(analyzer.time, "sleep", lambda sec: sleeps.append(sec))

    result = analyze_transcript(
        _segs(),
        video_title="Retry Test",
        video_duration=200.0,
        api_key="test-key",
        model="gemini-3.5-flash-lite",
        on_status=statuses.append,
    )
    assert calls["count"] == 3
    assert sleeps == [2.0, 4.0]
    assert len(statuses) == 2
    assert "Gemini sibuk" in statuses[0] and "2/3" in statuses[0]
    assert "Gemini sibuk" in statuses[1] and "3/3" in statuses[1]
    assert result.video_summary == "Ringkasan retry."


def test_analyze_transcript_raises_after_3_failed_retryable_attempts(monkeypatch):
    from google.genai.errors import ServerError

    calls = {"count": 0}
    sleeps = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls["count"] += 1
            raise ServerError(503, {"error": {"code": 503, "message": "unavailable"}}, None)

    class FakeClient:
        def __init__(self, *, api_key):
            self.models = FakeModels()

    monkeypatch.setattr(analyzer.genai, "Client", FakeClient)
    monkeypatch.setattr(analyzer.time, "sleep", lambda sec: sleeps.append(sec))

    with pytest.raises(ServerError):
        analyze_transcript(
            _segs(),
            video_title="Fail Retry",
            video_duration=200.0,
            api_key="test-key",
            model="gemini-3.5-flash-lite",
        )
    assert calls["count"] == 3
    assert sleeps == [2.0, 4.0]


def test_analyze_transcript_does_not_retry_non_retryable_error(monkeypatch):
    from google.genai.errors import ClientError

    calls = {"count": 0}
    sleeps = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            calls["count"] += 1
            raise ClientError(404, {"error": {"code": 404, "message": "not found"}}, None)

    class FakeClient:
        def __init__(self, *, api_key):
            self.models = FakeModels()

    monkeypatch.setattr(analyzer.genai, "Client", FakeClient)
    monkeypatch.setattr(analyzer.time, "sleep", lambda sec: sleeps.append(sec))

    with pytest.raises(ClientError):
        analyze_transcript(
            _segs(),
            video_title="No Retry",
            video_duration=200.0,
            api_key="test-key",
            model="gemini-3.5-flash-lite",
        )
    assert calls["count"] == 1
    assert sleeps == []
