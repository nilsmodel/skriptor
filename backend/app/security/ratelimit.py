"""Rate limiting (per-IP) and per-account lockout — both Redis-backed so they
hold across multiple API workers.

Implemented as FastAPI dependencies / helpers using atomic Redis counters
(fixed-window) rather than a decorator, so endpoint signatures stay intact.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException, Request, status

from app.config import settings
from app.redis_client import ratelimit_redis
from app.security.pseudonym import email_ref


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _login_keys(ip: str) -> tuple[tuple[str, int], tuple[str, int]]:
    """Per-IP login counters as (key, window seconds): minute + hour."""
    return (f"rl:login:min:{ip}", 60), (f"rl:login:hour:{ip}", 3600)


def _oidc_key(ip: str) -> str:
    return f"rl:oidc:min:{ip}"


async def _incr(key: str, window: int) -> int:
    """Bump a fixed-window counter. INCR + EXPIRE NX run in ONE MULTI/EXEC, so a
    crash in between can no longer leave a counter without TTL (= permanent lock).
    NX keeps the window fixed and heals TTL-less legacy keys (needs Redis >= 7.0)."""
    async with ratelimit_redis().pipeline(transaction=True) as pipe:
        count, _ = await pipe.incr(key).expire(key, window, nx=True).execute()
    return int(count)


async def _hit(key: str, limit: int, window: int) -> bool:
    """Increment a fixed-window counter; return True if the limit is exceeded."""
    return await _incr(key, window) > limit


async def enforce_login_rate(request: Request) -> None:
    """Per-IP limit on login attempts (minute + hour windows).

    Every attempt is counted up front (parallel bursts can't slip past a check);
    ``refund_login_rate`` returns the hit once the password is proven, so only
    failed guesses consume the budget."""
    (min_key, min_win), (hour_key, hour_win) = _login_keys(_client_ip(request))
    over_min = await _hit(min_key, settings.login_rate_per_minute, min_win)
    over_hour = await _hit(hour_key, settings.login_rate_per_hour, hour_win)
    if over_min or over_hour:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Zu viele Anmeldeversuche. Bitte später erneut versuchen.",
        )


async def enforce_user_rate(
    action: str, user_id: object, limit: int, *, detail: str | None = None
) -> None:
    """Per-user hourly limit for expensive actions (upload/job creation, data
    export); 0 disables. ``detail``: the 429 message, if not about transcriptions."""
    if limit > 0 and await _hit(f"rl:{action}:hour:{user_id}", limit, 3600):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail
            or "Stündliches Limit für neue Transkriptionen erreicht. Bitte später erneut "
            "versuchen.",
        )


async def refund_login_rate(request: Request) -> None:
    """Give this request's per-IP hit back after a proven password, so many users
    behind one NAT/proxy don't lock each other out. EXPIRE NX again: a DECR just
    after a window rolled over must not leave a TTL-less key (worst case: one
    extra attempt in the new window)."""
    async with ratelimit_redis().pipeline(transaction=True) as pipe:
        for key, window in _login_keys(_client_ip(request)):
            pipe.decr(key).expire(key, window, nx=True)
        await pipe.execute()


async def oidc_login_rate_exceeded(request: Request) -> bool:
    """Per-IP cap on unauthenticated OIDC starts: each parks PKCE/state in Redis for
    10 min (noeviction), so an unthrottled loop would pile up keys. 0 disables."""
    limit = settings.oidc_login_rate_per_minute
    return limit > 0 and await _hit(_oidc_key(_client_ip(request)), limit, 60)


# ---- Per-account lockout ------------------------------------------------
# The counter is keyed by the address's pseudonymous reference (HMAC, see
# app/security/pseudonym.py), never by the address itself: Redis persists its
# keys (AOF, RDB), and failed logins also count for addresses that have no
# account. Counters under the former key ``lockout:<address>`` expire on their
# own within ACCOUNT_LOCKOUT_WINDOW_SECONDS.
def lockout_key_for_ref(ref: str) -> str:
    return f"lockout:{ref}"


def lockout_key(email: str) -> str:
    return lockout_key_for_ref(email_ref(email))


async def record_failed_login(email: str) -> int:
    return await _incr(lockout_key(email), settings.account_lockout_window_seconds)


async def is_account_locked(email: str) -> bool:
    raw = await ratelimit_redis().get(lockout_key(email))
    return raw is not None and int(raw) >= settings.account_lockout_threshold


async def reset_failed_login(email: str) -> None:
    await ratelimit_redis().delete(lockout_key(email))


# ---- Admin unlock (python -m app.manage unlock) ---------------------------
def unlock_counters(
    r, *, email: str | None = None, ip: str | None = None, everything: bool = False
) -> int:
    """Delete lockout / per-IP counters using a SYNC client on the rate-limit DB.
    Never touches ``totp_used:*`` (TOTP anti-replay). Returns the keys removed."""
    keys: list[str] = []
    if email:
        keys.append(lockout_key(email))
    if ip:
        keys += [key for key, _ in _login_keys(ip)] + [_oidc_key(ip)]
    if everything:  # SCAN, not KEYS (KEYS is renamed away in redis.conf)
        for pattern in ("lockout:*", "rl:*"):
            keys += r.scan_iter(match=pattern, count=500)
    return int(r.delete(*keys)) if keys else 0


# ---- Erasure (app/privacy/erasure.py) -------------------------------------
def forget_user_counters(
    r, *, user_id: str, emails: Iterable[str] = (), refs: Iterable[str] = ()
) -> int:
    """Delete what the rate-limit DB keeps about an erased account, using a SYNC
    client: the lockout counter of each of its addresses (given as addresses or
    as their references), its hourly per-user counters (``rl:<action>:hour:<id>``)
    and its TOTP replay marker. Per-IP counters are not per person and expire on
    their own. Returns the keys removed."""
    all_refs = set(refs) | {email_ref(e) for e in emails}
    keys = [lockout_key_for_ref(ref) for ref in sorted(all_refs)]
    keys += r.scan_iter(match=f"rl:*:hour:{user_id}", count=500)
    keys.append(f"totp_used:{user_id}")
    return int(r.delete(*keys))
