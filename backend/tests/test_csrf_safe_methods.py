"""CSRF edge cases (app/security/csrf.py, app/auth/deps.require_csrf): a request
without an Origin header (a non-browser client) is judged by its token alone, only
GET, HEAD, OPTIONS and TRACE skip the check, every other method needs a token, and
the header must match the cookie as well as the session (double submit)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.auth.deps import require_csrf
from app.config import settings
from app.security import csrf

pytestmark = pytest.mark.unit

SID = "sid-1"
SEED = "per-session-seed"  # the session's CSRF secret (a test value)
# Written out, not read from csrf.SAFE_METHODS: the set itself is under test.
SAFE = ("GET", "HEAD", "OPTIONS", "TRACE")
UNSAFE = ("POST", "PUT", "PATCH", "DELETE")


def _request(
    method: str = "POST",
    *,
    origin: str | None = None,
    token: str | None = None,
    cookie: str | None = None,
):
    """A real Starlette request carrying the given Origin, CSRF header and cookie
    (the cookie defaults to the header's value, as the SPA sends them)."""
    headers: list[tuple[bytes, bytes]] = []
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    if token is not None:
        headers.append((csrf.CSRF_HEADER.lower().encode(), token.encode()))
    cookie = token if cookie is None else cookie
    if cookie is not None:
        headers.append((b"cookie", f"{settings.effective_csrf_cookie_name}={cookie}".encode()))
    return Request({"type": "http", "method": method, "path": "/", "headers": headers})


def _session() -> tuple[str, SimpleNamespace]:
    return SID, SimpleNamespace(csrf_secret=SEED, csrf_key_version=csrf.CSRF_KEY_VERSION)


def _refused(exc: pytest.ExceptionInfo[HTTPException]) -> bool:
    return (exc.value.status_code, exc.value.detail) == (403, "CSRF-Prüfung fehlgeschlagen")


def test_request_without_origin_is_judged_by_its_token_alone():
    good = csrf.make_token(SID, SEED)
    assert csrf.validate(_request(token=good), SID, SEED) is True
    assert csrf.validate(_request(token=csrf.make_token(SID, "other-seed")), SID, SEED) is False
    assert csrf.validate(_request(), SID, SEED) is False
    # With an Origin, the allowlist applies on top of the token.
    assert csrf.validate(_request(origin="https://evil.example", token=good), SID, SEED) is False


def test_header_and_cookie_must_match_each_other():
    good = csrf.make_token(SID, SEED)
    # Both well formed, but the cookie is not the one this session was given.
    other = csrf.make_token(SID, "other-seed")
    assert csrf.validate(_request(token=good, cookie=other), SID, SEED) is False
    assert csrf.validate(_request(token=other, cookie=good), SID, SEED) is False
    assert csrf.validate(_request(token=good, cookie=good), SID, SEED) is True


def test_exactly_the_read_only_methods_are_safe():
    assert csrf.SAFE_METHODS == frozenset(SAFE)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", SAFE)
async def test_safe_methods_need_no_token(method):
    assert await require_csrf(_request(method, origin="https://evil.example"), _session()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("method", UNSAFE)
async def test_unsafe_methods_need_a_matching_token(method):
    origin = settings.app_public_url
    with pytest.raises(HTTPException) as exc:
        await require_csrf(_request(method, origin=origin), _session())
    assert _refused(exc)

    good = csrf.make_token(SID, SEED)
    other = csrf.make_token(SID, "other-seed")
    with pytest.raises(HTTPException) as exc:
        await require_csrf(_request(method, origin=origin, token=good, cookie=other), _session())
    assert _refused(exc)

    assert await require_csrf(_request(method, origin=origin, token=good), _session()) is None
