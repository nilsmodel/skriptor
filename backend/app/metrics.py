"""Prometheus metrics. Exposed at /api/metrics but blocked at the edge (Caddy);
Prometheus scrapes the API directly over the internal network.

Job and broker gauges are computed on every scrape (Postgres and the Celery broker
in Redis). The request-duration histogram lives in this process (the API runs one
uvicorn process). Alert rules on these series: observability/alerts.yml.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import redis.asyncio as aioredis
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from redis.exceptions import RedisError
from sqlalchemy import func, select
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.db import AsyncSessionLocal
from app.models import Job, JobStatus, User
from app.redis_client import pubsub_redis
from app.request_log import route_template
from app.transcription.celery_app import QUEUE, celery_app
from app.transcription.lease import lease_key

# kombu's Redis transport keeps delivered but unacknowledged messages in this hash
# (Channel.unacked_key). With acks_late these are the messages of running jobs and
# of jobs a worker has fetched but not started yet.
UNACKED_KEY = "unacked"

_WAITING = (JobStatus.pending, JobStatus.queued)
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})

REQUEST_DURATION = Histogram(
    "whisperx_http_request_duration_seconds",
    "API request duration until the response is fully sent, by route template",
    labelnames=("method", "route", "status"),
    # The upper buckets cover uploads through the API (proxy mode) and downloads.
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 120.0),
    registry=None,  # not in the global default registry; added per scrape below
)


async def render_metrics() -> tuple[bytes, str]:
    registry = CollectorRegistry()

    users = GaugeMetricFamily("whisperx_users_total", "Total users")
    jobs = GaugeMetricFamily("whisperx_jobs_total", "Jobs by status", labels=["status"])
    oldest = GaugeMetricFamily(
        "whisperx_job_oldest_age_seconds",
        "Age of the oldest waiting job (pending/queued, since creation) or running job "
        "(since its start); 0 if there is none",
        labels=["state"],
    )
    time_limit = GaugeMetricFamily(
        "whisperx_job_time_limit_seconds", "Hard time limit per job (Celery task_time_limit)"
    )
    queue = GaugeMetricFamily(
        "whisperx_celery_queue_length", "Job messages waiting in the broker queue"
    )
    unacked = GaugeMetricFamily(
        "whisperx_celery_unacked_messages",
        "Job messages a worker holds unacknowledged (running or fetched jobs)",
    )

    async with AsyncSessionLocal() as db:
        users.add_metric(
            [], float((await db.execute(select(func.count()).select_from(User))).scalar_one())
        )
        rows = (await db.execute(select(Job.status, func.count()).group_by(Job.status))).all()
        waiting_since, running_since = (
            await db.execute(
                select(
                    func.min(Job.created_at).filter(Job.status.in_(_WAITING)),
                    func.min(Job.started_at).filter(Job.status == JobStatus.running),
                ).where(Job.status.in_((*_WAITING, JobStatus.running)))
            )
        ).one()
        running = (
            (await db.execute(select(Job.id).where(Job.status == JobStatus.running)))
            .scalars()
            .all()
        )

    # Every status is exported, 0 if absent: the alert rules compare against 0.
    counts = dict.fromkeys(JobStatus, 0) | dict(rows)
    for status, count in counts.items():
        jobs.add_metric([status.value], float(count))
    now = datetime.now(UTC)
    for state, since in (("waiting", waiting_since), ("running", running_since)):
        oldest.add_metric([state], max((now - since).total_seconds(), 0.0) if since else 0.0)
    time_limit.add_metric([], float(celery_app.conf.task_time_limit))

    # Broker view. If Redis is unreachable the scrape fails, as it does without
    # Postgres (alert SkriptorApiDown). Skriptor never sets a message priority, so
    # all messages sit in the base list (kombu adds suffixed lists per priority).
    async with aioredis.from_url(
        settings.celery_broker_url, socket_connect_timeout=5, socket_timeout=5
    ) as broker:
        queue.add_metric([], float(await broker.llen(QUEUE)))
        unacked.add_metric([], float(await broker.hlen(UNACKED_KEY)))

    families = [users, jobs, oldest, time_limit, queue, unacked]
    # Running without a run lease = the worker is gone (see app/transcription/lease.py).
    try:
        held = await pubsub_redis().exists(*(lease_key(str(i)) for i in running)) if running else 0
    except RedisError:
        pass  # leave the gauge out rather than fail the whole scrape
    else:
        stuck = GaugeMetricFamily(
            "whisperx_jobs_stuck", "Running jobs whose worker no longer holds the run lease"
        )
        stuck.add_metric([], float(len(running) - held))
        families.append(stuck)

    registry.register(_Static(families))
    registry.register(REQUEST_DURATION)
    return generate_latest(registry), CONTENT_TYPE_LATEST


class _Static:
    def __init__(self, families):
        self._families = families

    def collect(self):
        return iter(self._families)


class RequestMetricsMiddleware:
    """Pure ASGI middleware: times every HTTP request until its response is fully
    sent. The route label is the matched route TEMPLATE, never the raw path (no job
    ids, bounded label values), and "unmatched" when no route matched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500  # kept if the app raises before a response starts

        async def send_with_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_status)
        finally:
            # The router stores the matched route in the scope dict it shares with us.
            route = route_template(scope) or "unmatched"
            method = scope["method"] if scope["method"] in _METHODS else "OTHER"
            REQUEST_DURATION.labels(method, route, f"{status // 100}xx").observe(
                time.perf_counter() - start
            )
