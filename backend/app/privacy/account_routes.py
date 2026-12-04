"""Self-service rights of a signed-in account: data export (Art. 15/20), account
deletion (Art. 17) and preferences (the completion e-mails, T87-12).

Deletion (decision D9) is immediate and cannot be undone. It needs:

- the account's e-mail address, typed as confirmation;
- a re-authentication (app/auth/reauth.py): the password for local accounts,
  plus a TOTP code when 2FA is on; for SSO accounts a sign-in at the identity
  provider that is at most 15 minutes old (``403`` with ``X-Reason:
  reauth-required`` otherwise; the SPA then sends the person through
  ``/auth/oidc/login?reauth=1``);
- that another enabled admin remains when an admin deletes itself (``409``).

It runs the shared two-phase erasure (app/privacy/erasure.py): ``200`` with
``status: deleted`` when everything is gone, ``202`` with ``status: pending``
while a worker still holds one of the account's jobs (the account is locked
out at once; the worker or the maintenance service finishes it). Both end every
session and clear the cookies; SSO sessions get the identity provider's logout
URL. The account at the identity provider stays (decision D10).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import DATA_EXPORTED, audit_meta, record_audit
from app.auth.deps import active_user, current_session, require_csrf
from app.auth.reauth import sso_reauth_fresh, verify_local_reauth
from app.auth.service import normalize_email
from app.config import settings
from app.db import get_db
from app.models import AppRole, IdentityProvider, User
from app.privacy import erasure, export
from app.security import csrf
from app.security.ratelimit import enforce_user_rate
from app.security.sessions import SessionData, clear_session_cookie

router = APIRouter(tags=["account"], prefix="/account")


class ExportLink(BaseModel):
    """A single-use link to the archive (GET within ``expires_in`` seconds)."""

    url: str
    expires_in: int


class AccountDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=320)
    # Local accounts: the current password, and the TOTP code when 2FA is on.
    password: str | None = Field(default=None, max_length=1024)
    totp_code: str | None = Field(default=None, max_length=16)


class AccountDeleteResponse(BaseModel):
    status: Literal["deleted", "pending"]
    # pending: why the erasure is not finished yet (app/privacy/erasure.py)
    reason: erasure.PendingReason | None = None
    # SSO: end the session at the identity provider too (the SPA follows it).
    logout_url: str | None = None


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Der Export-Link ist abgelaufen oder ungültig. Bitte erneut anfordern.",
    )


def _last_admin() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Du bist der letzte aktive Admin. Ernenne zuerst einen weiteren Admin.",
    )


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # E-mail when a transcription has finished (sent only when SMTP is configured).
    notify_on_completion: bool | None = None


class Preferences(BaseModel):
    notify_on_completion: bool


# ---- Preferences --------------------------------------------------------------------
@router.patch("/preferences", response_model=Preferences)
async def update_preferences(
    payload: PreferencesUpdate,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> Preferences:
    if payload.notify_on_completion is not None:
        user.notify_on_completion = payload.notify_on_completion
        await db.commit()
    return Preferences(notify_on_completion=user.notify_on_completion)


# ---- Export -------------------------------------------------------------------------
@router.post("/export", response_model=ExportLink)
async def request_export(
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
) -> ExportLink:
    await enforce_user_rate(
        "export", user.id, export.EXPORT_RATE_PER_HOUR, detail=export.EXPORT_RATE_DETAIL
    )
    token = await export.issue_token(requester=user.id, subject=user.id)
    return ExportLink(
        url=f"{settings.base_path}/api/account/export/{token}",
        expires_in=export.EXPORT_TOKEN_TTL,
    )


@router.get("/export/{token}", response_class=StreamingResponse)
async def download_export(
    request: Request,
    token: str = Path(max_length=128),
    user: User = Depends(active_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    grant = await export.redeem_token(token)
    if grant is None or grant.requester != str(user.id) or grant.subject != str(user.id):
        raise _not_found()
    bundle = await export.collect(db, user.id)
    if bundle is None:
        raise _not_found()
    await record_audit(
        event_type=DATA_EXPORTED,
        actor_user_id=user.id,
        request=request,
        detail={"by": "self", **bundle.counts},
    )
    # The body only reads object storage: hand the connection back before streaming.
    await db.close()
    return export.response(bundle)


# ---- Deletion -----------------------------------------------------------------------
async def _another_enabled_admin(db: AsyncSession, user: User) -> bool:
    count = (
        await db.execute(
            select(func.count())
            .select_from(User)
            .where(
                User.app_role == AppRole.admin,
                User.disabled.is_(False),
                User.deletion_requested_at.is_(None),
                User.id != user.id,
            )
        )
    ).scalar_one()
    return count > 0


@router.delete(
    "",
    response_model=AccountDeleteResponse,
    responses={202: {"model": AccountDeleteResponse}},
)
async def delete_account(
    request: Request,
    payload: AccountDeleteRequest,
    session: tuple[str, SessionData] = Depends(current_session),
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    _, data = session
    if normalize_email(payload.email) != normalize_email(user.email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Die E-Mail-Adresse stimmt nicht mit diesem Konto überein",
        )
    # Before the re-authentication, so nobody signs in again only to be refused.
    if user.app_role == AppRole.admin and not await _another_enabled_admin(db, user):
        raise _last_admin()

    logout_url: str | None = None
    if user.identity_provider == IdentityProvider.local:
        if not payload.password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Bitte gib zur Bestätigung dein Passwort ein",
            )
        await verify_local_reauth(
            request,
            user,
            password=payload.password,
            totp_code=payload.totp_code,
            action="account_delete",
        )
    elif not settings.oidc_enabled:
        # No way to re-authenticate at the IdP; an admin can delete the account.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Single Sign-On ist abgeschaltet. Bitte wende dich an die Administration.",
            headers={"X-Reason": "reauth-unavailable"},
        )
    elif not sso_reauth_fresh(data):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bitte melde dich zur Bestätigung erneut an.",
            headers={"X-Reason": "reauth-required"},
        )
    else:
        from app.auth.oidc import build_logout_url

        logout_url = build_logout_url(data.oidc.id_token if data.oidc else None)

    user_id = user.id
    meta = audit_meta(request)
    # The storage work happens in the threadpool; hand the connection back first.
    await db.close()
    try:
        result = await run_in_threadpool(
            erasure.erase_user, user_id, by="self", actor_id=user_id, meta=meta
        )
    except erasure.LastActiveAdmin:
        raise _last_admin() from None
    except erasure.UserNotFound:
        # Erased in the meantime (another tab, an admin): the outcome is the same.
        result = erasure.ErasureResult(done=True)

    body = AccountDeleteResponse(
        status="deleted" if result.done else "pending",
        reason=None if result.done else result.reason,
        logout_url=logout_url,
    )
    response = JSONResponse(
        status_code=status.HTTP_200_OK if result.done else status.HTTP_202_ACCEPTED,
        content=body.model_dump(),
    )
    # Phase 1 ended every session server-side; drop the cookies of this browser.
    clear_session_cookie(response)
    csrf.clear_csrf_cookie(response)
    return response
