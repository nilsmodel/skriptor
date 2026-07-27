"""Prometheus metrics. Exposed at /api/metrics but blocked at the edge (Caddy);
Prometheus scrapes the API directly over the internal network."""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.models import Job, User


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

    registry.register(_Static([users, jobs]))
    return generate_latest(registry), CONTENT_TYPE_LATEST


class _Static:
    def __init__(self, families):
        self._families = families

    def collect(self):
        return iter(self._families)
