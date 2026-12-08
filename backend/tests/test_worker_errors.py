"""Worker failure texts: the UI only ever sees fixed German messages, never raw
exception text (paths, endpoints, library internals)."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from app.models import JobStatus
from app.transcription import model_cache, tasks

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


# ---- the recording's copy is gone before a job's end is recorded --------------------
# Recording the end may finish the owner's erasure (tasks._finish_owner_erasure):
# by then no copy of the recording may be left on the worker's disk.
def _worker_with_copy(monkeypatch, tmp_path, *, fail_with: Exception | None = None) -> dict:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    seen: dict = {}
    monkeypatch.setattr(
        tasks,
        "_begin",
        lambda job_id: {"params": {}, "user_id": "u", "input_key": "uploads/u/k/source.wav"},
    )

    def _download(key, dest, attempts=3):
        seen["copy"] = dest
        with open(dest, "wb") as fh:
            fh.write(b"audio")
        if fail_with is not None:
            raise fail_with

    monkeypatch.setattr(tasks, "_download_with_retry", _download)
    monkeypatch.setattr(tasks, "_update", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "cancel_requested_sync", lambda job_id: False)
    monkeypatch.setattr(tasks.validate, "probe_duration", lambda path: 1.0)
    monkeypatch.setattr(tasks.pipeline, "run", lambda *a, **k: ({"segments": []}, "de"))
    monkeypatch.setattr(tasks.writers, "write_and_upload", lambda *a, **k: [])

    def _ended(*_a, **_k):
        seen["copy_left_at_end"] = os.path.exists(seen["copy"])
        return True

    monkeypatch.setattr(tasks, "_finalize", _ended)
    monkeypatch.setattr(tasks, "_finalize_success", _ended)
    return seen


@pytest.mark.parametrize(
    "exc",
    [
        tasks.pipeline.Cancelled(),
        tasks.validate.InvalidAudio("Datei enthält keine Audiospur."),
        RuntimeError("boom"),
    ],
)
def test_copy_is_removed_before_a_failed_or_canceled_end(monkeypatch, tmp_path, exc):
    seen = _worker_with_copy(monkeypatch, tmp_path, fail_with=exc)
    tasks.transcribe.run("job-1")
    assert seen["copy_left_at_end"] is False


def test_copy_is_removed_before_a_successful_end(monkeypatch, tmp_path):
    seen = _worker_with_copy(monkeypatch, tmp_path)
    assert tasks.transcribe.run("job-1") == "succeeded"
    assert seen["copy_left_at_end"] is False


# ---- best-effort cleanups at the end of a job: logged, never raised -----------------
class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


def test_failed_redis_cleanup_is_logged_and_keeps_the_result(monkeypatch, tmp_path):
    _worker_with_copy(monkeypatch, tmp_path)

    class _DownRedis:
        def delete(self, *keys):
            raise ConnectionError("redis unreachable")

    monkeypatch.setattr(tasks, "sync_control_redis", lambda: _DownRedis())
    log = _LogRecorder()
    monkeypatch.setattr(tasks, "log", log)
    assert tasks._run("job-1") == "succeeded"  # the cleanup is in _run's finally
    assert (
        "warning",
        "job_keys_cleanup_failed",
        {"job_id": "job-1", "error": "ConnectionError"},
    ) in log.calls


def test_failed_cuda_cache_release_is_logged(monkeypatch):
    class _Cuda:
        @staticmethod
        def empty_cache():
            raise RuntimeError("CUDA error: an illegal memory access was encountered")

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=_Cuda))
    monkeypatch.setattr(model_cache, "_device", lambda: "cuda")
    log = _LogRecorder()
    monkeypatch.setattr(model_cache, "log", log)
    model_cache.release_transient_memory()  # must not raise
    assert [(level, event) for level, event, _ in log.calls] == [
        ("warning", "cuda_empty_cache_failed")
    ]
