"""The worker's temporary copies: TMPDIR is created when missing, a failed sweep at
start or a copy that cannot be deleted never stops the worker or fails a job."""

from __future__ import annotations

import pytest

from app.transcription import tasks

pytestmark = pytest.mark.unit


def test_missing_tmpdir_is_created(tmp_path, monkeypatch):
    target = tmp_path / "models" / "tmp"
    monkeypatch.setenv("TMPDIR", str(target))
    assert tasks._tmpdir() == str(target)
    assert target.is_dir()


def test_failed_sweep_at_start_still_warms_the_model(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    warmed: list[bool] = []

    def _sweep(directory, age):
        raise PermissionError(13, "Permission denied", directory)

    monkeypatch.setattr(tasks, "sweep_stale", _sweep)
    monkeypatch.setattr(tasks.model_cache, "warm_default", lambda: warmed.append(True))
    tasks._on_worker_init()  # must not raise: the worker still takes jobs
    assert warmed == [True]


def test_copy_is_deleted(tmp_path):
    copy = tmp_path / "tmpab12.wav"
    copy.write_bytes(b"audio")
    tasks._remove_tmp(str(copy))
    assert not copy.exists()


def test_copy_that_cannot_be_deleted_does_not_fail_the_job(tmp_path):
    # os.remove refuses a directory (OSError); the sweep at the next start cleans up.
    stuck = tmp_path / "tmpdir.wav"
    stuck.mkdir()
    tasks._remove_tmp(str(stuck))
    assert stuck.is_dir()


@pytest.mark.parametrize("name", [None, "", "gone.wav"])
def test_no_copy_means_nothing_to_delete(tmp_path, monkeypatch, name):
    # None/"": the job ended before mkstemp; "gone.wav": removed by an earlier end.
    removed: list[str] = []
    monkeypatch.setattr(tasks.os, "remove", removed.append)
    tasks._remove_tmp(str(tmp_path / name) if name else name)
    assert removed == []
