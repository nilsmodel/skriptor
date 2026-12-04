"""Deleting a job removes its objects before its row (T43): a storage failure
keeps the job instead of leaving files without a job that points at them, an
upload another job still uses is kept, and transcripts a worker uploads after
the job was deleted are removed again."""

from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.db import SyncSessionLocal
from app.models import Job, JobStatus
from app.transcription import tasks

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts


def _job_exists(job_id) -> bool:
    with SyncSessionLocal() as db:
        return db.get(Job, job_id) is not None


@pytest.mark.asyncio
async def test_delete_removes_exactly_the_jobs_objects(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    other = create_job(user, status=JobStatus.succeeded)
    fake_minio.put_object(UPLOADS, job.input_key)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user.id}/{job.id}/result.txt")
    fake_minio.put_object(UPLOADS, other.input_key)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user.id}/{other.id}/result.txt")
    await login(client, user)

    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert not _job_exists(job.id)
    assert fake_minio.keys(UPLOADS) == [other.input_key]
    assert fake_minio.keys(TRANSCRIPTS) == [f"transcripts/{user.id}/{other.id}/result.txt"]


@pytest.mark.asyncio
async def test_storage_failure_keeps_the_job(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user.id}/{job.id}/result.txt")
    fake_minio.fail_prefixes = {f"transcripts/{user.id}/"}
    await login(client, user)

    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 503
    assert "Speicher" in r.json()["detail"]
    assert _job_exists(job.id)

    fake_minio.fail_prefixes = set()
    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert fake_minio.keys(TRANSCRIPTS) == []


@pytest.mark.asyncio
async def test_upload_used_by_another_job_is_kept(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    shared_key = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    first = create_job(user, status=JobStatus.succeeded, input_key=shared_key)
    second = create_job(user, status=JobStatus.queued, input_key=shared_key)
    fake_minio.put_object(UPLOADS, shared_key)
    await login(client, user)

    r = await client.delete(f"/api/jobs/{first.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert fake_minio.keys(UPLOADS) == [shared_key]  # the queued job still needs it
    assert (TRANSCRIPTS, f"transcripts/{user.id}/{first.id}/") in fake_minio.removed_prefixes

    r = await client.delete(f"/api/jobs/{second.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert fake_minio.keys(UPLOADS) == []


@pytest.mark.asyncio
async def test_unexpected_media_key_is_not_used_as_a_deletion_prefix(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job = create_job(user, status=JobStatus.failed, input_key="uploads/source.wav")
    fake_minio.put_object(UPLOADS, "uploads/elsewhere/x/source.wav")
    await login(client, user)
    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204
    assert fake_minio.keys(UPLOADS) == ["uploads/elsewhere/x/source.wav"]


# ---- worker side (unit) ----------------------------------------------------------
@pytest.mark.unit
def test_worker_removes_transcripts_of_a_job_deleted_while_it_ran(monkeypatch, fake_minio):
    user_id, job_id = str(uuid.uuid4()), str(uuid.uuid4())
    late = f"transcripts/{user_id}/{job_id}/result.txt"
    monkeypatch.setattr(
        tasks,
        "_begin",
        lambda jid: {
            "params": {"output_formats": ["txt"]},
            "user_id": user_id,
            "input_key": f"uploads/{user_id}/u/source.wav",
        },
    )
    monkeypatch.setattr(tasks, "_download_with_retry", lambda key, dest, attempts=3: None)
    # Progress updates write the job row; a unit test has no database.
    monkeypatch.setattr(tasks, "_update", lambda *a, **k: None)
    monkeypatch.setattr(tasks.validate, "probe_duration", lambda path: 1.0)
    monkeypatch.setattr(tasks.pipeline, "run", lambda *a, **k: ({"segments": []}, "de"))
    monkeypatch.setattr(tasks.model_cache, "release_transient_memory", lambda: None)

    def _upload(result, path, *, user_id, job_id, formats):
        fake_minio.put_object(TRANSCRIPTS, late)
        return [("txt", late, 1)]

    monkeypatch.setattr(tasks.writers, "write_and_upload", _upload)
    monkeypatch.setattr(tasks, "_finalize_success", lambda *a: False)  # row is gone
    monkeypatch.setattr(tasks, "cancel_requested_sync", lambda jid: False)
    monkeypatch.setattr(tasks, "sync_control_redis", lambda: _NullRedis())

    # The job body without the run lease (tests/test_job_lease.py covers that).
    assert tasks._run(job_id) == "deleted"
    assert fake_minio.keys(TRANSCRIPTS) == []
    assert (TRANSCRIPTS, f"transcripts/{user_id}/{job_id}/") in fake_minio.removed_prefixes


@pytest.mark.unit
def test_worker_discard_failure_does_not_fail_the_task(monkeypatch, fake_minio):
    fake_minio.fail_prefixes = {"transcripts/"}
    tasks._discard_outputs(str(uuid.uuid4()), str(uuid.uuid4()))  # logs, never raises


@pytest.mark.unit
def test_worker_erasure_hook_never_fails_the_task(monkeypatch):
    def _boom(user_id):
        raise RuntimeError("database gone")

    monkeypatch.setattr(tasks.erasure, "finish_user_erasure", _boom)
    tasks._finish_owner_erasure(uuid.uuid4())  # logs, never raises
    tasks._finish_owner_erasure(None)


class _NullRedis:
    def delete(self, *keys):
        return 0
