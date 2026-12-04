"""Authentication routes: local login/logout, session info, password & TOTP.

OIDC (Keycloak) routes are added by app.auth.oidc_routes (mounted below).
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import (
    LOGIN_FAILURE,
    LOGIN_LOCKED,
    LOGIN_SUCCESS,
    LOGOUT,
    PASSWORD_CHANGED,
    REAUTH_FAILURE,
    TOTP_DISABLED,
    TOTP_ENABLED,
    record_audit,
)
from app.auth.deps import active_user, current_session, current_user, require_csrf
from app.auth.schemas import (
    AuthConfig,
    ChangePasswordRequest,
    LocalLoginRequest,
    MeResponse,
    TOTPDisableRequest,
    TOTPEnableRequest,
    TOTPSetupResponse,
)
from app.auth.service import get_user_by_email, normalize_email
from app.config import settings
from app.db import get_db
from app.models import AppRole, IdentityProvider, User
from app.privacy import policy
from app.runtime_settings import get_effective_retention
from app.security import csrf
from app.security.passwords import (
    hash_password,
    hash_password_async,
    needs_rehash,
    validate_password_policy,
    verify_password_async,
)
from app.security.ratelimit import (
    enforce_login_rate,
    is_account_locked,
    record_failed_login,
    refund_login_rate,
    reset_failed_login,
)
from app.security.sessions import (
    clear_session_cookie,
    create_session,
    destroy_all_user_sessions,
    destroy_session_by_sid,
    revoke_presented_session,
)
from app.security.totp import (
    consume_code,
    decrypt_secret,
    encrypt_secret,
    generate_secret,
    provisioning_uri,
)

router = APIRouter(tags=["auth"])

# Precomputed hash to equalize timing when an account does not exist (anti-enumeration).
# Hashed once at import (before serving), then verified through verify_password_async
# like a real hash, so CPU cost and limiter queueing match the known-user path.
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")


# Factories, not shared instances: re-raising one exception object chains every
# request's frames (and the passwords in their locals) onto its __traceback__.
def _invalid_creds() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="E-Mail oder Passwort ungültig"
    )


def _account_locked() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Konto vorübergehend gesperrt. Bitte später erneut versuchen.",
    )


async def _me(db: AsyncSession, user: User, auth_method: str) -> MeResponse:
    inactive_after = policy.inactive_deletion_date(
        await get_effective_retention(db),
        last_activity_at=user.last_activity_at,
        is_admin=user.app_role == AppRole.admin,
        disabled=user.disabled,
        deletion_pending=user.deletion_requested_at is not None,
    )
    return MeResponse(
        id=str(user.id),
        email=user.email,
        display_name=user.display_name,
        role=user.app_role,
        auth_method=auth_method,
        must_change_password=user.must_change_password,
        totp_enabled=user.totp_enabled,
        notify_on_completion=user.notify_on_completion,
        inactive_deletion_after=inactive_after,
    )


def _issue_csrf(
    response: Response, sid: str, csrf_secret: str, version: int = csrf.CSRF_KEY_VERSION
) -> str:
    token = csrf.make_token(sid, csrf_secret, version)
    csrf.set_csrf_cookie(response, token)
    return token


@router.get("/auth/config", response_model=AuthConfig)
async def auth_config() -> AuthConfig:
    return AuthConfig(
        oidc_enabled=settings.oidc_enabled,
        oidc_display_name=settings.oidc_display_name,
        local_login_enabled=settings.local_login_active,
    )


@router.get("/auth/csrf")
async def get_csrf(
    response: Response,
    session: tuple[str, object] = Depends(current_session),
) -> dict[str, str]:
    sid, data = session
    # The token must match the key version of this session (see csrf.CSRF_KEY_VERSION).
    token = _issue_csrf(response, sid, data.csrf_secret, data.csrf_key_version)  # type: ignore[attr-defined]
    return {"csrf_token": token}


@router.post("/auth/login", response_model=MeResponse)
async def local_login(
    request: Request,
    response: Response,
    payload: LocalLoginRequest,
    db: AsyncSession = Depends(get_db),
    _rate: None = Depends(enforce_login_rate),
) -> MeResponse:
    # SSO-only operation (LOCAL_LOGIN_ENABLED=false): no password is checked at all.
    if not settings.local_login_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Lokale Anmeldung ist deaktiviert"
        )
    email = normalize_email(payload.email)

    if await is_account_locked(email):
        await record_audit(event_type=LOGIN_LOCKED, request=request, detail={"email": email})
        raise _account_locked()

    user = await get_user_by_email(db, email)

    # Reject (with equalized timing) unknown accounts and non-local identities.
    if user is None or user.identity_provider != IdentityProvider.local or not user.password_hash:
        await verify_password_async(payload.password, _DUMMY_HASH)
        await record_failed_login(email)
        await record_audit(
            event_type=LOGIN_FAILURE,
            request=request,
            detail={"email": email, "reason": "no_local_user"},
        )
        raise _invalid_creds()

    valid = await verify_password_async(payload.password, user.password_hash)
    # A disabled account, or one being erased, answers exactly like a wrong password
    # (same 401, lockout count, no per-IP refund, same cost: a rehash only runs after
    # a full login), so the response never confirms a correct password; only the
    # audit log keeps the real reason.
    pending_erasure = user.deletion_requested_at is not None
    if not valid or user.disabled or pending_erasure:
        reason = "bad_password"
        if valid:
            reason = "deletion_pending" if pending_erasure else "disabled"
        await record_failed_login(email)
        await record_audit(
            event_type=LOGIN_FAILURE,
            actor_user_id=user.id,
            request=request,
            detail={"email": email, "reason": reason},
        )
        raise _invalid_creds()

    # Password proven: give the per-IP hit back, so only failed guesses use up the
    # budget shared behind a NAT/proxy (TOTP guessing stays under the account lockout).
    await refund_login_rate(request)

    amr = ["pwd"]
    if user.totp_enabled:
        secret = decrypt_secret(user.totp_secret_enc) if user.totp_secret_enc else ""
        if not payload.totp_code or not await consume_code(str(user.id), secret, payload.totp_code):
            await record_failed_login(email)
            await record_audit(
                event_type=LOGIN_FAILURE,
                actor_user_id=user.id,
                request=request,
                detail={"email": email, "reason": "totp"},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="2FA-Code erforderlich oder ungültig",
                headers={"X-Reason": "totp-required"},
            )
        amr.append("otp")

    # Success — rehash if parameters changed, reset lockout, stamp login + activity.
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password_async(payload.password)
    now = datetime.now(UTC)
    user.last_login_at = now
    user.last_activity_at = now
    await db.commit()
    await reset_failed_login(email)

    # A sid this browser held before (another account's, or a leaked copy) must not
    # outlive a fresh login: revoke it server-side before issuing the new one.
    await revoke_presented_session(request)
    sid, data = await create_session(response, user_id=str(user.id), auth_method="local", amr=amr)
    _issue_csrf(response, sid, data.csrf_secret)
    await record_audit(event_type=LOGIN_SUCCESS, actor_user_id=user.id, request=request)
    return await _me(db, user, "local")


@router.get("/auth/me", response_model=MeResponse)
async def me(
    session: tuple[str, object] = Depends(current_session),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    _, data = session
    return await _me(db, user, data.auth_method)  # type: ignore[attr-defined]


@router.post("/auth/logout", status_code=status.HTTP_200_OK)
async def logout(
    request: Request,
    response: Response,
    session: tuple[str, object] = Depends(current_session),
    _csrf: None = Depends(require_csrf),
) -> dict[str, str | None]:
    sid, data = session
    logout_url: str | None = None
    # RP-initiated logout for OIDC sessions (SPA follows the returned URL).
    if data.auth_method == "keycloak" and settings.oidc_enabled:  # type: ignore[attr-defined]
        from app.auth.oidc import build_logout_url

        logout_url = build_logout_url(data.oidc.id_token if data.oidc else None)  # type: ignore[attr-defined]

    await destroy_session_by_sid(sid, data.user_id)  # type: ignore[attr-defined]
    clear_session_cookie(response)
    csrf.clear_csrf_cookie(response)
    await record_audit(event_type=LOGOUT, actor_user_id=data.user_id, request=request)  # type: ignore[attr-defined]
    return {"logout_url": logout_url}


# ---- Password / TOTP checks inside a session ------------------------------
# They obey the login limits, so a hijacked session is no unthrottled guessing
# oracle: the per-IP budget counts each attempt up front (refunded once the secret
# is proven), a locked account is refused before any check, and every failure
# counts on the account lockout shared with the login. As in the login, the lock is
# read before the check and a failure counted after it, so attempts already in
# flight when the threshold is reached can each still be decided (accepted race).
async def _reauth_guard(request: Request, user: User, action: str) -> None:
    await enforce_login_rate(request)
    if await is_account_locked(user.email):
        await record_audit(
            event_type=LOGIN_LOCKED,
            actor_user_id=user.id,
            request=request,
            detail={"email": user.email, "action": action},
        )
        raise _account_locked()


async def _reauth_failed(request: Request, user: User, action: str, reason: str) -> None:
    # A success inside the session does not reset the counter (only a full login
    # does): 2FA activation is passable with the secret the session just obtained.
    await record_failed_login(user.email)
    await record_audit(
        event_type=REAUTH_FAILURE,
        actor_user_id=user.id,
        request=request,
        detail={"email": user.email, "action": action, "reason": reason},
    )


@router.post("/auth/change-password", response_model=MeResponse)
async def change_password(
    request: Request,
    response: Response,
    payload: ChangePasswordRequest,
    user: User = Depends(current_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    if user.identity_provider != IdentityProvider.local or not user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Passwortänderung nur für lokale Konten möglich",
        )
    await _reauth_guard(request, user, "change_password")
    if not await verify_password_async(payload.current_password, user.password_hash):
        await _reauth_failed(request, user, "change_password", "bad_password")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Aktuelles Passwort ist falsch"
        )
    await refund_login_rate(request)
    errors = validate_password_policy(payload.new_password)
    if errors:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=errors)

    if settings.hibp_check_enabled:
        from app.security.hibp import is_password_pwned

        if await is_password_pwned(payload.new_password):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=[
                    "Dieses Passwort taucht in bekannten Datenlecks auf. Bitte ein anderes wählen."
                ],
            )

    user.password_hash = await hash_password_async(payload.new_password)
    user.must_change_password = False
    await db.commit()

    # Invalidate every existing session, then start a fresh one for this response.
    await destroy_all_user_sessions(str(user.id))
    sid, data = await create_session(
        response, user_id=str(user.id), auth_method="local", amr=["pwd"]
    )
    _issue_csrf(response, sid, data.csrf_secret)
    await record_audit(event_type=PASSWORD_CHANGED, actor_user_id=user.id, request=request)
    return await _me(db, user, "local")


# ---- TOTP (2FA) for local accounts -------------------------------------
def _require_local(user: User) -> None:
    if user.identity_provider != IdentityProvider.local:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="2FA wird für SSO-Konten in Keycloak verwaltet",
        )


@router.post("/auth/totp/setup", response_model=TOTPSetupResponse)
async def totp_setup(
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> TOTPSetupResponse:
    _require_local(user)
    # Do not let an already-enrolled user silently rotate/disable 2FA without
    # re-authentication — they must explicitly disable it first (password + code).
    if user.totp_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="2FA ist bereits aktiv. Bitte zuerst deaktivieren.",
        )
    secret = generate_secret()
    user.totp_secret_enc = encrypt_secret(secret)
    user.totp_enabled = False  # not active until confirmed
    # Unconfirmed after a day, retention clears the secret again (app/privacy/retention.py).
    user.totp_setup_at = datetime.now(UTC)
    await db.commit()
    return TOTPSetupResponse(secret=secret, provisioning_uri=provisioning_uri(secret, user.email))


@router.post("/auth/totp/enable", response_model=MeResponse)
async def totp_enable(
    request: Request,
    payload: TOTPEnableRequest,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    _require_local(user)
    if not user.totp_secret_enc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Kein TOTP-Setup aktiv")
    await _reauth_guard(request, user, "totp_enable")
    # Re-authenticate first (a hijacked session alone must not bind a second factor;
    # a wrong password leaves the code unspent), then spend the code so it cannot be
    # replayed at login within its window.
    if not await verify_password_async(payload.password, user.password_hash):
        await _reauth_failed(request, user, "totp_enable", "bad_password")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Passwort ist falsch")
    secret = decrypt_secret(user.totp_secret_enc)
    if not await consume_code(str(user.id), secret, payload.code):
        await _reauth_failed(request, user, "totp_enable", "totp")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code ungültig")
    await refund_login_rate(request)
    user.totp_enabled = True
    user.totp_setup_at = None
    await db.commit()
    await record_audit(event_type=TOTP_ENABLED, actor_user_id=user.id, request=request)
    return await _me(db, user, "local")


@router.post("/auth/totp/disable", response_model=MeResponse)
async def totp_disable(
    request: Request,
    payload: TOTPDisableRequest,
    user: User = Depends(active_user),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    _require_local(user)
    await _reauth_guard(request, user, "totp_disable")
    if not await verify_password_async(payload.password, user.password_hash):
        await _reauth_failed(request, user, "totp_disable", "bad_password")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Passwort ist falsch")
    # Password proven: give the per-IP hit back (code guessing stays under the lockout).
    await refund_login_rate(request)
    if not (
        user.totp_secret_enc
        and await consume_code(str(user.id), decrypt_secret(user.totp_secret_enc), payload.code)
    ):
        await _reauth_failed(request, user, "totp_disable", "totp")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Code ungültig")
    user.totp_enabled = False
    user.totp_secret_enc = None
    user.totp_setup_at = None
    await db.commit()
    await record_audit(event_type=TOTP_DISABLED, actor_user_id=user.id, request=request)
    return await _me(db, user, "local")
