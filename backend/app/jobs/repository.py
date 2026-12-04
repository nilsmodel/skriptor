"""Tenant-scoped data access for jobs. Every query is filtered by user_id unless
the caller is an admin. This application-level filter is the only isolation layer:
there is no Postgres row-level security (RLS)."""

from __future__ import annotations

import uuid

from sqlalchemy import exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Job, JobStatus
from app.privacy.journal import entry_statement

_ACTIVE = (JobStatus.pending, JobStatus.queued, JobStatus.running)


class ActiveJobLimit(Exception):
    """The user already has ``max_active`` unfinished jobs."""


class UploadAlreadyUsed(Exception):
    """Another job references the same upload. One upload, one job: the source
    media is deleted when its job ends (retention), which would pull it from
    under a second job."""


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
    Raises ActiveJobLimit if ``max_active`` (> 0) unfinished jobs already exist,
    UploadAlreadyUsed if a job already references ``object_key``; a replay is
    answered before both checks.
    """

    async def _replayed() -> Job | None:
        if not idempotency_key:
            return None
        return (
            await db.execute(
                select(Job).where(Job.user_id == user_id, Job.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()

    if (existing := await _replayed()) is not None:
        return existing, False

    if max_active and await count_active_jobs(db, user_id) >= max_active:
        raise ActiveJobLimit()

    # Serialise jobs on the same upload until this transaction ends, so two
    # concurrent requests cannot both pass the check below.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"upload:{object_key}"}
    )
    if (await db.execute(select(exists().where(Job.input_key == object_key)))).scalar_one():
        # A concurrent replay of the same request created it meanwhile.
        if (existing := await _replayed()) is not None:
            return existing, False
        await db.rollback()
        raise UploadAlreadyUsed()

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
    job_id = job.id
    await db.delete(job)
    # Same transaction: a restored backup must not bring the job back for good
    # (app/privacy/journal.py).
    await db.execute(entry_statement("job", job_id))
    await db.commit()
