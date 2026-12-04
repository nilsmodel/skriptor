"""Security/audit event logging.

``record_audit`` persists an event to ``audit_events`` in its own transaction (so
it survives even if the surrounding request later fails) and emits a structured
log line. Code that must not change data without its audit row (erasure) adds
``audit_row(...)`` to its own transaction instead and calls ``log_audit`` after
the commit. Never pass secrets, passwords, session ids, CSRF tokens or TOTP codes
in ``detail``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from app.db import AsyncSessionLocal
from app.logging_config import get_logger
from app.models import AuditEvent

log = get_logger("audit")

# Canonical event types.
LOGIN_SUCCESS = "login_success"
LOGIN_FAILURE = "login_failure"
LOGIN_LOCKED = "login_locked"
REAUTH_FAILURE = "reauth_failure"  # wrong password/TOTP code inside a session
LOGOUT = "logout"
PASSWORD_CHANGED = "password_changed"  # noqa: S105 — audit event type, not a secret
ROLE_CHANGED = "role_changed"
USER_CREATED = "user_created"
USER_DISABLED = "user_disabled"
TOTP_ENABLED = "totp_enabled"
TOTP_DISABLED = "totp_disabled"
OIDC_LOGIN = "oidc_login"
OIDC_PROVISIONED = "oidc_provisioned"
JOB_CREATED = "job_created"
JOB_CANCELED = "job_canceled"
JOB_DELETED = "job_deleted"
ADMIN_ACTION = "admin_action"
RETENTION_POLICY_CHANGED = "retention_policy_changed"
PILOT_MODE_CHANGED = "pilot_mode_changed"
# Account erasure (app/privacy/erasure.py): phase 1 (requested, by whom) and
# phase 2 (done). Details carry account UUIDs and counts, never an e-mail address.
USER_DELETION_REQUESTED = "user_deletion_requested"
USER_DELETED = "user_deleted"
# A retention run that changed or deleted something, or failed somewhere
# (app/privacy/retention.py). Counts only; no actor, no request data.
RETENTION_RUN = "retention_run"
# An admin asked the maintenance service for a run now ("Jetzt ausführen").
RETENTION_RUN_REQUESTED = "retention_run_requested"
# A data export (Art. 15/20; app/privacy/export.py) was handed out: by the account
# itself or, with ``target``, by an admin. Counts only.
DATA_EXPORTED = "data_exported"


@dataclass(frozen=True)
class AuditMeta:
    """The request side of an audit row, for code that runs outside the request."""

    source_ip: str | None = None
    user_agent: str | None = None
    correlation_id: str | None = None


def audit_meta(request: Request | None) -> AuditMeta:
    if request is None:
        return AuditMeta()
    ua = request.headers.get("user-agent")
    corr = request.headers.get("x-request-id")
    return AuditMeta(
        source_ip=request.client.host if request.client else None,
        user_agent=(ua or "")[:512] or None,
        correlation_id=(corr or "")[:64] or None,
    )


def audit_row(
    *,
    event_type: str,
    actor_user_id: uuid.UUID | str | None = None,
    meta: AuditMeta | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditEvent:
    """An audit row for the caller to add to its own transaction."""
    meta = meta or AuditMeta()
    actor = str(actor_user_id) if actor_user_id else None
    return AuditEvent(
        event_type=event_type,
        actor_user_id=uuid.UUID(actor) if actor else None,
        source_ip=meta.source_ip,
        user_agent=meta.user_agent,
        correlation_id=meta.correlation_id,
        detail=detail,
    )


def log_audit(
    event_type: str,
    *,
    actor_user_id: uuid.UUID | str | None = None,
    ip: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """The structured log line of an audit event."""
    actor = str(actor_user_id) if actor_user_id else None
    log.info("audit", event_type=event_type, actor=actor, ip=ip, **(detail or {}))


async def record_audit(
    *,
    event_type: str,
    actor_user_id: uuid.UUID | str | None = None,
    request: Request | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    meta = audit_meta(request)
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                audit_row(
                    event_type=event_type, actor_user_id=actor_user_id, meta=meta, detail=detail
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — auditing must never break the request
        log.warning("audit_persist_failed", event_type=event_type, error=str(exc))

    log_audit(event_type, actor_user_id=actor_user_id, ip=meta.source_ip, detail=detail)
