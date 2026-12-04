"""Public privacy information: the retention periods that apply now.

No session needed on purpose: transparency starts before the sign-in, and the
values are the operator's configuration, not personal data. The periods are
the effective ones (the environment's while RETENTION_LOCKED=true); while
retention is not active (preview or off), nothing is deleted on a schedule and
``active`` is false.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.privacy import policy
from app.runtime_settings import get_effective_retention

router = APIRouter(tags=["privacy"], prefix="/privacy")


class RetentionSummary(BaseModel):
    # The periods below are enforced. False: preview or off, nothing is deleted
    # on a schedule (explicit deletions still happen).
    active: bool
    mode: policy.RetentionMode
    # Days; 0 = no time limit. Meanings in app/privacy/policy.py.
    media_delete_on_completion: bool
    media_max_days: int
    transcript_days: int
    job_days: int
    failed_job_days: int
    audit_days: int
    audit_network_days: int
    inactive_account_days: int


class PrivacyPolicyResponse(BaseModel):
    retention: RetentionSummary
    # Completion e-mails can be sent at all (SMTP configured).
    notifications_enabled: bool
    # They name the recording (NOTIFY_INCLUDE_FILENAME); otherwise status and link only.
    notifications_include_filename: bool = False


@router.get("/policy", response_model=PrivacyPolicyResponse)
async def privacy_policy(db: AsyncSession = Depends(get_db)) -> PrivacyPolicyResponse:
    eff = await get_effective_retention(db)
    values = eff.policy.model_dump(exclude={"mode"})
    return PrivacyPolicyResponse(
        retention=RetentionSummary(active=eff.deletes, mode=eff.mode, **values),
        notifications_enabled=settings.notifications_enabled,
        notifications_include_filename=settings.notify_include_filename,
    )
