"""Account state used by retention: the activity stamp of a sign-in, and accounts
being erased (deletion_requested_at), which can neither sign in, keep a session,
nor be enabled or promoted again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db import SyncSessionLocal
from app.manage import main
from app.models import AppRole, AuditEvent, User

_LONG_AGO = datetime(2025, 1, 1, tzinfo=UTC)


def _user(user_id) -> User:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _mark_for_deletion(user_id) -> None:
    with SyncSessionLocal() as db:
        u = db.get(User, user_id)
        u.disabled = True
        u.deletion_requested_at = datetime.now(UTC)
        db.commit()


@pytest.mark.asyncio
async def test_local_login_stamps_login_and_activity(client, create_user, login):
    user = create_user(last_activity_at=_LONG_AGO)
    assert _user(user.id).last_activity_at == _LONG_AGO
    before = datetime.now(UTC) - timedelta(seconds=1)
    assert (await login(client, user)).status_code == 200
    u = _user(user.id)
    assert u.last_activity_at >= before
    assert u.last_login_at == u.last_activity_at


@pytest.mark.asyncio
async def test_failed_login_does_not_stamp_activity(client, create_user):
    user = create_user(last_activity_at=_LONG_AGO)
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": "wrong-password-123"},  # nosec B105  # wrong password (negative test)
        headers={"Origin": "http://testserver"},
    )
    assert r.status_code == 401
    assert _user(user.id).last_activity_at == _LONG_AGO


@pytest.mark.asyncio
async def test_account_being_erased_cannot_sign_in(client, create_user, login):
    # Even if an earlier bug or a manual edit left it enabled.
    user = create_user(deletion_requested_at=datetime.now(UTC), last_activity_at=_LONG_AGO)
    r = await login(client, user)
    assert r.status_code == 401
    assert r.json()["detail"] == "E-Mail oder Passwort ungültig"  # like a wrong password
    assert _user(user.id).last_activity_at == _LONG_AGO
    with SyncSessionLocal() as db:
        details = db.execute(
            select(AuditEvent.detail).where(AuditEvent.event_type == "login_failure")
        ).scalars()
        assert [d["reason"] for d in details] == ["deletion_pending"]


@pytest.mark.asyncio
async def test_open_session_ends_when_erasure_starts(client, create_user, login):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    assert (await client.get("/api/auth/me")).status_code == 200
    with SyncSessionLocal() as db:
        db.get(User, user.id).deletion_requested_at = datetime.now(UTC)
        db.commit()
    assert (await client.get("/api/auth/me")).status_code == 401


@pytest.mark.asyncio
async def test_admin_cannot_enable_or_change_an_account_being_erased(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    _mark_for_deletion(target.id)
    await login(client, admin)
    for change in ({"disabled": False}, {"role": "admin"}):
        r = await client.patch(
            f"/api/admin/users/{target.id}", json=change, headers=csrf_headers(client)
        )
        assert r.status_code == 409
        assert r.json()["detail"] == "Das Konto wird gerade gelöscht"
    u = _user(target.id)
    assert (u.disabled, u.app_role) == (True, AppRole.user)


@pytest.mark.parametrize("password", [None, "Other-Passw0rd!x"])
def test_create_admin_refuses_an_account_being_erased(create_user, capsys, password):
    user = create_user()
    _mark_for_deletion(user.id)
    argv = ["create-admin", "--email", user.email]
    if password:
        argv += ["--password", password]
    assert main(argv) == 1
    assert "being deleted" in capsys.readouterr().err
    u = _user(user.id)
    assert (u.disabled, u.app_role, u.must_change_password) == (True, AppRole.user, False)


@pytest.mark.asyncio
async def test_admin_being_erased_does_not_count_as_active_admin(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    create_user(role=AppRole.admin, deletion_requested_at=datetime.now(UTC))
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{admin.id}", json={"role": "user"}, headers=csrf_headers(client)
    )
    assert r.status_code == 409
    assert "letzte aktive Admin" in r.json()["detail"]
