"""Data export (Art. 15/20, decision D12) for the account itself and for admins:
the archive's contents, nothing of other accounts, no password hash or TOTP
secret, network data of failed sign-ins withheld, missing transcripts listed,
the two-step download (POST with CSRF issues a single-use token, GET streams),
the hourly limit and the audit event."""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select

from app.audit import (
    DATA_EXPORTED,
    FOREIGN_ARTIFACT_ACCESSED,
    LOGIN_FAILURE,
    LOGIN_SUCCESS,
    ROLE_CHANGED,
)
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, JobStatus
from app.privacy import export
from app.redis_client import sync_session_redis
from app.security import totp
from tests.conftest import TOTP_SECRET

TRANSCRIPTS = settings.minio_bucket_transcripts
ORIGIN = "http://testserver"

pytestmark = pytest.mark.asyncio


# ---- helpers ------------------------------------------------------------------------
def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt.order_by(AuditEvent.ts)).scalars())


def _add_audit(event_type, *, actor=None, detail=None, ip="198.51.100.7") -> None:
    with SyncSessionLocal() as db:
        db.add(
            AuditEvent(
                event_type=event_type,
                actor_user_id=actor,
                source_ip=ip,
                user_agent="Mozilla/5.0 test",
                correlation_id="req-1",
                detail=detail,
            )
        )
        db.commit()


def _transcript_job(create_job, fake_minio, user, text: bytes = b"Hallo Welt"):
    job_id = uuid.uuid4()
    key = f"transcripts/{user.id}/{job_id}/result.txt"
    job = create_job(
        user,
        status=JobStatus.succeeded,
        original_filename="interview.mp3",
        artifacts=[("txt", key, len(text))],
    )
    fake_minio.put_object(TRANSCRIPTS, key, text)
    return job


async def _export(client, csrf_headers, path: str = "/api/account/export"):
    link = await client.post(path, headers=csrf_headers(client))
    assert link.status_code == 200, link.text
    body = link.json()
    assert body["expires_in"] == export.EXPORT_TOKEN_TTL
    return body["url"], await client.get(body["url"])


def _archive(resp) -> zipfile.ZipFile:
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip"
    assert resp.headers["content-disposition"].startswith('attachment; filename="')
    assert resp.headers["cache-control"] == "no-store"
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    assert archive.testzip() is None
    return archive


def _read_json(archive: zipfile.ZipFile, name: str):
    return json.loads(archive.read(name))


# ---- the account's own export ---------------------------------------------------------
async def test_export_contains_the_accounts_data_and_nothing_else(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    # A stored (not yet confirmed) TOTP secret must not leave the server either.
    secret_enc = totp.encrypt_secret(TOTP_SECRET)
    user = create_user(email="person@example.com", totp_secret_enc=secret_enc)
    other = create_user(email="bystander@example.com")
    job = _transcript_job(create_job, fake_minio, user)
    foreign = _transcript_job(create_job, fake_minio, other, b"Fremder Text")
    _add_audit(LOGIN_SUCCESS, actor=user.id, ip="203.0.113.5")
    _add_audit(LOGIN_SUCCESS, actor=other.id, ip="203.0.113.99")
    assert (await login(client, user)).status_code == 200

    _, resp = await _export(client, csrf_headers)
    archive = _archive(resp)
    names = set(archive.namelist())
    assert names == {
        "README.txt",
        "account.json",
        "jobs.json",
        "audit_events.json",
        "account_events.json",
        f"transcripts/{job.id}/result.txt",
    }
    assert archive.read(f"transcripts/{job.id}/result.txt") == b"Hallo Welt"

    account = _read_json(archive, "account.json")
    assert account["id"] == user.id_str
    assert account["email"] == "person@example.com"
    assert account["role"] == "user"
    assert account["identity_provider"] == "local"
    assert "password_hash" not in account and "totp_secret_enc" not in account

    (exported_job,) = _read_json(archive, "jobs.json")
    assert exported_job["id"] == job.id_str
    assert exported_job["original_filename"] == "interview.mp3"
    assert exported_job["status"] == "succeeded"
    assert exported_job["artifacts"] == [
        {
            "kind": "txt",
            "bytes": 10,
            "created_at": exported_job["artifacts"][0]["created_at"],
            "file": f"transcripts/{job.id}/result.txt",
        }
    ]
    assert "input_key" not in exported_job

    own_events = _read_json(archive, "audit_events.json")
    assert {e["event_type"] for e in own_events} == {LOGIN_SUCCESS}
    planted = next(e for e in own_events if e["source_ip"] == "203.0.113.5")
    assert planted["user_agent"] == "Mozilla/5.0 test"

    # Nothing of the other account, no secret, in any file.
    everything = b"".join(archive.read(n) for n in names)
    for needle in (
        other.email,
        other.id_str,
        foreign.id_str,
        "Fremder Text",
        "203.0.113.99",
        "argon2",
        TOTP_SECRET,
        secret_enc.decode(),
    ):
        assert needle.encode() not in everything, needle
    readme = archive.read("README.txt").decode()
    assert "Datenexport" in readme and "Data export" in readme
    assert "Fehlende Transkripte" not in readme

    (audited,) = _audit(DATA_EXPORTED)
    assert audited.actor_user_id == user.id
    assert audited.detail == {"by": "self", "jobs": 1, "artifacts": 1}


async def test_failed_sign_ins_are_exported_without_network_data(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    user = create_user()
    _add_audit(LOGIN_FAILURE, actor=user.id, detail={"email": user.email, "reason": "bad_password"})
    _add_audit(ROLE_CHANGED, actor=admin.id, detail={"target": user.id_str, "role": "user"})
    job_id = str(uuid.uuid4())
    read = {"job_id": job_id, "owner": user.id_str, "kind": "txt"}
    _add_audit(FOREIGN_ARTIFACT_ACCESSED, actor=admin.id, detail=read)
    assert (await login(client, user)).status_code == 200

    _, resp = await _export(client, csrf_headers)
    archive = _archive(resp)
    events = _read_json(archive, "audit_events.json")
    failure = next(e for e in events if e["event_type"] == LOGIN_FAILURE)
    assert failure["source_ip"] is None and failure["user_agent"] is None
    # The request id may come from the client too (X-Request-ID).
    assert failure["request_id"] is None
    assert failure["network_data_withheld"] is True
    assert failure["detail"]["reason"] == "bad_password"
    success = next(e for e in events if e["event_type"] == LOGIN_SUCCESS)
    assert success["source_ip"] is not None  # the login of this test
    assert "network_data_withheld" not in success

    by_admin, admin_read = _read_json(archive, "account_events.json")
    assert by_admin["event_type"] == ROLE_CHANGED
    assert by_admin["detail"] == {"target": user.id_str, "role": "user"}
    assert set(by_admin) == {"ts", "event_type", "detail"}  # no admin id, IP or UA
    # An admin read one of the account's transcripts (Art. 15: who had access).
    assert admin_read["event_type"] == FOREIGN_ARTIFACT_ACCESSED
    assert admin_read["detail"] == read
    assert set(admin_read) == {"ts", "event_type", "detail"}
    assert admin.id_str.encode() not in archive.read("account_events.json")


async def test_missing_transcripts_are_listed(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    kept = _transcript_job(create_job, fake_minio, user)
    gone = create_job(
        user,
        status=JobStatus.succeeded,
        artifacts=[("srt", f"transcripts/{user.id}/{uuid.uuid4()}/result.srt", 5)],
    )
    assert (await login(client, user)).status_code == 200

    _, resp = await _export(client, csrf_headers)
    archive = _archive(resp)
    assert f"transcripts/{kept.id}/result.txt" in archive.namelist()
    assert f"transcripts/{gone.id}/result.srt" not in archive.namelist()
    jobs = {j["id"]: j for j in _read_json(archive, "jobs.json")}
    (missing,) = jobs[gone.id_str]["artifacts"]
    assert missing["file"] is None
    assert missing["unavailable"] == "gone"
    readme = archive.read("README.txt").decode()
    assert f"transcripts/{gone.id}/result.srt: nicht mehr im Speicher vorhanden" in readme


async def test_oversized_and_unreadable_transcripts_do_not_break_the_archive(
    client, create_user, create_job, login, csrf_headers, fake_minio, monkeypatch
):
    user = create_user()
    big = create_job(
        user,
        status=JobStatus.succeeded,
        artifacts=[("json", f"transcripts/{user.id}/b/result.json", export.MAX_ARTIFACT_BYTES + 1)],
    )
    broken_key = f"transcripts/{user.id}/{uuid.uuid4()}/result.txt"
    broken = create_job(user, status=JobStatus.succeeded, artifacts=[("txt", broken_key, 3)])
    fake_minio.put_object(TRANSCRIPTS, broken_key, b"abc")
    real_open = fake_minio.open_object

    def flaky_open(bucket, key):
        if key == broken_key:
            raise ConnectionError("storage went away")
        return real_open(bucket, key)

    from app.storage import minio_client

    monkeypatch.setattr(minio_client, "open_object", flaky_open)
    assert (await login(client, user)).status_code == 200

    _, resp = await _export(client, csrf_headers)
    archive = _archive(resp)
    assert not any(n.startswith("transcripts/") for n in archive.namelist())
    jobs = {j["id"]: j for j in _read_json(archive, "jobs.json")}
    assert jobs[big.id_str]["artifacts"][0]["unavailable"] == "too_large"
    assert jobs[broken.id_str]["artifacts"][0]["unavailable"] == "storage_error"


async def test_the_token_is_single_use_and_bound_to_the_account(
    client, create_user, login, csrf_headers
):
    user = create_user()
    other = create_user()
    assert (await login(client, user)).status_code == 200
    link = await client.post("/api/account/export", headers=csrf_headers(client))
    url = link.json()["url"]
    assert url.startswith("/api/account/export/")
    # Redis holds only a hash of the token.
    token = url.rsplit("/", 1)[1]
    assert sync_session_redis().exists(f"export:{token}") == 0

    # Another signed-in account cannot use it (and spends it trying).
    client.cookies.clear()
    assert (await login(client, other)).status_code == 200
    assert (await client.get(url)).status_code == 404
    client.cookies.clear()
    assert (await login(client, user)).status_code == 200
    assert (await client.get(url)).status_code == 404

    _, first = await _export(client, csrf_headers)
    assert first.status_code == 200
    second_url, _ = await _export(client, csrf_headers)
    assert (await client.get(second_url)).status_code == 404  # spent
    assert (await client.get("/api/account/export/not-a-real-token")).status_code == 404


async def test_export_needs_a_session_and_a_csrf_token(client, create_user, login, csrf_headers):
    assert (await client.post("/api/account/export", headers={"Origin": ORIGIN})).status_code == 401
    user = create_user()
    assert (await login(client, user)).status_code == 200
    no_csrf = await client.post("/api/account/export", headers={"Origin": ORIGIN})
    assert no_csrf.status_code == 403
    url, _ = await _export(client, csrf_headers)
    client.cookies.clear()
    link = await client.post("/api/account/export", headers={"Origin": ORIGIN})
    assert link.status_code == 401
    assert (await client.get(url)).status_code == 401


async def test_hourly_export_limit(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    for _ in range(export.EXPORT_RATE_PER_HOUR):
        r = await client.post("/api/account/export", headers=csrf_headers(client))
        assert r.status_code == 200
    over = await client.post("/api/account/export", headers=csrf_headers(client))
    assert over.status_code == 429
    assert "Datenexporte" in over.json()["detail"]


# ---- admins ---------------------------------------------------------------------------
async def test_admin_exports_a_disabled_account(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    admin = create_user(role=AppRole.admin)
    target = create_user(disabled=True)
    job = _transcript_job(create_job, fake_minio, target)
    assert (await login(client, admin)).status_code == 200

    url, resp = await _export(client, csrf_headers, f"/api/admin/users/{target.id}/export")
    assert url.startswith(f"/api/admin/users/{target.id}/export/")
    archive = _archive(resp)
    assert _read_json(archive, "account.json")["id"] == target.id_str
    assert _read_json(archive, "account.json")["disabled"] is True
    assert f"transcripts/{job.id}/result.txt" in archive.namelist()
    assert admin.email.encode() not in archive.read("account.json")

    (audited,) = _audit(DATA_EXPORTED)
    assert audited.actor_user_id == admin.id
    assert audited.detail == {"target": target.id_str, "by": "admin", "jobs": 1, "artifacts": 1}


async def test_admin_export_tokens_fit_only_their_account_and_route(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    other = create_user()
    assert (await login(client, admin)).status_code == 200
    link = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    token = link.json()["url"].rsplit("/", 1)[1]
    # Another account's id in the path, or the self-service route: refused, token spent.
    swapped = await client.get(f"/api/admin/users/{other.id}/export/{token}")
    assert swapped.status_code == 404
    link = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    token = link.json()["url"].rsplit("/", 1)[1]
    assert (await client.get(f"/api/account/export/{token}")).status_code == 404

    missing = await client.post(
        f"/api/admin/users/{uuid.uuid4()}/export", headers=csrf_headers(client)
    )
    assert missing.status_code == 404
    bad_id = await client.post("/api/admin/users/not-a-uuid/export", headers=csrf_headers(client))
    assert bad_id.status_code == 404
    assert _audit(DATA_EXPORTED) == []


async def test_users_cannot_export_other_accounts(client, create_user, login, csrf_headers):
    user = create_user()
    target = create_user()
    assert (await login(client, user)).status_code == 200
    r = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    assert r.status_code == 403
