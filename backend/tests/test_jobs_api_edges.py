"""Jobs API edge cases: the key an upload is issued, the size limit at its edge, one
upload per job (409), Idempotency-Keys scoped to their account, the admin "all users"
list scope, cancelling a running or a finished job, unknown artifact kinds and a proxy
upload whose temp file storage already took."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, Job, JobStatus
from app.redis_client import cancel_requested_sync
from app.storage import minio_client

pytestmark = pytest.mark.asyncio

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts


def _events(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt).scalars())


def _jobs_with_input(key: str) -> list[Job]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(Job).where(Job.input_key == key)).scalars())


async def _issued_key(client, csrf_headers, filename: str = "audio.wav") -> str:
    r = await client.post("/api/uploads", json={"filename": filename}, headers=csrf_headers(client))
    assert r.status_code == 200, r.text
    return r.json()["object_key"]


# ---- POST /api/uploads: the issued key ------------------------------------------
@pytest.mark.parametrize(
    ("filename", "suffix"),
    [
        ("Meeting.MP3", "/source.mp3"),  # lower-cased
        ("notes", "/source"),  # no extension, none invented
        ("clip.verylongext", "/source"),  # longer than 8 characters: dropped
        ("../../etc/passwd.wav", "/source.wav"),  # only the extension is taken
    ],
)
async def test_upload_key_takes_only_a_safe_extension_from_the_filename(
    client, create_user, login, csrf_headers, fake_minio, filename, suffix
):
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers, filename)
    assert key.startswith(f"uploads/{user.id}/")
    assert key.endswith(suffix)
    assert key.count("/") == 3
    assert fake_minio.presigned_puts == [(UPLOADS, key)]


# ---- POST /api/jobs: the size limit -------------------------------------------
@pytest.mark.parametrize(
    ("extra_bytes", "status_code"), [(0, 201), (1, 413)], ids=["at-limit", "over-limit"]
)
async def test_the_size_limit_takes_its_exact_value_and_refuses_one_byte_more(
    client, create_user, login, csrf_headers, fake_minio, fake_celery, extra_bytes, status_code
):
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, settings.max_upload_bytes + extra_bytes)

    r = await client.post(
        "/api/jobs", json={"object_key": key, "model": "tiny"}, headers=csrf_headers(client)
    )
    assert r.status_code == status_code, r.text
    assert len(_jobs_with_input(key)) == (1 if status_code == 201 else 0)
    assert len(fake_celery.sent) == (1 if status_code == 201 else 0)


# ---- POST /api/jobs: one upload, one job ----------------------------------------
async def test_a_second_job_on_the_same_upload_is_refused_409(
    client, create_user, create_job, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    await login(client, user)
    key = await _issued_key(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, 2048)
    first = create_job(user, status=JobStatus.queued, input_key=key)

    r = await client.post(
        "/api/jobs", json={"object_key": key, "model": "tiny"}, headers=csrf_headers(client)
    )
    assert r.status_code == 409
    assert r.json()["detail"].startswith("Diese Datei wurde bereits für einen Auftrag verwendet")
    # Nothing new: no row, no task, no audit event.
    assert [j.id for j in _jobs_with_input(key)] == [first.id]
    assert fake_celery.sent == []
    assert _events("job_created") == []


# ---- POST /api/jobs: Idempotency-Key ------------------------------------------
async def test_the_same_idempotency_key_from_two_accounts_creates_two_jobs(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    alice, bob = create_user(), create_user()
    created = {}
    for user, filename in ((alice, "alice-interview.wav"), (bob, "bob-lecture.wav")):
        await login(client, user)
        key = await _issued_key(client, csrf_headers)
        fake_minio.set_size(UPLOADS, key, 2048)
        r = await client.post(
            "/api/jobs",
            json={"object_key": key, "model": "tiny", "original_filename": filename},
            headers=csrf_headers(client, extra={"Idempotency-Key": "same-key"}),
        )
        assert r.status_code == 201, r.text
        created[filename] = r

    alices, bobs = created["alice-interview.wav"].json(), created["bob-lecture.wav"].json()
    assert alices["id"] != bobs["id"]
    assert bobs["original_filename"] == "bob-lecture.wav"
    # Bob's answer is not a replay of Alice's job: nothing of hers in it.
    assert alices["id"] not in created["bob-lecture.wav"].text
    assert "alice-interview" not in created["bob-lecture.wav"].text
    assert len(fake_celery.sent) == 2
    assert len(_events("job_created")) == 2


# ---- GET /api/jobs?scope= -----------------------------------------------------
async def test_scope_all_lists_every_account_for_admins_only(
    client, create_user, create_job, login
):
    admin = create_user(role=AppRole.admin)
    alice = create_user()
    own = create_job(admin)
    foreign = create_job(alice, status=JobStatus.succeeded)

    await login(client, alice)
    r = await client.get("/api/jobs", params={"scope": "all"})
    assert (r.status_code, r.json()["detail"]) == (403, "Nur für Admins")

    await login(client, admin)
    r = await client.get("/api/jobs", params={"scope": "all"})
    assert r.status_code == 200
    assert r.json()["total"] == 2
    assert {j["id"] for j in r.json()["jobs"]} == {own.id_str, foreign.id_str}
    # The default scope is the admin's own jobs; the filters still apply to "all".
    r = await client.get("/api/jobs")
    assert [j["id"] for j in r.json()["jobs"]] == [own.id_str]
    r = await client.get("/api/jobs", params={"scope": "all", "status": "succeeded"})
    assert (r.json()["total"], [j["id"] for j in r.json()["jobs"]]) == (1, [foreign.id_str])


# ---- POST /api/jobs/{id}/cancel ------------------------------------------------
async def test_cancelling_a_running_job_flags_the_worker_and_keeps_it_running(
    client, create_user, create_job, login, csrf_headers, fake_celery
):
    user = create_user()
    job = create_job(user, status=JobStatus.running)
    await login(client, user)

    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert r.status_code == 200
    # The worker observes the flag cooperatively: no revoke, no end date yet.
    assert (r.json()["status"], r.json()["finished_at"]) == ("running", None)
    assert fake_celery.revoked == []
    assert cancel_requested_sync(job.id_str) is True
    with SyncSessionLocal() as db:
        assert db.get(Job, job.id).status == JobStatus.running
    (event,) = _events("job_canceled")
    assert (event.actor_user_id, event.detail) == (user.id, {"job_id": job.id_str})


@pytest.mark.parametrize("finished", [JobStatus.succeeded, JobStatus.failed, JobStatus.canceled])
async def test_cancelling_a_finished_job_changes_nothing(
    client, create_user, create_job, login, csrf_headers, fake_celery, finished
):
    user = create_user()
    job = create_job(user, status=finished)
    await login(client, user)

    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert (r.status_code, r.json()["status"]) == (200, finished.value)
    # No flag for a worker, no revoke, no "canceled" in the audit log.
    assert cancel_requested_sync(job.id_str) is False
    assert fake_celery.revoked == []
    assert _events("job_canceled") == []
    with SyncSessionLocal() as db:
        assert db.get(Job, job.id).status == finished


# ---- GET /api/jobs/{id}/download/{kind} (presigned) -----------------------------
async def test_download_of_a_kind_the_job_did_not_produce_is_404(
    client, create_user, create_job, login, fake_minio
):
    user = create_user()
    key = f"transcripts/{user.id}/{uuid.uuid4()}/out.txt"
    fake_minio.put_object(TRANSCRIPTS, key, b"hello")
    job = create_job(user, status=JobStatus.succeeded, artifacts=[("txt", key, 5)])
    await login(client, user)

    r = await client.get(f"/api/jobs/{job.id_str}/download/vtt")
    assert (r.status_code, r.json()["detail"]) == (404, "Artefakt nicht gefunden")
    r = await client.get(f"/api/jobs/{uuid.uuid4()}/download/txt")
    assert (r.status_code, r.json()["detail"]) == (404, "Job nicht gefunden")
    assert fake_minio.presigned_gets == []
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert r.status_code == 200
    assert fake_minio.presigned_gets == [(TRANSCRIPTS, key, "audio.txt")]


# ---- PUT /api/uploads/blob (proxy mode) ----------------------------------------
async def test_blob_upload_copes_with_storage_taking_the_temp_file(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch, tmp_path
):
    from app.jobs import routes

    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    monkeypatch.setattr(routes, "_UPLOAD_TMPDIR", str(tmp_path))
    stored: list[bytes] = []

    def _fput_moving_the_file(bucket, key, src_path, content_type="application/octet-stream"):
        # A storage client may move the file instead of copying it.
        with open(src_path, "rb") as fh:
            stored.append(fh.read())
        os.remove(src_path)
        fake_minio.fput(bucket, key, src_path, content_type)

    monkeypatch.setattr(minio_client, "fput", _fput_moving_the_file)
    await login(client, create_user())
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    url = r.json()["upload_url"]

    r = await client.put(url, content=b"RIFF-data", headers=csrf_headers(client))
    assert r.status_code == 204, r.text
    assert stored == [b"RIFF-data"]
    assert list(tmp_path.iterdir()) == []
    # The issued key is spent even so: a second PUT cannot replace the recording.
    r = await client.put(url, content=b"other", headers=csrf_headers(client))
    assert (r.status_code, r.json()["detail"]) == (403, "Upload-URL abgelaufen oder ungültig")
    assert len(fake_minio.fput_calls) == 1
