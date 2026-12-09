"""Admin user management at its edges: malformed ids, disabling and role changes (both
end the account's sessions for good), re-enabling and no-op updates (neither ends a
session), accounts that change between the check and the action (erased meanwhile, the
only other admin disabled meanwhile, an erasure requested while a PATCH runs), and
export links that only the admin who asked for them can use."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from psycopg.errors import LockNotAvailable
from sqlalchemy import event, select, text, update
from sqlalchemy.exc import OperationalError

from app.admin.routes import _to_admin_user
from app.audit import (
    DATA_EXPORTED,
    ROLE_CHANGED,
    USER_DELETED,
    USER_DELETION_REQUESTED,
    USER_DISABLED,
)
from app.config import settings
from app.db import SyncSessionLocal, async_engine
from app.models import AppRole, ApprovalStatus, AuditEvent, IdentityProvider, User
from app.privacy import erasure, policy
from tests.conftest import BASE_URL

_MISSING = "Nutzer nicht gefunden"


def _audit(*event_types: str) -> list[tuple[str, object, dict | None]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.event_type, AuditEvent.actor_user_id, AuditEvent.detail)
            .where(AuditEvent.event_type.in_(event_types))
            .order_by(AuditEvent.ts)
        )
        return [tuple(r) for r in rows]


def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _set_user(user_id, **values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(User).where(User.id == user_id).values(**values))
        db.commit()


@asynccontextmanager
async def _signed_in(user, login) -> AsyncIterator[AsyncClient]:
    """A second browser: ``user``'s own session next to the admin's."""
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE_URL) as theirs:
        assert (await login(theirs, user)).status_code == 200
        assert (await theirs.get("/api/auth/me")).status_code == 200
        yield theirs


# ---- PATCH /admin/users/{id} --------------------------------------------------------
@pytest.mark.asyncio
async def test_patch_with_a_malformed_id_is_404(client, create_user, login, csrf_headers):
    await login(client, create_user(role=AppRole.admin))
    r = await client.patch(
        "/api/admin/users/not-a-uuid", json={"disabled": True}, headers=csrf_headers(client)
    )
    assert r.status_code == 404
    assert r.json()["detail"] == _MISSING


@pytest.mark.asyncio
async def test_patch_of_an_account_being_erased_is_refused(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    leaving = create_user(disabled=True, deletion_requested_at=datetime.now(UTC))
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{leaving.id}", json={"disabled": False}, headers=csrf_headers(client)
    )
    assert r.status_code == 409
    assert r.json()["detail"] == "Das Konto wird gerade gelöscht"
    assert _user(leaving.id).disabled is True  # stays locked until the erasure is done
    assert _audit(USER_DISABLED) == []


@pytest.mark.asyncio
async def test_disabling_ends_the_sessions_of_the_account(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    async with _signed_in(target, login) as theirs:
        r = await client.patch(
            f"/api/admin/users/{target.id}", json={"disabled": True}, headers=csrf_headers(client)
        )
        assert r.status_code == 200, r.text
        assert r.json()["disabled"] is True
        assert (await theirs.get("/api/auth/me")).status_code == 401
        # Ended, not only refused while the account is disabled: enabled again behind
        # the API's back, the old (possibly stolen) session does not come back.
        _set_user(target.id, disabled=False)
        assert (await theirs.get("/api/auth/me")).status_code == 401
    assert _audit(USER_DISABLED, ROLE_CHANGED) == [
        (USER_DISABLED, admin.id, {"target": target.id_str, "disabled": True})
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after"), [(AppRole.user, AppRole.admin), (AppRole.admin, AppRole.user)]
)
async def test_a_role_change_ends_the_sessions_of_the_account(
    client, create_user, login, csrf_headers, before, after
):
    admin = create_user(role=AppRole.admin)
    target = create_user(role=before)
    await login(client, admin)
    async with _signed_in(target, login) as theirs:
        r = await client.patch(
            f"/api/admin/users/{target.id}",
            json={"role": after.value},
            headers=csrf_headers(client),
        )
        assert r.status_code == 200, r.text
        assert r.json()["role"] == after.value
        # The account stays enabled: only the end of the session explains the 401.
        assert (await theirs.get("/api/auth/me")).status_code == 401
    assert _user(target.id).disabled is False
    assert _audit(USER_DISABLED, ROLE_CHANGED) == [
        (ROLE_CHANGED, admin.id, {"target": target.id_str, "role": after.value})
    ]


@pytest.mark.asyncio
async def test_enabling_keeps_the_sessions_and_is_audited(client, create_user, login, csrf_headers):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    async with _signed_in(target, login) as theirs:
        _set_user(target.id, disabled=True)  # disabled in the database, session kept
        r = await client.patch(
            f"/api/admin/users/{target.id}", json={"disabled": False}, headers=csrf_headers(client)
        )
        assert r.status_code == 200, r.text
        assert r.json()["disabled"] is False
        # Gaining access needs no re-evaluation of privileges: the session lives on.
        assert (await theirs.get("/api/auth/me")).status_code == 200
    assert _user(target.id).disabled is False
    assert _audit(USER_DISABLED, ROLE_CHANGED) == [
        (USER_DISABLED, admin.id, {"target": target.id_str, "disabled": False})
    ]


@pytest.mark.asyncio
async def test_an_update_that_changes_nothing_is_not_audited(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    # The same role for an SSO account is no attempt to override Keycloak.
    sso = create_user(provider=IdentityProvider.keycloak, password=None)
    await login(client, admin)
    async with _signed_in(target, login) as theirs:
        for account in (target, sso):
            r = await client.patch(
                f"/api/admin/users/{account.id}",
                json={"role": "user", "disabled": False},
                headers=csrf_headers(client),
            )
            assert r.status_code == 200, r.text
            assert (r.json()["role"], r.json()["disabled"]) == ("user", False)
        assert (await theirs.get("/api/auth/me")).status_code == 200
    assert _audit(USER_DISABLED, ROLE_CHANGED) == []


@pytest.mark.asyncio
async def test_disabling_another_admin_is_allowed_while_one_stays_active(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    other = create_user(role=AppRole.admin)
    await login(client, admin)
    r = await client.patch(
        f"/api/admin/users/{other.id}", json={"disabled": True}, headers=csrf_headers(client)
    )
    assert r.status_code == 200, r.text
    assert (r.json()["role"], r.json()["disabled"]) == ("admin", True)
    # The caller is now the last active admin: it cannot lock itself out.
    r = await client.patch(
        f"/api/admin/users/{admin.id}", json={"disabled": True}, headers=csrf_headers(client)
    )
    assert r.status_code == 409
    assert _user(admin.id).disabled is False


@pytest.mark.asyncio
async def test_disabling_an_admin_that_is_already_disabled_is_a_no_op(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)  # the only active admin
    retired = create_user(role=AppRole.admin, disabled=True)
    await login(client, admin)
    # Nothing changes, so the last-admin guard has nothing to protect.
    r = await client.patch(
        f"/api/admin/users/{retired.id}", json={"disabled": True}, headers=csrf_headers(client)
    )
    assert r.status_code == 200, r.text
    assert (r.json()["role"], r.json()["disabled"]) == ("admin", True)
    assert _audit(USER_DISABLED, ROLE_CHANGED) == []


# ---- PATCH while another request changes the account ---------------------------------
def _reads_account(statement: str, parameters, user_id) -> bool:
    values = parameters.values() if isinstance(parameters, dict) else parameters or ()
    return (
        statement.lstrip().upper().startswith("SELECT")
        and "FROM users" in statement
        and str(user_id) in {str(v) for v in values}
    )


def _row_is_free(user_id) -> bool:
    """Whether another transaction could lock the account row right now."""
    with SyncSessionLocal() as db:
        try:
            db.execute(
                text("SELECT id FROM users WHERE id = :id FOR UPDATE NOWAIT"), {"id": user_id}
            )
        except OperationalError as exc:
            if not isinstance(exc.orig, LockNotAvailable):
                raise
            return False  # someone else holds the row
        return True  # leaving the block rolls back and frees the row again


@pytest.mark.asyncio
async def test_an_erasure_requested_during_a_patch_is_not_undone(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user(disabled=True)  # disabled earlier, about to be enabled again
    await login(client, admin)
    waiting: list[uuid.UUID] = []
    arrived: list[bool] = []

    def _erasure_arrives(conn, cursor, statement, parameters, context, executemany) -> None:
        # Another admin requests the erasure right after the PATCH has read the account.
        if arrived or not _reads_account(statement, parameters, target.id):
            return
        arrived.append(True)
        if _row_is_free(target.id):
            erasure.request_user_erasure(target.id, by="admin")
        else:
            waiting.append(target.id)  # blocks on the row until the PATCH has committed

    event.listen(async_engine.sync_engine, "after_cursor_execute", _erasure_arrives)
    try:
        r = await client.patch(
            f"/api/admin/users/{target.id}", json={"disabled": False}, headers=csrf_headers(client)
        )
    finally:
        event.remove(async_engine.sync_engine, "after_cursor_execute", _erasure_arrives)
    for user_id in waiting:  # the row is free again: the waiting erasure goes ahead
        erasure.request_user_erasure(user_id, by="admin")

    assert arrived == [True]
    assert r.status_code == 200, r.text
    assert r.json()["disabled"] is False
    # The account being erased stays locked: not overwritten with disabled=false ...
    row = _user(target.id)
    assert row.deletion_requested_at is not None
    assert row.disabled is True
    # ... because the PATCH held the row from its read to its commit and went first.
    assert waiting == [target.id]
    assert [e for e, _, _ in _audit(USER_DISABLED, USER_DELETION_REQUESTED)] == [
        USER_DISABLED,
        USER_DELETION_REQUESTED,
    ]


# ---- DELETE /admin/users/{id}: the account changes before the erasure runs ----------
@pytest.mark.asyncio
async def test_delete_of_an_account_that_vanished_meanwhile_is_404(
    client, create_user, login, csrf_headers, monkeypatch
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    real_erase = erasure.erase_user

    def _erased_concurrently(user_id, **kwargs):
        # Another erasure finished between the route's lookup and this one.
        with SyncSessionLocal() as db:
            db.delete(db.get(User, user_id))
            db.commit()
        return real_erase(user_id, **kwargs)

    monkeypatch.setattr(erasure, "erase_user", _erased_concurrently)
    await login(client, admin)
    r = await client.delete(f"/api/admin/users/{target.id}", headers=csrf_headers(client))
    assert r.status_code == 404
    assert r.json()["detail"] == _MISSING
    assert _audit(USER_DELETION_REQUESTED, USER_DELETED) == []


@pytest.mark.asyncio
async def test_delete_refused_when_the_caller_was_disabled_meanwhile(
    client, create_user, login, csrf_headers, monkeypatch
):
    admin = create_user(role=AppRole.admin)
    other_admin = create_user(role=AppRole.admin)
    real_erase = erasure.erase_user

    def _caller_disabled_concurrently(user_id, **kwargs):
        # A second admin disabled the caller in the meantime: erasing the target
        # would leave no enabled admin.
        _set_user(admin.id, disabled=True)
        return real_erase(user_id, **kwargs)

    monkeypatch.setattr(erasure, "erase_user", _caller_disabled_concurrently)
    await login(client, admin)
    r = await client.delete(f"/api/admin/users/{other_admin.id}", headers=csrf_headers(client))
    assert r.status_code == 409
    assert r.json()["detail"] == "Letzter Admin"
    row = _user(other_admin.id)
    assert (row.disabled, row.deletion_requested_at) == (False, None)
    assert _audit(USER_DELETION_REQUESTED, USER_DELETED) == []


# ---- Admin export: the account is erased between the link and the download ----------
@pytest.mark.asyncio
async def test_export_link_of_an_account_erased_meanwhile_is_404(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    link = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    assert link.status_code == 200, link.text
    assert link.json()["url"].startswith(f"{settings.base_path}/api/admin/users/{target.id}/")

    gone = await client.delete(f"/api/admin/users/{target.id}", headers=csrf_headers(client))
    assert gone.status_code == 204

    r = await client.get(link.json()["url"])
    assert r.status_code == 404
    assert r.json()["detail"] == _MISSING
    assert _audit(DATA_EXPORTED) == []


@pytest.mark.asyncio
async def test_an_export_link_works_only_for_the_admin_who_asked_for_it(
    client, create_user, login, csrf_headers
):
    admin = create_user(role=AppRole.admin)
    other_admin = create_user(role=AppRole.admin)
    target = create_user()
    await login(client, admin)
    link = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    assert link.status_code == 200, link.text

    async with _signed_in(other_admin, login) as theirs:
        r = await theirs.get(link.json()["url"])
    assert r.status_code == 404
    assert "Export-Link" in r.json()["detail"]
    assert _audit(DATA_EXPORTED) == []


# ---- The response model --------------------------------------------------------------
@pytest.mark.unit
def test_admin_user_without_retention_has_no_deletion_date():
    last_seen = datetime(2026, 1, 1, tzinfo=UTC)
    user = User(
        email="a@example.com",
        display_name=None,
        app_role=AppRole.user,
        identity_provider=IdentityProvider.local,
        disabled=False,
        totp_enabled=False,
        created_at=last_seen,
        last_login_at=None,
        last_activity_at=last_seen,
        deletion_requested_at=None,
        approval_status=ApprovalStatus.approved,
    )
    assert _to_admin_user(user).inactive_deletion_at is None

    on = policy.EffectiveRetention(
        policy=policy.env_policy(settings).model_copy(
            update={"mode": "on", "inactive_account_days": 30}
        ),
        mode="on",
        locked=False,
        preview_required=False,
    )
    assert _to_admin_user(user, on).inactive_deletion_at == last_seen + timedelta(days=30)

    # An account already being erased gets no date, even with its disabled flag clear.
    user.deletion_requested_at = last_seen + timedelta(days=1)
    leaving = _to_admin_user(user, on)
    assert (leaving.deletion_pending, leaving.inactive_deletion_at) == (True, None)
