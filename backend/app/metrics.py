"""Prometheus metrics. Exposed at /api/metrics but blocked at the edge (Caddy);
Prometheus scrapes the API directly over the internal network."""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.models import Job, JobStatus, User
from app.redis_client import pubsub_redis
from app.transcription.lease import lease_key


async def render_metrics() -> tuple[bytes, str]:
    registry = CollectorRegistry()

    users = GaugeMetricFamily("whisperx_users_total", "Total users")
    jobs = GaugeMetricFamily("whisperx_jobs_total", "Jobs by status", labels=["status"])

    async with AsyncSessionLocal() as db:
        users.add_metric(
            [], float((await db.execute(select(func.count()).select_from(User))).scalar_one())
        )
        rows = (await db.execute(select(Job.status, func.count()).group_by(Job.status))).all()
        for status, count in rows:
            jobs.add_metric([status.value], float(count))
        running = (
            (await db.execute(select(Job.id).where(Job.status == JobStatus.running)))
            .scalars()
            .all()
        )

    families = [users, jobs]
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
    return generate_latest(registry), CONTENT_TYPE_LATEST


class _Static:
    def __init__(self, families):
        self._families = families

    def collect(self):
        return iter(self._families)
