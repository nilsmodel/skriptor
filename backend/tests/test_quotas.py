"""Per-user quotas: unfinished-job cap, hourly upload/job windows, batch_size cap,
issued-key binding for proxy uploads. Admins are exempt from the quotas."""

from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.models import AppRole, JobStatus

pytestmark = pytest.mark.asyncio

UPLOADS = settings.minio_bucket_uploads


async def _issued_key(client, csrf_headers, fake_minio) -> str:
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    assert r.status_code == 200, r.text
    key = r.json()["object_key"]
    fake_minio.set_size(UPLOADS, key, 2048)
    return key


async def _create(client, csrf_headers, key, headers=None, **extra):
    return await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny", **extra},
        headers=headers or csrf_headers(client),
    )


async def test_active_job_cap_429_terminal_jobs_do_not_count(
    client, create_user, create_job, login, csrf_headers, fake_minio, fake_celery, monkeypatch
):
    monkeypatch.setattr(settings, "max_active_jobs_per_user", 2)
    user = create_user()
    for st in (JobStatus.succeeded, JobStatus.failed, JobStatus.canceled, JobStatus.running):
        create_job(user, status=st)
    await login(client, user)

    key = await _issued_key(client, csrf_headers, fake_minio)
    assert (await _create(client, csrf_headers, key)).status_code == 201

    # Two unfinished jobs now: new uploads and new jobs are both refused.
    r = await client.post("/api/uploads", json={"filename": "b.wav"}, headers=csrf_headers(client))
    assert r.status_code == 429
    r = await _create(client, csrf_headers, key)
    assert r.status_code == 429
    assert "unerledigte Aufträge" in r.json()["detail"]
    assert len(fake_celery.sent) == 1


async def test_idempotent_replay_not_blocked_by_cap(
    client, create_user, login, csrf_headers, fake_minio, fake_celery, monkeypatch
):
    monkeypatch.setattr(settings, "max_active_jobs_per_user", 1)
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers, fake_minio)
    hdr = csrf_headers(client, extra={"Idempotency-Key": "k-1"})
    r1 = await _create(client, csrf_headers, key, headers=hdr)
    r2 = await _create(client, csrf_headers, key, headers=hdr)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    assert len(fake_celery.sent) == 1


async def test_upload_rate_limit_429(client, create_user, login, csrf_headers, monkeypatch):
    monkeypatch.setattr(settings, "upload_rate_per_hour", 2)
    user = create_user()
    await login(client, user)
    codes = [
        (
            await client.post(
                "/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client)
            )
        ).status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


async def test_job_rate_limit_429(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "job_rate_per_hour", 1)
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers, fake_minio)
    assert (await _create(client, csrf_headers, key)).status_code == 201
    r = await _create(client, csrf_headers, key)
    assert r.status_code == 429
    assert "Stündliches Limit" in r.json()["detail"]


async def test_batch_size_capped_for_users(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "user_max_batch_size", 16)
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers, fake_minio)
    r = await _create(client, csrf_headers, key, batch_size=64)
    assert r.status_code == 201, r.text
    assert r.json()["params"]["batch_size"] == 16


async def test_batch_size_unset_is_left_to_the_worker(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    # The API must not freeze its own default into the job (the web UI never sends
    # batch_size): None => the worker's WHISPERX_BATCH_SIZE applies at run time.
    monkeypatch.setattr(settings, "whisperx_batch_size", 3)
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers, fake_minio)
    r = await _create(client, csrf_headers, key)
    assert r.status_code == 201, r.text
    assert r.json()["params"]["batch_size"] is None


async def test_admin_is_exempt_from_quotas(
    client, create_user, create_job, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "max_active_jobs_per_user", 1)
    monkeypatch.setattr(settings, "job_rate_per_hour", 1)
    monkeypatch.setattr(settings, "upload_rate_per_hour", 1)
    admin = create_user(role=AppRole.admin)
    create_job(admin, status=JobStatus.queued)
    await login(client, admin)
    for _ in range(2):
        key = await _issued_key(client, csrf_headers, fake_minio)
        r = await _create(client, csrf_headers, key, batch_size=64)
        assert r.status_code == 201, r.text
        assert r.json()["params"]["batch_size"] == 64


async def test_proxy_blob_put_requires_issued_key(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    user = create_user()
    await login(client, user)
    forged = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    r = await client.put(
        "/api/uploads/blob", params={"key": forged}, content=b"x", headers=csrf_headers(client)
    )
    assert r.status_code == 403
    key = (
        await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    ).json()["object_key"]
    r = await client.put(
        "/api/uploads/blob", params={"key": key}, content=b"x", headers=csrf_headers(client)
    )
    assert r.status_code == 204
    assert [k for _, k, _ in fake_minio.fput_calls] == [key]
