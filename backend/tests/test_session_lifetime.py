"""Server-side sessions (app/security/sessions.py): an idle session expires after the
idle timeout, which each request starts again; the absolute lifetime ends a session
however active it is; ending a session by its id finds the owner's index entry
itself, and ending one by the browser's cookie clears that cookie."""

from __future__ import annotations

import json
import time

import pytest
import redis
from fastapi import Response
from starlette.requests import Request

from app.config import settings
from app.security.sessions import destroy_session, destroy_session_by_sid

pytestmark = pytest.mark.asyncio

SID_COOKIE = settings.effective_cookie_name


def _sessions() -> redis.Redis:
    return redis.from_url(settings.redis_url(settings.redis_db_sessions), decode_responses=True)


def _request(sid: str | None = None) -> Request:
    headers = [(b"cookie", f"{SID_COOKIE}={sid}".encode())] if sid else []
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers})


async def _signed_in(client, create_user, login):
    user = create_user()
    assert (await login(client, user)).status_code == 200
    return user, client.cookies.get(SID_COOKIE)


async def test_idle_timeout_starts_again_with_each_request(client, create_user, login):
    idle = settings.session_ttl_seconds
    assert idle < settings.session_absolute_ttl_seconds  # two distinct limits
    user, sid = await _signed_in(client, create_user, login)
    r = _sessions()
    key = f"sess:{sid}"
    # Stored with the idle timeout: a session nobody uses ends by itself.
    assert idle - 60 < r.ttl(key) <= idle
    # The account's index outlives the session, so "end all sessions" still finds it.
    assert r.ttl(f"usess:{user.id}") >= r.ttl(key)

    # Idle for nearly the whole timeout: a minute left, last seen hours ago.
    data = json.loads(r.get(key))
    data["last_seen"] = time.time() - idle + 60
    r.set(key, json.dumps(data), ex=60)

    assert (await client.get("/api/auth/me")).status_code == 200
    assert idle - 60 < r.ttl(key) <= idle  # the request started the idle timeout again
    assert json.loads(r.get(key))["last_seen"] > time.time() - 60


async def test_session_past_its_absolute_lifetime_ends(client, create_user, login):
    user, sid = await _signed_in(client, create_user, login)
    assert (await client.get("/api/auth/me")).status_code == 200  # in use ...

    r = _sessions()
    data = json.loads(r.get(f"sess:{sid}"))
    data["created_at"] = time.time() - settings.session_absolute_ttl_seconds - 60
    r.set(f"sess:{sid}", json.dumps(data), keepttl=True)

    assert (await client.get("/api/auth/me")).status_code == 401  # ... and still too old
    assert r.exists(f"sess:{sid}") == 0
    assert r.smembers(f"usess:{user.id}") == set()


async def test_ending_a_sid_finds_its_owner_and_ignores_unknown_ones(client, create_user, login):
    user, sid = await _signed_in(client, create_user, login)
    r = _sessions()

    await destroy_session_by_sid("no-such-sid")  # no record, no owner: nothing else goes
    assert r.exists(f"sess:{sid}") == 1
    assert r.smembers(f"usess:{user.id}") == {sid}

    await destroy_session_by_sid(sid)  # owner read from the record
    assert r.exists(f"sess:{sid}") == 0
    assert r.smembers(f"usess:{user.id}") == set()
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_destroy_session_ends_the_presented_session_and_clears_its_cookie(
    client, create_user, login
):
    user, sid = await _signed_in(client, create_user, login)
    response = Response()
    await destroy_session(_request(sid), response)

    r = _sessions()
    assert r.exists(f"sess:{sid}") == 0
    assert r.smembers(f"usess:{user.id}") == set()
    cleared = response.headers["set-cookie"]
    assert cleared.startswith(f"{SID_COOKIE}=") and "Max-Age=0" in cleared
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_destroy_session_without_a_cookie_only_clears_the_cookie(client, create_user, login):
    user, sid = await _signed_in(client, create_user, login)  # another browser's session
    response = Response()
    await destroy_session(_request(), response)

    assert "Max-Age=0" in response.headers["set-cookie"]
    assert _sessions().smembers(f"usess:{user.id}") == {sid}
    assert (await client.get("/api/auth/me")).status_code == 200
