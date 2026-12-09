"""The run lease, step by step: how it is taken, renewed by its heartbeat, retaken
after a lapse or a Redis outage, and released. Fake Redis locks and a fake
heartbeat thread make every tick explicit; tests/test_job_lease.py runs the same
lease against the real Redis container."""

from __future__ import annotations

import os
import re
import socket
import threading
from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import LockNotOwnedError

from app.transcription import lease
from app.transcription.lease import JobLease, stuck_job_ids

pytestmark = pytest.mark.unit


class _LogRecorder:
    """Stands in for a module's structlog logger and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __getattr__(self, level: str):
        return lambda event, **kw: self.calls.append((level, event, kw))


class _Lock:
    """redis-py Lock stand-in. Each call takes the next scripted outcome of its method:
    an exception is raised, anything else returned."""

    def __init__(self, **outcomes) -> None:
        self.outcomes = {name: list(values) for name, values in outcomes.items()}
        self.calls: list[tuple[str, dict]] = []

    def _next(self, name: str, kw: dict):
        self.calls.append((name, kw))
        outcome = self.outcomes[name].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def acquire(self, **kw):
        return self._next("acquire", kw)

    def reacquire(self):
        return self._next("reacquire", {})

    def release(self):
        return self._next("release", {})


class _Redis:
    def __init__(self, lock: _Lock) -> None:
        self._lock = lock
        self.locks: list[tuple[str, dict]] = []

    def lock(self, name, **kw):
        self.locks.append((name, kw))
        return self._lock


class _Thread:
    """threading.Thread stand-in: records instead of running the heartbeat loop."""

    created: list[_Thread] = []

    def __init__(self, *, target, name, daemon) -> None:
        self.target, self.name, self.daemon = target, name, daemon
        self.started = False
        self.joined: list[float] = []
        _Thread.created.append(self)

    def start(self) -> None:
        self.started = True

    def join(self, timeout=None) -> None:
        self.joined.append(timeout)


class _Ticks:
    """The stop event as the heartbeat loop sees it: ``n`` ticks, then stopped."""

    def __init__(self, n: int) -> None:
        self.left = n
        self.timeouts: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.timeouts.append(timeout)
        if self.left:
            self.left -= 1
            return False
        return True


@pytest.fixture(autouse=True)
def fake_thread(monkeypatch):
    _Thread.created = []
    monkeypatch.setattr(lease, "threading", SimpleNamespace(Thread=_Thread, Event=threading.Event))
    return _Thread


@pytest.fixture
def log(monkeypatch) -> _LogRecorder:
    recorder = _LogRecorder()
    monkeypatch.setattr(lease, "log", recorder)
    return recorder


def _beat(held: JobLease, ticks: int) -> _Ticks:
    """Run the heartbeat loop for ``ticks`` ticks in this thread."""
    stop = _Ticks(ticks)
    held._stop = stop
    held._heartbeat()
    return stop


# ---- acquire / release ------------------------------------------------------------------
def test_lease_is_one_lock_per_job_with_ttl_and_a_holder_token(fake_thread):
    lock = _Lock(acquire=[True], release=[None])
    r = _Redis(lock)
    held = JobLease(r, "job-1")

    assert held.acquire() is True

    # Renewed from the heartbeat thread, hence not thread-local.
    assert r.locks == [
        (
            "lease:job-1",
            {"timeout": lease.LEASE_TTL, "sleep": lease.LEASE_POLL, "thread_local": False},
        ),
    ]
    name, kw = lock.calls[0]
    assert name == "acquire"
    # Waits out a dead holder's lease (TTL) plus two polls, then gives up.
    assert kw["blocking_timeout"] == lease.LEASE_TTL + 2 * lease.LEASE_POLL
    # The token names the holder: GET lease:<job_id> shows who runs a job.
    host, pid, nonce = kw["token"].rsplit(":", 2)
    assert (host, pid) == (socket.gethostname(), str(os.getpid()))
    assert re.fullmatch(r"[0-9a-f]{8}", nonce)
    [thread] = fake_thread.created
    assert (thread.name, thread.daemon, thread.started) == ("lease-job-1", True, True)
    assert thread.target == held._heartbeat  # the thread renews the lease

    held.release()
    assert held._stop.is_set()  # the heartbeat loop ends ...
    assert thread.joined == [lease.LEASE_POLL]  # ... before the lock is freed
    assert [c[0] for c in lock.calls] == ["acquire", "release"]


def test_live_holder_means_no_run_and_no_heartbeat(fake_thread):
    lock = _Lock(acquire=[False], release=[LockNotOwnedError("not ours")])
    held = JobLease(_Redis(lock), "job-1")

    assert held.acquire() is False
    assert fake_thread.created == []

    held.release()  # never taken: nothing to join, the other holder's lease stays
    assert [c[0] for c in lock.calls] == ["acquire", "release"]


def test_redis_down_at_start_runs_the_job_and_the_heartbeat_takes_the_lease(log):
    lock = _Lock(acquire=[RedisConnectionError("refused"), True], reacquire=[True])
    held = JobLease(_Redis(lock), "job-1")

    assert held.acquire() is True  # fail open, like the delivery counter
    assert log.calls == [("warning", "job_lease_unavailable", {"job_id": "job-1"})]

    _beat(held, 2)
    token = lock.calls[0][1]["token"]
    assert lock.calls[1:] == [("acquire", {"blocking": False, "token": token}), ("reacquire", {})]
    assert held._held is True


@pytest.mark.parametrize("error", [LockNotOwnedError("taken over"), RedisConnectionError("down")])
def test_release_never_raises(error):
    lock = _Lock(acquire=[True], release=[error])
    held = JobLease(_Redis(lock), "job-1")
    held.acquire()
    held.release()  # the TTL cleans up
    assert [c[0] for c in lock.calls] == ["acquire", "release"]


# ---- the heartbeat --------------------------------------------------------------------
def test_heartbeat_renews_the_held_lease_every_quarter_ttl(log):
    lock = _Lock(acquire=[True], reacquire=[True, True, True])
    held = JobLease(_Redis(lock), "job-1")
    held.acquire()

    stop = _beat(held, 3)

    assert [c[0] for c in lock.calls] == ["acquire", "reacquire", "reacquire", "reacquire"]
    assert stop.timeouts == [lease.LEASE_TTL / 4] * 4  # three ticks, then stopped
    assert log.calls == []


def test_transient_redis_error_is_retried_on_the_next_tick(log):
    lock = _Lock(acquire=[True], reacquire=[RedisConnectionError("timeout"), True])
    held = JobLease(_Redis(lock), "job-1")
    held.acquire()

    _beat(held, 2)

    assert [c[0] for c in lock.calls] == ["acquire", "reacquire", "reacquire"]
    assert held._held is True  # still ours: renewing, not retaking
    assert log.calls == []


def test_lapsed_lease_is_logged_and_retaken_on_the_next_tick(log):
    lock = _Lock(
        acquire=[True, True],
        reacquire=[LockNotOwnedError("expired"), True],
    )
    held = JobLease(_Redis(lock), "job-1")
    held.acquire()
    token = lock.calls[0][1]["token"]

    _beat(held, 3)

    assert lock.calls[1:] == [
        ("reacquire", {}),
        ("acquire", {"blocking": False, "token": token}),  # same holder token
        ("reacquire", {}),
    ]
    assert log.calls == [("warning", "job_lease_lost", {"job_id": "job-1"})]
    assert held._held is True


def test_lease_still_taken_by_another_is_tried_again(log):
    # Lapsed and taken by a redelivered copy: keep trying without blocking the job.
    lock = _Lock(acquire=[True, False, False], reacquire=[LockNotOwnedError("expired")])
    held = JobLease(_Redis(lock), "job-1")
    held.acquire()

    _beat(held, 3)

    assert [c[0] for c in lock.calls] == ["acquire", "reacquire", "acquire", "acquire"]
    assert held._held is False
    assert log.calls == [("warning", "job_lease_lost", {"job_id": "job-1"})]  # logged once


# ---- stuck jobs -------------------------------------------------------------------------
class _Pipeline:
    def __init__(self, held: dict[str, int]) -> None:
        self.held = held
        self.queued: list[str] = []

    def exists(self, key: str) -> None:
        self.queued.append(key)

    def execute(self) -> list[int]:
        return [self.held.get(key, 0) for key in self.queued]


class _PipelineRedis:
    def __init__(self, held: dict[str, int]) -> None:
        self.pipelines: list[tuple[_Pipeline, dict]] = []
        self._held = held

    def pipeline(self, **kw) -> _Pipeline:
        pipe = _Pipeline(self._held)
        self.pipelines.append((pipe, kw))
        return pipe


def test_no_running_jobs_means_no_redis_round_trip():
    r = _PipelineRedis({})
    assert stuck_job_ids(r, iter(())) == []
    assert r.pipelines == []


def test_running_jobs_without_a_lease_are_stuck():
    r = _PipelineRedis({"lease:alive": 1})
    ids = (job_id for job_id in ["lost-1", "alive", "lost-2"])  # any iterable, read once
    assert stuck_job_ids(r, ids) == ["lost-1", "lost-2"]
    [(pipe, kw)] = r.pipelines
    assert kw == {"transaction": False}  # one round trip, no MULTI
    assert pipe.queued == ["lease:lost-1", "lease:alive", "lease:lost-2"]
