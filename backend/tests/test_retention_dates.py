"""Deletion dates users see (T87-10) and 410 Gone for results that no longer exist
(T52): job fields, account fields, the public retention summary, and downloads
after retention, a lifecycle rule or a hand deletion removed the transcript."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, JobStatus, RuntimeSettings, User

pytestmark = pytest.mark.asyncio

TRANSCRIPTS = settings.minio_bucket_transcripts
DAY = timedelta(days=1)
END = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)


def _set_row(**values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**values))
        db.commit()


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _finished(create_job, user, *, status=JobStatus.succeeded, **kw):
    key = f"transcripts/{user.id}/job/result.txt"
    return create_job(
        user,
        status=status,
        finished_at=END,
        artifacts=[("txt", key, 11)] if status == JobStatus.succeeded else None,
        **kw,
    )


# ---- Dates on jobs -----------------------------------------------------------------
async def test_no_dates_while_retention_is_not_active(client, create_user, create_job, login):
    user = create_user()
    job = _finished(create_job, user)
    await login(client, user)
    body = (await client.get(f"/api/jobs/{job.id_str}")).json()
    # The default after an upgrade or with an unset RETENTION_MODE: preview.
    assert body["artifacts_expire_at"] is None and body["expires_at"] is None
    assert body["artifacts_purged_at"] is None and body["media_purged_at"] is None


async def test_dates_follow_the_periods_in_mode_on(client, create_user, create_job, login):
    _set_row(retention_mode="on", retention_transcript_days=14, retention_job_days=60)
    user = create_user()
    ok = _finished(create_job, user)
    failed = _finished(create_job, user, status=JobStatus.failed)
    running = create_job(user, status=JobStatus.running)
    await login(client, user)

    body = (await client.get(f"/api/jobs/{ok.id_str}")).json()
    assert _ts(body["artifacts_expire_at"]) == END + 14 * DAY
    assert _ts(body["expires_at"]) == END + 60 * DAY

    jobs = {j["id"]: j for j in (await client.get("/api/jobs")).json()["jobs"]}
    assert _ts(jobs[ok.id_str]["expires_at"]) == END + 60 * DAY
    assert jobs[failed.id_str]["artifacts_expire_at"] is None
    assert _ts(jobs[failed.id_str]["expires_at"]) == END + 7 * DAY
    assert jobs[running.id_str]["expires_at"] is None


async def test_purged_results_have_a_date_instead_of_an_expiry(
    client, create_user, create_job, login
):
    _set_row(retention_mode="on")
    user = create_user()
    purged_at = END + 30 * DAY
    job = create_job(
        user,
        status=JobStatus.succeeded,
        original_filename=None,
        finished_at=END,
        artifacts_purged_at=purged_at,
        media_purged_at=END + timedelta(minutes=10),
    )
    await login(client, user)
    body = (await client.get(f"/api/jobs/{job.id_str}")).json()
    assert _ts(body["artifacts_purged_at"]) == purged_at
    assert _ts(body["media_purged_at"]) == END + timedelta(minutes=10)
    assert body["artifacts_expire_at"] is None
    assert _ts(body["expires_at"]) == END + 30 * DAY


async def test_canceling_a_queued_job_sets_its_end(
    client, create_user, create_job, login, csrf_headers
):
    _set_row(retention_mode="on")
    user = create_user()
    job = create_job(user, status=JobStatus.queued)
    await login(client, user)
    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "canceled"
    end = _ts(body["finished_at"])
    assert end is not None
    assert _ts(body["expires_at"]) == end + 7 * DAY


# ---- 410 Gone ----------------------------------------------------------------------
@pytest.mark.parametrize("proxy", [False, True])
async def test_purged_results_answer_410_before_the_artifact_lookup(
    client, create_user, create_job, login, monkeypatch, proxy
):
    monkeypatch.setattr(settings, "storage_proxy_mode", proxy)
    user = create_user()
    # Retention deleted the artifact rows together with the objects.
    job = create_job(user, status=JobStatus.succeeded, finished_at=END, artifacts_purged_at=END)
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert r.status_code == 410
    assert "Aufbewahrungsfrist" in r.json()["detail"]
    if proxy:
        r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
        assert r.status_code == 410


async def test_presigned_download_answers_410_when_the_object_is_gone(
    client, create_user, create_job, login, fake_minio
):
    user = create_user()
    job = _finished(create_job, user)
    key = f"transcripts/{user.id}/job/result.txt"
    await login(client, user)

    # A lifecycle rule or a hand deletion removed the object; the row is still there.
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert r.status_code == 410
    assert r.json()["detail"] == "Die Datei ist nicht mehr vorhanden"
    assert fake_minio.presigned_gets == []

    fake_minio.put_object(TRANSCRIPTS, key, b"hello world")
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert r.status_code == 200, r.text
    assert fake_minio.presigned_gets == [(TRANSCRIPTS, key, "audio.txt")]


async def test_presigned_download_answers_503_when_storage_fails(
    client, create_user, create_job, login, fake_minio
):
    user = create_user()
    job = _finished(create_job, user)
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user.id}/job/result.txt")
    fake_minio.fail_prefixes.add(f"transcripts/{user.id}/")
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    assert r.status_code == 503


async def test_proxy_stream_answers_410_when_the_object_is_gone(
    client, create_user, create_job, login, monkeypatch
):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    user = create_user()
    job = _finished(create_job, user)
    await login(client, user)
    # The download URL is handed out; the stream itself finds the object missing.
    assert (await client.get(f"/api/jobs/{job.id_str}/download/txt")).status_code == 200
    r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
    assert r.status_code == 410


# ---- Account and public summary ----------------------------------------------------
async def test_me_shows_when_an_inactive_account_would_be_erased(client, create_user, login):
    _set_row(retention_mode="on", retention_inactive_account_days=60)
    user = create_user()
    r = await login(client, user)
    assert r.status_code == 200
    login_body = r.json()
    me = (await client.get("/api/auth/me")).json()
    with SyncSessionLocal() as db:
        last = db.get(User, user.id).last_activity_at
    assert _ts(me["inactive_deletion_after"]) == last + 60 * DAY
    assert _ts(login_body["inactive_deletion_after"]) == last + 60 * DAY
    assert me["notify_on_completion"] is True


async def test_me_has_no_inactivity_date_for_admins_or_while_not_active(client, create_user, login):
    _set_row(retention_inactive_account_days=60)  # mode stays dry_run
    user = create_user()
    await login(client, user)
    assert (await client.get("/api/auth/me")).json()["inactive_deletion_after"] is None

    _set_row(retention_mode="on")
    admin = create_user(role=AppRole.admin)
    await login(client, admin)
    assert (await client.get("/api/auth/me")).json()["inactive_deletion_after"] is None


async def test_admin_user_list_shows_inactivity_dates(client, create_user, login):
    _set_row(retention_mode="on", retention_inactive_account_days=90)
    admin = create_user(role=AppRole.admin)
    idle = create_user(last_activity_at=END)
    paused = create_user(disabled=True, last_activity_at=END)
    await login(client, admin)
    users = {u["id"]: u for u in (await client.get("/api/admin/users")).json()}
    assert _ts(users[idle.id_str]["inactive_deletion_at"]) == END + 90 * DAY
    assert users[paused.id_str]["inactive_deletion_at"] is None
    assert users[admin.id_str]["inactive_deletion_at"] is None


async def test_public_policy_needs_no_session(client):
    r = await client.get("/api/privacy/policy")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["retention"] == {
        "active": False,
        "mode": "dry_run",
        "media_delete_on_completion": True,
        "media_max_days": 3,
        "transcript_days": 30,
        "job_days": 30,
        "failed_job_days": 7,
        "audit_days": 90,
        "audit_network_days": 30,
        "inactive_account_days": 0,
    }
    assert body["notifications_enabled"] is False
    assert body["notifications_include_filename"] is False
    assert r.headers["cache-control"] == "no-store"


async def test_public_policy_reports_what_applies(client, monkeypatch):
    _set_row(retention_mode="on", retention_transcript_days=14, retention_job_days=14)
    ret = (await client.get("/api/privacy/policy")).json()["retention"]
    assert (ret["active"], ret["mode"], ret["transcript_days"]) == (True, "on", 14)

    # Upgrade preview pending: configured "on", but nothing is deleted yet.
    _set_row(retention_preview_required=True)
    ret = (await client.get("/api/privacy/policy")).json()["retention"]
    assert (ret["active"], ret["mode"]) == (False, "dry_run")

    # Locked: the environment's periods apply.
    monkeypatch.setattr(settings, "retention_locked", True)
    monkeypatch.setattr(settings, "retention_transcript_days", 45)
    monkeypatch.setattr(settings, "retention_job_days", 45)
    ret = (await client.get("/api/privacy/policy")).json()["retention"]
    assert ret["transcript_days"] == 45


async def test_streamed_transcripts_are_not_cached_also_under_a_base_path(
    client, create_user, create_job, login, fake_minio, monkeypatch
):
    """The outer Caddy strips the BASE_PATH prefix (handle_path), the app only knows
    it as root_path: the no-store header must still reach the streamed transcript.
    (``client`` only for its teardown, which disposes this loop's connections.)"""
    from httpx import ASGITransport, AsyncClient

    from app.main import create_app

    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    monkeypatch.setattr(settings, "base_path", "/whisperx")
    user = create_user()
    job = _finished(create_job, user)
    fake_minio.set_object(TRANSCRIPTS, f"transcripts/{user.id}/job/result.txt", b"hello world")
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        assert (await login(c, user)).status_code == 200
        # The browser sends the BASE_PATH-scoped cookies to the outer proxy, which
        # forwards them with the stripped path.
        for cookie in list(c.cookies.jar):
            c.cookies.set(cookie.name, cookie.value)
        r = await c.get(f"/api/jobs/{job.id_str}/artifact/txt")
        assert r.status_code == 200, r.text
        assert r.content == b"hello world"
        assert r.headers["cache-control"] == "no-store"
        url = (await c.get(f"/api/jobs/{job.id_str}/download/txt")).json()["url"]
        assert url == f"/whisperx/api/jobs/{job.id_str}/artifact/txt"
