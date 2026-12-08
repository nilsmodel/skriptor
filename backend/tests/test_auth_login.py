"""Local auth: login, session cookies, lockout, disabled, must-change-password."""

from __future__ import annotations

import gc
import uuid

import pyotp
import pytest
import redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.security.ratelimit import lockout_key

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"
SID_COOKIE = "__Host-sid"
CSRF_COOKIE = "__Host-csrftoken"
LOCAL_MIN = "rl:login:min:127.0.0.1"  # httpx ASGITransport's default client address


def _rl() -> redis.Redis:
    """Sync handle on the rate-limit DB (loop-independent)."""
    return redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)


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
        json={"email": user.email, "password": "totally-wrong-password"},  # nosec B105  # wrong password (negative test)
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "E-Mail oder Passwort ungültig"
    # No session established on failure.
    assert not client.cookies.get(SID_COOKIE)


async def test_login_unknown_user_401_generic(client):
    r = await client.post(
        "/api/auth/login",
        json={"email": "nobody-here@example.com", "password": "some-password-1234"},  # nosec B105  # password of an account that does not exist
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

    async def spy(password: str, password_hash: str | None) -> bool:
        seen.append(password_hash)
        return await real_verify(password, password_hash)

    monkeypatch.setattr(routes, "verify_password_async", spy)
    r = await client.post(
        "/api/auth/login",
        json={"email": "nobody-here@example.com", "password": "some-password-1234"},  # nosec B105  # password of an account that does not exist
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 401
    assert seen == [routes._DUMMY_HASH]


async def test_login_disabled_account_looks_like_wrong_password(client, create_user):
    """Even with the CORRECT password a disabled account must answer like a wrong
    password (no oracle): same 401, lockout count, no per-IP refund. Only the audit
    log keeps the real reason."""
    from sqlalchemy import select

    from app.db import SyncSessionLocal
    from app.models import AuditEvent

    user = create_user(disabled=True)
    right = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": user.password},
        headers={"Origin": ORIGIN},
    )
    wrong = await client.post(
        "/api/auth/login",
        json={"email": user.email, "password": "totally-wrong-password"},  # nosec B105  # wrong password (negative test)
        headers={"Origin": ORIGIN},
    )
    assert right.status_code == wrong.status_code == 401
    assert right.json() == wrong.json() == {"detail": "E-Mail oder Passwort ungültig"}
    assert not client.cookies.get(SID_COOKIE)

    rl = _rl()
    assert rl.get(LOCAL_MIN) == "2"  # neither attempt refunded
    assert rl.get(lockout_key(user.email)) == "2"  # both count on the lockout
    with SyncSessionLocal() as db:
        events = db.execute(
            select(AuditEvent)
            .where(AuditEvent.event_type == "login_failure")
            .order_by(AuditEvent.ts)
        )
        assert [e.detail["reason"] for e in events.scalars()] == ["disabled", "bad_password"]


async def test_account_lockout_after_threshold_returns_429(client, create_user):
    user = create_user()
    # ACCOUNT_LOCKOUT_THRESHOLD=5 (see conftest): 5 failed attempts, then locked.
    for _ in range(5):
        r = await client.post(
            "/api/auth/login",
            json={"email": user.email, "password": "wrong-password-here"},  # nosec B105  # wrong password (negative test)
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
        json={"current_password": user.password, "new_password": "Brand-New-Passw0rd!"},  # nosec B105  # new password of a test user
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
        json={"current_password": user.password, "new_password": "short"},  # nosec B105  # too short on purpose (policy test)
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


async def test_login_revokes_the_previously_presented_session(client, create_user, login):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    first, second = create_user(), create_user()
    assert (await login(client, first)).status_code == 200
    old_sid = client.cookies.get(SID_COOKIE)
    # Same browser signs in again (here as someone else): the old cookie goes along.
    assert (await login(client, second)).status_code == 200
    assert client.cookies.get(SID_COOKIE) != old_sid

    sessions = redis.from_url(settings.redis_url(settings.redis_db_sessions))
    assert sessions.exists(f"sess:{old_sid}") == 0
    assert not sessions.sismember(f"usess:{first.id_str}", old_sid)
    # A copy of the old cookie (e.g. leaked) no longer authenticates.
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Cookie": f"{SID_COOKIE}={old_sid}"},
    ) as stale:
        assert (await stale.get("/api/auth/me")).status_code == 401
    assert (await client.get("/api/auth/me")).json()["email"] == second.email


async def test_login_non_ascii_totp_code_is_401_not_500(client, create_user, login):
    """compare_digest on str raises TypeError for non-ASCII input; must be a clean 401."""
    from app.security.totp import encrypt_secret, generate_secret

    user = create_user(totp_enabled=True, totp_secret_enc=encrypt_secret(generate_secret()))
    r = await login(client, user, totp_code="ä12345")
    assert r.status_code == 401
    assert r.headers.get("X-Reason") == "totp-required"


async def test_disabled_account_with_totp_gives_no_2fa_hint(client, create_user, login):
    """Correct password (with or without a valid code) on a disabled account with 2FA:
    the generic 401, never the "totp-required" hint that would confirm the password."""
    from app.security.totp import encrypt_secret, generate_secret

    secret = generate_secret()
    user = create_user(disabled=True, totp_enabled=True, totp_secret_enc=encrypt_secret(secret))
    for code in (None, pyotp.TOTP(secret).now()):
        r = await login(client, user, totp_code=code)
        assert r.status_code == 401
        assert r.json() == {"detail": "E-Mail oder Passwort ungültig"}
        assert "X-Reason" not in r.headers
    assert not client.cookies.get(SID_COOKIE)


async def test_outdated_hash_is_rehashed_only_after_a_full_login(
    client, create_user, login, monkeypatch
):
    """The rehash (a second Argon2 run) must come after the disabled gate, or a disabled
    account would answer the correct password measurably slower than a wrong one."""
    from pwdlib import PasswordHash
    from pwdlib.hashers.argon2 import Argon2Hasher
    from sqlalchemy import update

    from app.db import SyncSessionLocal
    from app.models import User
    from app.security.passwords import needs_rehash, verify_password

    disabled, active = create_user(disabled=True), create_user()
    weak = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=8192, parallelism=1),))
    outdated = weak.hash(active.password)
    assert needs_rehash(outdated)
    with SyncSessionLocal() as db:
        db.execute(
            update(User).where(User.id.in_([disabled.id, active.id])).values(password_hash=outdated)
        )
        db.commit()

    # Spy on the hasher itself: catches a rehash wherever it runs (also inside pwdlib).
    hashed: list[str] = []
    real_hash = Argon2Hasher.hash

    def _spy(self, password, *, salt=None):
        hashed.append(password)
        return real_hash(self, password, salt=salt)

    monkeypatch.setattr(Argon2Hasher, "hash", _spy)

    assert (await login(client, disabled)).status_code == 401  # correct password
    assert hashed == []  # verify only, no second Argon2 run
    assert (await login(client, active)).status_code == 200
    assert hashed == [active.password]
    with SyncSessionLocal() as db:
        stored = db.get(User, active.id).password_hash
    assert stored != outdated
    assert verify_password(active.password, stored) and not needs_rehash(stored)


def _secret_pinned_by_an_exception(secret: str) -> bool:
    """True while a live HTTPException's traceback still holds a frame whose locals
    contain ``secret`` (e.g. the parsed request body)."""
    gc.collect()
    for exc in [o for o in gc.get_objects() if isinstance(o, StarletteHTTPException)]:
        tb = exc.__traceback__
        while tb is not None:
            if any(secret in repr(v) for v in tb.tb_frame.f_locals.values()):
                return True
            tb = tb.tb_next
    return False


async def test_rejections_do_not_keep_the_request_body_alive(
    client, create_user, login, csrf_headers
):
    """Raising one shared HTTPException instance on every request chains each request's
    frames, and the passwords in their locals, onto its __traceback__ for good."""
    secret = f"Leak-Probe-{uuid.uuid4().hex}"
    disabled = create_user(password=secret, disabled=True)
    assert (await login(client, disabled)).status_code == 401  # correct password
    assert not _secret_pinned_by_an_exception(secret)

    user = create_user()
    assert (await login(client, user)).status_code == 200
    _rl().set(lockout_key(user.email), settings.account_lockout_threshold)
    r = await client.post(
        "/api/auth/change-password",
        json={"current_password": secret, "new_password": secret},
        headers=csrf_headers(client),
    )
    assert r.status_code == 429
    assert not _secret_pinned_by_an_exception(secret)
