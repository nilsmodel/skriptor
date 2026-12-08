"""Two-phase account erasure (app/privacy/erasure.py) through the admin API, the
worker and the CLI: storage first and strict, jobs stopped before anything is
deleted, audit rows pseudonymised (D5), Redis state removed, sessions ended, and
an erasure never finished while a worker may still hold one of the jobs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.audit import (
    LOGIN_FAILURE,
    LOGIN_LOCKED,
    LOGIN_SUCCESS,
    OIDC_PROVISIONED,
    REAUTH_FAILURE,
    ROLE_CHANGED,
    USER_DELETED,
    USER_DELETION_REQUESTED,
)
from app.config import settings
from app.db import SyncSessionLocal
from app.manage import main as manage
from app.models import (
    AppRole,
    AuditEvent,
    IdentityProvider,
    Job,
    JobStatus,
    RuntimeSettings,
    TranscriptArtifact,
    User,
)
from app.privacy import erasure
from app.redis_client import sync_control_redis, sync_ratelimit_redis, sync_session_redis
from app.security.pseudonym import email_ref
from app.security.ratelimit import lockout_key
from app.transcription import tasks

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
ORIGIN = "http://testserver"


# ---- helpers ------------------------------------------------------------------------
def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _job(job_id) -> Job | None:
    with SyncSessionLocal() as db:
        return db.get(Job, job_id)


def _set_job(job_id, **fields) -> None:
    with SyncSessionLocal() as db:
        job = db.get(Job, job_id)
        for k, v in fields.items():
            setattr(job, k, v)
        db.commit()


def _audit(event_type: str | None = None) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).order_by(AuditEvent.ts)
        if event_type:
            stmt = stmt.where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt).scalars())


def _add_audit(event_type, *, actor=None, detail=None, ip="198.51.100.7") -> uuid.UUID:
    with SyncSessionLocal() as db:
        row = AuditEvent(
            event_type=event_type,
            actor_user_id=actor,
            source_ip=ip,
            user_agent="Mozilla/5.0 test",
            correlation_id="req-1",
            detail=detail,
        )
        db.add(row)
        db.commit()
        return row.id


def _audit_row(row_id) -> AuditEvent:
    with SyncSessionLocal() as db:
        return db.get(AuditEvent, row_id)


def _seed_objects(fake_minio, user_id, job_id) -> None:
    fake_minio.put_object(UPLOADS, f"uploads/{user_id}/{uuid.uuid4()}/source.wav")
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user_id}/{job_id}/result.txt")
    fake_minio.put_object(TRANSCRIPTS, f"transcripts/{user_id}/{job_id}/result.srt")


async def _delete(client, csrf_headers, user_id):
    return await client.delete(f"/api/admin/users/{user_id}", headers=csrf_headers(client))


async def _admin_session(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    return admin


pytestmark = pytest.mark.asyncio


# ---- complete erasure ------------------------------------------------------------------
async def test_admin_delete_erases_account_jobs_objects(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    admin = await _admin_session(client, create_user, login)
    target = create_user()
    other = create_user()
    job = create_job(
        target,
        status=JobStatus.succeeded,
        artifacts=[("txt", f"transcripts/{target.id}/x/result.txt", 10)],
    )
    _seed_objects(fake_minio, target.id, job.id)
    other_job = create_job(other, status=JobStatus.succeeded)
    _seed_objects(fake_minio, other.id, other_job.id)

    r = await _delete(client, csrf_headers, target.id)
    assert r.status_code == 204, r.text

    assert _user(target.id) is None
    assert _job(job.id) is None
    with SyncSessionLocal() as db:
        assert db.execute(select(func.count()).select_from(TranscriptArtifact)).scalar_one() == 0
    # Both prefixes of the account are gone, nothing of anybody else.
    assert fake_minio.keys(UPLOADS, f"uploads/{target.id}/") == []
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{target.id}/") == []
    assert len(fake_minio.keys(UPLOADS, f"uploads/{other.id}/")) == 1
    assert len(fake_minio.keys(TRANSCRIPTS, f"transcripts/{other.id}/")) == 2
    assert _user(other.id) is not None and _job(other_job.id) is not None

    # Accountability without personal data.
    (requested,) = _audit(USER_DELETION_REQUESTED)
    assert requested.actor_user_id == admin.id
    assert requested.source_ip is not None  # the admin's own request
    assert requested.detail == {
        "target": target.id_str,
        "by": "admin",
        "jobs_canceled": 0,
        "jobs_running": 0,
    }
    (deleted,) = _audit(USER_DELETED)
    assert deleted.actor_user_id is None
    assert (deleted.source_ip, deleted.user_agent, deleted.correlation_id) == (None, None, None)
    assert deleted.detail["target"] == target.id_str
    assert deleted.detail["by"] == "admin"
    assert deleted.detail["jobs"] == 1
    for row in (requested, deleted):
        assert target.email not in str(row.detail)


async def test_audit_rows_are_pseudonymised(client, create_user, login, csrf_headers):
    admin = await _admin_session(client, create_user, login)
    target = create_user(email="leaving@example.com")
    bystander = create_user(email="staying@example.com")
    own = [
        _add_audit(LOGIN_SUCCESS, actor=target.id),
        _add_audit(LOGIN_FAILURE, actor=target.id, detail={"email": target.email, "reason": "x"}),
        # Written without an actor (unknown or locked account), current address.
        _add_audit(LOGIN_LOCKED, detail={"email": "Leaving@Example.com"}),
        # An earlier address (SSO sync overwrites users.email), known from its own row.
        _add_audit(OIDC_PROVISIONED, actor=target.id, detail={"email": "old@example.com"}),
        _add_audit(LOGIN_LOCKED, detail={"email": "old@example.com"}),
        # Only a pseudonymous reference (audit minimisation).
        _add_audit(LOGIN_FAILURE, detail={"email_ref": email_ref(target.email), "reason": "y"}),
    ]
    kept = [
        _add_audit(LOGIN_FAILURE, actor=bystander.id, detail={"email": bystander.email}),
        _add_audit(LOGIN_LOCKED, detail={"email": "stranger@example.com"}),
        # The admin's action on the account stays as it is (it is the admin's record).
        _add_audit(ROLE_CHANGED, actor=admin.id, detail={"target": target.id_str, "role": "user"}),
    ]

    assert (await _delete(client, csrf_headers, target.id)).status_code == 204

    for row_id in own:
        row = _audit_row(row_id)
        assert row is not None  # the event itself stays (type, time, UUID)
        assert (row.source_ip, row.user_agent, row.correlation_id) == (None, None, None)
        assert "email" not in (row.detail or {}) and "email_ref" not in (row.detail or {})
    assert _audit_row(own[0]).actor_user_id == target.id  # dangling UUID kept
    assert _audit_row(own[1]).detail == {"reason": "x"}
    for row_id in kept:
        row = _audit_row(row_id)
        assert row.source_ip == "198.51.100.7"
        assert row.user_agent is not None
    assert _audit_row(kept[0]).detail == {"email": bystander.email}
    (deleted,) = _audit(USER_DELETED)
    assert deleted.detail["audit_pseudonymised"] == len(own)


async def test_redis_state_of_the_account_is_removed(client, create_user, login, csrf_headers):
    from app.main import app

    await _admin_session(client, create_user, login)
    target = create_user(email="locked@example.com")
    _add_audit(OIDC_PROVISIONED, actor=target.id, detail={"email": "former@example.com"})
    # An address known only by its reference (rows written since T87-11).
    _add_audit(
        REAUTH_FAILURE,
        actor=target.id,
        detail={"email_ref": email_ref("renamed-before@example.com")},
    )
    rl = sync_ratelimit_redis()

    # The target is signed in somewhere else.
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as other:
        r = await other.post(
            "/api/auth/login",
            json={"email": target.email, "password": target.password},
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 200
        assert (await other.get("/api/auth/me")).status_code == 200
        # Counters about the account (a successful login resets its own lockout).
        rl.set(lockout_key("locked@example.com"), 3)
        rl.set(lockout_key("former@example.com"), 2)
        rl.set(lockout_key("renamed-before@example.com"), 2)
        rl.set(f"rl:upload:hour:{target.id}", 4)
        rl.set(f"rl:job:hour:{target.id}", 4)
        rl.set(f"totp_used:{target.id}", 123)
        rl.set(lockout_key("someone-else@example.com"), 1)
        rl.set("rl:login:min:203.0.113.9", 1)

        assert (await _delete(client, csrf_headers, target.id)).status_code == 204

        assert (await other.get("/api/auth/me")).status_code == 401
    assert sync_session_redis().exists(f"usess:{target.id}") == 0

    for key in (
        lockout_key("locked@example.com"),
        lockout_key("former@example.com"),
        lockout_key("renamed-before@example.com"),
        f"rl:upload:hour:{target.id}",
        f"rl:job:hour:{target.id}",
        f"totp_used:{target.id}",
    ):
        assert rl.exists(key) == 0, key
    assert rl.exists(lockout_key("someone-else@example.com")) == 1
    assert rl.exists("rl:login:min:203.0.113.9") == 1


async def test_sso_account_is_erased_the_same_way(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    await _admin_session(client, create_user, login)
    sso = create_user(provider=IdentityProvider.keycloak, password=None)
    job = create_job(sso, status=JobStatus.failed)
    _seed_objects(fake_minio, sso.id, job.id)
    assert (await _delete(client, csrf_headers, sso.id)).status_code == 204
    assert _user(sso.id) is None
    assert fake_minio.keys(UPLOADS, f"uploads/{sso.id}/") == []


# ---- running jobs: two phases ---------------------------------------------------------
async def test_running_job_defers_the_erasure_until_the_worker_ends_it(
    client, create_user, create_job, login, csrf_headers, fake_minio, fake_celery
):
    await _admin_session(client, create_user, login)
    target = create_user()
    running = create_job(target, status=JobStatus.running)
    _set_job(running.id, started_at=datetime.now(UTC) - timedelta(minutes=5))
    queued = create_job(target, status=JobStatus.queued)
    done = create_job(target, status=JobStatus.succeeded)
    _seed_objects(fake_minio, target.id, running.id)

    r = await _delete(client, csrf_headers, target.id)
    assert r.status_code == 202
    assert r.json() == {"status": "pending", "reason": "active_jobs"}

    # Phase 1: locked out, jobs stopped, nothing deleted yet.
    u = _user(target.id)
    assert u.disabled is True
    assert u.deletion_requested_at is not None
    assert u.deletion_requested_by == "admin"
    q = _job(queued.id)
    assert q.status == JobStatus.canceled and q.finished_at is not None
    assert _job(running.id).status == JobStatus.running
    assert _job(done.id) is not None
    assert {running.id_str, queued.id_str} <= set(fake_celery.revoked)
    assert sync_control_redis().exists(f"cancel:{running.id_str}") == 1
    assert len(fake_minio.keys(TRANSCRIPTS, f"transcripts/{target.id}/")) == 2
    assert _audit(USER_DELETED) == []

    listing = (await client.get("/api/admin/users")).json()
    row = next(u for u in listing if u["id"] == target.id_str)
    assert row["deletion_pending"] is True and row["disabled"] is True
    assert row["deletion_requested_at"] is not None

    # The account can neither sign in nor be enabled again meanwhile.
    login_attempt = await client.post(
        "/api/auth/login",
        json={"email": target.email, "password": target.password},
        headers={"Origin": ORIGIN},
    )
    assert login_attempt.status_code == 401
    r = await client.patch(
        f"/api/admin/users/{target.id}", json={"disabled": False}, headers=csrf_headers(client)
    )
    assert r.status_code == 409

    # The worker observes the cancel flag and ends the job: the erasure completes.
    tasks._finalize(running.id_str, JobStatus.canceled)
    assert _user(target.id) is None
    assert _job(running.id) is None
    assert fake_minio.keys(TRANSCRIPTS, f"transcripts/{target.id}/") == []
    (deleted,) = _audit(USER_DELETED)
    assert deleted.detail["jobs"] == 3


async def test_job_within_the_hard_time_limit_still_blocks(
    client, create_user, create_job, login, csrf_headers
):
    # Hours into a long transcription (the hard limit is MAX_AUDIO_SECONDS + 40 min):
    # a worker may still hold it, so the erasure must not report completion.
    await _admin_session(client, create_user, login)
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    started = datetime.now(UTC) - timedelta(seconds=settings.task_time_limit_seconds - 600)
    _set_job(job.id, started_at=started)
    r = await _delete(client, csrf_headers, target.id)
    assert r.status_code == 202
    assert _user(target.id) is not None

    # Past the hard limit plus the margin no worker holds it any more.
    later = started + erasure.abandoned_after() + timedelta(minutes=1)
    result = erasure.finish_user_erasure(target.id, now=later)
    assert result.done is True
    assert _user(target.id) is None


async def test_abandoned_running_job_does_not_block(
    client, create_user, create_job, login, csrf_headers
):
    await _admin_session(client, create_user, login)
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    _set_job(
        job.id, started_at=datetime.now(UTC) - erasure.abandoned_after() - timedelta(minutes=5)
    )
    assert (await _delete(client, csrf_headers, target.id)).status_code == 204
    assert _job(job.id) is None


async def test_worker_hook_when_a_queued_job_is_canceled_at_start(
    client, create_user, create_job, login, csrf_headers
):
    # The worker picked the job up before phase 1 marked it canceled; _begin sees
    # the cancel flag, ends the job and finishes the owner's erasure.
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    _set_job(job.id, started_at=datetime.now(UTC))
    assert erasure.request_user_erasure(target.id, by="admin") == 1
    _set_job(job.id, status=JobStatus.queued)  # as the worker saw it
    assert tasks._begin(job.id_str) is None
    assert _user(target.id) is None


# ---- failures and retries --------------------------------------------------------------
async def test_storage_failure_keeps_everything_and_a_retry_completes(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    await _admin_session(client, create_user, login)
    target = create_user()
    job = create_job(target, status=JobStatus.succeeded)
    _seed_objects(fake_minio, target.id, job.id)
    row_id = _add_audit(LOGIN_SUCCESS, actor=target.id)
    fake_minio.fail_prefixes = {f"transcripts/{target.id}/"}

    r = await _delete(client, csrf_headers, target.id)
    assert r.status_code == 202
    assert r.json()["reason"] == "storage"
    assert _user(target.id).deletion_requested_at is not None
    assert _job(job.id) is not None
    assert _audit_row(row_id).source_ip is not None  # rolled back with the rest
    assert _audit(USER_DELETED) == []

    fake_minio.fail_prefixes = set()
    r = await _delete(client, csrf_headers, target.id)
    assert r.status_code == 204
    assert _user(target.id) is None
    assert len(_audit(USER_DELETION_REQUESTED)) == 1  # the first request counts
    assert len(_audit(USER_DELETED)) == 1


async def test_busy_when_another_finisher_holds_the_account(create_user, monkeypatch):
    target = create_user()
    erasure.request_user_erasure(target.id, by="admin")
    monkeypatch.setattr(erasure, "_LOCK_TIMEOUT", "200ms")
    engine = create_engine(settings.database_url_sync)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": target.id})
            result = erasure.finish_user_erasure(target.id)
            assert (result.done, result.reason) == (False, "busy")
    finally:
        engine.dispose()
    assert erasure.finish_user_erasure(target.id).done is True


async def test_lock_timeout_does_not_outlive_the_erasure_transaction(create_user, monkeypatch):
    # set_config(..., true) is SET LOCAL: the wait for the account row ends with the
    # transaction and must not stay on the pooled connection for the later work of the
    # worker or maintenance process. A pool of one connection, so the check after the
    # committed erasure runs on the connection that erased.
    engine = create_engine(settings.database_url_sync, pool_size=1, max_overflow=0)
    monkeypatch.setattr(
        erasure, "SyncSessionLocal", sessionmaker(engine, expire_on_commit=False, class_=Session)
    )
    show = text("SELECT current_setting('lock_timeout')")
    try:
        target = create_user()
        erasure.request_user_erasure(target.id, by="admin")
        with engine.connect() as conn:
            before = conn.execute(show).scalar_one()
        assert erasure.finish_user_erasure(target.id).done is True
        with engine.connect() as conn:
            after = conn.execute(show).scalar_one()
    finally:
        engine.dispose()
    assert _user(target.id) is None
    assert before != erasure._LOCK_TIMEOUT
    assert after == before


async def test_an_erased_account_counts_as_done():
    assert erasure.finish_user_erasure(uuid.uuid4()).done is True


async def test_finish_needs_a_request(create_user):
    target = create_user()
    with pytest.raises(ValueError):
        erasure.finish_user_erasure(target.id)
    assert _user(target.id) is not None


# ---- admin guards ----------------------------------------------------------------------
async def test_admins_guards(client, create_user, login, csrf_headers):
    admin = await _admin_session(client, create_user, login)
    r = await _delete(client, csrf_headers, admin.id)
    assert r.status_code == 409  # never oneself
    assert (await _delete(client, csrf_headers, uuid.uuid4())).status_code == 404
    assert (await _delete(client, csrf_headers, "not-a-uuid")).status_code == 404
    other_admin = create_user(role=AppRole.admin)
    assert (await _delete(client, csrf_headers, other_admin.id)).status_code == 204


async def test_service_refuses_the_last_enabled_admin(create_user):
    only = create_user(role=AppRole.admin)
    with pytest.raises(erasure.LastActiveAdmin):
        erasure.request_user_erasure(only.id, by="admin")
    u = _user(only.id)
    assert (u.disabled, u.deletion_requested_at) == (False, None)


async def test_two_admins_cannot_erase_each_other(create_user):
    a = create_user(role=AppRole.admin)
    b = create_user(role=AppRole.admin)
    erasure.request_user_erasure(b.id, by="admin", actor_id=a.id)
    # b's own request against a (sent at the same moment) must not leave nobody.
    with pytest.raises(erasure.LastActiveAdmin):
        erasure.request_user_erasure(a.id, by="admin", actor_id=b.id)
    assert _user(a.id).deletion_requested_at is None


async def test_finish_waits_while_no_other_admin_is_left(create_user):
    a = create_user(role=AppRole.admin)
    b = create_user(role=AppRole.admin)
    erasure.request_user_erasure(b.id, by="admin", actor_id=a.id)
    with SyncSessionLocal() as db:  # later, a is disabled too
        db.get(User, a.id).disabled = True
        db.commit()
    result = erasure.finish_user_erasure(b.id)
    assert (result.done, result.reason) == (False, "last_admin")
    create_user(role=AppRole.admin)  # e.g. python -m app.manage create-admin
    assert erasure.finish_user_erasure(b.id).done is True


# ---- independent of the retention mode -------------------------------------------------
@pytest.mark.parametrize("mode", ["off", "dry_run"])
async def test_pending_erasures_finish_in_every_retention_mode(create_user, mode, capsys):
    with SyncSessionLocal() as db:
        row = db.get(RuntimeSettings, 1)
        row.retention_mode = mode
        row.retention_preview_required = True
        db.commit()
    first = create_user()
    second = create_user()
    for u in (first, second):
        erasure.request_user_erasure(u.id, by="admin")
    with SyncSessionLocal() as db:
        assert set(erasure.pending_erasures(db)) == {first.id, second.id}

    assert manage(["finish-erasures"]) == 0
    assert "Erasures finished: 2, still pending: 0" in capsys.readouterr().out
    assert _user(first.id) is None and _user(second.id) is None


async def test_finish_pending_reports_what_still_waits(create_user, create_job):
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    _set_job(job.id, started_at=datetime.now(UTC))
    erasure.request_user_erasure(target.id, by="retention")
    assert erasure.finish_pending_erasures() == {"finished": 0, "pending": 1}
    assert _user(target.id).deletion_requested_by == "retention"


async def test_list_users_flags_pending_erasures(create_user, capsys):
    target = create_user(deletion_requested_at=datetime.now(UTC), disabled=True)
    assert manage(["list-users"]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if target.email in x)
    assert "deletion-pending" in line


# ---- worker: transcripts of a job deleted while it ran ---------------------------------
async def test_finalize_success_on_a_deleted_job_reports_it(create_user, create_job):
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    with SyncSessionLocal() as db:
        db.delete(db.get(Job, job.id))
        db.commit()
    key = f"transcripts/{target.id}/{job.id}/result.txt"
    assert tasks._finalize_success(job.id_str, "de", [("txt", key, 5)]) is False
    with SyncSessionLocal() as db:
        assert db.execute(select(func.count()).select_from(TranscriptArtifact)).scalar_one() == 0


async def test_no_completion_mail_to_an_account_being_erased(create_user, create_job, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    sent: list = []
    monkeypatch.setattr(tasks, "send_job_done_email", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(tasks, "_finish_owner_erasure", lambda user_id: None)
    active = create_user()
    leaving = create_user(deletion_requested_at=datetime.now(UTC), disabled=True)
    disabled = create_user(disabled=True)
    for owner in (active, leaving, disabled):
        job = create_job(owner, status=JobStatus.running)
        _set_job(job.id, started_at=datetime.now(UTC) - timedelta(hours=1))
        tasks._finalize(job.id_str, JobStatus.failed, "x")
    assert [a[0] for a in sent] == [active.email]


# ---- migration 0004 ----------------------------------------------------------------------
def _alembic(action: str, revision: str) -> None:
    import pathlib

    cfg = Config()
    cfg.set_main_option(
        "script_location", str(pathlib.Path(__file__).resolve().parent.parent / "alembic")
    )
    getattr(command, action)(cfg, revision)


def _user_columns() -> set[str]:
    engine = create_engine(settings.database_url_sync)
    try:
        return {c["name"] for c in inspect(engine).get_columns("users")}
    finally:
        engine.dispose()


async def test_migration_0004_round_trip_keeps_accounts(create_user):
    pending = create_user(deletion_requested_at=datetime.now(UTC), disabled=True)
    plain = create_user()
    try:
        _alembic("downgrade", "0003")
        assert "deletion_requested_by" not in _user_columns()
    finally:
        _alembic("upgrade", "head")
    assert "deletion_requested_by" in _user_columns()
    p, q = _user(pending.id), _user(plain.id)
    assert p.deletion_requested_at is not None and p.deletion_requested_by is None
    assert q.deletion_requested_by is None
    # Only the known values are accepted.
    with pytest.raises(IntegrityError), SyncSessionLocal() as db:
        db.get(User, plain.id).deletion_requested_by = "somebody"
        db.commit()
    # A request from before the column existed still finishes.
    assert erasure.finish_user_erasure(pending.id).done is True
    (deleted,) = _audit(USER_DELETED)
    assert deleted.detail["by"] is None


async def test_phase_two_ends_sessions_created_after_phase_one(create_user, create_job):
    target = create_user()
    job = create_job(target, status=JobStatus.running)
    _set_job(job.id, started_at=datetime.now(UTC))
    erasure.request_user_erasure(target.id, by="admin")
    # A session that slipped in between the phases (e.g. a login racing phase 1).
    sessions = sync_session_redis()
    sessions.set("sess:late-sid", "{}")
    sessions.sadd(f"usess:{target.id}", "late-sid")

    _set_job(job.id, status=JobStatus.canceled, finished_at=datetime.now(UTC))
    assert erasure.finish_user_erasure(target.id).done is True
    assert sessions.exists("sess:late-sid", f"usess:{target.id}") == 0
