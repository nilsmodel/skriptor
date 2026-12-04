"""Security/audit event logging.

Each event is persisted to ``audit_events`` (its own transaction, so it survives
even if the surrounding request later fails) and emitted as a structured log line.
Never pass secrets, passwords, session ids, CSRF tokens or TOTP codes in ``detail``.
"""

from __future__ import annotations

import uuid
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


def _client_ip(request: Request | None) -> str | None:
    if request is None or request.client is None:
        return None
    return request.client.host


async def record_audit(
    *,
    event_type: str,
    actor_user_id: uuid.UUID | str | None = None,
    request: Request | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    actor = str(actor_user_id) if actor_user_id else None
    ip = _client_ip(request)
    ua = request.headers.get("user-agent") if request else None
    corr = request.headers.get("x-request-id") if request else None

    try:
        async with AsyncSessionLocal() as db:
            db.add(
                AuditEvent(
                    event_type=event_type,
                    actor_user_id=uuid.UUID(actor) if actor else None,
                    source_ip=ip,
                    user_agent=(ua or "")[:512] or None,
                    correlation_id=(corr or "")[:64] or None,
                    detail=detail,
                )
            )
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — auditing must never break the request
        log.warning("audit_persist_failed", event_type=event_type, error=str(exc))

    log.info("audit", event_type=event_type, actor=actor, ip=ip, **(detail or {}))
