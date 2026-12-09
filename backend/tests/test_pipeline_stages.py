"""The WhisperX pipeline: ASR -> alignment -> diarization in order, with progress
reports, the job's parameters (or the worker's defaults), alignment as a best-effort
stage and a cancel honoured between stages. whisperx, numpy and the model cache are
fakes; tests/test_audio_decode.py covers the bounded ffmpeg decode itself."""

from __future__ import annotations

import struct
import sys
import types

import pytest

from app.config import settings
from app.transcription import pipeline

pytestmark = pytest.mark.unit

_ASR_SEGMENTS = [{"start": 0.0, "end": 1.5, "text": " Hallo"}]
_ALIGNED = [{"start": 0.1, "end": 1.4, "text": " Hallo", "words": [{"word": "Hallo"}]}]


class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


class _Stages:
    """Fake whisperx + model cache; records what each stage was called with."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.asr_language: str | None = "de"  # what the ASR model detects
        self.word_segments = True  # whether align() returns word_segments
        self.align_error: Exception | None = None
        self.align_model_error: Exception | None = None
        self.diarizer_error: Exception | None = None

    # -- model_cache ------------------------------------------------------------------
    def get_asr_model(self, name):
        self.calls.append(("asr_model", name))
        stages = self

        class _Model:
            def transcribe(self, audio, *, batch_size, language):
                stages.calls.append(("transcribe", audio, batch_size, language))
                result = {"segments": list(_ASR_SEGMENTS)}
                if stages.asr_language:
                    result["language"] = stages.asr_language
                return result

        return _Model()

    def get_align_model(self, language):
        self.calls.append(("align_model", language))
        if self.align_model_error is not None:
            raise self.align_model_error
        return "ALIGN_MODEL", {"language": language}

    def get_diarizer(self):
        self.calls.append(("diarizer",))
        if self.diarizer_error is not None:
            raise self.diarizer_error

        def _diarize(audio, **kwargs):
            self.calls.append(("diarize", audio, kwargs))
            return "SPEAKER_TURNS"

        return _diarize

    # -- whisperx -----------------------------------------------------------------------
    def align(self, segments, model_a, metadata, audio, device, *, return_char_alignments):
        self.calls.append(
            ("align", segments, model_a, metadata, audio, device, return_char_alignments)
        )
        if self.align_error is not None:
            raise self.align_error
        aligned = {"segments": list(_ALIGNED)}
        if self.word_segments:
            aligned["word_segments"] = [{"word": "Hallo", "start": 0.1}]
        return aligned

    def assign_word_speakers(self, diarize_segments, result):
        self.calls.append(("assign_word_speakers", diarize_segments))
        return {**result, "segments": [{**s, "speaker": "SPEAKER_00"} for s in result["segments"]]}

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def stages(monkeypatch) -> _Stages:
    fake = _Stages()
    module = types.ModuleType("whisperx")
    module.align = fake.align
    module.assign_word_speakers = fake.assign_word_speakers
    monkeypatch.setitem(sys.modules, "whisperx", module)
    for name in ("get_asr_model", "get_align_model", "get_diarizer"):
        monkeypatch.setattr(pipeline.model_cache, name, getattr(fake, name))

    def _load(path):
        fake.calls.append(("load_audio", path))
        return "WAVEFORM"

    monkeypatch.setattr(pipeline, "_load_audio_bounded", _load)
    return fake


def _run(params: dict, *, cancel_on_check: int | None = None, progress: list | None = None):
    """Run the pipeline; ``cancel_on_check``: the cancel check (1-based) that says yes;
    ``progress`` collects the (percent, stage) reports."""
    progress = [] if progress is None else progress
    checks = {"n": 0}

    def _cancel() -> bool:
        checks["n"] += 1
        return checks["n"] == cancel_on_check

    result, language = pipeline.run(
        "in.m4a", params, progress=lambda p, s: progress.append((p, s)), cancel=_cancel
    )
    return result, language, progress


# ---- the stages and their parameters ------------------------------------------------
def test_all_stages_run_in_order_with_the_jobs_parameters(stages, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_device", "cuda")
    params = {
        "model": "small",
        "language": "de",
        "align": True,
        "diarize": True,
        "min_speakers": "2",  # JSON from older jobs may carry strings
        "max_speakers": 3,
        "batch_size": 4,
    }
    result, language, progress = _run(params)

    assert progress == [(20, "transcribe"), (55, "align"), (75, "diarize"), (82, "write")]
    assert stages.calls == [
        ("load_audio", "in.m4a"),
        ("asr_model", "small"),
        ("transcribe", "WAVEFORM", 4, "de"),
        ("align_model", "de"),
        ("align", _ASR_SEGMENTS, "ALIGN_MODEL", {"language": "de"}, "WAVEFORM", "cuda", False),
        ("diarizer",),
        ("diarize", "WAVEFORM", {"min_speakers": 2, "max_speakers": 3}),
        ("assign_word_speakers", "SPEAKER_TURNS"),
    ]
    assert language == "de"
    assert result["segments"] == [{**_ALIGNED[0], "speaker": "SPEAKER_00"}]
    assert result["word_segments"] == [{"word": "Hallo", "start": 0.1}]
    assert result["language"] == "de"  # re-attached: align() drops it


def test_a_job_without_parameters_uses_the_workers_defaults(stages, monkeypatch):
    monkeypatch.setattr(settings, "whisperx_default_model", "medium")
    monkeypatch.setattr(settings, "whisperx_batch_size", 16)
    _, _, progress = _run({"language": ""})  # "" = detect the language

    assert ("asr_model", "medium") in stages.calls
    assert ("transcribe", "WAVEFORM", 16, None) in stages.calls
    # Alignment is on unless switched off; diarization only on request.
    assert progress == [(20, "transcribe"), (55, "align"), (82, "write")]
    assert "diarizer" not in stages.names()


@pytest.mark.parametrize(
    ("asr_language", "requested", "expected"),
    [("en", "de", "en"), (None, "fr", "fr"), (None, None, "unknown")],
)
def test_detected_language_prefers_the_model_then_the_request(
    stages, asr_language, requested, expected
):
    stages.asr_language = asr_language
    result, language, _ = _run({"language": requested, "align": False})
    assert language == result["language"] == expected


def test_alignment_switched_off_keeps_the_asr_segments(stages):
    result, _, progress = _run({"align": False})
    assert progress == [(20, "transcribe"), (82, "write")]
    assert "align_model" not in stages.names() and "align" not in stages.names()
    assert result["segments"] == _ASR_SEGMENTS
    assert "word_segments" not in result


def test_alignment_without_word_segments_adds_none(stages):
    stages.word_segments = False
    result, _, _ = _run({})
    assert result["segments"] == _ALIGNED
    assert "word_segments" not in result


@pytest.mark.parametrize("failing", ["align_model_error", "align_error"])
def test_failed_alignment_is_logged_and_the_job_goes_on(stages, monkeypatch, failing):
    # E.g. no alignment model for the language: the transcript stays, unaligned.
    setattr(stages, failing, ValueError("No default align-model for language: xx"))
    log = _LogRecorder()
    monkeypatch.setattr(pipeline, "log", log)

    result, language, progress = _run({"diarize": True})

    assert result["segments"] == [{**_ASR_SEGMENTS[0], "speaker": "SPEAKER_00"}]
    assert "word_segments" not in result
    assert progress[-1] == (82, "write")
    assert (
        "warning",
        "align_skipped",
        {"language": "de", "error": "No default align-model for language: xx"},
    ) in log.calls
    assert not any(event == "align_done" for _, event, _ in log.calls)


@pytest.mark.parametrize("hints", [{}, {"min_speakers": None, "max_speakers": 0}])
def test_diarization_without_speaker_hints_lets_the_model_decide(stages, hints):
    _run({"diarize": True, "align": False, **hints})
    assert ("diarize", "WAVEFORM", {}) in stages.calls


def test_only_the_given_speaker_hint_is_passed(stages):
    _run({"diarize": True, "align": False, "max_speakers": "4"})
    assert ("diarize", "WAVEFORM", {"max_speakers": 4}) in stages.calls


def test_diarization_that_cannot_load_fails_the_job(stages):
    # No HuggingFace token (model_cache.get_diarizer): the job fails, no partial result.
    stages.diarizer_error = RuntimeError("Speaker-Diarization benötigt einen HuggingFace-Token")
    progress: list = []
    with pytest.raises(RuntimeError, match="HuggingFace"):
        _run({"diarize": True}, progress=progress)
    assert progress[-1] == (75, "diarize")
    assert "assign_word_speakers" not in stages.names()


# ---- cooperative cancel ---------------------------------------------------------------
@pytest.mark.parametrize(
    ("check", "progress_seen", "last_stage"),
    [
        (1, [], None),  # before the audio is even decoded
        (2, [(20, "transcribe")], "transcribe"),
        (3, [(20, "transcribe"), (55, "align")], "align"),
        (4, [(20, "transcribe"), (55, "align"), (75, "diarize")], "assign_word_speakers"),
    ],
)
def test_cancel_is_honoured_between_stages(stages, check, progress_seen, last_stage):
    progress: list = []
    with pytest.raises(pipeline.Cancelled):
        _run({"diarize": True}, cancel_on_check=check, progress=progress)
    assert progress == progress_seen  # never reaches "write"
    assert (stages.names()[-1] if stages.calls else None) == last_stage


# ---- the waveform handed to the model -------------------------------------------------
class _FakeArray:
    """Just enough of a numpy array for _load_audio_bounded."""

    def __init__(self, values, dtype: str) -> None:
        self.values, self.dtype = list(values), dtype

    def flatten(self) -> _FakeArray:
        return _FakeArray(self.values, self.dtype)

    def astype(self, dtype: str) -> _FakeArray:
        return _FakeArray([float(v) for v in self.values], dtype)

    def __truediv__(self, divisor: float) -> _FakeArray:
        return _FakeArray([v / divisor for v in self.values], self.dtype)


def test_bounded_decode_is_scaled_like_whisperx_load_audio(monkeypatch):
    # The test venv has no numpy; test_audio_decode.py checks the real one where it exists.
    seen: dict = {}

    def _frombuffer(buf, dtype):
        seen["dtype"] = dtype
        return _FakeArray(struct.unpack(f"<{len(buf) // 2}h", buf), dtype)

    def _decode(path):
        seen["path"] = path
        return struct.pack("<4h", 0, 16384, -32768, 32767)

    numpy = types.SimpleNamespace(int16="int16", float32="float32", frombuffer=_frombuffer)
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    monkeypatch.setattr(pipeline, "_decode_pcm16", _decode)

    audio = pipeline._load_audio_bounded("in.m4a")

    assert seen == {"path": "in.m4a", "dtype": "int16"}  # s16le samples
    assert audio.dtype == "float32"
    assert audio.values == [0.0, 0.5, -1.0, 32767 / 32768]
