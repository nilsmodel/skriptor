"""Tenant isolation / IDOR: one user must never reach another user's job."""

from __future__ import annotations

import pytest

from app.models import AppRole, JobStatus

pytestmark = pytest.mark.asyncio


async def test_user_b_cannot_get_user_a_job_404(client, create_user, create_job, login):
    user_a = create_user()
    user_b = create_user()
    job = create_job(user_a)

    await login(client, user_b)
    r = await client.get(f"/api/jobs/{job.id_str}")
    assert r.status_code == 404
    assert r.json()["detail"] == "Job nicht gefunden"


async def test_user_b_cannot_download_user_a_artifact_404(client, create_user, create_job, login):
    user_a = create_user()
    user_b = create_user()
    job = create_job(
        user_a,
        status=JobStatus.succeeded,
        artifacts=[("txt", f"transcripts/{user_a.id}/x/out.txt", 42)],
    )

    await login(client, user_b)
    r = await client.get(f"/api/jobs/{job.id_str}/download/txt")
    # Foreign job is invisible -> 404 at the job lookup, not the artifact lookup.
    assert r.status_code == 404
    assert r.json()["detail"] == "Job nicht gefunden"


async def test_user_b_cannot_cancel_user_a_job_404(
    client, create_user, create_job, login, csrf_headers
):
    user_a = create_user()
    user_b = create_user()
    job = create_job(user_a, status=JobStatus.pending)

    await login(client, user_b)
    r = await client.post(f"/api/jobs/{job.id_str}/cancel", headers=csrf_headers(client))
    assert r.status_code == 404


async def test_user_b_cannot_delete_user_a_job_404(
    client, create_user, create_job, login, csrf_headers, fake_celery
):
    user_a = create_user()
    user_b = create_user()
    job = create_job(user_a, status=JobStatus.pending)

    await login(client, user_b)
    r = await client.delete(f"/api/jobs/{job.id_str}", headers=csrf_headers(client))
    assert r.status_code == 404
    # Nothing was revoked/cleaned up for the foreign job.
    assert fake_celery.revoked == []


async def test_owner_can_get_own_job_200(client, create_user, create_job, login):
    owner = create_user()
    job = create_job(owner, original_filename="mine.wav")

    await login(client, owner)
    r = await client.get(f"/api/jobs/{job.id_str}")
    assert r.status_code == 200
    assert r.json()["original_filename"] == "mine.wav"


async def test_admin_can_get_any_job_200(client, create_user, create_job, login):
    owner = create_user()
    admin = create_user(role=AppRole.admin)
    job = create_job(owner, original_filename="someone-elses.wav")

    await login(client, admin)
    r = await client.get(f"/api/jobs/{job.id_str}")
    assert r.status_code == 200
    assert r.json()["original_filename"] == "someone-elses.wav"
