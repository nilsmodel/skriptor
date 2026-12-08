"""TOTP against real Redis/Postgres: single-use codes across login, enable and disable,
re-authentication for enabling, and sign-in after the CLI reset (app.manage reset-totp)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pyotp
import pytest

from app.security import totp

pytestmark = pytest.mark.asyncio

# Fixed secret + clock: the codes for the steps -3..+3 around _NOW are all distinct.
_SECRET = "JBSWY3DPEHPK3PXP"  # nosec B105  # published example TOTP secret
_NOW = 1_700_000_010
_STEP = 30
_GEN = pyotp.TOTP(_SECRET)


def _freeze(monkeypatch, at: int) -> SimpleNamespace:
    """Pin the clock app.security.totp sees (only that module's ``time``)."""
    clock = SimpleNamespace(now=at)
    monkeypatch.setattr(totp, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def _enrolled_user(create_user):
    return create_user(totp_enabled=True, totp_secret_enc=totp.encrypt_secret(_SECRET))


# ``client`` is requested by the consume_code tests only for its teardown of the
# loop-bound Redis pools.
async def test_consume_code_is_single_use_per_user(client, monkeypatch):
    _freeze(monkeypatch, _NOW)
    code = _GEN.at(_NOW)
    assert await totp.consume_code("u1", _SECRET, code) is True
    assert await totp.consume_code("u1", _SECRET, code) is False  # replay
    # An older step still inside the window is spent too (monotonic marker) ...
    assert await totp.consume_code("u1", _SECRET, _GEN.at(_NOW - _STEP)) is False
    # ... and a code for a step outside the window never counts.
    assert await totp.consume_code("u1", _SECRET, _GEN.at(_NOW + 3 * _STEP)) is False
    # The next step is fresh; other users are tracked independently.
    assert await totp.consume_code("u1", _SECRET, _GEN.at(_NOW + _STEP)) is True
    assert await totp.consume_code("u2", _SECRET, code) is True


async def test_consume_code_is_atomic_under_concurrency(client, monkeypatch):
    """Parallel requests with the same code: exactly one may pass (no GET/SET race)."""
    _freeze(monkeypatch, _NOW)
    code = _GEN.at(_NOW)
    results = await asyncio.gather(*(totp.consume_code("u1", _SECRET, code) for _ in range(8)))
    assert sorted(results) == [False] * 7 + [True]


async def test_totp_enable_requires_password_and_spends_the_code(
    client, create_user, login, csrf_headers, monkeypatch
):
    clock = _freeze(monkeypatch, _NOW)
    user = create_user()
    assert (await login(client, user)).status_code == 200
    setup = await client.post("/api/auth/totp/setup", headers=csrf_headers(client))
    assert setup.status_code == 200, setup.text
    gen = pyotp.TOTP(setup.json()["secret"])
    code = gen.at(_NOW)

    # The session alone is not enough to bind a second factor.
    no_pw = await client.post(
        "/api/auth/totp/enable", json={"code": code}, headers=csrf_headers(client)
    )
    assert no_pw.status_code == 422
    body = {"password": "wrong-password-here", "code": code}  # nosec B105  # wrong password (negative test)
    bad = await client.post("/api/auth/totp/enable", json=body, headers=csrf_headers(client))
    assert bad.status_code == 400
    assert bad.json()["detail"] == "Passwort ist falsch"

    body["password"] = user.password  # the failed attempt above did not spend the code
    ok = await client.post("/api/auth/totp/enable", json=body, headers=csrf_headers(client))
    assert ok.status_code == 200, ok.text
    assert ok.json()["totp_enabled"] is True

    # The code that switched 2FA on cannot be replayed at login ...
    assert (await client.post("/api/auth/logout", headers=csrf_headers(client))).status_code == 200
    replay = await login(client, user, totp_code=code)
    assert replay.status_code == 401
    assert replay.headers.get("X-Reason") == "totp-required"
    # ... the next one signs in.
    clock.now = _NOW + _STEP
    assert (await login(client, user, totp_code=gen.at(_NOW + _STEP))).status_code == 200


async def test_totp_disable_rejects_a_replayed_code(
    client, create_user, login, csrf_headers, monkeypatch
):
    clock = _freeze(monkeypatch, _NOW)
    user = _enrolled_user(create_user)
    assert (await login(client, user, totp_code=_GEN.at(_NOW))).status_code == 200

    body = {"password": user.password, "code": _GEN.at(_NOW)}  # already spent at login
    replay = await client.post("/api/auth/totp/disable", json=body, headers=csrf_headers(client))
    assert replay.status_code == 400
    assert replay.json()["detail"] == "Code ungültig"

    clock.now = _NOW + _STEP
    body = {"password": "wrong-password-here", "code": _GEN.at(_NOW + _STEP)}  # nosec B105  # wrong password (negative test)
    bad = await client.post("/api/auth/totp/disable", json=body, headers=csrf_headers(client))
    assert bad.status_code == 400
    assert bad.json()["detail"] == "Passwort ist falsch"

    body["password"] = user.password  # a wrong password does not spend the code
    ok = await client.post("/api/auth/totp/disable", json=body, headers=csrf_headers(client))
    assert ok.status_code == 200, ok.text
    assert ok.json()["totp_enabled"] is False


async def test_cli_reset_totp_allows_password_only_sign_in(client, create_user, login):
    from app import manage

    user = _enrolled_user(create_user)
    first = await login(client, user)
    assert first.status_code == 401
    assert first.headers.get("X-Reason") == "totp-required"

    assert manage.main(["reset-totp", "--email", user.email]) == 0
    r = await login(client, user)
    assert r.status_code == 200, r.text
    assert r.json()["totp_enabled"] is False
