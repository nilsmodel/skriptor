"""Tenant-scoped data access for jobs. Every query is filtered by user_id unless
the caller is an admin. This application-level filter is the only isolation layer:
there is no Postgres row-level security (RLS)."""

from __future__ import annotations

import uuid

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Job, JobStatus

_ACTIVE = (JobStatus.pending, JobStatus.queued, JobStatus.running)


class ActiveJobLimit(Exception):
    """The user already has ``max_active`` unfinished jobs."""


async def count_active_jobs(db: AsyncSession, user_id: uuid.UUID) -> int:
    stmt = (
        select(func.count()).select_from(Job).where(Job.user_id == user_id, Job.status.in_(_ACTIVE))
    )
    return (await db.execute(stmt)).scalar_one()


async def create_job(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    object_key: str,
    original_filename: str | None,
    params: dict,
    idempotency_key: str | None,
    max_active: int = 0,
) -> tuple[Job, bool]:
    """Create a job (or return an existing one for the same idempotency key).

    Returns (job, created) where ``created`` is False on an idempotent replay.
    Raises ActiveJobLimit if ``max_active`` (> 0) unfinished jobs already exist;
    a replay is answered before that check.
    """
    if idempotency_key:
        existing = (
            await db.execute(
                select(Job).where(Job.user_id == user_id, Job.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

    if max_active and await count_active_jobs(db, user_id) >= max_active:
        raise ActiveJobLimit()

    job = Job(
        user_id=user_id,
        original_filename=original_filename,
        status=JobStatus.pending,
        params=params,
        input_key=object_key,
        idempotency_key=idempotency_key,
        progress=0,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job, True


async def get_job(
    db: AsyncSession, job_id: str | uuid.UUID, *, user_id: uuid.UUID, is_admin: bool
) -> Job | None:
    if isinstance(job_id, str):
        try:
            job_id = uuid.UUID(job_id)
        except ValueError:
            return None
    stmt = select(Job).options(selectinload(Job.artifacts)).where(Job.id == job_id)
    if not is_admin:
        stmt = stmt.where(Job.user_id == user_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def list_jobs(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    is_admin: bool,
    limit: int = 50,
    offset: int = 0,
    status: JobStatus | None = None,
    all_users: bool = False,
) -> tuple[list[Job], int]:
    filters = []
    if not (is_admin and all_users):
        filters.append(Job.user_id == user_id)
    if status is not None:
        filters.append(Job.status == status)

    base = select(Job).options(selectinload(Job.artifacts))
    count_stmt = select(func.count()).select_from(Job)
    for f in filters:
        base = base.where(f)
        count_stmt = count_stmt.where(f)

    total = (await db.execute(count_stmt)).scalar_one()
    rows = (
        (await db.execute(base.order_by(Job.created_at.desc()).limit(limit).offset(offset)))
        .scalars()
        .all()
    )
    return list(rows), total


async def mark_queued(db: AsyncSession, job: Job, celery_task_id: str) -> None:
    job.status = JobStatus.queued
    job.celery_task_id = celery_task_id
    await db.commit()


async def media_shared(db: AsyncSession, job: Job) -> bool:
    """Another job references the same upload (its source media must stay)."""
    stmt = select(
        exists().where(Job.input_key == job.input_key, Job.id != job.id, Job.user_id == job.user_id)
    )
    return bool((await db.execute(stmt)).scalar_one())


async def delete_job(db: AsyncSession, job: Job) -> None:
    await db.delete(job)
    await db.commit()
