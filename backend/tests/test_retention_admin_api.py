"""Admin API around retention runs (app/admin/retention_routes.py): preview, "run
now", run history and lifecycle status.

None of these calls deletes anything: a preview only counts (also for unsaved
periods and while RETENTION_LOCKED=true), and "run now" only asks the
maintenance service, which then works in the effective mode."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.audit import RETENTION_RUN_REQUESTED
from app.config import settings
from app.db import SyncSessionLocal
from app.maintenance import Maintenance
from app.models import AppRole, AuditEvent, Job, JobStatus, RetentionRun, RuntimeSettings
from app.privacy import retention

pytestmark = pytest.mark.asyncio

URL = "/api/admin/settings/retention"
UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
NOW = datetime.now(UTC)
DAY = timedelta(days=1)

_POLICY = {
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


def _set_row(**values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(RuntimeSettings).where(RuntimeSettings.id == 1).values(**values))
        db.commit()


def _row() -> RuntimeSettings:
    with SyncSessionLocal() as db:
        return db.get(RuntimeSettings, 1)


def _audit_rows() -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(AuditEvent).order_by(AuditEvent.ts)).scalars())


def _runs() -> list[RetentionRun]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(RetentionRun)).scalars())


def _jobs() -> list[Job]:
    with SyncSessionLocal() as db:
        return list(db.execute(select(Job)).scalars())


@pytest_asyncio.fixture
async def admin_client(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    client.admin = admin
    return client


def _old_job(create_job, user, *, days_ago: int, status=JobStatus.succeeded, nbytes=1000):
    end = NOW - days_ago * DAY
    return create_job(
        user,
        status=status,
        created_at=end - timedelta(hours=1),
        finished_at=end,
        artifacts=[("txt", f"transcripts/{user.id}/x/result.txt", nbytes)]
        if status == JobStatus.succeeded
        else None,
    )


# ---- Access ------------------------------------------------------------------------
async def test_requires_login(client):
    assert (await client.get(f"{URL}/runs")).status_code == 401
    assert (await client.get(f"{URL}/lifecycle")).status_code == 401


async def test_non_admins_get_403(client, create_user, login, csrf_headers):
    await login(client, create_user())
    h = csrf_headers(client)
    assert (await client.post(f"{URL}/preview", json={}, headers=h)).status_code == 403
    assert (await client.post(f"{URL}/run", headers=h)).status_code == 403
    assert (await client.get(f"{URL}/runs")).status_code == 403
    assert (await client.get(f"{URL}/lifecycle")).status_code == 403
    assert _row().retention_run_requested_at is None


async def test_preview_and_run_require_csrf(admin_client):
    no_token = {"Origin": "http://testserver"}
    assert (await admin_client.post(f"{URL}/preview", json={}, headers=no_token)).status_code == 403
    assert (await admin_client.post(f"{URL}/run", headers=no_token)).status_code == 403
    assert _row().retention_run_requested_at is None


# ---- Preview -----------------------------------------------------------------------
async def test_preview_counts_the_configured_policy_and_deletes_nothing(
    admin_client, csrf_headers, create_user, create_job
):
    user = create_user()
    due = _old_job(create_job, user, days_ago=40, nbytes=2048)
    _old_job(create_job, user, days_ago=5)  # within the period
    _old_job(create_job, user, days_ago=10, status=JobStatus.failed)  # failed: 7 days
    audit_before = len(_audit_rows())

    r = await admin_client.post(f"{URL}/preview", json={}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text
    body = r.json()
    c = body["counts"]
    assert c["transcripts"] == 1 and c["transcript_bytes"] == 2048
    assert c["job_records"] == 1 and c["failed_job_records"] == 1
    assert c["media"] == 3  # finished more than 10 minutes ago (delete on completion)
    assert c["stale_jobs"] == 0 and c["erasures_pending"] == 0
    assert body["deletions"] == sum(c[k] for k in retention.PREVIEW_DELETION_KEYS)
    assert body["inactive_accounts"] == [] and body["inactive_accounts_truncated"] is False

    # Read-only: the configured mode is still the preview, nothing is gone, and a
    # preview is neither a run nor an audited action.
    assert {j.id for j in _jobs()} >= {due.id}
    assert len(_jobs()) == 3
    assert _runs() == []
    assert len(_audit_rows()) == audit_before


async def test_preview_evaluates_unsaved_periods_and_ignores_their_mode(
    admin_client, csrf_headers, create_user, create_job
):
    user = create_user()
    _old_job(create_job, user, days_ago=20)
    h = csrf_headers(admin_client)

    default = (await admin_client.post(f"{URL}/preview", json={}, headers=h)).json()
    assert default["counts"]["transcripts"] == 0

    shorter = {**_POLICY, "mode": "off", "transcript_days": 14, "job_days": 14}
    r = await admin_client.post(f"{URL}/preview", json={"retention": shorter}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["transcripts"] == 1
    assert r.json()["counts"]["job_records"] == 1
    # Nothing was saved.
    assert _row().retention_transcript_days == 30


async def test_preview_lists_inactive_accounts_for_the_admin_only(
    admin_client, csrf_headers, create_user, monkeypatch
):
    from app.admin import retention_routes

    monkeypatch.setattr(retention_routes, "PREVIEW_ACCOUNT_LIMIT", 2)
    oldest = create_user(email="oldest@example.com", last_activity_at=NOW - 400 * DAY)
    create_user(email="older@example.com", last_activity_at=NOW - 300 * DAY)
    create_user(email="old@example.com", last_activity_at=NOW - 200 * DAY)
    create_user(email="recent@example.com", last_activity_at=NOW - 10 * DAY)
    # Never selected: admins and disabled accounts.
    create_user(email="admin2@example.com", role=AppRole.admin, last_activity_at=NOW - 500 * DAY)
    create_user(email="paused@example.com", disabled=True, last_activity_at=NOW - 500 * DAY)

    candidate = {**_POLICY, "inactive_account_days": 180}
    r = await admin_client.post(
        f"{URL}/preview", json={"retention": candidate}, headers=csrf_headers(admin_client)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["counts"]["accounts"] == 3
    assert [a["email"] for a in body["inactive_accounts"]] == [
        "oldest@example.com",
        "older@example.com",
    ]
    assert body["inactive_accounts"][0]["id"] == oldest.id_str
    assert body["inactive_accounts_truncated"] is True
    # The addresses go to the response only: no audit row, no run log.
    assert not any("@example.com" in str(a.detail) for a in _audit_rows())
    assert _runs() == []


async def test_preview_rejects_contradictory_or_unknown_values(admin_client, csrf_headers):
    h = csrf_headers(admin_client)
    bad = {**_POLICY, "transcript_days": 0, "job_days": 30}
    r = await admin_client.post(f"{URL}/preview", json={"retention": bad}, headers=h)
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "retention_jobs_outlive_unlimited_transcripts"
    r = await admin_client.post(f"{URL}/preview", json={"retention": _POLICY, "x": 1}, headers=h)
    assert r.status_code == 422
    r = await admin_client.post(
        f"{URL}/preview", json={"retention": {**_POLICY, "audit_days": 4000}}, headers=h
    )
    assert r.status_code == 422


async def test_preview_works_while_locked(admin_client, csrf_headers, monkeypatch):
    monkeypatch.setattr(settings, "retention_locked", True)
    r = await admin_client.post(f"{URL}/preview", json={}, headers=csrf_headers(admin_client))
    assert r.status_code == 200, r.text


# ---- Run now -----------------------------------------------------------------------
async def test_run_request_is_stored_and_audited(admin_client, csrf_headers):
    changed_before = _row().updated_at
    r = await admin_client.post(f"{URL}/run", headers=csrf_headers(admin_client))
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["effective_mode"] == "dry_run"
    row = _row()
    assert row.retention_run_requested_at is not None
    assert datetime.fromisoformat(body["run_requested_at"]) == row.retention_run_requested_at
    # Not a settings change.
    assert row.updated_at == changed_before
    events = [a for a in _audit_rows() if a.event_type == RETENTION_RUN_REQUESTED]
    assert [(e.actor_user_id, e.detail) for e in events] == [
        (admin_client.admin.id, {"mode": "dry_run"})
    ]


async def test_run_request_is_served_by_the_maintenance_service(
    admin_client, csrf_headers, create_user, create_job
):
    # Upgrade preview pending, configured "on": the requested run only counts.
    _set_row(retention_mode="on", retention_preview_required=True)
    user = create_user()
    job = _old_job(create_job, user, days_ago=40)

    r = await admin_client.post(f"{URL}/run", headers=csrf_headers(admin_client))
    assert r.status_code == 202
    assert r.json()["effective_mode"] == "dry_run"

    service = Maintenance(heartbeat=lambda: None)
    # The first poll serves the request (also the scheduled run's slot).
    assert service.tick() == "manual"

    runs = (await admin_client.get(f"{URL}/runs")).json()
    assert runs["run_requested_at"] is None
    (run,) = runs["runs"]
    assert (run["trigger"], run["mode"]) == ("manual", "dry_run")
    assert run["counts"]["transcripts"] == 1 and "transcripts" in run["counts"]["preview"]
    assert [j.id for j in _jobs()] == [job.id]  # counted, not deleted


# ---- Run history -------------------------------------------------------------------
def _add_run(started_at, **fields) -> None:
    with SyncSessionLocal() as db:
        db.add(
            RetentionRun(
                started_at=started_at,
                finished_at=started_at + timedelta(seconds=5),
                trigger=fields.pop("trigger", "schedule"),
                mode=fields.pop("mode", "on"),
                counts=fields.pop("counts", {"changed": 0}),
                **fields,
            )
        )
        db.commit()


async def test_runs_newest_first_with_limit_and_pending_erasures(admin_client, create_user):
    _add_run(NOW - 2 * DAY, trigger="cli")
    _add_run(
        NOW - DAY,
        counts={"transcripts": 4, "changed": 4, "lifecycle": {"uploads": "ok"}},
        errors=1,
        error_summary="transcripts: object storage error (1)",
    )
    _add_run(NOW - 3 * DAY, trigger="manual", mode="dry_run")
    create_user(deletion_requested_at=NOW, disabled=True)

    body = (await admin_client.get(f"{URL}/runs", params={"limit": 2})).json()
    assert [r["trigger"] for r in body["runs"]] == ["schedule", "cli"]
    newest = body["runs"][0]
    assert newest["counts"]["transcripts"] == 4
    assert newest["counts"]["lifecycle"] == {"uploads": "ok"}
    assert (newest["errors"], newest["error_summary"]) == (
        1,
        "transcripts: object storage error (1)",
    )
    assert body["erasures_pending"] == 1
    assert body["run_requested_at"] is None
    assert (await admin_client.get(f"{URL}/runs", params={"limit": 0})).status_code == 422


# ---- Lifecycle status --------------------------------------------------------------
async def test_lifecycle_has_no_rules_outside_mode_on(admin_client, fake_minio):
    body = (await admin_client.get(f"{URL}/lifecycle")).json()
    assert body["effective_mode"] == "dry_run"
    assert {a["area"]: (a["days"], a["state"]) for a in body["areas"]} == {
        "uploads": (None, "ok"),
        "transcripts": (None, "ok"),
    }
    # A rule left behind (e.g. by the former minio-init) is drift in preview.
    fake_minio.lifecycle[UPLOADS] = {"": 3}
    body = (await admin_client.get(f"{URL}/lifecycle")).json()
    assert {a["area"]: a["state"] for a in body["areas"]}["uploads"] == "drift"


async def test_lifecycle_in_mode_on_reports_missing_ok_and_error(admin_client, fake_minio):
    _set_row(retention_mode="on")
    body = (await admin_client.get(f"{URL}/lifecycle")).json()
    areas = {a["area"]: a for a in body["areas"]}
    assert body["effective_mode"] == "on"
    uploads_days = max(3 + 7, retention.upload_lifecycle_min_days())
    assert (areas["uploads"]["days"], areas["uploads"]["state"]) == (uploads_days, "missing")
    assert (areas["transcripts"]["days"], areas["transcripts"]["state"]) == (37, "missing")
    assert areas["uploads"]["bucket"] == UPLOADS
    # Reading the status changes nothing in the buckets.
    assert fake_minio.lifecycle == {}

    retention.sync_lifecycle()
    body = (await admin_client.get(f"{URL}/lifecycle")).json()
    assert {a["state"] for a in body["areas"]} == {"ok"}

    fake_minio.fail_lifecycle.add(TRANSCRIPTS)
    body = (await admin_client.get(f"{URL}/lifecycle")).json()
    assert {a["area"]: a["state"] for a in body["areas"]}["transcripts"] == "error"
