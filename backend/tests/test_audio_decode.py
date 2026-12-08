"""Bounded audio decode — the worker never decodes more than the duration cap."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404  # fakes for the ffmpeg wrapper, one fixed ffmpeg run
import sys
import types

import pytest

from app.config import settings
from app.transcription import pipeline
from app.transcription.validate import InvalidAudio

pytestmark = pytest.mark.unit

_BPS = 16000 * 2  # 16 kHz mono s16le


def _ffmpeg(monkeypatch, stdout: bytes = b"", exc: Exception | None = None) -> list:
    calls: list = []

    def run(cmd, **kwargs):
        calls.append({"cmd": cmd, **kwargs})
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(pipeline.subprocess, "run", run)
    return calls


def test_argv_mirrors_whisperx_plus_bounds(monkeypatch):
    monkeypatch.setattr(settings, "max_audio_seconds", 60)
    calls = _ffmpeg(monkeypatch, stdout=b"\0\0" * 16000)
    assert pipeline._decode_pcm16("in.mp3") == b"\0\0" * 16000
    # whisperx 3.8.6 load_audio argv, with -t/-fs inserted as output options and
    # without the banner and the input's metadata on stderr (logged on failure).
    assert calls[0]["cmd"] == [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-threads", "0", "-i", "in.mp3",
        "-t", "61", "-fs", str(62 * _BPS),
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", "16000", "-",
    ]  # fmt: skip
    assert calls[0]["check"] is True and calls[0]["timeout"] > 0


def test_output_reaching_the_cut_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "max_audio_seconds", 2)
    _ffmpeg(monkeypatch, stdout=b"\0" * (3 * _BPS))
    with pytest.raises(InvalidAudio, match="zu lang"):
        pipeline._decode_pcm16("in.mp3")


@pytest.mark.parametrize(
    ("exc", "match"),
    [
        (subprocess.CalledProcessError(1, ["ffmpeg"], stderr=b"boom"), "dekodiert"),
        (subprocess.TimeoutExpired(["ffmpeg"], 1), "Zeitlimit"),
    ],
)
def test_ffmpeg_errors_map_to_invalid_audio(monkeypatch, exc, match):
    _ffmpeg(monkeypatch, exc=exc)
    with pytest.raises(InvalidAudio, match=match):
        pipeline._decode_pcm16("in.mp3")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_ffmpeg_honours_the_cap(monkeypatch, tmp_path):
    src = tmp_path / "tone.wav"
    subprocess.run(  # nosec B603 B607  # test: ffmpeg from PATH writes a fixture tone
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(src)],
        check=True,
    )
    monkeypatch.setattr(settings, "max_audio_seconds", 10)
    assert len(pipeline._decode_pcm16(str(src))) == 3 * _BPS
    monkeypatch.setattr(settings, "max_audio_seconds", 1)
    with pytest.raises(InvalidAudio, match="zu lang"):
        pipeline._decode_pcm16(str(src))


def test_waveform_scaling_matches_whisperx(monkeypatch):
    np = pytest.importorskip("numpy")
    _ffmpeg(monkeypatch, stdout=np.array([0, 16384, -32768], dtype=np.int16).tobytes())
    audio = pipeline._load_audio_bounded("in.mp3")
    assert audio.dtype == np.float32
    assert audio.tolist() == [0.0, 0.5, -1.0]


def test_run_feeds_the_bounded_waveform_not_whisperx_load_audio(monkeypatch):
    def _unbounded(*_a, **_k):
        pytest.fail("whisperx.load_audio must not be used")

    monkeypatch.setitem(sys.modules, "whisperx", types.SimpleNamespace(load_audio=_unbounded))
    monkeypatch.setattr(pipeline, "_load_audio_bounded", lambda path: "WAVEFORM")
    seen: dict = {}

    class _Model:
        def transcribe(self, audio, **_kw):
            seen["audio"] = audio
            return {"segments": [], "language": "de"}

    monkeypatch.setattr(pipeline.model_cache, "get_asr_model", lambda _name: _Model())
    _result, lang = pipeline.run(
        "in.mp3", {"align": False}, progress=lambda *_: None, cancel=lambda: False
    )
    assert seen["audio"] == "WAVEFORM" and lang == "de"
