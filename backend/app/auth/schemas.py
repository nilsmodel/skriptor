"""Pydantic request/response models for auth endpoints."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.models import AppRole, ApprovalStatus


class AuthConfig(BaseModel):
    """Public info for the login screen (no auth required)."""

    oidc_enabled: bool
    oidc_display_name: str
    local_login_enabled: bool = True


class LocalLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)
    totp_code: str | None = Field(default=None, max_length=10)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class TOTPEnableRequest(BaseModel):
    # Re-authentication: a hijacked session alone must not bind a second factor.
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=10)


class TOTPDisableRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=10)


class MeResponse(BaseModel):
    id: str
    email: str
    display_name: str | None
    role: AppRole
    auth_method: str
    must_change_password: bool
    totp_enabled: bool
    # Completion e-mails for this account (sent only when SMTP is configured).
    notify_on_completion: bool = True
    # Without a sign-in until then, retention erases the account (lower bound);
    # null while nothing is scheduled (app/privacy/policy.py, inactive_deletion_date).
    inactive_deletion_after: datetime | None = None
    # SSO sessions: until when the last sign-in at the identity provider counts as
    # recent enough to delete the account (app/auth/reauth.py); null for local
    # accounts (they confirm with the password) and when unknown.
    reauth_until: datetime | None = None
    # Pilot mode: "pending" = waiting for an admin; every other call answers 403
    # pending_approval until then (app/auth/approval.py).
    approval_status: ApprovalStatus = ApprovalStatus.approved


class TOTPSetupResponse(BaseModel):
    secret: str
    provisioning_uri: str
