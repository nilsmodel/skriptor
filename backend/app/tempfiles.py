"""Leftover temporary files of uploads and transcriptions.

The API stages proxy uploads in ``UPLOAD_TMPDIR`` (a volume), the worker
downloads the source media into its ``TMPDIR`` (on the models volume). Both
remove their file in a ``finally`` block, which a hard kill (OOM kill, Celery's
hard time limit, a container stop) skips: the copy of a recording would then
stay on the volume indefinitely. ``sweep_stale`` removes such files once they
are older than anything still in use can be, at the start of a process:

- API: ``UPLOAD_TMPDIR`` at startup, files older than ``UPLOAD_TMP_MAX_AGE``;
- worker: ``TMPDIR`` when a worker process starts, files older than the task's
  hard time limit plus an hour.

Only regular files directly in the directory whose name starts with ``tmp``
(the prefix of ``tempfile.mkstemp``) are touched: never subdirectories (caches
of the ML libraries may live there), never symlinks.
"""

from __future__ import annotations

import os
import tempfile
import time

from app.logging_config import get_logger

log = get_logger("tempfiles")

# Staging directory of proxy uploads (compose: the apicache volume).
UPLOAD_TMPDIR = os.environ.get("UPLOAD_TMPDIR", tempfile.gettempdir())
# An upload streams into its file, so a file in use has a fresh mtime; a staged
# file older than this belongs to no request any more.
UPLOAD_TMP_MAX_AGE = 6 * 3600

_PREFIX = "tmp"


def sweep_stale(directory: str, max_age_seconds: float, *, now: float | None = None) -> int:
    """Delete ``tmp*`` files directly in ``directory`` whose last change is older
    than ``max_age_seconds``. Returns the number deleted; never raises."""
    cutoff = (time.time() if now is None else now) - max_age_seconds
    removed = 0
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    for entry in entries:
        try:
            if not entry.name.startswith(_PREFIX) or not entry.is_file(follow_symlinks=False):
                continue
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
            os.remove(entry.path)
            removed += 1
        except OSError:
            continue  # gone meanwhile, or not ours to delete
    if removed:
        # Counts only: file names may carry the extension of a recording.
        log.info("stale_temp_files_removed", directory=directory, count=removed)
    return removed
