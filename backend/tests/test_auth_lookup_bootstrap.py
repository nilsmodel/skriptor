"""User lookup by id (app/auth/service.py) and the first-run admin bootstrap
(app/auth/bootstrap.py): a malformed id finds nobody (a session pointing at one is
refused, not a 500), and the bootstrap creates an admin only with both credentials
set and only into an empty users table."""

from __future__ import annotations

import uuid

import pytest
from fastapi import Response
from sqlalchemy import select

from app.auth.bootstrap import bootstrap_admin
from app.auth.service import get_user_by_id
from app.config import settings
from app.db import AsyncSessionLocal, SyncSessionLocal
from app.models import AppRole, AuditEvent, User
from app.security.sessions import create_session

pytestmark = pytest.mark.asyncio

SID_COOKIE = settings.effective_cookie_name


def _users() -> list[tuple[str, AppRole]]:
    with SyncSessionLocal() as db:
        return [tuple(r) for r in db.execute(select(User.email, User.app_role)).all()]


def _audit_types() -> list[str]:
    with SyncSessionLocal() as db:
        return list(db.scalars(select(AuditEvent.event_type)))


# `client` is requested only for its teardown (disposes this loop's async engine).
async def test_lookup_by_id_takes_a_uuid_or_its_text_and_ignores_garbage(client, create_user):
    user = create_user()
    async with AsyncSessionLocal() as db:
        assert (await get_user_by_id(db, user.id)).email == user.email
        assert (await get_user_by_id(db, user.id_str)).email == user.email
        assert await get_user_by_id(db, "not-a-uuid") is None
        assert await get_user_by_id(db, uuid.uuid4()) is None


async def test_session_with_a_malformed_user_id_is_refused(client):
    sid, _ = await create_session(Response(), user_id="not-a-uuid", auth_method="local")
    client.cookies.set(SID_COOKIE, sid)
    r = await client.get("/api/auth/me")
    assert (r.status_code, r.json()) == (401, {"detail": "Nicht angemeldet"})


@pytest.mark.parametrize(
    ("email", "password"),
    [("", "boot-pw-for-tests"), ("boot@example.com", ""), ("boot@example.com", "   ")],
    ids=["no-email", "no-password", "blank-password"],
)
async def test_bootstrap_needs_both_credentials(client, monkeypatch, email, password):
    monkeypatch.setattr(settings, "bootstrap_admin_email", email)
    monkeypatch.setattr(settings, "bootstrap_admin_password", password)
    await bootstrap_admin()
    assert _users() == []
    assert _audit_types() == []


async def test_bootstrap_does_nothing_once_an_account_exists(client, create_user, monkeypatch):
    existing = create_user(email="first@example.com")
    monkeypatch.setattr(settings, "bootstrap_admin_email", "boot@example.com")
    monkeypatch.setattr(settings, "bootstrap_admin_password", "boot-pw-for-tests")
    await bootstrap_admin()
    assert _users() == [(existing.email, AppRole.user)]
    assert _audit_types() == []
