"""Self-service rights while something else changes the account (app/privacy/
account_routes.py, the export in app/privacy/export.py): the other admin leaves
between the route's check and the erasure, an admin erases the account while it
deletes itself, and an account vanishes between the export link and the
download."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.audit import DATA_EXPORTED, USER_DELETED, USER_DELETION_REQUESTED
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AppRole, AuditEvent, User
from app.privacy import erasure, export

SID_COOKIE = settings.effective_cookie_name
CSRF_COOKIE = settings.effective_csrf_cookie_name

pytestmark = pytest.mark.asyncio


def _user(user_id) -> User | None:
    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _audit(event_type: str) -> list[AuditEvent]:
    with SyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.event_type == event_type)
        return list(db.execute(stmt.order_by(AuditEvent.ts)).scalars())


def _cookies_cleared(resp) -> bool:
    set_cookie = " ".join(resp.headers.get_list("set-cookie"))
    return f'{SID_COOKIE}=""' in set_cookie and f'{CSRF_COOKIE}=""' in set_cookie


async def _delete_self(client, csrf_headers, user):
    body = {"email": user.email, "password": user.password}
    return await client.request("DELETE", "/api/account", json=body, headers=csrf_headers(client))


# ---- deletion ------------------------------------------------------------------------
async def test_last_admin_after_the_other_admin_left_meanwhile(
    client, create_user, login, csrf_headers, monkeypatch
):
    admin = create_user(role=AppRole.admin)
    other = create_user(role=AppRole.admin)
    assert (await login(client, admin)).status_code == 200
    real_erase = erasure.erase_user

    def erase_after_the_other_left(user_id, **kwargs):
        # Between the route's own check and the erasure, the other admin was disabled.
        with SyncSessionLocal() as db:
            db.get(User, other.id).disabled = True
            db.commit()
        return real_erase(user_id, **kwargs)

    monkeypatch.setattr(erasure, "erase_user", erase_after_the_other_left)

    r = await _delete_self(client, csrf_headers, admin)

    assert r.status_code == 409
    assert "letzte aktive Admin" in r.json()["detail"]
    row = _user(admin.id)
    assert row.deletion_requested_at is None and row.disabled is False
    assert not _cookies_cleared(r)
    assert (await client.get("/api/auth/me")).status_code == 200
    assert _audit(USER_DELETION_REQUESTED) == []


async def test_an_account_erased_by_an_admin_meanwhile_counts_as_deleted(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch
):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    real_erase = erasure.erase_user

    def erase_after_an_admin(user_id, **kwargs):
        assert real_erase(user_id, by="admin").done  # another request, a moment earlier
        return real_erase(user_id, **kwargs)

    monkeypatch.setattr(erasure, "erase_user", erase_after_an_admin)

    r = await _delete_self(client, csrf_headers, user)

    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted", "reason": None, "logout_url": None}
    assert _cookies_cleared(r)
    assert _user(user.id) is None
    # Erased once, by the admin: the self-service request found nothing left.
    assert [e.detail["by"] for e in _audit(USER_DELETION_REQUESTED)] == ["admin"]
    assert [e.detail["by"] for e in _audit(USER_DELETED)] == ["admin"]


# ---- export --------------------------------------------------------------------------
async def test_self_export_of_an_account_gone_before_the_archive_is_built(
    client, create_user, login, csrf_headers, monkeypatch
):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    link = await client.post("/api/account/export", headers=csrf_headers(client))
    assert link.status_code == 200

    async def nothing_left(db, subject_id):
        return None

    monkeypatch.setattr(export, "collect", nothing_left)

    r = await client.get(link.json()["url"])

    assert r.status_code == 404
    assert "Export-Link" in r.json()["detail"]
    assert _audit(DATA_EXPORTED) == []


async def test_admin_export_of_an_account_erased_after_the_link(
    client, create_user, login, csrf_headers, fake_minio
):
    admin = create_user(role=AppRole.admin)
    target = create_user()
    assert (await login(client, admin)).status_code == 200
    link = await client.post(f"/api/admin/users/{target.id}/export", headers=csrf_headers(client))
    assert link.status_code == 200
    assert erasure.erase_user(target.id, by="admin").done

    r = await client.get(link.json()["url"])

    assert r.status_code == 404
    assert r.json()["detail"] == "Nutzer nicht gefunden"
    assert _audit(DATA_EXPORTED) == []
