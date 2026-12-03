"""OIDC callback: session only for enabled accounts; refusals reach the SPA as /login?error=."""

from __future__ import annotations

import pathlib
import re
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
import redis
import yaml
from httpx import ASGITransport, AsyncClient

from app.config import settings

ISSUER = "https://sso.example.com/realms/skriptor"
SUBJECT = "sub-disabled-test"
BASE_URL = "http://testserver"
SID_COOKIE = settings.effective_cookie_name
CSRF_COOKIE = settings.effective_csrf_cookie_name
REPO = pathlib.Path(__file__).resolve().parents[2]


def _sso_user(*, disabled: bool) -> uuid.UUID:
    from app.db import SyncSessionLocal
    from app.models import AppRole, IdentityProvider, User

    with SyncSessionLocal() as db:
        u = User(
            email="sso.user@example.com",
            email_verified=True,
            display_name="SSO User",
            identity_provider=IdentityProvider.keycloak,
            external_issuer=ISSUER,
            external_subject=SUBJECT,
            app_role=AppRole.user,
            disabled=disabled,
        )
        db.add(u)
        db.commit()
        return u.id


def _user_row(user_id: uuid.UUID):
    from app.db import SyncSessionLocal
    from app.models import User

    with SyncSessionLocal() as db:
        return db.get(User, user_id)


def _audit() -> list[tuple[str, uuid.UUID | None, dict | None]]:
    from sqlalchemy import select

    from app.db import SyncSessionLocal
    from app.models import AuditEvent

    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent.event_type, AuditEvent.actor_user_id, AuditEvent.detail)
        ).all()
    return [tuple(r) for r in rows]


def _fake_idp(monkeypatch) -> None:
    """Stand in for Keycloak: the code exchange yields tokens for ISSUER/SUBJECT."""
    from app.auth import oidc

    async def _exchange(code: str, verifier: str) -> dict:
        return {"id_token": "id", "access_token": "at", "refresh_token": "rt", "expires_in": 300}

    def _validate(id_token: str, expected_nonce: str) -> dict:
        return {
            "iss": ISSUER,
            "sub": SUBJECT,
            "email": "renamed@example.com",
            "email_verified": True,
            "name": "Renamed At IdP",
        }

    monkeypatch.setattr(oidc, "exchange_code", _exchange)
    monkeypatch.setattr(oidc, "validate_id_token", _validate)
    # An IdP admin role: a refused login must not apply it.
    monkeypatch.setattr(oidc, "extract_roles", lambda _at: list(settings.oidc_admin_roles_list))


async def _sso_round_trip(c: AsyncClient):
    """Start the login (state + state cookie), then return as the IdP would."""
    start = await c.get("/api/auth/oidc/login")
    assert start.status_code == 302
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return await c.get("/api/auth/oidc/callback", params={"code": "c", "state": state})


def _mini_app():
    from fastapi import FastAPI

    from app.auth import oidc_routes
    from app.auth.routes import router as auth_router

    mini = FastAPI()
    mini.include_router(auth_router, prefix="/api")
    mini.include_router(oidc_routes.router, prefix="/api")
    return mini


# `client` is requested only for its teardown (disposes this loop's async engine).
@pytest.mark.asyncio
async def test_disabled_sso_account_gets_no_session(client, monkeypatch):
    from app.models import AppRole

    user_id = _sso_user(disabled=True)
    _fake_idp(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=_mini_app()), base_url=BASE_URL) as c:
        resp = await _sso_round_trip(c)
        assert resp.status_code == 302
        assert resp.headers["location"] == f"{BASE_URL}/login?error=disabled"
        set_cookie = " ".join(resp.headers.get_list("set-cookie"))
        assert SID_COOKIE not in set_cookie
        assert CSRF_COOKIE not in set_cookie
        assert (await c.get("/api/auth/me")).status_code == 401

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.exists(f"usess:{user_id}") == 0
    assert sessions.keys("sess:*") == []

    events = _audit()
    assert ("login_failure", user_id, {"reason": "disabled", "auth_method": "keycloak"}) in events
    assert all(event_type != "oidc_login" for event_type, _, _ in events)

    # The refused login synced nothing from the IdP.
    row = _user_row(user_id)
    assert row.disabled is True
    assert row.app_role == AppRole.user
    assert row.email == "sso.user@example.com"
    assert row.display_name == "SSO User"


@pytest.mark.asyncio
async def test_enabled_sso_account_gets_session(client, monkeypatch):
    user_id = _sso_user(disabled=False)
    _fake_idp(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=_mini_app()), base_url=BASE_URL) as c:
        resp = await _sso_round_trip(c)
        assert resp.status_code == 302
        assert resp.headers["location"] == f"{BASE_URL}/"
        me = await c.get("/api/auth/me")
        assert me.status_code == 200, me.text
        assert me.json()["auth_method"] == "keycloak"
        assert me.json()["role"] == "admin"  # synced from the IdP on a successful login

    assert ("oidc_login", user_id, None) in _audit()


@pytest.mark.unit
def test_every_callback_error_has_a_login_message():
    """Each /login?error=<code> the OIDC routes emit has a text in both SPA languages."""
    source = (REPO / "backend" / "app" / "auth" / "oidc_routes.py").read_text()
    codes = set(re.findall(r"/login\?error=(\w+)", source))
    assert "disabled" in codes
    for lang in ("de", "en"):
        texts = yaml.safe_load((REPO / "frontend" / "src" / "i18n" / f"{lang}.yaml").read_text())
        missing = codes - set(texts["login"]["errors"])
        assert not missing, f"{lang}.yaml lacks login.errors: {sorted(missing)}"
