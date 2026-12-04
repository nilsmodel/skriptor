"""batch_size: a job without an explicit request runs with the worker's own
WHISPERX_BATCH_SIZE (device-specific; the API stores None and does not know it)."""

from __future__ import annotations

import sys
import types

import pytest

from app.config import settings
from app.transcription import pipeline

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("params", "expected"),
    [({}, 16), ({"batch_size": None}, 16), ({"batch_size": 4}, 4)],
)
def test_worker_setting_applies_unless_the_job_requests_one(monkeypatch, params, expected):
    monkeypatch.setattr(settings, "whisperx_batch_size", 16)
    monkeypatch.setitem(sys.modules, "whisperx", types.SimpleNamespace())
    monkeypatch.setattr(pipeline, "_load_audio_bounded", lambda path: "WAVEFORM")
    seen: dict = {}

    class _Model:
        def transcribe(self, audio, **kw):
            seen.update(kw)
            return {"segments": [], "language": "de"}

    monkeypatch.setattr(pipeline.model_cache, "get_asr_model", lambda _name: _Model())
    pipeline.run(
        "in.mp3", {"align": False, **params}, progress=lambda *_: None, cancel=lambda: False
    )
    assert seen["batch_size"] == expected
