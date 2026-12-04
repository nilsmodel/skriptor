"""Worker app for tests/test_worker_shutdown.py (not a test module).

Registers a sleeping probe task on the PRODUCTION Celery app, so a worker started
with ``-A tests._celery_probe.celery_app`` runs with exactly its settings
(acks_late, reject_on_worker_lost, prefetch 1). The probe marks start and end in
Redis db 0 of the test container.
"""

from __future__ import annotations

import sys
import time

import billiard
import redis

from app.config import settings
from app.transcription.celery_app import celery_app

__all__ = ["celery_app", "probe"]

if sys.platform == "darwin":
    # billiard spawns its pool processes on macOS; the images (Linux) fork them, and
    # Celery sets up a forked child differently. Fork here too, as in production.
    billiard.set_start_method("fork", force=True)


@celery_app.task(name="tests.probe")
def probe(tag: str, seconds: float) -> str:
    marks = redis.Redis.from_url(settings.redis_url(0))
    marks.set(f"probe:{tag}:started", "1")
    time.sleep(seconds)
    marks.set(f"probe:{tag}:done", "1")
    return tag
