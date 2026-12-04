"""/api/metrics: job and broker gauges for the alert rules (observability/alerts.yml)
and a request-duration histogram labelled by route template, never the raw path."""

from __future__ import annotations

import json
import pathlib
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import redis
from prometheus_client.parser import text_string_to_metric_families

from app.config import settings
from app.db import SyncSessionLocal
from app.metrics import UNACKED_KEY
from app.models import Job, JobStatus
from app.transcription.celery_app import QUEUE, celery_app

pytestmark = pytest.mark.asyncio

_ALERTS = pathlib.Path(__file__).resolve().parents[2] / "observability" / "alerts.yml"


async def _scrape(client) -> dict[tuple[str, frozenset], float]:
    resp = await client.get("/api/metrics")
    assert resp.status_code == 200, resp.text
    return {
        (s.name, frozenset(s.labels.items())): s.value
        for family in text_string_to_metric_families(resp.text)
        for s in family.samples
    }


def _value(samples, name: str, **labels) -> float:
    return samples[(name, frozenset(labels.items()))]


def _backdate(job_id, **ages: timedelta) -> None:
    now = datetime.now(UTC)
    with SyncSessionLocal() as db:
        job = db.get(Job, job_id)
        for column, age in ages.items():
            setattr(job, column, now - age)
        db.commit()


async def test_job_gauges_cover_every_status(client, create_user, create_job):
    user = create_user()
    waiting = create_job(user, status=JobStatus.queued)
    running = create_job(user, status=JobStatus.running)
    create_job(user, status=JobStatus.succeeded)
    _backdate(waiting.id, created_at=timedelta(hours=1))
    _backdate(running.id, started_at=timedelta(hours=2))

    samples = await _scrape(client)

    counts = {s: _value(samples, "whisperx_jobs_total", status=s.value) for s in JobStatus}
    # Statuses without jobs are exported as 0: the alert rules compare against 0.
    assert counts == {
        JobStatus.pending: 0,
        JobStatus.queued: 1,
        JobStatus.running: 1,
        JobStatus.succeeded: 1,
        JobStatus.failed: 0,
        JobStatus.canceled: 0,
    }
    assert _value(samples, "whisperx_users_total") == 1
    assert 3600 <= _value(samples, "whisperx_job_oldest_age_seconds", state="waiting") < 3700
    assert 7200 <= _value(samples, "whisperx_job_oldest_age_seconds", state="running") < 7300
    limit = _value(samples, "whisperx_job_time_limit_seconds")
    assert limit == celery_app.conf.task_time_limit


async def test_job_ages_are_zero_without_active_jobs(client, create_user, create_job):
    create_job(create_user(), status=JobStatus.failed)

    samples = await _scrape(client)

    assert _value(samples, "whisperx_job_oldest_age_seconds", state="waiting") == 0
    assert _value(samples, "whisperx_job_oldest_age_seconds", state="running") == 0


async def test_broker_gauges_read_the_celery_queue(client):
    broker = redis.from_url(settings.celery_broker_url)
    try:
        samples = await _scrape(client)
        assert _value(samples, "whisperx_celery_queue_length") == 0
        assert _value(samples, "whisperx_celery_unacked_messages") == 0

        # The layout kombu's Redis transport uses: a list per queue, a hash of
        # delivered but unacknowledged messages.
        broker.lpush(QUEUE, json.dumps({"headers": {"id": "a"}}), json.dumps({"headers": {}}))
        broker.hset(UNACKED_KEY, "tag-1", json.dumps([{"headers": {"id": "b"}}, "", QUEUE]))
        samples = await _scrape(client)
    finally:
        broker.close()
    assert _value(samples, "whisperx_celery_queue_length") == 2
    assert _value(samples, "whisperx_celery_unacked_messages") == 1


async def test_request_duration_is_labelled_by_route_template(client):
    job_id, other_id = str(uuid.uuid4()), str(uuid.uuid4())
    assert (await client.get(f"/api/jobs/{job_id}")).status_code == 401
    assert (await client.get(f"/api/nothing-here/{other_id}")).status_code == 404

    resp = await client.get("/api/metrics")
    samples = await _scrape(client)

    count = "whisperx_http_request_duration_seconds_count"
    assert _value(samples, count, method="GET", route="/api/jobs/{job_id}", status="4xx") >= 1
    assert _value(samples, count, method="GET", route="unmatched", status="4xx") >= 1
    assert _value(samples, count, method="GET", route="/api/metrics", status="2xx") >= 1
    # Raw paths (job ids, probing URLs) never become label values.
    assert job_id not in resp.text
    assert other_id not in resp.text


async def test_alert_rules_only_use_exported_metrics(client):
    await client.get("/api/healthz")  # the histogram has series after one request
    samples = await _scrape(client)

    exported = {name for name, _ in samples}
    used = set(re.findall(r"\bwhisperx_[a-z_]+", _ALERTS.read_text()))
    assert used, "no whisperx_* metric found in alerts.yml"
    assert used <= exported, f"alerts.yml uses metrics the API does not export: {used - exported}"
