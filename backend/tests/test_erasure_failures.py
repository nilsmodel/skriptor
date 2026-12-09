"""Account erasure when its helpers fail (app/privacy/erasure.py): an unknown
account, Redis or the broker down after phase 1 committed (the account is locked
out all the same, and its jobs are stopped even when its sessions cannot be
ended), a cancel flag that cannot be set again in phase 2, sessions that cannot
be ended in phase 2 (the erasure stays pending, nothing is deleted), rate-limit
counters that cannot be removed, and one broken account among the pending
erasures. Each failure is logged."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.audit import USER_DELETED, USER_DELETION_REQUESTED
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AuditEvent, Job, JobStatus, User
from app.privacy import erasure
from app.redis_client import sync_control_redis
from tests.log_recorder import LogRecorder, record_log

UPLOADS = settings.minio_bucket_uploads
NOW = datetime.now(UTC)


def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _job(job_id) -> Job | None:
    with SyncSessionLocal() as db:
        return db.get(Job, job_id)


def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt.order_by(AuditEvent.ts)).scalars())


def _running_job(create_job, user):
    job = create_job(user, status=JobStatus.running)
    with SyncSessionLocal() as db:
        db.get(Job, job.id).started_at = NOW - timedelta(minutes=5)
        db.commit()
    return job


def _down(*args) -> None:
    raise RedisConnectionError("Connection refused")


@pytest.fixture
def log(monkeypatch) -> LogRecorder:
    return record_log(monkeypatch, erasure)


def test_an_unknown_account_cannot_be_marked_for_erasure():
    with pytest.raises(erasure.UserNotFound):
        erasure.request_user_erasure(uuid.uuid4(), by="admin")
    assert _audit(USER_DELETION_REQUESTED) == []


@pytest.mark.asyncio
async def test_phase_one_locks_the_account_out_while_redis_is_down(
    client, login, create_user, create_job, monkeypatch, log
):
    user = create_user()
    queued = create_job(user, status=JobStatus.queued)
    assert (await login(client, user)).status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 200
    monkeypatch.setattr(erasure, "request_cancel_sync", _down)

    assert erasure.request_user_erasure(user.id, by="admin") == 0

    # Committed before the best-effort part: locked out, the queued job canceled.
    row = _user(user.id)
    assert row.disabled is True and row.deletion_requested_at is not None
    assert _job(queued.id).status == JobStatus.canceled
    (requested,) = _audit(USER_DELETION_REQUESTED)
    assert requested.detail["jobs_canceled"] == 1
    assert (
        "warning",
        "erasure_stop_failed",
        {"user_id": user.id_str, "error": "Connection refused"},
    ) in log.calls
    # The open session gets no further: every request checks the account.
    assert (await client.get("/api/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_phase_one_stops_the_jobs_even_when_the_sessions_cannot_be_ended(
    client, login, create_user, create_job, fake_celery, monkeypatch, log
):
    user = create_user()
    running = _running_job(create_job, user)
    queued = create_job(user, status=JobStatus.queued)
    assert (await login(client, user)).status_code == 200
    monkeypatch.setattr(erasure, "destroy_all_user_sessions_sync", _down)

    assert erasure.request_user_erasure(user.id, by="admin") == 1

    # The worker stops at its next stage; the queued job never starts.
    control = sync_control_redis()
    assert control.exists(f"cancel:{running.id_str}", f"cancel:{queued.id_str}") == 2
    assert sorted(fake_celery.revoked) == sorted([running.id_str, queued.id_str])
    assert (
        "warning",
        "erasure_stop_failed",
        {"user_id": user.id_str, "error": "Connection refused"},
    ) in log.calls
    # The session was not ended, and still gets no further.
    assert (await client.get("/api/auth/me")).status_code == 401


def test_phase_two_waits_for_a_running_job_even_without_redis(
    create_user, create_job, fake_minio, monkeypatch, log
):
    user = create_user()
    _running_job(create_job, user)
    erasure.request_user_erasure(user.id, by="admin")
    monkeypatch.setattr(erasure, "request_cancel_sync", _down)

    result = erasure.finish_user_erasure(user.id)

    assert (result.done, result.reason, result.jobs) == (False, "active_jobs", 1)
    assert _user(user.id) is not None
    assert fake_minio.removed_prefixes == []
    assert (
        "warning",
        "erasure_cancel_failed",
        {"user_id": user.id_str, "error": "Connection refused"},
    ) in log.calls


def test_phase_two_with_redis_down_while_ending_sessions_stays_pending(
    create_user, create_job, fake_minio, monkeypatch, log
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    fake_minio.put_object(UPLOADS, job.input_key)
    erasure.request_user_erasure(user.id, by="admin")
    monkeypatch.setattr(erasure, "destroy_all_user_sessions_sync", _down)

    result = erasure.finish_user_erasure(user.id)

    # Like an object storage error: rolled back, tried again by a later run.
    assert (result.done, result.reason) == (False, "storage")
    row = _user(user.id)
    assert row is not None and row.deletion_requested_at is not None
    assert _job(job.id) is not None
    assert fake_minio.removed_prefixes == []
    assert fake_minio.keys(UPLOADS) == [job.input_key]
    assert _audit(USER_DELETED) == []
    assert (
        "warning",
        "erasure_storage_failed",
        {"user_id": user.id_str, "error": "Connection refused"},
    ) in log.calls


class _DownRedis:
    def scan_iter(self, *args, **kwargs):
        raise RedisConnectionError("Connection refused")

    def delete(self, *keys):
        raise RedisConnectionError("Connection refused")


def test_counters_left_behind_do_not_undo_the_erasure(create_user, monkeypatch, log):
    user = create_user()
    monkeypatch.setattr(erasure, "sync_ratelimit_redis", lambda: _DownRedis())

    result = erasure.erase_user(user.id, by="admin")

    # They expire on their own; the account is gone.
    assert result.done is True
    assert _user(user.id) is None
    assert len(_audit(USER_DELETED)) == 1
    assert (
        "warning",
        "erasure_counters_left",
        {"user_id": user.id_str, "error": "Connection refused"},
    ) in log.calls


def test_one_broken_account_does_not_stop_the_pending_erasures(create_user, monkeypatch, log):
    broken = create_user(deletion_requested_at=NOW - timedelta(days=2), disabled=True)
    fine = create_user(deletion_requested_at=NOW - timedelta(days=1), disabled=True)
    real_destroy = erasure.destroy_all_user_sessions_sync

    def destroy(user_id: str) -> None:
        if user_id == broken.id_str:
            raise KeyError("session index in an unexpected state")
        real_destroy(user_id)

    monkeypatch.setattr(erasure, "destroy_all_user_sessions_sync", destroy)

    assert erasure.finish_pending_erasures() == {"finished": 1, "pending": 1}

    assert _user(broken.id) is not None  # rolled back, tried again next time
    assert _user(fine.id) is None
    assert ("exception", "erasure_finish_failed", {"user_id": broken.id_str}) in log.calls
