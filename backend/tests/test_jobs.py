"""Jobs API: presign, create (ownership/validation/idempotency), list, get, cancel, delete."""

from __future__ import annotations

import os
import threading
import uuid

import pytest

from app.config import settings
from app.models import JobStatus
from app.storage import minio_client

pytestmark = pytest.mark.asyncio

UPLOADS = settings.minio_bucket_uploads


async def _presign(client, csrf, *, filename="audio.wav"):
    r = await client.post("/api/uploads", json={"filename": filename}, headers=csrf(client))
    assert r.status_code == 200, r.text
    return r.json()["object_key"]


# ---- uploads / presign --------------------------------------------------
async def test_create_upload_returns_owned_presigned_key(
    client, create_user, login, csrf_headers, fake_minio
):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads", json={"filename": "meeting.mp3"}, headers=csrf_headers(client)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object_key"].startswith(f"uploads/{user.id}/")
    assert body["object_key"].endswith(".mp3")
    assert body["upload_url"].startswith("http://minio.test/")
    assert fake_minio.ensure_buckets_calls >= 1
    assert fake_minio.presigned_puts  # presign was actually invoked


async def test_capabilities_lists_allowed_models(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.get("/api/jobs/capabilities")
    assert r.status_code == 200
    body = r.json()
    assert body["default_model"] == settings.whisperx_default_model
    assert "tiny" in body["models"]
    assert "srt" in body["formats"]


@pytest.mark.parametrize(
    ("hf_token", "enabled", "expected"),
    [("", False, False), ("", True, True), ("hf_local", False, True)],
)
async def test_capabilities_diarization_available(
    client, create_user, login, monkeypatch, hf_token, enabled, expected
):
    # In Compose the API never sees the token, only DIARIZATION_ENABLED.
    monkeypatch.setattr(settings, "hf_token", hf_token)
    monkeypatch.setattr(settings, "diarization_enabled", enabled)
    user = create_user()
    await login(client, user)
    r = await client.get("/api/jobs/capabilities")
    assert r.status_code == 200
    assert r.json()["diarization_available"] is expected


# ---- create job ---------------------------------------------------------
async def test_create_job_happy_path_enqueues(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, 2048)

    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny", "original_filename": "audio.wav"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    # Persisted as queued before enqueue; params round-tripped through JSONB.
    assert body["status"] == "queued"
    assert body["params"]["model"] == "tiny"

    # Exactly one Celery enqueue, keyed deterministically to the job id.
    assert len(fake_celery.sent) == 1
    assert fake_celery.sent[0]["name"] == "transcribe"
    assert fake_celery.sent[0]["task_id"] == body["id"]
    assert fake_celery.sent[0]["args"] == [body["id"]]


async def test_create_job_foreign_object_key_403(
    client, create_user, login, csrf_headers, fake_minio
):
    user = create_user()
    other = create_user()
    await login(client, user)
    # A key under someone else's prefix must be rejected before any storage work.
    foreign_key = f"uploads/{other.id}/deadbeef/source.wav"
    fake_minio.set_size(UPLOADS, foreign_key, 2048)
    r = await client.post(
        "/api/jobs",
        json={"object_key": foreign_key, "model": "tiny"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Ungültiger Objekt-Key"


async def test_create_job_invalid_model_422(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    key = f"uploads/{user.id}/abc/source.wav"
    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "definitely-not-a-model"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 422


async def test_create_job_missing_upload_400(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    # No set_size => stat_size returns None => object "not found".
    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Upload nicht gefunden"


async def test_create_job_too_large_413(client, create_user, login, csrf_headers, fake_minio):
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, settings.max_upload_bytes + 1)
    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 413


async def test_create_job_idempotency_key_returns_same_job(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, 4096)

    payload = {"object_key": key, "model": "tiny"}
    headers = csrf_headers(client, extra={"Idempotency-Key": "abc-123"})

    r1 = await client.post("/api/jobs", json=payload, headers=headers)
    r2 = await client.post(
        "/api/jobs",
        json=payload,
        headers=csrf_headers(client, extra={"Idempotency-Key": "abc-123"}),
    )
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    # The replay must NOT enqueue a second task.
    assert len(fake_celery.sent) == 1


async def test_create_job_overlong_idempotency_key_422(
    client, create_user, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, 4096)
    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny"},
        headers=csrf_headers(client, extra={"Idempotency-Key": "k" * 256}),
    )
    # Rejected by validation (column is String(255)) instead of a DB error.
    assert r.status_code == 422
    assert fake_celery.sent == []


async def test_create_job_rejects_non_issued_key_shape_403(
    client, create_user, login, csrf_headers, fake_minio
):
    user = create_user()
    await login(client, user)
    # All under the user's own prefix, but none is a key create_upload would issue.
    for key in (
        f"uploads/{user.id}/source.wav",
        f"uploads/{user.id}/{uuid.uuid4()}/../x/source.wav",
        f"uploads/{user.id}/{uuid.uuid4()}/other.wav",
        f"uploads/{user.id}/{uuid.uuid4()}/source.wav/extra",
    ):
        fake_minio.set_size(UPLOADS, key, 2048)
        r = await client.post(
            "/api/jobs", json={"object_key": key, "model": "tiny"}, headers=csrf_headers(client)
        )
        assert r.status_code == 403, key
        assert r.json()["detail"] == "Ungültiger Objekt-Key"


async def test_proxy_blob_rejects_non_issued_key_shape_403(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    user = create_user()
    await login(client, user)
    r = await client.put(
        "/api/uploads/blob",
        params={"key": f"uploads/{user.id}/x.wav"},
        content=b"abc",
        headers=csrf_headers(client),
    )
    assert r.status_code == 403
    assert fake_minio.fput_calls == []


# ---- list / get ---------------------------------------------------------
async def test_list_jobs_status_filter(client, create_user, create_job, login):
    user = create_user()
    create_job(user, status=JobStatus.pending)
    create_job(user, status=JobStatus.pending)
    create_job(user, status=JobStatus.succeeded)
    await login(client, user)

    r = await client.get("/api/jobs", params={"status": "succeeded"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert len(body["jobs"]) == 1
    assert body["jobs"][0]["status"] == "succeeded"


async def test_list_jobs_limit_offset_and_total(client, create_user, create_job, login):
    user = create_user()
    for _ in range(3):
        create_job(user, status=JobStatus.pending)
    await login(client, user)

    first = await client.get("/api/jobs", params={"limit": 2, "offset": 0})
    assert first.status_code == 200
    assert first.json()["total"] == 3
    assert len(first.json()["jobs"]) == 2

    rest = await client.get("/api/jobs", params={"limit": 2, "offset": 2})
    assert rest.json()["total"] == 3
    assert len(rest.json()["jobs"]) == 1


async def test_get_job_returns_details(client, create_user, create_job, login):
    user = create_user()
    job = create_job(user, original_filename="lecture.m4a")
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}")
    assert r.status_code == 200
    assert r.json()["id"] == job.id_str
    assert r.json()["original_filename"] == "lecture.m4a"


async def test_get_missing_job_404(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.get("/api/jobs/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404


# ---- cancel / delete ----------------------------------------------------
async def test_cancel_pending_job_transitions_to_canceled(
    client, create_user, create_job, login, csrf_headers, fake_celery
):
    user = create_user()
    job = create_job(user, status=JobStatus.pending)
    await login(client, user)
    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert r.status_code == 200
    assert r.json()["status"] == "canceled"
    # A not-yet-started job is revoked from the queue.
    assert job.id_str in fake_celery.revoked


async def test_cancel_terminal_job_is_noop(
    client, create_user, create_job, login, csrf_headers, fake_celery
):
    user = create_user()
    job = create_job(user, status=JobStatus.succeeded)
    await login(client, user)
    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    assert fake_celery.revoked == []


async def test_delete_job_cleans_storage_and_revokes(
    client, create_user, create_job, login, csrf_headers, fake_minio, fake_celery
):
    user = create_user()
    job = create_job(user, status=JobStatus.pending)
    await login(client, user)
    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 204

    # Storage cleanup for BOTH buckets (uploads + transcripts) was requested...
    assert len(fake_minio.removed_prefixes) == 2
    buckets = {b for b, _ in fake_minio.removed_prefixes}
    assert settings.minio_bucket_uploads in buckets
    assert settings.minio_bucket_transcripts in buckets
    # ...and a non-terminal job is revoked from the worker.
    assert job.id_str in fake_celery.revoked

    # Row is gone.
    gone = await client.get(f"/api/jobs/{job.id_str}")
    assert gone.status_code == 404


# ---- blocking storage calls stay off the event loop ---------------------
def _track_threads(monkeypatch, fake_minio, *names: str) -> dict[str, int]:
    """Wrap fake storage calls to record the thread each one ran on."""
    seen: dict[str, int] = {}
    for name in names:
        inner = getattr(fake_minio, name)

        def _wrapped(*args, _inner=inner, _name=name, **kwargs):
            seen[_name] = threading.get_ident()
            return _inner(*args, **kwargs)

        monkeypatch.setattr(minio_client, name, _wrapped)
    return seen


async def test_storage_calls_run_off_event_loop(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    seen = _track_threads(
        monkeypatch, fake_minio, "ensure_buckets", "stat_size", "remove_prefix_strict"
    )
    loop_thread = threading.get_ident()
    user = create_user()
    await login(client, user)
    key = await _presign(client, csrf_headers)
    fake_minio.set_size(UPLOADS, key, 2048)
    r = await client.post(
        "/api/jobs",
        json={"object_key": key, "model": "tiny", "original_filename": "audio.wav"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 201, r.text
    r = await client.delete(f"/api/jobs/{r.json()['id']}", headers=csrf_headers(client))
    assert r.status_code == 204

    assert set(seen) == {"ensure_buckets", "stat_size", "remove_prefix_strict"}
    assert loop_thread not in seen.values()


async def test_proxy_upload_blob_streams_off_event_loop(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    seen: dict[str, object] = {}

    def _fput(bucket, key, src_path, content_type="application/octet-stream"):
        with open(src_path, "rb") as fh:
            seen["body"] = fh.read()
        seen["thread"] = threading.get_ident()
        fake_minio.fput(bucket, key, src_path, content_type)

    monkeypatch.setattr(minio_client, "fput", _fput)
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/uploads", json={"filename": "audio.wav"}, headers=csrf_headers(client)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["proxy"] is True

    payload = b"RIFF" * 4096
    r = await client.put(body["upload_url"], content=payload, headers=csrf_headers(client))
    assert r.status_code == 204, r.text

    # The complete body reached storage, from a worker thread, and the temp file is gone.
    assert seen["body"] == payload
    assert seen["thread"] != threading.get_ident()
    ((bucket, key, tmp),) = fake_minio.fput_calls
    assert (bucket, key) == (UPLOADS, body["object_key"])
    assert not os.path.exists(tmp)


async def test_proxy_stream_artifact_streams_and_releases(
    client, create_user, create_job, login, fake_minio, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    seen = _track_threads(monkeypatch, fake_minio, "open_object")
    user = create_user()
    obj_key = f"transcripts/{user.id}/x/out.txt"
    job = create_job(user, status=JobStatus.succeeded, artifacts=[("txt", obj_key, 11)])
    fake_minio.set_object(settings.minio_bucket_transcripts, obj_key, b"hello world")
    await login(client, user)

    r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
    assert r.status_code == 200, r.text
    assert r.content == b"hello world"
    assert r.headers["content-disposition"] == 'attachment; filename="audio.txt"'
    assert seen["open_object"] != threading.get_ident()
    # The urllib3 response is closed and its connection returned to the pool.
    (obj,) = fake_minio.opened
    assert obj.closed and obj.released


async def test_proxy_stream_artifact_releases_db_connection_before_streaming(
    client, create_user, create_job, login, fake_minio, monkeypatch
):
    """FastAPI runs yield-dependency teardown only after the body is sent, so a slow
    download must not pin a pooled DB connection for its whole duration."""
    from app.db import async_engine
    from tests import conftest

    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    checked_out: list[int] = []
    original = conftest._FakeObject.stream

    def _stream(self, amt=64 * 1024):
        checked_out.append(async_engine.sync_engine.pool.checkedout())
        yield from original(self, amt)

    monkeypatch.setattr(conftest._FakeObject, "stream", _stream)
    user = create_user()
    obj_key = f"transcripts/{user.id}/x/out.txt"
    job = create_job(user, status=JobStatus.succeeded, artifacts=[("txt", obj_key, 11)])
    fake_minio.set_object(settings.minio_bucket_transcripts, obj_key, b"hello world")
    await login(client, user)

    r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
    assert r.status_code == 200, r.text
    assert checked_out == [0]
