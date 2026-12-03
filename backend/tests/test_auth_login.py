"""Local auth: login, session cookies, lockout, disabled, must-change-password."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"
SID_COOKIE = "__Host-sid"
CSRF_COOKIE = "__Host-csrftoken"


async def test_login_success_sets_session_and_csrf_cookies(client, create_user):
    user = create_user()
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == user.email
    assert body["role"] == "user"
    assert body["auth_method"] == "local"
    assert body["must_change_password"] is False

    # Both opaque-session and readable-CSRF cookies must be issued.
    set_cookie = " ".join(r.headers.get_list("set-cookie"))
    assert SID_COOKIE in set_cookie
    assert CSRF_COOKIE in set_cookie
    assert client.cookies.get(SID_COOKIE)
    assert client.cookies.get(CSRF_COOKIE)


async def test_login_wrong_password_401(client, create_user):
    user = create_user()
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": "totally-wrong-password"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "E-Mail oder Passwort ungültig"
    # No session established on failure.
    assert not client.cookies.get(SID_COOKIE)


async def test_login_unknown_user_401_generic(client):
    r = await client.post(
        "/api/auth/login",
        json={"email": "nobody-here@example.com", "password": "some-password-1234"},
        headers={"Origin": ORIGIN},
    )
    # Same generic message as a wrong password (anti-enumeration / timing path).
    assert r.status_code == 401
    assert r.json()["detail"] == "E-Mail oder Passwort ungültig"


async def test_login_unknown_user_still_verifies_dummy_hash(client, monkeypatch):
    # Timing equalisation: the unknown-account path pays the same threaded Argon2 cost.
    from app.auth import routes

    seen: list[str | None] = []
    real_verify = routes.verify_password_async

    async def spy(password: str, password_hash: str | None) -> tuple[bool, str | None]:
        seen.append(password_hash)
        return await real_verify(password, password_hash)

    monkeypatch.setattr(routes, "verify_password_async", spy)
    r = await client.post(
        "/api/auth/login",
        json={"email": "nobody-here@example.com", "password": "some-password-1234"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 401
    assert seen == [routes._DUMMY_HASH]


async def test_login_disabled_account_403(client, create_user):
    user = create_user(disabled=True)
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Konto deaktiviert"


async def test_account_lockout_after_threshold_returns_429(client, create_user):
    user = create_user()
    # ACCOUNT_LOCKOUT_THRESHOLD=5 (see conftest): 5 failed attempts, then locked.
    for _ in range(5):
        r = await client.post(
            "/api/auth/login",
            json={"email": user.email, "password": "wrong-password-here"},
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 401

    # 6th attempt is rejected as locked BEFORE credentials are checked — even the
    # correct password now yields 429.
    r = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 429


async def test_me_with_cookie(client, create_user, login):
    user = create_user(display_name="Ada Lovelace")
    await login(client, user)
    r = await client.get("/api/auth/me")
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == user.email
    assert body["display_name"] == "Ada Lovelace"
    assert body["auth_method"] == "local"


async def test_me_without_cookie_401(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.json()["detail"] == "Nicht angemeldet"


async def test_must_change_password_blocks_active_routes_then_clears(
    client, create_user, login, csrf_headers
):
    user = create_user(must_change_password=True)
    login_resp = await login(client, user)
    assert login_resp.status_code == 200
    # /auth/me uses current_user (not active_user), so it still works and reports it.
    assert login_resp.json()["must_change_password"] is True

    # An active_user-guarded route is blocked with the documented reason.
    blocked = await client.get("/api/jobs")
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == "Passwortänderung erforderlich"
    assert blocked.headers.get("X-Reason") == "password-change-required"

    # Changing the password clears the flag and rotates the session.
    changed = await client.post(
        "/api/auth/change-password",
        json={"current_password": user.password, "new_password": "Brand-New-Passw0rd!"},
        headers=csrf_headers(client),
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["must_change_password"] is False

    # Same route now succeeds with the fresh session.
    ok = await client.get("/api/jobs")
    assert ok.status_code == 200


async def test_change_password_rejects_weak_new_password_422(
    client, create_user, login, csrf_headers
):
    user = create_user()
    await login(client, user)
    r = await client.post(
        "/api/auth/change-password",
        json={"current_password": user.password, "new_password": "short"},
        headers=csrf_headers(client),
    )
    assert r.status_code == 422


async def test_logout_clears_session(client, create_user, login, csrf_headers):
    user = create_user()
    await login(client, user)
    r = await client.post("/api/auth/logout", headers=csrf_headers(client))
    assert r.status_code == 200
    # Session is gone: protected route now unauthenticated.
    me = await client.get("/api/auth/me")
    assert me.status_code == 401
