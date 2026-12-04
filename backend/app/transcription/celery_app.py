"""Celery application.

Deliberately free of any torch/whisperx import so the API image can import it
(to enqueue by name) without the ML stack. The worker loads the actual task
module via ``include`` at startup.
"""

from __future__ import annotations

from celery import Celery
from celery.signals import setup_logging

from app.config import settings
from app.logging_config import configure_logging

QUEUE = "transcription"
# Poison-pill guard (tasks.py): a job runs at most this often; a job redelivered
# after more native worker crashes fails. Also bounds how long a job can stay
# unfinished (app/privacy/retention.py).
MAX_DELIVERIES = 3

celery_app = Celery(
    "whisperx",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.transcription.tasks"],
)

celery_app.conf.update(
    task_default_queue=QUEUE,
    task_routes={"transcribe": {"queue": QUEUE}},
    # Reliability: don't lose a job if a worker dies mid-task.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    # Model stays warm — no child recycling (None = unlimited tasks per child).
    worker_max_tasks_per_child=None,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
    task_soft_time_limit=settings.task_soft_time_limit_seconds,
    task_time_limit=settings.task_time_limit_seconds,
    timezone="UTC",
)


@setup_logging.connect
def _configure_worker_logging(**_kwargs) -> None:
    """Worker logs in the API's format (JSON lines with ENVIRONMENT=prod).

    With a receiver connected, Celery installs no plain-text root handler of its own
    and no longer wraps stdout (structlog's lines) into WARNING records. Fires only
    when a worker starts; importing this module in the API changes nothing.
    """
    configure_logging()
