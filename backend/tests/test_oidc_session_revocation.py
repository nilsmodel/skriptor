"""OIDC callback (app/auth/oidc_routes.py): odd input must not 500, and a fresh SSO
login revokes the session the browser presented before."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import redis
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.auth import oidc, oidc_routes
from app.config import settings
from app.models import ApprovalStatus

pytestmark = pytest.mark.asyncio

BASE_URL = "http://testserver"
CALLBACK = "/api/auth/oidc/callback"


def _mini() -> FastAPI:
    # The real app mounts these routes only when OIDC is enabled.
    app = FastAPI()
    app.include_router(oidc_routes.router, prefix="/api")
    return app


async def test_non_ascii_state_is_rejected_not_500(client):
    """(``client`` is requested for its teardown of the loop-bound pools.)"""
    cookie = f"{oidc_routes._state_cookie_name()}=s"
    async with AsyncClient(transport=ASGITransport(app=_mini()), base_url=BASE_URL) as c:
        resp = await c.get(CALLBACK, params={"code": "c", "state": "é"}, headers={"Cookie": cookie})
    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/login?error=state")


async def test_callback_revokes_the_presented_session(client, create_user, login, monkeypatch):
    local = create_user()
    assert (await login(client, local)).status_code == 200
    old_sid = client.cookies.get(settings.effective_cookie_name)
    sso = create_user(email="sso@example.com")  # stands in for the provisioned account

    async def _pop_state(_redis, _state):
        return {"verifier": "v", "nonce": "n", "return_to": "/"}

    async def _exchange(_code, _verifier):
        return {"id_token": "id", "access_token": "at"}  # nosec B105  # fake tokens of the stubbed IdP

    async def _provision(_db, **_claims):
        user = SimpleNamespace(id=sso.id, disabled=False, approval_status=ApprovalStatus.approved)
        return SimpleNamespace(user=user, created=False)

    monkeypatch.setattr(oidc, "pop_state", _pop_state)
    monkeypatch.setattr(oidc, "exchange_code", _exchange)
    monkeypatch.setattr(
        oidc, "validate_id_token", lambda *_: {"iss": "https://idp.example.com", "sub": "s1"}
    )
    monkeypatch.setattr(oidc, "extract_roles", lambda _token: [])
    monkeypatch.setattr(oidc_routes, "provision", _provision)

    cookies = f"{settings.effective_cookie_name}={old_sid}; {oidc_routes._state_cookie_name()}=s"
    async with AsyncClient(transport=ASGITransport(app=_mini()), base_url=BASE_URL) as c:
        resp = await c.get(
            CALLBACK, params={"code": "c", "state": "s"}, headers={"Cookie": cookies}
        )
    assert resp.status_code == 302, resp.text
    assert "error=" not in resp.headers["location"]
    new_sid = resp.cookies.get(settings.effective_cookie_name)
    assert new_sid and new_sid != old_sid

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.exists(f"sess:{old_sid}") == 0
    assert not sessions.sismember(f"usess:{local.id_str}", old_sid)
    assert sessions.sismember(f"usess:{sso.id_str}", new_sid)
