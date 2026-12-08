"""Celery application.

Deliberately free of any torch/whisperx import so the API image can import it
(to enqueue by name) without the ML stack. The worker loads the actual task
module via ``include`` at startup. It also carries the heartbeat behind the
worker containers' healthcheck (``WorkerHeartbeat``).
"""

from __future__ import annotations

import pathlib

from celery import Celery, bootsteps
from celery.signals import setup_logging

from app.config import settings
from app.logging_config import configure_logging, get_logger

log = get_logger(__name__)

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
    # The Redis transport puts an unacked message back into the queue once it is older
    # than visibility_timeout (kombu default: 1 h), even while its task still runs.
    # Keep it above the hard limit (plus the lease wait) so only a job whose worker was
    # hard-killed comes back. Trade-off: that job returns only after this long; the
    # lease marks it as stuck long before (tasks.transcribe, app.manage stuck-jobs).
    broker_transport_options={"visibility_timeout": settings.task_time_limit_seconds + 3600},
    # Pinned to today's default (Celery 6 flips it): a broker reconnect must not cancel
    # hour-long jobs. The re-queued copy of a running job waits for its lease instead.
    worker_cancel_long_running_tasks_on_connection_loss=False,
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


# ---- Container healthcheck ------------------------------------------------
# The worker touches this file; the healthcheck in docker-compose.yml only checks
# its age. /tmp is a fresh tmpfs per container start in both worker services
# (deliberately not TMPDIR, which points at the persistent models volume).
HEARTBEAT_FILE = "/tmp/worker-heartbeat"  # nosec B108  # touch-only heartbeat on the container's private tmpfs  # noqa: S108
HEARTBEAT_SECONDS = 15.0


def touch_heartbeat() -> None:
    try:
        pathlib.Path(HEARTBEAT_FILE).touch()
    except OSError as exc:
        log.warning("worker_heartbeat_failed", error=str(exc))


class WorkerHeartbeat(bootsteps.StartStopStep):
    """Touch ``HEARTBEAT_FILE`` every ``HEARTBEAT_SECONDS`` while connected.

    A consumer step: Celery starts it once the broker connection is up and stops it
    when the connection is lost; the reconnect clears the shared timer and starts
    the step again. With the prefork pool and Redis the timer fires on the main
    process's event loop while tasks run in the child, so a long transcription
    keeps the file fresh; a stuck loop or a lost broker connection lets it age.
    """

    requires = {"celery.worker.consumer.connection:Connection"}

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self.tref = None

    def start(self, parent):
        touch_heartbeat()
        self.tref = parent.timer.call_repeatedly(HEARTBEAT_SECONDS, touch_heartbeat, priority=10)

    def stop(self, parent):
        if self.tref is not None:
            self.tref.cancel()
            self.tref = None

    shutdown = stop


# Only a worker builds the consumer blueprint; the API merely imports this module.
celery_app.steps["consumer"].add(WorkerHeartbeat)
