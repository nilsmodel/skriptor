"""Per-IP login rate limit, OIDC-start limit and admin unlock (app/security/ratelimit.py)."""

from __future__ import annotations

import pytest
import redis
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.security.pseudonym import email_ref
from app.security.ratelimit import lockout_key

pytestmark = pytest.mark.asyncio

ORIGIN = "http://testserver"
BASE_URL = "http://testserver"
WRONG = "wrong-password-here"
LOCAL_MIN = "rl:login:min:127.0.0.1"  # httpx ASGITransport's default client address
LOCAL_HOUR = "rl:login:hour:127.0.0.1"


def _rl() -> redis.Redis:
    """Sync handle on the rate-limit DB for key/TTL assertions (loop-independent)."""
    return redis.from_url(settings.redis_url(settings.redis_db_ratelimit), decode_responses=True)


async def _login(c, email: str, password: str, headers: dict | None = None):
    return await c.post(
        "/api/auth/login",
        json={"email": email, "password": password},
        headers={"Origin": ORIGIN, **(headers or {})},
    )


async def test_counters_always_carry_a_ttl(client):
    r = _rl()
    # Legacy counter left TTL-less by the old INCR-then-EXPIRE (crash in between).
    r.set(LOCAL_HOUR, 3)
    assert r.ttl(LOCAL_HOUR) == -1

    assert (await _login(client, "nobody@example.com", WRONG)).status_code == 401

    assert 0 < r.ttl(LOCAL_MIN) <= 60
    assert 0 < r.ttl(LOCAL_HOUR) <= 3600  # healed by EXPIRE NX
    assert r.get(LOCAL_HOUR) == "4"
    lockout = lockout_key("nobody@example.com")
    assert 0 < r.ttl(lockout) <= settings.account_lockout_window_seconds
    # Keyed by the address's reference, never by the address (Redis persists keys).
    assert lockout == f"lockout:{email_ref('nobody@example.com')}"
    assert not list(r.scan_iter(match="*nobody*"))


async def test_successful_logins_do_not_consume_ip_budget(client, create_user, monkeypatch):
    monkeypatch.setattr(settings, "login_rate_per_minute", 2)
    user = create_user(email="ok@example.com")
    for _ in range(5):
        resp = await _login(client, user.email, user.password)
        assert resp.status_code == 200, resp.text
    assert int(_rl().get(LOCAL_MIN) or 0) == 0


async def test_totp_step_does_not_consume_ip_budget(client, create_user):
    from app.security.totp import encrypt_secret, generate_secret

    user = create_user(
        email="twofa@example.com",
        totp_enabled=True,
        totp_secret_enc=encrypt_secret(generate_secret()),
    )
    resp = await _login(client, user.email, user.password)  # SPA's first step: no code yet
    assert resp.status_code == 401
    assert resp.headers.get("X-Reason") == "totp-required"
    assert int(_rl().get(LOCAL_MIN) or 0) == 0


async def test_failed_logins_exhaust_ip_budget(client, create_user, monkeypatch):
    monkeypatch.setattr(settings, "login_rate_per_minute", 3)
    user = create_user(email="victim@example.com")
    # Distinct unknown accounts: stays below the per-account lockout (threshold 5).
    for i in range(3):
        assert (await _login(client, f"spray-{i}@example.com", WRONG)).status_code == 401
    resp = await _login(client, user.email, user.password)
    assert resp.status_code == 429
    assert "Anmeldeversuche" in resp.json()["detail"]


async def test_ip_limit_keys_on_forwarded_client(client, monkeypatch):
    """Behind a trusted proxy (uvicorn --proxy-headers, FORWARDED_ALLOW_IPS) the
    limiter must key on the X-Forwarded-For client, so one noisy client can't lock
    out others. httpx's ASGITransport connects from 127.0.0.1, which the api image
    trusts. (``client`` is requested for its teardown of the loop-bound pools.)"""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.main import app

    monkeypatch.setattr(settings, "login_rate_per_minute", 2)
    transport = ASGITransport(app=ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1"))
    noisy = {"X-Forwarded-For": "203.0.113.10"}
    other = {"X-Forwarded-For": "203.0.113.11"}
    async with AsyncClient(transport=transport, base_url=BASE_URL) as proxied:
        for i in range(2):
            assert (await _login(proxied, f"a{i}@example.com", WRONG, noisy)).status_code == 401
        assert (await _login(proxied, "a9@example.com", WRONG, noisy)).status_code == 429
        assert (await _login(proxied, "b0@example.com", WRONG, other)).status_code == 401

    r = _rl()
    assert r.get("rl:login:min:203.0.113.10") == "3"
    assert r.get("rl:login:min:203.0.113.11") == "1"
    assert not r.exists(LOCAL_MIN)


async def test_oidc_login_start_is_rate_limited(client, monkeypatch):
    from fastapi import FastAPI

    from app.auth import oidc, oidc_routes

    async def _fake_start(_redis, return_to=None, reauth=False):
        return "https://idp.example.com/auth?state=s", "s"

    monkeypatch.setattr(oidc, "start_login", _fake_start)
    monkeypatch.setattr(settings, "oidc_login_rate_per_minute", 2)
    mini = FastAPI()
    mini.include_router(oidc_routes.router, prefix="/api")
    async with AsyncClient(transport=ASGITransport(app=mini), base_url=BASE_URL) as c:
        for _ in range(2):
            resp = await c.get("/api/auth/oidc/login")
            assert resp.status_code == 302
            assert resp.headers["location"].startswith("https://idp.example.com/")
        resp = await c.get("/api/auth/oidc/login")
    assert resp.status_code == 302
    assert resp.headers["location"].endswith("/login?error=rate")
    assert "set-cookie" not in resp.headers  # no state cookie when throttled


async def test_manage_unlock_lifts_account_lockout(client, create_user):
    from app import manage

    user = create_user(email="locked@example.com")
    for _ in range(5):  # ACCOUNT_LOCKOUT_THRESHOLD=5 (conftest)
        assert (await _login(client, user.email, WRONG)).status_code == 401
    assert (await _login(client, user.email, user.password)).status_code == 429

    assert manage.main(["unlock", "--email", user.email.upper()]) == 0
    assert (await _login(client, user.email, user.password)).status_code == 200


async def test_manage_unlock_all_keeps_totp_replay_markers():
    from app import manage

    r = _rl()
    r.set("rl:login:hour:198.51.100.7", 99)
    r.set("rl:oidc:min:198.51.100.7", 99)
    r.set("lockout:someone@example.com", 99)  # the former, plaintext key
    r.set(lockout_key("someone@example.com"), 99)
    r.set("totp_used:some-user", 12345)

    assert manage.main(["unlock", "--all"]) == 0
    assert (
        r.exists(
            "rl:login:hour:198.51.100.7",
            "rl:oidc:min:198.51.100.7",
            "lockout:someone@example.com",
            lockout_key("someone@example.com"),
        )
        == 0
    )
    assert r.exists("totp_used:some-user") == 1


async def test_manage_unlock_requires_a_target():
    from app import manage

    with pytest.raises(SystemExit):
        manage.main(["unlock"])
