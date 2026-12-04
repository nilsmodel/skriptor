"""Shared Redis connection pools.

Distinct logical databases keep concerns isolated: sessions, celery broker/backend,
rate-limit counters and SSE pub/sub each get their own DB number.
"""

from __future__ import annotations

from functools import lru_cache

import redis as redis_sync
import redis.asyncio as aioredis

from app.config import settings

CANCEL_PREFIX = "cancel:"
_CANCEL_TTL = 86400


@lru_cache
def session_redis() -> aioredis.Redis:
    return aioredis.from_url(
        settings.redis_url(settings.redis_db_sessions),
        decode_responses=True,
    )


@lru_cache
def ratelimit_redis() -> aioredis.Redis:
    return aioredis.from_url(
        settings.redis_url(settings.redis_db_ratelimit),
        decode_responses=True,
    )


@lru_cache
def pubsub_redis() -> aioredis.Redis:
    return aioredis.from_url(
        settings.redis_url(settings.redis_db_pubsub),
        decode_responses=True,
    )


@lru_cache
def sync_control_redis() -> redis_sync.Redis:
    """Synchronous client for the Celery worker (cooperative cancel checks)."""
    return redis_sync.from_url(settings.redis_url(settings.redis_db_pubsub), decode_responses=True)


# Synchronous twins for code that runs outside the event loop: the erasure
# service (API threadpool, worker, maintenance, CLI).
@lru_cache
def sync_session_redis() -> redis_sync.Redis:
    return redis_sync.from_url(
        settings.redis_url(settings.redis_db_sessions), decode_responses=True
    )


@lru_cache
def sync_ratelimit_redis() -> redis_sync.Redis:
    return redis_sync.from_url(
        settings.redis_url(settings.redis_db_ratelimit), decode_responses=True
    )


# ---- Cooperative job cancellation (control plane) ----------------------
async def request_cancel(job_id: str) -> None:
    await pubsub_redis().set(f"{CANCEL_PREFIX}{job_id}", "1", ex=_CANCEL_TTL)


async def clear_cancel(job_id: str) -> None:
    await pubsub_redis().delete(f"{CANCEL_PREFIX}{job_id}")


def request_cancel_sync(job_id: str) -> None:
    sync_control_redis().set(f"{CANCEL_PREFIX}{job_id}", "1", ex=_CANCEL_TTL)


def cancel_requested_sync(job_id: str) -> bool:
    return sync_control_redis().get(f"{CANCEL_PREFIX}{job_id}") is not None
