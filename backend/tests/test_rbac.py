"""Role-based access control: admin-only routes and scope=all gating."""

from __future__ import annotations

import pytest

from app.models import AppRole

pytestmark = pytest.mark.asyncio


async def test_normal_user_cannot_list_admin_users_403(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.get("/api/admin/users")
    assert r.status_code == 403
    assert r.json()["detail"] == "Keine Berechtigung"


async def test_admin_can_list_users_200(client, create_user, login):
    admin = create_user(role=AppRole.admin)
    create_user()  # a second, non-admin user so the list has >1 entry
    await login(client, admin)
    r = await client.get("/api/admin/users")
    assert r.status_code == 200
    emails = {u["email"] for u in r.json()}
    assert admin.email in emails
    assert len(r.json()) == 2


async def test_scope_all_forbidden_for_normal_user_403(client, create_user, login):
    user = create_user()
    await login(client, user)
    r = await client.get("/api/jobs", params={"scope": "all"})
    assert r.status_code == 403
    assert r.json()["detail"] == "Nur für Admins"


async def test_scope_all_allowed_for_admin_200(client, create_user, create_job, login):
    admin = create_user(role=AppRole.admin)
    other = create_user()
    create_job(other, original_filename="other-users-file.wav")
    await login(client, admin)
    r = await client.get("/api/jobs", params={"scope": "all"})
    assert r.status_code == 200
    body = r.json()
    # Admin with scope=all sees jobs owned by other users.
    assert body["total"] == 1
    assert body["jobs"][0]["original_filename"] == "other-users-file.wav"


async def test_scope_own_admin_sees_only_own(client, create_user, create_job, login):
    admin = create_user(role=AppRole.admin)
    other = create_user()
    create_job(other)  # not owned by admin
    await login(client, admin)
    r = await client.get("/api/jobs")  # default scope=own
    assert r.status_code == 200
    assert r.json()["total"] == 0
