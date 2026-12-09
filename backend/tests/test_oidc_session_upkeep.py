"""SSO session upkeep without the network (app/auth/oidc.py, app/auth/oidc_routes.py):
which sessions need no token refresh, which end without one, the RP-initiated
logout URL with and without an ID token, and the SPA URLs the callback redirects to."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.auth import oidc, oidc_routes
from app.config import settings
from app.security.sessions import OIDCTokens, SessionData

pytestmark = pytest.mark.unit

ISSUER = "https://sso.example.com/realms/skriptor"
ACCESS = "fake-access"  # an opaque stand-in: these paths never decode it
SEED = "per-session-seed"


def _session(tokens: OIDCTokens | None) -> SessionData:
    return SessionData(
        user_id="u-1",
        auth_method="keycloak",
        csrf_secret=SEED,
        created_at=0.0,
        last_seen=0.0,
        oidc=tokens,
    )


@pytest.fixture
def refreshes(monkeypatch) -> list[str]:
    """Record refresh attempts instead of calling the IdP."""
    seen: list[str] = []

    async def _refresh(refresh: str) -> dict:
        seen.append(refresh)
        raise AssertionError("no refresh expected")

    monkeypatch.setattr(oidc, "refresh_tokens", _refresh)
    return seen


@pytest.mark.asyncio
async def test_session_without_tokens_needs_no_refresh(refreshes):
    assert await oidc.ensure_valid_oidc("sid-1", _session(None)) is True
    assert refreshes == []


@pytest.mark.asyncio
async def test_tokens_far_from_expiry_are_kept_as_they_are(refreshes):
    tokens = OIDCTokens(access_token=ACCESS, expires_at=time.time() + 3600)
    data = _session(tokens)
    assert await oidc.ensure_valid_oidc("sid-1", data) is True
    assert data.oidc is tokens and refreshes == []


@pytest.mark.asyncio
async def test_expiring_tokens_without_a_refresh_token_end_the_session(refreshes):
    tokens = OIDCTokens(access_token=ACCESS, refresh_token=None, expires_at=0.0)
    data = _session(tokens)
    assert await oidc.ensure_valid_oidc("sid-1", data) is False
    assert refreshes == []  # nothing to refresh with: the IdP is not asked
    assert data.oidc is tokens


def test_logout_url_carries_the_id_token_hint_only_when_there_is_one(monkeypatch):
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.com/")
    base = f"{ISSUER}/protocol/openid-connect/logout"

    url = urlsplit(oidc.build_logout_url(None))
    assert f"{url.scheme}://{url.netloc}{url.path}" == base
    assert parse_qs(url.query) == {
        "post_logout_redirect_uri": ["https://app.example.com"],
        "client_id": [settings.oidc_client_id],
    }

    hinted = parse_qs(urlsplit(oidc.build_logout_url("the-id-token")).query)
    assert hinted["id_token_hint"] == ["the-id-token"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "location"),
    [
        ({"error": "access_denied"}, "https://app.example.com/skriptor/login?error=oidc"),
        # No state cookie from this browser: refused before Redis or the database.
        ({"code": "c", "state": "s"}, "https://app.example.com/skriptor/login?error=state"),
    ],
    ids=["idp-error", "foreign-state"],
)
async def test_callback_redirects_below_the_public_url_with_one_slash(
    monkeypatch, params, location
):
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.com/skriptor/")
    app = FastAPI()
    app.include_router(oidc_routes.router, prefix="/api")  # as app.main mounts it
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        r = await c.get("/api/auth/oidc/callback", params=params)
    assert (r.status_code, r.headers["location"]) == (302, location)


def test_spa_url_without_a_leading_slash_still_gets_one(monkeypatch):
    # Defensive branch: every caller passes "/..." (oidc_login forces return_to to
    # start with "/"), so no request reaches it; checked directly to keep it working.
    monkeypatch.setattr(settings, "app_public_url", "https://app.example.com/skriptor/")
    assert oidc_routes._spa("jobs") == "https://app.example.com/skriptor/jobs"
