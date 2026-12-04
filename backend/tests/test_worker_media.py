"""T87-09: source media deleted when the job ends (decision D7), one job per upload,
single-use proxy upload URLs, leftover temporary files."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.config import settings
from app.db import SyncSessionLocal
from app.models import Job, JobStatus, RuntimeSettings
from app.privacy import retention
from app.storage import minio_client
from app.tempfiles import sweep_stale
from app.transcription import tasks

UPLOADS = settings.minio_bucket_uploads


def _retention(**values) -> None:
    """Set the stored retention policy (the test harness seeds mode dry_run)."""
    columns = {f"retention_{k}": v for k, v in values.items()}
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**columns))
        db.commit()


def _job(job_id) -> Job:
    with SyncSessionLocal() as db:
        return db.get(Job, job_id)


def _stored_job(create_user, create_job, fake_minio, *, status=JobStatus.succeeded, **kw):
    user = create_user()
    job = create_job(user, status=status, finished_at=datetime.now(UTC), **kw)
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    return user, job


# ---- the shared purge (retention.purge_media_on_completion) ----------------------------
@pytest.mark.parametrize("status", [JobStatus.succeeded, JobStatus.failed, JobStatus.canceled])
def test_media_of_an_ended_job_is_deleted_when_retention_is_active(
    create_user, create_job, fake_minio, status
):
    _retention(mode="on")
    _, job = _stored_job(create_user, create_job, fake_minio, status=status)
    assert retention.purge_media_on_completion(job.id) is True
    assert fake_minio.keys(UPLOADS) == []
    assert (UPLOADS, job.input_key.rsplit("/", 1)[0] + "/") in fake_minio.removed_prefixes
    assert _job(job.id).media_purged_at is not None


@pytest.mark.parametrize("mode", ["dry_run", "off"])
def test_nothing_is_deleted_in_preview_or_off(create_user, create_job, fake_minio, mode):
    # Same rule as every time-based step: only mode "on" deletes (decision D3).
    _retention(mode=mode)
    _, job = _stored_job(create_user, create_job, fake_minio)
    assert retention.purge_media_on_completion(job.id) is False
    assert fake_minio.keys(UPLOADS) == [job.input_key]
    assert _job(job.id).media_purged_at is None


def test_nothing_is_deleted_when_the_policy_keeps_media(create_user, create_job, fake_minio):
    _retention(mode="on", media_delete_on_completion=False)
    _, job = _stored_job(create_user, create_job, fake_minio)
    assert retention.purge_media_on_completion(job.id) is False
    assert fake_minio.keys(UPLOADS) == [job.input_key]


def test_preview_required_after_an_upgrade_blocks_it(create_user, create_job, fake_minio):
    _retention(mode="on", preview_required=True)
    _, job = _stored_job(create_user, create_job, fake_minio)
    assert retention.purge_media_on_completion(job.id) is False
    assert fake_minio.keys(UPLOADS) == [job.input_key]


@pytest.mark.parametrize("status", [JobStatus.pending, JobStatus.queued, JobStatus.running])
def test_unfinished_job_keeps_its_media(create_user, create_job, fake_minio, status):
    _retention(mode="on")
    _, job = _stored_job(create_user, create_job, fake_minio, status=status)
    assert retention.purge_media_on_completion(job.id) is False
    assert fake_minio.keys(UPLOADS) == [job.input_key]


def test_upload_shared_with_an_unfinished_job_stays(create_user, create_job, fake_minio):
    # Jobs from before the one-job-per-upload rule may share an upload.
    _retention(mode="on")
    user, job = _stored_job(create_user, create_job, fake_minio)
    other = create_job(user, status=JobStatus.queued, input_key=job.input_key)
    assert retention.purge_media_on_completion(job.id) is False
    assert fake_minio.keys(UPLOADS) == [job.input_key]
    # Once the other job has ended too, both are marked.
    with SyncSessionLocal() as db:
        db.get(Job, other.id).status = JobStatus.failed
        db.commit()
    assert retention.purge_media_on_completion(job.id) is True
    assert _job(job.id).media_purged_at is not None
    assert _job(other.id).media_purged_at is not None


def test_storage_error_keeps_the_mark_unset_for_the_retention_run(
    create_user, create_job, fake_minio
):
    _retention(mode="on")
    user, job = _stored_job(create_user, create_job, fake_minio)
    fake_minio.fail_prefixes.add(f"uploads/{user.id}/")
    with pytest.raises(minio_client.StorageError):
        retention.purge_media_on_completion(job.id)
    assert _job(job.id).media_purged_at is None
    # The run's media step picks it up after the grace period.
    fake_minio.fail_prefixes.clear()
    with SyncSessionLocal() as db:
        db.get(Job, job.id).finished_at = datetime.now(UTC) - timedelta(minutes=11)
        db.commit()
    result = retention.run_retention(trigger="cli")
    assert result is not None and result.counts["media"] == 1
    assert fake_minio.keys(UPLOADS) == []


def test_already_purged_or_missing_job_is_a_no_op(create_user, create_job, fake_minio):
    _retention(mode="on")
    _, job = _stored_job(create_user, create_job, fake_minio, media_purged_at=datetime.now(UTC))
    assert retention.purge_media_on_completion(job.id) is False
    assert retention.purge_media_on_completion(uuid.uuid4()) is False
    assert fake_minio.removed_prefixes == []


# ---- the worker's hooks -------------------------------------------------------------------
def test_worker_deletes_the_media_after_success(create_user, create_job, fake_minio):
    _retention(mode="on")
    user = create_user()
    job = create_job(user, status=JobStatus.running)
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    assert tasks._finalize_success(job.id_str, "de", []) is True
    assert fake_minio.keys(UPLOADS) == []
    assert _job(job.id).media_purged_at is not None


@pytest.mark.parametrize("status", [JobStatus.failed, JobStatus.canceled])
def test_worker_deletes_the_media_after_failure_or_cancel(
    create_user, create_job, fake_minio, status
):
    _retention(mode="on")
    user = create_user()
    job = create_job(user, status=JobStatus.running)
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    tasks._finalize(job.id_str, status, "x")
    assert fake_minio.keys(UPLOADS) == []


def test_canceled_before_start_and_poison_pill_delete_the_media(
    create_user, create_job, fake_minio, monkeypatch
):
    _retention(mode="on")
    user = create_user()
    canceled = create_job(user, status=JobStatus.queued)
    fake_minio.put_object(UPLOADS, canceled.input_key, b"audio")
    monkeypatch.setattr(tasks, "cancel_requested_sync", lambda job_id: True)
    assert tasks._begin(canceled.id_str) is None
    assert _job(canceled.id).status == JobStatus.canceled
    assert fake_minio.keys(UPLOADS) == []

    crashing = create_job(user, status=JobStatus.queued)
    fake_minio.put_object(UPLOADS, crashing.input_key, b"audio")
    monkeypatch.setattr(tasks, "cancel_requested_sync", lambda job_id: False)
    from app.redis_client import sync_control_redis

    sync_control_redis().set(f"deliv:{crashing.id_str}", tasks._MAX_DELIVERIES)
    assert tasks._begin(crashing.id_str) is None
    assert _job(crashing.id).status == JobStatus.failed
    assert fake_minio.keys(UPLOADS) == []


def test_redelivered_ended_job_deletes_leftover_media(create_user, create_job, fake_minio):
    # The worker died after recording the end but before deleting the media.
    _retention(mode="on")
    _, job = _stored_job(create_user, create_job, fake_minio)
    assert tasks._begin(job.id_str) is None
    assert _job(job.id).status == JobStatus.succeeded  # never run again
    assert fake_minio.keys(UPLOADS) == []


def test_media_purge_failure_never_fails_the_task(create_user, create_job, fake_minio, monkeypatch):
    _retention(mode="on")
    user = create_user()
    job = create_job(user, status=JobStatus.running)
    fake_minio.put_object(UPLOADS, job.input_key, b"audio")
    fake_minio.fail_prefixes.add(f"uploads/{user.id}/")
    assert tasks._finalize_success(job.id_str, "de", []) is True
    assert _job(job.id).status == JobStatus.succeeded
    assert _job(job.id).media_purged_at is None


# ---- one job per upload; single-use proxy upload URLs ------------------------------------
@pytest.mark.asyncio
async def test_a_second_job_on_the_same_upload_is_refused(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    await login(client, user)
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    key = r.json()["object_key"]
    fake_minio.set_size(UPLOADS, key, 2048)
    body = {"object_key": key, "model": "tiny", "original_filename": "a.wav"}

    first = await client.post("/api/jobs", json=body, headers=csrf_headers(client))
    assert first.status_code == 201, first.text
    second = await client.post("/api/jobs", json=body, headers=csrf_headers(client))
    assert second.status_code == 409
    assert "bereits" in second.json()["detail"]
    assert len(fake_celery.sent) == 1

    # A replay with the same Idempotency-Key still answers with its job.
    r = await client.post("/api/uploads", json={"filename": "b.wav"}, headers=csrf_headers(client))
    key_b = r.json()["object_key"]
    fake_minio.set_size(UPLOADS, key_b, 2048)
    body_b = {**body, "object_key": key_b}
    headers = csrf_headers(client, extra={"Idempotency-Key": "k-2"})
    a = await client.post("/api/jobs", json=body_b, headers=headers)
    b = await client.post("/api/jobs", json=body_b, headers=headers)
    assert a.status_code == b.status_code == 201
    assert a.json()["id"] == b.json()["id"]


@pytest.mark.asyncio
async def test_concurrent_jobs_on_one_upload_create_only_one(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    import asyncio

    from httpx import ASGITransport, AsyncClient

    from app.main import app

    user = create_user()
    await login(client, user)
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    key = r.json()["object_key"]
    fake_minio.set_size(UPLOADS, key, 2048)
    body = {"object_key": key, "model": "tiny"}

    async def _post():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver", cookies=client.cookies
        ) as c:
            return await c.post("/api/jobs", json=body, headers=csrf_headers(client))

    results = await asyncio.gather(*(_post() for _ in range(4)))
    assert sorted(r.status_code for r in results) == [201, 409, 409, 409]
    with SyncSessionLocal() as db:
        from sqlalchemy import func, select

        n = db.execute(select(func.count()).select_from(Job).where(Job.input_key == key))
        assert n.scalar_one() == 1


@pytest.mark.asyncio
async def test_proxy_upload_url_works_once(client, create_user, login, csrf_headers, monkeypatch):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    user = create_user()
    await login(client, user)
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    url = r.json()["upload_url"]
    first = await client.put(url, content=b"RIFF" * 16, headers=csrf_headers(client))
    assert first.status_code == 204
    # A second PUT could put the recording back after retention deleted it.
    second = await client.put(url, content=b"RIFF" * 16, headers=csrf_headers(client))
    assert second.status_code == 403


# ---- notifications go only where they are wanted (T87-12) -------------------------------
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, True),
        ({"notify_on_completion": False}, False),
        ({"email_verified": False}, False),
        ({"email": "sub-123@sso.local"}, False),
        ({"disabled": True}, False),
        ({"deletion_requested_at": datetime(2026, 1, 1, tzinfo=UTC)}, False),
    ],
)
def test_collect_notify_respects_the_account(
    create_user, create_job, monkeypatch, change, expected
):
    from app.models import User

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    with SyncSessionLocal() as db:
        u = db.get(User, user.id)
        for k, v in change.items():
            setattr(u, k, v)
        if "deletion_requested_at" in change:
            u.deletion_requested_by = "admin"
        db.commit()
        notify = tasks._collect_notify(db, db.get(Job, job.id), "succeeded")
    assert (notify is not None) is expected
    if expected:
        assert notify == {"email": user.email, "filename": "audio.wav"}


# ---- leftover temporary files -------------------------------------------------------------
@pytest.mark.unit
def test_sweep_removes_only_old_tmp_files(tmp_path):
    now = time.time()
    old, fresh = tmp_path / "tmpold.wav", tmp_path / "tmpfresh.wav"
    other, cache = tmp_path / "model.bin", tmp_path / "tmpcache"
    for f in (old, fresh, other):
        f.write_bytes(b"x")
    cache.mkdir()
    (cache / "tmpinner").write_bytes(b"x")
    link = tmp_path / "tmplink"
    link.symlink_to(other)
    for path in (old, other, cache, link):
        os.utime(path, (now - 7200, now - 7200), follow_symlinks=False)

    assert sweep_stale(str(tmp_path), 3600, now=now) == 1
    assert not old.exists()
    assert fresh.exists() and other.exists() and cache.exists() and link.is_symlink()
    assert (cache / "tmpinner").exists()


@pytest.mark.unit
def test_sweep_of_a_missing_directory_is_harmless(tmp_path):
    assert sweep_stale(str(tmp_path / "nope"), 0) == 0


@pytest.mark.unit
def test_worker_start_sweeps_tmpdir_beyond_the_hard_time_limit(tmp_path, monkeypatch):
    seen: dict = {}
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tasks, "sweep_stale", lambda d, age: seen.update(dir=d, age=age))
    monkeypatch.setattr(tasks.model_cache, "warm_default", lambda: None)
    tasks._on_worker_init()
    assert seen == {"dir": str(tmp_path), "age": settings.task_time_limit_seconds + 3600}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_api_start_sweeps_the_upload_staging_dir(tmp_path, monkeypatch):
    from app import main, tempfiles

    stale = tmp_path / "tmpupload"
    stale.write_bytes(b"x")
    old = time.time() - tempfiles.UPLOAD_TMP_MAX_AGE - 60
    os.utime(stale, (old, old))
    monkeypatch.setattr(tempfiles, "UPLOAD_TMPDIR", str(tmp_path))

    async def _no_bootstrap():
        return None

    from app.auth import bootstrap

    monkeypatch.setattr(bootstrap, "bootstrap_admin", _no_bootstrap)
    monkeypatch.setattr(main, "configure_logging", lambda: None)

    class _Engine:
        async def dispose(self):
            return None

    monkeypatch.setattr(main, "async_engine", _Engine())
    async with main.lifespan(main.app):
        assert not stale.exists()
