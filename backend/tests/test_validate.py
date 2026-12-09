"""ffprobe validation — over-cap durations and files without an audio stream are
rejected; an unknown duration is accepted and capped by the bounded decode."""

from __future__ import annotations

import json
import subprocess  # nosec B404  # only CompletedProcess and exception types

import pytest

from app.config import settings
from app.transcription import validate
from app.transcription.validate import InvalidAudio, probe_duration

pytestmark = pytest.mark.unit

_AUDIO = [{"codec_type": "audio"}]


def _ffprobe(monkeypatch, meta: dict | None = None, exc: Exception | None = None) -> list:
    calls: list = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(meta).encode(), stderr=b"")

    monkeypatch.setattr(validate.subprocess, "run", run)
    return calls


def test_valid_duration_is_returned(monkeypatch):
    calls = _ffprobe(monkeypatch, {"streams": _AUDIO, "format": {"duration": "42.500000"}})
    assert probe_duration("in.mp3") == 42.5
    assert calls[0][0] == "ffprobe" and calls[0][-1] == "in.mp3"


def test_over_cap_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "max_audio_seconds", 60)
    _ffprobe(monkeypatch, {"streams": _AUDIO, "format": {"duration": "61.0"}})
    with pytest.raises(InvalidAudio, match="zu lang"):
        probe_duration("in.mp3")


@pytest.mark.parametrize(
    "meta",
    [
        {"streams": _AUDIO},  # no format section at all
        {"streams": _AUDIO, "format": {}},  # ffprobe JSON omits an unknown (N/A) duration
        {"streams": _AUDIO, "format": {"duration": None}},
        {"streams": _AUDIO, "format": {"duration": "N/A"}},
        {"streams": _AUDIO, "format": {"duration": "0.000000"}},
        {"streams": _AUDIO, "format": {"duration": "-5"}},
        {"streams": _AUDIO, "format": {"duration": "nan"}},
        {"streams": _AUDIO, "format": {"duration": "inf"}},
    ],
)
def test_unknown_duration_is_left_to_the_capped_decoder(monkeypatch, meta):
    # Streamed WebM (browser recorders) has no duration; pipeline._decode_pcm16 caps it.
    _ffprobe(monkeypatch, meta)
    assert probe_duration("in.webm") == 0.0


def test_no_audio_stream_is_rejected(monkeypatch):
    _ffprobe(monkeypatch, {"streams": [{"codec_type": "video"}], "format": {"duration": "10"}})
    with pytest.raises(InvalidAudio, match="keine Audiospur"):
        probe_duration("in.mp4")


@pytest.mark.parametrize("stdout", [b"", b"Input #0, wav", b'{"streams": ['])
def test_unreadable_ffprobe_output_is_rejected(monkeypatch, stdout):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(validate.subprocess, "run", run)
    with pytest.raises(InvalidAudio, match="unlesbar"):
        probe_duration("in.mp3")


@pytest.mark.parametrize(
    ("exc", "match"),
    [
        (subprocess.CalledProcessError(1, ["ffprobe"]), "nicht analysiert"),
        (subprocess.TimeoutExpired(["ffprobe"], 120), "Zeitlimit"),
    ],
)
def test_ffprobe_errors_map_to_invalid_audio(monkeypatch, exc, match):
    _ffprobe(monkeypatch, exc=exc)
    with pytest.raises(InvalidAudio, match=match):
        probe_duration("in.mp3")
