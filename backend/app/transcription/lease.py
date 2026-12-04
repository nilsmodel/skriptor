"""Run lease: at most one live execution per job, and a liveness signal.

While a worker runs a job it holds ``lease:<job_id>`` in the control-plane Redis DB and
renews it from a heartbeat thread. A broker redelivery (worker lost, broker reconnect,
visibility timeout) can hand the job to a second worker while the first still runs it.
That copy waits for the lease: a dead holder's lease lapses within LEASE_TTL, so the
copy then runs; a live holder keeps renewing it, so the copy gives up.

A job that is ``running`` in the database while nobody holds its lease has lost its
worker (hard kill, killed at the hard time limit) and would otherwise sit there until
the broker's visibility timeout, or forever: the gauge ``whisperx_jobs_stuck``
(app/metrics.py) and ``python -m app.manage stuck-jobs`` (``stuck_job_ids``) report it.

Free of ML imports: the API and the management CLI import it too.
"""

from __future__ import annotations

import os
import socket
import threading
import uuid
from collections.abc import Iterable

import redis as redis_sync
from redis.exceptions import LockNotOwnedError

from app.logging_config import get_logger

log = get_logger("worker.lease")

LEASE_PREFIX = "lease:"
LEASE_TTL = 120  # s; renewed every LEASE_TTL / 4, so a dead holder's lease lapses within this
LEASE_POLL = 5  # s between the attempts of a waiting redelivery


def lease_key(job_id: str) -> str:
    return f"{LEASE_PREFIX}{job_id}"


class JobLease:
    """The lease one worker process holds while it runs one job."""

    def __init__(self, r: redis_sync.Redis, job_id: str) -> None:
        self._job_id = job_id
        # Token = holder, readable with GET lease:<job_id> when chasing a duplicate.
        self._token = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._lock = r.lock(
            lease_key(job_id),
            timeout=LEASE_TTL,
            sleep=LEASE_POLL,
            thread_local=False,  # renewed from the heartbeat thread
        )
        self._held = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        """Take the lease, waiting out a dead holder's. False: a live worker holds it."""
        try:
            self._held = self._lock.acquire(
                blocking_timeout=LEASE_TTL + 2 * LEASE_POLL, token=self._token
            )
        except redis_sync.RedisError:
            # Redis unreachable: run anyway, like the delivery counter (fail open). The
            # heartbeat takes the lease once Redis answers again.
            log.warning("job_lease_unavailable", job_id=self._job_id)
        else:
            if not self._held:
                return False
        self._thread = threading.Thread(
            target=self._heartbeat, name=f"lease-{self._job_id}", daemon=True
        )
        self._thread.start()
        return True

    def _heartbeat(self) -> None:
        while not self._stop.wait(LEASE_TTL / 4):
            try:
                if self._held:
                    self._lock.reacquire()
                else:
                    self._held = self._lock.acquire(blocking=False, token=self._token)
            except LockNotOwnedError:
                # Lapsed (Redis outage, starved thread): retake it on the next tick if
                # it is still free, so the job does not look stuck.
                self._held = False
                log.warning("job_lease_lost", job_id=self._job_id)
            except redis_sync.RedisError:
                pass  # transient; the next tick retries

    def release(self) -> None:
        """Stop renewing and free the lease (never another holder's)."""
        self._stop.set()
        if self._thread is not None:
            # No renewal may land after the release and resurrect the key.
            self._thread.join(timeout=LEASE_POLL)
        try:
            self._lock.release()
        except redis_sync.RedisError:
            pass  # never taken, lapsed, taken over, or Redis down: the TTL cleans up


def stuck_job_ids(r: redis_sync.Redis, running_ids: Iterable[str]) -> list[str]:
    """The jobs among ``running_ids`` whose lease nobody holds: their worker is gone."""
    ids = list(running_ids)
    if not ids:
        return []
    pipe = r.pipeline(transaction=False)
    for job_id in ids:
        pipe.exists(lease_key(job_id))
    return [job_id for job_id, held in zip(ids, pipe.execute(), strict=True) if not held]
