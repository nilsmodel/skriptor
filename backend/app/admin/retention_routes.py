"""Admin API around retention runs: preview, "run now", run history and the
bucket lifecycle status. The policy itself is read and changed through
app/admin/settings_routes.py.

Nothing here deletes or changes data: a preview only counts, and "run now" only
asks the maintenance service (app/maintenance.py) for a run, which then works in
the effective mode (a preview while retention is not active).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RETENTION_RUN_REQUESTED, record_audit
from app.auth.deps import require_admin, require_csrf
from app.db import get_db
from app.models import RetentionRun, RuntimeSettings, User
from app.privacy import policy, retention
from app.runtime_settings import ROW_ID, effective_retention, get_row

router = APIRouter(tags=["admin"], prefix="/admin/settings/retention")

# Accounts listed by a preview at most (the count covers all of them).
PREVIEW_ACCOUNT_LIMIT = 50


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The periods to evaluate, e.g. the admin form's unsaved values; omitted = the
    # configured policy. Its mode is ignored: a preview always shows what a run
    # in mode "on" would do.
    retention: policy.RetentionPolicy | None = None


class InactiveAccountOut(BaseModel):
    id: str
    email: str
    last_activity_at: datetime


class PreviewResponse(BaseModel):
    computed_at: datetime
    # Per step (app/privacy/retention.py): stale_jobs and erasures_pending run in
    # every mode; the others are the time-based steps, as if the mode were "on".
    counts: dict[str, int]
    # Sum of the time-based counts that delete or change data (bytes excluded).
    deletions: int
    # Accounts the inactivity period would erase, longest inactive first.
    inactive_accounts: list[InactiveAccountOut]
    inactive_accounts_truncated: bool


class RunRequestResponse(BaseModel):
    run_requested_at: datetime
    # The mode the run will work in ("dry_run": count only).
    effective_mode: policy.RetentionMode


class RetentionRunOut(BaseModel):
    id: str
    started_at: datetime
    finished_at: datetime | None
    trigger: str
    mode: str
    # Numbers per step, "preview" (steps that only counted), "changed",
    # "lifecycle" ({area: state}) and "incomplete"; never personal data.
    counts: dict[str, Any]
    errors: int
    error_summary: str | None


class RunsResponse(BaseModel):
    runs: list[RetentionRunOut]
    # A "run now" the maintenance service has not started yet.
    run_requested_at: datetime | None
    # Account erasures waiting for a running job or for storage.
    erasures_pending: int


class LifecycleAreaOut(BaseModel):
    area: str
    bucket: str
    days: int | None
    state: str


class LifecycleResponse(BaseModel):
    effective_mode: policy.RetentionMode
    areas: list[LifecycleAreaOut]


@router.post("/preview", response_model=PreviewResponse)
async def preview_retention(
    payload: PreviewRequest,
    _admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> PreviewResponse:
    """What a run would delete now with the given (or the configured) periods.
    Read-only, also while RETENTION_LOCKED=true. The account list is shown to the
    admin only and never logged."""
    candidate = payload.retention or effective_retention(await get_row(db)).policy
    # The request's DB connection is not needed while the counts run elsewhere.
    await db.close()
    report = await run_in_threadpool(
        retention.preview_report, candidate, account_limit=PREVIEW_ACCOUNT_LIMIT + 1
    )
    accounts = report.accounts[:PREVIEW_ACCOUNT_LIMIT]
    return PreviewResponse(
        computed_at=report.now,
        counts=report.counts,
        deletions=report.deletions,
        inactive_accounts=[
            InactiveAccountOut(id=str(a.id), email=a.email, last_activity_at=a.last_activity_at)
            for a in accounts
        ],
        inactive_accounts_truncated=len(report.accounts) > PREVIEW_ACCOUNT_LIMIT,
    )


@router.post("/run", response_model=RunRequestResponse, status_code=status.HTTP_202_ACCEPTED)
async def request_run(
    request: Request,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> RunRequestResponse:
    """Ask the maintenance service for a run now; it starts within its poll
    interval (30 s). A newer request replaces an older one that is still
    waiting, so a request made during a run leads to one more run."""
    eff = effective_retention(await get_row(db))
    requested = (
        await db.execute(
            update(RuntimeSettings)
            .where(RuntimeSettings.id == ROW_ID)
            # Not a settings change: keep updated_at ("last changed").
            .values(retention_run_requested_at=func.now(), updated_at=RuntimeSettings.updated_at)
            .returning(RuntimeSettings.retention_run_requested_at)
        )
    ).scalar_one()
    await db.commit()
    await record_audit(
        event_type=RETENTION_RUN_REQUESTED,
        actor_user_id=admin.id,
        request=request,
        detail={"mode": eff.mode},
    )
    return RunRequestResponse(run_requested_at=requested, effective_mode=eff.mode)


@router.get("/runs", response_model=RunsResponse)
async def list_runs(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=200),
) -> RunsResponse:
    rows = (
        (
            await db.execute(
                select(RetentionRun)
                .order_by(RetentionRun.started_at.desc(), RetentionRun.id)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    row = await get_row(db)
    pending = (
        await db.execute(
            select(func.count()).select_from(User).where(User.deletion_requested_at.is_not(None))
        )
    ).scalar_one()
    return RunsResponse(
        runs=[
            RetentionRunOut(
                id=str(r.id),
                started_at=r.started_at,
                finished_at=r.finished_at,
                trigger=r.trigger,
                mode=r.mode,
                counts=r.counts or {},
                errors=r.errors,
                error_summary=r.error_summary,
            )
            for r in rows
        ],
        run_requested_at=row.retention_run_requested_at,
        erasures_pending=int(pending),
    )


@router.get("/lifecycle", response_model=LifecycleResponse)
async def lifecycle_status(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> LifecycleResponse:
    """The lifecycle rule each bucket area should have and whether it has it,
    read from object storage now (``error`` when it is unreachable)."""
    eff = effective_retention(await get_row(db))
    await db.close()
    areas = await run_in_threadpool(retention.lifecycle_overview, eff)
    return LifecycleResponse(
        effective_mode=eff.mode,
        areas=[
            LifecycleAreaOut(area=a.area, bucket=a.bucket, days=a.days, state=a.state)
            for a in areas
        ],
    )
