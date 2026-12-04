"""OIDC login + callback routes (mounted only when OIDC is enabled).

The callback refuses, before any account is touched or a session exists: a
sign-in without a role from OIDC_REQUIRED_ROLES (when set; /login?error=role)
and a disabled account or one being erased (/login?error=disabled). In pilot
mode a new account starts waiting for approval (app/auth/approval.py).
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import LOGIN_FAILURE, OIDC_LOGIN, record_audit
from app.auth import approval, oidc
from app.auth.provisioning import AccountConflict, AccountDisabled, provision
from app.auth.service import get_user_by_external
from app.config import settings
from app.db import get_db
from app.logging_config import get_logger
from app.models import ApprovalStatus
from app.redis_client import session_redis
from app.security import csrf
from app.security.ratelimit import oidc_login_rate_exceeded
from app.security.sessions import create_session, revoke_presented_session

router = APIRouter(tags=["auth-oidc"])
log = get_logger(__name__)


# HttpOnly cookie binding the in-flight OIDC transaction to THIS browser
# (login-CSRF / session-fixation defense). SameSite=Lax survives the IdP redirect.
def _state_cookie_name() -> str:
    return "__Host-oidc_state" if settings.cookie_path == "/" else "wx_oidc_state"


def _spa(path: str) -> str:
    base = settings.app_public_url.rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}"


@router.get("/auth/oidc/login")
async def oidc_login(
    request: Request, return_to: str = "/", reauth: bool = False
) -> RedirectResponse:
    """Start an SSO sign-in. ``reauth=1``: ask the IdP for a new authentication
    even with a live IdP session, e.g. before the account is deleted
    (app/auth/reauth.py)."""
    # Unauthenticated and writes Redis state: cap starts per client IP.
    if await oidc_login_rate_exceeded(request):
        return RedirectResponse(_spa("/login?error=rate"), status_code=302)
    # Only allow relative return paths (open-redirect protection).
    if not return_to.startswith("/") or return_to.startswith("//"):
        return_to = "/"
    url, state = await oidc.start_login(session_redis(), return_to=return_to, reauth=reauth)
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        _state_cookie_name(),
        value=state,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path=settings.cookie_path,
    )
    return response


@router.get("/auth/oidc/callback")
async def oidc_callback(
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    if error:
        log.info("oidc_error_from_idp", error=error)
        return RedirectResponse(_spa("/login?error=oidc"), status_code=302)
    if not code or not state:
        return RedirectResponse(_spa("/login?error=oidc"), status_code=302)

    # The state must match the cookie set on the browser that started the login.
    # Compare bytes: on str, compare_digest raises TypeError for non-ASCII (a 500).
    cookie_state = request.cookies.get(_state_cookie_name())
    if not cookie_state or not secrets.compare_digest(cookie_state.encode(), state.encode()):
        return RedirectResponse(_spa("/login?error=state"), status_code=302)

    stored = await oidc.pop_state(session_redis(), state)
    if stored is None:
        return RedirectResponse(_spa("/login?error=state"), status_code=302)

    try:
        token_resp = await oidc.exchange_code(code, stored["verifier"])
        id_claims = oidc.validate_id_token(token_resp["id_token"], stored["nonce"])
        roles = oidc.extract_roles(token_resp["access_token"])
    except Exception as exc:  # noqa: BLE001
        log.warning("oidc_token_validation_failed", error=str(exc))
        return RedirectResponse(_spa("/login?error=token"), status_code=302)

    if not oidc.has_required_role(roles):
        # OIDC_REQUIRED_ROLES: no account is created or synced. The audit row names
        # an existing account by its id only, a new identity not at all.
        known = await get_user_by_external(db, id_claims["iss"], id_claims["sub"])
        await record_audit(
            event_type=LOGIN_FAILURE,
            actor_user_id=known.id if known else None,
            request=request,
            detail={"reason": "role_missing", "auth_method": "keycloak"},
        )
        return RedirectResponse(_spa("/login?error=role"), status_code=302)

    try:
        result = await provision(
            db,
            issuer=id_claims["iss"],
            subject=id_claims["sub"],
            email=id_claims.get("email"),
            email_verified=bool(id_claims.get("email_verified", False)),
            roles=roles,
        )
    except AccountConflict:
        return RedirectResponse(_spa("/login?error=email_conflict"), status_code=302)
    except AccountDisabled as exc:
        # Refuse before any session exists (current_user would only reject it on
        # the next request, after an oidc_login entry).
        await record_audit(
            event_type=LOGIN_FAILURE,
            actor_user_id=exc.user_id,
            request=request,
            detail={"reason": "disabled", "auth_method": "keycloak"},
        )
        return RedirectResponse(_spa("/login?error=disabled"), status_code=302)

    user = result.user
    if result.created and user.approval_status == ApprovalStatus.pending:
        # Pilot mode: tell the admins (after the response, if SMTP is configured).
        background.add_task(approval.notify_admins_of_request)

    tokens = oidc.tokens_from_response(token_resp)
    auth_time = oidc.auth_time_from_claims(id_claims)
    if stored.get("reauth") and (
        auth_time is None or auth_time < float(stored.get("started_at", 0)) - 60
    ):
        # The IdP ignored prompt=login/max_age=0 (e.g. reused its session). A normal
        # sign-in all the same; the session's auth_time stays old, so the action that
        # asked for the re-authentication is still refused.
        log.warning("oidc_reauth_not_confirmed", has_auth_time=auth_time is not None)
    response = RedirectResponse(_spa(stored.get("return_to", "/")), status_code=302)
    await revoke_presented_session(request)  # an older sid must not outlive this login
    sid, data = await create_session(
        response,
        user_id=str(user.id),
        auth_method="keycloak",
        amr=["oidc"],
        oidc=tokens,
        auth_time=auth_time,
    )
    csrf.set_csrf_cookie(response, csrf.make_token(sid, data.csrf_secret))
    # Clear it with the attributes it was set with: browsers ignore a __Host- cookie
    # without Secure, so the deletion would silently fail in multi-host mode.
    response.delete_cookie(
        _state_cookie_name(),
        path=settings.cookie_path,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    await record_audit(event_type=OIDC_LOGIN, actor_user_id=user.id, request=request)
    return response
