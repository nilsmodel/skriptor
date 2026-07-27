"""Rate limiting (per-IP) and per-account lockout — both Redis-backed so they
hold across multiple API workers.

Implemented as FastAPI dependencies / helpers using atomic Redis counters
(fixed-window) rather than a decorator, so endpoint signatures stay intact.
"""

from __future__ import annotations

from fastapi import HTTPException, Request, status

from app.config import settings
from app.redis_client import ratelimit_redis


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _hit(key: str, limit: int, window: int) -> bool:
    """Increment a fixed-window counter; return True if the limit is exceeded."""
    r = ratelimit_redis()
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, window)
    return count > limit


async def enforce_login_rate(request: Request) -> None:
    """Per-IP limit on login attempts (minute + hour windows)."""
    ip = _client_ip(request)
    over_min = await _hit(f"rl:login:min:{ip}", settings.login_rate_per_minute, 60)
    over_hour = await _hit(f"rl:login:hour:{ip}", settings.login_rate_per_hour, 3600)
    if over_min or over_hour:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Zu viele Anmeldeversuche. Bitte später erneut versuchen.",
        )


# ---- Per-account lockout ------------------------------------------------
def _lockout_key(email: str) -> str:
    return f"lockout:{email.strip().lower()}"


async def record_failed_login(email: str) -> int:
    r = ratelimit_redis()
    key = _lockout_key(email)
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, settings.account_lockout_window_seconds)
    return int(count)


async def is_account_locked(email: str) -> bool:
    raw = await ratelimit_redis().get(_lockout_key(email))
    return raw is not None and int(raw) >= settings.account_lockout_threshold


async def reset_failed_login(email: str) -> None:
    await ratelimit_redis().delete(_lockout_key(email))
