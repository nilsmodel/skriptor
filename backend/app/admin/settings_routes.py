"""Admin API for the runtime settings: retention policy, pilot mode and the links
to the operator's privacy notice and imprint.

GET returns what is configured and what applies; PUT changes it. Retention
deletes nothing before an admin switches the mode to "on" (PUT or activate);
on an upgraded installation that is also the only way past the preview, even
while RETENTION_LOCKED=true makes the environment authoritative. The links are
checked like PRIVACY_URL / IMPRINT_URL (app/config.py); LEGAL_LINKS_LOCKED=true
makes the environment's authoritative and refuses changes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import (
    LEGAL_LINKS_CHANGED,
    PILOT_MODE_CHANGED,
    RETENTION_POLICY_CHANGED,
    record_audit,
)
from app.auth.deps import require_admin, require_csrf
from app.config import LEGAL_LINK_MAX_LENGTH, is_safe_link, settings
from app.db import get_db
from app.models import RuntimeSettings, User
from app.privacy import policy
from app.runtime_settings import (
    effective_legal_links,
    effective_retention,
    env_legal_links,
    get_row,
    stored_policy,
)

router = APIRouter(tags=["admin"], prefix="/admin/settings")


class RetentionSettingsResponse(BaseModel):
    # Configured policy: the stored one, or the environment's while locked.
    policy: policy.RetentionPolicy
    # What runs now: the policy's mode, dry_run at most while preview_required.
    effective_mode: policy.RetentionMode
    # RETENTION_LOCKED=true: the environment decides, PUT/reset are refused.
    locked: bool
    # Upgrade preview pending: nothing is deleted until an admin activates.
    preview_required: bool
    # The environment's values (what a reset copies; mode as configured there).
    env: policy.RetentionPolicy
    env_mode_set: bool
    run_requested_at: datetime | None


class BackupInfo(BaseModel):
    """The backup sets of the backup service (profile "backup"), as configured:
    deleted data stays in them until they rotate (decision D14)."""

    keep: int  # BACKUP_KEEP
    interval_seconds: int  # BACKUP_INTERVAL_SECONDS
    # Days the oldest kept backup set reaches back.
    window_days: int
    # Days the erasure journal remembers a deletion (app/privacy/journal.py).
    journal_days: int


class AdminSettingsResponse(BaseModel):
    retention: RetentionSettingsResponse
    backup: BackupInfo
    pilot_mode: bool
    pilot_mode_env: bool
    # The operator's privacy notice and imprint as linked now ("" = no link): the
    # stored ones, or the environment's while legal_links_locked.
    privacy_url: str
    imprint_url: str
    # PRIVACY_URL / IMPRINT_URL: the initial values (authoritative while locked).
    privacy_url_env: str
    imprint_url_env: str
    # LEGAL_LINKS_LOCKED=true: the environment decides, changes are refused.
    legal_links_locked: bool
    updated_at: datetime
    updated_by: str | None


# The subjects of the API's (German) messages about a link.
_LINK_NAMES = {
    "privacy_url": "Der Link zu den Datenschutzhinweisen",
    "imprint_url": "Der Link zum Impressum",
}


class UpdateSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A complete policy; omitted = unchanged.
    retention: policy.RetentionPolicy | None = None
    pilot_mode: bool | None = None
    # The operator's privacy notice and imprint: "" = no link; omitted = unchanged.
    privacy_url: str | None = None
    imprint_url: str | None = None

    @field_validator("privacy_url", "imprint_url")
    @classmethod
    def _legal_link(cls, value: str | None, info: ValidationInfo) -> str | None:
        # The rules of PRIVACY_URL / IMPRINT_URL (app/config.py): the value ends up as
        # href on the login page, never javascript:, data:, //host and the like.
        if value is None:
            return None
        value = value.strip()
        name = _LINK_NAMES[info.field_name]
        if len(value) > LEGAL_LINK_MAX_LENGTH:
            raise PydanticCustomError(
                "legal_link_too_long",
                f"{name} darf höchstens {LEGAL_LINK_MAX_LENGTH} Zeichen lang sein",
            )
        if value and not is_safe_link(value):
            raise PydanticCustomError(
                "legal_link_invalid",
                f"{name} muss eine absolute http(s)-URL oder ein Pfad auf diesem Host sein, "
                "der mit einem einzelnen / beginnt (ohne Leerzeichen)",
            )
        return value


def _locked() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Die Aufbewahrung ist per .env festgelegt (RETENTION_LOCKED=true)",
    )


def _legal_links_locked() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            "Die Links zu Datenschutzhinweisen und Impressum sind per .env festgelegt "
            "(LEGAL_LINKS_LOCKED=true)"
        ),
    )


def _response(row: RuntimeSettings) -> AdminSettingsResponse:
    eff = effective_retention(row)
    links = effective_legal_links(row)
    env_links = env_legal_links()
    return AdminSettingsResponse(
        retention=RetentionSettingsResponse(
            policy=eff.policy,
            effective_mode=eff.mode,
            locked=eff.locked,
            preview_required=eff.preview_required,
            env=policy.env_policy(settings),
            env_mode_set=settings.retention_mode is not None,
            run_requested_at=row.retention_run_requested_at,
        ),
        backup=BackupInfo(
            keep=settings.backup_keep,
            interval_seconds=settings.backup_interval_seconds,
            window_days=settings.backup_window_days,
            journal_days=settings.erasure_journal_keep_days,
        ),
        pilot_mode=row.pilot_mode,
        pilot_mode_env=settings.pilot_mode,
        privacy_url=links.privacy_url,
        imprint_url=links.imprint_url,
        privacy_url_env=env_links.privacy_url,
        imprint_url_env=env_links.imprint_url,
        legal_links_locked=settings.legal_links_locked,
        updated_at=row.updated_at,
        updated_by=str(row.updated_by) if row.updated_by else None,
    )


def _apply(row: RuntimeSettings, new: policy.RetentionPolicy) -> dict[str, list[Any]]:
    changed = policy.changes(policy.from_columns(row), new)
    for column, value in policy.to_columns(new).items():
        setattr(row, column, value)
    return changed


async def _save_and_audit(
    db: AsyncSession,
    row: RuntimeSettings,
    *,
    admin: User,
    request: Request,
    action: str,
    retention_changed: dict[str, list[Any]],
    activated: bool = False,
    pilot_changed: bool = False,
    links_changed: dict[str, list[str]] | None = None,
) -> AdminSettingsResponse:
    changed = bool(retention_changed or activated or pilot_changed or links_changed)
    if changed:
        row.updated_by = admin.id
    await db.commit()  # also releases the row lock when nothing changed
    if changed:
        await db.refresh(row)  # updated_at is set by the database
    # Values only (days, flags, mode): no personal data in the detail.
    if retention_changed or activated:
        await record_audit(
            event_type=RETENTION_POLICY_CHANGED,
            actor_user_id=admin.id,
            request=request,
            detail={"action": action, "changed": retention_changed, "activated": activated},
        )
    if pilot_changed:
        await record_audit(
            event_type=PILOT_MODE_CHANGED,
            actor_user_id=admin.id,
            request=request,
            detail={"enabled": row.pilot_mode},
        )
    # The operator's public URLs, old and new: no personal data either.
    if links_changed:
        await record_audit(
            event_type=LEGAL_LINKS_CHANGED,
            actor_user_id=admin.id,
            request=request,
            detail={"changed": links_changed},
        )
    return _response(row)


@router.get("", response_model=AdminSettingsResponse)
async def read_settings(
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminSettingsResponse:
    return _response(await get_row(db))


@router.put("", response_model=AdminSettingsResponse)
async def update_settings(
    request: Request,
    payload: UpdateSettingsRequest,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminSettingsResponse:
    if payload.retention is not None and settings.retention_locked:
        raise _locked()
    new_links = {
        name: value
        for name in ("privacy_url", "imprint_url")
        if (value := getattr(payload, name)) is not None
    }
    if new_links and settings.legal_links_locked:
        raise _legal_links_locked()
    row = await get_row(db, for_update=True)

    retention_changed: dict[str, list[Any]] = {}
    activated = False
    if payload.retention is not None:
        retention_changed = _apply(row, payload.retention)
        # Switching to "on" is the admin's explicit activation: it ends the
        # upgrade preview (the admin UI shows the preview before it saves).
        if payload.retention.mode == "on" and row.retention_preview_required:
            row.retention_preview_required = False
            activated = True

    pilot_changed = payload.pilot_mode is not None and payload.pilot_mode != row.pilot_mode
    if pilot_changed:
        row.pilot_mode = bool(payload.pilot_mode)

    # Only the links that differ from the stored ones are changed and audited.
    links_changed: dict[str, list[str]] = {}
    for name, value in new_links.items():
        old = getattr(row, name)
        if value != old:
            links_changed[name] = [old, value]
            setattr(row, name, value)

    return await _save_and_audit(
        db,
        row,
        admin=admin,
        request=request,
        action="update",
        retention_changed=retention_changed,
        activated=activated,
        pilot_changed=pilot_changed,
        links_changed=links_changed,
    )


@router.post("/retention/activate", response_model=AdminSettingsResponse)
async def activate_retention(
    request: Request,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminSettingsResponse:
    """Switch deletion on after the preview: sets the mode to "on" and ends the
    upgrade preview. While locked, only the latter, and only if the environment
    itself says RETENTION_MODE=on."""
    if settings.retention_locked and policy.env_policy(settings).mode != "on":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Die Aufbewahrung ist per .env festgelegt und RETENTION_MODE ist nicht „on“: "
                "es gibt nichts zu aktivieren"
            ),
        )
    row = await get_row(db, for_update=True)
    retention_changed: dict[str, list[Any]] = {}
    if not settings.retention_locked:
        retention_changed = _apply(row, stored_policy(row).model_copy(update={"mode": "on"}))
    activated = row.retention_preview_required
    row.retention_preview_required = False
    return await _save_and_audit(
        db,
        row,
        admin=admin,
        request=request,
        action="activate",
        retention_changed=retention_changed,
        activated=activated,
    )


@router.post("/retention/reset", response_model=AdminSettingsResponse)
async def reset_retention(
    request: Request,
    admin: User = Depends(require_admin),
    _csrf: None = Depends(require_csrf),
    db: AsyncSession = Depends(get_db),
) -> AdminSettingsResponse:
    """Copy the environment's values into the stored policy. It never switches
    deletion on: from a lower mode, RETENTION_MODE=on becomes dry_run."""
    if settings.retention_locked:
        raise _locked()
    row = await get_row(db, for_update=True)
    new = policy.reset_to_env(stored_policy(row), policy.env_policy(settings))
    return await _save_and_audit(
        db,
        row,
        admin=admin,
        request=request,
        action="reset",
        retention_changed=_apply(row, new),
    )
