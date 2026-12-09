"""sweep_stale when a file resists: it is skipped and the others are still removed; the
log line counts files and names none, and a sweep that removed nothing stays silent."""

from __future__ import annotations

import os
import time

import pytest
from structlog.testing import capture_logs

from app import tempfiles
from app.tempfiles import sweep_stale

pytestmark = pytest.mark.unit


def _stale(path, now: float) -> None:
    path.write_bytes(b"x")
    os.utime(path, (now - 7200, now - 7200))


@pytest.mark.parametrize("descending", [False, True], ids=["a-to-z", "z-to-a"])
def test_a_file_that_cannot_be_removed_is_skipped(tmp_path, monkeypatch, descending):
    now = time.time()
    first, foreign, last = (tmp_path / n for n in ("tmpa.wav", "tmpforeign.wav", "tmpz.wav"))
    for path in (first, foreign, last):
        _stale(path, now)
    real_remove, real_scandir = os.remove, os.scandir

    def _remove(path) -> None:
        if path == str(foreign):  # e.g. owned by another user of a shared TMPDIR
            raise PermissionError(13, "Permission denied", path)
        real_remove(path)

    def _scandir(directory):
        # The listing order of a real directory depends on the filesystem: fix it, with
        # the resisting file between two removable ones in either direction.
        with real_scandir(directory) as entries:
            return sorted(entries, key=lambda e: e.name, reverse=descending)

    monkeypatch.setattr(tempfiles.os, "remove", _remove)
    monkeypatch.setattr(tempfiles.os, "scandir", _scandir)
    with capture_logs() as logs:
        assert sweep_stale(str(tmp_path), 3600, now=now) == 2

    assert foreign.exists()
    assert not first.exists() and not last.exists()
    assert logs == [
        {
            "event": "stale_temp_files_removed",
            "directory": str(tmp_path),
            "count": 2,
            "log_level": "info",
        }
    ]


def test_a_sweep_that_removes_nothing_logs_nothing(tmp_path):
    fresh = tmp_path / "tmpfresh.wav"
    fresh.write_bytes(b"x")
    with capture_logs() as logs:
        assert sweep_stale(str(tmp_path), 3600) == 0
    assert fresh.exists()
    assert logs == []
