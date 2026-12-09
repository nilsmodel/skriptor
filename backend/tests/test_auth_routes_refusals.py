"""Password and 2FA routes that refuse (app/auth/routes.py): an SSO account manages
neither here, the optional HIBP check turns away a leaked new password, and a 2FA
setup is neither rotated while active nor confirmed before it exists. Also what an
accepted password change does: every other session of the account ends."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
import redis
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.auth import oidc
from app.config import settings
from app.db import SyncSessionLocal
from app.models import AuditEvent, IdentityProvider, User
from app.security.passwords import verify_password
from app.security.totp import decrypt_secret, encrypt_secret, generate_secret

pytestmark = pytest.mark.asyncio

ISSUER = "https://sso.example.com/realms/skriptor"
BASE_URL = "http://testserver"
ORIGIN = "http://testserver"
CSRF_COOKIE = settings.effective_csrf_cookie_name
SID_COOKIE = settings.effective_cookie_name
NEW_PHRASE = "another-long-phrase-2026"  # a new password that meets the policy
GUESS = "not-the-current-one"
# What the stubbed IdP's token endpoint hands out (opaque stand-ins).
ID_TOKEN, ACCESS, REFRESH = "id", "at", "rt"
SSO_ONLY = "2FA wird für SSO-Konten in Keycloak verwaltet"
PWNED = ["Dieses Passwort taucht in bekannten Datenlecks auf. Bitte ein anderes wählen."]


def _row(email: str) -> User:
    with SyncSessionLocal() as db:
        return db.execute(select(User).where(User.email == email)).scalar_one()


def _audit_types() -> list[str]:
    with SyncSessionLocal() as db:
        return list(db.scalars(select(AuditEvent.event_type)))


def _sso_app():
    """The real app with the OIDC routes (app.main mounts them only when OIDC is on)."""
    from app.auth import oidc_routes
    from app.main import create_app

    app = create_app()
    app.include_router(oidc_routes.router, prefix="/api")
    return app


def _fake_idp(monkeypatch) -> None:
    async def _exchange(code: str, verifier: str) -> dict:
        return {
            "id_token": ID_TOKEN,
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "expires_in": 300,
        }

    def _validate(id_token: str, expected_nonce: str) -> dict:
        return {"iss": ISSUER, "sub": "sub-sso", "email": "sso@example.com", "email_verified": True}

    monkeypatch.setattr(oidc, "exchange_code", _exchange)
    monkeypatch.setattr(oidc, "validate_id_token", _validate)
    monkeypatch.setattr(oidc, "extract_roles", lambda _at: [])


def _csrf(c: AsyncClient) -> dict[str, str]:
    return {"Origin": ORIGIN, "X-CSRF-Token": c.cookies.get(CSRF_COOKIE)}


# `client` is requested for its teardown (disposes this loop's async engine and pools).
async def test_sso_account_manages_neither_password_nor_2fa_here(client, monkeypatch):
    _fake_idp(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=_sso_app()), base_url=BASE_URL) as c:
        start = await c.get("/api/auth/oidc/login")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        back = await c.get("/api/auth/oidc/callback", params={"code": "c", "state": state})
        assert back.headers["location"] == f"{BASE_URL}/"

        r = await c.post(
            "/api/auth/change-password",
            json={"current_password": GUESS, "new_password": NEW_PHRASE},
            headers=_csrf(c),
        )
        assert (r.status_code, r.json()) == (
            400,
            {"detail": "Passwortänderung nur für lokale Konten möglich"},
        )

        r = await c.post("/api/auth/totp/setup", headers=_csrf(c))
        assert (r.status_code, r.json()) == (400, {"detail": SSO_ONLY})
        attempt = {"password": NEW_PHRASE, "code": "123456"}
        for path in ("/api/auth/totp/enable", "/api/auth/totp/disable"):
            r = await c.post(path, json=attempt, headers=_csrf(c))
            assert (r.status_code, r.json()) == (400, {"detail": SSO_ONLY}), path

    row = _row("sso@example.com")
    assert row.identity_provider == IdentityProvider.keycloak
    assert (row.password_hash, row.totp_secret_enc, row.totp_enabled) == (None, None, False)
    assert {"password_changed", "totp_enabled", "totp_disabled"}.isdisjoint(_audit_types())


@pytest.fixture
def hibp(monkeypatch) -> dict:
    """HIBP check switched on; records the candidates instead of asking the API."""
    from app.security import hibp as hibp_module

    state: dict = {"pwned": False, "checked": []}

    async def _is_pwned(password: str) -> bool:
        state["checked"].append(password)
        return state["pwned"]

    monkeypatch.setattr(settings, "hibp_check_enabled", True)
    monkeypatch.setattr(hibp_module, "is_password_pwned", _is_pwned)
    return state


async def test_leaked_new_password_is_refused(client, create_user, login, csrf_headers, hibp):
    hibp["pwned"] = True
    user = create_user(must_change_password=True)
    assert (await login(client, user)).status_code == 200
    r = await client.post(
        "/api/auth/change-password",
        json={"current_password": user.password, "new_password": NEW_PHRASE},
        headers=csrf_headers(client),
    )
    assert (r.status_code, r.json()) == (422, {"detail": PWNED})
    assert hibp["checked"] == [NEW_PHRASE]
    row = _row(user.email)
    assert verify_password(user.password, row.password_hash)  # unchanged
    assert row.must_change_password is True
    assert "password_changed" not in _audit_types()
    assert (await client.get("/api/auth/me")).status_code == 200  # the session lives on


async def test_unlisted_new_password_passes_the_hibp_check(
    client, create_user, login, csrf_headers, hibp
):
    user = create_user(must_change_password=True)
    assert (await login(client, user)).status_code == 200
    r = await client.post(
        "/api/auth/change-password",
        json={"current_password": user.password, "new_password": NEW_PHRASE},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["must_change_password"] is False
    assert hibp["checked"] == [NEW_PHRASE]
    assert verify_password(NEW_PHRASE, _row(user.email).password_hash)
    assert "password_changed" in _audit_types()


async def test_changed_password_ends_every_other_session(client, create_user, login, csrf_headers):
    from app.main import app

    user = create_user()
    assert (await login(client, user)).status_code == 200
    old_sid = client.cookies.get(SID_COOKIE)
    # The same account signed in on a second device (it may be the attacker's).
    async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE_URL) as other:
        assert (await login(other, user)).status_code == 200
        other_sid = other.cookies.get(SID_COOKIE)
        assert (await other.get("/api/auth/me")).status_code == 200

        r = await client.post(
            "/api/auth/change-password",
            json={"current_password": user.password, "new_password": NEW_PHRASE},
            headers=csrf_headers(client),
        )
        assert r.status_code == 200, r.text

        assert (await other.get("/api/auth/me")).status_code == 401
    # The device that changed it carries on with a fresh session.
    new_sid = client.cookies.get(SID_COOKIE)
    assert new_sid not in (old_sid, other_sid)
    assert (await client.get("/api/auth/me")).status_code == 200

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions), decode_responses=True)
    try:
        assert sessions.exists(f"sess:{old_sid}", f"sess:{other_sid}") == 0
        assert sessions.smembers(f"usess:{user.id}") == {new_sid}
    finally:
        sessions.close()


async def test_active_2fa_is_not_rotated_by_a_new_setup(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    # Enrolled meanwhile (another tab, the same account).
    secret = generate_secret()
    with SyncSessionLocal() as db:
        row = db.execute(select(User).where(User.email == user.email)).scalar_one()
        row.totp_enabled = True
        row.totp_secret_enc = encrypt_secret(secret)
        db.commit()

    r = await client.post("/api/auth/totp/setup", headers=csrf_headers(client))
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "2FA ist bereits aktiv. Bitte zuerst deaktivieren."},
    )
    row = _row(user.email)
    assert row.totp_enabled is True
    assert decrypt_secret(row.totp_secret_enc) == secret
    assert row.totp_setup_at is None


async def test_2fa_cannot_be_enabled_without_a_setup(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    r = await client.post(
        "/api/auth/totp/enable",
        json={"password": user.password, "code": "123456"},
        headers=csrf_headers(client),
    )
    assert (r.status_code, r.json()) == (400, {"detail": "Kein TOTP-Setup aktiv"})
    row = _row(user.email)
    assert (row.totp_enabled, row.totp_secret_enc) == (False, None)
    assert "totp_enabled" not in _audit_types()
