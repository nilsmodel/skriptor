"""Long jobs and broker redelivery: the visibility timeout outlasts the hard time limit,
a run lease keeps a redelivered copy of a live job from running twice, and a running
job whose worker is gone (no lease) is detected and can be marked failed."""

from __future__ import annotations

import time
import uuid

import pytest
import redis

from app.db import SyncSessionLocal
from app.manage import _ERR_WORKER_LOST, main
from app.models import Job, JobStatus
from app.redis_client import sync_control_redis
from app.transcription import lease, tasks
from app.transcription.celery_app import celery_app
from app.transcription.lease import JobLease, lease_key


@pytest.fixture
def fast_lease(monkeypatch):
    """Lease lifetime of 1 s (renewed every 0.25 s) and 0.1 s between attempts."""
    monkeypatch.setattr(lease, "LEASE_TTL", 1)
    monkeypatch.setattr(lease, "LEASE_POLL", 0.1)


@pytest.fixture
def runs(monkeypatch) -> list[str]:
    """Record the job ids that get past the lease instead of running the pipeline."""
    seen: list[str] = []
    monkeypatch.setattr(tasks, "_run", lambda job_id: seen.append(job_id) or "succeeded")
    return seen


# ---- Celery configuration -------------------------------------------------
@pytest.mark.unit
def test_visibility_timeout_outlasts_the_hard_time_limit():
    # kombu's Redis default (1 h) would put a job that is still running back into the queue.
    conf = celery_app.conf
    vt = conf.broker_transport_options["visibility_timeout"]
    max_wait = lease.LEASE_TTL + 2 * lease.LEASE_POLL
    assert vt > conf.task_time_limit + max_wait
    assert conf.task_time_limit > conf.task_soft_time_limit
    assert conf.worker_cancel_long_running_tasks_on_connection_loss is False
    with celery_app.connection_for_write() as conn:  # lazy: does not connect
        assert conn.transport_options["visibility_timeout"] == vt


# ---- Run lease ----------------------------------------------------------------
def test_copy_of_a_live_run_gives_up(fast_lease, runs):
    holder = JobLease(sync_control_redis(), "job-live")
    assert holder.acquire()
    try:
        # The copy waits longer than one lease lifetime; the heartbeat outlasts it.
        assert tasks.transcribe.run("job-live") == "skipped"
        assert sync_control_redis().get(lease_key("job-live")) is not None
    finally:
        holder.release()
    assert runs == []
    assert sync_control_redis().get(lease_key("job-live")) is None


def test_redelivery_takes_over_a_dead_holders_lease(fast_lease, runs):
    # A hard-killed worker left its lease behind and no longer renews it.
    sync_control_redis().set(lease_key("job-dead"), "crashed", px=500)
    assert tasks.transcribe.run("job-dead") == "succeeded"
    assert runs == ["job-dead"]
    assert sync_control_redis().get(lease_key("job-dead")) is None  # released after the run


def test_heartbeat_retakes_a_lapsed_lease(fast_lease):
    r = sync_control_redis()
    held = JobLease(r, "job-lapsed")
    assert held.acquire()
    try:
        token = r.get(lease_key("job-lapsed"))
        r.delete(lease_key("job-lapsed"))  # lapsed, e.g. during a Redis outage
        # One tick notices the loss, the next retakes the lease (0.25 s apart); a busy
        # machine may delay them, so wait for the outcome instead of a fixed time.
        deadline = time.monotonic() + 5
        while r.get(lease_key("job-lapsed")) != token and time.monotonic() < deadline:
            time.sleep(0.05)
        assert r.get(lease_key("job-lapsed")) == token  # running jobs must not look stuck
    finally:
        held.release()


def test_release_never_frees_another_holders_lease():
    r = sync_control_redis()
    first = JobLease(r, "job-taken")
    assert first.acquire()
    r.set(lease_key("job-taken"), "other-worker")  # lapsed and taken over meanwhile
    first.release()
    assert r.get(lease_key("job-taken")) == "other-worker"


@pytest.mark.unit
def test_runs_without_redis():
    # Fail open, like the delivery counter: an unreachable Redis does not stop jobs.
    down = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.5)
    held = JobLease(down, "job-1")
    assert held.acquire()
    held.release()


# ---- Stuck jobs -------------------------------------------------------------------
def _job(job_id) -> Job:
    with SyncSessionLocal() as db:
        return db.get(Job, uuid.UUID(str(job_id)))


def test_stuck_jobs_lists_running_jobs_without_a_lease(create_user, create_job, capsys):
    user = create_user()
    lost = create_job(user, status=JobStatus.running)
    alive = create_job(user, status=JobStatus.running)
    create_job(user, status=JobStatus.queued)
    sync_control_redis().set(lease_key(alive.id_str), "worker-1", ex=60)

    assert main(["stuck-jobs"]) == 1
    out = capsys.readouterr().out
    assert lost.id_str in out and alive.id_str not in out
    assert "1 stuck job(s)" in out
    assert _job(lost.id).status == JobStatus.running  # listing changes nothing


def test_stuck_jobs_fail_marks_them_failed(create_user, create_job):
    user = create_user()
    lost = create_job(user, status=JobStatus.running)
    alive = create_job(user, status=JobStatus.running)
    sync_control_redis().set(lease_key(alive.id_str), "worker-1", ex=60)

    assert main(["stuck-jobs", "--fail"]) == 0
    job = _job(lost.id)
    assert (job.status, job.stage, job.error) == (JobStatus.failed, "failed", _ERR_WORKER_LOST)
    assert job.finished_at is not None
    assert _job(alive.id).status == JobStatus.running
    assert sync_control_redis().get(lease_key(lost.id_str)) is None  # CLI freed its claim
    assert main(["stuck-jobs"]) == 0


def test_late_redelivery_of_a_failed_stuck_job_is_skipped(create_user, create_job):
    user = create_user()
    lost = create_job(user, status=JobStatus.running)
    assert main(["stuck-jobs", "--fail"]) == 0
    # The broker brings the message back after its visibility timeout: no re-run.
    assert tasks.transcribe.run(lost.id_str) == "skipped"
    assert _job(lost.id).status == JobStatus.failed


@pytest.mark.asyncio
async def test_metrics_count_stuck_jobs(client, create_user, create_job):
    user = create_user()
    create_job(user, status=JobStatus.running)
    alive = create_job(user, status=JobStatus.running)
    sync_control_redis().set(lease_key(alive.id_str), "worker-1", ex=60)

    resp = await client.get("/api/metrics")
    assert resp.status_code == 200
    assert "whisperx_jobs_stuck 1.0" in resp.text
