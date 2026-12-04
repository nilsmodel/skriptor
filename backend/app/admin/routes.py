"""Admin-only user management, including the approvals of pilot mode
(app/auth/approval.py)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import (
    DATA_EXPORTED,
    ROLE_CHANGED,
    USER_APPROVED,
    USER_DISABLED,
    USER_REJECTED,
    audit_meta,
    audit_row,
    log_audit,
    record_audit,
)
from app.auth import approval
from app.auth.deps import require_admin, require_csrf
from app.config import settings
from app.db import get_db
from app.models import AppRole, ApprovalStatus, IdentityProvider, User
from app.privacy import erasure, export, policy
from app.privacy.account_routes import ExportLink
from app.runtime_settings import get_effective_retention, pilot_mode_enabled
from app.security.ratelimit import enforce_user_rate
from app.security.sessions import destroy_all_user_sessions

router = APIRouter(tags=["admin"], prefix="/admin")


class AdminUserResponse(BaseModel):
    id: str
    email: str
    display_name: str | None
    role: AppRole
    identity_provider: IdentityProvider
    disabled: bool
    totp_enabled: bool
    created_at: datetime
    last_login_at: datetime | None
    last_activity_at: datetime | None
    # Erasure requested, not finished yet (a job was still running, or storage failed).
    deletion_pending: bool
    deletion_requested_at: datetime | None
    # Retention erases the account from then on unless it signs in (lower bound);
    # null while nothing is scheduled (never admins or disabled accounts).
    inactive_deletion_at: datetime | None = None
    # Pilot mode: pending = waits for "Freigeben"/"Ablehnen"; rejected = turned away
    # (disabled until approved).
    approval_status: ApprovalStatus = ApprovalStatus.approved


class PendingCountResponse(BaseModel):
    # Accounts waiting for approval (not counting those being erased).
    pending: int
    pilot_mode: bool


class DeletionPendingResponse(BaseModel):
    """202 of DELETE /admin/users/{id}: the account is locked out and its jobs are
    stopped, the deletion itself still waits (reasons in app/privacy/erasure.py)."""

    status: str = "pending"
    reason: erasure.PendingReason | None


class UpdateUserRequest(BaseModel):
    role: AppRole | None = None
    disabled: bool | None = None


def _to_admin_user(u: User, eff: policy.EffectiveRetention | None = None) -> AdminUserResponse:
    inactive_at = None
    if eff is not None:
        inactive_at = policy.inactive_deletion_date(
            eff,
            last_activity_at=u.last_activity_at,
            is_admin=u.app_role == AppRole.admin,
            disabled=u.disabled,
            deletion_pending=u.deletion_requested_at is not None,
        )
    return AdminUserResponse(
        id=str(u.id),
        email=u.email,
        display_name=u.display_name,
        role=u.app_role,
        identity_provider=u.identity_provider,
        disabled=u.disabled,
        totp_enabled=u.totp_enabled,
        created_at=u.created_at,
        last_login_at=u.last_login_at,
        last_activity_at=u.last_activity_at,
        deletion_pending=u.deletion_requested_at is not None,
        deletion_requested_at=u.deletion_requested_at,
        inactive_deletion_at=inactive_at,
        approval_status=u.approval_status,
    )


async def _active_admin_count(db: AsyncSession) -> int:
    return (
        await db.execute(
            select(func.count())
            .select_from(User)
            .where(
                User.app_role == AppRole.admin,
                User.disabled.is_(False),
                User.deletion_requested_at.is_(None),  # leaving, does not count
            )
        )
    ).scalar_one()


@router.get("/users", response_model=list[AdminUserResponse])
async def list_users(
    approval_status: ApprovalStatus | None = Query(default=None, alias="approval"),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[AdminUserResponse]:
    """All accounts, oldest first; ``?approval=pending`` only those waiting for approval."""
    stmt = select(User).order_by(User.created_at)
    if approval_status is not None:
        stmt = stmt.where(User.approval_status == approval_status)
    users = (await db.execute(stmt)).scalars().all()
    eff = await get_effective_retention(db)
    return [_to_admin_user(u, eff) for u in users]


@router.get("/users/pending-count", response_model=PendingCountResponse)
async def pending_approvals(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> PendingCountResponse:
    """The counter of the navigation and the user management (pilot mode)."""
    return PendingCountResponse(
        pending=await approval.pending_count(db), pilot_mode=await pilot_mode_enabled(db)
    )


@router.patch("/users/{user_id}", response_model=AdminUserResponse)
async def update_user(
    request: Request,
    user_id: str,
    payload: UpdateUserRequest,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminUserResponse:
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden"
        ) from None
    # Locked like "Freigeben"/"Ablehnen" and the erasure: a concurrent reject or
    # erasure request must not be overwritten with disabled=false.
    target = await db.get(User, uid, with_for_update=True, populate_existing=True)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden")
    # An account being erased stays disabled until the erasure has finished.
    if target.deletion_requested_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Das Konto wird gerade gelöscht"
        )
    # A rejected account comes back only through "Freigeben" (approval and enabling
    # in one audited step), never as an enabled but rejected account.
    if (
        payload.disabled is False
        and target.disabled
        and target.approval_status == ApprovalStatus.rejected
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Das Konto wurde abgelehnt. „Freigeben“ aktiviert es wieder.",
        )

    # SSO roles are owned by Keycloak and re-synced on every login (provisioning) -
    # a local change would be silently reverted, so refuse it explicitly.
    if (
        payload.role is not None
        and payload.role != target.app_role
        and target.identity_provider != IdentityProvider.local
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Die Rolle von SSO-Konten wird in Keycloak verwaltet "
                "und bei jeder Anmeldung übernommen"
            ),
        )

    # Guard against removing the last active admin / self-lockout.
    demoting = payload.role == AppRole.user and target.app_role == AppRole.admin
    disabling = (
        payload.disabled is True and not target.disabled and target.app_role == AppRole.admin
    )
    if (demoting or disabling) and await _active_admin_count(db) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Der letzte aktive Admin kann nicht herabgestuft/deaktiviert werden",
        )

    changed = {}
    if payload.role is not None and payload.role != target.app_role:
        target.app_role = payload.role
        changed["role"] = payload.role.value
    if payload.disabled is not None and payload.disabled != target.disabled:
        target.disabled = payload.disabled
        changed["disabled"] = payload.disabled

    await db.commit()

    if changed.get("disabled") or "role" in changed:
        await destroy_all_user_sessions(str(target.id))  # force re-eval of privileges
    if "role" in changed:
        await record_audit(
            event_type=ROLE_CHANGED,
            actor_user_id=admin.id,
            request=request,
            detail={"target": str(target.id), "role": changed["role"]},
        )
    if "disabled" in changed:
        await record_audit(
            event_type=USER_DISABLED,
            actor_user_id=admin.id,
            request=request,
            detail={"target": str(target.id), "disabled": changed["disabled"]},
        )
    return _to_admin_user(target, await get_effective_retention(db))


# ---- Pilot mode: approve or reject a waiting account ---------------------------------
_APPROVAL_REFUSED = {
    "deletion_pending": "Das Konto wird gerade gelöscht",
    "not_pending": "Nur Konten, die auf die Freigabe warten, können abgelehnt werden",
}


async def _decide(
    request: Request,
    user_id: str,
    *,
    admin: User,
    db: AsyncSession,
    decide: Callable[[User], bool],
    event_type: str,
) -> AdminUserResponse:
    uid = _parse_user_id(user_id)
    target = await db.get(User, uid, with_for_update=True, populate_existing=True)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden")
    try:
        changed = decide(target)
    except approval.ApprovalRefused as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=_APPROVAL_REFUSED[exc.reason]
        ) from None
    detail = {"target": str(target.id), "via": "admin"}
    if changed:
        # Same transaction: no decision without its audit row.
        db.add(
            audit_row(
                event_type=event_type,
                actor_user_id=admin.id,
                meta=audit_meta(request),
                detail=detail,
            )
        )
    await db.commit()  # also releases the row lock when nothing changed
    if changed:
        log_audit(event_type, actor_user_id=admin.id, detail=detail)
        if event_type == USER_REJECTED:
            await destroy_all_user_sessions(str(target.id))
    return _to_admin_user(target, await get_effective_retention(db))


@router.post("/users/{user_id}/approve", response_model=AdminUserResponse)
async def approve_user(
    request: Request,
    user_id: str,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminUserResponse:
    """Approve ("Freigeben"): the account may use the app (a rejected one is
    enabled again). Repeating it changes nothing."""
    return await _decide(
        request, user_id, admin=admin, db=db, decide=approval.approve, event_type=USER_APPROVED
    )


@router.post("/users/{user_id}/reject", response_model=AdminUserResponse)
async def reject_user(
    request: Request,
    user_id: str,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminUserResponse:
    """Reject ("Ablehnen"): the waiting account is disabled and signed out. Only
    for accounts that wait for approval; repeating it changes nothing."""
    return await _decide(
        request, user_id, admin=admin, db=db, decide=approval.reject, event_type=USER_REJECTED
    )


@router.delete(
    "/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={202: {"model": DeletionPendingResponse}},
)
async def delete_user(
    request: Request,
    user_id: str,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Erase an account with its jobs, files and transcripts: 204 when done, 202
    while it waits for a running job (the worker finishes it when the job ends)
    or could not reach storage. Repeating the call retries a pending erasure."""
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden"
        ) from None
    if uid == admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Selbstlöschung nicht erlaubt"
        )
    target = await db.get(User, uid)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden")
    admin_id = admin.id
    # The storage work happens in the threadpool; hand the connection back first.
    await db.close()
    try:
        result = await run_in_threadpool(
            erasure.erase_user, uid, by="admin", actor_id=admin_id, meta=audit_meta(request)
        )
    except erasure.UserNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden"
        ) from None
    except erasure.LastActiveAdmin:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Letzter Admin") from None
    if result.done:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content=DeletionPendingResponse(reason=result.reason).model_dump(),
    )


# ---- Data export of an account (Art. 15/20 requests that reach the operator) --------
# Also for disabled accounts and accounts being erased, which cannot sign in to
# export themselves. Same two steps as the account's own export (app/privacy/export.py).
def _parse_user_id(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden"
        ) from None


@router.post("/users/{user_id}/export", response_model=ExportLink)
async def request_user_export(
    user_id: str,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> ExportLink:
    uid = _parse_user_id(user_id)
    if await db.get(User, uid) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden")
    await enforce_user_rate(
        "admin-export",
        admin.id,
        export.ADMIN_EXPORT_RATE_PER_HOUR,
        detail=export.EXPORT_RATE_DETAIL,
    )
    token = await export.issue_token(requester=admin.id, subject=uid)
    return ExportLink(
        url=f"{settings.base_path}/api/admin/users/{uid}/export/{token}",
        expires_in=export.EXPORT_TOKEN_TTL,
    )


@router.get("/users/{user_id}/export/{token}", response_class=StreamingResponse)
async def download_user_export(
    request: Request,
    user_id: str,
    token: str = Path(max_length=128),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    uid = _parse_user_id(user_id)
    grant = await export.redeem_token(token)
    if grant is None or grant.requester != str(admin.id) or grant.subject != str(uid):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Der Export-Link ist abgelaufen oder ungültig. Bitte erneut anfordern.",
        )
    bundle = await export.collect(db, uid)
    if bundle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Nutzer nicht gefunden")
    await record_audit(
        event_type=DATA_EXPORTED,
        actor_user_id=admin.id,
        request=request,
        detail={"target": str(uid), "by": "admin", **bundle.counts},
    )
    await db.close()
    return export.response(bundle)
