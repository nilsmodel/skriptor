"""Just-in-time provisioning of OIDC identities with account-takeover protection.

Identity key is (issuer, subject) — NEVER email alone (nOAuth / pre-hijacking).
An OIDC login is never auto-linked to a pre-existing account that owns the same
email (especially local admins); that is refused and surfaced to the user.

Data minimisation (decision D16): only what the app uses is taken from the IdP:
issuer, subject, the e-mail address (if verified) and the role. The display name
is not stored; one stored by an earlier version is removed at the next sign-in
(and by migration 0006).

Pilot mode (app/auth/approval.py): a new account starts as ``pending`` unless the
IdP makes it an app admin; a waiting account that has become an admin at the IdP
is approved at its next sign-in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import (
    OIDC_PROVISIONED,
    USER_APPROVED,
    USER_CREATED,
    audit_row,
    email_detail,
    log_audit,
)
from app.auth import approval
from app.auth.service import get_user_by_email, get_user_by_external, normalize_email
from app.config import settings
from app.logging_config import get_logger
from app.models import AppRole, ApprovalStatus, IdentityProvider, User
from app.runtime_settings import pilot_mode_enabled

log = get_logger(__name__)


class AccountConflict(Exception):
    """Raised when an OIDC email collides with a different existing account."""


class AccountDisabled(Exception):
    """Raised when the OIDC identity belongs to an account an admin disabled, or
    one that is being erased."""

    def __init__(self, user_id: uuid.UUID) -> None:
        super().__init__(str(user_id))
        self.user_id = user_id


@dataclass(frozen=True)
class Provisioned:
    user: User
    # The account was created by this sign-in.
    created: bool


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
    result = await provision(
        db,
        issuer=issuer,
        subject=subject,
        email=email,
        email_verified=email_verified,
        roles=roles,
    )
    return result.user


async def provision(
    db: AsyncSession,
    *,
    issuer: str,
    subject: str,
    email: str | None,
    email_verified: bool,
    roles: list[str],
) -> Provisioned:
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
        user.display_name = None  # not kept for SSO accounts (D16)
        if email and normalize_email(email) != user.email:
            clash = await get_user_by_email(db, email)
            if clash is None:
                user.email = normalize_email(email)
            else:
                log.warning("oidc_email_not_synced", user_id=str(user.id), reason="in_use")
        # email_verified describes the STORED address (mail may go only to a verified
        # one): true only while it is the IdP's current verified address. An old
        # address kept because the new one belongs to another account is not.
        user.email_verified = email is not None and normalize_email(email) == user.email
        user.last_login_at = now
        user.last_activity_at = now
        # An admin account is always approved (approval.py): the IdP's admin role
        # lets a waiting account in, audited like an admin's approval.
        approved_by_role = app_role == AppRole.admin and approval.approve(user)
        detail = {"target": str(user.id), "via": "oidc_admin_role"}
        if approved_by_role:
            db.add(audit_row(event_type=USER_APPROVED, actor_user_id=user.id, detail=detail))
        await db.commit()
        if approved_by_role:
            log_audit(USER_APPROVED, actor_user_id=user.id, detail=detail)
        return Provisioned(user=user, created=False)

    # New identity: refuse to hijack an existing (e.g. local admin) account by email.
    if email:
        clash = await get_user_by_email(db, email)
        if clash is not None:
            raise AccountConflict(email)

    status = approval.initial_status(pilot_mode=await pilot_mode_enabled(db), role=app_role)
    user = User(
        email=normalize_email(email) if email else f"{subject}@sso.local",
        email_verified=bool(email),  # the placeholder is never verified
        identity_provider=IdentityProvider.keycloak,
        external_issuer=issuer,
        external_subject=subject,
        app_role=app_role,
        last_login_at=now,
        last_activity_at=now,
        approval_status=status,
    )
    db.add(user)
    await db.flush()  # the id, for the audit rows of the same transaction
    created = {"target": str(user.id), "via": "oidc", "role": app_role.value}
    if status == ApprovalStatus.pending:
        created["approval"] = status.value
    events = [
        (OIDC_PROVISIONED, {**email_detail(user.email), "role": app_role.value}),
        (USER_CREATED, created),
    ]
    for event_type, detail in events:
        db.add(audit_row(event_type=event_type, actor_user_id=user.id, detail=detail))
    await db.commit()
    for event_type, detail in events:
        log_audit(event_type, actor_user_id=user.id, detail=detail)
    return Provisioned(user=user, created=True)
