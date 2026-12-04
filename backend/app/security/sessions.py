"""Opaque, server-side sessions backed by Redis (BFF pattern).

As proof of the session the browser holds only an opaque cookie (``__Host-sid``;
``wx_sid`` under a BASE_PATH, where the ``__Host-`` prefix is impossible), next to
the CSRF cookie. All session state — including the OIDC tokens of Keycloak users —
lives server-side in Redis. Access and refresh tokens never reach JS; the ID token
reaches the SPA once, at logout, as ``id_token_hint`` in the RP-initiated logout URL.
"""

from __future__ import annotations

import secrets
import time

from fastapi import Request, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.redis_client import session_redis, sync_session_redis
from app.security.csrf import CSRF_KEY_VERSION

SESSION_PREFIX = "sess:"
USER_INDEX_PREFIX = "usess:"


class OIDCTokens(BaseModel):
    access_token: str
    refresh_token: str | None = None
    id_token: str | None = None
    expires_at: float = 0.0


class SessionData(BaseModel):
    user_id: str
    auth_method: str  # "local" | "keycloak"
    csrf_secret: str
    created_at: float
    last_seen: float
    amr: list[str] = Field(default_factory=list)  # e.g. ["pwd", "otp"]
    oidc: OIDCTokens | None = None
    # SSO only: when the person last authenticated at the identity provider (the ID
    # token's auth_time, epoch seconds), for re-authentication (app/auth/reauth.py).
    # None when the IdP did not say, and in sessions stored before the field existed.
    auth_time: float | None = None
    # CSRF HMAC key version (app.security.csrf). Sessions stored by a release before
    # the key separation lack the field and load as 1 until they expire.
    csrf_key_version: int = 1

    @property
    def absolute_expiry(self) -> float:
        return self.created_at + settings.session_absolute_ttl_seconds


def _key(sid: str) -> str:
    return f"{SESSION_PREFIX}{sid}"


def _user_index(user_id: str) -> str:
    return f"{USER_INDEX_PREFIX}{user_id}"


def _new_sid() -> str:
    return secrets.token_urlsafe(32)


async def _store(sid: str, data: SessionData) -> None:
    r = session_redis()
    await r.set(_key(sid), data.model_dump_json(), ex=settings.session_ttl_seconds)
    idx = _user_index(data.user_id)
    await r.sadd(idx, sid)
    await r.expire(idx, settings.session_absolute_ttl_seconds)


async def create_session(
    response: Response,
    *,
    user_id: str,
    auth_method: str,
    amr: list[str] | None = None,
    oidc: OIDCTokens | None = None,
    auth_time: float | None = None,
) -> tuple[str, SessionData]:
    now = time.time()
    sid = _new_sid()
    data = SessionData(
        user_id=user_id,
        auth_method=auth_method,
        csrf_secret=secrets.token_urlsafe(24),
        created_at=now,
        last_seen=now,
        amr=amr or [],
        oidc=oidc,
        auth_time=auth_time,
        csrf_key_version=CSRF_KEY_VERSION,
    )
    await _store(sid, data)
    set_session_cookie(response, sid)
    return sid, data


async def get_session(request: Request) -> tuple[str, SessionData] | None:
    sid = request.cookies.get(settings.effective_cookie_name)
    if not sid:
        return None
    raw = await session_redis().get(_key(sid))
    if not raw:
        return None
    data = SessionData.model_validate_json(raw)
    if time.time() > data.absolute_expiry:
        await destroy_session_by_sid(sid, data.user_id)
        return None
    return sid, data


async def touch_session(sid: str, data: SessionData) -> None:
    """Sliding renewal: refresh idle TTL and last_seen."""
    data.last_seen = time.time()
    await _store(sid, data)


async def persist_session(sid: str, data: SessionData) -> None:
    """Persist mutated session data (e.g. refreshed OIDC tokens) keeping TTL semantics."""
    await _store(sid, data)


async def destroy_session_by_sid(sid: str, user_id: str | None = None) -> None:
    r = session_redis()
    if user_id is None:
        raw = await r.get(_key(sid))
        if raw:
            user_id = SessionData.model_validate_json(raw).user_id
    await r.delete(_key(sid))
    if user_id:
        await r.srem(_user_index(user_id), sid)


async def revoke_presented_session(request: Request) -> None:
    """Drop the session whose sid this browser sent, if any. Called on login right
    before a new sid is issued (the new cookie then replaces the old one), so an
    older or leaked copy of that sid stops working. Unlike ``destroy_session`` it
    sets no deletion cookie, which would clash with the new cookie of the same name."""
    sid = request.cookies.get(settings.effective_cookie_name)
    if sid:
        await destroy_session_by_sid(sid)


async def destroy_session(request: Request, response: Response) -> None:
    sid = request.cookies.get(settings.effective_cookie_name)
    if sid:
        await destroy_session_by_sid(sid)
    clear_session_cookie(response)


async def destroy_all_user_sessions(user_id: str) -> None:
    """Invalidate every session for a user (password change/reset, disable)."""
    r = session_redis()
    idx = _user_index(user_id)
    sids = await r.smembers(idx)
    if sids:
        await r.delete(*[_key(s) for s in sids])
    await r.delete(idx)


def destroy_all_user_sessions_sync(user_id: str) -> int:
    """Sync twin of ``destroy_all_user_sessions`` (erasure service, worker, CLI).
    Returns the number of sessions ended."""
    r = sync_session_redis()
    idx = _user_index(user_id)
    sids = r.smembers(idx)
    ended = int(r.delete(*[_key(s) for s in sids])) if sids else 0
    r.delete(idx)
    return ended


# ---- Cookie helpers -----------------------------------------------------
def set_session_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        key=settings.effective_cookie_name,
        value=sid,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path=settings.cookie_path,
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.effective_cookie_name,
        path=settings.cookie_path,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
