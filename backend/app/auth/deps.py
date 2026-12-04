"""FastAPI auth dependencies: session, current user, RBAC guards, CSRF.

Authorization is ALWAYS derived server-side from the persisted user record, never
from client-supplied claims. Default-deny.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import get_user_by_id
from app.config import settings
from app.db import get_db
from app.models import AppRole, ApprovalStatus, User
from app.security import csrf
from app.security.sessions import (
    SessionData,
    destroy_session_by_sid,
    get_session,
    touch_session,
)


# Factories, not shared instances: re-raising one exception object chains every
# request's frames (and the session data in their locals) onto its __traceback__.
def _unauth() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Nicht angemeldet")


def _forbidden() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Keine Berechtigung")


def _csrf_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="CSRF-Prüfung fehlgeschlagen"
    )


def _must_change() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Passwortänderung erforderlich",
        headers={"X-Reason": "password-change-required"},
    )


async def current_session(request: Request) -> tuple[str, SessionData]:
    result = await get_session(request)
    if result is None:
        raise _unauth()
    sid, data = result

    # SSO-only operation: password sessions issued before LOCAL_LOGIN_ENABLED was
    # switched off end on their next request instead of running out their TTL.
    if data.auth_method == "local" and not settings.local_login_active:
        await destroy_session_by_sid(sid, data.user_id)
        raise _unauth()

    # Tie the app session to the Keycloak session: if tokens can no longer be
    # refreshed, force re-authentication.
    if data.auth_method == "keycloak":
        from app.auth.oidc import ensure_valid_oidc

        if not await ensure_valid_oidc(sid, data):
            await destroy_session_by_sid(sid, data.user_id)
            raise _unauth()

    await touch_session(sid, data)  # sliding-window renewal
    return sid, data


async def current_user(
    session: tuple[str, SessionData] = Depends(current_session),
    db: AsyncSession = Depends(get_db),
) -> User:
    _, data = session
    user = await get_user_by_id(db, data.user_id)
    # An account being erased is off limits like a disabled one.
    if user is None or user.disabled or user.deletion_requested_at is not None:
        raise _unauth()
    return user


def _pending_approval() -> HTTPException:
    # A new instance per request: a shared one would chain every request's frames
    # onto its __traceback__.
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="pending_approval",
        headers={"X-Reason": "pending-approval"},
    )


async def approved_user(user: User = Depends(current_user)) -> User:
    """An account an admin has let in (pilot mode, app/auth/approval.py). A waiting
    account gets ``403 pending_approval`` everywhere except the few routes that
    use ``current_user``/``current_session`` directly: /auth/me, /auth/csrf and
    /auth/logout (tests/test_pilot_mode.py keeps that list closed)."""
    if user.approval_status != ApprovalStatus.approved:
        raise _pending_approval()
    return user


async def active_user(user: User = Depends(approved_user)) -> User:
    """A fully usable account — blocks access while a password change is pending."""
    if user.must_change_password:
        raise _must_change()
    return user


def require_role(*roles: AppRole) -> Callable[..., Awaitable[User]]:
    async def _dep(user: User = Depends(active_user)) -> User:
        if user.app_role not in roles:
            raise _forbidden()
        return user

    return _dep


require_admin = require_role(AppRole.admin)


async def require_csrf(
    request: Request,
    session: tuple[str, SessionData] = Depends(current_session),
) -> None:
    if request.method in csrf.SAFE_METHODS:
        return
    sid, data = session
    if not csrf.validate(request, sid, data.csrf_secret, data.csrf_key_version):
        raise _csrf_failed()
