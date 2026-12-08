"""Password/TOTP checks inside a session (change-password, 2FA on/off) obey the login
limits: per-IP budget (refunded once proven), per-account lockout shared with the
login, audit of every failure."""

from __future__ import annotations

import time

import pyotp
import pytest
import redis
from sqlalchemy import select

from app.config import settings
from app.security.pseudonym import email_ref
from app.security.ratelimit import lockout_key

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"
LOCAL_MIN = "rl:login:min:127.0.0.1"  # httpx ASGITransport's default client address
NEW_PASSWORD = "Brand-New-Passw0rd!"  # noqa: S105 — test credential  # nosec B105
LOCKED = "Konto vorübergehend gesperrt. Bitte später erneut versuchen."


def _rl() -> redis.Redis:
    return redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)


def _failures(email: str) -> int:
    return int(_rl().get(lockout_key(email)) or 0)


def _lock(email: str) -> None:
    _rl().set(lockout_key(email), settings.account_lockout_threshold, ex=900)


def _audit(event_type: str) -> list[dict]:
    from app.db import SyncSessionLocal
    from app.models import AuditEvent

    with SyncSessionLocal() as db:
        rows = db.execute(
            select(AuditEvent).where(AuditEvent.event_type == event_type).order_by(AuditEvent.ts)
        )
        return [e.detail for e in rows.scalars()]


def _wrong_code(secret: str) -> str:
    """A 6-digit code outside the acceptance window (also after a clock tick)."""
    t = pyotp.TOTP(secret)
    now = time.time()
    valid = {t.at(now + k * t.interval) for k in range(-1, 3)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444") if c not in valid)


async def _change_password(client, csrf_headers, current: str):
    return await client.post(
        "/api/auth/change-password",
        json={"current_password": current, "new_password": NEW_PASSWORD},
        headers=csrf_headers(client),
    )


async def test_wrong_current_password_counts_and_locks(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    # ACCOUNT_LOCKOUT_THRESHOLD=5 (conftest).
    for _ in range(5):
        r = await _change_password(client, csrf_headers, "wrong-password-here")
        assert r.status_code == 400
        assert r.json()["detail"] == "Aktuelles Passwort ist falsch"
    assert _failures(user.email) == 5

    # Locked: even the correct password is refused before any check ...
    r = await _change_password(client, csrf_headers, user.password)
    assert r.status_code == 429
    assert r.json()["detail"] == LOCKED
    # ... and the lockout is the login's: signing in is blocked, too.
    assert (await login(client, user)).status_code == 429

    assert (
        _audit("reauth_failure")
        == [
            {
                "email_ref": email_ref(user.email),
                "action": "change_password",
                "reason": "bad_password",
            }
        ]
        * 5
    )
    assert _audit("login_locked")[0] == {
        "email_ref": email_ref(user.email),
        "action": "change_password",
    }


async def test_login_failures_block_in_session_checks(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    for _ in range(5):  # wrong logins from this browser; its session stays valid
        r = await client.post(
            "/api/auth/login",
            json={"email": user.email, "password": "wrong-password-here"},  # nosec B105  # wrong password (negative test)
            headers={"Origin": ORIGIN},
        )
        assert r.status_code == 401
    assert (await client.get("/api/auth/me")).status_code == 200

    r = await _change_password(client, csrf_headers, user.password)
    assert r.status_code == 429
    assert r.json()["detail"] == LOCKED


async def test_in_session_checks_use_the_ip_budget(
    client, create_user, login, csrf_headers, monkeypatch
):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    assert int(_rl().get(LOCAL_MIN) or 0) == 0  # proven password refunded

    monkeypatch.setattr(settings, "login_rate_per_minute", 2)
    for _ in range(2):
        r = await _change_password(client, csrf_headers, "wrong-password-here")
        assert r.status_code == 400
    assert _rl().get(LOCAL_MIN) == "2"
    r = await _change_password(client, csrf_headers, user.password)
    assert r.status_code == 429
    assert "Anmeldeversuche" in r.json()["detail"]


async def test_proven_password_does_not_consume_ip_budget(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    r = await _change_password(client, csrf_headers, user.password)
    assert r.status_code == 200, r.text
    assert int(_rl().get(LOCAL_MIN) or 0) == 0
    assert _failures(user.email) == 0


async def test_totp_enable_and_disable_failures_count(client, create_user, login, csrf_headers):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    setup = await client.post("/api/auth/totp/setup", headers=csrf_headers(client))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]

    # "password" is ignored by the current schema; it keeps the test valid should
    # enabling ever require re-authentication.
    body = {"password": user.password}
    r = await client.post(
        "/api/auth/totp/enable",
        json={**body, "code": _wrong_code(secret)},
        headers=csrf_headers(client),
    )
    assert r.status_code == 400
    assert _failures(user.email) == 1

    r = await client.post(
        "/api/auth/totp/enable",
        json={**body, "code": pyotp.TOTP(secret).now()},
        headers=csrf_headers(client),
    )
    assert r.status_code == 200, r.text
    assert _failures(user.email) == 1  # a success inside the session resets nothing

    r = await client.post(
        "/api/auth/totp/disable",
        json={"password": "wrong-password-here", "code": pyotp.TOTP(secret).now()},  # nosec B105  # wrong password (negative test)
        headers=csrf_headers(client),
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Passwort ist falsch"
    r = await client.post(
        "/api/auth/totp/disable",
        json={"password": user.password, "code": _wrong_code(secret)},
        headers=csrf_headers(client),
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "Code ungültig"
    assert _failures(user.email) == 3
    assert int(_rl().get(LOCAL_MIN) or 0) == 2  # proven password refunded, failures not

    assert [(d["action"], d["reason"]) for d in _audit("reauth_failure")] == [
        ("totp_enable", "totp"),
        ("totp_disable", "bad_password"),
        ("totp_disable", "totp"),
    ]


async def test_locked_account_cannot_toggle_2fa(client, create_user, login, csrf_headers):
    """Enabling and disabling 2FA answer 429 on a locked account before the code or
    password is checked: right and wrong input look the same and count nothing."""
    user = create_user()
    assert (await login(client, user)).status_code == 200
    setup = await client.post("/api/auth/totp/setup", headers=csrf_headers(client))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    threshold = settings.account_lockout_threshold

    async def _post(path: str, body: dict):
        return await client.post(path, json=body, headers=csrf_headers(client))

    _lock(user.email)
    for code in (pyotp.TOTP(secret).now(), _wrong_code(secret)):
        r = await _post("/api/auth/totp/enable", {"password": user.password, "code": code})
        assert r.status_code == 429
        assert r.json()["detail"] == LOCKED
    assert (await client.get("/api/auth/me")).json()["totp_enabled"] is False

    _rl().delete(lockout_key(user.email))  # unlock, turn 2FA on, lock again
    r = await _post(
        "/api/auth/totp/enable", {"password": user.password, "code": pyotp.TOTP(secret).now()}
    )
    assert r.status_code == 200, r.text
    _lock(user.email)
    for password in (user.password, "wrong-password-here"):
        r = await _post(
            "/api/auth/totp/disable", {"password": password, "code": pyotp.TOTP(secret).now()}
        )
        assert r.status_code == 429
        assert r.json()["detail"] == LOCKED
    assert (await client.get("/api/auth/me")).json()["totp_enabled"] is True

    assert _failures(user.email) == threshold  # nothing was checked, nothing counted
    assert _audit("reauth_failure") == []
    assert [d["action"] for d in _audit("login_locked")] == ["totp_enable"] * 2 + [
        "totp_disable"
    ] * 2
