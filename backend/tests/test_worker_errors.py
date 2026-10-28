"""Worker failure texts: the UI only ever sees fixed German messages, never raw
exception text (paths, endpoints, library internals)."""

from __future__ import annotations

import pytest

from app.models import JobStatus
from app.transcription import tasks

pytestmark = pytest.mark.unit


def _run_failing(monkeypatch, exc: Exception) -> dict:
    seen: dict = {}
    monkeypatch.setattr(
        tasks,
        "_begin",
        lambda job_id: {"params": {}, "user_id": "u", "input_key": "uploads/u/k/source.wav"},
    )

    def _boom(key, dest, attempts=3):
        raise exc

    monkeypatch.setattr(tasks, "_download_with_retry", _boom)
    monkeypatch.setattr(
        tasks,
        "_finalize",
        lambda job_id, status, error=None: seen.update(status=status, error=error),
    )
    assert tasks.transcribe.run("job-1") == "failed"
    return seen


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (RuntimeError("connect minio:9000 refused (/var/cache/wx/tmp1)"), tasks._ERR_INTERNAL),
        (tasks.StorageDownloadError("S3 operation failed; bucket: uploads"), tasks._ERR_STORAGE),
        (RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB"), tasks._ERR_OOM),
    ],
)
def test_unexpected_errors_map_to_fixed_texts(monkeypatch, exc, expected):
    seen = _run_failing(monkeypatch, exc)
    assert seen["status"] == JobStatus.failed
    assert seen["error"] == expected


def test_invalid_audio_text_is_kept(monkeypatch):
    # validate.InvalidAudio carries curated German texts and stays user-visible.
    seen = _run_failing(monkeypatch, tasks.validate.InvalidAudio("Datei enthält keine Audiospur."))
    assert seen["error"] == "Datei enthält keine Audiospur."
