"""Just-in-time provisioning of OIDC identities with account-takeover protection.

Identity key is (issuer, subject) — NEVER email alone (nOAuth / pre-hijacking).
An OIDC login is never auto-linked to a pre-existing account that owns the same
email (especially local admins); that is refused and surfaced to the user.

Data minimisation (decision D16): only what the app uses is taken from the IdP:
issuer, subject, the e-mail address (if verified) and the role. The display name
is not stored; one stored by an earlier version is removed at the next sign-in
(and by migration 0006).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import OIDC_PROVISIONED, USER_CREATED, audit_row, email_detail, log_audit
from app.auth.service import get_user_by_email, get_user_by_external, normalize_email
from app.config import settings
from app.logging_config import get_logger
from app.models import AppRole, IdentityProvider, User

log = get_logger(__name__)


class AccountConflict(Exception):
    """Raised when an OIDC email collides with a different existing account."""


class AccountDisabled(Exception):
    """Raised when the OIDC identity belongs to an account an admin disabled, or
    one that is being erased."""

    def __init__(self, user_id: uuid.UUID) -> None:
        super().__init__(str(user_id))
        self.user_id = user_id


def _role_for(roles: list[str]) -> AppRole:
    admin_roles = set(settings.oidc_admin_roles_list)
    return AppRole.admin if admin_roles.intersection(roles) else AppRole.user


async def provision_user(
    db: AsyncSession,
    *,
    issuer: str,
    subject: str,
    email: str | None,
    email_verified: bool,
    roles: list[str],
) -> User:
    app_role = _role_for(roles)
    # Only an IdP-VERIFIED e-mail is trusted (sync, collision check, later lookups by
    # e-mail such as create-admin). An unverified claim could be any address, so the
    # account falls back to the <subject>@sso.local placeholder instead.
    if not email_verified:
        email = None
    user = await get_user_by_external(db, issuer, subject)
    now = datetime.now(UTC)

    if user is not None:
        # A disabled account (or one being erased) gets no session, and a refused
        # login changes nothing (no role or e-mail sync, no activity stamp); the
        # caller audits the refusal.
        if user.disabled or user.deletion_requested_at is not None:
            raise AccountDisabled(user.id)
        # Sync authoritative attributes from the IdP on each login.
        user.app_role = app_role
        user.email_verified = email_verified
        user.display_name = None  # not kept for SSO accounts (D16)
        if email and normalize_email(email) != user.email:
            clash = await get_user_by_email(db, email)
            if clash is None:
                user.email = normalize_email(email)
        user.last_login_at = now
        user.last_activity_at = now
        await db.commit()
        return user

    # New identity: refuse to hijack an existing (e.g. local admin) account by email.
    if email:
        clash = await get_user_by_email(db, email)
        if clash is not None:
            raise AccountConflict(email)

    user = User(
        email=normalize_email(email) if email else f"{subject}@sso.local",
        email_verified=email_verified,
        identity_provider=IdentityProvider.keycloak,
        external_issuer=issuer,
        external_subject=subject,
        app_role=app_role,
        last_login_at=now,
        last_activity_at=now,
    )
    db.add(user)
    await db.flush()  # the id, for the audit rows of the same transaction
    events = [
        (OIDC_PROVISIONED, {**email_detail(user.email), "role": app_role.value}),
        (USER_CREATED, {"target": str(user.id), "via": "oidc", "role": app_role.value}),
    ]
    for event_type, detail in events:
        db.add(audit_row(event_type=event_type, actor_user_id=user.id, detail=detail))
    await db.commit()
    for event_type, detail in events:
        log_audit(event_type, actor_user_id=user.id, detail=detail)
    return user
