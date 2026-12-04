"""Re-authentication inside a session, for actions a hijacked session alone must
not be able to take (change the password, 2FA on/off, delete the account).

Local accounts prove the password again (and the TOTP code, where 2FA is on).
The checks obey the login limits, so a hijacked session is no unthrottled
guessing oracle: the per-IP budget counts each attempt up front (refunded once
the secret is proven), a locked account is refused before any check, and every
failure counts on the account lockout shared with the login. As in the login,
the lock is read before the check and a failure counted after it, so attempts
already in flight when the threshold is reached can each still be decided
(accepted race).

SSO accounts prove a recent sign-in at the identity provider instead: the
``auth_time`` of the ID token (when the person actually authenticated there,
not when the token was issued) must be at most ``SSO_REAUTH_MAX_AGE`` old. The
SPA gets a fresh one with ``/auth/oidc/login?reauth=1``, which asks the IdP for
a new login (``prompt=login``, ``max_age=0``); a silent redirect on a live IdP
session keeps the old ``auth_time`` and does not count.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from fastapi import HTTPException, Request, status

from app.audit import LOGIN_LOCKED, REAUTH_FAILURE, email_detail, record_audit
from app.models import User
from app.security.passwords import verify_password_async
from app.security.ratelimit import (
    enforce_login_rate,
    is_account_locked,
    record_failed_login,
    refund_login_rate,
)
from app.security.sessions import SessionData
from app.security.totp import consume_code, decrypt_secret

# How long an SSO sign-in counts as recent for a sensitive action.
SSO_REAUTH_MAX_AGE = 15 * 60


def account_locked() -> HTTPException:
    # A factory, not a shared instance (see auth/routes.py, _invalid_creds).
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Konto vorübergehend gesperrt. Bitte später erneut versuchen.",
    )


async def reauth_guard(request: Request, user: User, action: str) -> None:
    """Before a password/code check inside a session: per-IP budget and lockout."""
    await enforce_login_rate(request)
    if await is_account_locked(user.email):
        await record_audit(
            event_type=LOGIN_LOCKED,
            actor_user_id=user.id,
            request=request,
            detail={**email_detail(user.email), "action": action},
        )
        raise account_locked()


async def reauth_failed(request: Request, user: User, action: str, reason: str) -> None:
    # A success inside the session does not reset the counter (only a full login
    # does): 2FA activation is passable with the secret the session just obtained.
    await record_failed_login(user.email)
    await record_audit(
        event_type=REAUTH_FAILURE,
        actor_user_id=user.id,
        request=request,
        detail={**email_detail(user.email), "action": action, "reason": reason},
    )


async def verify_local_reauth(
    request: Request, user: User, *, password: str, totp_code: str | None, action: str
) -> None:
    """Password, and with 2FA on also a (single-use) TOTP code, like the login.
    Raises 429 (limits), 400 (wrong password or code; X-Reason totp-required
    when the code is missing or wrong)."""
    await reauth_guard(request, user, action)
    if not user.password_hash or not await verify_password_async(password, user.password_hash):
        await reauth_failed(request, user, action, "bad_password")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Passwort ist falsch")
    # Password proven: give the per-IP hit back (code guessing stays under the lockout).
    await refund_login_rate(request)
    if user.totp_enabled:
        secret = decrypt_secret(user.totp_secret_enc) if user.totp_secret_enc else ""
        if not totp_code or not secret or not await consume_code(str(user.id), secret, totp_code):
            await reauth_failed(request, user, action, "totp")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="2FA-Code erforderlich oder ungültig",
                headers={"X-Reason": "totp-required"},
            )


def sso_reauth_until(data: SessionData) -> datetime | None:
    """Until when the SSO sign-in of this session counts as recent; None for a
    session without a known IdP authentication time (local, or older sessions)."""
    if data.auth_method != "keycloak" or data.auth_time is None:
        return None
    return datetime.fromtimestamp(data.auth_time + SSO_REAUTH_MAX_AGE, tz=UTC)


def sso_reauth_fresh(data: SessionData, *, now: float | None = None) -> bool:
    if data.auth_method != "keycloak" or data.auth_time is None:
        return False
    now = time.time() if now is None else now
    return now - SSO_REAUTH_MAX_AGE <= data.auth_time <= now + 60
