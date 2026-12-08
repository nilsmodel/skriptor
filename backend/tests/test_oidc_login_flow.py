"""SSO login end to end (app/auth/oidc_routes.py) against a fake IdP issuing real
tokens: state bound to the browser and single-use, PKCE, token checks, e-mail
collision, safe return paths, refresh and logout of the SSO session."""

from __future__ import annotations

from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import pytest
import redis
from httpx import ASGITransport, AsyncClient

from app.auth import oidc_routes
from app.config import settings
from tests.fakes import (
    CLIENT_SECRET,
    INTERNAL,
    ISSUER,
    handle_path,
    install_fake_idp,
    rsa_key,
    s256,
)

pytestmark = pytest.mark.asyncio

HOST = "http://testserver"
CALLBACK = "/api/auth/oidc/callback"


@pytest.fixture
def idp(client, monkeypatch):
    """OIDC switched on against a FakeIdP. ``client`` is requested for its teardown
    (disposes the DB engine and Redis pools bound to this test's event loop)."""
    monkeypatch.setattr(settings, "oidc_enabled", True)
    return install_fake_idp(monkeypatch)


@asynccontextmanager
async def _browser(scheme: str = "http"):
    """A browser on a freshly built app (the SSO routes are mounted only with OIDC
    on); in subpath mode behind a stand-in for the inner Caddy."""
    from app.main import create_app

    app = create_app()
    if settings.base_path:
        app = handle_path(app, settings.base_path)
    base_url = f"{scheme}://testserver{settings.base_path}"
    async with AsyncClient(transport=ASGITransport(app=app), base_url=base_url) as c:
        yield c


def _app_url(path: str) -> str:
    return f"{settings.app_public_url}{path}"


async def _start(c, return_to: str = "/") -> dict[str, str]:
    """Start a login; returns the query of the authorize URL (state, nonce, ...)."""
    r = await c.get("/api/auth/oidc/login", params={"return_to": return_to})
    assert r.status_code == 302, r.text
    url = urlsplit(r.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{ISSUER}/protocol/openid-connect/auth"
    return {k: v[0] for k, v in parse_qs(url.query).items()}


async def _sso_login(c, idp, return_to: str = "/"):
    """Start a login and come back from the IdP with a code. Returns (query, response)."""
    params = await _start(c, return_to)
    idp.nonce = params["nonce"]
    return params, await c.get(CALLBACK, params={"code": "auth-code", "state": params["state"]})


def _set_cookies(resp) -> dict[str, str]:
    """Set-Cookie headers of a response, by cookie name."""
    return {h.split("=", 1)[0]: h for h in resp.headers.get_list("set-cookie")}


def _users() -> list:
    from sqlalchemy import select

    from app.db import SyncSessionLocal
    from app.models import User

    with SyncSessionLocal() as db:
        return list(db.scalars(select(User)))


def _audit_types() -> list[str]:
    from sqlalchemy import select

    from app.db import SyncSessionLocal
    from app.models import AuditEvent

    with SyncSessionLocal() as db:
        return list(db.scalars(select(AuditEvent.event_type)))


def _no_session_was_created(resp) -> None:
    assert settings.effective_cookie_name not in _set_cookies(resp)
    assert "oidc_login" not in _audit_types()
    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.keys("sess:*") == []


@pytest.mark.parametrize("base_path", ["", "/whisperx"], ids=["multihost", "subpath"])
async def test_sso_login_end_to_end(idp, monkeypatch, base_path):
    from app.models import AppRole, IdentityProvider

    monkeypatch.setattr(settings, "base_path", base_path)
    monkeypatch.setattr(settings, "app_public_url", f"{HOST}{base_path}")
    state_cookie = oidc_routes._state_cookie_name()
    assert state_cookie == ("wx_oidc_state" if base_path else "__Host-oidc_state")
    idp.access_claims = {"realm_access": {"roles": ["skriptor-admin"]}}

    async with _browser() as c:
        params, resp = await _sso_login(c, idp, return_to="/jobs/42")

        assert params["client_id"] == settings.oidc_client_id
        assert params["response_type"] == "code"
        assert params["scope"] == settings.oidc_scopes
        assert params["redirect_uri"] == _app_url("/api/auth/oidc/callback")
        assert params["code_challenge_method"] == "S256"
        assert resp.status_code == 302, resp.text
        assert resp.headers["location"] == _app_url("/jobs/42")

        # The code was redeemed over the back channel with the verifier behind the
        # challenge the browser carried, and the redirect URI of the login.
        ((url, form),) = idp.requests
        assert url == f"{INTERNAL}/protocol/openid-connect/token"
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "auth-code"
        assert form["redirect_uri"] == params["redirect_uri"]
        assert form["client_secret"] == CLIENT_SECRET
        assert s256(form["code_verifier"]) == params["code_challenge"]

        # Session + CSRF cookies issued, the state cookie dropped.
        cookies = _set_cookies(resp)
        assert {settings.effective_cookie_name, settings.effective_csrf_cookie_name} <= set(cookies)
        assert "max-age=0" in cookies[state_cookie].lower()
        assert state_cookie not in c.cookies

        me = await c.get("/api/auth/me")
        assert me.status_code == 200, me.text
        assert me.json()["email"] == "alice@example.com"
        assert me.json()["auth_method"] == "keycloak"
        assert me.json()["role"] == "admin"  # from the IdP's realm role

        # RP-initiated logout: the SPA is sent to the IdP with the ID token as hint.
        headers = {"Origin": HOST, "X-CSRF-Token": c.cookies[settings.effective_csrf_cookie_name]}
        out = await c.post("/api/auth/logout", headers=headers)
        assert out.status_code == 200, out.text
        logout = urlsplit(out.json()["logout_url"])
        assert f"{logout.scheme}://{logout.netloc}{logout.path}" == (
            f"{ISSUER}/protocol/openid-connect/logout"
        )
        assert parse_qs(logout.query) == {
            "post_logout_redirect_uri": [settings.app_public_url],
            "client_id": [settings.oidc_client_id],
            "id_token_hint": [idp.issued["id_token"]],
        }
        assert (await c.get("/api/auth/me")).status_code == 401

    (user,) = _users()
    assert user.identity_provider == IdentityProvider.keycloak
    assert (user.external_issuer, user.external_subject) == (ISSUER, "kc-subject-1")
    assert user.app_role == AppRole.admin
    assert "oidc_login" in _audit_types()


async def test_callback_in_another_browser_is_refused(idp):
    """Login CSRF: a state is only good in the browser that started the login."""
    async with _browser() as c:
        params = await _start(c)
        idp.nonce = params["nonce"]
        query = {"code": "auth-code", "state": params["state"]}
        c.cookies.clear()  # another browser: no state cookie, or its own one
        for cookie in ({}, {"Cookie": f"{oidc_routes._state_cookie_name()}=attacker-state"}):
            resp = await c.get(CALLBACK, params=query, headers=cookie)
            assert resp.headers["location"] == _app_url("/login?error=state")
            _no_session_was_created(resp)
        assert idp.requests == []  # the code was never redeemed

        # Nor were these attempts able to burn the victim's login.
        own = {"Cookie": f"{oidc_routes._state_cookie_name()}={params['state']}"}
        resp = await c.get(CALLBACK, params=query, headers=own)
        assert resp.headers["location"] == _app_url("/")


async def test_state_is_single_use(idp):
    async with _browser() as c:
        params, resp = await _sso_login(c, idp)
        assert resp.headers["location"] == _app_url("/")
        c.cookies.clear()
        cookie = {"Cookie": f"{oidc_routes._state_cookie_name()}={params['state']}"}
        replay = await c.get(
            CALLBACK, params={"code": "auth-code", "state": params["state"]}, headers=cookie
        )
        assert replay.headers["location"] == _app_url("/login?error=state")
        assert settings.effective_cookie_name not in _set_cookies(replay)

        # A state the app never issued (or one that expired) fails the same way.
        cookie = {"Cookie": f"{oidc_routes._state_cookie_name()}=never-issued"}
        resp = await c.get(CALLBACK, params={"code": "c", "state": "never-issued"}, headers=cookie)
        assert resp.headers["location"] == _app_url("/login?error=state")
    assert len(idp.requests) == 1


@pytest.mark.parametrize(
    "setup",
    [
        {"id_claims": {"nonce": "nonce-of-another-login"}},
        {"id_claims": {"iss": "https://evil.example.com/realms/skriptor"}},
        {"id_claims": {"aud": "another-client"}},
        {"signer": "attacker"},
        {"status": 400},
    ],
    ids=["nonce", "issuer", "audience", "signature", "token-endpoint-error"],
)
async def test_rejected_tokens_create_no_session(idp, setup):
    if "signer" in setup:
        idp.signer = rsa_key(setup["signer"])
    idp.id_claims = setup.get("id_claims", {})
    idp.status = setup.get("status", 200)
    async with _browser() as c:
        _, resp = await _sso_login(c, idp)
        assert resp.headers["location"] == _app_url("/login?error=token")
        _no_session_was_created(resp)
        assert (await c.get("/api/auth/me")).status_code == 401
    assert _users() == []


@pytest.mark.parametrize(
    "query",
    [
        {"error": "access_denied", "code": "c", "state": "<state>"},  # the error wins
        {"state": "<state>"},
        {"code": "c"},
    ],
)
async def test_idp_error_or_incomplete_callback(idp, query):
    async with _browser() as c:
        params = await _start(c)
        idp.nonce = params["nonce"]
        query = {k: params["state"] if v == "<state>" else v for k, v in query.items()}
        resp = await c.get(CALLBACK, params=query)
        assert resp.headers["location"] == _app_url("/login?error=oidc")
        _no_session_was_created(resp)
    assert idp.requests == []


async def test_verified_email_of_a_local_account_is_refused(idp, create_user):
    from app.models import IdentityProvider

    local = create_user(email="alice@example.com")
    async with _browser() as c:
        _, resp = await _sso_login(c, idp)
        assert resp.headers["location"] == _app_url("/login?error=email_conflict")
        _no_session_was_created(resp)
    (user,) = _users()
    assert (user.id, user.identity_provider) == (local.id, IdentityProvider.local)


@pytest.mark.parametrize(
    ("return_to", "target"),
    [
        ("/jobs/42?tab=srt", "/jobs/42?tab=srt"),
        ("//evil.example.com/x", "/"),
        ("https://evil.example.com/x", "/"),
        ("jobs", "/"),
    ],
)
async def test_return_path_stays_inside_the_app(idp, return_to, target):
    async with _browser() as c:
        _, resp = await _sso_login(c, idp, return_to=return_to)
        assert resp.headers["location"] == _app_url(target)


async def test_sso_session_ends_when_the_idp_refuses_a_refresh(idp):
    """Tokens close to expiry are refreshed on each request; once the IdP refuses
    (account disabled or logged out there), the app session ends with them."""
    idp.expires_in = 30  # inside the 60 s refresh margin
    async with _browser() as c:
        _, resp = await _sso_login(c, idp)
        assert resp.headers["location"] == _app_url("/")
        first_refresh_token = idp.issued["refresh_token"]

        assert (await c.get("/api/auth/me")).status_code == 200
        url, form = idp.requests[-1]
        assert url == f"{INTERNAL}/protocol/openid-connect/token"
        assert form == {
            "grant_type": "refresh_token",
            "refresh_token": first_refresh_token,
            "client_id": settings.oidc_client_id,
            "client_secret": CLIENT_SECRET,
        }

        idp.status = 400
        assert (await c.get("/api/auth/me")).status_code == 401
        idp.status = 200
        assert (await c.get("/api/auth/me")).status_code == 401  # gone for good
    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.keys("sess:*") == []


async def test_state_cookie_is_cleared_with_its_own_attributes(idp, monkeypatch):
    """Browsers ignore a __Host- Set-Cookie without Secure: the deletion has to carry
    the attributes the cookie was set with, or the cookie outlives the login."""
    monkeypatch.setattr(settings, "cookie_secure", True)
    name = oidc_routes._state_cookie_name()
    assert name.startswith("__Host-")
    async with _browser(scheme="https") as c:
        params = await _start(c)
        idp.nonce = params["nonce"]
        query = {"code": "auth-code", "state": params["state"]}
        resp = await c.get(CALLBACK, params=query)
    assert resp.headers["location"] == _app_url("/")
    attrs = [a.strip().lower() for a in _set_cookies(resp)[name].split(";")]
    assert {"max-age=0", "path=/", "secure", "httponly"} <= set(attrs)


async def test_sso_routes_are_absent_while_oidc_is_off(client):
    assert (await client.get("/api/auth/oidc/login")).status_code == 404
    assert (await client.get(CALLBACK, params={"code": "c", "state": "s"})).status_code == 404
