"""The cooperative cancel flag of a job (app/redis_client.py): the API sets and clears
it on the event loop, the worker and the erasure read and set it synchronously. Both
sides see the same flag."""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio

from app import redis_client
from app.redis_client import (
    CANCEL_PREFIX,
    cancel_requested_sync,
    clear_cancel,
    request_cancel,
    request_cancel_sync,
    sync_control_redis,
)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def control_plane():
    """The async client bound to this test's event loop, closed again afterwards."""
    redis_client.pubsub_redis.cache_clear()
    yield redis_client.pubsub_redis()
    await redis_client.pubsub_redis().aclose()
    redis_client.pubsub_redis.cache_clear()


async def test_the_api_sets_and_clears_what_the_worker_reads(control_plane):
    job, other = str(uuid.uuid4()), str(uuid.uuid4())
    assert cancel_requested_sync(job) is False

    await request_cancel(job)
    assert cancel_requested_sync(job) is True
    assert cancel_requested_sync(other) is False
    # Expires on its own: a flag nobody clears does not stay forever.
    assert 0 < sync_control_redis().ttl(f"{CANCEL_PREFIX}{job}") <= 86400

    await clear_cancel(job)
    assert cancel_requested_sync(job) is False
    await clear_cancel(job)  # clearing again is harmless
    assert cancel_requested_sync(job) is False


async def test_a_flag_set_synchronously_is_seen_on_the_loop(control_plane):
    job = str(uuid.uuid4())
    request_cancel_sync(job)
    assert await control_plane.get(f"{CANCEL_PREFIX}{job}") == "1"
    assert 0 < await control_plane.ttl(f"{CANCEL_PREFIX}{job}") <= 86400
    await clear_cancel(job)
    assert await control_plane.exists(f"{CANCEL_PREFIX}{job}") == 0
