"""/api/metrics and the run leases behind whisperx_jobs_stuck: without running jobs the
lease store is not asked, and when it fails the scrape still answers, without the
gauge (an absent series, not a wrong count)."""

from __future__ import annotations

import pytest
from prometheus_client.parser import text_string_to_metric_families
from redis.exceptions import RedisError

from app import metrics
from app.models import JobStatus
from app.transcription.lease import lease_key

pytestmark = pytest.mark.asyncio


class _LeaseStore:
    def __init__(self, *, fail: bool) -> None:
        self.fail = fail
        self.asked: list[tuple[str, ...]] = []

    async def exists(self, *keys: str) -> int:
        self.asked.append(keys)
        if self.fail:
            raise RedisError("Connection reset by peer")
        return 0


async def _families(client) -> dict[str, list]:
    resp = await client.get("/api/metrics")
    assert resp.status_code == 200, resp.text
    return {f.name: f.samples for f in text_string_to_metric_families(resp.text)}


async def test_a_failing_lease_lookup_drops_only_the_stuck_gauge(
    client, create_user, create_job, monkeypatch
):
    user = create_user()
    running = create_job(user, status=JobStatus.running)
    store = _LeaseStore(fail=True)
    monkeypatch.setattr(metrics, "pubsub_redis", lambda: store)

    families = await _families(client)

    assert store.asked == [(lease_key(running.id_str),)]
    assert "whisperx_jobs_stuck" not in families
    by_status = {s.labels["status"]: s.value for s in families["whisperx_jobs_total"]}
    assert by_status["running"] == 1
    assert [s.value for s in families["whisperx_users_total"]] == [1]


async def test_without_running_jobs_the_lease_store_is_not_asked(client, monkeypatch):
    store = _LeaseStore(fail=True)
    monkeypatch.setattr(metrics, "pubsub_redis", lambda: store)

    families = await _families(client)

    assert store.asked == []
    assert [s.value for s in families["whisperx_jobs_stuck"]] == [0]
