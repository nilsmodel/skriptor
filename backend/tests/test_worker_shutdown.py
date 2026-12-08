"""Deploys stop the worker with SIGTERM; the running job must survive that.

`docker stop` (compose up/stop/down) sends SIGTERM to the container's init, which
forwards it to the Celery main process, and SIGKILLs everything once the
service's stop_grace_period is over. These tests start a REAL worker as in the
images (prefork, concurrency 1, queue ``transcription``, the production Celery
settings via tests/_celery_probe.py) against the Redis test container and check
what docs/OPERATIONS.md ("Drain") promises.
"""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import sys
import time
import uuid
from collections.abc import Callable

import pytest
import redis
from celery import Celery

from app.config import settings
from app.transcription.celery_app import QUEUE

_BACKEND = pathlib.Path(__file__).resolve().parents[1]
_broker = redis.Redis.from_url(settings.celery_broker_url)
_marks = redis.Redis.from_url(settings.redis_url(0))  # written by the probe task


class _Worker:
    def __init__(self, log_path: pathlib.Path) -> None:
        self.log_path = log_path
        self._log = log_path.open("wb")
        self.proc = subprocess.Popen(  # nosec B603  # test: celery via sys.executable, fixed argv
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "tests._celery_probe.celery_app",
                "worker",
                "--pool=prefork",
                "--concurrency=1",
                "-Q",
                QUEUE,
                "-n",
                f"probe-{uuid.uuid4().hex[:8]}@%h",
                "--loglevel=INFO",
            ],
            cwd=_BACKEND,
            # Inherits the test containers' settings; the flag keeps fork() quiet on macOS.
            env={**os.environ, "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES"},
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # own process group, like the container
        )

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")[-4000:]

    def kill_all(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # group already gone
            pass
        self.proc.wait(timeout=10)
        self._log.close()


@pytest.fixture
def start_worker(tmp_path):
    workers: list[_Worker] = []

    def _start() -> _Worker:
        worker = _Worker(tmp_path / f"worker-{len(workers)}.log")
        workers.append(worker)
        return worker

    yield _start
    for worker in workers:
        worker.kill_all()


@pytest.fixture
def producer():
    # Not the app's celery_app: conftest replaces its send_task with a recorder.
    app = Celery("probe-producer", broker=settings.celery_broker_url)
    yield app
    app.close()


def _send(producer: Celery, tag: str, seconds: float) -> None:
    producer.send_task("tests.probe", args=[tag, seconds], queue=QUEUE)


def _marked(tag: str, mark: str) -> bool:
    return bool(_marks.exists(f"probe:{tag}:{mark}"))


def _wait(predicate: Callable[[], bool], what: str, worker: _Worker, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    pytest.fail(f"timed out waiting for {what}\n--- worker log ---\n{worker.log()}")


def _stops_cleanly(worker: _Worker) -> None:
    # docker stop -> init -> SIGTERM to the Celery main process only.
    worker.proc.send_signal(signal.SIGTERM)
    try:
        code = worker.proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail(f"worker ignored SIGTERM\n--- worker log ---\n{worker.log()}")
    assert code == 0, worker.log()


def test_sigterm_lets_the_running_job_finish(start_worker, producer):
    worker = start_worker()
    _send(producer, "running", 3)
    _wait(lambda: _marked("running", "started"), "the job to start", worker)

    _stops_cleanly(worker)

    assert _marked("running", "done"), worker.log()
    assert "Warm shutdown" in worker.log()
    # Acknowledged: no redelivery, nothing left behind for the next worker.
    assert _broker.hlen("unacked") == 0
    assert _broker.llen(QUEUE) == 0


def test_drain_holds_new_jobs_until_the_queue_is_resumed(start_worker, producer):
    worker = start_worker()
    _send(producer, "running", 3)
    _wait(lambda: _marked("running", "started"), "the job to start", worker)

    # Step 1: control cancel_consumer transcription.
    replies = producer.control.cancel_consumer(QUEUE, reply=True, timeout=5)
    assert replies and all("ok" in r for reply in replies for r in reply.values()), replies
    _send(producer, "queued", 0)

    # Step 2: inspect active until it reports no job.
    inspect = producer.control.inspect(timeout=2)

    def _idle() -> bool:
        active = inspect.active()
        return active is not None and not any(active.values())

    _wait(_idle, "inspect active to report no running job", worker)
    assert _marked("running", "done")
    # A worker still consuming would have taken (and finished) the new job by now.
    assert not _marked("queued", "started")
    assert _broker.llen(QUEUE) == 1

    # Step 4 (worker not recreated): control add_consumer transcription.
    replies = producer.control.add_consumer(QUEUE, reply=True, timeout=5)
    assert replies, replies
    _wait(lambda: _marked("queued", "done"), "the queued job after add_consumer", worker)

    _stops_cleanly(worker)
    assert _broker.hlen("unacked") == 0
    assert _broker.llen(QUEUE) == 0


def test_sigkill_leaves_the_job_unacked_until_redelivery(start_worker, producer):
    """What the grace period prevents: Docker's SIGKILL once it is over."""
    worker = start_worker()
    _send(producer, "killed", 60)
    _wait(lambda: _marked("killed", "started"), "the job to start", worker)

    worker.kill_all()

    assert not _marked("killed", "done")
    # Neither finished nor back in the queue: Redis restores it only after the
    # visibility_timeout, and the job stays "running" until then.
    assert _broker.hlen("unacked") == 1
    assert _broker.llen(QUEUE) == 0
